from typing import Any

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient, APITestCase

from accounts.models import Role, RoleAssignment, User
from accounts.testing import ProjectFixture
from cvat_integration import sync
from jobs.models import Job, JobStatus

from .models import ActivityLog, Dataset, Project


class ProjectApiTests(APITestCase):
    """Kiểm tra phân quyền theo phạm vi dự án của /api/projects/."""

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
        """Project (Dataset) và Task (Batch) đến từ đồng bộ CVAT, không tạo trên VanoHub."""
        self.assertEqual(self.pm.post(self.f.url("datasets/"), {"name": "X"}, format="json").status_code, 405)
        self.assertEqual(self.pm.post(self.f.url("batches/"), {"name": "X"}, format="json").status_code, 405)

    def test_edit_task_team_assigned_date_and_deadline(self):
        """Pop-up "Sửa task": chọn team, ngày giao, hạn. Ngày giao cần có team và không sau hạn."""
        from teams.models import Team

        team = Team.objects.create(project=self.f.project, name="Team A")
        url = self.f.url(f"batches/{self.f.batch.id}/")
        response = self.pm.patch(
            url,
            {"team": team.id, "assigned_at": "2026-11-20T08:00:00Z", "deadline": "2026-12-01T00:00:00Z"},
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(response.data["assigned_at"].startswith("2026-11-20"))
        late = self.pm.patch(url, {"assigned_at": "2026-12-05T08:00:00Z"}, format="json")
        self.assertEqual(late.status_code, 400)  # sau hạn
        cleared = self.pm.patch(url, {"team": None}, format="json")
        self.assertIsNone(cleared.data["assigned_at"])  # bỏ team → xoá ngày giao
        orphan = self.pm.patch(url, {"assigned_at": "2026-11-21T08:00:00Z"}, format="json")
        self.assertEqual(orphan.status_code, 400)  # chưa có team

    def test_task_deadline_applies_to_its_unfinished_jobs(self):
        open_job = self.f.job(status=JobStatus.ANNOTATING)
        done_job = self.f.job(status=JobStatus.APPROVED)
        response = self.pm.patch(
            self.f.url(f"batches/{self.f.batch.id}/"), {"deadline": "2026-12-01T00:00:00Z"}, format="json"
        )
        self.assertEqual(response.status_code, 200, response.data)
        open_job.refresh_from_db()
        done_job.refresh_from_db()
        self.assertIsNotNone(open_job.deadline)
        self.assertIsNone(done_job.deadline)

    def test_task_name_is_read_only_and_team_must_belong_to_org(self):
        from teams.models import Team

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
        self.assertEqual(self.pm.patch(self.f.url("settings/"), {"sampling_rate": 20}, format="json").status_code, 200)

    def test_delivery_requires_all_jobs_approved(self):
        job = self.f.job(status=JobStatus.PENDING_QC2)
        refused = self.pm.post(self.f.url("deliveries/"), {"batch": self.f.batch.id}, format="json")
        self.assertEqual(refused.status_code, 400)
        Job.objects.filter(pk=job.pk).update(status=JobStatus.APPROVED)
        ok = self.pm.post(self.f.url("deliveries/"), {"batch": self.f.batch.id}, format="json")
        self.assertEqual(ok.status_code, 201, ok.data)
        job.refresh_from_db()
        self.assertEqual(job.status, JobStatus.DELIVERED)

    def test_overview_marks_undefined_kpis(self):
        self.f.job(status=JobStatus.APPROVED)
        data = self.pm.get(self.f.url("overview/")).data
        self.assertEqual(data["counts"]["jobs"], 1)
        self.assertEqual(data["metrics"]["quality_cl"]["status"], "pending_definition")
        self.assertIsNone(data["metrics"]["quality_cl"]["value"])
        self.assertEqual(self.f.client(self.f.qc2).get(self.f.url("overview/")).status_code, 403)

    def test_guideline_versions_increment(self):
        for _ in range(2):
            self.pm.post(self.f.url("guidelines/"), {"title": "G", "content": "x"}, format="json")
        versions = [g["version"] for g in self.f.client(self.f.ann1).get(self.f.url("guidelines/")).data]
        self.assertEqual(versions, [2, 1])


class FakeCvat:
    """CVAT giả: 1 organization (#7, owner = user CVAT 50, worker = 77), 1 project (#900), 1 task (#5)."""

    def __init__(self, jobs, owner=50, objects=7):
        self.jobs = jobs
        self.owner = owner
        self.objects = objects  # số object CVAT đếm được trong job (đổi được giữa các lần đồng bộ)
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

    def _get_all(self, path, params=None):  # đồng bộ nhanh: mọi job của organization trong một lệnh
        return self.jobs if path == "jobs" else []

    def count_job_objects(self, job_id):
        return self.objects

    def set_job_assignee(self, job_id, cvat_user_id):
        self.pushed.append((job_id, cvat_user_id))

    def update_job(self, job_id, **fields):
        self.pushed.append((job_id, fields))


class CvatSyncTests(TestCase):
    def setUp(self):
        from cvat_integration.models import CvatAccount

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
        client = FakeCvat(
            [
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
            ]
        )
        sync.sync_organizations(client=client)
        org = Project.objects.get(cvat_org_id=7)
        dataset = Dataset.objects.get(cvat_project_id=900)
        task = dataset.batches.get()
        self.assertEqual((dataset.project, task.cvat_task_id, task.name), (org, 5, "Front cam 01"))
        j101 = Job.objects.get(cvat_job_id=101)
        self.assertEqual(
            (j101.status, j101.annotator, j101.frame_count, j101.batch), (JobStatus.ANNOTATING, self.f.ann1, 10, task)
        )
        j102 = Job.objects.get(cvat_job_id=102)
        # QC1 xong → VanoHub tự chuyển job sang stage acceptance trên CVAT, job vào hàng Chờ QC2.
        self.assertEqual(
            (j102.status, j102.cvat_start_frame, j102.cvat_stage), (JobStatus.PENDING_QC2, 10, "validation")
        )  # QC2 ở lại validation (ghi issue được)
        self.assertIn((102, {"stage": "validation", "state": "new"}), client.pushed)
        self.assertEqual(j102.audit_samples.count(), 0)  # QC2 chỉ có khi PM bấm Giao QC2
        self.assertFalse(Job.objects.filter(cvat_job_id=103).exists())  # bỏ Ground Truth job

    def _linked_fixture(self):
        self.f.project.cvat_org_id = 7
        self.f.project.save()
        self.f.dataset.cvat_project_id = 900
        self.f.dataset.save()
        self.f.batch.cvat_task_id = 5
        self.f.batch.save()

    def test_sync_never_overrides_delivered_jobs(self):
        self._linked_fixture()
        job = self.f.job(status=JobStatus.DELIVERED, cvat_job_id=201)
        sync.sync_organization(
            self.f.project,
            self.f.pm,
            client=FakeCvat([{"id": 201, "stage": "annotation", "state": "new"}]),
            count_objects=True,
        )
        job.refresh_from_db()
        self.assertEqual((job.status, job.object_count), (JobStatus.DELIVERED, 7))

    def test_quick_sync_picks_up_cvat_state_change_right_away(self):
        """Anno bấm hoàn thành trên CVAT → lần tải trang kế tiếp (sau vài giây) đã thấy job sang QC1."""
        from unittest import mock

        from django.utils import timezone

        self._linked_fixture()
        self.f.project.cvat_org_slug = "acme"
        self.f.project.cvat_synced_at = timezone.now()  # vừa đồng bộ đầy đủ xong
        self.f.project.save()
        job = self.f.job(
            status=JobStatus.ANNOTATING, cvat_job_id=301, cvat_stage="annotation", cvat_state="in progress"
        )
        client = FakeCvat(
            [
                {
                    "id": 301,
                    "type": "annotation",
                    "stage": "annotation",
                    "state": "completed",
                    "start_frame": 0,
                    "stop_frame": 9,
                    "assignee": None,
                }
            ]
        )
        sync._quick_synced_at.pop(self.f.project.pk, None)
        with mock.patch("cvat_integration.sync.CvatClient", lambda *a, **k: client):
            sync.sync_if_stale(self.f.project)
        job.refresh_from_db()
        self.assertEqual((job.status, job.cvat_stage), (JobStatus.PENDING_QC1, "validation"))
        self.assertIn((301, {"stage": "validation", "state": "new"}), client.pushed)

    def test_quick_sync_falls_back_to_full_sync_for_unknown_jobs(self):
        self._linked_fixture()
        self.f.project.cvat_org_slug = "acme"
        self.f.project.save()
        client = FakeCvat([{"id": 999, "type": "annotation", "stage": "annotation", "state": "new"}])
        self.assertIsNone(sync.sync_job_states(self.f.project, client=client))

    def test_status_follows_cvat_stage_and_state(self):
        self._linked_fixture()
        # Job ở bước QC1 mà CVAT báo acceptance = QC1 xong → sang QC2 (không bỏ qua QC2 mà duyệt luôn).
        job = self.f.job(status=JobStatus.PENDING_QC1, cvat_job_id=202)
        sync.sync_organization(
            self.f.project, self.f.pm, client=FakeCvat([{"id": 202, "stage": "acceptance", "state": "completed"}])
        )
        job.refresh_from_db()
        self.assertEqual(job.status, JobStatus.PENDING_QC2)

    def test_qc2_completed_on_cvat_passes_the_pending_sample(self):
        from quality.qc2 import ensure_qc2_sample

        self._linked_fixture()
        job = self.f.job(status=JobStatus.PENDING_QC2, cvat_job_id=204, frame_count=10)
        sample = ensure_qc2_sample(job, auditor=self.f.qc2)
        assert sample is not None
        sync.sync_organization(
            self.f.project, self.f.pm, client=FakeCvat([{"id": 204, "stage": "acceptance", "state": "completed"}])
        )
        job.refresh_from_db()
        sample.refresh_from_db()
        self.assertEqual((job.status, sample.result, sample.reviewed_by), (JobStatus.APPROVED, "pass", self.f.qc2))

    def test_annotation_completed_moves_job_to_qc1_and_counts_objects(self):
        self._linked_fixture()
        job = self.f.job(status=JobStatus.ANNOTATING, cvat_job_id=203)
        client = FakeCvat([{"id": 203, "stage": "annotation", "state": "completed"}])
        sync.sync_organization(self.f.project, self.f.pm, client=client)
        job.refresh_from_db()
        self.assertEqual((job.status, job.cvat_stage, job.object_count), (JobStatus.PENDING_QC1, "validation", 7))
        self.assertIsNotNone(job.annotation_completed_at)

    def test_submission_uses_cvat_time_and_is_recorded_once(self):
        from datetime import timedelta

        from analytics.production import output_between

        self._linked_fixture()
        job = self.f.job(status=JobStatus.ANNOTATING, cvat_job_id=205, annotator=self.f.ann1)
        submitted = timezone.now() - timedelta(hours=30)  # nộp hôm qua trên CVAT, hôm nay VanoHub mới phát hiện
        client = FakeCvat(
            [{"id": 205, "stage": "annotation", "state": "completed", "updated_date": submitted.isoformat()}]
        )
        sync.sync_organization(self.f.project, self.f.pm, client=client)
        sync.sync_organization(self.f.project, self.f.pm, client=client)  # đồng bộ lặp không nhân đôi
        job.refresh_from_db()
        self.assertEqual(job.annotation_completed_at, submitted)
        first = job.submissions.get()
        self.assertEqual(
            (first.round, first.submitted_at, first.object_count, first.annotator), (0, submitted, 7, self.f.ann1)
        )
        day = submitted.replace(hour=0, minute=0, second=0, microsecond=0)
        self.assertEqual(output_between(self.f.project, day, day + timedelta(days=1))[self.f.ann1.id]["anno"], 7)

    def _resubmit(self, cvat_job_id, first_count):
        """Job đã nộp lần đầu 2 ngày trước với `first_count` object, bị trả về, hôm nay nộp lại (CVAT đếm được 7)."""
        from datetime import timedelta

        from jobs.models import AnnotationSubmission, ObjectCountLog

        self._linked_fixture()
        first_at = timezone.now() - timedelta(days=2)
        job = self.f.job(
            status=JobStatus.REWORK,
            cvat_job_id=cvat_job_id,
            annotator=self.f.ann2,
            rework_round=1,
            annotation_completed_at=first_at,
            object_count=first_count,
        )
        AnnotationSubmission.objects.create(
            job=job, annotator=self.f.ann1, round=0, submitted_at=first_at, object_count=first_count
        )
        ObjectCountLog.objects.create(
            job=job, annotator=self.f.ann1, counted_at=first_at, object_count=first_count, kind="submit"
        )
        sync.sync_organization(
            self.f.project,
            self.f.pm,
            client=FakeCvat(
                [
                    {
                        "id": cvat_job_id,
                        "stage": "annotation",
                        "state": "completed",
                        "updated_date": timezone.now().isoformat(),
                    }
                ]
            ),
        )
        return job, first_at

    def test_resubmission_credits_only_added_objects_on_resubmit_day(self):
        from datetime import timedelta

        from analytics.production import output_between

        job, first_at = self._resubmit(206, first_count=5)  # vẽ thêm 2 object khi sửa
        self.assertEqual(list(job.submissions.values_list("round", "object_count")), [(0, 5), (1, 7)])
        today = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)
        self.assertEqual(output_between(self.f.project, today)[self.f.ann2.id]["anno"], 2)  # người sửa được +2
        old = output_between(self.f.project, first_at - timedelta(hours=1), first_at + timedelta(hours=1))
        self.assertEqual(old[self.f.ann1.id]["anno"], 5)  # ngày nộp đầu giữ nguyên
        self.assertEqual(
            sum(v["anno"] for v in output_between(self.f.project, first_at - timedelta(hours=1)).values()), 7
        )

    def test_resubmission_with_removed_objects_subtracts(self):
        from analytics.production import output_between

        self._resubmit(208, first_count=10)  # xoá 3 object vẽ thừa
        today = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)
        self.assertEqual(output_between(self.f.project, today)[self.f.ann2.id]["anno"], -3)

    def test_resubmission_without_changes_adds_nothing(self):
        from analytics.production import output_between

        self._resubmit(209, first_count=7)
        today = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)
        self.assertEqual(output_between(self.f.project, today).get(self.f.ann2.id, {}).get("anno", 0), 0)

    def _today(self):
        return timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)

    def test_output_updates_while_working_without_submitting(self):
        from datetime import timedelta

        from analytics.production import output_between

        self._linked_fixture()
        job = self.f.job(status=JobStatus.ANNOTATING, cvat_job_id=210, annotator=self.f.ann1)
        opened = timezone.now() - timedelta(minutes=40)
        cvat = FakeCvat(
            [{"id": 210, "stage": "annotation", "state": "in progress", "updated_date": opened.isoformat()}], objects=0
        )
        sync.sync_organization(self.f.project, self.f.pm, client=cvat)  # vừa mở job, chưa vẽ gì
        cvat.jobs[0]["updated_date"] = (timezone.now() - timedelta(minutes=30)).isoformat()
        cvat.objects = 4  # Anno vẽ 4 object rồi bấm Save trên CVAT
        sync.sync_job_states(self.f.project, client=cvat)
        self.assertEqual(output_between(self.f.project, self._today())[self.f.ann1.id]["anno"], 4)
        job.refresh_from_db()
        self.assertEqual((job.status, job.object_count, job.submissions.count()), (JobStatus.ANNOTATING, 4, 0))

        # Anno lưu tiếp trên CVAT (updated_date đổi) → đồng bộ nhanh đếm lại: 9 object, tính thêm 5.
        cvat.jobs[0]["updated_date"] = timezone.now().isoformat()
        cvat.objects = 9
        sync.sync_job_states(self.f.project, client=cvat)
        self.assertEqual(output_between(self.f.project, self._today())[self.f.ann1.id]["anno"], 9)

        # Chưa lưu lần nào mới (updated_date giữ nguyên) → không đếm lại.
        cvat.objects = 20
        sync.sync_job_states(self.f.project, client=cvat)
        self.assertEqual(list(job.object_logs.values_list("object_count", flat=True)), [0, 4, 9])

    def test_job_first_seen_with_existing_objects_is_not_credited_today(self):
        from analytics.production import output_between

        self._linked_fixture()
        job = self.f.job(status=JobStatus.ANNOTATING, cvat_job_id=213, annotator=self.f.ann1)  # đang làm dở từ trước
        cvat = FakeCvat(
            [{"id": 213, "stage": "annotation", "state": "in progress", "updated_date": timezone.now().isoformat()}],
            objects=15,
        )
        sync.sync_organization(self.f.project, self.f.pm, client=cvat)
        self.assertEqual(output_between(self.f.project, self._today()).get(self.f.ann1.id, {}).get("anno", 0), 0)
        self.assertEqual(job.object_logs.get().kind, "baseline")
        cvat.jobs[0]["updated_date"] = timezone.now().isoformat()
        cvat.objects = 18
        sync.sync_job_states(self.f.project, client=cvat)
        self.assertEqual(output_between(self.f.project, self._today())[self.f.ann1.id]["anno"], 3)

    def test_work_across_days_counts_on_each_day(self):
        from datetime import timedelta

        from analytics.production import output_between
        from jobs.models import ObjectCountLog

        self._linked_fixture()
        job = self.f.job(status=JobStatus.ANNOTATING, cvat_job_id=211, annotator=self.f.ann1)
        yesterday = self._today() - timedelta(hours=5)
        ObjectCountLog.objects.create(job=job, annotator=self.f.ann1, counted_at=yesterday, object_count=30)
        sync.sync_organization(
            self.f.project,
            self.f.pm,
            client=FakeCvat(
                [{"id": 211, "stage": "annotation", "state": "completed", "updated_date": timezone.now().isoformat()}],
                objects=50,
            ),
        )
        self.assertEqual(
            output_between(self.f.project, self._today() - timedelta(days=1), self._today())[self.f.ann1.id]["anno"], 30
        )  # hôm qua giữ nguyên
        self.assertEqual(output_between(self.f.project, self._today())[self.f.ann1.id]["anno"], 20)  # hôm nay +20

    def test_objects_changed_by_qc_before_return_are_not_credited(self):
        from datetime import timedelta

        from analytics.production import output_between
        from jobs.models import ObjectCountLog

        self._linked_fixture()
        job = self.f.job(status=JobStatus.QC1_REVIEWING, cvat_job_id=212, annotator=self.f.ann1)
        ObjectCountLog.objects.create(
            job=job, annotator=self.f.ann1, counted_at=timezone.now() - timedelta(days=2), object_count=7
        )
        cvat = FakeCvat(
            [
                {
                    "id": 212,
                    "stage": "validation",
                    "state": "rejected",
                    "updated_date": (timezone.now() - timedelta(minutes=20)).isoformat(),
                }
            ],
            objects=10,
        )
        sync.sync_organization(self.f.project, self.f.pm, client=cvat)  # QC1 thêm 3 object rồi trả về
        self.assertEqual(output_between(self.f.project, self._today()).get(self.f.ann1.id, {}).get("anno", 0), 0)
        cvat.jobs[0].update(stage="annotation", state="in progress", updated_date=timezone.now().isoformat())
        cvat.objects = 12  # Anno sửa, vẽ thêm 2
        sync.sync_job_states(self.f.project, client=cvat)
        self.assertEqual(output_between(self.f.project, self._today())[self.f.ann1.id]["anno"], 2)

    def test_submission_time_from_cvat_never_in_the_future(self):
        from datetime import timedelta

        self._linked_fixture()
        job = self.f.job(status=JobStatus.ANNOTATING, cvat_job_id=207)
        future = timezone.now() + timedelta(hours=2)  # đồng hồ CVAT lệch
        sync.sync_organization(
            self.f.project,
            self.f.pm,
            client=FakeCvat(
                [{"id": 207, "stage": "annotation", "state": "completed", "updated_date": future.isoformat()}]
            ),
        )
        job.refresh_from_db()
        self.assertLessEqual(job.annotation_completed_at, timezone.now())

    def test_cvat_rejection_increments_rework_round(self):
        self._linked_fixture()
        job = self.f.job(status=JobStatus.QC1_REVIEWING, cvat_job_id=301)
        sync.sync_organization(
            self.f.project, self.f.pm, client=FakeCvat([{"id": 301, "stage": "validation", "state": "rejected"}])
        )
        job.refresh_from_db()
        self.assertEqual((job.status, job.rework_round), (JobStatus.REWORK, 1))


class MemberRolesTests(TestCase):
    def setUp(self):
        from accounts.testing import ProjectFixture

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
        from accounts.testing import make_user

        other = Project.objects.create(name="Other")
        outsider = make_user("outsider", "annotator", project=other)
        self.assertEqual(self._add(self.pm, outsider, "qc1").status_code, 404)


class BatchTeamTests(TestCase):
    def setUp(self):
        from teams.models import Team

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
        self.f.batch.team = self.team
        self.f.batch.save()
        self.team.delete()
        self.f.batch.refresh_from_db()
        self.assertIsNone(self.f.batch.team)


class MemberAccountTests(TestCase):
    """PM tạo tài khoản thành viên, xem / cấp lại mật khẩu tạm; người dùng tự đổi mật khẩu."""

    def setUp(self):
        from accounts.testing import ProjectFixture

        self.f = ProjectFixture()
        self.pm = self.f.client(self.f.pm)

    def _create(self, client=None, **data):
        payload = {"full_name": "Nguyễn Văn Đức", "roles": ["annotator"], **data}
        return (client or self.pm).post(self.f.url("members/"), payload, format="json")

    def test_pm_creates_account_with_generated_username_and_password(self):
        from accounts.models import User

        response = self._create(roles=["annotator", "qc1"])
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data["username"], "nguyenvanduc")
        user = User.objects.get(username="nguyenvanduc")
        self.assertTrue(user.check_password(response.data["password"]))
        self.assertEqual(sorted(user.get_project_roles(self.f.project)), ["annotator", "qc1"])
        # Trùng tên → thêm số
        self.assertEqual(self._create().data["username"], "nguyenvanduc2")

    def test_only_manage_team_can_create(self):
        self.assertEqual(self._create(client=self.f.client(self.f.ann1)).status_code, 403)

    def test_cannot_put_member_in_team_of_other_project(self):
        from teams.models import Team

        other = Project.objects.create(name="Khác")
        team = Team.objects.create(project=other, name="T")
        self.assertEqual(self._create(team=team.id).status_code, 400)

    def test_credential_visible_until_user_changes_password(self):
        from accounts.models import User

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
            "/api/auth/me/password/", {"current_password": "sai", "new_password": "Moi-Mat-Khau-2026"}, format="json"
        )
        self.assertEqual(response.status_code, 400)

    def test_reset_password(self):
        response = self.pm.post(self.f.url(f"members/{self.f.ann1.id}/reset-password/"))
        self.assertEqual(response.status_code, 200, response.data)
        self.f.ann1.refresh_from_db()
        self.assertTrue(self.f.ann1.check_password(response.data["password"]))
        # Không cấp lại cho PM / chính mình
        self.assertEqual(self.pm.post(self.f.url(f"members/{self.f.pm.id}/reset-password/")).status_code, 400)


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
        self.assertEqual(self._remove(self.f.ann2, "annotator").status_code, 400)  # vai trò cuối cùng
        self.assertEqual(self._remove(self.f.pm, "qc2").status_code, 400)  # QC2 đi kèm PM
        self.assertEqual(self._remove(self.f.pm, "project_manager").status_code, 400)

    def test_cannot_remove_role_while_holding_its_work(self):
        self.f.job(status=JobStatus.PENDING_QC1, annotator=self.f.ann2)

        RoleAssignment.objects.create(user=self.f.qc1, role=Role.ANNOTATOR, project=self.f.project)
        self.assertEqual(self._remove(self.f.qc1, "qc1").status_code, 400)

    def test_only_manage_team_can_remove(self):
        self.assertEqual(self._remove(self.f.ann1, "qc1", client=self.f.client(self.f.qc2)).status_code, 403)


class FakeOrgCvat:
    """CVAT giả cho phần thành viên organization: org #7 (slug "acme") đang có các user CVAT trong `members`."""

    def __init__(self, members=(50,), emails=None):
        self.members = list(members)
        self.emails = emails or {}
        self.invited = []

    def list_memberships(self, org_id):
        return [{"user": {"id": uid}, "is_active": True} for uid in self.members]

    def get_user(self, user_id):
        return {"id": user_id, "username": f"cvat{user_id}", "email": self.emails.get(user_id, f"u{user_id}@x.local")}

    def invite_to_org(self, org_slug, email, role="worker"):
        self.invited.append((org_slug, email, role))


class CvatMembershipTests(TestCase):
    """Thành viên organization trên VanoHub ⇒ được thêm vào CVAT organization tương ứng."""

    def setUp(self):
        from accounts.testing import ProjectFixture, make_user
        from cvat_integration.models import CvatAccount

        self.f = ProjectFixture()
        self.f.project.cvat_org_id, self.f.project.cvat_org_slug = 7, "acme"
        self.f.project.save()
        self.newbie = make_user("newbie")
        CvatAccount.objects.create(user=self.newbie, cvat_user_id=88, cvat_username="cvat88")

    def _add(self, fake):
        from unittest import mock

        with mock.patch("cvat_integration.membership.CvatClient", return_value=fake):
            return self.f.client(self.f.pm).post(
                self.f.url("members/"), {"user": self.newbie.id, "roles": ["annotator"]}, format="json"
            )

    def test_adding_member_invites_them_to_cvat_org(self):
        fake = FakeOrgCvat()
        response = self._add(fake)
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(fake.invited, [("acme", "u88@x.local", "worker")])
        self.assertEqual(response.data["cvat_membership"], {"added": ["cvat88"], "warnings": []})

    def test_already_member_is_not_invited_again(self):
        fake = FakeOrgCvat(members=(50, 88))
        self._add(fake)
        self.assertEqual(fake.invited, [])

    def test_cvat_account_without_email_returns_warning(self):
        fake = FakeOrgCvat(emails={88: ""})
        response = self._add(fake)
        self.assertEqual(response.status_code, 201)  # vẫn thêm trên VanoHub
        self.assertEqual(fake.invited, [])
        self.assertIn("chưa có email", response.data["cvat_membership"]["warnings"][0])

    def test_member_not_linked_to_cvat_is_skipped(self):
        from cvat_integration.membership import ensure_org_members

        fake = FakeOrgCvat()
        self.assertEqual(ensure_org_members(self.f.project, [self.f.ann1], fake), {"added": [], "warnings": []})
        self.assertEqual(fake.invited, [])

    def test_ensure_all_members_adds_only_missing_linked_ones(self):
        from accounts.models import RoleAssignment
        from cvat_integration.membership import ensure_org_members

        RoleAssignment.objects.create(user=self.newbie, project=self.f.project, role="annotator")
        fake = FakeOrgCvat()
        result = ensure_org_members(self.f.project, client=fake)
        self.assertEqual((result["added"], [e for _, e, _ in fake.invited]), (["cvat88"], ["u88@x.local"]))


class CvatIssueSyncTests(TestCase):
    """Issue QC1 ghi trên CVAT → "Số lỗi sai" của Anno."""

    def setUp(self):
        from accounts.testing import ProjectFixture
        from cvat_integration.models import CvatAccount

        self.f = ProjectFixture()
        self.f.project.cvat_org_slug = "acme"
        self.f.project.save()
        CvatAccount.objects.create(user=self.f.qc1, cvat_user_id=61, cvat_username="qc1")
        CvatAccount.objects.create(user=self.f.ann1, cvat_user_id=62, cvat_username="ann1")
        self.job = self.f.job(status=JobStatus.REWORK, cvat_job_id=501, annotator=self.f.ann1)

    def _fake(self, issues, comments):
        class Fake:
            def _get_all(self, path, params=None):
                return {"issues": issues, "comments": comments}[path]

        return Fake()

    def _issue(self, iid, owner, resolved=False):
        return {
            "id": iid,
            "job": 501,
            "frame": 3,
            "owner": {"id": owner},
            "resolved": resolved,
            "created_date": timezone.now().isoformat(),
        }

    def test_qc1_issues_count_as_annotator_errors(self):
        from cvat_integration.issues import sync_issues

        fake = self._fake(
            [self._issue(1, 61), self._issue(2, 61, resolved=True), self._issue(3, 62)],
            [{"id": 10, "issue": 1, "message": "Lông mày lệch", "created_date": "2026-01-01T00:00:00Z"}],
        )
        self.assertEqual(sync_issues(self.f.project, fake), {"issues": 3, "issues_created": 3})
        data = self.f.client(self.f.ann1).get(self.f.url("my/dashboard/")).data["errors"]
        # Issue #3 do chính Anno viết → không tính.
        self.assertEqual((data["total"], data["open"], data["resolved"]), (2, 1, 1))
        self.assertIn("Lông mày lệch", [e["message"] for e in data["recent"]])

    def test_issue_deleted_on_cvat_is_soft_flagged_in_rework_and_removed_in_qc_stage(self):
        from cvat_integration.issues import sync_issues
        from jobs.models import CvatIssue

        # Khi job đang ở REWORK (tay Annotator), xóa issue QC trên CVAT bị gắn cờ source_missing + tampered thay vì mất dấu
        sync_issues(self.f.project, self._fake([self._issue(1, 61), self._issue(2, 61)], []))
        sync_issues(self.f.project, self._fake([self._issue(1, 61)], []))
        flagged = CvatIssue.objects.get(cvat_issue_id=2)
        self.assertTrue(flagged.source_missing)
        self.assertTrue(flagged.tampered)

        # Khi job đang ở bước kiểm duyệt QC (QC1_REVIEWING), QC xóa nháp trên CVAT thì xóa sạch bản ghi
        self.job.status = JobStatus.QC1_REVIEWING
        self.job.save(update_fields=["status"])
        sync_issues(self.f.project, self._fake([self._issue(1, 61)], []))
        self.assertEqual(list(CvatIssue.objects.values_list("cvat_issue_id", flat=True)), [1])


class _LinkedOrgFixture:
    """Organization đã gắn CVAT org #7 / project #900 / task #5 (khớp FakeCvat)."""

    def setUp(self):
        from accounts.testing import ProjectFixture

        self.f = ProjectFixture()
        self.f.project.cvat_org_id = 7
        self.f.project.save()
        self.f.dataset.cvat_project_id = 900
        self.f.dataset.save()
        self.f.batch.cvat_task_id = 5
        self.f.batch.save()


class Qc2OnValidationStageTests(_LinkedOrgFixture, TestCase):
    """Bước QC2 ở stage validation (CVAT chỉ cho ghi issue ở stage này); phân biệt với QC1 bằng trạng thái VanoHub."""

    def _sync(self, job_id, state):
        cvat = FakeCvat([{"id": job_id, "stage": "validation", "state": state}])
        sync.sync_organization(self.f.project, self.f.pm, client=cvat)
        return cvat

    def test_qc1_pass_stays_on_validation_as_pending_qc2(self):
        job = self.f.job(status=JobStatus.QC1_REVIEWING, cvat_job_id=601)
        cvat = self._sync(601, "completed")
        job.refresh_from_db()
        self.assertEqual((job.status, job.cvat_stage, job.cvat_state), (JobStatus.PENDING_QC2, "validation", "new"))
        self.assertIn((601, {"stage": "validation", "state": "new"}), cvat.pushed)

    def test_qc2_in_progress_on_validation_stays_pending_qc2(self):
        job = self.f.job(status=JobStatus.PENDING_QC2, cvat_job_id=602)
        self._sync(602, "in progress")
        job.refresh_from_db()
        self.assertEqual(job.status, JobStatus.PENDING_QC2)

    def test_qc2_completed_on_validation_approves_and_passes_sample(self):
        from quality.qc2 import ensure_qc2_sample

        job = self.f.job(status=JobStatus.PENDING_QC2, cvat_job_id=603, frame_count=10)
        sample = ensure_qc2_sample(job, auditor=self.f.qc2)
        assert sample is not None
        cvat = self._sync(603, "completed")
        job.refresh_from_db()
        sample.refresh_from_db()
        self.assertEqual((job.status, sample.result), (JobStatus.APPROVED, "pass"))
        self.assertIn((603, {"stage": "acceptance", "state": "completed"}), cvat.pushed)

    def test_qc2_rejected_on_validation_goes_back_to_anno_and_rejects_sample(self):
        from quality.qc2 import ensure_qc2_sample

        job = self.f.job(status=JobStatus.PENDING_QC2, cvat_job_id=604, frame_count=10)
        sample = ensure_qc2_sample(job, auditor=self.f.qc2)
        assert sample is not None
        self._sync(604, "rejected")
        job.refresh_from_db()
        sample.refresh_from_db()
        self.assertEqual((job.status, job.rework_round, sample.result), (JobStatus.REWORK, 1, "reject"))

    def test_qc1_rejected_still_goes_back_to_anno(self):
        job = self.f.job(status=JobStatus.QC1_REVIEWING, cvat_job_id=605)
        self._sync(605, "rejected")
        job.refresh_from_db()
        self.assertEqual((job.status, job.rework_round), (JobStatus.REWORK, 1))


class QcMovesStageToAcceptanceTests(_LinkedOrgFixture, TestCase):
    """QC tự chuyển stage sang acceptance trên CVAT = xong bước của mình."""

    def _sync_acceptance(self, job_id, state):
        cvat = FakeCvat([{"id": job_id, "stage": "acceptance", "state": state}])
        sync.sync_organization(self.f.project, self.f.pm, client=cvat)
        return cvat

    def test_qc1_moving_to_acceptance_goes_to_qc2_not_approved(self):
        job = self.f.job(status=JobStatus.QC1_REVIEWING, cvat_job_id=611)
        cvat = self._sync_acceptance(611, "completed")
        job.refresh_from_db()
        self.assertEqual((job.status, job.cvat_stage, job.cvat_state), (JobStatus.PENDING_QC2, "validation", "new"))
        self.assertIn((611, {"stage": "validation", "state": "new"}), cvat.pushed)

    def test_qc2_moving_to_acceptance_approves_immediately(self):
        from quality.qc2 import ensure_qc2_sample

        job = self.f.job(status=JobStatus.PENDING_QC2, cvat_job_id=612, frame_count=10)
        sample = ensure_qc2_sample(job, auditor=self.f.qc2)
        assert sample is not None
        cvat = self._sync_acceptance(612, "new")
        job.refresh_from_db()
        sample.refresh_from_db()
        self.assertEqual(
            (job.status, job.cvat_stage, job.cvat_state, sample.result),
            (JobStatus.APPROVED, "acceptance", "completed", "pass"),
        )
        self.assertIn((612, {"stage": "acceptance", "state": "completed"}), cvat.pushed)


class AutoQcTests(_LinkedOrgFixture, TestCase):
    """Auto QC 2D: chỉ hỗ trợ Anno — job bật Auto QC chưa giao QC1 khi nộp, có lỗi / cảnh báo thì trả lại Anno
    (không tính rework), sạch thì giao QC1."""

    sent: tuple[str, Any]  # (url, headers) captured by the patched Session.post
    sessions: list[Any]

    def setUp(self):
        super().setUp()
        from unittest import mock

        from django.test import override_settings

        self._settings = override_settings(AUTO_QC_URL="http://autoqc", AUTO_QC_SECRET="s", AUTO_QC_TIMEOUT_MINUTES=10)
        self._settings.enable()
        self.addCleanup(self._settings.disable)
        self.job = self.f.job(status=JobStatus.ANNOTATING, cvat_job_id=701, annotator=self.f.ann1, auto_qc_enabled=True)
        self.tool = {"accepted": True, "status": {}}
        self.sessions = []
        test_case = self

        class FakeSession:
            def __init__(self):
                self.trust_env = True

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def post(self, url, data=None, headers=None, timeout=None, allow_redirects=None, **_kwargs):
                assert self.trust_env is False
                assert allow_redirects is False
                test_case.sent = (url, headers)
                return mock.Mock(status_code=200, ok=True, json=lambda: {"accepted": test_case.tool["accepted"]})

            def get(self, url, params=None, timeout=None, allow_redirects=None, **_kwargs):
                assert self.trust_env is False
                assert allow_redirects is False
                response = mock.Mock(status_code=200)
                response.raise_for_status = lambda: None
                response.json = lambda: {"jobs": test_case.tool["status"]}
                return response

        def make_session():
            sess = FakeSession()
            test_case.sessions.append(sess)
            return sess

        patcher = mock.patch("cvat_integration.auto_qc.requests.Session", side_effect=make_session)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _sync(self, state, objects=5):
        self.cvat = FakeCvat(
            [{"id": 701, "stage": "annotation", "state": state, "updated_date": timezone.now().isoformat()}],
            objects=objects,
        )
        sync.sync_organization(self.f.project, self.f.pm, client=self.cvat)
        self.job.refresh_from_db()

    def _tool_done(self, errors=0, warnings=0, status="done"):
        from datetime import timedelta

        self.tool["status"] = {
            "701": {
                "status": status,
                "finished": (timezone.now() + timedelta(seconds=1)).isoformat(),
                "errors": errors,
                "warnings": warnings,
            }
        }

    def test_submit_with_auto_qc_holds_job_and_sends_signed_request(self):
        self._sync("completed")
        self.assertEqual((self.job.status, self.job.auto_qc_state), (JobStatus.ANNOTATING, "running"))
        self.assertNotIn((701, {"stage": "validation", "state": "new"}), self.cvat.pushed)
        self.assertTrue(self.sent[0].endswith("/webhook"))
        self.assertTrue(self.sent[1]["X-Signature-256"].startswith("sha256="))
        self.assertTrue(self.sessions)
        self.assertTrue(all(s.trust_env is False for s in self.sessions))

    def test_errors_go_back_to_anno_without_rework(self):
        self._sync("completed")
        self._tool_done(errors=2)
        self._sync("rejected")  # tool đã trả job trên CVAT
        self.assertEqual((self.job.auto_qc_state, self.job.auto_qc_errors, self.job.auto_qc_runs), ("issues", 2, 1))
        self.assertEqual((self.job.status, self.job.rework_round), (JobStatus.ANNOTATING, 0))

    def test_warnings_only_also_go_back_to_anno(self):
        self._sync("completed")
        self._tool_done(warnings=1)
        self._sync("completed")
        self.assertEqual(self.job.auto_qc_state, "issues")
        self.assertIn((701, {"state": "rejected"}), self.cvat.pushed)
        self.assertEqual(self.job.rework_round, 0)

    def test_clean_result_passes_to_qc1_and_records_submission(self):
        self._sync("completed")
        self._tool_done()
        self._sync("completed")
        self.assertEqual(
            (self.job.auto_qc_state, self.job.status, self.job.cvat_stage),
            ("passed", JobStatus.PENDING_QC1, "validation"),
        )
        self.assertEqual(self.job.submissions.count(), 1)

    def test_tool_unreachable_goes_straight_to_qc1(self):
        self.tool["accepted"] = False
        self._sync("completed")
        self.assertEqual((self.job.auto_qc_state, self.job.status), ("failed", JobStatus.PENDING_QC1))

    def test_timeout_goes_to_qc1(self):
        from datetime import timedelta

        self._sync("completed")
        type(self.job).objects.filter(pk=self.job.pk).update(auto_qc_started_at=timezone.now() - timedelta(minutes=11))
        self._sync("completed")
        self.assertEqual((self.job.auto_qc_state, self.job.status), ("failed", JobStatus.PENDING_QC1))

    def test_auto_qc_off_goes_to_qc1_directly(self):
        type(self.job).objects.filter(pk=self.job.pk).update(auto_qc_enabled=False)
        self._sync("completed")
        self.assertEqual((self.job.auto_qc_state, self.job.status), ("", JobStatus.PENDING_QC1))

    def test_annotator_toggles_auto_qc_on_own_job_only(self):
        client = self.f.client(self.f.ann1)
        url = self.f.url(f"my/jobs/{self.job.id}/auto-qc/")
        response = client.post(url, {"enabled": False}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        self.job.refresh_from_db()
        self.assertFalse(self.job.auto_qc_enabled)
        self.assertEqual(self.f.client(self.f.ann2).post(url, {"enabled": True}, format="json").status_code, 404)


class MyCvatSyncTests(TestCase):
    """POST /api/projects/{id}/my/cvat-sync/ và sync_batch()."""

    def setUp(self):
        self.f = ProjectFixture("MYSYNC")

    def test_my_cvat_sync_scoped_by_role_and_isolates_outsiders(self):
        from contextlib import nullcontext
        from unittest.mock import patch

        from accounts.testing import make_user
        from cvat_integration.client import CvatError, CvatNotFoundError
        from quality.qc2 import ensure_qc2_sample

        from .models import Batch

        ann1_client = self.f.client(self.f.ann1)
        qc1_client = self.f.client(self.f.qc1)
        qc2_client = self.f.client(self.f.qc2)
        outsider = self.f.client(make_user("my_sync_outsider"))

        # Non-member isolation (404), unlinked org (400), and /cvat-sync/ remains 403 for non-PM roles
        self.assertEqual(outsider.post(self.f.url("my/cvat-sync/"), {}, format="json").status_code, 404)
        self.assertEqual(ann1_client.post(self.f.url("my/cvat-sync/"), {}, format="json").status_code, 400)
        self.assertEqual(qc1_client.post(self.f.url("cvat-sync/"), {}, format="json").status_code, 403)
        self.assertEqual(qc2_client.post(self.f.url("cvat-sync/"), {}, format="json").status_code, 403)

        self.f.project.cvat_org_id = 1
        self.f.project.cvat_org_slug = "org-1"
        self.f.project.save(update_fields=["cvat_org_id", "cvat_org_slug"])

        # Empty held jobs -> 200 with 0 batches without opening CVAT client
        with patch("projects.views.CvatClient") as mock_client_cls:
            empty_res = ann1_client.post(self.f.url("my/cvat-sync/"), {}, format="json")
        self.assertEqual(empty_res.status_code, 200)
        self.assertEqual(empty_res.data, {"batches": 0, "updated": 0, "total": 0, "missing": 0})
        mock_client_cls.assert_not_called()

        # Setup 3 batches: ann1 holds b_ann, qc1 holds b_qc1, qc2 holds b_qc2 (ann2's batch ignored for ann1)
        b_ann = self.f.batch
        b_ann.cvat_task_id = 101
        b_ann.save(update_fields=["cvat_task_id"])
        b_qc1 = Batch.objects.create(project=self.f.project, dataset=self.f.dataset, name="B-QC1", cvat_task_id=102)
        b_qc2 = Batch.objects.create(project=self.f.project, dataset=self.f.dataset, name="B-QC2", cvat_task_id=103)

        Job.objects.create(
            project=self.f.project,
            dataset=self.f.dataset,
            batch=b_ann,
            name="J-ANN",
            annotator=self.f.ann1,
            status=JobStatus.ANNOTATING,
        )
        self.f.job(batch=b_qc1, annotator=self.f.ann2, status=JobStatus.PENDING_QC1)
        j_qc2 = Job.objects.create(
            project=self.f.project,
            dataset=self.f.dataset,
            batch=b_qc2,
            name="J-QC2",
            annotator=self.f.ann2,
            status=JobStatus.PENDING_QC2,
        )
        ensure_qc2_sample(j_qc2, auditor=self.f.qc2)

        seen_batches = []

        def fake_sync_batch(batch, actor, client=None, count_objects=False):
            seen_batches.append(batch.id)
            if batch.id == b_qc2.id:
                raise CvatNotFoundError("Task vanished")
            return {"updated": 1, "total": 2}

        with (
            patch("projects.views.CvatClient", return_value=nullcontext(object())),
            patch("projects.views.sync_batch", side_effect=fake_sync_batch),
        ):
            r_ann = ann1_client.post(self.f.url("my/cvat-sync/"), {"count_objects": True}, format="json")
            r_qc1 = qc1_client.post(self.f.url("my/cvat-sync/"), {}, format="json")
            r_qc2 = qc2_client.post(self.f.url("my/cvat-sync/"), {}, format="json")

        self.assertEqual(r_ann.status_code, 200)
        self.assertEqual(r_ann.data, {"batches": 1, "updated": 1, "total": 2, "missing": 0})
        self.assertEqual(r_qc1.status_code, 200)
        self.assertEqual(r_qc1.data, {"batches": 1, "updated": 1, "total": 2, "missing": 0})
        self.assertEqual(r_qc2.status_code, 200)
        self.assertEqual(r_qc2.data, {"batches": 1, "updated": 0, "total": 0, "missing": 1})
        self.assertEqual(seen_batches, [b_ann.id, b_qc1.id, b_qc2.id])

        # CVAT error sanitized to 502 (strips internal URL and secret tokens)
        with (
            patch("projects.views.CvatClient", return_value=nullcontext(object())),
            patch(
                "projects.views.sync_batch",
                side_effect=CvatError("Loi tai http://10.88.1.9:8080/api token=secret123"),
            ),
        ):
            r_err = ann1_client.post(self.f.url("my/cvat-sync/"), {}, format="json")
        self.assertEqual(r_err.status_code, 502)
        self.assertNotIn("10.88.1.9", r_err.data["detail"])
        self.assertNotIn("secret123", r_err.data["detail"])

    def test_sync_batch_updates_existing_jobs_and_handles_unlinked_batch(self):
        self.assertEqual(sync.sync_batch(self.f.batch, self.f.pm), {"updated": 0, "total": 0})

        self.f.batch.cvat_task_id = 55
        self.f.batch.save(update_fields=["cvat_task_id"])
        job = self.f.job(status=JobStatus.ANNOTATING, cvat_job_id=801, frame_count=10)
        cvat = FakeCvat([{"id": 801, "stage": "annotation", "state": "completed"}], objects=12)
        res = sync.sync_batch(self.f.batch, self.f.ann1, client=cvat, count_objects=True)
        self.assertEqual(res, {"updated": 1, "total": 1})
        job.refresh_from_db()
        self.assertEqual(job.status, JobStatus.PENDING_QC1)
        self.assertEqual(job.object_count, 12)


class ProjectSecurityHardeningTests(TestCase):
    """Kiểm tra thu hồi token, quản lý credential, Cache-Control, throttle user-search, CVAT error và chống oracle."""

    def setUp(self):
        from django.core.cache import cache

        cache.clear()
        self.addCleanup(cache.clear)
        self.f = ProjectFixture("Sec")
        self.pm = self.f.client(self.f.pm)

    def _jwt_pair(self, user, password: str | None = None):
        client = APIClient()
        secret = password if password is not None else "pw"
        res = client.post(reverse("token_obtain_pair"), {"username": user.username, "password": secret}, format="json")
        self.assertEqual(res.status_code, 200, res.data)
        return res.data["access"], res.data["refresh"]

    def _assert_revoked(self, access, refresh):
        c = APIClient()
        c.credentials(HTTP_AUTHORIZATION=f"Bearer {access}")
        self.assertEqual(c.get(reverse("me")).status_code, 401)
        c.credentials()
        self.assertEqual(c.post(reverse("token_refresh"), {"refresh": refresh}, format="json").status_code, 401)

    def test_cache_control_no_store_on_credential_create_and_reset(self):
        created = self.pm.post(
            self.f.url("members/"),
            {"full_name": "Lê Thị Bảo Mật", "roles": ["annotator"]},
            format="json",
        )
        self.assertEqual(created.status_code, 201, created.data)
        self.assertEqual(created.headers.get("Cache-Control"), "no-store")

        uid = created.data["user"]["id"]
        cred = self.pm.get(self.f.url(f"members/{uid}/credential/"))
        self.assertEqual(cred.status_code, 200)
        self.assertEqual(cred.headers.get("Cache-Control"), "no-store")

        reset = self.pm.post(self.f.url(f"members/{uid}/reset-password/"))
        self.assertEqual(reset.status_code, 200)
        self.assertEqual(reset.headers.get("Cache-Control"), "no-store")

    def test_credential_target_manageability_blocks_privileged_and_multiorg_users(self):
        from accounts.testing import make_user

        other_project = Project.objects.create(name="OtherOrg")
        su_target = User.objects.create_superuser("su_target", "su@x.local", "pw")
        RoleAssignment.objects.create(user=su_target, role=Role.ANNOTATOR, project=self.f.project)

        staff_target = User.objects.create_user("staff_target", password="pw", is_staff=True)
        RoleAssignment.objects.create(user=staff_target, role=Role.ANNOTATOR, project=self.f.project)

        multi_target = make_user("multi_target", Role.ANNOTATOR, project=self.f.project)
        RoleAssignment.objects.create(user=multi_target, role=Role.ANNOTATOR, project=other_project)

        for target in (su_target, staff_target, self.f.pm, multi_target):
            self.assertEqual(self.pm.get(self.f.url(f"members/{target.id}/credential/")).status_code, 400)
            self.assertEqual(self.pm.post(self.f.url(f"members/{target.id}/reset-password/")).status_code, 400)

        # Superuser actor có thể thao tác credential thành viên đa org / staff (không phải chính mình).
        su_actor = User.objects.create_superuser("su_actor", "sua@x.local", "pw")
        RoleAssignment.objects.create(user=su_actor, role=Role.PROJECT_MANAGER, project=self.f.project)
        su_client = self.f.client(su_actor)
        self.assertEqual(su_client.get(self.f.url(f"members/{multi_target.id}/credential/")).status_code, 200)
        self.assertEqual(su_client.post(self.f.url(f"members/{multi_target.id}/reset-password/")).status_code, 200)

    def test_reset_password_and_member_or_role_removal_revoke_target_tokens(self):
        access, refresh = self._jwt_pair(self.f.ann1)
        res_reset = self.pm.post(self.f.url(f"members/{self.f.ann1.id}/reset-password/"))
        self.assertEqual(res_reset.status_code, 200)
        self._assert_revoked(access, refresh)

        # Role removal via DELETE /members/{id}/roles/{role}/
        RoleAssignment.objects.create(user=self.f.ann1, role=Role.QC1, project=self.f.project)
        access2, refresh2 = self._jwt_pair(self.f.ann1, password=res_reset.data["password"])
        self.assertEqual(self.pm.delete(self.f.url(f"members/{self.f.ann1.id}/roles/qc1/")).status_code, 200)
        self._assert_revoked(access2, refresh2)

        # Adding role via PATCH without removing keeps tokens; removing via PATCH revokes tokens.
        access3, refresh3 = self._jwt_pair(self.f.ann1, password=res_reset.data["password"])
        patch_add = self.pm.patch(
            self.f.url(f"members/{self.f.ann1.id}/"), {"roles": ["annotator", "qc1"]}, format="json"
        )
        self.assertEqual(patch_add.status_code, 200)
        c = APIClient()
        c.credentials(HTTP_AUTHORIZATION=f"Bearer {access3}")
        self.assertEqual(c.get(reverse("me")).status_code, 200)

        patch_rem = self.pm.patch(self.f.url(f"members/{self.f.ann1.id}/"), {"roles": ["annotator"]}, format="json")
        self.assertEqual(patch_rem.status_code, 200)
        self._assert_revoked(access3, refresh3)

        # Member removal via DELETE /members/{id}/
        access4, refresh4 = self._jwt_pair(self.f.ann1, password=res_reset.data["password"])
        self.assertEqual(self.pm.delete(self.f.url(f"members/{self.f.ann1.id}/")).status_code, 200)
        self._assert_revoked(access4, refresh4)

    def test_user_search_throttling_returns_429(self):
        from django.conf import settings
        from django.test import override_settings

        with override_settings(
            REST_FRAMEWORK={
                **settings.REST_FRAMEWORK,
                "DEFAULT_THROTTLE_RATES": {
                    **settings.REST_FRAMEWORK.get("DEFAULT_THROTTLE_RATES", {}),
                    "user_search": "2/minute",
                },
            }
        ):
            for _ in range(2):
                self.assertEqual(self.pm.get(self.f.url("user-search/?q=ann")).status_code, 200)
            self.assertEqual(self.pm.get(self.f.url("user-search/?q=ann")).status_code, 429)

    def test_cvat_gateway_errors_are_sanitized_across_project_views(self):
        from unittest.mock import MagicMock, patch

        from cvat_integration.client import CvatError

        self.f.project.cvat_org_id = 77
        self.f.project.save(update_fields=["cvat_org_id"])
        self.f.dataset.cvat_project_id = 99
        self.f.dataset.save(update_fields=["cvat_project_id"])
        leak = CvatError("Cannot reach http://10.99.0.5:8080/api/v1 token=topsecret999")
        fake_client = MagicMock()
        fake_client.__enter__.return_value = fake_client
        fake_client.update_organization.side_effect = leak

        with patch("cvat_integration.client.CvatClient", return_value=fake_client):
            r1 = self.pm.patch(self.f.url("settings/"), {"name": "NewOrg"}, format="json")
        self.assertEqual(r1.status_code, 502)
        self.assertNotIn("10.99.0.5", r1.data["detail"])
        self.assertNotIn("topsecret999", r1.data["detail"])

        with patch("projects.views.dataset_labels", side_effect=leak):
            r2 = self.pm.get(self.f.url(f"datasets/{self.f.dataset.id}/labels/"))
        self.assertEqual(r2.status_code, 200)
        self.assertNotIn("10.99.0.5", r2.data["detail"])
        self.assertNotIn("topsecret999", r2.data["detail"])

        with patch("projects.views.sync_organization", side_effect=leak):
            r3 = self.pm.post(self.f.url("cvat-sync/"), {}, format="json")
        self.assertEqual(r3.status_code, 502)
        self.assertNotIn("10.99.0.5", r3.data["detail"])
        self.assertNotIn("topsecret999", r3.data["detail"])

    def test_cross_project_id_oracle_equivalence(self):
        from accounts.testing import make_user
        from teams.models import Team

        other = ProjectFixture("OtherOracle")
        foreign_team = Team.objects.create(project=other.project, name="ForeignTeam")
        candidate = make_user("oracle_candidate")
        missing_id = 999999

        # AddExistingMemberSerializer.team
        r_missing_add = self.pm.post(
            self.f.url("members/"), {"user": candidate.id, "roles": ["annotator"], "team": missing_id}, format="json"
        )
        r_foreign_add = self.pm.post(
            self.f.url("members/"),
            {"user": candidate.id, "roles": ["annotator"], "team": foreign_team.id},
            format="json",
        )
        self.assertEqual(r_missing_add.status_code, 400)
        self.assertEqual(r_foreign_add.status_code, 400)
        self.assertEqual(r_missing_add.data, r_foreign_add.data)

        # CreateMemberSerializer.team
        r_missing_create = self.pm.post(
            self.f.url("members/"),
            {"full_name": "Oracle User", "roles": ["annotator"], "team": missing_id},
            format="json",
        )
        r_foreign_create = self.pm.post(
            self.f.url("members/"),
            {"full_name": "Oracle User", "roles": ["annotator"], "team": foreign_team.id},
            format="json",
        )
        self.assertEqual(r_missing_create.status_code, 400)
        self.assertEqual(r_foreign_create.status_code, 400)
        self.assertEqual(r_missing_create.data, r_foreign_create.data)

        # BatchSerializer.team
        r_missing_batch = self.pm.patch(self.f.url(f"batches/{self.f.batch.id}/"), {"team": missing_id}, format="json")
        r_foreign_batch = self.pm.patch(
            self.f.url(f"batches/{self.f.batch.id}/"), {"team": foreign_team.id}, format="json"
        )
        self.assertEqual(r_missing_batch.status_code, 400)
        self.assertEqual(r_foreign_batch.status_code, 400)
        self.assertEqual(r_missing_batch.data, r_foreign_batch.data)

        # DeliverySerializer.batch
        r_missing_deliv = self.pm.post(self.f.url("deliveries/"), {"batch": missing_id}, format="json")
        r_foreign_deliv = self.pm.post(self.f.url("deliveries/"), {"batch": other.batch.id}, format="json")
        self.assertEqual(r_missing_deliv.status_code, 400)
        self.assertEqual(r_foreign_deliv.status_code, 400)
        self.assertEqual(r_missing_deliv.data, r_foreign_deliv.data)

        # AnnouncementSerializer.target_team
        r_missing_ann = self.pm.post(
            self.f.url("announcements/"), {"content": "hi", "target_team": missing_id}, format="json"
        )
        r_foreign_ann = self.pm.post(
            self.f.url("announcements/"), {"content": "hi", "target_team": foreign_team.id}, format="json"
        )
        self.assertEqual(r_missing_ann.status_code, 400)
        self.assertEqual(r_foreign_ann.status_code, 400)
        self.assertEqual(r_missing_ann.data, r_foreign_ann.data)

    def test_patch_pm_with_qc2_does_not_create_synthetic_qc2_role_and_out_of_range_role_add_404(self):
        patch_res = self.pm.patch(
            self.f.url(f"members/{self.f.pm.id}/"),
            {"roles": ["qc2", "annotator"]},
            format="json",
        )
        self.assertEqual(patch_res.status_code, 200, patch_res.data)
        self.assertFalse(RoleAssignment.objects.filter(project=self.f.project, user=self.f.pm, role=Role.QC2).exists())
        self.assertTrue(
            RoleAssignment.objects.filter(project=self.f.project, user=self.f.pm, role=Role.ANNOTATOR).exists()
        )

        # Out-of-range int64 user_id on POST .../roles/ must return 404 (not 500 DataError).
        overflow_res = self.pm.post(
            self.f.url("members/999999999999999999999/roles/"),
            {"role": Role.QC1},
            format="json",
        )
        self.assertEqual(overflow_res.status_code, 404)
