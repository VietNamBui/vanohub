from datetime import timedelta
from typing import Any
from unittest.mock import patch

from django.db import IntegrityError, connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import Role, RoleAssignment, User
from accounts.testing import ProjectFixture, make_user
from cvat_integration import sync
from cvat_integration.models import CvatAccount
from jobs.models import DailyOutputRecord, Job, JobStatus
from quality.models import Audit, AuditSample, JobIssue, Severity
from quality.qc2 import ensure_qc2_sample
from teams.models import Team

from .models import (
    ActivityLog,
    Announcement,
    AnnouncementRead,
    Batch,
    Dataset,
    DataStatus,
    Project,
    SamplingMethod,
    UserNotification,
)


class ProjectApiTests(TestCase):
    """Kiểm tra phân quyền theo phạm vi organization của /api/projects/."""

    client: Any

    def setUp(self):
        self.client = APIClient()
        self.project_a = Project.objects.create(name="Project A")
        self.project_b = Project.objects.create(name="Project B")

        self.pm = self._user("pm", Role.PROJECT_MANAGER, self.project_a)
        self.qc2_only = self._user("qc2", Role.QC2, self.project_a)
        self.annotator = self._user("ann", Role.ANNOTATOR, self.project_b)
        self.outsider = User.objects.create_user("outsider", password="pw")

    def _user(self, username, role, project):
        user = User.objects.create_user(username, password="pw")
        RoleAssignment.objects.create(user=user, role=role, project=project)
        return user

    def _list(self, user):
        self.client.force_authenticate(user)
        return self.client.get(reverse("project-list"))

    def _detail(self, user, project):
        self.client.force_authenticate(user)
        return self.client.get(reverse("project-detail", args=[project.pk]))

    def test_requires_authentication(self):
        self.assertEqual(self.client.get(reverse("project-list")).status_code, 401)

    def test_pm_sees_only_own_project_and_is_also_qc2(self):
        response = self._list(self.pm)
        self.assertEqual(response.status_code, 200)
        self.assertEqual([p["name"] for p in response.data], ["Project A"])
        self.assertEqual(response.data[0]["my_roles"], [Role.PROJECT_MANAGER, Role.QC2])

    def test_qc2_only_is_not_project_manager(self):
        response = self._list(self.qc2_only)
        self.assertEqual(response.data[0]["my_roles"], [Role.QC2])

    def test_user_without_roles_sees_nothing(self):
        self.assertEqual(self._list(self.outsider).data, [])

    def test_project_outside_scope_returns_404(self):
        self.assertEqual(self._detail(self.pm, self.project_b).status_code, 404)

    def test_detail_member_counts_include_implied_roles(self):
        response = self._detail(self.pm, self.project_a)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["member_total"], 2)
        # PM được tính vào QC2 → 2 người có quyền QC2 (pm + qc2_only), 1 PM.
        self.assertEqual(response.data["member_counts"], {Role.PROJECT_MANAGER: 1, Role.QC2: 2})

    def test_user_with_two_roles_is_counted_once(self):
        RoleAssignment.objects.create(user=self.pm, role=Role.QC1, project=self.project_a)
        response = self._detail(self.pm, self.project_a)
        self.assertEqual(response.data["member_total"], 2)
        self.assertEqual(response.data["my_roles"], sorted([Role.PROJECT_MANAGER, Role.QC2, Role.QC1]))


class DataManagementTests(TestCase):
    def setUp(self):
        self.f = ProjectFixture()
        self.pm = self.f.client(self.f.pm)

    def test_projects_and_tasks_are_not_created_on_vanohub(self):
        """Project (Dataset) và Task (Batch) đến từ đồng bộ CVAT, không tạo tay."""
        self.assertEqual(self.pm.post(self.f.url("datasets/"), {"name": "X"}, format="json").status_code, 405)
        self.assertEqual(self.pm.post(self.f.url("batches/"), {"name": "X"}, format="json").status_code, 405)

    def test_task_deadline_applies_to_its_unfinished_jobs(self):
        open_job = self.f.job(status=JobStatus.ANNOTATING)
        done_job = self.f.job(status=JobStatus.APPROVED)
        response = self.pm.patch(
            self.f.url(f"batches/{self.f.batch.id}/"),
            {"deadline": "2026-12-01T00:00:00Z"},
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)
        open_job.refresh_from_db()
        done_job.refresh_from_db()
        self.assertIsNotNone(open_job.deadline)
        self.assertIsNone(done_job.deadline)

    def test_task_name_is_read_only_and_team_must_belong_to_org(self):
        self.pm.patch(self.f.url(f"batches/{self.f.batch.id}/"), {"name": "Đổi tên"}, format="json")
        self.f.batch.refresh_from_db()
        self.assertEqual(self.f.batch.name, "B1")
        other = ProjectFixture("Q")
        foreign_team = Team.objects.create(project=other.project, name="T")
        response = self.pm.patch(self.f.url(f"batches/{self.f.batch.id}/"), {"team": foreign_team.id}, format="json")
        self.assertEqual(response.status_code, 400)

    def test_lists_count_tasks_and_jobs(self):
        self.f.job(status=JobStatus.APPROVED)
        self.f.job(status=JobStatus.ANNOTATING)
        project = self.pm.get(self.f.url("datasets/")).data[0]
        self.assertEqual((project["task_count"], project["job_count"], project["done_count"]), (1, 2, 1))
        task = self.pm.get(self.f.url("batches/")).data[0]
        self.assertEqual((task["dataset_name"], task["job_count"]), ("D1", 2))

    def test_qc2_only_cannot_manage_data(self):
        qc2 = self.f.client(self.f.qc2)
        self.assertEqual(qc2.get(self.f.url("datasets/")).status_code, 403)
        response = qc2.patch(self.f.url(f"batches/{self.f.batch.id}/"), {"deadline": None}, format="json")
        self.assertEqual(response.status_code, 403)

    def test_settings_readable_by_qc2_but_only_pm_can_change(self):
        qc2 = self.f.client(self.f.qc2)
        self.assertEqual(qc2.get(self.f.url("settings/")).status_code, 200)
        self.assertEqual(qc2.patch(self.f.url("settings/"), {"sampling_rate": 20}, format="json").status_code, 403)
        ok = self.pm.patch(
            self.f.url("settings/"),
            {"sampling_rate": 20, "escalation_policy": "warn_only", "annotator_wip_limit": 3},
            format="json",
        )
        self.assertEqual(ok.status_code, 200, ok.data)
        self.assertEqual(ok.data["escalation_policy"], "warn_only")
        self.assertEqual(ok.data["annotator_wip_limit"], 3)
        # max_rework_rounds = 0 → 400
        self.assertEqual(
            self.pm.patch(self.f.url("settings/"), {"max_rework_rounds": 0}, format="json").status_code,
            400,
        )

    def test_delivery_requires_all_jobs_approved_and_recipient_output_path_and_logs_updates(self):
        job = self.f.job(status=JobStatus.PENDING_QC2)
        payload = {"batch": self.f.batch.id, "recipient": "Client A", "output_path": "s3://bucket/batch-1"}
        refused = self.pm.post(self.f.url("deliveries/"), payload, format="json")
        self.assertEqual(refused.status_code, 400)
        Job.objects.filter(pk=job.pk).update(status=JobStatus.APPROVED)
        # Thiếu người nhận / đường dẫn đầu ra → 400
        missing = self.pm.post(self.f.url("deliveries/"), {"batch": self.f.batch.id}, format="json")
        self.assertEqual(missing.status_code, 400)
        ok = self.pm.post(self.f.url("deliveries/"), payload, format="json")
        self.assertEqual(ok.status_code, 201, ok.data)
        self.assertEqual(ok.data["recipient"], "Client A")
        self.assertEqual(ok.data["output_path"], "s3://bucket/batch-1")
        job.refresh_from_db()
        self.assertEqual(job.status, JobStatus.DELIVERED)

        # Cập nhật ghi chú / phản hồi khách hàng / đường dẫn bàn giao
        bad_patch = self.pm.patch(self.f.url(f"deliveries/{ok.data['id']}/"), {"recipient": "   "}, format="json")
        self.assertEqual(bad_patch.status_code, 400)
        patched = self.pm.patch(
            self.f.url(f"deliveries/{ok.data['id']}/"),
            {"client_feedback": "OK", "note": "Đã giao đầy đủ"},
            format="json",
        )
        self.assertEqual(patched.status_code, 200, patched.data)
        self.assertEqual(patched.data["client_feedback"], "OK")
        self.assertTrue(ActivityLog.objects.filter(project=self.f.project, action="delivery.update").exists())

    def test_overview_marks_undefined_kpis(self):
        self.f.job(status=JobStatus.APPROVED)
        data = self.pm.get(self.f.url("overview/")).data
        self.assertEqual(data["counts"]["jobs"], 1)
        self.assertEqual(data["metrics"]["estimated_completion"]["status"], "pending_definition")
        self.assertIsNone(data["metrics"]["estimated_completion"]["value"])
        self.assertEqual(data["metrics"]["quality_cl"]["status"], "pending_definition")
        self.assertIsNone(data["metrics"]["quality_cl"]["value"])
        self.assertEqual(self.f.client(self.f.qc2).get(self.f.url("overview/")).status_code, 403)

    def test_delivery_candidates_distinct_count_with_multiple_audits(self):
        self.f.job(status=JobStatus.APPROVED)
        self.f.job(status=JobStatus.APPROVED)
        for seed in (1, 2):
            Audit.objects.create(
                project=self.f.project,
                batch=self.f.batch,
                status=Audit.Status.COMPLETED,
                method=SamplingMethod.RANDOM,
                sampling_rate=50,
                seed=seed,
                eligible_count=2,
            )
        rows = self.pm.get(self.f.url("deliveries/candidates/")).data
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["job_count"], 2)
        self.assertEqual(rows[0]["approved_count"], 2)
        self.assertEqual(rows[0]["open_audits"], 0)
        self.assertTrue(rows[0]["ready"])

        # Khóa batch → không còn ready và bị chặn tạo Delivery
        self.pm.post(self.f.url(f"batches/{self.f.batch.id}/lock/"))
        locked_rows = self.pm.get(self.f.url("deliveries/candidates/")).data
        self.assertFalse(locked_rows[0]["ready"])
        blocked_del = self.pm.post(
            self.f.url("deliveries/"),
            {"batch": self.f.batch.id, "recipient": "Client", "output_path": "s3://out"},
            format="json",
        )
        self.assertEqual(blocked_del.status_code, 400)

    def test_guideline_versions_increment(self):
        for _ in range(2):
            self.pm.post(self.f.url("guidelines/"), {"title": "G", "content": "x"}, format="json")
        versions = [g["version"] for g in self.f.client(self.f.ann1).get(self.f.url("guidelines/")).data]
        self.assertEqual(versions, [2, 1])


class FakeCvat:
    """CVAT giả: 1 organization (#7, owner = user CVAT 50, worker = 77), 1 project (#900), 1 task (#5)."""

    def __init__(self, jobs, owner=50):
        self.jobs = jobs
        self.owner = owner
        self.pushed = []

    def list_organizations(self):
        return [{"id": 7, "slug": "acme", "name": "ACME"}, {"id": 8, "slug": "empty", "name": "Chưa có PM"}]

    def list_memberships(self, org_id):
        if org_id != 7:
            return [{"user": {"id": 999}, "role": "owner", "is_active": True}]  # owner chưa liên kết VanoHub
        return [
            {"user": {"id": self.owner}, "role": "owner", "is_active": True},
            {"user": {"id": 77}, "role": "worker", "is_active": True},
        ]

    def list_org_projects(self, org_id):
        return [{"id": 900, "name": "Robotaxi CVAT"}] if org_id == 7 else []

    def list_project_tasks(self, project_id):
        return [{"id": 5, "name": "Front cam 01"}]

    def list_task_jobs(self, task_id):
        return self.jobs

    def count_job_objects(self, job_id):
        return 7

    def set_job_assignee(self, job_id, cvat_user_id):
        self.pushed.append((job_id, cvat_user_id))


class CvatSyncTests(TestCase):
    def setUp(self):
        self.f = ProjectFixture()
        self.boss = User.objects.create_user("boss", password="pw")
        CvatAccount.objects.create(user=self.boss, cvat_user_id=50, cvat_username="boss_cvat")
        CvatAccount.objects.create(user=self.f.ann1, cvat_user_id=77, cvat_username="cvat_ann1")

    def test_org_with_linked_owner_becomes_organization_with_pm_and_members(self):
        result = sync.sync_organizations(client=FakeCvat([]))
        org = Project.objects.get(cvat_org_id=7)
        self.assertEqual((org.name, org.cvat_org_slug), ("ACME", "acme"))
        self.assertIn(Role.PROJECT_MANAGER, self.boss.get_project_roles(org))
        self.assertEqual(self.f.ann1.get_project_roles(org), {Role.ANNOTATOR})  # worker → Annotator
        self.assertEqual([w["cvat_org_id"] for w in result["waiting"]], [8])  # chưa có PM liên kết → chưa tạo
        sync.sync_organizations(client=FakeCvat([]))
        self.assertEqual(Project.objects.filter(cvat_org_id=7).count(), 1)

    def test_new_org_pulls_projects_tasks_and_annotation_jobs_only(self):
        client = FakeCvat([
            {
                "id": 101,
                "type": "annotation",
                "stage": "annotation",
                "state": "in progress",
                "start_frame": 0,
                "stop_frame": 9,
                "assignee": {"id": 77},
            },
            {
                "id": 102,
                "type": "annotation",
                "stage": "validation",
                "state": "completed",
                "start_frame": 10,
                "stop_frame": 19,
                "assignee": None,
            },
            {
                "id": 103,
                "type": "ground_truth",
                "stage": "annotation",
                "state": "new",
                "start_frame": 0,
                "stop_frame": 3,
            },
        ])
        sync.sync_organizations(client=client)
        org = Project.objects.get(cvat_org_id=7)
        dataset = Dataset.objects.get(cvat_project_id=900)
        task = dataset.batches.get()
        self.assertEqual((dataset.project, task.cvat_task_id, task.name), (org, 5, "Front cam 01"))
        j101 = Job.objects.get(cvat_job_id=101)
        self.assertEqual(
            (j101.status, j101.annotator, j101.frame_count, j101.batch),
            (JobStatus.ANNOTATING, self.f.ann1, 10, task),
        )
        j102 = Job.objects.get(cvat_job_id=102)
        self.assertEqual((j102.status, j102.cvat_start_frame), (JobStatus.QC1_REVIEWING, 10))
        self.assertEqual(j102.audit_samples.count(), 0)  # A1-1: chặn validation/completed chưa có QC1 hợp lệ
        self.assertFalse(Job.objects.filter(cvat_job_id=103).exists())  # bỏ Ground Truth job

    def _linked_fixture(self):
        self.f.project.cvat_org_id = 7
        self.f.project.save()
        self.f.dataset.cvat_project_id = 900
        self.f.dataset.save()
        self.f.batch.cvat_task_id = 5
        self.f.batch.save()

    def test_sync_never_overrides_jobs_already_in_qc2(self):
        self._linked_fixture()
        approved_job = self.f.job(status=JobStatus.APPROVED, cvat_job_id=201)
        active_job = self.f.job(status=JobStatus.ANNOTATING, cvat_job_id=202)
        sync.sync_organization(
            self.f.project,
            actor=self.f.pm,
            client=FakeCvat(
                [
                    {"id": 201, "stage": "annotation", "state": "new"},
                    {"id": 202, "stage": "annotation", "state": "in progress"},
                ]
            ),
            count_objects=True,
        )
        approved_job.refresh_from_db()
        active_job.refresh_from_db()
        # Sau QC1 (APPROVED): đồng bộ CVAT không ghi đè status hay object_count và không cộng DailyOutputRecord
        self.assertEqual((approved_job.status, approved_job.object_count), (JobStatus.APPROVED, 0))
        self.assertFalse(DailyOutputRecord.objects.filter(job=approved_job).exists())
        # Job còn trong SYNCABLE_STATUSES vẫn được cập nhật object_count từ CVAT
        self.assertEqual((active_job.status, active_job.object_count), (JobStatus.ANNOTATING, 7))

    def test_cvat_rejection_increments_rework_round(self):
        self._linked_fixture()
        job = self.f.job(status=JobStatus.QC1_REVIEWING, cvat_job_id=301)
        sync.sync_organization(
            self.f.project,
            actor=self.f.pm,
            client=FakeCvat([{"id": 301, "stage": "validation", "state": "rejected"}]),
        )
        job.refresh_from_db()
        self.assertEqual((job.status, job.rework_round), (JobStatus.REWORK, 1))


class MemberRolesTests(TestCase):
    def setUp(self):
        self.f = ProjectFixture()
        self.pm = self.f.client(self.f.pm)

    def _add(self, client, user, role):
        return client.post(self.f.url(f"members/{user.id}/roles/"), {"role": role}, format="json")

    def test_pm_can_add_role(self):
        response = self._add(self.pm, self.f.ann1, "qc1")
        self.assertEqual(response.status_code, 201, response.data)
        self.assertIn("qc1", response.data["roles"])
        self.assertIn("qc1", self.f.ann1.get_project_roles(self.f.project))

    def test_cannot_add_pm_or_existing_or_implied_role(self):
        self.assertEqual(self._add(self.pm, self.f.ann1, "project_manager").status_code, 400)
        self.assertEqual(self._add(self.pm, self.f.ann1, "annotator").status_code, 400)
        self.assertEqual(self._add(self.pm, self.f.pm, "qc2").status_code, 400)  # PM đã ngầm có QC2

    def test_qc2_only_cannot_add_role(self):
        self.assertEqual(self._add(self.f.client(self.f.qc2), self.f.ann1, "qc1").status_code, 403)

    def test_user_outside_project_is_404(self):
        other = Project.objects.create(name="Other")
        outsider = make_user("outsider", "annotator", project=other)
        self.assertEqual(self._add(self.pm, outsider, "qc1").status_code, 404)


class BatchTeamTests(TestCase):
    def setUp(self):
        self.f = ProjectFixture()
        self.team = Team.objects.create(project=self.f.project, name="Team A")
        other = Project.objects.create(name="Other")
        self.foreign_team = Team.objects.create(project=other, name="Team X")
        self.pm = self.f.client(self.f.pm)

    def test_pm_assigns_team_to_batch(self):
        response = self.pm.patch(self.f.url(f"batches/{self.f.batch.id}/"), {"team": self.team.id}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["team_name"], "Team A")
        response = self.pm.patch(self.f.url(f"batches/{self.f.batch.id}/"), {"team": None}, format="json")
        self.assertIsNone(response.data["team"])

    def test_team_from_other_project_is_rejected(self):
        response = self.pm.patch(
            self.f.url(f"batches/{self.f.batch.id}/"), {"team": self.foreign_team.id}, format="json"
        )
        self.assertEqual(response.status_code, 400)

    def test_deleting_team_unassigns_batch(self):
        self.f.batch.team_id = self.team.id
        self.f.batch.save()
        self.team.delete()
        self.f.batch.refresh_from_db()
        self.assertIsNone(self.f.batch.team)


class ProjectCreateAndBatchConfirmQc2Tests(TestCase):
    def setUp(self):
        self.f = ProjectFixture()
        self.team = Team.objects.create(project=self.f.project, name="Team Alpha")
        self.f.batch.team_id = self.team.id
        self.f.batch.save()
        self.pm_client = self.f.client(self.f.pm)
        self.qc1_client = self.f.client(self.f.qc1)
        self.ann_client = self.f.client(self.f.ann1)

    def test_pm_creates_and_updates_project_with_validation_while_non_pm_forbidden(self):
        created = self.pm_client.post(
            reverse("project-list"),
            {
                "name": "Project C",
                "description": "Created by PM",
                "pm_ids": [self.f.pm.id],
                "escalation_policy": "warn_only",
            },
            format="json",
        )
        self.assertEqual(created.status_code, 201, created.data)
        self.assertEqual([u["id"] for u in created.data["project_managers"]], [self.f.pm.id])
        self.assertEqual(created.data["escalation_policy"], "warn_only")

        # Chặn max_rework_rounds = 0 và chặn pm_ids = [] khi cập nhật
        self.assertEqual(
            self.pm_client.post(
                reverse("project-list"), {"name": "Bad", "max_rework_rounds": 0}, format="json"
            ).status_code,
            400,
        )
        self.assertEqual(
            self.pm_client.patch(
                reverse("project-detail", args=[self.f.project.id]), {"pm_ids": []}, format="json"
            ).status_code,
            400,
        )

        # Non-PM không được tạo hoặc sửa organization
        self.assertEqual(
            self.ann_client.post(reverse("project-list"), {"name": "Illegal"}, format="json").status_code, 403
        )
        self.assertEqual(
            self.qc1_client.post(reverse("project-list"), {"name": "Illegal"}, format="json").status_code, 403
        )
        self.assertEqual(
            self.ann_client.patch(
                reverse("project-detail", args=[self.f.project.id]), {"name": "Nope"}, format="json"
            ).status_code,
            403,
        )

    def test_pm_confirms_batch_to_qc2_only_when_100_percent_passed_and_unlocked(self):
        j1 = self.f.job(status=JobStatus.QC1_PASSED, annotator=self.f.ann1, frame_count=10)
        j2 = self.f.job(status=JobStatus.PENDING_QC1, annotator=self.f.ann2, frame_count=10)

        # QC1 không có quyền confirm_qc2
        self.assertEqual(
            self.qc1_client.post(self.f.url(f"batches/{self.f.batch.id}/confirm-qc2/"), {}, format="json").status_code,
            403,
        )
        # Còn j2 chưa đạt QC1 → từ chối
        early = self.pm_client.post(self.f.url(f"batches/{self.f.batch.id}/confirm-qc2/"), {}, format="json")
        self.assertEqual(early.status_code, 400)

        # Đạt QC1 100% nhưng có job khoá → từ chối
        Job.objects.filter(pk=j2.pk).update(status=JobStatus.QC1_PASSED, is_locked=True)
        locked_resp = self.pm_client.post(self.f.url(f"batches/{self.f.batch.id}/confirm-qc2/"), {}, format="json")
        self.assertEqual(locked_resp.status_code, 400)

        Job.objects.filter(pk=j2.pk).update(is_locked=False)
        pinned_ready = UserNotification.objects.create(
            recipient=self.f.pm,
            project=self.f.project,
            category=UserNotification.Category.REVIEW_NEEDED,
            title=f"Task {self.f.batch.name} sẵn sàng xác nhận chuyển QC2",
            is_pinned_pending=True,
        )

        with patch("projects.views.data.schedule_assignee_push") as mock_push:
            ok = self.pm_client.post(
                self.f.url(f"batches/{self.f.batch.id}/confirm-qc2/"), {"note": "xong"}, format="json"
            )
        self.assertEqual(ok.status_code, 200, ok.data)
        self.assertEqual(
            set(Job.objects.filter(pk__in=[j1.pk, j2.pk]).values_list("status", flat=True)),
            {JobStatus.PENDING_QC2},
        )
        self.assertEqual(AuditSample.objects.filter(job__in=[j1, j2], result=AuditSample.Result.PENDING).count(), 2)
        pinned_ready.refresh_from_db()
        self.assertFalse(pinned_ready.is_pinned_pending)
        self.assertTrue(
            UserNotification.objects.filter(
                recipient=self.f.qc2, category=UserNotification.Category.REVIEW_NEEDED
            ).exists()
        )
        mock_push.assert_called_once_with(sorted([j1.id, j2.id]))

    def test_confirm_qc2_rejects_empty_locked_batch_dataset_repeat_and_enforces_isolation(self):
        empty_batch = Batch.objects.create(project=self.f.project, dataset=self.f.dataset, name="Empty Batch")
        self.assertEqual(
            self.pm_client.post(self.f.url(f"batches/{empty_batch.id}/confirm-qc2/"), {}, format="json").status_code,
            400,
        )

        j = self.f.job(status=JobStatus.QC1_PASSED, annotator=self.f.ann1, frame_count=10)

        self.f.batch.status = DataStatus.LOCKED
        self.f.batch.save(update_fields=["status"])
        self.assertEqual(
            self.pm_client.post(self.f.url(f"batches/{self.f.batch.id}/confirm-qc2/"), {}, format="json").status_code,
            400,
        )
        self.f.batch.status = DataStatus.ACTIVE
        self.f.batch.save(update_fields=["status"])

        self.f.dataset.status = DataStatus.LOCKED
        self.f.dataset.save(update_fields=["status"])
        self.assertEqual(
            self.pm_client.post(self.f.url(f"batches/{self.f.batch.id}/confirm-qc2/"), {}, format="json").status_code,
            400,
        )
        self.f.dataset.status = DataStatus.ACTIVE
        self.f.dataset.save(update_fields=["status"])

        qc2_client = self.f.client(self.f.qc2)
        outsider_client = self.f.client(make_user("outsider_qc2_confirm"))
        self.assertEqual(
            qc2_client.post(self.f.url(f"batches/{self.f.batch.id}/confirm-qc2/"), {}, format="json").status_code,
            403,
        )
        self.assertEqual(
            self.ann_client.post(self.f.url(f"batches/{self.f.batch.id}/confirm-qc2/"), {}, format="json").status_code,
            403,
        )
        self.assertEqual(
            outsider_client.post(self.f.url(f"batches/{self.f.batch.id}/confirm-qc2/"), {}, format="json").status_code,
            404,
        )

        with patch("projects.views.data.schedule_assignee_push"):
            ok = self.pm_client.post(self.f.url(f"batches/{self.f.batch.id}/confirm-qc2/"), {}, format="json")
        self.assertEqual(ok.status_code, 200, ok.data)

        repeat = self.pm_client.post(self.f.url(f"batches/{self.f.batch.id}/confirm-qc2/"), {}, format="json")
        self.assertEqual(repeat.status_code, 400)
        self.assertEqual(AuditSample.objects.filter(job=j).count(), 1)

    def test_batch_deadline_activity_filters_and_notifications_use_rfc3339_utc(self):
        # Batch deadline yêu cầu RFC 3339 kèm múi giờ và trả về UTC 'Z'
        bad_batch = self.pm_client.patch(
            self.f.url(f"batches/{self.f.batch.id}/"),
            {"deadline": "2026-11-26T15:30:00"},
            format="json",
        )
        self.assertEqual(bad_batch.status_code, 400)

        ok_batch = self.pm_client.patch(
            self.f.url(f"batches/{self.f.batch.id}/"),
            {"deadline": "2026-11-26T15:30:00+07:00"},
            format="json",
        )
        self.assertEqual(ok_batch.status_code, 200, ok_batch.data)
        self.assertEqual(ok_batch.data["deadline"], "2026-11-26T08:30:00Z")

        # ActivityLog filter trả 400 khi date_from/date_to sai định dạng hoặc ngược khoảng
        self.assertEqual(self.pm_client.get(self.f.url("activity/?date_from=26/11/2026")).status_code, 400)
        self.assertEqual(
            self.pm_client.get(self.f.url("activity/?date_from=2026-11-28&date_to=2026-11-26")).status_code,
            400,
        )
        ok_logs = self.pm_client.get(self.f.url("activity/?date_from=2026-01-01&date_to=2099-12-31"))
        self.assertEqual(ok_logs.status_code, 200, ok_logs.data)

        # Notifications API trả created_at dạng RFC 3339 UTC kết thúc bằng 'Z'
        self.pm_client.post(self.f.url("announcements/"), {"content": "Kiểm tra UTC"}, format="json")
        notifs = self.pm_client.get(self.f.url("notifications/"))
        self.assertEqual(notifs.status_code, 200, notifs.data)
        self.assertTrue(notifs.data["items"])
        for item in notifs.data["items"]:
            self.assertTrue(item["created_at"].endswith("Z"), item["created_at"])


class MemberAccountTests(TestCase):
    """PM tạo tài khoản thành viên, xem / cấp lại mật khẩu tạm; người dùng tự đổi mật khẩu."""

    def setUp(self):
        self.f = ProjectFixture()
        self.pm = self.f.client(self.f.pm)

    def _create(self, client=None, **data):
        payload = {"full_name": "Nguyễn Văn Đức", "roles": ["annotator"], **data}
        return (client or self.pm).post(self.f.url("members/"), payload, format="json")

    def test_pm_creates_account_with_generated_username_and_password(self):
        response = self._create(roles=["annotator", "qc1"])
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data["username"], "nguyenvanduc")
        user = User.objects.get(username="nguyenvanduc")
        self.assertTrue(user.check_password(response.data["password"]))
        self.assertEqual(sorted(user.get_project_roles(self.f.project)), ["annotator", "qc1"])
        self.assertEqual(self._create().data["username"], "nguyenvanduc2")

    def test_only_manage_team_can_create(self):
        self.assertEqual(self._create(client=self.f.client(self.f.ann1)).status_code, 403)

    def test_cannot_put_member_in_team_of_other_project(self):
        other = Project.objects.create(name="Khác")
        team = Team.objects.create(project=other, name="T")
        self.assertEqual(self._create(team=team.id).status_code, 400)

    def test_credential_visible_until_user_changes_password(self):
        created = self._create().data
        user_id = created["user"]["id"]
        cred = self.pm.get(self.f.url(f"members/{user_id}/credential/")).data
        self.assertEqual((cred["status"], cred["password"]), ("initial", created["password"]))
        self.assertTrue(ActivityLog.objects.filter(action="member.view_password").exists())
        listed = next(m for m in self.pm.get(self.f.url("members/")).data if m["user"]["id"] == user_id)
        self.assertTrue(listed["has_initial_password"])
        self.assertFalse(listed["cvat_linked"])

        me = self.f.client(User.objects.get(pk=user_id))
        response = me.post(
            "/api/auth/me/password/",
            {"current_password": created["password"], "new_password": "Moi-Mat-Khau-2026"},
            format="json",
        )
        self.assertEqual(response.status_code, 204, response.data)
        cred = self.pm.get(self.f.url(f"members/{user_id}/credential/")).data
        self.assertEqual((cred["status"], cred["password"]), ("changed", None))

    def test_change_password_requires_current_password(self):
        response = self.f.client(self.f.ann1).post(
            "/api/auth/me/password/",
            {"current_password": "sai", "new_password": "Moi-Mat-Khau-2026"},
            format="json",
        )
        self.assertEqual(response.status_code, 400)

    def test_reset_password(self):
        response = self.pm.post(self.f.url(f"members/{self.f.ann1.id}/reset-password/"))
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response["Cache-Control"], "no-store")
        self.f.ann1.refresh_from_db()
        self.assertTrue(self.f.ann1.check_password(response.data["password"]))
        self.assertEqual(self.pm.post(self.f.url(f"members/{self.f.pm.id}/reset-password/")).status_code, 400)

    def test_credential_and_reset_block_superuser_and_multi_org_targets(self):
        created = self._create().data
        uid = created["user"]["id"]
        cred_ok = self.pm.get(self.f.url(f"members/{uid}/credential/"))
        self.assertEqual(cred_ok.status_code, 200)
        self.assertEqual(cred_ok["Cache-Control"], "no-store")

        superuser = User.objects.create_superuser("su_target", "su@example.com", "pw")
        RoleAssignment.objects.create(user=superuser, role=Role.ANNOTATOR, project=self.f.project)
        for method, path in (
            ("get", f"members/{superuser.id}/credential/"),
            ("post", f"members/{superuser.id}/reset-password/"),
        ):
            self.assertEqual(getattr(self.pm, method)(self.f.url(path)).status_code, 400)

        other_project = Project.objects.create(name="Org Khác")
        RoleAssignment.objects.create(user=self.f.ann1, role=Role.ANNOTATOR, project=other_project)
        for method, path in (
            ("get", f"members/{self.f.ann1.id}/credential/"),
            ("post", f"members/{self.f.ann1.id}/reset-password/"),
        ):
            self.assertEqual(getattr(self.pm, method)(self.f.url(path)).status_code, 400)


class MemberRoleRemovalTests(TestCase):
    def setUp(self):
        self.f = ProjectFixture()
        self.pm = self.f.client(self.f.pm)
        RoleAssignment.objects.create(user=self.f.ann1, role=Role.QC1, project=self.f.project)

    def _remove(self, user, role, client=None):
        return (client or self.pm).delete(self.f.url(f"members/{user.id}/roles/{role}/"))

    def test_pm_removes_role(self):
        response = self._remove(self.f.ann1, "qc1")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["roles"], ["annotator"])
        self.assertTrue(ActivityLog.objects.filter(action="member.remove_role").exists())

    def test_cannot_remove_last_role_implied_role_or_pm(self):
        self.assertEqual(self._remove(self.f.ann2, "annotator").status_code, 400)
        self.assertEqual(self._remove(self.f.pm, "qc2").status_code, 400)
        self.assertEqual(self._remove(self.f.pm, "project_manager").status_code, 400)

    def test_cannot_remove_role_while_holding_its_work(self):
        self.f.job(status=JobStatus.PENDING_QC1, annotator=self.f.ann2)
        RoleAssignment.objects.create(user=self.f.qc1, role=Role.ANNOTATOR, project=self.f.project)
        self.assertEqual(self._remove(self.f.qc1, "qc1").status_code, 400)

    def test_only_manage_team_can_remove(self):
        self.assertEqual(self._remove(self.f.ann1, "qc1", client=self.f.client(self.f.qc2)).status_code, 403)


class DeliveryNotificationsAndHardeningTests(TestCase):
    def setUp(self):
        self.f = ProjectFixture()
        self.pm = self.f.client(self.f.pm)
        self.ann1 = self.f.client(self.f.ann1)

    def test_delivery_candidates_and_deliveries_include_dataset_name_and_block_locked_jobs(self):
        job = self.f.job(status=JobStatus.APPROVED, is_locked=True)
        payload = {"batch": self.f.batch.id, "recipient": "Client A", "output_path": "s3://bucket/d1"}

        candidates = self.pm.get(self.f.url("deliveries/candidates/"))
        self.assertEqual(candidates.status_code, 200, candidates.data)
        self.assertEqual(candidates.data[0]["dataset_name"], "D1")
        self.assertFalse(candidates.data[0]["ready"])

        blocked = self.pm.post(self.f.url("deliveries/"), payload, format="json")
        self.assertEqual(blocked.status_code, 400)

        Job.objects.filter(pk=job.pk).update(is_locked=False)
        candidates = self.pm.get(self.f.url("deliveries/candidates/")).data
        self.assertTrue(candidates[0]["ready"])

        created = self.pm.post(self.f.url("deliveries/"), payload, format="json")
        self.assertEqual(created.status_code, 201, created.data)
        self.assertEqual(created.data["dataset_name"], "D1")

        listed = self.pm.get(self.f.url("deliveries/")).data
        self.assertEqual(listed[0]["dataset_name"], "D1")

        duplicate = self.pm.post(self.f.url("deliveries/"), payload, format="json")
        self.assertEqual(duplicate.status_code, 400)

    def test_notifications_announcement_read_clears_unread_count_and_preserves_pinned(self):
        ann_target = Announcement.objects.create(
            project=self.f.project, sender=self.f.pm, target_roles=[Role.ANNOTATOR], content="Cho annotator"
        )
        for idx in range(25):
            Announcement.objects.create(
                project=self.f.project, sender=self.f.pm, target_roles=[Role.QC1], content=f"QC1 #{idx}"
            )

        feed = self.ann1.get(self.f.url("notifications/"))
        self.assertEqual(feed.status_code, 200, feed.data)
        ann_items = [item for item in feed.data["items"] if item["source"] == "announcement"]
        self.assertEqual([item["id"] for item in ann_items], [f"ann-{ann_target.id}"])
        self.assertEqual(feed.data["unread_count"], 1)

        mark_one = self.ann1.post(
            self.f.url("notifications/mark-read/"), {"notification_id": f"ann-{ann_target.id}"}, format="json"
        )
        self.assertEqual(mark_one.status_code, 200, mark_one.data)
        self.assertEqual(mark_one.data["updated"], 1)
        self.assertTrue(AnnouncementRead.objects.filter(announcement=ann_target, user=self.f.ann1).exists())
        self.assertEqual(self.ann1.get(self.f.url("notifications/")).data["unread_count"], 0)

        ann2 = Announcement.objects.create(
            project=self.f.project, sender=self.f.pm, target_roles=[], content="Chung"
        )
        normal = UserNotification.objects.create(
            recipient=self.f.ann1, project=self.f.project, title="Thường", is_pinned_pending=False
        )
        pinned = UserNotification.objects.create(
            recipient=self.f.ann1, project=self.f.project, title="Đang treo", is_pinned_pending=True
        )
        self.assertEqual(self.ann1.get(self.f.url("notifications/")).data["unread_count"], 3)

        mark_all = self.ann1.post(self.f.url("notifications/mark-read/"), {}, format="json")
        self.assertEqual(mark_all.status_code, 200, mark_all.data)
        normal.refresh_from_db()
        pinned.refresh_from_db()
        self.assertTrue(normal.is_read)
        self.assertFalse(pinned.is_read)
        self.assertTrue(AnnouncementRead.objects.filter(announcement=ann2, user=self.f.ann1).exists())
        self.assertEqual(self.ann1.get(self.f.url("notifications/")).data["unread_count"], 1)

        self.f.job(
            status=JobStatus.ANNOTATING,
            annotator=self.f.ann1,
            deadline=timezone.now() + timedelta(hours=3),
        )
        deadline_items = [
            i for i in self.ann1.get(self.f.url("notifications/")).data["items"] if i["source"] == "deadline"
        ]
        self.assertTrue(deadline_items)
        self.assertNotIn("DB06", deadline_items[0]["body"])

        job = self.f.job(status=JobStatus.ANNOTATING, annotator=self.f.ann1)
        n_with_job = UserNotification.objects.create(
            recipient=self.f.pm, project=self.f.project, job=job, title="PM job"
        )
        n_no_job = UserNotification.objects.create(
            recipient=self.f.pm, project=self.f.project, title="PM general"
        )
        pm_items = {i["id"]: i for i in self.pm.get(self.f.url("notifications/")).data["items"]}
        self.assertEqual(pm_items[f"sys-{n_with_job.id}"]["action_url"], f"/projects/{self.f.project.id}/jobs")
        self.assertEqual(pm_items[f"sys-{n_no_job.id}"]["action_url"], f"/projects/{self.f.project.id}")

    def test_mark_notifications_read_invalid_id_returns_400(self):
        for bad in ["abc", "sys-abc", "ann-abc", "", True, -1, 9_999_999_999]:
            res = self.ann1.post(
                self.f.url("notifications/mark-read/"), {"notification_id": bad}, format="json"
            )
            self.assertEqual(res.status_code, 400, f"Expected 400 for {bad!r}, got {res.status_code}")
        due_res = self.ann1.post(
            self.f.url("notifications/mark-read/"),
            {"notification_id": f"due-{self.f.project.id}-1"},
            format="json",
        )
        self.assertEqual(due_res.status_code, 200, due_res.data)
        self.assertEqual(due_res.data["updated"], 0)

    def test_bad_int_query_params_batch_list_member_password_and_filtered_lock(self):
        self.assertEqual(self.pm.get(self.f.url("batches/?dataset=abc")).status_code, 400)
        self.assertEqual(self.pm.get(self.f.url("batches/?dataset=999999999999")).status_code, 400)
        self.assertEqual(self.pm.get(self.f.url("activity/?actor=abc")).status_code, 400)

        self.assertEqual(self.ann1.get(self.f.url("batches/")).status_code, 200)
        self.assertEqual(
            self.ann1.patch(self.f.url(f"batches/{self.f.batch.id}/"), {"deadline": None}, format="json").status_code,
            403,
        )

        created = self.pm.post(
            self.f.url("members/"), {"full_name": "Tran Test", "roles": ["annotator"]}, format="json"
        ).data
        ann_members = {m["user"]["id"]: m for m in self.ann1.get(self.f.url("members/")).data}
        self.assertFalse(ann_members[created["user"]["id"]]["has_initial_password"])

        ds_lock = self.pm.post(self.f.url(f"datasets/{self.f.dataset.id}/lock/?status=active"))
        self.assertEqual(ds_lock.status_code, 200, ds_lock.data)
        self.assertEqual(ds_lock.data["status"], "locked")

        batch_lock = self.pm.post(self.f.url(f"batches/{self.f.batch.id}/lock/?status=active"))
        self.assertEqual(batch_lock.status_code, 200, batch_lock.data)
        self.assertEqual(batch_lock.data["status"], "locked")


class Phase1HardeningAndP2Tests(TestCase):
    def setUp(self):
        self.f = ProjectFixture()
        self.pm = self.f.client(self.f.pm)
        self.qc2 = self.f.client(self.f.qc2)

    def test_superuser_visibility_and_capabilities_consistent_without_polluting_membership(self):
        su = User.objects.create_superuser("global_su", "su@example.com", "pw")
        su_client = self.f.client(su)

        listed = su_client.get(reverse("project-list"))
        self.assertEqual(listed.status_code, 200)
        self.assertEqual([p["id"] for p in listed.data], [self.f.project.id])
        self.assertEqual(listed.data[0]["my_roles"], [Role.PROJECT_MANAGER, Role.QC2])

        detail = su_client.get(reverse("project-detail", args=[self.f.project.id]))
        self.assertEqual(detail.status_code, 200)
        # Không đếm khống superuser vào member_total của org
        self.assertEqual(detail.data["member_total"], 5)
        self.assertEqual(su.get_project_roles(self.f.project), set())

        me = su_client.get(reverse("me"))
        self.assertEqual(me.status_code, 200)
        self.assertEqual(len(me.data["projects"]), 1)
        self.assertEqual(me.data["projects"][0]["direct_roles"], [])
        self.assertIn(Role.PROJECT_MANAGER, me.data["projects"][0]["roles"])

        self.assertEqual(su_client.get(self.f.url("settings/")).status_code, 200)
        self.assertEqual(su_client.get(self.f.url(f"members/{self.f.ann1.id}/credential/")).status_code, 200)

    def test_delivery_put_with_and_without_batch_succeeds_and_candidates_clarify_fields(self):
        now = timezone.now()
        self.f.batch.deadline = now - timedelta(hours=2)
        self.f.batch.save(update_fields=["deadline"])
        self.f.job(status=JobStatus.APPROVED)
        Audit.objects.create(
            project=self.f.project,
            batch=self.f.batch,
            status=Audit.Status.IN_PROGRESS,
            method=SamplingMethod.RANDOM,
            sampling_rate=50,
            seed=1,
            eligible_count=1,
        )

        cand = self.pm.get(self.f.url("deliveries/candidates/"))
        self.assertEqual(cand.status_code, 200, cand.data)
        row = cand.data[0]
        self.assertEqual(row["pending_qc2_samples"], 0)
        self.assertEqual(row["in_progress_audits"], 1)
        self.assertEqual(row["open_audits"], 0)
        self.assertTrue(row["is_overdue"])
        self.assertEqual(row["due_state"], "overdue")
        self.assertTrue(row["ready"])

        created = self.pm.post(
            self.f.url("deliveries/"),
            {"batch": self.f.batch.id, "recipient": "Client A", "output_path": "s3://out/a"},
            format="json",
        )
        self.assertEqual(created.status_code, 201, created.data)
        self.assertFalse(created.data["is_on_time"])
        delivery_id = created.data["id"]

        # PUT không gửi batch → 200
        put_no_batch = self.pm.put(
            self.f.url(f"deliveries/{delivery_id}/"),
            {"recipient": "Client B", "output_path": "s3://out/b", "note": "n1", "client_feedback": "good"},
            format="json",
        )
        self.assertEqual(put_no_batch.status_code, 200, put_no_batch.data)
        self.assertEqual(put_no_batch.data["recipient"], "Client B")
        self.assertEqual(put_no_batch.data["batch"], self.f.batch.id)

        # PUT có kèm batch (kể cả batch khác) → batch chỉ đọc, không lỗi 400 và không đổi batch
        other_batch = Batch.objects.create(project=self.f.project, dataset=self.f.dataset, name="Other")
        put_with_batch = self.pm.put(
            self.f.url(f"deliveries/{delivery_id}/"),
            {"batch": other_batch.id, "recipient": "Client C", "output_path": "s3://out/c"},
            format="json",
        )
        self.assertEqual(put_with_batch.status_code, 200, put_with_batch.data)
        self.assertEqual(put_with_batch.data["batch"], self.f.batch.id)
        self.assertEqual(put_with_batch.data["recipient"], "Client C")

    def test_confirm_qc2_notifications_unpin_on_audit_finish_and_delivery(self):
        j1 = self.f.job(status=JobStatus.QC1_PASSED, annotator=self.f.ann1, frame_count=10)
        j2 = self.f.job(status=JobStatus.QC1_PASSED, annotator=self.f.ann2, frame_count=10)
        self.assertEqual(
            self.pm.post(self.f.url(f"batches/{self.f.batch.id}/confirm-qc2/"), {}, format="json").status_code,
            200,
        )
        # Đổi tên batch để kiểm tra unpin dựa trên FK batch không phụ thuộc tên
        self.f.batch.name = "Renamed Task"
        self.f.batch.save(update_fields=["name"])
        pinned = UserNotification.objects.filter(
            project=self.f.project,
            batch=self.f.batch,
            category=UserNotification.Category.REVIEW_NEEDED,
            action_url__contains="/qc2/",
            is_pinned_pending=True,
        )
        self.assertTrue(pinned.exists())

        s1 = AuditSample.objects.get(job=j1, result=AuditSample.Result.PENDING)
        s2 = AuditSample.objects.get(job=j2, result=AuditSample.Result.PENDING)
        self.assertEqual(self.qc2.post(self.f.url(f"audit-samples/{s1.id}/pass/"), {}, format="json").status_code, 200)
        # Còn s2 pending → vẫn ghim
        self.assertTrue(pinned.exists())
        self.assertEqual(self.qc2.post(self.f.url(f"audit-samples/{s2.id}/pass/"), {}, format="json").status_code, 200)
        # Hết mẫu pending & hết PENDING_QC2 → tự gỡ ghim thông báo confirm-qc2 và báo PM audit xong + sẵn sàng bàn giao
        self.assertFalse(pinned.exists())
        self.assertTrue(
            UserNotification.objects.filter(
                recipient=self.f.pm,
                project=self.f.project,
                batch=self.f.batch,
                category=UserNotification.Category.REVIEW_NEEDED,
                action_url__endswith="/delivery",
                is_pinned_pending=True,
            ).exists()
        )

        # Trường hợp còn thông báo ghim trên batch khác khi bàn giao → bàn giao cũng tự gỡ ghim
        b2 = Batch.objects.create(project=self.f.project, dataset=self.f.dataset, name="B2")
        self.f.job(batch=b2, status=JobStatus.APPROVED)
        n_b2 = UserNotification.objects.create(
            recipient=self.f.qc2,
            project=self.f.project,
            batch=b2,
            category=UserNotification.Category.REVIEW_NEEDED,
            title="Task B2 đã được xác nhận chuyển QC2",
            is_pinned_pending=True,
        )
        self.assertEqual(
            self.pm.post(
                self.f.url("deliveries/"),
                {"batch": b2.id, "recipient": "C", "output_path": "s3://b2"},
                format="json",
            ).status_code,
            201,
        )
        n_b2.refresh_from_db()
        self.assertFalse(n_b2.is_pinned_pending)

    def test_members_post_sets_no_store_and_handles_integrity_errors_cleanly(self):
        res = self.pm.post(
            self.f.url("members/"),
            {"full_name": "Lê Thị Mai", "username": "lemai01", "roles": ["annotator"]},
            format="json",
        )
        self.assertEqual(res.status_code, 201, res.data)
        self.assertEqual(res["Cache-Control"], "no-store")

        # Giả lập đụng độ username ở lớp DB khi race condition xảy ra
        with patch.object(User, "save", side_effect=IntegrityError("duplicate username")):
            dup = self.pm.post(
                self.f.url("members/"),
                {"full_name": "Lê Thị Mai", "username": "lemai_race", "roles": ["annotator"]},
                format="json",
            )
            self.assertEqual(dup.status_code, 400)

        # Auto-generated username thử lại qua savepoint khi đụng độ lần đầu
        real_save = User.save
        calls = {"n": 0}

        def save_fail_once(user_self, *args, **kwargs):
            if calls["n"] == 0:
                calls["n"] += 1
                raise IntegrityError("race")
            return real_save(user_self, *args, **kwargs)

        with patch.object(User, "save", autospec=True, side_effect=save_fail_once):
            retried = self.pm.post(
                self.f.url("members/"),
                {"full_name": "Phạm Văn An", "roles": ["annotator"]},
                format="json",
            )
            self.assertEqual(retried.status_code, 201, retried.data)
            self.assertEqual(retried["Cache-Control"], "no-store")

        # _sync_pms IntegrityError trả 400 thay vì 500
        with patch.object(RoleAssignment.objects, "get_or_create", side_effect=IntegrityError("fk")):
            other_pm = make_user("other_pm_err")
            RoleAssignment.objects.create(project=self.f.project, user=other_pm, role=Role.ANNOTATOR)
            err = self.pm.patch(
                reverse("project-detail", args=[self.f.project.id]),
                {"pm_ids": [self.f.pm.id, other_pm.id]},
                format="json",
            )
            self.assertEqual(err.status_code, 400)

    def test_locks_acquired_for_dataset_batch_settings_delivery_and_reset_password(self):
        with CaptureQueriesContext(connection) as q_ds:
            self.assertEqual(self.pm.post(self.f.url(f"datasets/{self.f.dataset.id}/lock/")).status_code, 200)
        self.assertTrue(any("projects_dataset" in q["sql"] and "FOR UPDATE" in q["sql"] for q in q_ds))
        self.assertEqual(self.pm.post(self.f.url(f"datasets/{self.f.dataset.id}/unlock/")).status_code, 200)

        self.f.job(status=JobStatus.ANNOTATING)
        with CaptureQueriesContext(connection) as q_batch_upd:
            self.assertEqual(
                self.pm.patch(
                    self.f.url(f"batches/{self.f.batch.id}/"),
                    {"deadline": "2026-12-05T00:00:00Z"},
                    format="json",
                ).status_code,
                200,
            )
        for_upd_batch = [q["sql"] for q in q_batch_upd if "FOR UPDATE" in q["sql"]]
        self.assertTrue(any("projects_batch" in s for s in for_upd_batch))
        self.assertTrue(any("jobs_job" in s for s in for_upd_batch))

        with CaptureQueriesContext(connection) as q_batch_lock:
            self.assertEqual(self.pm.post(self.f.url(f"batches/{self.f.batch.id}/lock/")).status_code, 200)
        self.assertTrue(any("projects_batch" in q["sql"] and "FOR UPDATE" in q["sql"] for q in q_batch_lock))
        self.assertEqual(self.pm.post(self.f.url(f"batches/{self.f.batch.id}/unlock/")).status_code, 200)

        with CaptureQueriesContext(connection) as q_settings:
            self.assertEqual(
                self.pm.patch(self.f.url("settings/"), {"sampling_rate": 25}, format="json").status_code,
                200,
            )
        self.assertTrue(any("projects_project" in q["sql"] and "FOR UPDATE" in q["sql"] for q in q_settings))

        with CaptureQueriesContext(connection) as q_reset:
            self.assertEqual(self.pm.post(self.f.url(f"members/{self.f.ann1.id}/reset-password/")).status_code, 200)
        self.assertTrue(any("accounts_user" in q["sql"] and "FOR UPDATE" in q["sql"] for q in q_reset))

        Job.objects.filter(batch=self.f.batch).update(status=JobStatus.APPROVED)
        with CaptureQueriesContext(connection) as q_del:
            self.assertEqual(
                self.pm.post(
                    self.f.url("deliveries/"),
                    {"batch": self.f.batch.id, "recipient": "Client", "output_path": "s3://p"},
                    format="json",
                ).status_code,
                201,
            )
        del_locks = [q["sql"] for q in q_del if "FOR UPDATE" in q["sql"]]
        self.assertGreaterEqual(len(del_locks), 3)
        self.assertIn("projects_dataset", del_locks[0])
        self.assertIn("projects_batch", del_locks[1])
        self.assertIn("jobs_job", del_locks[2])

    def test_project_serializer_id_oracles_uniform_for_foreign_and_missing_ids(self):
        other = ProjectFixture(name="proj_oracle")
        other_team = Team.objects.create(project=other.project, name="Other Team")
        foreign_team_id = other_team.id
        missing_team_id = foreign_team_id + 99999
        foreign_batch_id = other.batch.id
        missing_batch_id = foreign_batch_id + 99999

        # CreateMemberSerializer.team
        r_f_mem = self.pm.post(
            self.f.url("members/"),
            {"full_name": "Oracle A", "roles": [Role.ANNOTATOR], "team": foreign_team_id},
            format="json",
        )
        r_m_mem = self.pm.post(
            self.f.url("members/"),
            {"full_name": "Oracle B", "roles": [Role.ANNOTATOR], "team": missing_team_id},
            format="json",
        )
        self.assertEqual(r_f_mem.status_code, 400)
        self.assertEqual(r_m_mem.status_code, 400)
        self.assertEqual(r_f_mem.data, r_m_mem.data)

        # BatchSerializer.team
        r_f_batch = self.pm.patch(self.f.url(f"batches/{self.f.batch.id}/"), {"team": foreign_team_id}, format="json")
        r_m_batch = self.pm.patch(self.f.url(f"batches/{self.f.batch.id}/"), {"team": missing_team_id}, format="json")
        self.assertEqual(r_f_batch.status_code, 400)
        self.assertEqual(r_m_batch.status_code, 400)
        self.assertEqual(r_f_batch.data, r_m_batch.data)

        # AnnouncementSerializer.target_team
        r_f_ann = self.pm.post(
            self.f.url("announcements/"),
            {"content": "Thong bao", "target_team": foreign_team_id},
            format="json",
        )
        r_m_ann = self.pm.post(
            self.f.url("announcements/"),
            {"content": "Thong bao", "target_team": missing_team_id},
            format="json",
        )
        self.assertEqual(r_f_ann.status_code, 400)
        self.assertEqual(r_m_ann.status_code, 400)
        self.assertEqual(r_f_ann.data, r_m_ann.data)

        # DeliverySerializer.batch
        r_f_del = self.pm.post(
            self.f.url("deliveries/"),
            {"batch": foreign_batch_id, "recipient": "Client", "output_path": "s3://out"},
            format="json",
        )
        r_m_del = self.pm.post(
            self.f.url("deliveries/"),
            {"batch": missing_batch_id, "recipient": "Client", "output_path": "s3://out"},
            format="json",
        )
        self.assertEqual(r_f_del.status_code, 400)
        self.assertEqual(r_m_del.status_code, 400)
        self.assertEqual(r_f_del.data, r_m_del.data)

    def test_batch_update_rejects_locked_or_delivered_batch_and_locked_dataset(self):
        self.f.batch.status = DataStatus.LOCKED
        self.f.batch.save(update_fields=["status"])
        res_locked = self.pm.patch(
            self.f.url(f"batches/{self.f.batch.id}/"),
            {"deadline": "2026-12-10T00:00:00Z"},
            format="json",
        )
        self.assertEqual(res_locked.status_code, 400)

        self.f.batch.status = DataStatus.DELIVERED
        self.f.batch.save(update_fields=["status"])
        res_delivered = self.pm.patch(
            self.f.url(f"batches/{self.f.batch.id}/"),
            {"deadline": "2026-12-10T00:00:00Z"},
            format="json",
        )
        self.assertEqual(res_delivered.status_code, 400)

        self.f.batch.status = DataStatus.ACTIVE
        self.f.batch.save(update_fields=["status"])
        self.f.dataset.status = DataStatus.LOCKED
        self.f.dataset.save(update_fields=["status"])
        res_ds_locked = self.pm.patch(
            self.f.url(f"batches/{self.f.batch.id}/"),
            {"deadline": "2026-12-10T00:00:00Z"},
            format="json",
        )
        self.assertEqual(res_ds_locked.status_code, 400)

    def test_batch_ready_for_qc2_confirm_reflects_issue_gate(self):
        self.f.project.issue_gate_enabled = True
        self.f.project.save(update_fields=["issue_gate_enabled"])
        job = self.f.job(status=JobStatus.QC1_PASSED)

        issue = JobIssue.objects.create(
            project=self.f.project,
            job=job,
            cvat_issue_id=9001,
            frame_number=0,
            defect_code="LBL-01",
            severity=Severity.MAJOR,
            source=JobIssue.Source.MANUAL,
            author_stage=JobIssue.AuthorStage.QC1,
            status=JobIssue.Status.OPEN,
            authority_status=JobIssue.AuthorityStatus.VALID,
        )

        res_blocked = self.pm.get(self.f.url(f"batches/{self.f.batch.id}/"))
        self.assertEqual(res_blocked.status_code, 200)
        self.assertFalse(res_blocked.data["ready_for_qc2_confirm"])

        res_list_blocked = self.pm.get(self.f.url("batches/"))
        self.assertEqual(res_list_blocked.status_code, 200)
        row = next(b for b in res_list_blocked.data if b["id"] == self.f.batch.id)
        self.assertFalse(row["ready_for_qc2_confirm"])

        issue.status = JobIssue.Status.RESOLVED
        issue.save(update_fields=["status"])

        res_ready = self.pm.get(self.f.url(f"batches/{self.f.batch.id}/"))
        self.assertEqual(res_ready.status_code, 200)
        self.assertTrue(res_ready.data["ready_for_qc2_confirm"])

    def test_dataset_retrieve_update_labels_and_batch_lock_note(self):
        # Retrieve & overflow PK -> 404
        res_get = self.pm.get(self.f.url(f"datasets/{self.f.dataset.id}/"))
        self.assertEqual(res_get.status_code, 200)
        self.assertEqual(res_get.data["id"], self.f.dataset.id)
        self.assertEqual(self.pm.get(self.f.url("datasets/9999999999999/")).status_code, 404)

        # Partial update active dataset records ActivityLog
        res_patch = self.pm.patch(
            self.f.url(f"datasets/{self.f.dataset.id}/"),
            {"description": "Dataset lidar 2026"},
            format="json",
        )
        self.assertEqual(res_patch.status_code, 200, res_patch.data)
        self.assertEqual(res_patch.data["description"], "Dataset lidar 2026")
        self.assertTrue(
            ActivityLog.objects.filter(
                project=self.f.project,
                action="dataset.update",
                after={"description": "Dataset lidar 2026"},
            ).exists()
        )

        # Labels endpoint when unlinked vs linked
        res_unlinked = self.pm.get(self.f.url(f"datasets/{self.f.dataset.id}/labels/"))
        self.assertEqual(res_unlinked.status_code, 200)
        self.assertEqual(res_unlinked.data["labels"], [])

        self.f.dataset.cvat_project_id = 321
        self.f.dataset.save(update_fields=["cvat_project_id"])
        with patch("projects.views.data.dataset_labels", return_value=[{"id": 1, "name": "Car", "color": "#ff0000"}]):
            res_labels = self.pm.get(self.f.url(f"datasets/{self.f.dataset.id}/labels/"))
        self.assertEqual(res_labels.status_code, 200)
        self.assertEqual(res_labels.data["labels"], [{"id": 1, "name": "Car", "color": "#ff0000"}])

        # Locked dataset rejects update
        self.f.dataset.status = DataStatus.LOCKED
        self.f.dataset.save(update_fields=["status"])
        res_locked = self.pm.patch(
            self.f.url(f"datasets/{self.f.dataset.id}/"),
            {"description": "Should fail"},
            format="json",
        )
        self.assertEqual(res_locked.status_code, 400)

        # Batch lock/unlock records note in ActivityLog
        res_lock = self.pm.post(
            self.f.url(f"batches/{self.f.batch.id}/lock/"),
            {"note": "Tạm dừng kiểm tra dữ liệu"},
            format="json",
        )
        self.assertEqual(res_lock.status_code, 200)
        self.assertTrue(
            ActivityLog.objects.filter(
                project=self.f.project,
                action="batch.lock",
                note="Tạm dừng kiểm tra dữ liệu",
            ).exists()
        )

    def test_permission_matrix_dataset_retrieve_cvat_sync_and_viewset_guards(self):
        ann1_client = self.f.client(self.f.ann1)
        outsider = self.f.client(make_user("matrix_outsider"))
        # PermissionMatrixView: project members allowed (Cap.VIEW_PROJECT), outsiders get 404
        self.assertEqual(self.pm.get(self.f.url("permission-matrix/")).status_code, 200)
        self.assertEqual(ann1_client.get(self.f.url("permission-matrix/")).status_code, 200)
        self.assertEqual(outsider.get(self.f.url("permission-matrix/")).status_code, 404)

        # DatasetViewSet.retrieve + invalid pk -> 404
        self.assertEqual(self.pm.get(self.f.url(f"datasets/{self.f.dataset.id}/")).status_code, 200)
        self.assertEqual(self.pm.patch(self.f.url("deliveries/not-an-id/"), {}, format="json").status_code, 404)
        self.assertEqual(self.pm.get(self.f.url("activity/not-an-id/")).status_code, 404)

        # ProjectCvatSyncView sanitizes internal CVAT URL on 502 and blocks non-PM
        self.assertEqual(ann1_client.post(self.f.url("cvat-sync/"), {}, format="json").status_code, 403)
        from cvat_integration.client import CvatError

        with patch("projects.views.organizations.sync_organization", side_effect=CvatError("Loi tai http://10.88.1.9:8080/api token=abc123")):
            err_res = self.pm.post(self.f.url("cvat-sync/"), {"count_objects": False}, format="json")
        self.assertEqual(err_res.status_code, 502)
        self.assertNotIn("10.88.1.9", err_res.data["detail"])
        self.assertNotIn("abc123", err_res.data["detail"])

        # MarkNotificationsReadView rejects non-mapping JSON and hides non-visible team announcements
        self.assertEqual(ann1_client.post(self.f.url("notifications/mark-read/"), ["bad"], format="json").status_code, 400)
        team_qc = Team.objects.create(project=self.f.project, name="Team QC")
        hidden_ann = Announcement.objects.create(
            project=self.f.project,
            sender=self.f.pm,
            target_team=team_qc,
            content="Noi bo QC",
        )
        mark_hidden = ann1_client.post(
            self.f.url("notifications/mark-read/"),
            {"notification_id": f"ann-{hidden_ann.id}"},
            format="json",
        )
        self.assertEqual(mark_hidden.status_code, 200)
        self.assertEqual(mark_hidden.data["updated"], 0)
        team_qc.delete()
        self.assertFalse(Announcement.objects.filter(pk=hidden_ann.pk).exists())

    def test_delivery_retrieve_reopen_redeliver_and_dh07_single_count(self):
        from datetime import timedelta

        from django.utils import timezone

        from jobs.models import JobStatus
        from projects.models import Delivery, UserNotification

        now = timezone.now()
        self.f.batch.deadline = now + timedelta(days=2)
        self.f.batch.qc2_confirmed_by = self.f.pm
        self.f.batch.qc2_confirmed_at = now
        self.f.batch.save(update_fields=["deadline", "qc2_confirmed_by", "qc2_confirmed_at"])
        j1 = self.f.job(status=JobStatus.APPROVED, annotator=self.f.ann1, qc1_reviewer=self.f.qc1, object_count=40)
        j2 = self.f.job(status=JobStatus.APPROVED, annotator=self.f.ann2, qc1_reviewer=self.f.qc1, object_count=30)

        created = self.pm.post(
            self.f.url("deliveries/"),
            {"batch": self.f.batch.id, "recipient": "Client A", "output_path": "s3://out/v1"},
            format="json",
        )
        self.assertEqual(created.status_code, 201, created.data)
        d1_id = created.data["id"]

        # GET /deliveries/{pk}/ works for PM/QC2, 403 for annotator, 404 for outsider
        detail = self.pm.get(self.f.url(f"deliveries/{d1_id}/"))
        self.assertEqual(detail.status_code, 200)
        self.assertFalse(detail.data["is_reopened"])
        self.assertEqual(self.f.client(self.f.ann1).get(self.f.url(f"deliveries/{d1_id}/")).status_code, 403)
        self.assertEqual(self.f.client(make_user("del_outsider")).get(self.f.url(f"deliveries/{d1_id}/")).status_code, 404)

        # Partial reopen: only j1 returns to REWORK, j2 returns to APPROVED so batch can re-deliver
        other_batch = Batch.objects.create(project=self.f.project, dataset=self.f.dataset, name="Other")
        foreign_job = self.f.job(batch=other_batch, status=JobStatus.APPROVED, annotator=self.f.ann1)
        bad_reopen = self.pm.post(
            self.f.url(f"deliveries/{d1_id}/reopen/"),
            {"reason": "Fix box", "job_ids": [foreign_job.id]},
            format="json",
        )
        self.assertEqual(bad_reopen.status_code, 400)

        reopened = self.pm.post(
            self.f.url(f"deliveries/{d1_id}/reopen/"),
            {"reason": "Khách hàng báo lệch khung", "job_ids": [j1.id]},
            format="json",
        )
        self.assertEqual(reopened.status_code, 200, reopened.data)
        self.assertTrue(reopened.data["is_reopened"])
        self.assertEqual(reopened.data["reopen_reason"], "Khách hàng báo lệch khung")
        self.f.batch.refresh_from_db()
        j1.refresh_from_db()
        j2.refresh_from_db()
        self.assertEqual(self.f.batch.status, DataStatus.ACTIVE)
        self.assertIsNotNone(self.f.batch.qc2_confirmed_at)
        self.assertEqual((j1.status, j1.rework_round, j1.total_rework_rounds), (JobStatus.REWORK, 1, 1))
        self.assertEqual(j2.status, JobStatus.APPROVED)
        self.assertTrue(ActivityLog.objects.filter(project=self.f.project, action="delivery.reopen").exists())
        self.assertTrue(
            UserNotification.objects.filter(
                recipient=self.f.ann1, job=j1, category=UserNotification.Category.REWORK
            ).exists()
        )

        # Double reopen blocked
        self.assertEqual(
            self.pm.post(self.f.url(f"deliveries/{d1_id}/reopen/"), {"reason": "Again"}, format="json").status_code,
            400,
        )

        # Re-deliver once j1 is approved again (partial unique index permits second delivery row)
        j1.status = JobStatus.APPROVED
        j1.save(update_fields=["status"])
        d2 = self.pm.post(
            self.f.url("deliveries/"),
            {"batch": self.f.batch.id, "recipient": "Client A", "output_path": "s3://out/v2"},
            format="json",
        )
        self.assertEqual(d2.status_code, 201, d2.data)
        self.assertEqual(Delivery.objects.filter(batch=self.f.batch).count(), 2)
        self.assertEqual(Delivery.objects.filter(batch=self.f.batch, reopened_at__isnull=True).count(), 1)

        # DH07 counts active delivery only once (not double-counted by historical reopened delivery)
        ov = self.pm.get(self.f.url("overview/")).data
        self.assertEqual(ov["metrics"]["delivery_on_time_rate"]["due_deliveries"], 1)
        self.assertEqual(ov["metrics"]["delivery_on_time_rate"]["on_time_deliveries"], 1)

    def test_member_offboard_blocks_open_work_and_deactivates_only_when_no_other_orgs(self):
        from accounts.models import Role, RoleAssignment
        from jobs.models import JobStatus
        from quality.qc2 import ensure_qc2_sample
        from teams.models import TeamMember

        team = Team.objects.create(project=self.f.project, name="Offboard Team")
        TeamMember.objects.create(team=team, user=self.f.ann1)
        open_job = self.f.job(status=JobStatus.ANNOTATING, annotator=self.f.ann1)

        # Blocked when holding open annotation job, self-offboard, or PM
        self.assertEqual(self.pm.post(self.f.url(f"members/{self.f.ann1.id}/offboard/"), {}, format="json").status_code, 400)
        self.assertEqual(self.pm.post(self.f.url(f"members/{self.f.pm.id}/offboard/"), {}, format="json").status_code, 400)

        # Clear open job -> single-org member offboarded and globally deactivated
        open_job.status = JobStatus.APPROVED
        open_job.save(update_fields=["status"])
        prev_ver = self.f.ann1.token_version
        res_single = self.pm.post(self.f.url(f"members/{self.f.ann1.id}/offboard/"), {}, format="json")
        self.assertEqual(res_single.status_code, 200, res_single.data)
        self.assertTrue(res_single.data["deactivated_globally"])
        self.f.ann1.refresh_from_db()
        self.assertFalse(self.f.ann1.is_active)
        self.assertEqual(self.f.ann1.token_version, prev_ver + 1)
        self.assertFalse(RoleAssignment.objects.filter(project=self.f.project, user=self.f.ann1).exists())
        self.assertFalse(TeamMember.objects.filter(team__project=self.f.project, user=self.f.ann1).exists())
        self.assertTrue(ActivityLog.objects.filter(project=self.f.project, action="member.offboard").exists())

        # Multi-org member stays active globally after offboarding from project 1
        other_project = Project.objects.create(name="Org 2", created_by=self.f.pm)
        RoleAssignment.objects.create(project=other_project, user=self.f.ann2, role=Role.ANNOTATOR)
        res_multi = self.pm.post(self.f.url(f"members/{self.f.ann2.id}/offboard/"), {}, format="json")
        self.assertEqual(res_multi.status_code, 200, res_multi.data)
        self.assertFalse(res_multi.data["deactivated_globally"])
        self.f.ann2.refresh_from_db()
        self.assertTrue(self.f.ann2.is_active)

        # Removing PM via pm_ids is blocked when PM holds pending QC2 sample without direct Role.QC2
        pm2 = make_user("pm_with_qc2", Role.PROJECT_MANAGER, project=self.f.project)
        qc2_job = self.f.job(status=JobStatus.PENDING_QC2, annotator=self.f.ann1, frame_count=5)
        sample = ensure_qc2_sample(qc2_job)
        assert sample is not None
        sample.auditor = pm2
        sample.save(update_fields=["auditor"])
        res_pm_rm = self.pm.patch(f"/api/projects/{self.f.project.id}/", {"pm_ids": [self.f.pm.id]}, format="json")
        self.assertEqual(res_pm_rm.status_code, 400)

    def test_cl12_delivery_gate_deadlines_dataset_readiness_batch_unlock_and_outbox_retry(self):
        from datetime import timedelta
        from decimal import Decimal

        from django.utils import timezone

        from cvat_integration.models import CvatAssigneeOutbox
        from jobs.models import JobStatus
        from quality.models import AuditSample, ErrorVerdict, ReviewError, ReviewStage, Severity
        from quality.qc2 import ensure_qc2_sample

        now = timezone.now()
        # Project & Dataset deadlines + overdue status
        past = (now - timedelta(hours=4)).isoformat().replace("+00:00", "Z")
        res_proj = self.pm.patch(f"/api/projects/{self.f.project.id}/", {"deadline": past}, format="json")
        self.assertEqual(res_proj.status_code, 200, res_proj.data)
        self.assertTrue(res_proj.data["is_overdue"])
        self.assertEqual(res_proj.data["due_state"], "overdue")

        res_ds = self.pm.patch(self.f.url(f"datasets/{self.f.dataset.id}/"), {"deadline": past}, format="json")
        self.assertEqual(res_ds.status_code, 200, res_ds.data)
        self.assertTrue(res_ds.data["is_overdue"])

        # Wave 1: unlocking Batch under LOCKED Dataset returns 400
        self.f.batch.status = DataStatus.LOCKED
        self.f.batch.save(update_fields=["status"])
        self.f.dataset.status = DataStatus.LOCKED
        self.f.dataset.save(update_fields=["status"])
        self.assertEqual(self.pm.post(self.f.url(f"batches/{self.f.batch.id}/unlock/"), {}, format="json").status_code, 400)
        self.f.dataset.status = DataStatus.ACTIVE
        self.f.dataset.save(update_fields=["status"])
        self.assertEqual(self.pm.post(self.f.url(f"batches/{self.f.batch.id}/unlock/"), {}, format="json").status_code, 200)

        # CL12 delivery gate: latest AuditSample breaches threshold -> blocks delivery and Dataset ready_for_delivery
        self.f.project.quality_cl_threshold = Decimal("95.00")
        self.f.project.defect_rate_threshold = Decimal("5.00")
        self.f.project.save(update_fields=["quality_cl_threshold", "defect_rate_threshold"])

        job = self.f.job(status=JobStatus.PENDING_QC2, annotator=self.f.ann1, frame_count=10, cvat_job_id=9510)
        s0 = ensure_qc2_sample(job)
        assert s0 is not None
        s0.result = AuditSample.Result.REJECT
        s0.checked_object_count = 10
        s0.reviewed_by = self.f.qc2
        s0.reviewed_at = now
        s0.save(update_fields=["result", "checked_object_count", "reviewed_by", "reviewed_at"])
        ReviewError.objects.create(
            job=job,
            audit_sample=s0,
            stage=ReviewStage.QC2,
            rework_round=0,
            category=self.f.category,
            frame_number=s0.frames[0],
            cvat_object_id=1,
            severity=Severity.MAJOR,
            verdict=ErrorVerdict.FAIL,
        )
        job.status = JobStatus.APPROVED
        job.save(update_fields=["status"])

        cands_fail = self.pm.get(self.f.url("deliveries/candidates/")).data
        row_fail = next(r for r in cands_fail if r["batch"] == self.f.batch.id)
        self.assertEqual(row_fail["cl12_status"], "fail")
        self.assertEqual(row_fail["cl12_measured_samples"], 1)
        self.assertEqual(row_fail["cl12_total_samples"], 1)
        self.assertEqual(row_fail["cl12_coverage_pct"], 100.0)
        self.assertFalse(row_fail["ready"])
        self.assertEqual(
            self.pm.post(
                self.f.url("deliveries/"),
                {"batch": self.f.batch.id, "recipient": "Client", "output_path": "s3://x"},
                format="json",
            ).status_code,
            400,
        )
        ds_not_ready = self.pm.get(self.f.url(f"datasets/{self.f.dataset.id}/")).data
        self.assertFalse(ds_not_ready["ready_for_delivery"])
        self.assertEqual(ds_not_ready["delivery_status"], "in_progress")

        # After rework round 1 passes with 10/10 clean objects, latest sample passes CL12 -> delivery succeeds!
        job.rework_round = 1
        job.total_rework_rounds = 1
        job.status = JobStatus.PENDING_QC2
        job.save(update_fields=["rework_round", "total_rework_rounds", "status"])
        s1 = ensure_qc2_sample(job)
        assert s1 is not None
        s1.result = AuditSample.Result.PASS
        s1.checked_object_count = 10
        s1.reviewed_by = self.f.qc2
        s1.reviewed_at = now + timedelta(minutes=5)
        s1.save(update_fields=["result", "checked_object_count", "reviewed_by", "reviewed_at"])
        job.status = JobStatus.APPROVED
        job.save(update_fields=["status"])

        ds_ready = self.pm.get(self.f.url(f"datasets/{self.f.dataset.id}/")).data
        self.assertTrue(ds_ready["ready_for_delivery"])
        self.assertEqual(ds_ready["delivery_status"], "ready")
        res_del = self.pm.post(
            self.f.url("deliveries/"),
            {"batch": self.f.batch.id, "recipient": "Client", "output_path": "s3://ok"},
            format="json",
        )
        self.assertEqual(res_del.status_code, 201, res_del.data)
        self.assertEqual(
            self.pm.get(self.f.url(f"datasets/{self.f.dataset.id}/")).data["delivery_status"],
            "delivered",
        )

        # PM CVAT outbox dead-letter view & retry (including when job already has a PENDING row)
        dead_row = CvatAssigneeOutbox.objects.create(
            project=self.f.project,
            job=job,
            cvat_job_id=9510,
            target_holder=self.f.ann1,
            target_cvat_user_id=101,
            status=CvatAssigneeOutbox.Status.DEAD,
            attempts=10,
            last_error="503 timeout",
        )
        outbox_get = self.pm.get(self.f.url("cvat-outbox/"))
        self.assertEqual(outbox_get.status_code, 200)
        self.assertEqual(outbox_get.data["dead_count"], 1)
        ov = self.pm.get(self.f.url("overview/")).data
        self.assertEqual(ov["freshness"]["dead_outbox_count"], 1)
        self.assertEqual(ov["metrics"]["qc_unit_progress"]["status"], "unavailable")
        self.assertEqual(ov["metrics"]["preprocessing_progress"]["status"], "unavailable")

        with patch("projects.views.organizations.drain_cvat_outbox_quietly"):
            retry_res = self.pm.post(self.f.url("cvat-outbox/retry/"), {}, format="json")
        self.assertEqual(retry_res.status_code, 200, retry_res.data)
        self.assertEqual(retry_res.data["retried"], 1)
        dead_row.refresh_from_db()
        self.assertEqual((dead_row.status, dead_row.attempts), (CvatAssigneeOutbox.Status.PENDING, 0))


class Worker3ProjectRegressionTests(TestCase):
    """Hồi quy cho Opt-in pagination, offboard lock order, PM sync/audit, sync timeout, delivery reopen & notifications."""

    def setUp(self) -> None:
        self.f = ProjectFixture("W3P")
        self.pm = self.f.client(self.f.pm)

    def test_optional_pagination_for_batches_deliveries_and_teams(self) -> None:
        Batch.objects.create(project=self.f.project, dataset=self.f.dataset, name="B2")
        Team.objects.create(project=self.f.project, name="T1")
        Team.objects.create(project=self.f.project, name="T2")
        b2 = Batch.objects.get(project=self.f.project, name="B2")
        self.f.job(batch=self.f.batch, status=JobStatus.APPROVED)
        self.f.job(batch=b2, status=JobStatus.APPROVED)
        self.pm.post(
            self.f.url("deliveries/"),
            {"batch": self.f.batch.id, "recipient": "C1", "output_path": "s3://1"},
            format="json",
        )
        self.pm.post(
            self.f.url("deliveries/"),
            {"batch": b2.id, "recipient": "C2", "output_path": "s3://2"},
            format="json",
        )

        for ep in ("batches/", "deliveries/", "teams/"):
            plain = self.pm.get(self.f.url(ep))
            self.assertEqual(plain.status_code, 200)
            self.assertIsInstance(plain.data, list)
            self.assertEqual(len(plain.data), 2)

            paged = self.pm.get(self.f.url(f"{ep}?page=1&page_size=1"))
            self.assertEqual(paged.status_code, 200)
            self.assertEqual(paged.data["count"], 2)
            self.assertEqual(len(paged.data["results"]), 1)

            sized = self.pm.get(self.f.url(f"{ep}?page_size=1"))
            self.assertEqual(sized.status_code, 200)
            self.assertEqual(sized.data["count"], 2)
            self.assertEqual(len(sized.data["results"]), 1)

        # Custom actions still return lists cleanly
        self.assertIsInstance(self.pm.get(self.f.url("deliveries/candidates/")).data, list)
        self.assertIsInstance(self.pm.get(self.f.url("teams/workload/")).data, list)

    def test_offboard_and_role_remove_lock_order_audit_sample_then_job_then_user(self) -> None:
        from quality.qc2 import ensure_qc2_sample

        qc2_extra = make_user("qc2_lock_ord", Role.QC2, Role.QC1, project=self.f.project)
        job = self.f.job(status=JobStatus.PENDING_QC2, annotator=self.f.ann1, frame_count=5)
        sample = ensure_qc2_sample(job)
        assert sample is not None
        sample.auditor = qc2_extra
        sample.save(update_fields=["auditor"])

        with CaptureQueriesContext(connection) as ctx_del:
            res_del = self.pm.delete(self.f.url(f"members/{qc2_extra.id}/roles/qc2/"))
        self.assertEqual(res_del.status_code, 400)
        locks_del = [q["sql"] for q in ctx_del if "FOR UPDATE" in q["sql"]]
        self.assertGreaterEqual(len(locks_del), 3)
        self.assertIn("quality_auditsample", locks_del[0])
        self.assertIn("jobs_job", locks_del[1])
        self.assertIn("accounts_user", locks_del[2])

        with CaptureQueriesContext(connection) as ctx_off:
            res_off = self.pm.post(self.f.url(f"members/{qc2_extra.id}/offboard/"), {}, format="json")
        self.assertEqual(res_off.status_code, 400)
        locks_off = [q["sql"] for q in ctx_off if "FOR UPDATE" in q["sql"]]
        self.assertGreaterEqual(len(locks_off), 3)
        self.assertIn("quality_auditsample", locks_off[0])
        self.assertIn("jobs_job", locks_off[1])
        self.assertIn("accounts_user", locks_off[2])

    def test_pm_sync_preserves_existing_staff_pm_blocks_removal_and_logs_project_update_diff(self) -> None:
        staff_pm = User.objects.create_user("staff_pm", password="pw", is_staff=True)
        RoleAssignment.objects.create(project=self.f.project, user=staff_pm, role=Role.PROJECT_MANAGER)
        staff_ann = User.objects.create_user("staff_ann", password="pw", is_staff=True)
        RoleAssignment.objects.create(project=self.f.project, user=staff_ann, role=Role.ANNOTATOR)
        prev_ver = staff_pm.token_version

        # Non-superuser PM keeping staff_pm in pm_ids succeeds and updates fields with full before/after audit log
        ok = self.pm.patch(
            reverse("project-detail", args=[self.f.project.id]),
            {
                "name": "Updated Org",
                "description": "New desc",
                "max_rework_rounds": 4,
                "escalation_policy": "warn_only",
                "annotator_wip_limit": 7,
                "pm_ids": [self.f.pm.id, staff_pm.id],
            },
            format="json",
        )
        self.assertEqual(ok.status_code, 200, ok.data)
        log = ActivityLog.objects.filter(project=self.f.project, action="project.update").latest("id")
        assert log.before is not None and log.after is not None
        self.assertEqual(log.before["name"], "W3P")
        self.assertEqual(log.after["name"], "Updated Org")
        self.assertEqual(log.before["max_rework_rounds"], 2)
        self.assertEqual(log.after["max_rework_rounds"], 4)
        self.assertEqual(log.before["escalation_policy"], "block")
        self.assertEqual(log.after["escalation_policy"], "warn_only")
        self.assertEqual(log.before["annotator_wip_limit"], 2)
        self.assertEqual(log.after["annotator_wip_limit"], 7)
        self.assertEqual(log.after["pm_ids"], sorted([self.f.pm.id, staff_pm.id]))

        # Removing staff_pm as non-superuser PM is blocked (400) and token_version is untouched
        blocked_rm = self.pm.patch(
            reverse("project-detail", args=[self.f.project.id]),
            {"pm_ids": [self.f.pm.id]},
            format="json",
        )
        self.assertEqual(blocked_rm.status_code, 400)
        staff_pm.refresh_from_db()
        self.assertEqual(staff_pm.token_version, prev_ver)
        self.assertTrue(
            RoleAssignment.objects.filter(project=self.f.project, user=staff_pm, role=Role.PROJECT_MANAGER).exists()
        )

        # Promoting staff_ann (who is NOT a PM) is still blocked
        blocked_promo = self.pm.patch(
            reverse("project-detail", args=[self.f.project.id]),
            {"pm_ids": [self.f.pm.id, staff_pm.id, staff_ann.id]},
            format="json",
        )
        self.assertEqual(blocked_promo.status_code, 400)

    def test_cvat_sync_view_passes_timeout_seconds_and_tolerates_legacy_mocks(self) -> None:
        seen_kwargs: list[dict[str, Any]] = []

        def fake_sync_with_timeout(project: Any, *, actor: Any = None, count_objects: bool = False, timeout_seconds: float | None = None) -> dict[str, Any]:
            seen_kwargs.append({"count_objects": count_objects, "timeout_seconds": timeout_seconds})
            return {"ok": True}

        with patch("projects.views.organizations.sync_organization", side_effect=fake_sync_with_timeout):
            res = self.pm.post(self.f.url("cvat-sync/"), {"count_objects": True}, format="json")
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(seen_kwargs, [{"count_objects": True, "timeout_seconds": 90.0}])

        # Legacy 3-param mock lambda without timeout_seconds also works cleanly
        with patch("projects.views.organizations.sync_organization", lambda p, actor=None, count_objects=False: {"ok": "legacy"}):
            res_legacy = self.pm.post(self.f.url("cvat-sync/"), {"count_objects": False}, format="json")
        self.assertEqual(res_legacy.status_code, 200, res_legacy.data)

    def test_delivery_reopen_sets_rework_scope_logs_other_jobs_and_clears_inactive_annotator(self) -> None:
        from jobs.models import ReworkScope

        inactive_ann = make_user("inactive_reopen_ann", Role.ANNOTATOR, project=self.f.project)
        j1 = self.f.job(status=JobStatus.APPROVED, annotator=inactive_ann)
        j2 = self.f.job(status=JobStatus.APPROVED, annotator=self.f.ann2)
        deliv = self.pm.post(
            self.f.url("deliveries/"),
            {"batch": self.f.batch.id, "recipient": "Client", "output_path": "s3://out"},
            format="json",
        ).data
        inactive_ann.is_active = False
        inactive_ann.save(update_fields=["is_active"])

        with patch("projects.views.deliveries.schedule_assignee_push"):
            reopen_res = self.pm.post(
                self.f.url(f"deliveries/{deliv['id']}/reopen/"),
                {"reason": "Full rework needed", "job_ids": [j1.id], "rework_scope": ReworkScope.FULL},
                format="json",
            )
        self.assertEqual(reopen_res.status_code, 200, reopen_res.data)
        j1.refresh_from_db()
        j2.refresh_from_db()
        self.assertIsNone(j1.annotator)
        self.assertEqual(j1.rework_scope, ReworkScope.FULL)
        self.assertEqual(j2.status, JobStatus.APPROVED)

        j1_log = ActivityLog.objects.filter(job=j1, action="job.status").latest("id")
        assert j1_log.after is not None
        self.assertTrue(j1_log.after["annotator_cleared_inactive"])
        j2_log = ActivityLog.objects.filter(job=j2, action="job.status").latest("id")
        self.assertEqual(j2_log.before, {"status": JobStatus.DELIVERED})
        self.assertEqual(
            j2_log.after,
            {"status": JobStatus.APPROVED, "event": "delivery.reopen", "delivery_id": deliv["id"]},
        )
        self.assertTrue(
            UserNotification.objects.filter(
                recipient=self.f.pm,
                job=j1,
                category=UserNotification.Category.ASSIGNED,
                is_pinned_pending=True,
            ).exists()
        )
        self.assertFalse(UserNotification.objects.filter(recipient=inactive_ann, job=j1).exists())

    def test_notifications_keep_all_unread_pinned_above_50_and_dedupe_batch_ready(self) -> None:
        from projects.notifications import notify_batch_ready_for_qc2

        for idx in range(52):
            UserNotification.objects.create(
                recipient=self.f.pm,
                project=self.f.project,
                title=f"Pinned #{idx}",
                is_pinned_pending=True,
                is_read=False,
            )
        for idx in range(5):
            UserNotification.objects.create(
                recipient=self.f.pm,
                project=self.f.project,
                title=f"Normal #{idx}",
                is_pinned_pending=False,
                is_read=False,
            )
        feed = self.pm.get(self.f.url("notifications/"))
        self.assertEqual(feed.status_code, 200)
        self.assertEqual(len(feed.data["items"]), 52)
        self.assertTrue(all(item["is_pinned_pending"] for item in feed.data["items"]))

        # notify_batch_ready_for_qc2 skips duplicates and returns [] when qc2_confirmed_at is set
        self.f.job(status=JobStatus.QC1_PASSED, annotator=self.f.ann1)
        first = notify_batch_ready_for_qc2(self.f.project, self.f.batch, actor=self.f.qc1)
        second = notify_batch_ready_for_qc2(self.f.project, self.f.batch, actor=self.f.qc1)
        self.assertEqual(len(first), 1)
        self.assertEqual(len(second), 0)

        self.f.batch.qc2_confirmed_at = timezone.now()
        self.f.batch.save(update_fields=["qc2_confirmed_at"])
        UserNotification.objects.filter(batch=self.f.batch).delete()
        after_confirm = notify_batch_ready_for_qc2(self.f.project, self.f.batch, actor=self.f.qc1)
        self.assertEqual(after_confirm, [])


class NotificationMatrixUpdateTests(TestCase):
    """Kiểm thử toàn diện các sự kiện thông báo cập nhật (#1–#10, #12–#14), đồng bộ CVAT và /alerts/ hợp nhất."""

    def setUp(self) -> None:
        self.f = ProjectFixture()
        self.pm = self.f.client(self.f.pm)
        self.ann1 = self.f.client(self.f.ann1)
        self.ann2 = self.f.client(self.f.ann2)
        self.qc1 = self.f.client(self.f.qc1)
        self.qc2 = self.f.client(self.f.qc2)

    def test_reassignment_and_revocation_notify_both_old_and_new_assignees_with_reason(self) -> None:
        qc2_b = make_user("qc2_second", Role.QC2, project=self.f.project)
        due = timezone.now() + timedelta(days=2)
        job = self.f.job(
            status=JobStatus.REWORK,
            annotator=self.f.ann1,
            qc1_reviewer=self.f.qc1,
            deadline=due,
            rework_round=1,
        )
        old_pinned = UserNotification.objects.create(
            recipient=self.f.ann1,
            project=self.f.project,
            job=job,
            category=UserNotification.Category.REWORK,
            title="Cũ đang ghim",
            is_pinned_pending=True,
        )

        # #1 Giao lại Annotator có lý do -> người mới nhận thông báo kèm hạn & lý do, người cũ bị thu hồi + gỡ ghim
        res = self.pm.post(
            self.f.url(f"jobs/{job.id}/assign/"),
            {"annotator": self.f.ann2.id, "note": "Cân bằng tải ca chiều"},
            format="json",
        )
        self.assertEqual(res.status_code, 200, res.data)
        old_pinned.refresh_from_db()
        self.assertFalse(old_pinned.is_pinned_pending)
        new_notif = UserNotification.objects.filter(
            recipient=self.f.ann2, job=job, category=UserNotification.Category.ASSIGNED
        ).first()
        revoked_notif = UserNotification.objects.filter(
            recipient=self.f.ann1, job=job, category=UserNotification.Category.ASSIGNED
        ).first()
        self.assertIsNotNone(new_notif)
        self.assertIsNotNone(revoked_notif)
        assert new_notif is not None and revoked_notif is not None
        self.assertIn("Cân bằng tải ca chiều", new_notif.body)
        self.assertIn("Hạn", new_notif.body)
        self.assertIn("Thu hồi", revoked_notif.title)
        self.assertIn("Cân bằng tải ca chiều", revoked_notif.body)

        # #1 Giao lại QC2 auditor kèm lý do -> báo cả auditor cũ & mới
        qjob = self.f.job(status=JobStatus.PENDING_QC2, annotator=self.f.ann1, frame_count=10)
        sample = ensure_qc2_sample(qjob, auditor=self.f.qc2)
        assert sample is not None
        reassign_qc2 = self.pm.post(
            self.f.url(f"audit-samples/{sample.id}/assign/"),
            {"auditor": qc2_b.id, "note": "Đổi ca QC2"},
            format="json",
        )
        self.assertEqual(reassign_qc2.status_code, 200, reassign_qc2.data)
        self.assertTrue(
            UserNotification.objects.filter(
                recipient=self.f.qc2,
                job=qjob,
                category=UserNotification.Category.ASSIGNED,
                title__startswith="Thu hồi",
                body__contains="Đổi ca QC2",
            ).exists()
        )
        self.assertTrue(
            UserNotification.objects.filter(
                recipient=qc2_b,
                job=qjob,
                category=UserNotification.Category.ASSIGNED,
                body__contains="Đổi ca QC2",
            ).exists()
        )

    def test_qc1_reject_escalated_and_delivery_reopen_include_error_summary_and_scope(self) -> None:
        self.f.project.max_rework_rounds = 1
        self.f.project.save(update_fields=["max_rework_rounds"])

        job = self.f.job(
            status=JobStatus.QC1_REVIEWING,
            annotator=self.f.ann1,
            qc1_reviewer=self.f.qc1,
            rework_round=1,
            total_rework_rounds=1,
            deadline=timezone.now() + timedelta(days=1),
        )
        # #3 + #9: QC1 reject vượt max_rework_rounds -> rework có tên lỗi + mức độ sửa, escalated có tên lỗi + policy
        rej = self.qc1.post(
            self.f.url(f"qc1/jobs/{job.id}/reject/"),
            {
                "comment": "Lệch box nhiều frame",
                "rework_scope": "full",
                "errors": [{"category": self.f.category.id, "description": "Sai khung"}],
            },
            format="json",
        )
        self.assertEqual(rej.status_code, 200, rej.data)
        rw_notif = UserNotification.objects.filter(
            recipient=self.f.ann1, job=job, category=UserNotification.Category.REWORK
        ).first()
        esc_notif = UserNotification.objects.filter(
            recipient=self.f.pm, job=job, category=UserNotification.Category.ESCALATED
        ).first()
        self.assertIsNotNone(rw_notif)
        self.assertIsNotNone(esc_notif)
        assert rw_notif is not None and esc_notif is not None
        self.assertIn(self.f.category.name, rw_notif.body)
        self.assertIn("Làm lại toàn bộ", rw_notif.body)
        self.assertIn("Hạn sửa", rw_notif.body)
        self.assertIn(self.f.category.name, esc_notif.body)
        self.assertIn("đã bị khóa", esc_notif.body.lower())

        # #7: Delivery.reopen partial -> báo Annotator & QC1 kèm mức độ sửa + phạm vi N/M job
        b2 = Batch.objects.create(project=self.f.project, dataset=self.f.dataset, name="B-Reopen-Notif")
        j1 = self.f.job(batch=b2, status=JobStatus.APPROVED, annotator=self.f.ann1, qc1_reviewer=self.f.qc1)
        j2 = self.f.job(batch=b2, status=JobStatus.APPROVED, annotator=self.f.ann2, qc1_reviewer=self.f.qc1)
        deliv = self.pm.post(
            self.f.url("deliveries/"),
            {"batch": b2.id, "recipient": "Client", "output_path": "s3://out"},
            format="json",
        )
        self.assertEqual(deliv.status_code, 201, deliv.data)
        reopen = self.pm.post(
            self.f.url(f"deliveries/{deliv.data['id']}/reopen/"),
            {"reason": "Khách hàng báo lệch chiều Z", "job_ids": [j1.id], "rework_scope": "partial"},
            format="json",
        )
        self.assertEqual(reopen.status_code, 200, reopen.data)
        reopen_notif = UserNotification.objects.filter(
            recipient=self.f.ann1, job=j1, category=UserNotification.Category.REWORK
        ).first()
        self.assertIsNotNone(reopen_notif)
        assert reopen_notif is not None
        self.assertIn("1/2 job", reopen_notif.body)
        self.assertIn("Sửa một phần", reopen_notif.body)
        self.assertFalse(UserNotification.objects.filter(recipient=self.f.ann2, job=j2).exists())

    def test_audit_create_completion_and_delivery_ready_gate_notifications(self) -> None:
        qc2_b = make_user("qc2_audit_b", Role.QC2, project=self.f.project)
        b_aud = Batch.objects.create(
            project=self.f.project,
            dataset=self.f.dataset,
            name="B-Audit-Notif",
            deadline=timezone.now() + timedelta(days=3),
        )
        j1 = self.f.job(batch=b_aud, status=JobStatus.PENDING_QC2, annotator=self.f.ann1, frame_count=10)
        j2 = self.f.job(batch=b_aud, status=JobStatus.PENDING_QC2, annotator=self.f.ann2, frame_count=10)

        # #5 Tạo đợt audit cấp Task -> gửi 1 thông báo tổng hợp cho QC2 kèm danh sách job và hạn
        created = self.pm.post(
            self.f.url("audits/"),
            {"scope": "task", "tasks": [b_aud.id], "rate": 20, "auditor": self.f.qc2.id},
            format="json",
        )
        self.assertEqual(created.status_code, 201, created.data)
        audit_id = created.data[0]["id"]
        qc2_notifs = list(
            UserNotification.objects.filter(
                recipient=self.f.qc2,
                batch=b_aud,
                category=UserNotification.Category.ASSIGNED,
            )
        )
        self.assertEqual(len(qc2_notifs), 1)
        self.assertIn("2 job", qc2_notifs[0].title)
        self.assertIn("Hạn", qc2_notifs[0].body)
        self.assertEqual(qc2_notifs[0].action_url, f"/projects/{self.f.project.id}/qc2/audits/{audit_id}")

        # Tạo đợt audit cấp Job đè mẫu đang pending -> thông báo thu hồi cho auditor cũ và giao mới cho auditor mới
        recreated = self.pm.post(
            self.f.url("audits/"),
            {"scope": "job", "jobs": [j1.id], "rate": 30, "auditor": qc2_b.id},
            format="json",
        )
        self.assertEqual(recreated.status_code, 201, recreated.data)
        self.assertTrue(
            UserNotification.objects.filter(
                recipient=self.f.qc2,
                job=j1,
                category=UserNotification.Category.ASSIGNED,
                title__startswith="Thu hồi",
            ).exists()
        )
        self.assertTrue(
            UserNotification.objects.filter(
                recipient=qc2_b,
                job=j1,
                category=UserNotification.Category.ASSIGNED,
            ).exists()
        )

        # #6 & #8 Pass cả 2 mẫu -> PM nhận thông báo hoàn tất audit + sẵn sàng bàn giao (khi không bị khóa/CL12 fail)
        s1 = AuditSample.objects.get(job=j1, result=AuditSample.Result.PENDING)
        s2 = AuditSample.objects.get(job=j2, result=AuditSample.Result.PENDING)
        self.assertEqual(
            self.f.client(qc2_b).post(self.f.url(f"audit-samples/{s1.id}/pass/"), {}, format="json").status_code,
            200,
        )
        # Khoá j1 trước khi pass j2 để kiểm tra cổng sẵn sàng bàn giao KHÔNG báo sớm khi còn job khóa
        j1.is_locked = True
        j1.save(update_fields=["is_locked"])
        self.assertEqual(self.qc2.post(self.f.url(f"audit-samples/{s2.id}/pass/"), {}, format="json").status_code, 200)
        self.assertTrue(
            UserNotification.objects.filter(
                recipient=self.f.pm,
                batch=b_aud,
                category=UserNotification.Category.REVIEW_NEEDED,
                action_url__contains="/quality/audits/",
                is_pinned_pending=True,
            ).exists()
        )
        self.assertFalse(
            UserNotification.objects.filter(
                recipient=self.f.pm,
                batch=b_aud,
                action_url__endswith="/delivery",
                is_pinned_pending=True,
            ).exists()
        )
        # /alerts/ PM cũng KHÔNG báo sẵn sàng Deliver khi còn job bị khóa
        pm_alerts_locked = self.pm.get(self.f.url("alerts/")).data
        self.assertFalse(any(a["key"] == f"ready:{b_aud.id}" for a in pm_alerts_locked))

        # Mở khóa j1 -> kích hoạt thông báo sẵn sàng bàn giao (và unpin khi deliver)
        self.assertEqual(self.pm.post(self.f.url(f"jobs/{j1.id}/unlock/"), {}, format="json").status_code, 200)
        pm_alerts_ready = self.pm.get(self.f.url("alerts/")).data
        self.assertTrue(any(a["key"] == f"ready:{b_aud.id}" for a in pm_alerts_ready))
        # Không trùng lặp giữa ready alert và UserNotification /delivery trên /alerts/
        delivery_alerts = [a for a in pm_alerts_ready if a["link"].get("type") == "deliver" and a["link"].get("id") == b_aud.id]
        self.assertEqual(len(delivery_alerts), 1)
        # Bàn giao qua jobs/deliver/ cũng gỡ ghim thông báo chờ duyệt cấp batch
        self.assertEqual(
            self.pm.post(self.f.url("jobs/deliver/"), {"ids": [j1.id, j2.id]}, format="json").status_code,
            200,
        )
        self.assertFalse(
            UserNotification.objects.filter(
                project=self.f.project,
                batch=b_aud,
                category=UserNotification.Category.REVIEW_NEEDED,
                is_pinned_pending=True,
            ).exists()
        )

    def test_qc1_and_qc2_data_issue_reporting_and_pm_resolution_callback(self) -> None:
        job_qc1 = self.f.job(status=JobStatus.PENDING_QC1, annotator=self.f.ann1, qc1_reviewer=self.f.qc1)
        job_qc2 = self.f.job(status=JobStatus.PENDING_QC2, annotator=self.f.ann1, frame_count=10)
        ensure_qc2_sample(job_qc2, auditor=self.f.qc2)
        other_job = self.f.job(status=JobStatus.ANNOTATING, annotator=self.f.ann2)
        other_job.qc1_reviewer = None
        other_job.save(update_fields=["qc1_reviewer"])

        # QC1 không được gửi error_dispute (403) và không được báo data_issue trên job không phụ trách (400)
        self.assertEqual(
            self.qc1.post(
                self.f.url("annotator/requests/"),
                {"job": job_qc1.id, "request_type": "error_dispute", "reason": "Không hợp lệ"},
                format="json",
            ).status_code,
            403,
        )
        self.assertEqual(
            self.qc1.post(
                self.f.url("annotator/requests/"),
                {"job": other_job.id, "request_type": "data_issue", "reason": "Ảnh lỗi"},
                format="json",
            ).status_code,
            400,
        )

        # #12 QC1 & QC2 đều báo được data_issue trên job mình phụ trách -> báo PM & PM xử lý xong báo lại
        r_qc1 = self.qc1.post(
            self.f.url("annotator/requests/"),
            {"job": job_qc1.id, "request_type": "data_issue", "reason": "Thiếu point cloud frame 4"},
            format="json",
        )
        self.assertEqual(r_qc1.status_code, 201, r_qc1.data)
        r_qc2 = self.qc2.post(
            self.f.url("annotator/requests/"),
            {"job": job_qc2.id, "request_type": "data_issue", "reason": "Calibration camera lệch"},
            format="json",
        )
        self.assertEqual(r_qc2.status_code, 201, r_qc2.data)
        self.assertTrue(
            UserNotification.objects.filter(
                recipient=self.f.pm,
                job=job_qc1,
                category=UserNotification.Category.DISPUTE,
                body__contains="Thiếu point cloud frame 4",
                is_pinned_pending=True,
            ).exists()
        )
        # QC1 chỉ thấy yêu cầu của chính mình
        self.assertEqual([item["id"] for item in self.qc1.get(self.f.url("annotator/requests/")).data], [r_qc1.data["id"]])

        # PM xử lý xong -> báo lại QC1 và gỡ ghim
        resolved = self.pm.post(
            self.f.url(f"annotator/requests/{r_qc1.data['id']}/resolve/"),
            {"status": "resolved", "resolution_note": "Đã nạp lại frame 4 trên CVAT"},
            format="json",
        )
        self.assertEqual(resolved.status_code, 200, resolved.data)
        callback = UserNotification.objects.filter(
            recipient=self.f.qc1,
            job=job_qc1,
            category=UserNotification.Category.DISPUTE,
            is_pinned_pending=False,
        ).first()
        self.assertIsNotNone(callback)
        assert callback is not None
        self.assertIn("PM đã xử lý dữ liệu bị chặn", callback.title)
        self.assertIn("Đã nạp lại frame 4 trên CVAT", callback.body)

    def test_deadline_changed_impact_and_unified_alerts_bell(self) -> None:
        pm2 = make_user("pm_dl_2", Role.PROJECT_MANAGER, project=self.f.project)
        old_dl = timezone.now() + timedelta(hours=10)
        new_dl = timezone.now() + timedelta(hours=5)
        job = self.f.job(
            status=JobStatus.ANNOTATING,
            annotator=self.f.ann1,
            qc1_reviewer=self.f.qc1,
            deadline=old_dl,
        )
        self.f.batch.deadline = timezone.now() + timedelta(hours=12)
        self.f.batch.save(update_fields=["deadline"])

        # #14 Đổi deadline job -> báo Annotator, QC1 và PM khác kèm hạn cũ → hạn mới và lý do
        res = self.pm.post(
            self.f.url(f"jobs/{job.id}/deadline/"),
            {"deadline": new_dl.isoformat(), "note": "Khách hàng cần giao sớm"},
            format="json",
        )
        self.assertEqual(res.status_code, 200, res.data)
        for recipient in (self.f.ann1, self.f.qc1, pm2):
            dl_notif = UserNotification.objects.filter(
                recipient=recipient, job=job, category=UserNotification.Category.DEADLINE, is_pinned_pending=False
            ).first()
            self.assertIsNotNone(dl_notif, f"Missing deadline-changed notification for {recipient.username}")
            assert dl_notif is not None
            self.assertIn("Hạn cũ:", dl_notif.body)
            self.assertIn("Hạn mới:", dl_notif.body)
            self.assertIn("Khách hàng cần giao sớm", dl_notif.body)
        # Không tự gửi cho PM thao tác
        self.assertFalse(
            UserNotification.objects.filter(
                recipient=self.f.pm, job=job, category=UserNotification.Category.DEADLINE
            ).exists()
        )

        # #14 không che khuất cảnh báo hạn động #13 và #13 có mức độ ảnh hưởng task
        ann_feed = self.ann1.get(self.f.url("notifications/")).data["items"]
        due_items = [i for i in ann_feed if i["source"] == "deadline" and i["job_id"] == job.id]
        self.assertEqual(len(due_items), 1)
        self.assertIn("Ảnh hưởng:", due_items[0]["body"])

        # Đổi deadline cấp task -> gom 1 thông báo mỗi người kèm deadline_note
        batch_dl = timezone.now() + timedelta(hours=8)
        b_res = self.pm.patch(
            self.f.url(f"batches/{self.f.batch.id}/"),
            {"deadline": batch_dl.isoformat(), "deadline_note": "Điều chỉnh mốc sprint"},
            format="json",
        )
        self.assertEqual(b_res.status_code, 200, b_res.data)
        self.assertTrue(
            UserNotification.objects.filter(
                recipient=self.f.ann1,
                batch=self.f.batch,
                category=UserNotification.Category.DEADLINE,
                body__contains="Điều chỉnh mốc sprint",
            ).exists()
        )

        # A2: /alerts/ cho Annotator gồm cả due_soon động + UserNotification với link đúng vai trò (my_job)
        ann_alerts = self.ann1.get(self.f.url("alerts/")).data
        self.assertTrue(any(a["kind"] == "due_soon" and a["link"]["type"] == "my_job" for a in ann_alerts))
        self.assertTrue(any(a["kind"] == "deadline" and a["link"]["type"] == "my_job" for a in ann_alerts))

        # A2: /alerts/ cho PM gồm cả cảnh báo vận hành (job link có task) và UserNotification (escalated/dispute)
        UserNotification.objects.create(
            recipient=self.f.pm,
            project=self.f.project,
            batch=self.f.batch,
            job=job,
            category=UserNotification.Category.ESCALATED,
            title="Escalated test",
            body="Test",
            action_url=f"/projects/{self.f.project.id}/jobs?escalated=1",
            is_pinned_pending=True,
        )
        pm_alerts = self.pm.get(self.f.url("alerts/")).data
        self.assertTrue(any(a["kind"] == "escalated" and a["link"].get("task") == self.f.batch.id for a in pm_alerts))
        due_pm = [a for a in pm_alerts if a["kind"] == "due_soon" and a["link"].get("id") == job.id]
        self.assertTrue(due_pm)
        self.assertEqual(due_pm[0]["link"].get("task"), self.f.batch.id)
        self.assertIn("Ảnh hưởng:", due_pm[0]["subtitle"])

    def test_cvat_sync_state_transitions_emit_review_needed_and_rework_notifications(self) -> None:
        from cvat_integration.schemas import CvatJobPayload
        from cvat_integration.sync.state import _apply_cvat_state

        job = self.f.job(
            status=JobStatus.ANNOTATING,
            annotator=self.f.ann1,
            qc1_reviewer=None,
            cvat_job_id=9101,
            cvat_stage="annotation",
            cvat_state="in progress",
        )
        payload_submit = CvatJobPayload.model_validate(
            {
                "id": 9101,
                "stage": "validation",
                "state": "new",
                "start_frame": 0,
                "stop_frame": 9,
                "type": "annotation",
            }
        )
        changed = _apply_cvat_state(job, payload_submit, actor=self.f.pm)
        self.assertTrue(changed)
        self.assertEqual(job.status, JobStatus.PENDING_QC1)
        # A5 + #2: Báo cả QC1 pool và PM cần phân công QC1
        self.assertTrue(
            UserNotification.objects.filter(
                recipient=self.f.qc1,
                job=job,
                category=UserNotification.Category.REVIEW_NEEDED,
                action_url__endswith="/qc1/work",
            ).exists()
        )
        self.assertTrue(
            UserNotification.objects.filter(
                recipient=self.f.pm,
                job=job,
                category=UserNotification.Category.REVIEW_NEEDED,
                action_url__endswith="/jobs",
            ).exists()
        )

        # Chuyển sang QC1_REVIEWING rồi CVAT sync trả về REWORK -> A5 + #3 báo Annotator
        job.status = JobStatus.QC1_REVIEWING
        job.cvat_stage = "validation"
        job.cvat_state = "in progress"
        job.save(update_fields=["status", "cvat_stage", "cvat_state"])
        payload_rework = CvatJobPayload.model_validate(
            {
                "id": 9101,
                "stage": "validation",
                "state": "rejected",
                "start_frame": 0,
                "stop_frame": 9,
                "type": "annotation",
            }
        )
        changed_rw = _apply_cvat_state(job, payload_rework, actor=self.f.pm)
        self.assertTrue(changed_rw)
        self.assertEqual(job.status, JobStatus.REWORK)
        self.assertTrue(
            UserNotification.objects.filter(
                recipient=self.f.ann1,
                job=job,
                category=UserNotification.Category.REWORK,
                is_pinned_pending=True,
            ).exists()
        )

    def test_delivery_candidates_expose_cl12_coverage_and_keep_delivery_gate_unchanged(self) -> None:
        from decimal import Decimal

        from quality.models import AuditSample

        self.f.project.quality_cl_threshold = Decimal("95.00")
        self.f.project.save(update_fields=["quality_cl_threshold"])

        # Zero decided samples -> 0 / 0 / None
        empty_rows = self.pm.get(self.f.url("deliveries/candidates/")).data
        empty_row = next(r for r in empty_rows if r["batch"] == self.f.batch.id)
        self.assertEqual(empty_row["cl12_measured_samples"], 0)
        self.assertEqual(empty_row["cl12_total_samples"], 0)
        self.assertIsNone(empty_row["cl12_coverage_pct"])

        now = timezone.now()
        j1 = self.f.job(status=JobStatus.PENDING_QC2, annotator=self.f.ann1, frame_count=10)
        j2 = self.f.job(status=JobStatus.PENDING_QC2, annotator=self.f.ann2, frame_count=10)
        s1 = ensure_qc2_sample(j1)
        s2 = ensure_qc2_sample(j2)
        assert s1 is not None and s2 is not None
        for sample, job in ((s1, j1), (s2, j2)):
            sample.result = AuditSample.Result.PASS
            sample.checked_object_count = None
            sample.reviewed_by = self.f.qc2
            sample.reviewed_at = now
            sample.save(update_fields=["result", "checked_object_count", "reviewed_by", "reviewed_at"])
            job.status = JobStatus.APPROVED
            job.save(update_fields=["status"])

        # 0 of 2 measured -> cl12 pending, coverage 0.0%, delivery remains unblocked (Track A)
        unmeasured_rows = self.pm.get(self.f.url("deliveries/candidates/")).data
        unmeasured_row = next(r for r in unmeasured_rows if r["batch"] == self.f.batch.id)
        self.assertEqual(unmeasured_row["cl12_status"], "pending")
        self.assertEqual(unmeasured_row["cl12_measured_samples"], 0)
        self.assertEqual(unmeasured_row["cl12_total_samples"], 2)
        self.assertEqual(unmeasured_row["cl12_coverage_pct"], 0.0)
        self.assertTrue(unmeasured_row["ready"])

        # 1 of 2 measured -> coverage 50.0%, cl12 pass, ready=True
        s1.checked_object_count = 10
        s1.save(update_fields=["checked_object_count"])
        partial_rows = self.pm.get(self.f.url("deliveries/candidates/")).data
        partial_row = next(r for r in partial_rows if r["batch"] == self.f.batch.id)
        self.assertEqual(partial_row["cl12_status"], "pass")
        self.assertEqual(partial_row["cl12_measured_samples"], 1)
        self.assertEqual(partial_row["cl12_total_samples"], 2)
        self.assertEqual(partial_row["cl12_coverage_pct"], 50.0)
        self.assertTrue(partial_row["ready"])

    def test_cvat_batch_pending_cl12_requires_override_reason_while_non_cvat_delivers_normally(self) -> None:
        from decimal import Decimal

        from quality.models import AuditSample

        self.f.project.quality_cl_threshold = Decimal("95.00")
        self.f.project.save(update_fields=["quality_cl_threshold"])
        now = timezone.now()

        # 1. Non-CVAT batch with pending CL12 does NOT require override
        b_local = Batch.objects.create(project=self.f.project, dataset=self.f.dataset, name="B-Local-Pending")
        j_local = self.f.job(batch=b_local, status=JobStatus.PENDING_QC2, annotator=self.f.ann1, frame_count=10)
        s_local = ensure_qc2_sample(j_local)
        assert s_local is not None
        s_local.result = AuditSample.Result.PASS
        s_local.checked_object_count = None
        s_local.reviewed_by = self.f.qc2
        s_local.reviewed_at = now
        s_local.save(update_fields=["result", "checked_object_count", "reviewed_by", "reviewed_at"])
        j_local.status = JobStatus.APPROVED
        j_local.save(update_fields=["status"])

        cands_local = self.pm.get(self.f.url("deliveries/candidates/")).data
        row_local = next(r for r in cands_local if r["batch"] == b_local.id)
        self.assertEqual(row_local["cl12_status"], "pending")
        self.assertFalse(row_local["cl12_requires_override"])
        self.assertTrue(row_local["ready"])

        res_local = self.pm.post(
            self.f.url("deliveries/"),
            {"batch": b_local.id, "recipient": "Client Local", "output_path": "s3://local"},
            format="json",
        )
        self.assertEqual(res_local.status_code, 201, res_local.data)
        self.assertEqual(res_local.data["note"], "")

        # 2. CVAT batch with partial sample measurement coverage -> status=pending + cl12_requires_override=True
        b_cvat = Batch.objects.create(project=self.f.project, dataset=self.f.dataset, name="B-Cvat-Partial")
        j_c1 = self.f.job(
            batch=b_cvat, status=JobStatus.PENDING_QC2, annotator=self.f.ann1, frame_count=10, cvat_job_id=9601
        )
        j_c2 = self.f.job(
            batch=b_cvat, status=JobStatus.PENDING_QC2, annotator=self.f.ann2, frame_count=10, cvat_job_id=9602
        )
        s_c1 = ensure_qc2_sample(j_c1)
        s_c2 = ensure_qc2_sample(j_c2)
        assert s_c1 is not None and s_c2 is not None
        for sample, job, count in ((s_c1, j_c1, 10), (s_c2, j_c2, None)):
            sample.result = AuditSample.Result.PASS
            sample.checked_object_count = count
            sample.reviewed_by = self.f.qc2
            sample.reviewed_at = now
            sample.save(update_fields=["result", "checked_object_count", "reviewed_by", "reviewed_at"])
            job.status = JobStatus.APPROVED
            job.save(update_fields=["status"])

        cands_cvat = self.pm.get(self.f.url("deliveries/candidates/")).data
        row_cvat = next(r for r in cands_cvat if r["batch"] == b_cvat.id)
        self.assertEqual(row_cvat["cl12_status"], "pending")
        self.assertTrue(row_cvat["cl12_requires_override"])
        self.assertTrue(row_cvat["ready"])
        self.assertEqual(row_cvat["cl12_measured_samples"], 1)
        self.assertEqual(row_cvat["cl12_total_samples"], 2)
        self.assertEqual(row_cvat["cl12_coverage_pct"], 50.0)
        self.assertTrue(any(r["code"] == "incomplete_sample_coverage" for r in row_cvat["cl12_reasons"]))

        # Missing or <5 char override reason is rejected with 400
        res_missing = self.pm.post(
            self.f.url("deliveries/"),
            {"batch": b_cvat.id, "recipient": "Client CVAT", "output_path": "s3://cvat"},
            format="json",
        )
        self.assertEqual(res_missing.status_code, 400)
        self.assertIn("cl12_override_reason", res_missing.data)

        res_short = self.pm.post(
            self.f.url("deliveries/"),
            {
                "batch": b_cvat.id,
                "recipient": "Client CVAT",
                "output_path": "s3://cvat",
                "cl12_override_reason": "abc",
            },
            format="json",
        )
        self.assertEqual(res_short.status_code, 400)
        self.assertIn("cl12_override_reason", res_short.data)

        # Valid override reason (>= 5 chars) succeeds, populates blank note, and audits in ActivityLog
        override_text = "CVAT bảo trì, đã kiểm thủ công đủ frame"
        res_ok = self.pm.post(
            self.f.url("deliveries/"),
            {
                "batch": b_cvat.id,
                "recipient": "Client CVAT",
                "output_path": "s3://cvat",
                "cl12_override_reason": override_text,
            },
            format="json",
        )
        self.assertEqual(res_ok.status_code, 201, res_ok.data)
        self.assertEqual(res_ok.data["note"], f"[CL12 override] {override_text}")
        log = ActivityLog.objects.filter(project=self.f.project, action="batch.deliver", target_id=b_cvat.id).latest(
            "id"
        )
        assert log.after is not None
        self.assertEqual(log.after["cl12_override_reason"], override_text)

        # PUT update without cl12_override_reason still succeeds cleanly
        res_put = self.pm.put(
            self.f.url(f"deliveries/{res_ok.data['id']}/"),
            {"recipient": "Client CVAT v2", "output_path": "s3://cvat-v2", "note": res_ok.data["note"]},
            format="json",
        )
        self.assertEqual(res_put.status_code, 200, res_put.data)

        # 3. CVAT override with explicit note preserves the PM's note while auditing override reason
        b_cvat2 = Batch.objects.create(project=self.f.project, dataset=self.f.dataset, name="B-Cvat-ExplicitNote")
        j_c3 = self.f.job(
            batch=b_cvat2, status=JobStatus.PENDING_QC2, annotator=self.f.ann1, frame_count=10, cvat_job_id=9603
        )
        s_c3 = ensure_qc2_sample(j_c3)
        assert s_c3 is not None
        s_c3.result = AuditSample.Result.PASS
        s_c3.checked_object_count = None
        s_c3.reviewed_by = self.f.qc2
        s_c3.reviewed_at = now
        s_c3.save(update_fields=["result", "checked_object_count", "reviewed_by", "reviewed_at"])
        j_c3.status = JobStatus.APPROVED
        j_c3.save(update_fields=["status"])

        res_explicit = self.pm.post(
            self.f.url("deliveries/"),
            {
                "batch": b_cvat2.id,
                "recipient": "Client 2",
                "output_path": "s3://cvat2",
                "note": "Ghi chú bàn giao riêng",
                "cl12_override_reason": "Đã xác nhận ngoại lệ cùng khách hàng",
            },
            format="json",
        )
        self.assertEqual(res_explicit.status_code, 201, res_explicit.data)
        self.assertEqual(res_explicit.data["note"], "Ghi chú bàn giao riêng")
        log2 = ActivityLog.objects.filter(project=self.f.project, action="batch.deliver", target_id=b_cvat2.id).latest(
            "id"
        )
        assert log2.after is not None
        self.assertEqual(log2.after["cl12_override_reason"], "Đã xác nhận ngoại lệ cùng khách hàng")

    def test_notifications_all_count_and_unread_count_reflect_full_population_beyond_feed_slices(self):
        # Create >40 non-pinned persisted notifications (45 total: 5 read, 40 unread)
        # and >20 visible announcements (25 total: 3 read, 22 unread) -> 70 total, 62 unread.
        persisted = [
            UserNotification(
                recipient=self.f.ann1,
                project=self.f.project,
                title=f"Notif #{idx}",
                is_pinned_pending=False,
                is_read=idx < 5,
            )
            for idx in range(45)
        ]
        UserNotification.objects.bulk_create(persisted)

        announcements = [
            Announcement(
                project=self.f.project,
                sender=self.f.pm,
                target_roles=[Role.ANNOTATOR],
                content=f"Announcement #{idx}",
            )
            for idx in range(25)
        ]
        created_anns = Announcement.objects.bulk_create(announcements)
        AnnouncementRead.objects.bulk_create([
            AnnouncementRead(announcement=ann, user=self.f.ann1) for ann in created_anns[:3]
        ])

        res = self.ann1.get(self.f.url("notifications/"))
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(res.data["all_count"], 70)
        self.assertEqual(res.data["unread_count"], 62)
        self.assertLessEqual(len(res.data["items"]), 50)


class MvpHardeningRegressionTests(TestCase):
    """Hồi quy cho các lớp bảo vệ MVP: outbox retry worker-first, mẫu đo 0 cuboid, và DL06 Django Admin."""

    def setUp(self) -> None:
        self.f = ProjectFixture("MVPH")
        self.pm = self.f.client(self.f.pm)

    def test_cvat_outbox_retry_respects_on_commit_limit_setting(self) -> None:
        from django.conf import settings
        from django.test import override_settings

        from cvat_integration.models import CvatAssigneeOutbox

        self.assertEqual(settings.CVAT_OUTBOX_ON_COMMIT_LIMIT, 0)
        job1 = self.f.job(status=JobStatus.ANNOTATING, annotator=self.f.ann1, cvat_job_id=9801)
        dead1 = CvatAssigneeOutbox.objects.create(
            project=self.f.project,
            job=job1,
            cvat_job_id=9801,
            target_holder=self.f.ann1,
            target_cvat_user_id=201,
            status=CvatAssigneeOutbox.Status.DEAD,
            attempts=10,
            last_error="503 timeout",
        )

        # Default CVAT_OUTBOX_ON_COMMIT_LIMIT=0: resets DEAD -> PENDING for scheduled worker without inline drain.
        with (
            patch("projects.views.organizations.drain_cvat_outbox_quietly") as mock_drain,
            self.captureOnCommitCallbacks(execute=True),
        ):
            res_default = self.pm.post(self.f.url("cvat-outbox/retry/"), {}, format="json")
        self.assertEqual(res_default.status_code, 200, res_default.data)
        self.assertEqual(res_default.data["retried"], 1)
        dead1.refresh_from_db()
        self.assertEqual((dead1.status, dead1.attempts), (CvatAssigneeOutbox.Status.PENDING, 0))
        mock_drain.assert_not_called()

        # Explicit opt-in CVAT_OUTBOX_ON_COMMIT_LIMIT=20 still drains on commit.
        job2 = self.f.job(status=JobStatus.ANNOTATING, annotator=self.f.ann2, cvat_job_id=9802)
        dead2 = CvatAssigneeOutbox.objects.create(
            project=self.f.project,
            job=job2,
            cvat_job_id=9802,
            target_holder=self.f.ann2,
            target_cvat_user_id=202,
            status=CvatAssigneeOutbox.Status.DEAD,
            attempts=10,
            last_error="502 bad gateway",
        )
        with (
            override_settings(CVAT_OUTBOX_ON_COMMIT_LIMIT=20, CVAT_OUTBOX_ON_COMMIT_TIMEOUT=7),
            patch("projects.views.organizations.drain_cvat_outbox_quietly") as mock_drain_enabled,
            self.captureOnCommitCallbacks(execute=True),
        ):
            res_enabled = self.pm.post(self.f.url("cvat-outbox/retry/"), {"outbox_ids": [dead2.pk]}, format="json")
        self.assertEqual(res_enabled.status_code, 200, res_enabled.data)
        self.assertEqual(res_enabled.data["retried"], 1)
        dead2.refresh_from_db()
        self.assertEqual((dead2.status, dead2.attempts), (CvatAssigneeOutbox.Status.PENDING, 0))
        mock_drain_enabled.assert_called_once_with(
            job_ids=[job2.pk],
            batch_limit=20,
            timeout=7,
            max_duration_seconds=3.0,
        )

    def test_delivery_cl12_empty_measured_population_and_zero_denom_overflow(self) -> None:
        from decimal import Decimal

        from quality.models import ErrorVerdict, ReviewError, ReviewStage

        self.f.project.quality_cl_threshold = Decimal("95.0")
        self.f.project.defect_rate_threshold = Decimal("5.0")
        self.f.project.save(update_fields=["quality_cl_threshold", "defect_rate_threshold"])
        now = timezone.now()

        # 1. 100%-measured CVAT batch with 0 cuboids & 0 errors -> CL12=pass, delivers without override reason.
        b_empty = Batch.objects.create(project=self.f.project, dataset=self.f.dataset, name="B-Empty-Deliver")
        j_empty = self.f.job(
            batch=b_empty, status=JobStatus.PENDING_QC2, annotator=self.f.ann1, frame_count=5, cvat_job_id=9811
        )
        s_empty = ensure_qc2_sample(j_empty)
        assert s_empty is not None
        AuditSample.objects.filter(pk=s_empty.pk).update(
            result=AuditSample.Result.PASS,
            checked_object_count=0,
            reviewed_by=self.f.qc2,
            reviewed_at=now,
        )
        j_empty.status = JobStatus.APPROVED
        j_empty.save(update_fields=["status"])

        cands = self.pm.get(self.f.url("deliveries/candidates/")).data
        row_empty = next(r for r in cands if r["batch"] == b_empty.id)
        self.assertEqual(row_empty["cl12_status"], "pass")
        self.assertFalse(row_empty["cl12_requires_override"])
        self.assertTrue(row_empty["ready"])

        res_empty = self.pm.post(
            self.f.url("deliveries/"),
            {"batch": b_empty.id, "recipient": "Client Empty", "output_path": "s3://empty"},
            format="json",
        )
        self.assertEqual(res_empty.status_code, 201, res_empty.data)
        self.assertEqual(res_empty.data["note"], "")

        # 2. Mixed CVAT batch (0 + None) -> CL12=pending + requires cl12_override_reason.
        b_mixed = Batch.objects.create(project=self.f.project, dataset=self.f.dataset, name="B-Mixed-0-None")
        j_m1 = self.f.job(
            batch=b_mixed, status=JobStatus.PENDING_QC2, annotator=self.f.ann1, frame_count=5, cvat_job_id=9812
        )
        j_m2 = self.f.job(
            batch=b_mixed, status=JobStatus.PENDING_QC2, annotator=self.f.ann2, frame_count=5, cvat_job_id=9813
        )
        s_m1 = ensure_qc2_sample(j_m1)
        s_m2 = ensure_qc2_sample(j_m2)
        assert s_m1 is not None and s_m2 is not None
        for sample, job, count in ((s_m1, j_m1, 0), (s_m2, j_m2, None)):
            AuditSample.objects.filter(pk=sample.pk).update(
                result=AuditSample.Result.PASS,
                checked_object_count=count,
                reviewed_by=self.f.qc2,
                reviewed_at=now,
            )
            job.status = JobStatus.APPROVED
            job.save(update_fields=["status"])

        res_mixed = self.pm.post(
            self.f.url("deliveries/"),
            {"batch": b_mixed.id, "recipient": "Client Mixed", "output_path": "s3://mixed"},
            format="json",
        )
        self.assertEqual(res_mixed.status_code, 400)
        self.assertIn("cl12_override_reason", res_mixed.data)

        # 3. Zero checked objects with non-missing FAIL -> CL12=fail, hard-blocked even with override reason.
        b_overflow = Batch.objects.create(project=self.f.project, dataset=self.f.dataset, name="B-Zero-Overflow")
        j_ov = self.f.job(
            batch=b_overflow, status=JobStatus.PENDING_QC2, annotator=self.f.ann1, frame_count=5, cvat_job_id=9814
        )
        s_ov = ensure_qc2_sample(j_ov)
        assert s_ov is not None
        AuditSample.objects.filter(pk=s_ov.pk).update(
            result=AuditSample.Result.PASS,
            checked_object_count=0,
            reviewed_by=self.f.qc2,
            reviewed_at=now,
        )
        ReviewError.objects.create(
            job=j_ov,
            audit_sample=s_ov,
            stage=ReviewStage.QC2,
            rework_round=0,
            category=self.f.category,
            frame_number=s_ov.frames[0],
            cvat_object_id=77,
            is_missing_object=False,
            severity=Severity.MAJOR,
            verdict=ErrorVerdict.FAIL,
        )
        j_ov.status = JobStatus.APPROVED
        j_ov.save(update_fields=["status"])

        res_ov = self.pm.post(
            self.f.url("deliveries/"),
            {
                "batch": b_overflow.id,
                "recipient": "Client Overflow",
                "output_path": "s3://overflow",
                "cl12_override_reason": "Thử vượt cổng khi có lỗi trên mẫu 0 cuboid",
            },
            format="json",
        )
        self.assertEqual(res_ov.status_code, 400)
        self.assertIn("CL12", str(res_ov.data))

    def test_django_admin_disables_hard_delete_for_operational_and_audit_models(self) -> None:
        from django.contrib import admin
        from django.test import RequestFactory

        from projects.models import Delivery
        from quality.admin import AuditSampleInline
        from quality.models import ErrorCategory, ReviewError

        superuser = User.objects.create_superuser("admin_dl06", "admin@example.com", "pw")
        request = RequestFactory().get("/admin/")
        request.user = superuser

        guarded_models = (
            Project,
            Dataset,
            Batch,
            Delivery,
            ActivityLog,
            Job,
            ErrorCategory,
            Audit,
            JobIssue,
            ReviewError,
        )
        for model in guarded_models:
            model_admin = admin.site._registry[model]
            self.assertFalse(
                model_admin.has_delete_permission(request),
                f"{model.__name__} admin must disable delete permission (DL06)",
            )
            self.assertNotIn(
                "delete_selected",
                model_admin.get_actions(request),
                f"{model.__name__} admin must exclude delete_selected bulk action (DL06)",
            )

        activity_admin = admin.site._registry[ActivityLog]
        self.assertFalse(activity_admin.has_add_permission(request))
        self.assertFalse(activity_admin.has_change_permission(request))

        audit_inline = AuditSampleInline(Audit, admin.site)
        self.assertFalse(audit_inline.can_delete)
        self.assertFalse(audit_inline.has_delete_permission(request))
