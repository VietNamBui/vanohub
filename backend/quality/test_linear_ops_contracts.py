"""Kiểm thử tích hợp cho luồng thẳng Anno → QC1 → QC2 → PM, bộ lấy mẫu frame QC2, bảo vệ KPI và các API vận hành."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone

from accounts.models import Role, User
from accounts.testing import ProjectFixture, make_user
from cvat_integration.models import CvatAccount
from cvat_integration.sync.objects import _apply_object_count
from jobs.models import AnnotationSubmission, Job, JobStatus, ObjectCountLog
from jobs.submissions import credited_by_user, credited_daily_for_user, credited_objects
from projects.models import Batch, DataStatus, Delivery
from quality.models import Audit, AuditSample, ErrorCategory, ErrorVerdict, JobIssue, ReviewError, ReviewStage, Severity
from quality.qc2 import SAMPLERS, open_audit_for, pick_frames, register_frame_sampler
from teams.models import Team, TeamMember


class LinearWorkflowAndOpsContractTests(TestCase):
    def setUp(self) -> None:
        self.f = ProjectFixture("OPS")
        self.pm = self.f.client(self.f.pm)
        self.qc2 = self.f.client(self.f.qc2)
        self.qc1 = self.f.client(self.f.qc1)
        self.ann1 = self.f.client(self.f.ann1)
        self.outsider = self.f.client(self.f.outsider)

    def test_404_isolation_and_capability_guards_across_new_endpoints(self) -> None:
        job = self.f.job(status=JobStatus.PENDING_ANNOTATION, annotator=self.f.ann1, frame_count=12)
        protected_get_urls = [
            "my/jobs/",
            f"my/jobs/{job.id}/",
            "my/dashboard/",
            "qc1/dashboard/",
            "qc2/dashboard/",
            "dashboard/",
            "dashboard/analysis/",
            "quality/overview/",
            "quality/people/",
            f"members/{self.f.ann1.id}/detail/",
            "user-search/?q=ann",
            "alerts/",
            "search/?q=J1",
            "jobs/qc2-queue/",
            "jobs/assignee-candidates/?role=annotator",
        ]
        for path in protected_get_urls:
            self.assertEqual(self.outsider.get(self.f.url(path)).status_code, 404, path)

        # Annotator bị chặn ở endpoint PM / QC1 / QC2 (403)
        self.assertEqual(self.ann1.get(self.f.url("dashboard/")).status_code, 403)
        self.assertEqual(self.ann1.get(self.f.url("qc1/dashboard/")).status_code, 403)
        self.assertEqual(self.ann1.get(self.f.url("qc2/dashboard/")).status_code, 403)
        self.assertEqual(self.ann1.post(self.f.url("jobs/deliver/"), {"jobs": [job.id]}, format="json").status_code, 403)
        self.assertEqual(self.qc1.get(self.f.url("my/jobs/")).status_code, 403)

    def test_linear_anno_qc1_qc2_pm_flow_and_kpi_baseline_protection(self) -> None:
        job = self.f.job(
            status=JobStatus.PENDING_ANNOTATION,
            annotator=self.f.ann1,
            qc1_reviewer=self.f.qc1,
            frame_count=20,
            object_count=15,
            deadline=timezone.now() + timedelta(days=2),
        )

        # 1. Annotator: xem danh sách /my/jobs/, bấm start, bấm submit
        my_list = self.ann1.get(self.f.url("my/jobs/"))
        self.assertEqual(my_list.status_code, 200)
        self.assertEqual(my_list.data["counts"]["doing"], 1)
        self.assertEqual(my_list.data["results"][0]["bucket"], "doing")

        started = self.ann1.post(self.f.url(f"my/jobs/{job.id}/start/"), {}, format="json")
        self.assertEqual(started.status_code, 200)
        self.assertEqual(started.data["status"], JobStatus.ANNOTATING)

        submitted = self.ann1.post(self.f.url(f"my/jobs/{job.id}/submit/"), {}, format="json")
        self.assertEqual(submitted.status_code, 200)
        self.assertEqual(submitted.data["status"], JobStatus.PENDING_QC1)
        self.assertEqual(submitted.data["bucket"], "submitted")
        self.assertEqual(AnnotationSubmission.objects.filter(job=job, annotator=self.f.ann1, round=0).count(), 1)
        self.assertTrue(
            ObjectCountLog.objects.filter(job=job, annotator=self.f.ann1, kind=ObjectCountLog.Kind.SUBMIT).exists()
        )

        # 2. QC1: xem hàng đợi (bucket + counts), trả về bằng endpoint chuẩn /reject/
        qc1_list = self.qc1.get(self.f.url("qc1/jobs/"))
        self.assertEqual(qc1_list.status_code, 200)
        self.assertEqual(qc1_list.data["counts"]["waiting"], 1)
        self.assertEqual(qc1_list.data["results"][0]["bucket"], "waiting")

        returned = self.qc1.post(
            self.f.url(f"qc1/jobs/{job.id}/reject/"),
            {
                "errors": [
                    {"category": self.f.category.id, "location": "frame 4", "description": "Thiếu nhãn xe tải"}
                ],
                "comment": "Thiếu nhãn xe tải",
            },
            format="json",
        )
        self.assertEqual(returned.status_code, 200, returned.data)
        self.assertEqual(returned.data["status"], JobStatus.REWORK)

        # Annotator kiểm tra chi tiết job thấy last_return, sửa thêm 5 object và nộp lại
        my_detail = self.ann1.get(self.f.url(f"my/jobs/{job.id}/")).data
        self.assertEqual(my_detail["bucket"], "fix")
        self.assertEqual(my_detail["last_return"]["stage"], "QC1")
        Job.objects.filter(pk=job.pk).update(object_count=20)
        self.assertEqual(self.ann1.post(self.f.url(f"my/jobs/{job.id}/submit/"), {}, format="json").status_code, 200)

        # KPI Annotator chỉ cộng 15 + 5 = 20 object
        window_start = timezone.now() - timedelta(hours=1)
        window_end = timezone.now() + timedelta(hours=1)
        self.assertEqual(credited_objects(self.f.project, window_start, window_end), 20)
        self.assertEqual(credited_by_user(self.f.project, window_start, window_end)[self.f.ann1.id], 20)
        self.assertTrue(credited_daily_for_user(self.f.project, self.f.ann1.id, window_start, window_end))

        # 3. QC1 kiểm lại (bucket=recheck) và cho Đạt → sang THẲNG PENDING_QC2 kèm AuditSample
        qc1_recheck = self.qc1.get(self.f.url(f"qc1/jobs/{job.id}/")).data
        self.assertEqual(qc1_recheck["bucket"], "recheck")
        self.assertIsNotNone(qc1_recheck["last_return"])

        passed_qc1 = self.qc1.post(self.f.url(f"qc1/jobs/{job.id}/pass/"), {"comment": "Đã sửa đủ"}, format="json")
        self.assertEqual(passed_qc1.status_code, 200)
        self.assertEqual(passed_qc1.data["status"], JobStatus.PENDING_QC2)
        sample = AuditSample.objects.get(job=job, result=AuditSample.Result.PENDING)
        self.assertEqual(sample.auditor_id, self.f.qc2.id)

        # Giả lập lệch object_count trong giai đoạn QC1_REVIEWING và PENDING_QC2: KHÔNG cộng KPI!
        Job.objects.filter(pk=job.pk).update(status=JobStatus.QC1_REVIEWING)
        job.refresh_from_db()
        _apply_object_count(job, 45, credit_output=True)
        self.assertTrue(
            ObjectCountLog.objects.filter(
                job=job, kind=ObjectCountLog.Kind.BASELINE, annotator__isnull=True, object_count=45
            ).exists()
        )
        Job.objects.filter(pk=job.pk).update(status=JobStatus.PENDING_QC2, object_count=20)
        job.refresh_from_db()
        self.assertFalse(_apply_object_count(job, 99, credit_output=True))
        self.assertEqual(credited_objects(self.f.project, window_start, window_end), 20)

        # 4. QC2: chặn reject về 'qc1' (vì QC1 không sửa được nhãn), cho phép start + mark + reject về 'anno'
        bad_reject = self.qc2.post(
            self.f.url(f"audit-samples/{sample.id}/reject/"),
            {"to": "qc1", "errors": [{"category": self.f.category.id, "frame_number": sample.frames[0]}]},
            format="json",
        )
        self.assertEqual(bad_reject.status_code, 400)

        self.assertEqual(self.qc2.post(self.f.url(f"audit-samples/{sample.id}/start/"), {}, format="json").status_code, 200)
        marked = self.qc2.post(
            self.f.url(f"audit-samples/{sample.id}/mark/"),
            {"frame": sample.frames[0], "state": "error", "category": self.f.category.id, "note": "Lệch khung"},
            format="json",
        )
        self.assertEqual(marked.status_code, 200, marked.data)
        self.assertEqual(marked.data["frame_marks"][str(sample.frames[0])]["state"], "error")
        # Xoá đánh dấu frame về none rồi chấm Đạt
        self.assertEqual(
            self.qc2.post(
                self.f.url(f"audit-samples/{sample.id}/mark/"),
                {"frame": sample.frames[0], "state": "none"},
                format="json",
            ).status_code,
            200,
        )
        passed_qc2 = self.qc2.post(
            self.f.url(f"audit-samples/{sample.id}/pass/"),
            {"comment": "Đạt chuẩn QC2"},
            format="json",
        )
        self.assertEqual(passed_qc2.status_code, 200)
        job.refresh_from_db()
        self.assertEqual(job.status, JobStatus.APPROVED)

        # 5. PM: bàn giao qua /jobs/deliver/ → tạo Delivery duy nhất cho batch, đóng Audit và chuyển job sang DELIVERED
        delivered = self.pm.post(
            self.f.url("jobs/deliver/"),
            {"ids": [job.id]},
            format="json",
        )
        self.assertEqual(delivered.status_code, 200, delivered.data)
        self.assertEqual(delivered.data["delivered"], 1)
        job.refresh_from_db()
        self.f.batch.refresh_from_db()
        self.assertEqual(job.status, JobStatus.DELIVERED)
        self.assertIsNotNone(job.delivered_at)
        self.assertEqual(self.f.batch.status, DataStatus.DELIVERED)
        self.assertEqual(Delivery.objects.filter(batch=self.f.batch).count(), 1)
        self.assertFalse(Audit.objects.filter(batch=self.f.batch, status=Audit.Status.IN_PROGRESS).exists())

        # Kiểm tra các dashboard Anno, QC1, QC2, PM sau một vòng hoàn chỉnh
        self.assertEqual(self.ann1.get(self.f.url("my/dashboard/")).status_code, 200)
        self.assertEqual(self.qc1.get(self.f.url("qc1/dashboard/")).status_code, 200)
        self.assertEqual(self.qc2.get(self.f.url("qc2/dashboard/")).status_code, 200)
        self.assertEqual(self.pm.get(self.f.url("dashboard/")).status_code, 200)
        for metric in ("output", "errors", "quality"):
            self.assertEqual(self.pm.get(self.f.url(f"dashboard/analysis/?metric={metric}&days=7")).status_code, 200)
        self.assertEqual(self.pm.get(self.f.url("quality/overview/?days=7")).status_code, 200)
        self.assertEqual(self.pm.get(self.f.url("quality/people/?days=7")).status_code, 200)

    def test_pluggable_frame_samplers_and_audit_lifecycle_endpoints(self) -> None:
        job = self.f.job(status=JobStatus.PENDING_QC2, annotator=self.f.ann1, frame_count=20, cvat_start_frame=100)

        rand_frames = pick_frames(job, 25, method="random")
        strat_frames = pick_frames(job, 25, method="stratified")
        self.assertEqual(len(rand_frames), 5)
        self.assertEqual(len(strat_frames), 5)
        # Stratified mặc định rải đều 5 tầng trên [100..119]
        for idx, frame in enumerate(strat_frames):
            self.assertGreaterEqual(frame, 100 + idx * 4)
            self.assertLess(frame, 100 + (idx + 1) * 4)

        # Cắm thử bộ lấy mẫu stratified tuỳ chỉnh qua register_frame_sampler rồi khôi phục
        original_strat = SAMPLERS["stratified"]
        try:
            register_frame_sampler("stratified", lambda j, cands, count, rng, *, audit=None: cands[-count:])
            self.assertEqual(pick_frames(job, 20, method="stratified"), [116, 117, 118, 119])
        finally:
            register_frame_sampler("stratified", original_strat)

        # Cấu hình project sampling_rate và kiểm tra AuditViewSet chỉ đọc (POST bị chặn 405)
        cfg = self.pm.patch(
            self.f.url("settings/"),
            {"sampling_rate": 30},
            format="json",
        )
        self.assertEqual(cfg.status_code, 200, cfg.data)
        self.assertEqual(
            self.pm.post(self.f.url("audits/"), {"scope": "job", "jobs": [job.id]}, format="json").status_code,
            405,
        )

    def test_error_category_destroy_deletes_unused_and_deactivates_referenced(self) -> None:
        unused = ErrorCategory.objects.create(project=self.f.project, name="Lỗi thử nghiệm", weight=3, auto_return=True)
        del_unused = self.pm.delete(self.f.url(f"error-categories/{unused.id}/"))
        self.assertEqual(del_unused.status_code, 204)
        self.assertFalse(ErrorCategory.objects.filter(pk=unused.id).exists())

        # self.f.category được gắn lỗi → chỉ ẩn (is_active=False), không xoá dòng lịch sử
        job = self.f.job(status=JobStatus.PENDING_QC1, annotator=self.f.ann1, qc1_reviewer=self.f.qc1)
        self.assertEqual(
            self.qc1.post(
                self.f.url(f"qc1/jobs/{job.id}/reject/"),
                {"errors": [{"category": self.f.category.id, "description": "Lỗi thật"}], "comment": "Lỗi thật"},
                format="json",
            ).status_code,
            200,
        )
        del_used = self.pm.delete(self.f.url(f"error-categories/{self.f.category.id}/"))
        self.assertEqual(del_used.status_code, 204)
        self.f.category.refresh_from_db()
        self.assertFalse(self.f.category.is_active)
        active_only = self.pm.get(self.f.url("error-categories/?active=1")).data
        self.assertNotIn(self.f.category.id, [c["id"] for c in active_only])

    def test_members_shell_job_management_and_alert_emails(self) -> None:
        # 1. Tìm user có sẵn và thêm vào dự án bằng user_id
        candidate = User.objects.create_user("existing_worker", email="worker@example.com", password="pw")
        found = self.pm.get(self.f.url("user-search/?q=existing_worker")).data
        self.assertEqual([u["id"] for u in found], [candidate.id])

        added = self.pm.post(
            self.f.url("members/"),
            {"user": candidate.id, "roles": [Role.ANNOTATOR, Role.QC1]},
            format="json",
        )
        self.assertEqual(added.status_code, 201, added.data)

        # 2. Sửa team 2 bước trên PATCH /members/{id}/ + xem chi tiết nhân sự + nhắc liên kết CVAT
        team_a = Team.objects.create(project=self.f.project, name="Team Alpha")
        team_b = Team.objects.create(project=self.f.project, name="Team Beta")
        self.assertEqual(
            self.pm.patch(self.f.url(f"members/{candidate.id}/"), {"team": team_a.id}, format="json").status_code,
            200,
        )
        # Không chuyển thẳng sang Team Beta khi chưa rời Team Alpha
        self.assertEqual(
            self.pm.patch(self.f.url(f"members/{candidate.id}/"), {"team": team_b.id}, format="json").status_code,
            400,
        )
        self.assertEqual(
            self.pm.patch(self.f.url(f"members/{candidate.id}/"), {"team": None}, format="json").status_code,
            200,
        )
        self.assertEqual(
            self.pm.patch(self.f.url(f"members/{candidate.id}/"), {"team": team_b.id}, format="json").status_code,
            200,
        )
        self.assertEqual(TeamMember.objects.get(user=candidate).team_id, team_b.id)

        mem_detail = self.pm.get(self.f.url(f"members/{candidate.id}/detail/"))
        self.assertEqual(mem_detail.status_code, 200)
        self.assertEqual(len(mem_detail.data["daily"]), 14)

        reminded = self.pm.post(self.f.url(f"members/{candidate.id}/remind-cvat/"), {}, format="json")
        self.assertEqual(reminded.status_code, 200)
        self.assertEqual(reminded.data["sent_to"], "worker@example.com")

        # Gỡ thành viên bằng DELETE /members/{id}/ tự thu hồi job đang giữ
        held_job = self.f.job(status=JobStatus.ANNOTATING, annotator=candidate)
        removed = self.pm.delete(self.f.url(f"members/{candidate.id}/"))
        self.assertEqual(removed.status_code, 200)
        self.assertEqual(removed.data["released_jobs"], 1)
        held_job.refresh_from_db()
        self.assertIsNone(held_job.annotator_id)
        self.assertEqual(held_job.status, JobStatus.PENDING_ANNOTATION)

        # 3. Hàng chờ QC2 chưa có auditor + assign-qc2 + assignee-candidates + pipeline
        qc2_conflict = make_user("dual_conflict", Role.ANNOTATOR, Role.QC1, project=self.f.project)
        # Vô hiệu hoá qc2 mặc định tạm thời để tạo job PENDING_QC2 chưa có auditor trong qc2-queue
        User.objects.filter(pk=self.f.qc2.pk).update(is_active=False)
        unassigned_qc2_job = self.f.job(
            status=JobStatus.PENDING_QC2,
            annotator=qc2_conflict,
            qc1_reviewer=self.f.qc1,
            cvat_job_id=505,
        )
        User.objects.filter(pk=self.f.qc2.pk).update(is_active=True)

        queue_res = self.pm.get(self.f.url("jobs/qc2-queue/")).data
        self.assertIn(unassigned_qc2_job.id, [j["id"] for j in queue_res])

        cands = self.pm.get(self.f.url("jobs/assignee-candidates/")).data
        self.assertTrue(any(c["user"]["id"] == self.f.qc2.id for c in cands["qc2"]))

        assigned_qc2 = self.pm.post(
            self.f.url(f"jobs/{unassigned_qc2_job.id}/assign-qc2/"),
            {"auditor": self.f.qc2.id},
            format="json",
        )
        self.assertEqual(assigned_qc2.status_code, 200, assigned_qc2.data)
        self.assertEqual(assigned_qc2.data["qc2"]["auditor"]["id"], self.f.qc2.id)

        job_queue = self.pm.get(self.f.url("job-queue/")).data
        self.assertIn("pipeline", job_queue)
        listed_jobs = self.pm.get(self.f.url("jobs/?pipeline=qc2_waiting")).data
        self.assertIn(unassigned_qc2_job.id, [j["id"] for j in listed_jobs["results"]])
        job_detail = self.pm.get(self.f.url(f"jobs/{unassigned_qc2_job.id}/")).data
        self.assertIn("steps", job_detail)
        self.assertIn("history", job_detail)
        self.assertIn("participants", job_detail)

        # 4. Alerts & Search
        overdue_batch = Batch.objects.create(
            project=self.f.project,
            dataset=self.f.dataset,
            name="Overdue Batch",
        )
        self.f.job(
            batch=overdue_batch,
            status=JobStatus.ANNOTATING,
            annotator=self.f.ann1,
            deadline=timezone.now() - timedelta(hours=48),
        )

        pm_alerts = self.pm.get(self.f.url("alerts/")).data
        self.assertTrue(any(a["kind"] == "overdue" for a in pm_alerts))
        ann_alerts = self.ann1.get(self.f.url("alerts/")).data
        self.assertIsInstance(ann_alerts, list)

        search_res = self.pm.get(self.f.url("search/?q=505")).data
        self.assertTrue(any(j["id"] == unassigned_qc2_job.id for j in search_res["jobs"]))

    @override_settings(CVAT_URL="https://cvat.example.com")
    def test_workflow_never_pushes_stage_to_cvat_and_me_capabilities(self) -> None:
        CvatAccount.objects.create(user=self.f.pm, cvat_user_id=77, cvat_username="pm_cvat")
        CvatAccount.objects.create(user=self.f.ann1, cvat_user_id=78, cvat_username="ann1_cvat")
        CvatAccount.objects.create(user=self.f.qc1, cvat_user_id=79, cvat_username="qc1_cvat")
        CvatAccount.objects.create(user=self.f.qc2, cvat_user_id=80, cvat_username="qc2_cvat")

        job = self.f.job(
            status=JobStatus.PENDING_ANNOTATION,
            annotator=self.f.ann1,
            qc1_reviewer=self.f.qc1,
            cvat_job_id=999,
            frame_count=10,
        )
        with (
            patch("cvat_integration.client.CvatClient.update_job") as mock_update_job,
            patch("cvat_integration.assignee.schedule_assignee_push"),
            patch("jobs.services.schedule_assignee_push"),
            patch("quality.qc1.schedule_assignee_push"),
            patch("quality.views.audits.schedule_assignee_push"),
            patch("jobs.views.management.schedule_assignee_push"),
            patch("jobs.services._prefetch_submit_cvat_state", return_value=(False, None, None, False)),
            self.captureOnCommitCallbacks(execute=True),
        ):
            self.assertEqual(self.ann1.post(self.f.url(f"my/jobs/{job.id}/start/"), {}, format="json").status_code, 200)
            self.assertEqual(self.ann1.post(self.f.url(f"my/jobs/{job.id}/submit/"), {}, format="json").status_code, 200)
            self.assertEqual(self.qc1.post(self.f.url(f"qc1/jobs/{job.id}/start/"), {}, format="json").status_code, 200)
            self.assertEqual(
                self.qc1.post(
                    self.f.url(f"qc1/jobs/{job.id}/reject/"),
                    {"errors": [{"category": self.f.category.id, "description": "Lỗi kiểm"}], "comment": "Lỗi kiểm"},
                    format="json",
                ).status_code,
                200,
            )
            self.assertEqual(self.ann1.post(self.f.url(f"my/jobs/{job.id}/start/"), {}, format="json").status_code, 200)
            self.assertEqual(self.ann1.post(self.f.url(f"my/jobs/{job.id}/submit/"), {}, format="json").status_code, 200)
            self.assertEqual(self.qc1.post(self.f.url(f"qc1/jobs/{job.id}/pass/"), {}, format="json").status_code, 200)
            sample = AuditSample.objects.get(job=job, result=AuditSample.Result.PENDING)
            self.assertEqual(self.qc2.post(self.f.url(f"audit-samples/{sample.id}/start/"), {}, format="json").status_code, 200)
            self.assertEqual(self.qc2.post(self.f.url(f"audit-samples/{sample.id}/pass/"), {}, format="json").status_code, 200)
            self.assertEqual(self.pm.post(self.f.url("jobs/deliver/"), {"ids": [job.id]}, format="json").status_code, 200)
        mock_update_job.assert_not_called()

        me_patch = self.ann1.patch(
            "/api/auth/me/",
            {"first_name": "Updated"},
            format="json",
        )
        self.assertEqual(me_patch.status_code, 200)
        self.assertNotIn("notify_prefs", me_patch.data)
        proj_caps = me_patch.data["projects"][0]["capabilities"]
        self.assertIn("annotate_jobs", proj_caps)
        self.assertIn("annotate", proj_caps)

    def test_jobs_deliver_enforces_cl12_and_pending_audit_and_assign_checks_issues(self) -> None:
        # 1. audit-samples/{id}/assign/ cũng chặn acceptance_blocking_issues như assign-qc2
        self.f.project.issue_gate_enabled = True
        self.f.project.defect_rate_threshold = Decimal("5.00")
        self.f.project.save(update_fields=["issue_gate_enabled", "defect_rate_threshold"])

        qjob = self.f.job(status=JobStatus.PENDING_QC2, annotator=self.f.ann1, frame_count=10)
        sample = AuditSample.objects.create(
            audit=open_audit_for(qjob, actor=self.f.pm),
            job=qjob,
            frames=[1],
        )
        JobIssue.objects.create(
            project=self.f.project,
            job=qjob,
            cvat_issue_id=77001,
            frame_number=1,
            defect_code="LBL-01",
            severity=Severity.MAJOR,
            status=JobIssue.Status.OPEN,
            authority_status=JobIssue.AuthorityStatus.VALID,
            author=self.f.qc1,
            author_stage=JobIssue.AuthorStage.QC1,
        )
        blocked_assign = self.pm.post(
            self.f.url(f"audit-samples/{sample.id}/assign/"),
            {"auditor": self.f.qc2.id},
            format="json",
        )
        self.assertEqual(blocked_assign.status_code, 400)

        # 2. jobs/deliver/ chặn job còn AuditSample pending
        b_pending = Batch.objects.create(project=self.f.project, dataset=self.f.dataset, name="B-Pending-Audit")
        j_pending = self.f.job(batch=b_pending, status=JobStatus.APPROVED, annotator=self.f.ann1, frame_count=10)
        AuditSample.objects.create(
            audit=open_audit_for(j_pending, actor=self.f.pm),
            job=j_pending,
            frames=[1],
            result=AuditSample.Result.PENDING,
        )
        res_pending = self.pm.post(self.f.url("jobs/deliver/"), {"ids": [j_pending.id]}, format="json")
        self.assertEqual(res_pending.status_code, 400)

        # 3. jobs/deliver/ chặn batch vi phạm cổng CL12
        b_cl12 = Batch.objects.create(project=self.f.project, dataset=self.f.dataset, name="B-CL12-Fail")
        j_cl12 = self.f.job(batch=b_cl12, status=JobStatus.APPROVED, annotator=self.f.ann1, frame_count=10)
        s_cl12 = AuditSample.objects.create(
            audit=open_audit_for(j_cl12, actor=self.f.pm),
            job=j_cl12,
            frames=[1],
            result=AuditSample.Result.PASS,
            checked_object_count=10,
            reviewed_by=self.f.qc2,
            reviewed_at=timezone.now(),
        )
        ReviewError.objects.create(
            job=j_cl12,
            stage=ReviewStage.QC2,
            rework_round=0,
            audit_sample=s_cl12,
            category=self.f.category,
            severity=Severity.MAJOR,
            verdict=ErrorVerdict.FAIL,
            frame_number=1,
            cvat_object_id=101,
            location="frame 1",
            description="Lỗi nặng vượt ngưỡng CL12",
            reported_by=self.f.qc2,
        )
        res_cl12 = self.pm.post(self.f.url("jobs/deliver/"), {"ids": [j_cl12.id]}, format="json")
        self.assertEqual(res_cl12.status_code, 400)
        self.assertIn("CL12", str(res_cl12.data))
