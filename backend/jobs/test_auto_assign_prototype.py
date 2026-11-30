from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from django.db import IntegrityError, connection, transaction
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from accounts.models import Role
from accounts.testing import ProjectFixture, make_user
from cvat_integration.assignee import drain_cvat_outbox
from cvat_integration.models import CvatAccount, CvatAssigneeOutbox
from cvat_integration.schemas import CvatJobPayload
from cvat_integration.sync.assignment import build_assignee_sync_context, reconcile_inbound_assignee
from cvat_integration.sync.org import sync_organization
from jobs.auto_assign import compute_member_caps, smart_auto_assign
from jobs.models import Job, JobStatus
from jobs.services import submit_annotation
from projects.models import ActivityLog, Batch, Project, UserNotification
from teams.models import Team, TeamMember


class _ProtoSyncClient:
    """Fake CVAT client matching CvatClient sync & assignee PATCH methods."""

    def __init__(self, remote_jobs, *, org_id=7, org_slug="acme", project_id=10, task_id=20):
        self.remote_jobs = remote_jobs
        self.org_id = org_id
        self.org_slug = org_slug
        self.project_id = project_id
        self.task_id = task_id
        self.pushed: list[tuple[int, int | None]] = []
        self.patch_ts = "2026-11-29T10:00:00Z"

    def close(self):
        return None

    def list_org_projects(self, org_id):
        return [{"id": self.project_id, "name": "D1", "organization": {"id": self.org_id, "slug": self.org_slug}}]

    def list_project_tasks(self, project_id):
        return [{"id": self.task_id, "name": "B1", "project_id": self.project_id, "size": 10}]

    def list_task_jobs(self, task_id):
        return list(self.remote_jobs)

    def list_memberships(self, org_id):
        ids = {
            j["assignee"]["id"]
            for j in self.remote_jobs
            if isinstance(j.get("assignee"), dict) and j["assignee"].get("id")
        } | {uid for _, uid in self.pushed if uid} | {11, 33, 50}
        return [{"user": {"id": uid}, "is_active": True} for uid in sorted(ids)]

    def get_user(self, cvat_user_id):
        return {"id": cvat_user_id, "username": f"u{cvat_user_id}", "email": f"u{cvat_user_id}@local.test"}

    def set_job_assignee(self, job_id, cvat_user_id):
        self.pushed.append((job_id, cvat_user_id))
        return {"id": job_id, "assignee": cvat_user_id, "assignee_updated_date": self.patch_ts}


class Qc1WipLimitAndSmartAssignTests(TestCase):
    def setUp(self):
        self.f = ProjectFixture()
        self.pm = self.f.client(self.f.pm)
        self.ann1_client = self.f.client(self.f.ann1)
        self.outsider = self.f.client(make_user("outsider_proto"))

    def test_qc1_wip_defaults_to_half_and_enforces_strictly_lower_than_annotator(self):
        self.assertIsNone(self.f.project.qc1_wip_limit)
        self.assertEqual(self.f.project.annotator_wip_limit, 2)
        self.assertEqual(self.f.project.effective_qc1_wip_limit, 1)

        res = self.pm.patch(
            f"/api/projects/{self.f.project.pk}/settings/",
            {"annotator_wip_limit": 6},
            format="json",
        )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data["effective_qc1_wip_limit"], 3)

        bad = self.pm.patch(
            f"/api/projects/{self.f.project.pk}/settings/",
            {"qc1_wip_limit": 6},
            format="json",
        )
        self.assertEqual(bad.status_code, 400)

        ok = self.pm.patch(
            f"/api/projects/{self.f.project.pk}/settings/",
            {"qc1_wip_limit": 4, "auto_assign_on_submit": True, "auto_assign_on_sync": True},
            format="json",
        )
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(ok.data["qc1_wip_limit"], 4)
        self.assertEqual(ok.data["effective_qc1_wip_limit"], 4)
        self.assertTrue(ok.data["auto_assign_on_submit"])
        self.assertTrue(ok.data["auto_assign_on_sync"])

        bad_lower = self.pm.patch(
            f"/api/projects/{self.f.project.pk}/settings/",
            {"annotator_wip_limit": 4},
            format="json",
        )
        self.assertEqual(bad_lower.status_code, 400)

        with self.assertRaises(IntegrityError), transaction.atomic():
            Project.objects.create(name="BadQC1Wip", annotator_wip_limit=4, qc1_wip_limit=4)

        self.f.project.refresh_from_db()
        self.assertEqual(compute_member_caps(self.f.project, 4), (4, 2))
        self.assertEqual(compute_member_caps(self.f.project, 3), (3, 1))

    def test_auto_assign_rbac_dry_run_smart_scoring_team_and_four_eyes(self):
        self.f.project.annotator_wip_limit = 4
        self.f.project.qc1_wip_limit = None  # effective QC1 = 2
        self.f.project.save(update_fields=["annotator_wip_limit", "qc1_wip_limit"])

        team_a = Team.objects.create(project=self.f.project, name="Team A")
        team_b = Team.objects.create(project=self.f.project, name="Team B")
        TeamMember.objects.create(team=team_a, user=self.f.ann1, capacity=4)
        TeamMember.objects.create(team=team_a, user=self.f.ann2, capacity=4)
        ann3 = make_user("ann3_b", Role.ANNOTATOR, project=self.f.project)
        TeamMember.objects.create(team=team_b, user=ann3, capacity=4)
        CvatAccount.objects.create(user=self.f.ann1, cvat_user_id=101, cvat_username="ann1")
        CvatAccount.objects.create(user=self.f.ann2, cvat_user_id=102, cvat_username="ann2")

        batch_a = Batch.objects.create(
            project=self.f.project,
            dataset=self.f.dataset,
            name="Batch A",
            team=team_a,
        )
        now = timezone.now()
        # Give ann1 one heavy active job (300 objects) so smart scoring prefers ann2 (0 load)
        Job.objects.create(
            project=self.f.project,
            dataset=self.f.dataset,
            batch=batch_a,
            name="HeavyExisting",
            status=JobStatus.ANNOTATING,
            annotator=self.f.ann1,
            object_count=300,
        )
        j_overdue = Job.objects.create(
            project=self.f.project,
            dataset=self.f.dataset,
            batch=batch_a,
            name="OverdueJob",
            status=JobStatus.PENDING_ANNOTATION,
            deadline=now - timedelta(hours=2),
            target_object_count=100,
        )
        j_normal = Job.objects.create(
            project=self.f.project,
            dataset=self.f.dataset,
            batch=batch_a,
            name="NormalJob",
            status=JobStatus.PENDING_ANNOTATION,
            deadline=now + timedelta(days=3),
            target_object_count=50,
        )
        j_conflict = Job.objects.create(
            project=self.f.project,
            dataset=self.f.dataset,
            batch=batch_a,
            name="ConflictJob",
            status=JobStatus.PENDING_ANNOTATION,
            qc1_reviewer=self.f.ann2,
            deadline=now + timedelta(days=4),
        )

        self.assertEqual(
            self.outsider.post(f"/api/projects/{self.f.project.pk}/jobs/auto-assign/", {}, format="json").status_code,
            404,
        )
        self.assertEqual(
            self.ann1_client.post(f"/api/projects/{self.f.project.pk}/jobs/auto-assign/", {}, format="json").status_code,
            403,
        )

        preview = self.pm.post(
            f"/api/projects/{self.f.project.pk}/jobs/auto-assign/",
            {"stage": "annotation", "batch": batch_a.pk, "dry_run": True},
            format="json",
        )
        self.assertEqual(preview.status_code, 200)
        self.assertTrue(preview.data["dry_run"])
        self.assertEqual(preview.data["assigned_count"], 3)
        self.assertEqual(preview.data["assignments"][0]["job_id"], j_overdue.pk)
        self.assertEqual(preview.data["assignments"][0]["user"]["id"], self.f.ann2.pk)
        self.assertEqual(preview.data["assignments"][1]["job_id"], j_normal.pk)
        self.assertEqual(preview.data["assignments"][1]["user"]["id"], self.f.ann2.pk)
        self.assertEqual(preview.data["assignments"][2]["job_id"], j_conflict.pk)
        self.assertEqual(preview.data["assignments"][2]["user"]["id"], self.f.ann1.pk)

        j_overdue.refresh_from_db()
        self.assertIsNone(j_overdue.annotator)

        commit = self.pm.post(
            f"/api/projects/{self.f.project.pk}/jobs/auto-assign/",
            {"stage": "annotation", "batch": batch_a.pk, "dry_run": False},
            format="json",
        )
        self.assertEqual(commit.status_code, 200)
        self.assertEqual(commit.data["assigned_count"], 3)
        j_overdue.refresh_from_db()
        j_normal.refresh_from_db()
        j_conflict.refresh_from_db()
        self.assertEqual(j_overdue.annotator_id, self.f.ann2.pk)
        self.assertEqual(j_normal.annotator_id, self.f.ann2.pk)
        self.assertEqual(j_conflict.annotator_id, self.f.ann1.pk)
        self.assertEqual(Job.objects.filter(annotator=ann3).count(), 0)

    def test_qc1_smart_assign_respects_lower_wip_limit_and_auto_assign_on_submit(self):
        self.f.project.annotator_wip_limit = 4
        self.f.project.qc1_wip_limit = None
        self.f.project.auto_assign_on_submit = True
        self.f.project.save(update_fields=["annotator_wip_limit", "qc1_wip_limit", "auto_assign_on_submit"])

        j1 = Job.objects.create(
            project=self.f.project,
            dataset=self.f.dataset,
            batch=self.f.batch,
            name="Sub1",
            status=JobStatus.ANNOTATING,
            annotator=self.f.ann1,
            qc1_reviewer=None,
        )
        j2 = Job.objects.create(
            project=self.f.project,
            dataset=self.f.dataset,
            batch=self.f.batch,
            name="Sub2",
            status=JobStatus.ANNOTATING,
            annotator=self.f.ann1,
            qc1_reviewer=None,
        )
        j3 = Job.objects.create(
            project=self.f.project,
            dataset=self.f.dataset,
            batch=self.f.batch,
            name="Sub3",
            status=JobStatus.ANNOTATING,
            annotator=self.f.ann1,
            qc1_reviewer=None,
        )

        with patch("jobs.services.schedule_assignee_push"):
            submit_annotation(j1.pk, project=self.f.project, actor=self.f.ann1)
            submit_annotation(j2.pk, project=self.f.project, actor=self.f.ann1)
            submit_annotation(j3.pk, project=self.f.project, actor=self.f.ann1)

        j1.refresh_from_db()
        j2.refresh_from_db()
        j3.refresh_from_db()
        self.assertEqual(j1.qc1_reviewer_id, self.f.qc1.pk)
        self.assertEqual(j2.qc1_reviewer_id, self.f.qc1.pk)
        self.assertIsNone(j3.qc1_reviewer_id)

        res = smart_auto_assign(self.f.project, stage="qc1", actor=self.f.pm)
        self.assertEqual(res["effective_qc1_wip_limit"], 2)
        self.assertEqual(res["assigned_count"], 0)
        self.assertEqual(res["skipped_count"], 1)
        self.assertEqual(res["skipped"][0]["reason"], "all_candidates_at_wip_limit")

    def test_smart_auto_assign_uses_constant_bulk_queries_as_job_count_scales(self):
        self.f.project.annotator_wip_limit = 20
        self.f.project.qc1_wip_limit = 15
        self.f.project.save(update_fields=["annotator_wip_limit", "qc1_wip_limit"])

        team = Team.objects.create(project=self.f.project, name="BulkTeam")
        qc1_b = make_user("qc1_bulk_b", Role.QC1, project=self.f.project)
        TeamMember.objects.create(team=team, user=self.f.ann1, capacity=40)
        TeamMember.objects.create(team=team, user=self.f.ann2, capacity=40)
        TeamMember.objects.create(team=team, user=self.f.qc1, capacity=40)
        TeamMember.objects.create(team=team, user=qc1_b, capacity=40)

        batch_small = Batch.objects.create(project=self.f.project, dataset=self.f.dataset, name="BulkSmall", team=team)
        batch_large = Batch.objects.create(project=self.f.project, dataset=self.f.dataset, name="BulkLarge", team=team)
        due = timezone.now() + timedelta(days=2)

        def _make_jobs(batch: Batch, count: int, *, stage: str) -> list[Job]:
            jobs: list[Job] = []
            for idx in range(count):
                if stage == "annotation":
                    jobs.append(
                        Job.objects.create(
                            project=self.f.project,
                            dataset=self.f.dataset,
                            batch=batch,
                            name=f"{batch.name}-ann-{idx}",
                            status=JobStatus.PENDING_ANNOTATION,
                            annotator=None,
                            deadline=due,
                        )
                    )
                else:
                    job = Job.objects.create(
                        project=self.f.project,
                        dataset=self.f.dataset,
                        batch=batch,
                        name=f"{batch.name}-qc1-{idx}",
                        status=JobStatus.PENDING_QC1,
                        annotator=self.f.ann1,
                        qc1_reviewer=None,
                        deadline=due,
                    )
                    UserNotification.objects.create(
                        recipient=self.f.pm,
                        project=self.f.project,
                        batch=None,
                        job=job,
                        category=UserNotification.Category.REVIEW_NEEDED,
                        title=f"{job.name} cần phân công QC1",
                        body="Chờ phân công",
                        action_url=f"/projects/{self.f.project.id}/jobs",
                        is_pinned_pending=True,
                    )
                    jobs.append(job)
            return jobs

        ann_small = _make_jobs(batch_small, 2, stage="annotation")
        ann_large = _make_jobs(batch_large, 12, stage="annotation")

        with CaptureQueriesContext(connection) as ctx_ann_small:
            res_ann_small = smart_auto_assign(
                self.f.project,
                stage="annotation",
                actor=self.f.pm,
                batch_id=batch_small.pk,
                note="Đợt chia tải",
                push_cvat=False,
            )
        with CaptureQueriesContext(connection) as ctx_ann_large:
            res_ann_large = smart_auto_assign(
                self.f.project,
                stage="annotation",
                actor=self.f.pm,
                batch_id=batch_large.pk,
                note="Đợt chia tải",
                push_cvat=False,
            )

        self.assertEqual(res_ann_small["assigned_count"], 2)
        self.assertEqual(res_ann_large["assigned_count"], 12)
        self.assertEqual(len(ctx_ann_large), len(ctx_ann_small))

        ann_large_ids = [j.pk for j in ann_large]
        self.assertEqual(
            ActivityLog.objects.filter(
                project=self.f.project,
                action="job.assign",
                job_id__in=ann_large_ids,
                note="Đợt chia tải",
            ).count(),
            12,
        )
        ann_notifs = list(
            UserNotification.objects.filter(
                project=self.f.project,
                job_id__in=ann_large_ids,
                category=UserNotification.Category.ASSIGNED,
            )
        )
        self.assertEqual(len(ann_notifs), 12)
        self.assertTrue(all(n.batch_id is None for n in ann_notifs))
        self.assertTrue(
            all(n.action_url == f"/projects/{self.f.project.id}/annotator/jobs/{n.job_id}" for n in ann_notifs)
        )
        self.assertTrue(all("Đợt chia tải" in n.body and "Task BulkLarge." in n.body for n in ann_notifs))

        # QC1 stage also stays O(1) including single bulk unpin
        qc1_small = _make_jobs(batch_small, 2, stage="qc1")
        qc1_large = _make_jobs(batch_large, 12, stage="qc1")

        with CaptureQueriesContext(connection) as ctx_qc1_small:
            res_qc1_small = smart_auto_assign(
                self.f.project,
                stage="qc1",
                actor=self.f.pm,
                batch_id=batch_small.pk,
                push_cvat=False,
            )
        with CaptureQueriesContext(connection) as ctx_qc1_large:
            res_qc1_large = smart_auto_assign(
                self.f.project,
                stage="qc1",
                actor=self.f.pm,
                batch_id=batch_large.pk,
                push_cvat=False,
            )

        self.assertEqual(res_qc1_small["assigned_count"], 2)
        self.assertEqual(res_qc1_large["assigned_count"], 12)
        self.assertEqual(len(ctx_qc1_large), len(ctx_qc1_small))

        qc1_all_ids = [j.pk for j in [*qc1_small, *qc1_large]]
        self.assertFalse(
            UserNotification.objects.filter(
                project=self.f.project,
                job_id__in=qc1_all_ids,
                category=UserNotification.Category.REVIEW_NEEDED,
                is_pinned_pending=True,
            ).exists()
        )
        qc1_notifs = list(
            UserNotification.objects.filter(
                project=self.f.project,
                job_id__in=[j.pk for j in qc1_large],
                category=UserNotification.Category.ASSIGNED,
            )
        )
        self.assertEqual(len(qc1_notifs), 12)
        self.assertTrue(all(n.batch_id is None for n in qc1_notifs))
        self.assertTrue(all(n.action_url == f"/projects/{self.f.project.id}/qc1/work" for n in qc1_notifs))
        self.assertEqual(Job.objects.filter(pk__in=[j.pk for j in ann_small], annotator__isnull=False).count(), 2)

    def test_smart_auto_assign_require_cvat_linked_filters_cvat_jobs_only(self):
        self.f.project.annotator_wip_limit = 4
        self.f.project.save(update_fields=["annotator_wip_limit"])

        # Only ann1 is linked to CVAT; give ann1 a heavier existing job so unlinked ann2 would normally win
        CvatAccount.objects.create(user=self.f.ann1, cvat_user_id=88010, cvat_username="ann1_linked")
        Job.objects.create(
            project=self.f.project,
            dataset=self.f.dataset,
            batch=self.f.batch,
            name="HeavyExistingLinked",
            status=JobStatus.ANNOTATING,
            annotator=self.f.ann1,
            object_count=300,
        )

        cvat_assignable = Job.objects.create(
            project=self.f.project,
            dataset=self.f.dataset,
            batch=self.f.batch,
            name="CvatAssignable",
            status=JobStatus.PENDING_ANNOTATION,
            cvat_job_id=8801,
            annotator=None,
        )
        cvat_unlinked_only = Job.objects.create(
            project=self.f.project,
            dataset=self.f.dataset,
            batch=self.f.batch,
            name="CvatUnlinkedOnly",
            status=JobStatus.PENDING_ANNOTATION,
            cvat_job_id=8802,
            annotator=None,
            qc1_reviewer=self.f.ann1,  # four-eyes removes linked ann1, leaving only unlinked ann2
        )
        local_job = Job.objects.create(
            project=self.f.project,
            dataset=self.f.dataset,
            batch=self.f.batch,
            name="LocalUnlinkedOk",
            status=JobStatus.PENDING_ANNOTATION,
            cvat_job_id=None,
            annotator=None,
            qc1_reviewer=self.f.ann1,  # only unlinked ann2 can take it; non-CVAT job must still be assigned
        )

        res = smart_auto_assign(
            self.f.project,
            stage="annotation",
            actor=self.f.pm,
            job_ids=[cvat_assignable.pk, cvat_unlinked_only.pk, local_job.pk],
            require_cvat_linked=True,
            push_cvat=False,
        )
        self.assertEqual(res["assigned_count"], 2)
        self.assertEqual(res["skipped_count"], 1)
        self.assertEqual(res["skipped"][0]["job_id"], cvat_unlinked_only.pk)
        self.assertEqual(res["skipped"][0]["reason"], "unlinked_cvat")

        cvat_assignable.refresh_from_db()
        cvat_unlinked_only.refresh_from_db()
        local_job.refresh_from_db()
        self.assertEqual(cvat_assignable.annotator_id, self.f.ann1.pk)
        self.assertIsNone(cvat_unlinked_only.annotator_id)
        self.assertEqual(local_job.annotator_id, self.f.ann2.pk)

        # Without require_cvat_linked, the remaining CVAT job assigns to unlinked ann2 as before
        fallback = smart_auto_assign(
            self.f.project,
            stage="annotation",
            actor=self.f.pm,
            job_ids=[cvat_unlinked_only.pk],
            require_cvat_linked=False,
            push_cvat=False,
        )
        self.assertEqual(fallback["assigned_count"], 1)
        cvat_unlinked_only.refresh_from_db()
        self.assertEqual(cvat_unlinked_only.annotator_id, self.f.ann2.pk)


class CvatAssigneeReconcileSyncTests(TestCase):
    def setUp(self):
        self.f = ProjectFixture()
        self.f.project.cvat_org_id = 7
        self.f.project.cvat_org_slug = "acme"
        self.f.project.save(update_fields=["cvat_org_id", "cvat_org_slug"])
        self.f.dataset.cvat_project_id = 10
        self.f.dataset.save(update_fields=["cvat_project_id"])
        self.f.batch.cvat_task_id = 20
        self.f.batch.save(update_fields=["cvat_task_id"])
        CvatAccount.objects.create(user=self.f.pm, cvat_user_id=50, cvat_username="pm_cvat")
        CvatAccount.objects.create(user=self.f.ann1, cvat_user_id=11, cvat_username="ann1_cvat")
        CvatAccount.objects.create(user=self.f.qc1, cvat_user_id=33, cvat_username="qc1_cvat")

    def test_sync_adopts_cvat_distributed_assignee_and_preserves_unlinked_user(self):
        job_adopt = Job.objects.create(
            project=self.f.project,
            dataset=self.f.dataset,
            batch=self.f.batch,
            name="Cvat501",
            status=JobStatus.PENDING_ANNOTATION,
            cvat_job_id=501,
            cvat_task_id=20,
            annotator=None,
            qc1_reviewer=None,
        )
        job_unlinked = Job.objects.create(
            project=self.f.project,
            dataset=self.f.dataset,
            batch=self.f.batch,
            name="Cvat502",
            status=JobStatus.PENDING_ANNOTATION,
            cvat_job_id=502,
            cvat_task_id=20,
            annotator=None,
            qc1_reviewer=None,
        )
        job_keep = Job.objects.create(
            project=self.f.project,
            dataset=self.f.dataset,
            batch=self.f.batch,
            name="Cvat503",
            status=JobStatus.ANNOTATING,
            cvat_job_id=503,
            cvat_task_id=20,
            annotator=self.f.ann1,
            qc1_reviewer=None,
        )

        client = _ProtoSyncClient([
            {
                "id": 501,
                "stage": "annotation",
                "state": "new",
                "assignee": {"id": 11, "username": "ann1_cvat"},
                "assignee_updated_date": "2026-11-29T09:00:00Z",
            },
            {
                "id": 502,
                "stage": "annotation",
                "state": "new",
                "assignee": {"id": 999, "username": "unlinked_cvat"},
                "assignee_updated_date": "2026-11-29T09:01:00Z",
            },
            {
                "id": 503,
                "stage": "annotation",
                "state": "in progress",
                "assignee": {"id": 50, "username": "pm_cvat"},
                "assignee_updated_date": "2026-11-29T09:02:00Z",
            },
        ])
        summary = sync_organization(self.f.project, self.f.pm, client=client)

        job_adopt.refresh_from_db()
        job_unlinked.refresh_from_db()
        job_keep.refresh_from_db()

        self.assertEqual(job_adopt.annotator_id, self.f.ann1.pk)
        self.assertEqual(job_adopt.cvat_assignee_updated_at, datetime(2026, 11, 29, 9, 0, tzinfo=UTC))
        self.assertIsNone(job_unlinked.annotator_id)
        self.assertEqual(job_keep.annotator_id, self.f.ann1.pk)

        self.assertEqual(summary["assignees_adopted"], 1)
        self.assertEqual(summary["preserved_unlinked_assignees"], 1)
        self.assertEqual(client.pushed, [(503, 11)])
        self.assertTrue(
            ActivityLog.objects.filter(job=job_adopt, action="job.assign", actor__isnull=True).exists()
        )

    def test_echo_suppression_via_assignee_updated_date_on_outbound_push(self):
        job = Job.objects.create(
            project=self.f.project,
            dataset=self.f.dataset,
            batch=self.f.batch,
            name="Cvat601",
            status=JobStatus.ANNOTATING,
            cvat_job_id=601,
            cvat_task_id=20,
            annotator=self.f.ann1,
            qc1_reviewer=None,
        )
        CvatAssigneeOutbox.objects.create(
            project=self.f.project,
            job=job,
            cvat_job_id=601,
            target_holder=self.f.ann1,
            target_cvat_user_id=11,
            status=CvatAssigneeOutbox.Status.PENDING,
        )
        client = _ProtoSyncClient([])
        client.patch_ts = "2026-11-29T11:30:00Z"
        stats = drain_cvat_outbox(job_ids=[job.pk], client=client, force=True)
        self.assertEqual(stats["pushed"], 1)

        job.refresh_from_db()
        self.assertEqual(job.cvat_assignee_updated_at, datetime(2026, 11, 29, 11, 30, tzinfo=UTC))

        job.annotator = None
        job.status = JobStatus.PENDING_ANNOTATION
        job.save(update_fields=["annotator", "status"])
        ctx = build_assignee_sync_context(self.f.project)
        stale_payload = CvatJobPayload.model_validate({
            "id": 601,
            "stage": "annotation",
            "state": "new",
            "assignee": {"id": 11, "username": "ann1_cvat"},
            "assignee_updated_date": "2026-11-29T11:30:00Z",
        })
        adopted = reconcile_inbound_assignee(
            job,
            stale_payload,
            linked={11: self.f.ann1},
            ctx=ctx,
        )
        self.assertFalse(adopted)
        job.refresh_from_db()
        self.assertIsNone(job.annotator_id)

    def test_auto_assign_on_sync_assigns_unassigned_jobs_and_pushes_to_cvat(self):
        self.f.project.auto_assign_on_sync = True
        self.f.project.annotator_wip_limit = 2
        self.f.project.save(update_fields=["auto_assign_on_sync", "annotator_wip_limit"])

        client = _ProtoSyncClient([
            {"id": 701, "stage": "annotation", "state": "new", "assignee": None},
            {"id": 702, "stage": "annotation", "state": "new", "assignee": None},
        ])
        summary = sync_organization(self.f.project, self.f.pm, client=client)
        self.assertEqual(summary["jobs_created"], 2)
        self.assertEqual(summary["auto_assigned_annotation"], 2)

        j1 = Job.objects.get(cvat_job_id=701)
        j2 = Job.objects.get(cvat_job_id=702)
        self.assertIsNotNone(j1.annotator_id)
        self.assertIsNotNone(j2.annotator_id)
        self.assertNotEqual(j1.annotator_id, j2.annotator_id)
        self.assertIn((701, 11) if j1.annotator_id == self.f.ann1.pk else (702, 11), client.pushed)
