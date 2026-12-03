from django.test import TestCase

from accounts.models import Role
from accounts.testing import ProjectFixture, make_user
from jobs.models import Job, JobStatus

from .models import Audit, AuditSample, ReviewError
from .qc2 import ensure_qc2_sample, pick_frames


def _sample(job, **kwargs) -> AuditSample:
    """ensure_qc2_sample cho job đang Chờ QC2 — test yêu cầu có lượt QC2."""
    sample = ensure_qc2_sample(job, **kwargs)
    assert sample is not None
    return sample


class FrameSamplingTests(TestCase):
    """QC2 kiểm MỌI job qua QC1, mỗi job sampling_rate % số frame (làm tròn lên, ít nhất 1)."""

    def setUp(self):
        self.f = ProjectFixture()
        self.f.project.sampling_rate = 20
        self.f.project.save()

    def test_frame_count_rounds_up_with_minimum_one(self):
        job = self.f.job(frame_count=10, cvat_start_frame=100)
        frames = pick_frames(job, 20)
        self.assertEqual(len(frames), 2)
        self.assertTrue(all(100 <= f < 110 for f in frames))  # đánh số theo task, như trên CVAT
        self.assertEqual(len(pick_frames(self.f.job(frame_count=11), 20)), 3)
        self.assertEqual(len(pick_frames(self.f.job(frame_count=1), 20)), 1)

    def test_same_job_and_round_gives_same_frames(self):
        job = self.f.job(frame_count=50)
        self.assertEqual(pick_frames(job, 20), pick_frames(job, 20))

    def test_every_pending_qc2_job_gets_one_open_sample_in_task_audit(self):
        jobs = [self.f.job(frame_count=10) for _ in range(3)]
        for job in jobs:
            ensure_qc2_sample(job)
            ensure_qc2_sample(job)  # gọi lại không tạo trùng
        self.assertEqual(AuditSample.objects.count(), 3)
        self.assertEqual(Audit.objects.filter(batch=self.f.batch).count(), 1)
        first = AuditSample.objects.first()
        assert first is not None
        self.assertEqual(first.auditor, self.f.qc2)  # tự giao QC2 chuyên trách

    def test_jobs_not_waiting_for_qc2_get_no_sample(self):
        self.assertIsNone(ensure_qc2_sample(self.f.job(status=JobStatus.PENDING_QC1)))

    def test_auto_assign_respects_four_eyes(self):
        job = self.f.job(annotator=self.f.qc2, frame_count=5)
        self.assertIsNone(_sample(job).auditor)  # QC2 duy nhất đã annotate → để trống cho PM phân


class Qc2ReviewTests(TestCase):
    def setUp(self):
        self.f = ProjectFixture()
        self.pm = self.f.client(self.f.pm)
        self.qc2 = self.f.client(self.f.qc2)
        self.job = self.f.job(frame_count=10)
        self.sample = _sample(self.job)

    def test_only_pm_creates_audits(self):
        body = {"scope": "task", "tasks": [self.f.batch.id], "rate": 30, "auditor": self.f.qc2.id}
        self.assertEqual(self.qc2.post(self.f.url("audits/"), body, format="json").status_code, 403)
        listed = self.pm.get(self.f.url("audits/")).data
        self.assertEqual((len(listed), listed[0]["sample_count"]), (1, 1))

    def test_task_audit_assigns_waiting_and_future_qc2_jobs(self):
        """Audit phạm vi Task: job đang Chờ QC2 và job vào Chờ QC2 về sau đều tự giao cho QC2 đã chọn."""
        from cvat_integration.workflow import apply_cvat_job

        other = self.f.job(frame_count=10, status=JobStatus.PENDING_QC1, cvat_job_id=901)
        body = {"scope": "task", "tasks": [self.f.batch.id], "rate": 30, "auditor": self.f.qc2.id}
        response = self.pm.post(self.f.url("audits/"), body, format="json")
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual((response.data[0]["scope"], response.data[0]["sampling_rate"]), ("task", 30))
        apply_cvat_job(other, {"id": 901, "stage": "acceptance", "state": "new", "start_frame": 0, "stop_frame": 9})
        other.save()
        sample = other.audit_samples.get()
        self.assertEqual((sample.auditor, len(sample.frames)), (self.f.qc2, 3))

    def test_audit_closes_with_verdict_when_all_samples_judged(self):
        self.qc2.post(self.f.url(f"audit-samples/{self.sample.id}/pass/"), {}, format="json")
        audit = self.pm.get(self.f.url("audits/")).data[0]
        self.assertEqual((audit["status"], audit["conclusion"]["verdict"]), ("completed", "pass"))

    def test_qc2_passes_job(self):
        listed = self.qc2.get(self.f.url("audit-samples/?result=pending")).data
        self.assertEqual([s["id"] for s in listed], [self.sample.id])
        self.assertEqual(len(listed[0]["frames"]), 5)  # fixture: sampling_rate 50% của 10 frame
        response = self.qc2.post(self.f.url(f"audit-samples/{self.sample.id}/pass/"), {}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        self.job.refresh_from_db()
        self.assertEqual(self.job.status, JobStatus.APPROVED)

    def test_reject_sends_job_to_rework_and_next_round_gets_new_sample(self):
        body = {"errors": [{"category": self.f.category.id, "location": "frame 3"}], "comment": "x"}
        response = self.qc2.post(self.f.url(f"audit-samples/{self.sample.id}/reject/"), body, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        job = Job.objects.get(pk=self.job.pk)
        self.assertEqual((job.status, job.rework_round), (JobStatus.REWORK, 1))
        self.assertEqual(ReviewError.objects.filter(job=job, stage="qc2").count(), 1)
        # Sửa xong, qua QC1 lại → vào Chờ QC2 → lượt QC2 mới
        job.status = JobStatus.PENDING_QC2
        job.save()
        second = _sample(job)
        self.assertNotEqual(second.pk, self.sample.pk)
        self.assertEqual(second.rework_round, 1)

    def test_reject_without_errors_is_refused(self):
        response = self.qc2.post(self.f.url(f"audit-samples/{self.sample.id}/reject/"), {"errors": []}, format="json")
        self.assertEqual(response.status_code, 400)

    def test_exceeding_max_rework_rounds_escalates(self):
        Job.objects.filter(pk=self.job.pk).update(rework_round=2)
        body = {"errors": [{"category": self.f.category.id}]}
        self.qc2.post(self.f.url(f"audit-samples/{self.sample.id}/reject/"), body, format="json")
        self.assertTrue(Job.objects.get(pk=self.job.pk).is_escalated)

    def test_four_eyes_blocks_auditing_own_annotation(self):
        Job.objects.filter(pk=self.job.pk).update(annotator=self.f.pm)
        response = self.pm.post(self.f.url(f"audit-samples/{self.sample.id}/pass/"), {}, format="json")
        self.assertEqual(response.status_code, 403)

    def test_qc2_cannot_review_sample_assigned_to_someone_else(self):
        other = make_user("qc2_other", Role.QC2, project=self.f.project)
        AuditSample.objects.filter(pk=self.sample.pk).update(auditor=other)
        response = self.qc2.post(self.f.url(f"audit-samples/{self.sample.id}/pass/"), {}, format="json")
        self.assertIn(response.status_code, (403, 404))

    def test_qc2_only_can_read_error_categories_but_not_edit(self):
        self.assertEqual(self.qc2.get(self.f.url("error-categories/")).status_code, 200)
        response = self.qc2.post(self.f.url("error-categories/"), {"name": "X"}, format="json")
        self.assertEqual(response.status_code, 403)


class DeletionRulesTests(TestCase):
    """Loại lỗi đang được dùng không xoá riêng được, nhưng xoá cả organization thì được."""

    def setUp(self):
        self.f = ProjectFixture()
        job = self.f.job()
        ReviewError.objects.create(job=job, stage="qc2", rework_round=0, category=self.f.category, severity="minor")

    def test_category_in_use_cannot_be_deleted(self):
        from django.db.models import RestrictedError

        with self.assertRaises(RestrictedError):
            self.f.category.delete()

    def test_project_with_review_errors_can_be_deleted(self):
        self.f.project.delete()
        self.assertFalse(ReviewError.objects.exists())


class Qc2ScreensTests(TestCase):
    """Mọi tài khoản QC2 có Tổng quan (số liệu của mình). Quy tắc QC2 (tỉ lệ frame) chỉ PM xem."""

    def setUp(self):
        self.f = ProjectFixture()
        self.jobs = [self.f.job(frame_count=10) for _ in range(3)]
        self.samples = [_sample(job) for job in self.jobs]
        self.pm = self.f.client(self.f.pm)
        self.qc2 = self.f.client(self.f.qc2)

    def test_qc2_only_sees_own_dashboard_but_no_strategy(self):
        summary = self.qc2.get(self.f.url("qc2-summary/"))
        self.assertEqual(summary.status_code, 200)
        self.assertEqual(summary.data["scope"], "mine")
        self.assertEqual(self.qc2.get(self.f.url("audit-strategy/")).status_code, 403)

    def test_pm_strategy_with_history_and_stats(self):
        self.pm.patch(self.f.url("settings/"), {"sampling_rate": 30}, format="json")
        data = self.pm.get(self.f.url("audit-strategy/")).data
        self.assertTrue(data["can_edit"])
        self.assertEqual(data["sampling_rate"], 30)
        self.assertEqual(data["history"][0]["after"], {"sampling_rate": 30})
        self.assertEqual(data["stats"]["pending"], 3)

    def test_pm_summary_has_kpi_comparison_and_trend(self):
        self.qc2.post(self.f.url(f"audit-samples/{self.samples[0].id}/pass/"), {}, format="json")
        data = self.pm.get(self.f.url("qc2-summary/?period=week")).data
        self.assertEqual(data["kpi"]["current"]["passed"], 1)
        self.assertEqual(data["kpi"]["previous"]["audited"], 0)
        self.assertEqual(len(data["trend"]), 7)
        self.assertEqual(data["trend"][-1]["audited"], 1)
        self.assertEqual(data["audit_speed"]["status"], "pending_definition")


class Qc2WorkScreenTests(TestCase):
    """Trang chấm audit của QC2: đánh dấu frame mẫu, trả về cho QC1 kiểm lại, dashboard QC2."""

    def setUp(self):
        self.f = ProjectFixture()
        self.qc2 = self.f.client(self.f.qc2)
        self.job = self.f.job(frame_count=10)
        self.sample = _sample(self.job, auditor=self.f.qc2)

    def test_mark_frames_ok_clear_and_error_immediately_rejects_entire_job_to_anno(self):
        frame = self.sample.frames[0]
        url = self.f.url(f"audit-samples/{self.sample.id}/mark/")
        self.assertEqual(self.qc2.post(url, {"frame": 99999, "state": "ok"}, format="json").status_code, 400)
        ok_marks = self.qc2.post(url, {"frame": frame, "state": "ok"}, format="json").data["frame_marks"]
        self.assertEqual(ok_marks[str(frame)]["state"], "ok")
        cleared = self.qc2.post(url, {"frame": frame, "state": "none"}, format="json").data["frame_marks"]
        self.assertEqual(cleared, {})

        # Thiếu danh mục lỗi -> 400
        self.assertEqual(self.qc2.post(url, {"frame": frame, "state": "error"}, format="json").status_code, 400)

        # Có lỗi ở bất kỳ frame mẫu nào -> coi như reject cả job và trả thẳng về cho Annotator (REWORK)
        body = {"frame": frame, "state": "error", "category": self.f.category.id, "note": "cuboid dài"}
        res = self.qc2.post(url, body, format="json")
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(res.data["result"], "reject")
        self.assertEqual(res.data["frame_marks"][str(frame)]["category_name"], self.f.category.name)
        self.job.refresh_from_db()
        self.assertEqual((self.job.status, self.job.rework_round), (JobStatus.REWORK, 1))

    def test_qc2_reject_always_returns_to_anno_and_blocks_to_qc1(self):
        from django.utils import timezone

        from jobs.models import CvatIssue

        CvatIssue.objects.create(
            job=self.job,
            cvat_issue_id=701,
            frame=3,
            owner=self.f.qc2,
            message="Cuboid lệch hướng",
            created_at=timezone.now(),
        )
        # Quy tắc bất biến: không trả về QC1 sửa hộ ("to": "qc1" bị chặn 400)
        bad_qc1_return = self.qc2.post(
            self.f.url(f"audit-samples/{self.sample.id}/reject/"),
            {
                "errors": [{"category": self.f.category.id, "location": "#3", "description": "x"}],
                "comment": "QC1 xem lại",
                "to": "qc1",
            },
            format="json",
        )
        self.assertEqual(bad_qc1_return.status_code, 400)

        # Trả về thẳng cho Annotator sửa (REWORK)
        body = {
            "errors": [{"category": self.f.category.id, "location": "#3", "description": "x"}],
            "comment": "Anno chỉnh lại hướng hộp",
        }
        response = self.qc2.post(self.f.url(f"audit-samples/{self.sample.id}/reject/"), body, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        job = Job.objects.get(pk=self.job.pk)
        self.assertEqual((job.status, job.rework_round), (JobStatus.REWORK, 1))
        steps = self.f.client(self.f.pm).get(self.f.url(f"jobs/{job.id}/")).data["steps"]
        self.assertIn("QC2 trả về", [s["label"] for s in steps])
        anno_detail = self.f.client(self.f.ann1).get(self.f.url(f"my/jobs/{job.id}/")).data
        self.assertEqual(anno_detail["bucket"], "fix")
        self.assertEqual(anno_detail["last_return"]["stage"], "QC2")
        self.assertEqual([i["id"] for i in anno_detail["last_return"]["issues"]], [701])

    def test_audit_samples_include_job_qc_issues_prefetched(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        from django.utils import timezone

        from jobs.models import CvatIssue

        now = timezone.now()
        CvatIssue.objects.create(
            job=self.job, cvat_issue_id=801, frame=5, owner=None, message="Thiếu cuboid", created_at=now
        )
        CvatIssue.objects.create(
            job=self.job,
            cvat_issue_id=802,
            frame=1,
            owner=self.f.qc1,
            message="Đã sửa",
            resolved=True,
            created_at=now,
        )
        CvatIssue.objects.create(
            job=self.job, cvat_issue_id=803, frame=2, owner=self.f.ann1, message="Anno tự ghi", created_at=now
        )
        CvatIssue.objects.create(
            job=self.job, cvat_issue_id=804, frame=4, message="[AUTO-QC]", is_auto_qc=True, created_at=now
        )
        url = self.f.url(f"audit-samples/?audit={self.sample.audit_id}")
        with CaptureQueriesContext(connection) as first_ctx:
            first = self.qc2.get(url)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(
            [(i["id"], i["frame"], i["resolved"]) for i in first.data[0]["job"]["issues"]],
            [(801, 5, False), (802, 1, True)],
        )
        # Thêm 2 job mẫu nữa có issue → số query phải giữ nguyên (không N+1).
        for idx in range(2):
            extra_job = self.f.job(frame_count=10)
            ensure_qc2_sample(extra_job, auditor=self.f.qc2, actor=self.f.pm, audit=self.sample.audit)
            CvatIssue.objects.create(
                job=extra_job, cvat_issue_id=810 + idx, frame=idx, owner=self.f.qc1, message="Lỗi", created_at=now
            )
        with CaptureQueriesContext(connection) as second_ctx:
            second = self.qc2.get(url)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(len(second.data), 3)
        self.assertEqual(len(second_ctx), len(first_ctx))

    def test_dashboard_counts_frames_and_today(self):
        self.qc2.post(
            self.f.url(f"audit-samples/{self.sample.id}/mark/"),
            {"frame": self.sample.frames[0], "state": "ok"},
            format="json",
        )
        data = self.qc2.get(self.f.url("qc2/dashboard/")).data
        self.assertEqual((data["current"]["total"], data["current"]["viewed"]), (len(self.sample.frames), 1))
        self.assertEqual(data["open_audits"]["total"], 1)
        self.assertEqual([j["id"] for j in data["jobs"]], [self.job.id])
        self.qc2.post(self.f.url(f"audit-samples/{self.sample.id}/pass/"), {}, format="json")
        self.assertEqual(self.qc2.get(self.f.url("qc2/dashboard/")).data["kpi_today"]["value"], 1)


class QualityErrorCategoryOracleTests(TestCase):
    """Không phân biệt được ID ErrorCategory không tồn tại với ID thuộc organization khác (400 đồng nhất)."""

    def setUp(self):
        self.f = ProjectFixture("QOracle")
        self.other = ProjectFixture("QOracleOther")
        self.qc1 = self.f.client(self.f.qc1)
        self.qc2 = self.f.client(self.f.qc2)

    def test_qc2_reject_category_oracle_equivalence(self):
        job = self.f.job(status=JobStatus.PENDING_QC2, frame_count=10)
        sample = _sample(job, auditor=self.f.qc2)
        r_missing = self.qc2.post(
            self.f.url(f"audit-samples/{sample.id}/reject/"),
            {"errors": [{"category": 999999, "description": "x"}]},
            format="json",
        )
        r_foreign = self.qc2.post(
            self.f.url(f"audit-samples/{sample.id}/reject/"),
            {"errors": [{"category": self.other.category.id, "description": "x"}]},
            format="json",
        )
        self.assertEqual(r_missing.status_code, 400)
        self.assertEqual(r_foreign.status_code, 400)
        self.assertEqual(r_missing.data, r_foreign.data)

    def test_qc1_return_category_oracle_equivalence(self):
        job = self.f.job(status=JobStatus.PENDING_QC1, frame_count=10)
        r_missing = self.qc1.post(
            self.f.url(f"qc1/jobs/{job.id}/return/"),
            {"category": 999999, "description": "x"},
            format="json",
        )
        r_foreign = self.qc1.post(
            self.f.url(f"qc1/jobs/{job.id}/return/"),
            {"category": self.other.category.id, "description": "x"},
            format="json",
        )
        self.assertEqual(r_missing.status_code, 400)
        self.assertEqual(r_foreign.status_code, 400)
        self.assertEqual(r_missing.data, r_foreign.data)
