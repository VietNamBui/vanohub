"""Kiểm thử tích hợp cho luồng thẳng Anno → QC1 → QC2 → PM, bộ lấy mẫu frame QC2, bảo vệ KPI và các API vận hành."""

from __future__ import annotations

from datetime import timedelta
from io import StringIO
from unittest.mock import MagicMock, patch

from django.core import mail
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from accounts.models import Role, User
from accounts.testing import ProjectFixture, make_user
from cvat_integration.models import CvatAccount
from cvat_integration.sync.objects import _apply_object_count
from cvat_integration.workflow import lock_overdue_jobs, sync_if_stale
from jobs.models import AnnotationSubmission, Job, JobStatus, ObjectCountLog
from jobs.submissions import credited_by_user, credited_daily_for_user, credited_objects
from projects.models import Batch, DataStatus, Delivery
from quality.models import Audit, AuditSample, ErrorCategory
from quality.qc2 import SAMPLERS, pick_frames, register_frame_sampler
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

        # 2. QC1: xem hàng đợi (bucket + counts), trả về bằng endpoint rút gọn /return/
        qc1_list = self.qc1.get(self.f.url("qc1/jobs/"))
        self.assertEqual(qc1_list.status_code, 200)
        self.assertEqual(qc1_list.data["counts"]["waiting"], 1)
        self.assertEqual(qc1_list.data["results"][0]["bucket"], "waiting")

        returned = self.qc1.post(
            self.f.url(f"qc1/jobs/{job.id}/return/"),
            {"category": self.f.category.id, "location": "frame 4", "description": "Thiếu nhãn xe tải"},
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

        # Cấu hình project sang stratified + xem audit-strategy
        cfg = self.pm.patch(
            self.f.url("settings/"),
            {"sampling_rate": 30, "sampling_method": "stratified", "stratify_by": "annotator"},
            format="json",
        )
        self.assertEqual(cfg.status_code, 200, cfg.data)
        strat_view = self.pm.get(self.f.url("audit-strategy/")).data
        self.assertEqual(strat_view["sampling_method"], "stratified")
        self.assertEqual(strat_view["stratify_by"], "annotator")

        # Tạo audit phạm vi Job, chấm Reject → tự đóng (scope='job'), sau đó raise-rate và reopen
        created = self.pm.post(
            self.f.url("audits/"),
            {"scope": "job", "jobs": [job.id], "rate": 40, "auditor": self.f.qc2.id},
            format="json",
        )
        self.assertEqual(created.status_code, 201, created.data)
        audit_id = created.data[0]["id"]
        self.assertEqual(created.data[0]["method"], "stratified")

        detail = self.pm.get(self.f.url(f"audits/{audit_id}/")).data
        self.assertEqual(len(detail["samples"]), 1)
        sample_id = detail["samples"][0]["id"]

        rej = self.qc2.post(
            self.f.url(f"audit-samples/{sample_id}/reject/"),
            {"errors": [{"category": self.f.category.id, "frame_number": detail["samples"][0]["frames"][0]}]},
            format="json",
        )
        self.assertEqual(rej.status_code, 200)
        audit_obj = Audit.objects.get(pk=audit_id)
        self.assertEqual(audit_obj.status, Audit.Status.COMPLETED)

        raised = self.pm.post(self.f.url(f"audits/{audit_id}/raise-rate/"), {}, format="json")
        self.assertEqual(raised.status_code, 200)
        self.assertEqual((raised.data["sampling_rate"], raised.data["status"]), (50, Audit.Status.IN_PROGRESS))

        Audit.objects.filter(pk=audit_id).update(status=Audit.Status.COMPLETED)
        reopened = self.pm.post(self.f.url(f"audits/{audit_id}/reopen/"), {}, format="json")
        self.assertEqual(reopened.status_code, 200)
        self.assertEqual(reopened.data["status"], Audit.Status.IN_PROGRESS)

        # Tạo audit phạm vi Task
        task_audit = self.pm.post(
            self.f.url("audits/"),
            {"scope": "task", "tasks": [self.f.batch.id], "rate": 60, "auditor": self.f.qc2.id},
            format="json",
        )
        self.assertEqual(task_audit.status_code, 201, task_audit.data)
        self.assertEqual(task_audit.data[0]["sampling_rate"], 60)

    def test_error_category_destroy_deletes_unused_and_deactivates_referenced(self) -> None:
        unused = ErrorCategory.objects.create(project=self.f.project, name="Lỗi thử nghiệm", weight=3, auto_return=True)
        del_unused = self.pm.delete(self.f.url(f"error-categories/{unused.id}/"))
        self.assertEqual(del_unused.status_code, 204)
        self.assertFalse(ErrorCategory.objects.filter(pk=unused.id).exists())

        # self.f.category được gắn lỗi → chỉ ẩn (is_active=False), không xoá dòng lịch sử
        job = self.f.job(status=JobStatus.PENDING_QC1, annotator=self.f.ann1, qc1_reviewer=self.f.qc1)
        self.assertEqual(
            self.qc1.post(
                self.f.url(f"qc1/jobs/{job.id}/return/"),
                {"category": self.f.category.id, "description": "Lỗi thật"},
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

        # 4. Alerts, Search, lock_overdue_jobs & send_alert_emails
        overdue_batch = Batch.objects.create(
            project=self.f.project,
            dataset=self.f.dataset,
            name="Overdue Batch",
            auto_lock_overdue=True,
        )
        overdue_job = self.f.job(
            batch=overdue_batch,
            status=JobStatus.ANNOTATING,
            annotator=self.f.ann1,
            deadline=timezone.now() - timedelta(hours=48),
        )
        locked_ids = lock_overdue_jobs(self.f.project, actor=self.f.pm)
        self.assertEqual(locked_ids, [overdue_job.id])
        overdue_job.refresh_from_db()
        self.assertTrue(overdue_job.is_locked)

        pm_alerts = self.pm.get(self.f.url("alerts/")).data
        self.assertTrue(any(a["kind"] == "overdue" for a in pm_alerts))
        ann_alerts = self.ann1.get(self.f.url("alerts/")).data
        self.assertIsInstance(ann_alerts, list)

        search_res = self.pm.get(self.f.url("search/?q=505")).data
        self.assertTrue(any(j["id"] == unassigned_qc2_job.id for j in search_res["jobs"]))

        User.objects.filter(pk=self.f.pm.pk).update(email="pm@example.com")
        self.f.project.notification_prefs = {"overdue": {"app": True, "email": True}}
        self.f.project.save(update_fields=["notification_prefs"])
        mail.outbox.clear()
        out = StringIO()
        call_command("send_alert_emails", stdout=out)
        self.assertEqual(len(mail.outbox), 1)
        # Chạy lần hai không gửi trùng cùng key
        call_command("send_alert_emails", stdout=StringIO())
        self.assertEqual(len(mail.outbox), 1)

    @override_settings(CVAT_URL="https://cvat.example.com", CVAT_AUTO_SYNC_ON_READ=True)
    def test_create_cvat_organization_and_workflow_stage_helpers(self) -> None:
        CvatAccount.objects.create(user=self.f.pm, cvat_user_id=77, cvat_username="pm_cvat")
        CvatAccount.objects.create(user=self.f.ann1, cvat_user_id=78, cvat_username="ann1_cvat")
        CvatAccount.objects.create(user=self.f.qc1, cvat_user_id=79, cvat_username="qc1_cvat")
        CvatAccount.objects.create(user=self.f.qc2, cvat_user_id=80, cvat_username="qc2_cvat")
        fake_client = MagicMock()
        fake_client.__enter__.return_value = fake_client
        fake_client.list_organizations.return_value = []
        fake_client.create_organization.return_value = {"id": 888, "slug": "org-888", "name": "Org 888"}
        fake_client.get_user.return_value = {"id": 77, "username": "pm_cvat", "email": "pm@cvat.local"}

        with patch("cvat_integration.views.CvatClient", return_value=fake_client):
            res = self.pm.post(
                "/api/cvat/organizations/",
                {"name": "Org 888", "description": "Mô tả", "data_type": "Bounding Box 2D"},
                format="json",
            )
        self.assertEqual(res.status_code, 201, res.data)
        self.assertEqual(res.data["slug"], "org-888")
        fake_client.invite_org_maintainer.assert_called_once_with("org-888", "pm@cvat.local")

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
                    self.f.url(f"qc1/jobs/{job.id}/return/"),
                    {"category": self.f.category.id, "description": "Lỗi kiểm"},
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

        self.f.project.cvat_org_id = 889
        self.f.project.cvat_org_slug = "org-889"
        self.f.project.save(update_fields=["cvat_org_id", "cvat_org_slug"])
        with patch("cvat_integration.sync.sync_organization", return_value={"jobs_updated": 0}) as mock_sync:
            sync_if_stale(self.f.project, self.f.pm)
        mock_sync.assert_called_once()

        # Hồ sơ cá nhân PATCH /api/auth/me/ hỗ trợ notify_prefs
        me_patch = self.ann1.patch(
            "/api/auth/me/",
            {"notify_prefs": {"progress": True, "email_digest": False, "ignored": True}},
            format="json",
        )
        self.assertEqual(me_patch.status_code, 200)
        self.assertEqual(me_patch.data["notify_prefs"], {"progress": True, "email_digest": False})
        proj_caps = me_patch.data["projects"][0]["capabilities"]
        self.assertIn("annotate_jobs", proj_caps)
        self.assertIn("annotate", proj_caps)
