from datetime import timedelta
from unittest.mock import patch

from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from accounts.models import Role, RoleAssignment, User
from accounts.testing import ProjectFixture, make_user
from cvat_integration.models import CvatAccount, CvatAssigneeOutbox
from projects.models import ActivityLog, Batch, Dataset, DataStatus, EscalationPolicy, UserNotification
from quality.models import Audit, AuditSample, JobIssue, ReviewError, ReviewStage, Severity
from teams.models import Team, TeamMember

from .models import AnnotatorRequest, DailyOutputRecord, Job, JobStatus, ReworkScope


class JobManagementTests(TestCase):
    def setUp(self):
        self.f = ProjectFixture()
        self.job = self.f.job(status=JobStatus.ANNOTATING)
        self.pm = self.f.client(self.f.pm)

    def test_qc2_only_cannot_list_project_jobs(self):
        self.assertEqual(self.f.client(self.f.qc2).get(self.f.url("jobs/")).status_code, 403)

    def test_pm_lists_and_filters_jobs(self):
        self.f.job(status=JobStatus.PENDING_QC2)
        data = self.pm.get(self.f.url("jobs/?stage=qc2")).data
        self.assertEqual(data["count"], 1)

    def test_reassign_logs_history(self):
        response = self.pm.post(self.f.url(f"jobs/{self.job.id}/assign/"), {"annotator": self.f.ann2.id}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["annotator"]["id"], self.f.ann2.id)
        self.assertTrue(ActivityLog.objects.filter(job=self.job, action="job.assign").exists())
        self.assertEqual(response.data["timeline"][-1]["action"], "job.assign")

    def test_annotator_must_have_annotator_role(self):
        response = self.pm.post(self.f.url(f"jobs/{self.job.id}/assign/"), {"annotator": self.f.qc2.id}, format="json")
        self.assertEqual(response.status_code, 400)

    def test_four_eyes_qc1_cannot_be_annotator(self):
        both = make_user("both", Role.ANNOTATOR, Role.QC1, project=self.f.project)
        body = {"annotator": both.id, "qc1_reviewer": both.id}
        response = self.pm.post(self.f.url(f"jobs/{self.job.id}/assign/"), body, format="json")
        self.assertEqual(response.status_code, 400)

    def test_locked_job_cannot_be_reassigned_and_delivered_job_cannot_be_locked(self):
        self.pm.post(self.f.url(f"jobs/{self.job.id}/lock/"))
        response = self.pm.post(self.f.url(f"jobs/{self.job.id}/assign/"), {"annotator": self.f.ann2.id}, format="json")
        self.assertEqual(response.status_code, 400)

        delivered = self.f.job(status=JobStatus.DELIVERED)
        self.assertEqual(self.pm.post(self.f.url(f"jobs/{delivered.id}/lock/"), {}, format="json").status_code, 400)
        delivered.is_locked = True
        delivered.save(update_fields=["is_locked"])
        self.assertEqual(self.pm.post(self.f.url(f"jobs/{delivered.id}/unlock/"), {}, format="json").status_code, 400)

    def test_bulk_deadline_and_overdue_filter_and_note_required_on_change(self):
        other = self.f.job(status=JobStatus.PENDING_QC1)
        past = (timezone.now() - timedelta(hours=1)).isoformat()
        body = {"ids": [self.job.id, other.id], "deadline": past}
        self.assertEqual(self.pm.post(self.f.url("jobs/bulk-deadline/"), body, format="json").status_code, 200)
        self.assertEqual(self.pm.get(self.f.url("jobs/?overdue=1")).data["count"], 2)

        # Thay đổi deadline đã đặt mà không ghi lý do (note) → 400 trên cả single & bulk
        new_dl = (timezone.now() + timedelta(days=2)).isoformat()
        self.assertEqual(
            self.pm.post(self.f.url(f"jobs/{self.job.id}/deadline/"), {"deadline": new_dl}, format="json").status_code,
            400,
        )
        self.assertEqual(
            self.pm.post(
                self.f.url("jobs/bulk-deadline/"),
                {"ids": [self.job.id, other.id], "deadline": new_dl, "note": "   "},
                format="json",
            ).status_code,
            400,
        )
        ok_bulk = self.pm.post(
            self.f.url("jobs/bulk-deadline/"),
            {"ids": [self.job.id, other.id], "deadline": new_dl, "note": "Khách hàng gia hạn"},
            format="json",
        )
        self.assertEqual(ok_bulk.status_code, 200, ok_bulk.data)

    def test_deadline_enforces_strict_rfc3339_and_normalizes_to_utc(self):
        ok = self.pm.post(
            self.f.url(f"jobs/{self.job.id}/deadline/"),
            {"deadline": "2026-11-26T15:30:00+07:00", "note": "Gia hạn"},
            format="json",
        )
        self.assertEqual(ok.status_code, 200, ok.data)
        self.assertEqual(ok.data["deadline"], "2026-11-26T08:30:00Z")
        log = ActivityLog.objects.filter(job=self.job, action="job.deadline").latest("id")
        self.assertIsNotNone(log.after)
        assert log.after is not None
        self.assertEqual(log.after["deadline"], "2026-11-26T08:30:00Z")

        for invalid in (
            "2026-11-26T15:30:00",
            "2026-11-26 15:30:00Z",
            "2026-11-26",
            "26/11/2026 15:30",
        ):
            res = self.pm.post(
                self.f.url(f"jobs/{self.job.id}/deadline/"),
                {"deadline": invalid, "note": "Thử sai"},
                format="json",
            )
            self.assertEqual(res.status_code, 400, f"Expected 400 for {invalid!r}, got {res.status_code}")

    def test_deadline_query_filters_validate_iso_and_respect_vn_timezone(self):
        # 2026-11-26T18:00:00Z == 2026-11-27 01:00 ở Asia/Ho_Chi_Minh (UTC+7)
        self.pm.post(
            self.f.url(f"jobs/{self.job.id}/deadline/"),
            {"deadline": "2026-11-26T18:00:00Z"},
            format="json",
        )
        in_vn_27 = self.pm.get(self.f.url("jobs/?deadline_from=2026-11-27&deadline_to=2026-11-27"))
        self.assertEqual(in_vn_27.status_code, 200, in_vn_27.data)
        self.assertEqual(in_vn_27.data["count"], 1)
        in_vn_26 = self.pm.get(self.f.url("jobs/?deadline_from=2026-11-26&deadline_to=2026-11-26"))
        self.assertEqual(in_vn_26.status_code, 200, in_vn_26.data)
        self.assertEqual(in_vn_26.data["count"], 0)

        for qs in (
            "deadline_from=not-a-date",
            "deadline_from=2026-11-26T15:30:00",
            "deadline_to=26/11/2026",
            "deadline_from=2026-11-28&deadline_to=2026-11-27",
        ):
            res = self.pm.get(self.f.url(f"jobs/?{qs}"))
            self.assertEqual(res.status_code, 400, f"Expected 400 for {qs!r}, got {res.status_code}")

    def test_resolve_escalation_unpins_escalated_notifications(self):
        self.job.is_escalated, self.job.rework_round = True, 3
        self.job.save()
        esc_notif = UserNotification.objects.create(
            recipient=self.f.pm,
            project=self.f.project,
            job=self.job,
            category=UserNotification.Category.ESCALATED,
            title="Escalated",
            is_pinned_pending=True,
            is_read=False,
        )
        response = self.pm.post(
            self.f.url(f"jobs/{self.job.id}/resolve-escalation/"),
            {"annotator": self.f.ann2.id},
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertFalse(response.data["is_escalated"])
        self.assertEqual(response.data["rework_round"], 0)
        self.assertEqual(response.data["total_rework_rounds"], 3)
        esc_notif.refresh_from_db()
        self.assertFalse(esc_notif.is_pinned_pending)
        self.assertTrue(esc_notif.is_read)

    def test_hours_remaining_is_none_when_done_and_overdue_hours_frozen(self):
        now = timezone.now()
        done_job = self.f.job(
            status=JobStatus.APPROVED,
            deadline=now - timedelta(hours=5),
            submitted_at=now - timedelta(hours=2),
        )
        self.assertIsNone(done_job.hours_remaining)
        self.assertEqual(done_job.overdue_hours, 3.0)
        self.assertFalse(done_job.is_on_time)

        on_time_job = self.f.job(
            status=JobStatus.APPROVED,
            deadline=now + timedelta(hours=2),
            submitted_at=now - timedelta(hours=1),
        )
        self.assertIsNone(on_time_job.hours_remaining)
        self.assertEqual(on_time_job.overdue_hours, 0.0)
        self.assertTrue(on_time_job.is_on_time)

    def test_job_queue_counts_by_stage(self):
        self.f.job(status=JobStatus.PENDING_QC2)
        data = self.pm.get(self.f.url("job-queue/")).data
        stages = {s["stage"]: s["total"] for s in data["stages"]}
        self.assertEqual(stages, {"annotation": 1, "qc1": 0, "qc2": 1})

    @override_settings(CVAT_PUBLIC_URL="https://cvat.example.com")
    def test_cvat_url_appends_org_slug_when_present(self):
        cvat_job = self.f.job(cvat_task_id=10, cvat_job_id=20)
        self.assertEqual(cvat_job.cvat_url(), "https://cvat.example.com/tasks/10/jobs/20")
        self.f.project.cvat_org_slug = "acme-org"
        self.f.project.save(update_fields=["cvat_org_slug"])
        cvat_job.refresh_from_db()
        self.assertIn("https://cvat.example.com/tasks/10/jobs/20", cvat_job.cvat_url() or "")


class JobQc2ColumnTests(TestCase):
    def test_job_list_exposes_open_audit_sample_auditor(self):
        from quality.qc2 import ensure_qc2_sample

        f = ProjectFixture()
        waiting = [f.job() for _ in range(2)]
        in_qc1 = f.job(status=JobStatus.PENDING_QC1)
        for job in waiting + [in_qc1]:
            ensure_qc2_sample(job)
        pm = f.client(f.pm)
        rows = {r["id"]: r for r in pm.get(f.url("jobs/")).data["results"]}
        self.assertEqual([rows[j.id]["qc2"]["auditor"]["id"] for j in waiting], [f.qc2.id, f.qc2.id])
        self.assertIsNone(rows[in_qc1.id]["qc2"])  # chưa tới QC2 → chưa có lượt kiểm


class AnnotatorWorkflowTests(TestCase):
    """Kiểm thử không gian Annotator: phạm vi, chuyển trạng thái nguyên tử, khoá, escalation, sản lượng ngày."""

    def setUp(self):
        self.f = ProjectFixture()
        self.job_mine = self.f.job(status=JobStatus.PENDING_ANNOTATION, annotator=self.f.ann1)
        self.job_other = self.f.job(status=JobStatus.PENDING_ANNOTATION, annotator=self.f.ann2)
        self.ann1 = self.f.client(self.f.ann1)

    def test_non_annotator_cannot_access_annotator_endpoints(self):
        self.assertEqual(self.f.client(self.f.qc1).get(self.f.url("annotator/jobs/")).status_code, 403)
        self.assertEqual(self.f.client(self.f.pm).get(self.f.url("annotator/jobs/")).status_code, 403)

    def test_annotator_only_sees_own_jobs_and_cannot_touch_others(self):
        data = self.ann1.get(self.f.url("annotator/jobs/")).data
        self.assertEqual([r["id"] for r in data["results"]], [self.job_mine.id])
        self.assertEqual(self.ann1.get(self.f.url(f"annotator/jobs/{self.job_other.id}/")).status_code, 404)
        self.assertEqual(
            self.ann1.post(self.f.url(f"annotator/jobs/{self.job_other.id}/start/"), {}, format="json").status_code,
            404,
        )

    def test_start_then_submit_updates_status_object_count_daily_output_and_logs_activity(self):
        early = self.ann1.post(self.f.url(f"annotator/jobs/{self.job_mine.id}/submit/"), {}, format="json")
        self.assertEqual(early.status_code, 400)

        started = self.ann1.post(
            self.f.url(f"annotator/jobs/{self.job_mine.id}/start/"), {"note": "bat dau"}, format="json"
        )
        self.assertEqual(started.status_code, 200, started.data)
        self.assertEqual(started.data["status"], JobStatus.ANNOTATING)

        submitted = self.ann1.post(
            self.f.url(f"annotator/jobs/{self.job_mine.id}/submit/"),
            {"note": "da xong", "object_count": 42},
            format="json",
        )
        self.assertEqual(submitted.status_code, 200, submitted.data)
        self.assertEqual(submitted.data["status"], JobStatus.PENDING_QC1)
        self.assertEqual(submitted.data["object_count"], 42)
        self.assertEqual(submitted.data["last_counted_objects"], 42)
        self.assertEqual(submitted.data["round_credited_objects"], 42)
        self.assertEqual(len(submitted.data["timeline"]), 2)
        self.assertEqual(submitted.data["timeline"][-1]["action"], "job.status")
        self.assertEqual(submitted.data["timeline"][-1]["after"]["status"], JobStatus.PENDING_QC1)

        rec = DailyOutputRecord.objects.get(job=self.job_mine, user=self.f.ann1)
        self.assertEqual(rec.object_count, 42)
        self.assertFalse(rec.is_rework)
        self.assertEqual(rec.source, DailyOutputRecord.Source.SUBMIT)

        overview = self.f.client(self.f.pm).get(self.f.url("overview/")).data
        self.assertEqual(overview["metrics"]["submitted_in_period"]["value"], 1)

    def test_partial_rework_daily_output_uses_exact_active_round_and_ignores_voided_errors(self):
        # Round 0 có 2 lỗi cũ; round 1 có 1 lỗi đã bị void → khi nộp vòng rework_round=2,
        # KHÔNG được hồi sinh 2 lỗi của round 0 (credited phải là 0 khi object_count không đổi).
        job = self.f.job(
            status=JobStatus.ANNOTATING,
            annotator=self.f.ann1,
            rework_round=2,
            total_rework_rounds=2,
            rework_scope=ReworkScope.PARTIAL,
            object_count=50,
            last_counted_objects=50,
            round_credited_objects=0,
        )
        ReviewError.objects.create(
            job=job, stage=ReviewStage.QC1, rework_round=0, category=self.f.category, severity="major", location="F1"
        )
        ReviewError.objects.create(
            job=job, stage=ReviewStage.QC1, rework_round=0, category=self.f.category, severity="major", location="F2"
        )
        ReviewError.objects.create(
            job=job,
            stage=ReviewStage.QC1,
            rework_round=1,
            category=self.f.category,
            severity="major",
            location="F3",
            is_voided=True,
        )

        res = self.ann1.post(self.f.url(f"annotator/jobs/{job.id}/submit/"), {}, format="json")
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(DailyOutputRecord.objects.filter(job=job).count(), 0)

        # Thêm 1 lỗi active đúng vòng rework_round - 1 (= 1) và nộp lại → ghi nhận đúng 1 object rework
        job.status = JobStatus.ANNOTATING
        job.save(update_fields=["status"])
        ReviewError.objects.create(
            job=job,
            stage=ReviewStage.QC1,
            rework_round=1,
            category=self.f.category,
            severity="major",
            frame_number=12,
            cvat_object_id=88,
            is_voided=False,
        )
        res2 = self.ann1.post(self.f.url(f"annotator/jobs/{job.id}/submit/"), {}, format="json")
        self.assertEqual(res2.status_code, 200, res2.data)
        rec = DailyOutputRecord.objects.get(job=job)
        self.assertEqual(rec.object_count, 1)
        self.assertTrue(rec.is_rework)

    def test_submit_notifies_only_same_team_qc1_when_unassigned_falling_back_to_org(self):
        qc1_a = make_user("qc1_team_a", Role.QC1, project=self.f.project)
        qc1_b = make_user("qc1_team_b", Role.QC1, project=self.f.project)
        team_a = Team.objects.create(project=self.f.project, name="Team Alpha")
        team_b = Team.objects.create(project=self.f.project, name="Team Beta")
        TeamMember.objects.create(team=team_a, user=qc1_a)
        TeamMember.objects.create(team=team_b, user=qc1_b)
        self.f.batch.team = team_a
        self.f.batch.save(update_fields=["team"])

        job = self.f.job(status=JobStatus.ANNOTATING, annotator=self.f.ann1)
        job.qc1_reviewer = None
        job.save(update_fields=["qc1_reviewer"])

        res = self.ann1.post(self.f.url(f"annotator/jobs/{job.id}/submit/"), {}, format="json")
        self.assertEqual(res.status_code, 200, res.data)
        qc1_notified_ids = set(
            UserNotification.objects.filter(
                project=self.f.project,
                job=job,
                category=UserNotification.Category.REVIEW_NEEDED,
                action_url__endswith="/qc1/work",
            ).values_list("recipient_id", flat=True)
        )
        self.assertEqual(qc1_notified_ids, {qc1_a.id})
        # Chưa có QC1 được giao -> đồng thời báo PM cần phân công QC1 và tự gỡ ghim khi PM giao QC1.
        pm_assign_needed = UserNotification.objects.filter(
            project=self.f.project,
            job=job,
            recipient=self.f.pm,
            category=UserNotification.Category.REVIEW_NEEDED,
            action_url__endswith="/jobs",
            is_pinned_pending=True,
        )
        self.assertTrue(pm_assign_needed.exists())
        self.assertEqual(
            self.f.client(self.f.pm)
            .post(self.f.url(f"jobs/{job.id}/assign/"), {"qc1_reviewer": qc1_a.id}, format="json")
            .status_code,
            200,
        )
        self.assertFalse(pm_assign_needed.exists())

        # Team không có QC1 → fallback sang toàn bộ QC1 của organization + báo PM
        team_empty = Team.objects.create(project=self.f.project, name="Team NoQC1")
        batch_empty = Batch.objects.create(
            project=self.f.project, dataset=self.f.dataset, name="B-Empty", team=team_empty
        )
        job2 = self.f.job(status=JobStatus.ANNOTATING, annotator=self.f.ann1, batch=batch_empty)
        job2.qc1_reviewer = None
        job2.save(update_fields=["qc1_reviewer"])
        res2 = self.ann1.post(self.f.url(f"annotator/jobs/{job2.id}/submit/"), {}, format="json")
        self.assertEqual(res2.status_code, 200, res2.data)
        notified_ids_2 = set(
            UserNotification.objects.filter(
                project=self.f.project,
                job=job2,
                category=UserNotification.Category.REVIEW_NEEDED,
                action_url__endswith="/qc1/work",
            ).values_list("recipient_id", flat=True)
        )
        self.assertEqual(notified_ids_2, {self.f.qc1.id, qc1_a.id, qc1_b.id})
        self.assertTrue(
            UserNotification.objects.filter(
                project=self.f.project,
                job=job2,
                recipient=self.f.pm,
                category=UserNotification.Category.REVIEW_NEEDED,
                action_url__endswith="/jobs",
                is_pinned_pending=True,
            ).exists()
        )

    def test_negative_object_count_rejected_with_400(self):
        self.ann1.post(self.f.url(f"annotator/jobs/{self.job_mine.id}/start/"), {}, format="json")
        resp = self.ann1.post(
            self.f.url(f"annotator/jobs/{self.job_mine.id}/submit/"),
            {"object_count": -5},
            format="json",
        )
        self.assertEqual(resp.status_code, 400)

    def test_locked_batch_or_locked_or_escalated_job_blocked(self):
        self.job_mine.is_locked = True
        self.job_mine.save(update_fields=["is_locked"])
        self.assertEqual(
            self.ann1.post(self.f.url(f"annotator/jobs/{self.job_mine.id}/start/"), {}, format="json").status_code, 400
        )

        self.job_mine.is_locked = False
        self.job_mine.status = JobStatus.REWORK
        self.job_mine.is_escalated = True
        self.job_mine.save(update_fields=["is_locked", "status", "is_escalated"])
        self.assertEqual(
            self.ann1.post(self.f.url(f"annotator/jobs/{self.job_mine.id}/start/"), {}, format="json").status_code, 400
        )

        self.job_mine.is_escalated = False
        self.job_mine.save(update_fields=["is_escalated"])
        self.f.batch.status = DataStatus.LOCKED
        self.f.batch.save(update_fields=["status"])
        self.assertEqual(
            self.ann1.post(self.f.url(f"annotator/jobs/{self.job_mine.id}/start/"), {}, format="json").status_code, 400
        )

        self.f.batch.status = DataStatus.ACTIVE
        self.f.batch.save(update_fields=["status"])
        self.f.dataset.status = DataStatus.LOCKED
        self.f.dataset.save(update_fields=["status"])
        self.assertEqual(
            self.ann1.post(self.f.url(f"annotator/jobs/{self.job_mine.id}/start/"), {}, format="json").status_code, 400
        )

    def test_invalid_batch_filter_returns_400(self):
        self.assertEqual(self.ann1.get(self.f.url("annotator/jobs/?batch=abc")).status_code, 400)

    def test_rework_tab_and_resubmit_flow(self):
        rework_job = self.f.job(status=JobStatus.REWORK, annotator=self.f.ann1, rework_round=1)
        listed = self.ann1.get(self.f.url("annotator/jobs/?tab=rework")).data
        self.assertEqual([r["id"] for r in listed["results"]], [rework_job.id])

        r1 = self.ann1.post(self.f.url(f"annotator/jobs/{rework_job.id}/start/"), {}, format="json")
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r1.data["status"], JobStatus.ANNOTATING)

        r2 = self.ann1.post(self.f.url(f"annotator/jobs/{rework_job.id}/submit/"), {}, format="json")
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r2.data["status"], JobStatus.PENDING_QC1)
        self.assertEqual(r2.data["timeline"][-1]["after"]["event"], "annotator.resubmit")

    def test_db06_priority_ordering_and_claim_respects_wip_limit(self):
        now = timezone.now()
        self.job_mine.deadline = now + timedelta(days=3)
        self.job_mine.save(update_fields=["deadline"])
        pool1 = Job.objects.create(
            project=self.f.project,
            dataset=self.f.dataset,
            batch=self.f.batch,
            name="POOL-1",
            status=JobStatus.PENDING_ANNOTATION,
            deadline=now + timedelta(hours=6),
            target_object_count=1000,
        )
        pool2 = Job.objects.create(
            project=self.f.project,
            dataset=self.f.dataset,
            batch=self.f.batch,
            name="POOL-2",
            status=JobStatus.PENDING_ANNOTATION,
            deadline=now + timedelta(days=2),
        )

        claimed = self.ann1.post(self.f.url("annotator/jobs/claim/"), {}, format="json")
        self.assertEqual(claimed.status_code, 200, claimed.data)
        self.assertEqual(claimed.data["id"], pool1.id)

        blocked = self.ann1.post(self.f.url("annotator/jobs/claim/"), {}, format="json")
        self.assertEqual(blocked.status_code, 400)

        listed = self.ann1.get(self.f.url("annotator/jobs/?tab=active")).data["results"]
        self.assertEqual([r["id"] for r in listed], [pool1.id, self.job_mine.id])
        self.assertTrue(Job.objects.filter(pk=pool2.id, annotator__isnull=True).exists())

    def test_annotator_requests_dispute_voiding_data_issue_and_notifications(self):
        team = Team.objects.create(project=self.f.project, name="Team Alpha")
        TeamMember.objects.create(team=team, user=self.f.ann1)

        err = ReviewError.objects.create(
            job=self.job_mine,
            stage=ReviewStage.QC1,
            rework_round=1,
            category=self.f.category,
            severity="major",
            location="Frame 231 · Object 12",
            description="ID xe đổi từ 12 sang 47",
            reported_by=self.f.qc1,
        )

        r_dispute = self.ann1.post(
            self.f.url("annotator/requests/"),
            {
                "job": self.job_mine.id,
                "review_error": err.id,
                "request_type": "error_dispute",
                "reason": "Frame 230 xe bị che khuất hoàn toàn nên CVAT cấp track mới.",
            },
            format="json",
        )
        self.assertEqual(r_dispute.status_code, 201, r_dispute.data)
        self.assertEqual(r_dispute.data["status"], "pending_pm")
        self.assertEqual(r_dispute.data["handler"]["id"], self.f.pm.id)
        self.assertEqual(r_dispute.data["handler_role"], "PM")

        r_data = self.ann1.post(
            self.f.url("annotator/requests/"),
            {
                "job": self.job_mine.id,
                "request_type": "data_issue",
                "title": "Point cloud mờ frame 90–96",
                "reason": "Thiếu điểm Lidar ở frame 90–96 không thể căn cuboid.",
            },
            format="json",
        )
        self.assertEqual(r_data.status_code, 201, r_data.data)
        self.assertEqual(r_data.data["status"], "pending_pm")
        self.assertEqual(r_data.data["handler"]["id"], self.f.pm.id)

        self.assertEqual(len(self.f.client(self.f.ann2).get(self.f.url("annotator/requests/")).data), 0)

        resolved = self.f.client(self.f.pm).post(
            self.f.url(f"annotator/requests/{r_dispute.data['id']}/resolve/"),
            {"status": "resolved", "resolution_note": "Đã kiểm tra và gỡ lỗi sai ID."},
            format="json",
        )
        self.assertEqual(resolved.status_code, 200, resolved.data)
        self.assertEqual(resolved.data["status"], "resolved")
        err.refresh_from_db()
        self.assertTrue(err.is_voided)

        # Chặn phản hồi lại lỗi đã bị void
        dispute_voided = self.ann1.post(
            self.f.url("annotator/requests/"),
            {
                "job": self.job_mine.id,
                "review_error": err.id,
                "request_type": "error_dispute",
                "reason": "Thử phản hồi lỗi đã gỡ.",
            },
            format="json",
        )
        self.assertEqual(dispute_voided.status_code, 400)

        again = self.f.client(self.f.pm).post(
            self.f.url(f"annotator/requests/{r_dispute.data['id']}/resolve/"),
            {"status": "rejected", "resolution_note": "Đổi ý"},
            format="json",
        )
        self.assertEqual(again.status_code, 400)

        self.job_mine.status = JobStatus.REWORK
        self.job_mine.rework_round = 2
        self.job_mine.save(update_fields=["status", "rework_round"])
        rework_list = self.ann1.get(self.f.url("annotator/jobs/?tab=rework&include_errors=1"))
        self.assertEqual(rework_list.status_code, 200)
        self.assertEqual(len(rework_list.data["results"][0]["errors"]), 1)
        self.assertEqual(rework_list.data["results"][0]["open_error_count"], 0)  # lỗi đã void không tính vào lỗi mở

        notifs = self.ann1.get(self.f.url("notifications/"))
        self.assertEqual(notifs.status_code, 200, notifs.data)
        self.assertGreaterEqual(notifs.data["all_count"], 2)
        mark = self.ann1.post(self.f.url("notifications/mark-read/"), {}, format="json")
        self.assertEqual(mark.status_code, 200)

        search = self.ann1.get(self.f.url(f"annotator/search/?q={self.job_mine.name}"))
        self.assertEqual(search.status_code, 200)
        self.assertEqual([j["id"] for j in search.data["jobs"]], [self.job_mine.id])

    def test_escalation_warn_only_policy_bulk_move_batch_and_team_claim_scoping(self):
        # warn_only cho phép annotator tiếp tục sửa dù is_escalated=True
        self.f.project.escalation_policy = EscalationPolicy.WARN_ONLY
        self.f.project.save(update_fields=["escalation_policy"])
        self.job_mine.status = JobStatus.REWORK
        self.job_mine.is_escalated = True
        self.job_mine.save(update_fields=["status", "is_escalated"])
        ok_warn = self.ann1.post(self.f.url(f"annotator/jobs/{self.job_mine.id}/start/"), {}, format="json")
        self.assertEqual(ok_warn.status_code, 200, ok_warn.data)

        # Chặn chặt theo team khi claim
        team_a = Team.objects.create(project=self.f.project, name="Team A")
        team_b = Team.objects.create(project=self.f.project, name="Team B")
        TeamMember.objects.create(team=team_a, user=self.f.ann1)
        batch_b = Batch.objects.create(
            project=self.f.project, dataset=self.f.dataset, name="Batch B", team=team_b
        )
        Job.objects.create(
            project=self.f.project,
            dataset=self.f.dataset,
            batch=batch_b,
            name="OTHER-TEAM-JOB",
            status=JobStatus.PENDING_ANNOTATION,
        )
        denied = self.ann1.post(self.f.url("annotator/jobs/claim/"), {}, format="json")
        self.assertEqual(denied.status_code, 400)

        # bulk-move-batch đồng bộ cả batch lẫn dataset đích
        ds_dest = Dataset.objects.create(project=self.f.project, name="D2")
        batch_dest = Batch.objects.create(project=self.f.project, dataset=ds_dest, name="Batch Dest")
        moved = self.f.client(self.f.pm).post(
            self.f.url("jobs/bulk-move-batch/"),
            {"ids": [self.job_mine.id], "batch": batch_dest.id, "note": "gom lô"},
            format="json",
        )
        self.assertEqual(moved.status_code, 200, moved.data)
        self.job_mine.refresh_from_db()
        self.assertEqual(self.job_mine.batch_id, batch_dest.id)
        self.assertEqual(self.job_mine.dataset_id, ds_dest.id)

        # bulk-move-batch từ chối job đã liên kết CVAT
        cvat_job = self.f.job(status=JobStatus.ANNOTATING, cvat_job_id=9001, cvat_task_id=50)
        blocked_cvat = self.f.client(self.f.pm).post(
            self.f.url("jobs/bulk-move-batch/"),
            {"ids": [cvat_job.id], "batch": batch_dest.id},
            format="json",
        )
        self.assertEqual(blocked_cvat.status_code, 400)


class JobHardeningAndSecurityTests(TestCase):
    def setUp(self):
        self.f = ProjectFixture()
        self.pm = self.f.client(self.f.pm)
        self.ann1 = self.f.client(self.f.ann1)

    def test_resolve_escalation_keeps_total_rework_rounds_and_checks_editable(self):
        job = self.f.job(
            status=JobStatus.REWORK,
            annotator=self.f.ann1,
            rework_round=3,
            total_rework_rounds=3,
            is_escalated=True,
            is_locked=True,
        )
        blocked = self.pm.post(self.f.url(f"jobs/{job.id}/resolve-escalation/"), {}, format="json")
        self.assertEqual(blocked.status_code, 400)

        job.is_locked = False
        job.save(update_fields=["is_locked"])

        ok = self.pm.post(self.f.url(f"jobs/{job.id}/resolve-escalation/?escalated=1"), {}, format="json")
        self.assertEqual(ok.status_code, 200, ok.data)
        job.refresh_from_db()
        self.assertFalse(job.is_escalated)
        self.assertEqual(job.rework_round, 0)
        self.assertEqual(job.total_rework_rounds, 3)

    def test_assign_blocks_post_qc1_statuses_enforces_historical_four_eyes_and_batches_cvat(self):
        # P0 #6: block reassignment from QC1_PASSED onward as well as QC2/approved/delivered
        for st in (JobStatus.QC1_PASSED, JobStatus.PENDING_QC2, JobStatus.APPROVED, JobStatus.DELIVERED):
            locked_stage_job = self.f.job(status=st, annotator=self.f.ann1)
            res = self.pm.post(
                self.f.url(f"jobs/{locked_stage_job.id}/assign/"),
                {"annotator": self.f.ann2.id},
                format="json",
            )
            self.assertEqual(res.status_code, 400, f"Status {st} should reject assign")

        dual = make_user("dual_all", Role.ANNOTATOR, Role.QC1, Role.QC2, project=self.f.project)

        j_hist_ann = self.f.job(status=JobStatus.ANNOTATING, annotator=self.f.ann2)
        ActivityLog.record(
            project=self.f.project,
            actor=dual,
            action="job.status",
            target=j_hist_ann,
            job=j_hist_ann,
            after={"status": JobStatus.PENDING_QC1, "event": "annotator.submit"},
        )
        self.assertEqual(
            self.pm.post(
                self.f.url(f"jobs/{j_hist_ann.id}/assign/"), {"qc1_reviewer": dual.id}, format="json"
            ).status_code,
            400,
        )

        j_hist_qc1 = self.f.job(status=JobStatus.REWORK, annotator=self.f.ann1)
        j_hist_qc1.qc1_reviewer = None
        j_hist_qc1.save(update_fields=["qc1_reviewer"])
        ReviewError.objects.create(
            job=j_hist_qc1,
            stage=ReviewStage.QC1,
            rework_round=0,
            category=self.f.category,
            severity="minor",
            reported_by=dual,
        )
        self.assertEqual(
            self.pm.post(self.f.url(f"jobs/{j_hist_qc1.id}/assign/"), {"annotator": dual.id}, format="json").status_code,
            400,
        )

        j_hist_qc2 = self.f.job(status=JobStatus.REWORK, annotator=self.f.ann1)
        audit = Audit.objects.create(
            project=self.f.project, batch=self.f.batch, method="random", sampling_rate=20, seed=0, eligible_count=1
        )
        AuditSample.objects.create(
            audit=audit, job=j_hist_qc2, rework_round=0, auditor=dual, reviewed_by=dual, result=AuditSample.Result.REJECT
        )
        self.assertEqual(
            self.pm.post(self.f.url(f"jobs/{j_hist_qc2.id}/assign/"), {"annotator": dual.id}, format="json").status_code,
            400,
        )
        self.assertEqual(
            self.pm.post(
                self.f.url(f"jobs/{j_hist_qc2.id}/assign/"), {"qc1_reviewer": dual.id}, format="json"
            ).status_code,
            400,
        )

        j1 = self.f.job(status=JobStatus.PENDING_ANNOTATION, annotator=self.f.ann1)
        j2 = self.f.job(status=JobStatus.PENDING_ANNOTATION, annotator=self.f.ann1)
        with patch("jobs.views.management.schedule_assignee_push") as mock_push:
            res = self.pm.post(
                self.f.url("jobs/bulk-assign/"),
                {"ids": [j1.id, j2.id], "annotator": self.f.ann2.id},
                format="json",
            )
        self.assertEqual(res.status_code, 200, res.data)
        mock_push.assert_called_once_with(sorted([j1.id, j2.id]))

    def test_due_soon_filter_bad_int_params_and_overflow_guards(self):
        now = timezone.now()
        j_soon_active = self.f.job(
            status=JobStatus.ANNOTATING, annotator=self.f.ann1, deadline=now + timedelta(hours=6)
        )
        j_soon_qc1 = self.f.job(
            status=JobStatus.PENDING_QC1, annotator=self.f.ann1, deadline=now + timedelta(hours=6)
        )
        self.f.job(status=JobStatus.ANNOTATING, annotator=self.f.ann1, deadline=now - timedelta(hours=2))
        self.f.job(status=JobStatus.ANNOTATING, annotator=self.f.ann1, deadline=now + timedelta(days=3))
        self.f.job(status=JobStatus.APPROVED, annotator=self.f.ann1, deadline=now + timedelta(hours=6))

        pm_soon = self.pm.get(self.f.url("jobs/?due_soon=1"))
        self.assertEqual(pm_soon.status_code, 200)
        self.assertEqual({r["id"] for r in pm_soon.data["results"]}, {j_soon_active.id, j_soon_qc1.id})

        ann_soon = self.ann1.get(self.f.url("annotator/jobs/?due_soon=1"))
        self.assertEqual(ann_soon.status_code, 200)
        self.assertEqual([r["id"] for r in ann_soon.data["results"]], [j_soon_active.id])

        for path in [
            "jobs/?batch=abc",
            "jobs/?dataset=abc",
            "jobs/?assignee=abc",
            "jobs/?batch=999999999999",
            "job-queue/?batch=abc",
            "annotator/requests/?job=abc",
        ]:
            self.assertEqual(self.pm.get(self.f.url(path)).status_code, 400, f"Expected 400 for {path}")
        self.assertEqual(self.ann1.get(self.f.url("annotator/jobs/?batch=999999999999")).status_code, 400)

        giant = "999999999999999999999"
        self.assertEqual(self.pm.get(self.f.url(f"jobs/?search={giant}")).status_code, 200)
        self.assertEqual(self.ann1.get(self.f.url(f"annotator/jobs/?search={giant}")).status_code, 200)
        self.assertEqual(self.ann1.get(self.f.url(f"annotator/search/?q={giant}")).status_code, 200)

        over = self.ann1.post(
            self.f.url(f"annotator/jobs/{j_soon_active.id}/submit/"),
            {"object_count": 2_147_483_648},
            format="json",
        )
        self.assertEqual(over.status_code, 400)

    def test_start_rework_refreshes_started_at_and_open_error_count_tracks_active_round(self):
        old_start = timezone.now() - timedelta(days=3)
        job = self.f.job(status=JobStatus.REWORK, annotator=self.f.ann1, rework_round=2, started_at=old_start)
        ReviewError.objects.create(job=job, stage=ReviewStage.QC1, rework_round=0, category=self.f.category, severity="minor")
        ReviewError.objects.create(job=job, stage=ReviewStage.QC1, rework_round=1, category=self.f.category, severity="major")
        ReviewError.objects.create(job=job, stage=ReviewStage.QC1, rework_round=1, category=self.f.category, severity="major")

        detail_rw = self.ann1.get(self.f.url(f"annotator/jobs/{job.id}/")).data
        self.assertEqual(detail_rw["open_error_count"], 2)

        started = self.ann1.post(self.f.url(f"annotator/jobs/{job.id}/start/"), {}, format="json")
        self.assertEqual(started.status_code, 200)
        self.assertEqual(started.data["open_error_count"], 2)
        job.refresh_from_db()
        assert job.started_at is not None
        self.assertGreater(job.started_at, old_start)

        submitted = self.ann1.post(self.f.url(f"annotator/jobs/{job.id}/submit/"), {}, format="json")
        self.assertEqual(submitted.status_code, 200)
        self.assertEqual(submitted.data["open_error_count"], 0)

    def test_annotator_request_duplicates_approved_double_resolve_and_pm_unpin(self):
        pm2 = make_user("pm_second", Role.PROJECT_MANAGER, project=self.f.project)

        # QC1 có thể xem/gửi data_issue của chính mình (200 []), nhưng bị chặn error_dispute (403) và resolve (403).
        qc1_list = self.f.client(self.f.qc1).get(self.f.url("annotator/requests/"))
        self.assertEqual(qc1_list.status_code, 200)
        self.assertEqual(qc1_list.data, [])

        approved_job = self.f.job(status=JobStatus.APPROVED, annotator=self.f.ann1)
        self.assertEqual(
            self.ann1.post(
                self.f.url("annotator/requests/"),
                {"job": approved_job.id, "request_type": "data_issue", "reason": "Lỗi dữ liệu"},
                format="json",
            ).status_code,
            400,
        )

        job = self.f.job(status=JobStatus.REWORK, annotator=self.f.ann1, rework_round=1)
        err = ReviewError.objects.create(
            job=job, stage=ReviewStage.QC1, rework_round=0, category=self.f.category, severity="major"
        )

        created = self.ann1.post(
            self.f.url("annotator/requests/"),
            {"job": job.id, "review_error": err.id, "request_type": "error_dispute", "reason": "Đúng guideline"},
            format="json",
        )
        self.assertEqual(created.status_code, 201, created.data)
        req_id = created.data["id"]
        self.assertTrue(
            UserNotification.objects.filter(
                recipient=self.f.pm, job=job, category=UserNotification.Category.DISPUTE, is_pinned_pending=True
            ).exists()
        )
        self.assertTrue(
            UserNotification.objects.filter(
                recipient=pm2, job=job, category=UserNotification.Category.DISPUTE, is_pinned_pending=True
            ).exists()
        )

        dup_err = self.ann1.post(
            self.f.url("annotator/requests/"),
            {"job": job.id, "review_error": err.id, "request_type": "error_dispute", "reason": "Gửi lại"},
            format="json",
        )
        self.assertEqual(dup_err.status_code, 400)

        first_data = self.ann1.post(
            self.f.url("annotator/requests/"),
            {"job": job.id, "request_type": "data_issue", "reason": "Thiếu frame Lidar"},
            format="json",
        )
        self.assertEqual(first_data.status_code, 201)
        dup_data = self.ann1.post(
            self.f.url("annotator/requests/"),
            {"job": job.id, "request_type": "data_issue", "reason": "Thiếu frame Lidar lần 2"},
            format="json",
        )
        self.assertEqual(dup_data.status_code, 400)

        bad_status = self.pm.post(
            self.f.url(f"annotator/requests/{req_id}/resolve/"),
            {"status": "pending_pm"},
            format="json",
        )
        self.assertEqual(bad_status.status_code, 400)

        resolved = self.pm.post(
            self.f.url(f"annotator/requests/{req_id}/resolve/?status=pending_pm"),
            {"status": "resolved", "resolution_note": "Đã xác nhận"},
            format="json",
        )
        self.assertEqual(resolved.status_code, 200, resolved.data)
        self.assertFalse(
            UserNotification.objects.filter(
                recipient_id__in=[self.f.ann1.id, self.f.pm.id, pm2.id],
                job=job,
                category=UserNotification.Category.DISPUTE,
                is_pinned_pending=True,
            ).exists()
        )
        self.assertTrue(ActivityLog.objects.filter(job=job, action="annotator.request_resolve").exists())

        double = self.pm.post(
            self.f.url(f"annotator/requests/{req_id}/resolve/"),
            {"status": "rejected", "resolution_note": "Đổi ý"},
            format="json",
        )
        self.assertEqual(double.status_code, 400)

    def test_resolve_escalation_allows_clear_on_post_qc1_without_annotator_and_blocks_reassignment_or_delivered(self):
        for st in (JobStatus.QC1_PASSED, JobStatus.PENDING_QC2, JobStatus.APPROVED):
            job = self.f.job(
                status=st,
                annotator=self.f.ann1,
                rework_round=3,
                total_rework_rounds=3,
                is_escalated=True,
            )
            blocked_reassign = self.pm.post(
                self.f.url(f"jobs/{job.id}/resolve-escalation/"),
                {"annotator": self.f.ann2.id},
                format="json",
            )
            self.assertEqual(blocked_reassign.status_code, 400, f"Status {st} should block annotator reassignment")

            cleared = self.pm.post(self.f.url(f"jobs/{job.id}/resolve-escalation/"), {}, format="json")
            self.assertEqual(cleared.status_code, 200, f"Status {st} should allow clearing escalation without annotator")
            job.refresh_from_db()
            self.assertFalse(job.is_escalated)
            self.assertEqual(job.annotator_id, self.f.ann1.id)
            self.assertEqual(job.total_rework_rounds, 3)

        delivered = self.f.job(
            status=JobStatus.DELIVERED,
            annotator=self.f.ann1,
            rework_round=3,
            total_rework_rounds=3,
            is_escalated=True,
        )
        res_del = self.pm.post(self.f.url(f"jobs/{delivered.id}/resolve-escalation/"), {}, format="json")
        self.assertEqual(res_del.status_code, 400, "DELIVERED should always block resolve-escalation")

    def test_assign_job_locks_user_and_rechecks_role_while_claim_reads_wip_and_team_inside_atomic(self):
        from rest_framework.exceptions import ValidationError as DrfValidationError

        from .services import assign_job

        job = self.f.job(status=JobStatus.ANNOTATING, annotator=self.f.ann1)
        with CaptureQueriesContext(connection) as q_assign:
            res = self.pm.post(
                self.f.url(f"jobs/{job.id}/assign/"),
                {"annotator": self.f.ann2.id},
                format="json",
            )
        self.assertEqual(res.status_code, 200, res.data)
        locks = [q["sql"] for q in q_assign if "FOR UPDATE" in q["sql"]]
        self.assertGreaterEqual(len(locks), 2)
        self.assertIn("jobs_job", locks[0])
        self.assertIn("accounts_user", locks[1])

        # Nếu vai trò vừa bị gỡ trước khi assign_job chạy → chặn lại sau khi khoá User
        RoleAssignment.objects.filter(project=self.f.project, user=self.f.ann2, role=Role.ANNOTATOR).delete()
        with self.assertRaises(DrfValidationError):
            assign_job(job, {"annotator": self.f.ann2}, self.f.pm, self.f.project)

        # claim đọc team_ids và wip_limit sau khi khoá User
        pool_job = Job.objects.create(
            project=self.f.project,
            dataset=self.f.dataset,
            batch=self.f.batch,
            name="POOL-CLAIM-LOCK",
            status=JobStatus.PENDING_ANNOTATION,
        )
        with CaptureQueriesContext(connection) as q_claim:
            claimed = self.ann1.post(self.f.url("annotator/jobs/claim/"), {}, format="json")
        self.assertEqual(claimed.status_code, 200, claimed.data)
        self.assertEqual(claimed.data["id"], pool_job.id)
        sqls = [q["sql"] for q in q_claim]
        user_lock_idx = next(i for i, s in enumerate(sqls) if "accounts_user" in s and "FOR UPDATE" in s)
        team_query_idx = next(i for i, s in enumerate(sqls) if "teams_teammember" in s)
        self.assertGreater(team_query_idx, user_lock_idx)

    def test_slice3_assign_clear_guard_overdue_scope_claim_history_issue_filter_and_full_rework(self):
        # 1. Clearing annotator is blocked on ANNOTATING and REWORK, allowed on PENDING_ANNOTATION
        j_ann = self.f.job(status=JobStatus.ANNOTATING, annotator=self.f.ann1)
        j_rew = self.f.job(status=JobStatus.REWORK, annotator=self.f.ann1)
        j_pend = self.f.job(status=JobStatus.PENDING_ANNOTATION, annotator=self.f.ann1)
        self.assertEqual(self.pm.post(self.f.url(f"jobs/{j_ann.id}/assign/"), {"annotator": None}, format="json").status_code, 400)
        self.assertEqual(self.pm.post(self.f.url(f"jobs/{j_rew.id}/assign/"), {"annotator": None}, format="json").status_code, 400)
        self.assertEqual(self.pm.post(self.f.url(f"jobs/{j_pend.id}/assign/"), {"annotator": None}, format="json").status_code, 200)

        # 2. AnnotatorJobViewSet ?overdue=1 excludes PENDING_QC1 (only ACTIVE_ANNOTATOR_STATUSES)
        past = timezone.now() - timedelta(hours=4)
        j_overdue_active = self.f.job(status=JobStatus.ANNOTATING, annotator=self.f.ann2, deadline=past)
        self.f.job(status=JobStatus.PENDING_QC1, annotator=self.f.ann2, deadline=past)
        res_ov = self.f.client(self.f.ann2).get(self.f.url("annotator/jobs/?overdue=1"))
        self.assertEqual(res_ov.status_code, 200)
        self.assertEqual([r["id"] for r in res_ov.data["results"]], [j_overdue_active.id])

        # 3. AnnotatorJobViewSet.claim excludes jobs where user was historical qc1_reviewer in ActivityLog
        hist_qc1_user = make_user("hist_qc1_ann", Role.ANNOTATOR, Role.QC1, project=self.f.project)
        Job.objects.filter(project=self.f.project, annotator__isnull=True).update(annotator=self.f.ann1)
        blocked_pool = Job.objects.create(
            project=self.f.project,
            dataset=self.f.dataset,
            batch=self.f.batch,
            name="HIST-QC1-POOL",
            status=JobStatus.PENDING_ANNOTATION,
        )
        ActivityLog.record(
            project=self.f.project,
            actor=self.f.pm,
            action="job.assign",
            target=blocked_pool,
            job=blocked_pool,
            before={"qc1_reviewer": None},
            after={"qc1_reviewer": hist_qc1_user.pk},
        )
        res_claim_blocked = self.f.client(hist_qc1_user).post(self.f.url("annotator/jobs/claim/"), {}, format="json")
        self.assertEqual(res_claim_blocked.status_code, 400)

        # 4. JobViewSet retrieve, ?locked=1, and ?issue= (both JobIssue.id and cvat_issue_id)
        j_locked = self.f.job(status=JobStatus.ANNOTATING, annotator=self.f.ann1, is_locked=True)
        issue = JobIssue.objects.create(
            project=self.f.project,
            job=j_locked,
            cvat_issue_id=77889,
            frame_number=1,
            defect_code="LBL-01",
            severity=Severity.MAJOR,
            status=JobIssue.Status.OPEN,
            authority_status=JobIssue.AuthorityStatus.VALID,
        )
        self.assertEqual(self.pm.get(self.f.url(f"jobs/{j_locked.id}/")).status_code, 200)
        res_locked = self.pm.get(self.f.url("jobs/?locked=1"))
        self.assertIn(j_locked.id, [r["id"] for r in res_locked.data["results"]])
        res_by_pk = self.pm.get(self.f.url(f"jobs/?issue={issue.id}"))
        self.assertEqual([r["id"] for r in res_by_pk.data["results"]], [j_locked.id])
        res_by_cvat = self.pm.get(self.f.url("jobs/?issue=77889"))
        self.assertEqual([r["id"] for r in res_by_cvat.data["results"]], [j_locked.id])

        # 5. bulk-move-batch rejects when job has an AuditSample in an in_progress Audit
        target_batch = Batch.objects.create(project=self.f.project, dataset=self.f.dataset, name="Target Batch")
        movable = self.f.job(status=JobStatus.PENDING_ANNOTATION, annotator=self.f.ann1)
        open_audit = Audit.objects.create(
            project=self.f.project,
            batch=self.f.batch,
            method="random",
            sampling_rate=50,
            seed=1,
            eligible_count=1,
            created_by=self.f.pm,
            status=Audit.Status.IN_PROGRESS,
        )
        AuditSample.objects.create(audit=open_audit, job=movable, auditor=self.f.qc2)
        res_move_blocked = self.pm.post(
            self.f.url("jobs/bulk-move-batch/"),
            {"ids": [movable.id], "batch": target_batch.id, "note": "move"},
            format="json",
        )
        self.assertEqual(res_move_blocked.status_code, 400)

        # 6. ReworkScope.FULL credit calculation in submit_annotation
        full_job = self.f.job(
            status=JobStatus.ANNOTATING,
            annotator=self.f.ann1,
            rework_round=1,
            total_rework_rounds=1,
            rework_scope=ReworkScope.FULL,
            object_count=20,
            last_counted_objects=20,
            round_credited_objects=5,
        )
        res_full = self.ann1.post(
            self.f.url(f"annotator/jobs/{full_job.id}/submit/"),
            {"object_count": 20, "note": "full rework done"},
            format="json",
        )
        self.assertEqual(res_full.status_code, 200, res_full.data)
        rec = DailyOutputRecord.objects.get(job=full_job, user=self.f.ann1)
        self.assertEqual(rec.object_count, 15)

    def test_submit_cvat_count_fail_open_auto_reconcile_rw05_and_confirmed_move_guard(self):
        from datetime import timedelta
        from unittest.mock import patch

        from django.utils import timezone

        from cvat_integration.client import CvatError
        from cvat_integration.sync import sync_batch

        # 1. P1A: submit fetches live CVAT count when cvat_job_id is set
        job_ok = self.f.job(status=JobStatus.ANNOTATING, annotator=self.f.ann1, cvat_job_id=8801, object_count=0)

        class _LiveCountClient:
            def count_job_objects(self, job_id, **kwargs):
                return 37

            def close(self):
                pass

        with patch("jobs.services.CvatClient", return_value=_LiveCountClient()):
            res_ok = self.ann1.post(self.f.url(f"annotator/jobs/{job_ok.id}/submit/"), {}, format="json")
        self.assertEqual(res_ok.status_code, 200, res_ok.data)
        self.assertFalse(res_ok.data["object_count_sync_warning"])
        self.assertFalse(res_ok.data["count_sync_pending"])
        self.assertEqual(res_ok.data["object_count"], 37)
        self.assertEqual(DailyOutputRecord.objects.get(job=job_ok, user=self.f.ann1).object_count, 37)

        # 2. P1A fail-open: CvatError on submit sets count_sync_pending=True, then sync_batch(count_objects=False)
        #    reconciles even after job moved past SYNCABLE_STATUSES to QC1_PASSED
        self.f.batch.cvat_task_id = 8800
        self.f.batch.save(update_fields=["cvat_task_id"])
        job_fail = self.f.job(status=JobStatus.ANNOTATING, annotator=self.f.ann1, cvat_job_id=8802, object_count=0)

        class _ErrCountClient:
            def count_job_objects(self, job_id, **kwargs):
                raise CvatError("CVAT 503")

            def close(self):
                pass

        with patch("jobs.services.CvatClient", return_value=_ErrCountClient()):
            res_warn = self.ann1.post(self.f.url(f"annotator/jobs/{job_fail.id}/submit/"), {}, format="json")
        self.assertEqual(res_warn.status_code, 200, res_warn.data)
        self.assertTrue(res_warn.data["object_count_sync_warning"])
        self.assertTrue(res_warn.data["count_sync_pending"])

        job_fail.status = JobStatus.QC1_PASSED
        job_fail.save(update_fields=["status"])

        class _ReconcileBatchClient:
            def list_task_jobs(self, task_id):
                return [{"id": 8802, "type": "annotation", "stage": "validation", "state": "completed"}]

            def count_job_objects(self, job_id, **kwargs):
                return 42

        sync_batch(self.f.batch, self.f.pm, client=_ReconcileBatchClient(), count_objects=False)
        job_fail.refresh_from_db()
        self.assertEqual(job_fail.object_count, 42)
        self.assertFalse(job_fail.count_sync_pending)
        self.assertEqual(DailyOutputRecord.objects.get(job=job_fail, user=self.f.ann1).object_count, 42)

        # 3. RW05: JobDetailSerializer.rework_durations computes per-round reject->submit hours
        now = timezone.now()
        rw_job = self.f.job(status=JobStatus.REWORK, annotator=self.f.ann1, rework_round=2, total_rework_rounds=2)
        l_r1 = ActivityLog.record(project=self.f.project, actor=self.f.qc1, action="qc1.reject", target=rw_job, job=rw_job)
        l_s1 = ActivityLog.record(
            project=self.f.project,
            actor=self.f.ann1,
            action="job.status",
            target=rw_job,
            job=rw_job,
            after={"status": JobStatus.PENDING_QC1},
        )
        l_r2 = ActivityLog.record(project=self.f.project, actor=self.f.qc2, action="qc2.reject", target=rw_job, job=rw_job)
        ActivityLog.objects.filter(pk=l_r1.pk).update(created_at=now - timedelta(hours=5))
        ActivityLog.objects.filter(pk=l_s1.pk).update(created_at=now - timedelta(hours=3))
        ActivityLog.objects.filter(pk=l_r2.pk).update(created_at=now - timedelta(hours=1))
        detail = self.pm.get(self.f.url(f"jobs/{rw_job.id}/")).data
        self.assertEqual(len(detail["rework_durations"]), 2)
        self.assertEqual(detail["rework_durations"][0]["hours"], 2.0)
        self.assertIsNone(detail["rework_durations"][1]["hours"])

        # 4. Wave 1 bulk-move-batch blocks moving QC1_PASSED job into qc2_confirmed batch
        confirmed_batch = Batch.objects.create(
            project=self.f.project,
            dataset=self.f.dataset,
            name="Confirmed Batch",
            qc2_confirmed_by=self.f.pm,
            qc2_confirmed_at=now,
        )
        qc1_done = self.f.job(status=JobStatus.QC1_PASSED, annotator=self.f.ann1, cvat_job_id=None)
        res_move = self.pm.post(
            self.f.url("jobs/bulk-move-batch/"),
            {"ids": [qc1_done.id], "batch": confirmed_batch.id, "note": "bad move"},
            format="json",
        )
        self.assertEqual(res_move.status_code, 400)


class Worker3JobRegressionTests(TestCase):
    """Hồi quy Opt-in pagination cho annotator/requests, claim loại trừ issue.resolve/reopen, và giữ ghim DISPUTE khi submit."""

    def setUp(self) -> None:
        self.f = ProjectFixture("W3J")
        self.ann1 = self.f.client(self.f.ann1)
        self.pm = self.f.client(self.f.pm)

    def test_annotator_requests_optional_pagination(self) -> None:
        j1 = self.f.job(status=JobStatus.REWORK, annotator=self.f.ann1)
        j2 = self.f.job(status=JobStatus.REWORK, annotator=self.f.ann1)
        r1 = self.ann1.post(
            self.f.url("annotator/requests/"),
            {"job": j1.id, "request_type": "data_issue", "reason": "Thiếu dữ liệu Lidar frame 1"},
            format="json",
        )
        r2 = self.ann1.post(
            self.f.url("annotator/requests/"),
            {"job": j2.id, "request_type": "data_issue", "reason": "Thiếu dữ liệu Lidar frame 2"},
            format="json",
        )
        self.assertEqual(r1.status_code, 201, r1.data)
        self.assertEqual(r2.status_code, 201, r2.data)

        plain = self.ann1.get(self.f.url("annotator/requests/"))
        self.assertEqual(plain.status_code, 200)
        self.assertIsInstance(plain.data, list)
        self.assertEqual(len(plain.data), 2)

        paged = self.ann1.get(self.f.url("annotator/requests/?page=1&page_size=1"))
        self.assertEqual(paged.status_code, 200)
        self.assertEqual(paged.data["count"], 2)
        self.assertEqual(len(paged.data["results"]), 1)

    def test_claim_excludes_jobs_with_issue_resolve_or_reopen_activity_and_submit_keeps_dispute_pinned(self) -> None:
        dual = make_user("dual_issue_claim", Role.ANNOTATOR, Role.QC1, project=self.f.project)
        pool_job = Job.objects.create(
            project=self.f.project,
            dataset=self.f.dataset,
            batch=self.f.batch,
            name="ISSUE-HIST-POOL",
            status=JobStatus.PENDING_ANNOTATION,
        )
        ActivityLog.record(
            project=self.f.project,
            actor=dual,
            action="issue.resolve",
            target=pool_job,
            job=pool_job,
            after={"status": "resolved"},
        )
        res_claim = self.f.client(dual).post(self.f.url("annotator/jobs/claim/"), {}, format="json")
        self.assertEqual(res_claim.status_code, 400)

        # submit_annotation unpins REWORK/DEADLINE/ASSIGNED but preserves DISPUTE pinned
        sub_job = self.f.job(status=JobStatus.ANNOTATING, annotator=self.f.ann1)
        n_rework = UserNotification.objects.create(
            recipient=self.f.ann1,
            project=self.f.project,
            job=sub_job,
            category=UserNotification.Category.REWORK,
            title="Rework",
            is_pinned_pending=True,
        )
        n_dispute = UserNotification.objects.create(
            recipient=self.f.ann1,
            project=self.f.project,
            job=sub_job,
            category=UserNotification.Category.DISPUTE,
            title="Dispute pending",
            is_pinned_pending=True,
        )
        res_sub = self.ann1.post(self.f.url(f"annotator/jobs/{sub_job.id}/submit/"), {}, format="json")
        self.assertEqual(res_sub.status_code, 200, res_sub.data)
        n_rework.refresh_from_db()
        n_dispute.refresh_from_db()
        self.assertFalse(n_rework.is_pinned_pending)
        self.assertTrue(n_dispute.is_pinned_pending)


class Hardening74c2d30RegressionTests(TestCase):
    """Hồi quy H1 (lock order & job-only UserNotification.batch=None), H2 (AnnotatorRequest ownership/caps/review_error) và truy vấn giới hạn."""

    def setUp(self) -> None:
        self.f = ProjectFixture("H74")
        self.pm = self.f.client(self.f.pm)
        self.ann1 = self.f.client(self.f.ann1)
        self.ann2 = self.f.client(self.f.ann2)
        self.qc1 = self.f.client(self.f.qc1)
        self.qc2 = self.f.client(self.f.qc2)

    def test_qc2_historical_or_completed_auditor_cannot_file_data_issue(self) -> None:
        job_rejected = self.f.job(status=JobStatus.REWORK, annotator=self.f.ann1, rework_round=1)
        active_audit = Audit.objects.create(
            project=self.f.project,
            batch=self.f.batch,
            method="random",
            sampling_rate=20,
            seed=0,
            eligible_count=1,
            status=Audit.Status.IN_PROGRESS,
        )
        AuditSample.objects.create(
            audit=active_audit,
            job=job_rejected,
            rework_round=0,
            auditor=self.f.qc2,
            reviewed_by=self.f.qc2,
            result=AuditSample.Result.REJECT,
        )
        res_hist = self.qc2.post(
            self.f.url("annotator/requests/"),
            {"job": job_rejected.id, "request_type": "data_issue", "reason": "Lỗi dữ liệu cũ"},
            format="json",
        )
        self.assertEqual(res_hist.status_code, 400)

        job_completed_audit = self.f.job(status=JobStatus.PENDING_QC2, annotator=self.f.ann1)
        closed_audit = Audit.objects.create(
            project=self.f.project,
            batch=self.f.batch,
            method="random",
            sampling_rate=20,
            seed=1,
            eligible_count=1,
            status=Audit.Status.COMPLETED,
            completed_at=timezone.now(),
        )
        AuditSample.objects.create(
            audit=closed_audit,
            job=job_completed_audit,
            rework_round=0,
            auditor=self.f.qc2,
            result=AuditSample.Result.PENDING,
        )
        res_closed = self.qc2.post(
            self.f.url("annotator/requests/"),
            {"job": job_completed_audit.id, "request_type": "data_issue", "reason": "Audit đã chốt"},
            format="json",
        )
        self.assertEqual(res_closed.status_code, 400)

        # Positive control: pending sample on IN_PROGRESS audit succeeds (201)
        job_active_qc2 = self.f.job(status=JobStatus.PENDING_QC2, annotator=self.f.ann1)
        AuditSample.objects.create(
            audit=active_audit,
            job=job_active_qc2,
            rework_round=0,
            auditor=self.f.qc2,
            result=AuditSample.Result.PENDING,
        )
        res_ok = self.qc2.post(
            self.f.url("annotator/requests/"),
            {"job": job_active_qc2.id, "request_type": "data_issue", "reason": "Thiếu point cloud"},
            format="json",
        )
        self.assertEqual(res_ok.status_code, 201, res_ok.data)

    def test_superuser_gets_expanded_capabilities_and_direct_roles_on_requests(self) -> None:
        su = User.objects.create_superuser("h74_su", email="h74_su@example.com", password="pw")
        su_client = self.f.client(su)

        # Superuser without direct roles gets implied PERFORM_AUDIT (PM -> QC2) and can file data_issue on assigned pending sample
        qc2_job = self.f.job(status=JobStatus.PENDING_QC2, annotator=self.f.ann1)
        audit = Audit.objects.create(
            project=self.f.project,
            batch=self.f.batch,
            method="random",
            sampling_rate=20,
            seed=2,
            eligible_count=1,
            status=Audit.Status.IN_PROGRESS,
        )
        AuditSample.objects.create(
            audit=audit,
            job=qc2_job,
            rework_round=0,
            auditor=su,
            result=AuditSample.Result.PENDING,
        )
        res_data_issue = su_client.post(
            self.f.url("annotator/requests/"),
            {"job": qc2_job.id, "request_type": "data_issue", "reason": "Frame bị hỏng dữ liệu"},
            format="json",
        )
        self.assertEqual(res_data_issue.status_code, 201, res_data_issue.data)

        # Superuser with direct Role.ANNOTATOR keeps ANNOTATE_JOBS capability and can file error_dispute
        RoleAssignment.objects.create(user=su, project=self.f.project, role=Role.ANNOTATOR)
        ann_job = self.f.job(status=JobStatus.REWORK, annotator=su, rework_round=1)
        err = ReviewError.objects.create(
            job=ann_job,
            stage=ReviewStage.QC1,
            rework_round=0,
            category=self.f.category,
            severity=Severity.MAJOR,
        )
        res_dispute = su_client.post(
            self.f.url("annotator/requests/"),
            {
                "job": ann_job.id,
                "review_error": err.id,
                "request_type": "error_dispute",
                "reason": "Box đúng chuẩn guideline",
            },
            format="json",
        )
        self.assertEqual(res_dispute.status_code, 201, res_dispute.data)

    def test_review_error_rejected_on_data_issue_and_rbac_on_resolve_and_retrieve(self) -> None:
        job = self.f.job(status=JobStatus.REWORK, annotator=self.f.ann1, qc1_reviewer=self.f.qc1, rework_round=1)
        err = ReviewError.objects.create(
            job=job,
            stage=ReviewStage.QC1,
            rework_round=0,
            category=self.f.category,
            severity=Severity.MAJOR,
        )

        bad_data_issue = self.ann1.post(
            self.f.url("annotator/requests/"),
            {
                "job": job.id,
                "review_error": err.id,
                "request_type": "data_issue",
                "reason": "Không được gắn review_error vào data_issue",
            },
            format="json",
        )
        self.assertEqual(bad_data_issue.status_code, 400)
        self.assertIn("review_error", bad_data_issue.data)

        created = self.ann1.post(
            self.f.url("annotator/requests/"),
            {"job": job.id, "request_type": "data_issue", "reason": "Thiếu cảm biến camera"},
            format="json",
        )
        self.assertEqual(created.status_code, 201, created.data)
        req_id = created.data["id"]

        # Job-only DISPUTE notifications must keep batch_id=None (no FK lock on projects_batch)
        self.assertFalse(
            UserNotification.objects.filter(
                project=self.f.project,
                job=job,
                category=UserNotification.Category.DISPUTE,
                batch__isnull=False,
            ).exists()
        )

        # QC1 & QC2 cannot resolve (403)
        self.assertEqual(
            self.qc1.post(
                self.f.url(f"annotator/requests/{req_id}/resolve/"),
                {"status": AnnotatorRequest.Status.RESOLVED},
                format="json",
            ).status_code,
            403,
        )
        self.assertEqual(
            self.qc2.post(
                self.f.url(f"annotator/requests/{req_id}/resolve/"),
                {"status": AnnotatorRequest.Status.RESOLVED},
                format="json",
            ).status_code,
            403,
        )

        # Cross-user retrieve returns 404; creator & PM return 200
        self.assertEqual(self.ann2.get(self.f.url(f"annotator/requests/{req_id}/")).status_code, 404)
        self.assertEqual(self.qc1.get(self.f.url(f"annotator/requests/{req_id}/")).status_code, 404)
        self.assertEqual(self.qc2.get(self.f.url(f"annotator/requests/{req_id}/")).status_code, 404)
        self.assertEqual(self.ann1.get(self.f.url(f"annotator/requests/{req_id}/")).status_code, 200)
        self.assertEqual(self.pm.get(self.f.url(f"annotator/requests/{req_id}/")).status_code, 200)

    def test_unlock_locks_batch_before_job_and_job_notifications_omit_batch_and_skip_inactive(self) -> None:
        from projects.notifications import (
            notify_assigned,
            notify_deadline_changed,
            notify_escalated,
            notify_job_submitted_for_qc1,
            notify_pm_rework_unassigned,
            notify_rework,
            notify_unassigned,
        )
        from quality.issues import pm_rule_job_issue, resolve_job_issue

        approved = self.f.job(status=JobStatus.APPROVED, annotator=self.f.ann1, is_locked=True)
        with CaptureQueriesContext(connection) as ctx:
            res = self.pm.post(self.f.url(f"jobs/{approved.id}/unlock/"), {}, format="json")
        self.assertEqual(res.status_code, 200, res.data)
        locks = [q["sql"] for q in ctx.captured_queries if "FOR UPDATE" in q["sql"]]
        self.assertGreaterEqual(len(locks), 2)
        self.assertIn("projects_batch", locks[0])
        self.assertIn("jobs_job", locks[1])

        # resolve_job_issue and pm_rule_job_issue lock Batch -> Job -> JobIssue
        ji1 = JobIssue.objects.create(
            project=self.f.project,
            job=approved,
            cvat_issue_id=7401,
            author=self.f.qc1,
            author_stage=JobIssue.AuthorStage.QC1,
            authority_status=JobIssue.AuthorityStatus.VALID,
            severity=Severity.MAJOR,
            status=JobIssue.Status.OPEN,
        )
        ji2 = JobIssue.objects.create(
            project=self.f.project,
            job=approved,
            cvat_issue_id=7402,
            author=self.f.qc1,
            author_stage=JobIssue.AuthorStage.QC1,
            authority_status=JobIssue.AuthorityStatus.VALID,
            severity=Severity.MAJOR,
            status=JobIssue.Status.OPEN,
        )
        with CaptureQueriesContext(connection) as ctx_res:
            resolve_job_issue(self.f.project, ji1.id, actor=self.f.pm, can_manage_jobs=True, can_audit=True)
        res_locks = [q["sql"] for q in ctx_res.captured_queries if "FOR UPDATE" in q["sql"]]
        self.assertGreaterEqual(len(res_locks), 3)
        self.assertIn("projects_batch", res_locks[0])
        self.assertIn("jobs_job", res_locks[1])
        self.assertIn("quality_jobissue", res_locks[2])

        with CaptureQueriesContext(connection) as ctx_rule:
            pm_rule_job_issue(self.f.project, ji2.id, actor=self.f.pm, decision="not_an_issue")
        rule_locks = [q["sql"] for q in ctx_rule.captured_queries if "FOR UPDATE" in q["sql"]]
        self.assertGreaterEqual(len(rule_locks), 3)
        self.assertIn("projects_batch", rule_locks[0])
        self.assertIn("jobs_job", rule_locks[1])
        self.assertIn("quality_jobissue", rule_locks[2])

        # Job-only notification helpers must set batch=None
        job = self.f.job(status=JobStatus.REWORK, annotator=self.f.ann1, qc1_reviewer=None, rework_round=1)
        notify_assigned(self.f.project, job, self.f.ann1, role_label="Annotator", actor=self.f.pm)
        notify_unassigned(self.f.project, job, self.f.ann1, role_label="Annotator", actor=self.f.pm)
        notify_rework(self.f.project, job, error_count=1, actor=self.f.qc1, include_qc1=True)
        notify_escalated(self.f.project, job, actor=self.f.qc1)
        notify_pm_rework_unassigned(self.f.project, job, previous_username="old_ann")
        notify_job_submitted_for_qc1(self.f.project, job, actor=self.f.ann1)
        notify_deadline_changed(
            self.f.project,
            old_deadline=None,
            new_deadline=timezone.now() + timedelta(days=1),
            actor=self.f.pm,
            job=job,
        )
        job_with_qc1 = self.f.job(
            status=JobStatus.REWORK, annotator=self.f.ann1, qc1_reviewer=self.f.qc1, rework_round=1
        )
        notify_rework(self.f.project, job_with_qc1, error_count=1, stage_label="QC2", actor=self.f.qc2, include_qc1=True)
        job_notifs = list(UserNotification.objects.filter(project=self.f.project, job__in=[job, job_with_qc1]))
        self.assertTrue(job_notifs)
        self.assertTrue(all(n.batch_id is None for n in job_notifs))

        # notify_rework skips inactive annotator and inactive qc1_reviewer
        inactive_ann = make_user("h74_inactive_ann", Role.ANNOTATOR, project=self.f.project)
        inactive_qc1 = make_user("h74_inactive_qc1", Role.QC1, project=self.f.project)
        inactive_ann.is_active = False
        inactive_qc1.is_active = False
        inactive_ann.save(update_fields=["is_active"])
        inactive_qc1.save(update_fields=["is_active"])
        inactive_job = self.f.job(
            status=JobStatus.REWORK, annotator=inactive_ann, qc1_reviewer=inactive_qc1, rework_round=1
        )
        notify_rework(self.f.project, inactive_job, error_count=2, stage_label="QC2", actor=self.f.qc2, include_qc1=True)
        self.assertFalse(UserNotification.objects.filter(job=inactive_job, recipient=inactive_ann).exists())
        self.assertFalse(UserNotification.objects.filter(job=inactive_job, recipient=inactive_qc1).exists())

    def test_alerts_bounds_audit_sample_query_and_bulk_deadline_prefetches_assignees(self) -> None:
        # Historical audit sample for qc2 on a job NOT in alerts
        hist_job = self.f.job(status=JobStatus.APPROVED, annotator=self.f.ann1)
        audit = Audit.objects.create(
            project=self.f.project,
            batch=self.f.batch,
            method="random",
            sampling_rate=20,
            seed=3,
            eligible_count=1,
            status=Audit.Status.IN_PROGRESS,
        )
        AuditSample.objects.create(
            audit=audit,
            job=hist_job,
            rework_round=0,
            auditor=self.f.qc2,
            result=AuditSample.Result.PASS,
        )

        # With zero job notifications and zero due items, /alerts/ must not run the sample_by_job scan at all
        with CaptureQueriesContext(connection) as ctx_empty:
            res_empty = self.qc2.get(self.f.url("alerts/"))
        self.assertEqual(res_empty.status_code, 200)
        sample_queries_empty = [q["sql"] for q in ctx_empty.captured_queries if "quality_auditsample" in q["sql"]]
        # Only build_dynamic_deadline_items checks pending IN_PROGRESS samples; no sample_by_job scan
        self.assertTrue(
            all('"audit_id"' not in sql.split("FROM", 1)[0] for sql in sample_queries_empty),
            sample_queries_empty,
        )

        # With a persisted job notification, /alerts/ filters AuditSample by job_id IN (...)
        notif_job = self.f.job(status=JobStatus.PENDING_QC2, annotator=self.f.ann2)
        sample = AuditSample.objects.create(
            audit=audit,
            job=notif_job,
            rework_round=0,
            auditor=self.f.qc2,
            result=AuditSample.Result.PENDING,
        )
        UserNotification.objects.create(
            recipient=self.f.qc2,
            project=self.f.project,
            job=notif_job,
            category=UserNotification.Category.ASSIGNED,
            title="Bạn được giao QC2",
            action_url=f"/projects/{self.f.project.id}/qc2/work",
        )
        with CaptureQueriesContext(connection) as ctx_with_notif:
            res_notif = self.qc2.get(self.f.url("alerts/"))
        self.assertEqual(res_notif.status_code, 200)
        self.assertTrue(
            any(
                a["link"].get("type") == "qc2_audit" and a["link"].get("sample") == sample.id
                for a in res_notif.data
            )
        )
        lookup_queries = [
            q["sql"]
            for q in ctx_with_notif.captured_queries
            if "quality_auditsample" in q["sql"] and '"audit_id"' in q["sql"].split("FROM", 1)[0]
        ]
        self.assertEqual(len(lookup_queries), 1)
        self.assertIn("IN (", lookup_queries[0])

        # bulk_deadline should not N+1 fetch annotator/qc1_reviewer users per job
        j1 = self.f.job(status=JobStatus.ANNOTATING, annotator=self.f.ann1, qc1_reviewer=self.f.qc1)
        j2 = self.f.job(status=JobStatus.ANNOTATING, annotator=self.f.ann2, qc1_reviewer=self.f.qc1)
        new_dl = (timezone.now() + timedelta(days=2)).isoformat()
        with CaptureQueriesContext(connection) as ctx_bulk:
            res_bulk = self.pm.post(
                self.f.url("jobs/bulk-deadline/"),
                {"ids": [j1.id, j2.id], "deadline": new_dl, "note": "Cập nhật đồng loạt"},
                format="json",
            )
        self.assertEqual(res_bulk.status_code, 200, res_bulk.data)
        per_user_lookups = [
            q["sql"]
            for q in ctx_bulk.captured_queries
            if 'FROM "accounts_user"' in q["sql"] and 'WHERE "accounts_user"."id" =' in q["sql"]
        ]
        self.assertEqual(per_user_lookups, [])


class TrackB4ACvatSyncAndWorkStartTests(TestCase):
    """Hồi quy Track B4-A: assignment_sync_status (5 trạng thái + không N+1), chặn start khi chưa liên kết CVAT, và require_cvat_linked."""

    def setUp(self) -> None:
        self.f = ProjectFixture("B4A")
        self.pm = self.f.client(self.f.pm)
        self.ann1 = self.f.client(self.f.ann1)
        self.ann2 = self.f.client(self.f.ann2)
        self.qc1 = self.f.client(self.f.qc1)

    def test_assignment_sync_status_all_five_states_and_n_plus_one_free_list(self) -> None:
        CvatAccount.objects.create(user=self.f.ann2, cvat_user_id=7402, cvat_username="b4a_ann2")
        CvatAccount.objects.create(user=self.f.qc2, cvat_user_id=7403, cvat_username="b4a_qc2")

        j_not_cvat = self.f.job(status=JobStatus.PENDING_ANNOTATION, annotator=self.f.ann1, cvat_job_id=None)
        j_unlinked = self.f.job(status=JobStatus.PENDING_ANNOTATION, annotator=self.f.ann1, cvat_job_id=6001)
        j_synced = self.f.job(
            status=JobStatus.ANNOTATING,
            annotator=self.f.ann2,
            cvat_job_id=6002,
            cvat_assignee_id=7402,
        )
        j_none_synced = self.f.job(
            status=JobStatus.APPROVED,
            annotator=self.f.ann2,
            cvat_job_id=6003,
            cvat_assignee_id=None,
        )
        j_pending = self.f.job(
            status=JobStatus.ANNOTATING,
            annotator=self.f.ann2,
            cvat_job_id=6004,
            cvat_assignee_id=None,
        )
        CvatAssigneeOutbox.objects.create(
            project=self.f.project,
            job=j_pending,
            cvat_job_id=6004,
            target_holder=self.f.ann2,
            target_cvat_user_id=7402,
            status=CvatAssigneeOutbox.Status.PENDING,
        )
        j_none_pending = self.f.job(
            status=JobStatus.APPROVED,
            annotator=self.f.ann2,
            cvat_job_id=6005,
            cvat_assignee_id=7402,
        )
        j_failed = self.f.job(
            status=JobStatus.ANNOTATING,
            annotator=self.f.ann2,
            cvat_job_id=6006,
            cvat_assignee_id=None,
        )
        CvatAssigneeOutbox.objects.create(
            project=self.f.project,
            job=j_failed,
            cvat_job_id=6006,
            target_holder=self.f.ann2,
            target_cvat_user_id=7402,
            status=CvatAssigneeOutbox.Status.DONE,
        )
        CvatAssigneeOutbox.objects.create(
            project=self.f.project,
            job=j_failed,
            cvat_job_id=6006,
            target_holder=self.f.ann2,
            target_cvat_user_id=7402,
            status=CvatAssigneeOutbox.Status.DEAD,
        )
        j_none_failed = self.f.job(
            status=JobStatus.APPROVED,
            annotator=self.f.ann2,
            cvat_job_id=6007,
            cvat_assignee_id=7402,
        )
        CvatAssigneeOutbox.objects.create(
            project=self.f.project,
            job=j_none_failed,
            cvat_job_id=6007,
            target_holder=None,
            target_cvat_user_id=None,
            status=CvatAssigneeOutbox.Status.DEAD,
        )
        j_qc2_synced = self.f.job(
            status=JobStatus.PENDING_QC2,
            annotator=self.f.ann1,
            cvat_job_id=6008,
            cvat_assignee_id=7403,
        )
        audit = Audit.objects.create(
            project=self.f.project,
            batch=self.f.batch,
            method="random",
            sampling_rate=20,
            seed=10,
            eligible_count=1,
            status=Audit.Status.IN_PROGRESS,
        )
        AuditSample.objects.create(
            audit=audit,
            job=j_qc2_synced,
            rework_round=0,
            auditor=self.f.qc2,
            result=AuditSample.Result.PENDING,
        )

        with CaptureQueriesContext(connection) as ctx:
            res = self.pm.get(self.f.url("jobs/"))
        self.assertEqual(res.status_code, 200, res.data)
        by_id = {row["id"]: row["assignment_sync_status"] for row in res.data["results"]}
        self.assertEqual(by_id[j_not_cvat.id], "not_cvat")
        self.assertEqual(by_id[j_unlinked.id], "unlinked_cvat")
        self.assertEqual(by_id[j_synced.id], "synced")
        self.assertEqual(by_id[j_none_synced.id], "synced")
        self.assertEqual(by_id[j_pending.id], "pending_push")
        self.assertEqual(by_id[j_none_pending.id], "pending_push")
        self.assertEqual(by_id[j_failed.id], "push_failed")
        self.assertEqual(by_id[j_none_failed.id], "push_failed")
        self.assertEqual(by_id[j_qc2_synced.id], "synced")

        # Prefetched list must not run per-job CvatAccount or CvatAssigneeOutbox queries
        standalone_cvat_acct = [
            q["sql"] for q in ctx.captured_queries if 'FROM "cvat_integration_cvataccount"' in q["sql"]
        ]
        outbox_queries = [
            q["sql"] for q in ctx.captured_queries if 'FROM "cvat_integration_cvatassigneeoutbox"' in q["sql"]
        ]
        self.assertEqual(standalone_cvat_acct, [])
        self.assertEqual(len(outbox_queries), 1)

    def test_start_annotation_and_start_qc1_require_cvat_account_only_on_live_cvat_jobs(self) -> None:
        # 1. Annotator: live CVAT + unlinked -> 400; offline (CVAT_URL="") -> 200; linked (even pending_push) -> 200; non-CVAT -> 200
        cvat_ann_job = self.f.job(status=JobStatus.PENDING_ANNOTATION, annotator=self.f.ann1, cvat_job_id=6101)
        non_cvat_ann_job = self.f.job(status=JobStatus.PENDING_ANNOTATION, annotator=self.f.ann2, cvat_job_id=None)

        with override_settings(CVAT_URL="https://cvat.example.com"):
            blocked = self.ann1.post(self.f.url(f"annotator/jobs/{cvat_ann_job.id}/start/"), {}, format="json")
            self.assertEqual(blocked.status_code, 400)
            self.assertIn("liên kết tài khoản CVAT", str(blocked.data))

            # Non-CVAT job is unaffected even when CVAT_URL is configured
            ok_non_cvat = self.ann2.post(self.f.url(f"annotator/jobs/{non_cvat_ann_job.id}/start/"), {}, format="json")
            self.assertEqual(ok_non_cvat.status_code, 200, ok_non_cvat.data)

        # Offline mode (CVAT_URL="") allows unlinked annotator
        with override_settings(CVAT_URL=""):
            ok_offline = self.ann1.post(self.f.url(f"annotator/jobs/{cvat_ann_job.id}/start/"), {}, format="json")
            self.assertEqual(ok_offline.status_code, 200, ok_offline.data)

        # Linked annotator succeeds on live CVAT even while cvat_assignee_id=None (pending_push)
        CvatAccount.objects.create(user=self.f.ann1, cvat_user_id=7501, cvat_username="b4a_start_ann1")
        cvat_ann_job2 = self.f.job(
            status=JobStatus.PENDING_ANNOTATION,
            annotator=self.f.ann1,
            cvat_job_id=6102,
            cvat_assignee_id=None,
        )
        with override_settings(CVAT_URL="https://cvat.example.com"):
            ok_linked = self.ann1.post(self.f.url(f"annotator/jobs/{cvat_ann_job2.id}/start/"), {}, format="json")
            self.assertEqual(ok_linked.status_code, 200, ok_linked.data)

        # 2. QC1: live CVAT + unlinked -> 400; offline -> 200; linked (even pending_push) -> 200
        cvat_qc1_job = self.f.job(
            status=JobStatus.PENDING_QC1,
            annotator=self.f.ann1,
            qc1_reviewer=self.f.qc1,
            cvat_job_id=6103,
        )
        with override_settings(CVAT_URL="https://cvat.example.com"):
            blocked_qc1 = self.qc1.post(self.f.url(f"qc1/jobs/{cvat_qc1_job.id}/start/"), {}, format="json")
            self.assertEqual(blocked_qc1.status_code, 400)
            self.assertIn("liên kết tài khoản CVAT", str(blocked_qc1.data))

        with override_settings(CVAT_URL=""):
            ok_qc1_offline = self.qc1.post(self.f.url(f"qc1/jobs/{cvat_qc1_job.id}/start/"), {}, format="json")
            self.assertEqual(ok_qc1_offline.status_code, 200, ok_qc1_offline.data)

        CvatAccount.objects.create(user=self.f.qc1, cvat_user_id=7502, cvat_username="b4a_start_qc1")
        cvat_qc1_job2 = self.f.job(
            status=JobStatus.PENDING_QC1,
            annotator=self.f.ann1,
            qc1_reviewer=self.f.qc1,
            cvat_job_id=6104,
            cvat_assignee_id=None,
        )
        with override_settings(CVAT_URL="https://cvat.example.com"):
            ok_qc1_linked = self.qc1.post(self.f.url(f"qc1/jobs/{cvat_qc1_job2.id}/start/"), {}, format="json")
            self.assertEqual(ok_qc1_linked.status_code, 200, ok_qc1_linked.data)

    def test_auto_assign_endpoint_honors_require_cvat_linked_flag(self) -> None:
        CvatAccount.objects.create(user=self.f.ann2, cvat_user_id=7602, cvat_username="b4a_auto_ann2")
        cvat_pool_job = Job.objects.create(
            project=self.f.project,
            dataset=self.f.dataset,
            batch=self.f.batch,
            name="B4A-AUTO-CVAT",
            status=JobStatus.PENDING_ANNOTATION,
            cvat_job_id=6201,
        )

        # With require_cvat_linked=True and only unlinked ann1 as candidate -> skipped with unlinked_cvat
        res_skip = self.pm.post(
            self.f.url("jobs/auto-assign/"),
            {
                "stage": "annotation",
                "job_ids": [cvat_pool_job.id],
                "candidate_user_ids": [self.f.ann1.id],
                "require_cvat_linked": True,
                "dry_run": True,
            },
            format="json",
        )
        self.assertEqual(res_skip.status_code, 200, res_skip.data)
        self.assertEqual(res_skip.data["assigned_count"], 0)
        self.assertEqual(res_skip.data["skipped"][0]["reason"], "unlinked_cvat")

        # With require_cvat_linked=True and both candidates -> picks linked ann2
        res_pick = self.pm.post(
            self.f.url("jobs/auto-assign/"),
            {
                "stage": "annotation",
                "job_ids": [cvat_pool_job.id],
                "candidate_user_ids": [self.f.ann1.id, self.f.ann2.id],
                "require_cvat_linked": True,
                "dry_run": False,
            },
            format="json",
        )
        self.assertEqual(res_pick.status_code, 200, res_pick.data)
        self.assertEqual(res_pick.data["assigned_count"], 1)
        self.assertEqual(res_pick.data["assignments"][0]["user"]["id"], self.f.ann2.id)
        cvat_pool_job.refresh_from_db()
        self.assertEqual(cvat_pool_job.annotator_id, self.f.ann2.id)
