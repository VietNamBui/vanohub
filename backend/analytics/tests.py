from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from accounts.models import Role
from accounts.testing import ProjectFixture, make_user
from jobs.models import DailyOutputRecord, FirstQc1Result, Job, JobStatus, ReworkScope, record_daily_output
from projects.models import ActivityLog, Batch, Dataset, DataStatus, Delivery
from quality.models import AuditSample, ErrorCategory, ErrorVerdict, JobIssue, ReviewError, ReviewStage, Severity
from quality.qc2 import ensure_qc2_sample
from teams.models import Team, TeamMember


class AnnotatorAndQc1AnalyticsTests(TestCase):
    def setUp(self) -> None:
        self.f = ProjectFixture()
        self.ann1 = self.f.client(self.f.ann1)
        self.qc1 = self.f.client(self.f.qc1)
        self.pm = self.f.client(self.f.pm)

    def test_annotator_dashboard_stats_and_permissions(self) -> None:
        self.assertEqual(self.qc1.get(self.f.url("annotator/dashboard/")).status_code, 403)

        j1 = self.f.job(status=JobStatus.PENDING_ANNOTATION, annotator=self.f.ann1)
        j2 = self.f.job(status=JobStatus.APPROVED, annotator=self.f.ann1, object_count=30)
        self.f.job(status=JobStatus.PENDING_ANNOTATION, annotator=self.f.ann2)

        self.ann1.post(self.f.url(f"annotator/jobs/{j1.id}/start/"), {}, format="json")
        self.ann1.post(self.f.url(f"annotator/jobs/{j1.id}/submit/"), {}, format="json")
        ReviewError.objects.create(job=j2, stage=ReviewStage.QC1, rework_round=0, category=self.f.category, severity="minor")

        res = self.ann1.get(self.f.url("annotator/dashboard/?period=week"))
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(res.data["counts"]["total"], 2)
        self.assertEqual(res.data["counts"]["waiting_review"], 1)
        self.assertEqual(res.data["counts"]["done"], 1)
        self.assertEqual(res.data["objects_done"], 30)
        self.assertEqual(res.data["submitted_in_period"]["value"], 1)
        self.assertEqual(res.data["errors_by_category"][0]["count"], 1)
        self.assertIn("meta", res.data)
        self.assertIn("kpi_summary", res.data)
        self.assertIn("next_jobs", res.data)
        self.assertEqual(len(res.data["daily_results"]), 7)
        self.assertIn("recent_requests", res.data)

    def test_annotator_dashboard_daily_actual_does_not_mix_lifetime_done(self) -> None:
        self.f.job(status=JobStatus.APPROVED, annotator=self.f.ann1, object_count=500)
        res = self.ann1.get(self.f.url("annotator/dashboard/?period=week"))
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(res.data["kpi_summary"]["actual_objects"], 0)

    def test_annotator_personal_analytics_p2_and_private_ranking(self) -> None:
        self.assertEqual(self.qc1.get(self.f.url("annotator/analytics/")).status_code, 403)

        j1 = self.f.job(status=JobStatus.PENDING_ANNOTATION, annotator=self.f.ann1, object_count=600)
        j2 = self.f.job(status=JobStatus.PENDING_ANNOTATION, annotator=self.f.ann2, object_count=1000)
        self.ann1.post(self.f.url(f"annotator/jobs/{j1.id}/start/"), {}, format="json")
        self.ann1.post(self.f.url(f"annotator/jobs/{j1.id}/submit/"), {"object_count": 600}, format="json")
        ann2 = self.f.client(self.f.ann2)
        ann2.post(self.f.url(f"annotator/jobs/{j2.id}/start/"), {}, format="json")
        ann2.post(self.f.url(f"annotator/jobs/{j2.id}/submit/"), {"object_count": 1000}, format="json")

        res = self.ann1.get(self.f.url("annotator/analytics/?range=7d"))
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(res.data["avg_productivity"]["total_objects"], 600)
        self.assertEqual(res.data["ranking"]["rank"], 2)
        self.assertEqual(res.data["ranking"]["total_annotators"], 2)
        self.assertNotIn("leaderboard", res.data["ranking"])
        self.assertEqual(len(res.data["daily_productivity"]), 7)
        self.assertEqual(len(res.data["weekly_forecast_series"]), 7)

    def test_qc1_summary_metrics_trend_escape_errors_and_on_time(self) -> None:
        self.assertEqual(self.ann1.get(self.f.url("qc1-summary/")).status_code, 403)

        now = timezone.now()
        j_pass = self.f.job(status=JobStatus.PENDING_QC1, annotator=self.f.ann1, deadline=now + timedelta(hours=2))
        j_rej = self.f.job(status=JobStatus.PENDING_QC1, annotator=self.f.ann2, deadline=now - timedelta(hours=1))

        self.qc1.post(self.f.url(f"qc1/jobs/{j_pass.id}/pass/"), {}, format="json")
        self.qc1.post(
            self.f.url(f"qc1/jobs/{j_rej.id}/reject/"),
            {"errors": [{"category": self.f.category.id, "description": "thieu"}]},
            format="json",
        )
        # QC2 bắt được 1 lỗi FAIL, 1 lỗi EDGE và 1 lỗi đã huỷ (chỉ FAIL chưa huỷ tính là escape)
        fail_err = ReviewError.objects.create(
            job=j_pass,
            stage=ReviewStage.QC2,
            rework_round=0,
            category=self.f.category,
            severity=Severity.MAJOR,
            verdict=ErrorVerdict.FAIL,
            frame_number=14,
            cvat_object_id=88,
            location="Làn trái",
            description="Lệch hướng cuboid",
            reported_by=self.f.qc2,
        )
        ReviewError.objects.create(
            job=j_pass,
            stage=ReviewStage.QC2,
            rework_round=0,
            category=self.f.category,
            severity=Severity.MINOR,
            verdict=ErrorVerdict.EDGE,
        )
        ReviewError.objects.create(
            job=j_pass,
            stage=ReviewStage.QC2,
            rework_round=0,
            category=self.f.category,
            severity=Severity.CRITICAL,
            verdict=ErrorVerdict.FAIL,
            is_voided=True,
        )

        res = self.qc1.get(self.f.url("qc1-summary/?period=week"))
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(res.data["scope"], "mine")
        self.assertEqual(res.data["stats"]["passed"], 1)
        self.assertEqual(res.data["stats"]["rejected"], 1)
        self.assertEqual(res.data["stats"]["reviewed_today"], 2)
        self.assertEqual(res.data["pass_rate"], 50.0)
        self.assertEqual(res.data["on_time_pct"], 50.0)
        self.assertEqual(res.data["on_time_count"], 1)
        self.assertEqual(res.data["on_time_total"], 2)
        self.assertEqual(res.data["kpi"]["current"]["reviewed"], 2)
        self.assertEqual(res.data["kpi"]["current"]["errors"], 1)
        self.assertEqual(res.data["qc2_escape_errors"], 1)
        self.assertEqual(res.data["escaped_jobs"], 1)
        self.assertEqual(len(res.data["escape_errors"]), 1)
        self.assertEqual(res.data["escape_errors"][0]["id"], fail_err.id)
        self.assertEqual(res.data["escape_errors"][0]["job_id"], j_pass.id)
        self.assertEqual(res.data["escape_errors"][0]["frame_number"], 14)
        self.assertEqual(res.data["escape_errors"][0]["cvat_object_id"], 88)
        self.assertEqual(res.data["escape_errors"][0]["reported_by"]["id"], self.f.qc2.id)
        self.assertEqual(len(res.data["trend"]), 7)
        self.assertEqual(res.data["trend"][-1]["reviewed"], 2)

        pm_res = self.pm.get(self.f.url("qc1-summary/?period=week"))
        self.assertEqual(pm_res.status_code, 200, pm_res.data)
        self.assertEqual(pm_res.data["scope"], "project")
        self.assertEqual(pm_res.data["stats"]["passed"], 1)


class FormulaAndDailyOutputTests(TestCase):
    """Kiểm thử các công thức chốt Stage 2 + Hybrid QC2 theo frame."""

    def setUp(self) -> None:
        self.f = ProjectFixture()
        self.f.project.kpi_annotation_target = 100
        self.f.project.kpi_qc1_target = 5
        self.f.project.kpi_qc2_target = 2
        self.f.project.save(update_fields=["kpi_annotation_target", "kpi_qc1_target", "kpi_qc2_target"])
        self.pm = self.f.client(self.f.pm)
        self.ann1 = self.f.client(self.f.ann1)
        self.ann2 = self.f.client(self.f.ann2)
        self.qc1 = self.f.client(self.f.qc1)
        self.qc2 = self.f.client(self.f.qc2)

    def test_daily_output_separates_submit_vs_cvat_sync_and_partial_rework(self) -> None:
        job = self.f.job(status=JobStatus.ANNOTATING, annotator=self.f.ann1, object_count=80, last_counted_objects=80)
        record_daily_output(
            job=job,
            user=self.f.ann1,
            object_count=80,
            is_rework=False,
            rework_round=0,
            source=DailyOutputRecord.Source.CVAT_SYNC,
        )

        # 1. Trước khi nộp: 80 cuboid từ CVAT_SYNC được tách rõ vào unsubmitted_cvat_objects
        d1 = self.ann1.get(self.f.url("annotator/dashboard/")).data
        self.assertEqual(d1["kpi_summary"]["actual_objects"], 80)
        self.assertEqual(d1["kpi_summary"]["today_submitted_objects"], 0)
        self.assertEqual(d1["kpi_summary"]["today_unsubmitted_cvat_objects"], 80)
        self.assertEqual(d1["kpi_summary"]["shortfall"], 20)
        self.assertEqual(d1["kpi_summary"]["surplus"], 0)
        self.assertEqual(d1["daily_results"][-1]["first_pass_objects"], 80)
        self.assertEqual(d1["daily_results"][-1]["unsubmitted_cvat_objects"], 80)

        # 2. Nộp bài với 120 cuboid → cộng delta +40 (SUBMIT), tổng 120, surplus=20
        self.assertEqual(
            self.ann1.post(self.f.url(f"annotator/jobs/{job.id}/submit/"), {"object_count": 120}, format="json").status_code,
            200,
        )
        d2 = self.ann1.get(self.f.url("annotator/dashboard/")).data
        self.assertEqual(d2["kpi_summary"]["actual_objects"], 120)
        self.assertEqual(d2["kpi_summary"]["today_submitted_objects"], 40)
        self.assertEqual(d2["kpi_summary"]["today_unsubmitted_cvat_objects"], 80)
        self.assertEqual(d2["kpi_summary"]["achievement_pct"], 120.0)
        self.assertEqual(d2["kpi_summary"]["surplus"], 20)

        # 3. Sau khi QC1 Pass → sản lượng hôm nay giữ nguyên 120
        self.assertEqual(self.qc1.post(self.f.url(f"qc1/jobs/{job.id}/pass/"), {}, format="json").status_code, 200)
        d3 = self.ann1.get(self.f.url("annotator/dashboard/")).data
        self.assertEqual(d3["kpi_summary"]["actual_objects"], 120)

        # 4. Partial rework trên job 100 cuboid có 2 lỗi duy nhất → cộng +2 rework
        job_rw = self.f.job(status=JobStatus.PENDING_ANNOTATION, annotator=self.f.ann1, object_count=0)
        self.ann1.post(self.f.url(f"annotator/jobs/{job_rw.id}/start/"), {}, format="json")
        self.ann1.post(self.f.url(f"annotator/jobs/{job_rw.id}/submit/"), {"object_count": 100}, format="json")
        self.qc1.post(
            self.f.url(f"qc1/jobs/{job_rw.id}/reject/"),
            {
                "rework_scope": ReworkScope.PARTIAL,
                "errors": [
                    {"category": self.f.category.id, "frame_number": 1, "cvat_object_id": 10},
                    {"category": self.f.category.id, "frame_number": 1, "cvat_object_id": 10},
                    {"category": self.f.category.id, "frame_number": 2, "cvat_object_id": 11},
                ],
            },
            format="json",
        )
        self.ann1.post(self.f.url(f"annotator/jobs/{job_rw.id}/start/"), {}, format="json")
        self.ann1.post(self.f.url(f"annotator/jobs/{job_rw.id}/submit/"), {"object_count": 100}, format="json")
        d4 = self.ann1.get(self.f.url("annotator/dashboard/")).data
        self.assertEqual(d4["daily_results"][-1]["first_pass_objects"], 220)
        self.assertEqual(d4["daily_results"][-1]["rework_objects"], 2)
        self.assertEqual(d4["kpi_summary"]["actual_objects"], 222)

    def test_fpy_cl01_immutable_and_safe_fallback_for_legacy_qc2_reject(self) -> None:
        j1 = self.f.job(status=JobStatus.PENDING_QC1, annotator=self.f.ann1)
        j2 = self.f.job(status=JobStatus.PENDING_QC1, annotator=self.f.ann1)

        # j1 Pass QC1 lần đầu → QC2 Reject → vẫn là FPY Pass tại QC1
        self.assertEqual(self.qc1.post(self.f.url(f"qc1/jobs/{j1.id}/pass/"), {}, format="json").status_code, 200)
        Job.objects.filter(pk=j1.pk).update(status=JobStatus.PENDING_QC2)
        sample1 = ensure_qc2_sample(Job.objects.get(pk=j1.pk))
        assert sample1 is not None
        self.qc2.post(
            self.f.url(f"audit-samples/{sample1.id}/reject/"),
            {"errors": [{"category": self.f.category.id}]},
            format="json",
        )

        # j2 trượt QC1 lần đầu → escalate → PM gỡ escalation
        self.assertEqual(
            self.qc1.post(
                self.f.url(f"qc1/jobs/{j2.id}/reject/"),
                {"errors": [{"category": self.f.category.id}]},
                format="json",
            ).status_code,
            200,
        )
        Job.objects.filter(pk=j2.pk).update(is_escalated=True, rework_round=3)
        self.pm.post(self.f.url(f"jobs/{j2.id}/resolve-escalation/"), {}, format="json")

        # FPY = 1 pass (j1) / 2 = 50.0%
        ov = self.pm.get(self.f.url("overview/")).data
        self.assertEqual(ov["metrics"]["first_pass_yield"]["value"], 50.0)
        self.assertEqual(ov["metrics"]["first_pass_yield"]["passed"], 1)
        self.assertEqual(ov["metrics"]["first_pass_yield"]["total"], 2)
        self.assertEqual(ov["metrics"]["rework_rate"]["value"], 100.0)

        ann_dash = self.ann1.get(self.f.url("annotator/dashboard/")).data
        self.assertEqual(ann_dash["kpi_summary"]["fpy_pct"], 50.0)
        qc1_sum = self.qc1.get(self.f.url("qc1-summary/")).data
        self.assertEqual(qc1_sum["first_pass_yield"]["value"], 50.0)
        self.assertEqual(qc1_sum["qc1_escape_job_rate"], 100.0)
        self.assertEqual(qc1_sum["escaped_jobs"], 1)

        # Legacy job (first_qc1_result="") qua QC1 vòng 0 rồi bị QC2 reject vòng 0 → KHÔNG đếm oan thành trượt QC1!
        j_legacy_qc2 = self.f.job(
            status=JobStatus.PENDING_QC2,
            annotator=self.f.ann1,
            first_qc1_result="",
            rework_round=0,
            total_rework_rounds=0,
        )
        sample_leg = ensure_qc2_sample(j_legacy_qc2)
        assert sample_leg is not None
        self.qc2.post(
            self.f.url(f"audit-samples/{sample_leg.id}/reject/"),
            {"errors": [{"category": self.f.category.id}]},
            format="json",
        )
        ov2 = self.pm.get(self.f.url("overview/")).data
        # 2 pass (j1 + j_legacy_qc2) / 3 = 66.7%
        self.assertEqual(ov2["metrics"]["first_pass_yield"]["passed"], 2)
        self.assertEqual(ov2["metrics"]["first_pass_yield"]["total"], 3)
        self.assertEqual(ov2["metrics"]["first_pass_yield"]["value"], 66.7)

    def test_cl02_cl05_cl11_are_pending_definition_and_voided_errors_excluded(self) -> None:
        job = self.f.job(status=JobStatus.REWORK, annotator=self.f.ann1, rework_round=1, total_rework_rounds=1, object_count=100)
        e_active = ReviewError.objects.create(
            job=job,
            stage=ReviewStage.QC1,
            rework_round=0,
            category=self.f.category,
            severity=Severity.CRITICAL,
            verdict=ErrorVerdict.FAIL,
            frame_number=1,
            cvat_object_id=10,
        )
        ReviewError.objects.create(
            job=job,
            stage=ReviewStage.QC1,
            rework_round=0,
            category=self.f.category,
            severity=Severity.MINOR,
            verdict=ErrorVerdict.FAIL,
            is_voided=True,
        )

        ov = self.pm.get(self.f.url("overview/")).data
        for key in ("defect_error_rate", "defect_rate_by_severity", "quality_cl"):
            self.assertEqual(ov["metrics"][key]["status"], "pending_definition")
            self.assertIsNone(ov["metrics"][key]["value"])
        # Lỗi is_voided=True bị loại khỏi errors_by_severity & errors_by_category
        self.assertEqual(ov["errors_by_severity"][Severity.CRITICAL], 1)
        self.assertEqual(ov["errors_by_severity"][Severity.MINOR], 0)

        qc2_sum = self.pm.get(self.f.url("qc2-summary/")).data
        for key in ("error_percent_in_job", "defect_error_rate", "defect_rate_by_severity", "quality_cl"):
            self.assertEqual(qc2_sum[key]["status"], "pending_definition")
            self.assertIsNone(qc2_sum[key]["value"])

        # Khi void luôn lỗi cuối cùng của vòng hiện tại (round 1), KHÔNG hồi sinh lỗi vòng 0 cũ!
        Job.objects.filter(pk=job.pk).update(rework_round=2, total_rework_rounds=2)
        e_round1 = ReviewError.objects.create(
            job=job,
            stage=ReviewStage.QC1,
            rework_round=1,
            category=self.f.category,
            severity=Severity.MAJOR,
            is_voided=True,
        )
        self.assertTrue(e_round1.is_voided)
        self.assertFalse(e_active.is_voided)
        dash = self.ann1.get(self.f.url("annotator/dashboard/")).data
        self.assertEqual(dash["kpi_summary"]["pending_rework_errors"], 0)
        self.assertEqual(dash["rework_focus"]["error_count"], 0)

    def test_overview_ready_batches_with_open_audit_and_zero_pending_samples(self) -> None:
        # Batch có Audit IN_PROGRESS nhưng 0 mẫu pending và 100% job APPROVED, không khoá → ready_batches=1!
        j1 = self.f.job(status=JobStatus.PENDING_QC2, frame_count=10)
        sample = ensure_qc2_sample(j1)
        assert sample is not None
        self.assertEqual(self.qc2.post(self.f.url(f"audit-samples/{sample.id}/pass/"), {}, format="json").status_code, 200)

        # Batch 2 sẵn sàng confirm-qc2 (100% QC1_PASSED)
        batch2 = Batch.objects.create(project=self.f.project, dataset=self.f.dataset, name="B2")
        j2 = self.f.job(batch=batch2, status=JobStatus.QC1_PASSED)

        ov = self.pm.get(self.f.url("overview/")).data
        self.assertEqual(ov["counts"]["ready_batches"], 1)
        self.assertEqual(ov["pending_decisions"]["batches_ready_for_qc2_confirm"], 1)
        self.assertEqual(ov["pending_decisions"]["pending_qc2_samples"], 0)
        self.assertNotIn("audits_ready_to_complete", ov["pending_decisions"])

        # Khoá j1 → ready_batches giảm về 0; khoá j2 → batches_ready_for_qc2_confirm giảm về 0
        Job.objects.filter(pk=j1.pk).update(is_locked=True)
        Job.objects.filter(pk=j2.pk).update(is_locked=True)
        ov2 = self.pm.get(self.f.url("overview/")).data
        self.assertEqual(ov2["counts"]["ready_batches"], 0)
        self.assertEqual(ov2["pending_decisions"]["batches_ready_for_qc2_confirm"], 0)

    def test_overview_thresholds_strings_and_dh07_delivery_on_time(self) -> None:
        ov_empty = self.pm.get(self.f.url("overview/")).data
        self.assertEqual(ov_empty["thresholds"], {"quality_cl": None, "defect_error_rate": None})
        self.assertIsNone(ov_empty["metrics"]["delivery_on_time_rate"]["value"])
        self.assertEqual(ov_empty["metrics"]["delivery_on_time_rate"]["due_deliveries"], 0)
        self.assertEqual(ov_empty["counts"]["overdue_batches"], 0)

        self.f.project.quality_cl_threshold = Decimal("95.5")
        self.f.project.defect_rate_threshold = Decimal("2")
        self.f.project.save(update_fields=["quality_cl_threshold", "defect_rate_threshold"])

        now = timezone.now()
        b_on_time = Batch.objects.create(
            project=self.f.project, dataset=self.f.dataset, name="B_ON_TIME", deadline=now + timedelta(days=1)
        )
        b_late = Batch.objects.create(
            project=self.f.project, dataset=self.f.dataset, name="B_LATE", deadline=now - timedelta(hours=3)
        )
        Batch.objects.create(
            project=self.f.project, dataset=self.f.dataset, name="B_OVERDUE_OPEN", deadline=now - timedelta(days=1)
        )
        Batch.objects.create(
            project=self.f.project, dataset=self.f.dataset, name="B_FUTURE_OPEN", deadline=now + timedelta(days=5)
        )
        b_no_deadline = Batch.objects.create(
            project=self.f.project, dataset=self.f.dataset, name="B_NO_DL", deadline=None
        )
        for batch in (b_on_time, b_late, b_no_deadline):
            Delivery.objects.create(
                project=self.f.project,
                batch=batch,
                recipient="Client",
                output_path=f"s3://out/{batch.name}",
                delivered_by=self.f.pm,
            )
            Batch.objects.filter(pk=batch.pk).update(status=DataStatus.DELIVERED)

        ov = self.pm.get(self.f.url("overview/")).data
        self.assertEqual(ov["thresholds"], {"quality_cl": "95.50", "defect_error_rate": "2.00"})
        self.assertEqual(ov["counts"]["overdue_batches"], 1)
        dh07 = ov["metrics"]["delivery_on_time_rate"]
        self.assertEqual(dh07["value"], 33.3)
        self.assertEqual(dh07["on_time_deliveries"], 1)
        self.assertEqual(dh07["late_deliveries"], 1)
        self.assertEqual(dh07["overdue_undelivered"], 1)
        self.assertEqual(dh07["due_deliveries"], 3)

    def test_qc1_escape_anchored_on_sample_created_at_and_includes_cvat_synced_escapes(self) -> None:
        qc1_b = make_user("qc1_second", Role.QC1, project=self.f.project)
        qc1_b_client = self.f.client(qc1_b)
        self.f.batch.qc2_confirmed_by = self.f.pm
        self.f.batch.qc2_confirmed_at = timezone.now()
        self.f.batch.save(update_fields=["qc2_confirmed_by", "qc2_confirmed_at"])

        # Vòng 1: qc1 pass → sample1 (t1) Pass (0 lỗi)
        job = self.f.job(status=JobStatus.PENDING_QC1, annotator=self.f.ann1, frame_count=10)
        self.assertEqual(self.qc1.post(self.f.url(f"qc1/jobs/{job.id}/pass/"), {}, format="json").status_code, 200)
        s1 = AuditSample.objects.get(job=job, result=AuditSample.Result.PENDING)
        self.assertEqual(self.qc2.post(self.f.url(f"audit-samples/{s1.id}/pass/"), {}, format="json").status_code, 200)

        # Vòng 2 trong CÙNG 1 Audit: đổi sang qc1_b → qc1_b pass → sample2 (t2 > t1) Reject với 2 lỗi FAIL + 1 EDGE
        Job.objects.filter(pk=job.pk).update(status=JobStatus.PENDING_QC1, qc1_reviewer=qc1_b, rework_round=1, total_rework_rounds=1)
        self.assertEqual(qc1_b_client.post(self.f.url(f"qc1/jobs/{job.id}/pass/"), {}, format="json").status_code, 200)
        s2 = AuditSample.objects.get(job=job, result=AuditSample.Result.PENDING)
        self.assertEqual(s1.audit_id, s2.audit_id)  # Cùng 1 Audit của batch!
        f0, f1, f2 = s2.frames[0], s2.frames[1], s2.frames[2]
        self.assertEqual(
            self.qc2.post(
                self.f.url(f"audit-samples/{s2.id}/reject/"),
                {
                    "errors": [
                        {"category": self.f.category.id, "frame_number": f0, "cvat_object_id": 1, "verdict": "fail"},
                        {"category": self.f.category.id, "frame_number": f1, "cvat_object_id": 2, "verdict": "fail"},
                        {"category": self.f.category.id, "frame_number": f2, "cvat_object_id": 3, "verdict": "edge"},
                    ]
                },
                format="json",
            ).status_code,
            200,
        )

        # Neo theo AuditSample.created_at: KHÔNG đổ lỗi cho qc1 (vòng 1), chỉ tính 2 FAIL cho qc1_b (vòng 2)!
        qc1_a_sum = self.qc1.get(self.f.url("qc1-summary/?scope=mine")).data
        qc1_b_sum = qc1_b_client.get(self.f.url("qc1-summary/?scope=mine")).data
        self.assertEqual(qc1_a_sum["qc2_escape_errors"], 0)
        self.assertEqual(qc1_a_sum["escaped_jobs"], 0)
        self.assertEqual(qc1_a_sum["qc1_escape_job_rate"], 0.0)
        self.assertEqual(qc1_b_sum["qc2_escape_errors"], 2)
        self.assertEqual(qc1_b_sum["escaped_jobs"], 1)
        self.assertEqual(qc1_b_sum["qc1_escape_job_rate"], 100.0)

        # Job đồng bộ CVAT sang QC1_PASSED (chỉ có job.status, không có qc1.pass) bị QC2 bắt lỗi cũng được tính!
        cvat_job = self.f.job(status=JobStatus.PENDING_QC2, annotator=self.f.ann2, qc1_reviewer=self.f.qc1, frame_count=10)
        ActivityLog.record(
            project=self.f.project,
            actor=self.f.pm,
            action="job.status",
            target=cvat_job,
            job=cvat_job,
            before={"status": JobStatus.QC1_REVIEWING},
            after={"status": JobStatus.QC1_PASSED},
            note="Đồng bộ từ CVAT",
        )
        s_cvat = ensure_qc2_sample(cvat_job)
        assert s_cvat is not None
        self.assertEqual(
            self.qc2.post(
                self.f.url(f"audit-samples/{s_cvat.id}/reject/"),
                {"errors": [{"category": self.f.category.id, "frame_number": s_cvat.frames[0], "verdict": "fail"}]},
                format="json",
            ).status_code,
            200,
        )
        qc1_a_after = self.qc1.get(self.f.url("qc1-summary/?scope=mine")).data
        self.assertEqual(qc1_a_after["qc2_escape_errors"], 1)
        self.assertEqual(qc1_a_after["escaped_jobs"], 1)

    def test_qc2_summary_no_cover_double_count_and_batch_id_grouping(self) -> None:
        other_qc2 = make_user("qc2_cover", Role.QC2, project=self.f.project)
        ds2 = Dataset.objects.create(project=self.f.project, name="D2")
        batch_same_name = Batch.objects.create(project=self.f.project, dataset=ds2, name=self.f.batch.name)
        j1 = self.f.job(status=JobStatus.PENDING_QC2, object_count=50, frame_count=10)
        j2 = Job.objects.create(
            project=self.f.project,
            dataset=ds2,
            batch=batch_same_name,
            name="J-D2",
            status=JobStatus.PENDING_QC2,
            annotator=self.f.ann2,
            object_count=50,
            frame_count=10,
        )
        s1 = ensure_qc2_sample(j1)
        s2 = ensure_qc2_sample(j2)
        assert s1 is not None and s2 is not None
        AuditSample.objects.filter(pk=s1.pk).update(auditor=self.f.qc2)
        AuditSample.objects.filter(pk=s2.pk).update(auditor=other_qc2)

        # PM chấm hộ s1 vốn giao cho self.f.qc2 → KHÔNG đếm trùng cho self.f.qc2
        self.assertEqual(self.pm.post(self.f.url(f"audit-samples/{s1.id}/pass/"), {}, format="json").status_code, 200)
        self.assertEqual(
            self.f.client(other_qc2).post(self.f.url(f"audit-samples/{s2.id}/pass/"), {}, format="json").status_code, 200
        )

        qc2_mine = self.qc2.get(self.f.url("qc2-summary/?scope=mine")).data
        self.assertEqual(qc2_mine["stats"]["passed"], 0)
        self.assertEqual(qc2_mine["stats"]["audited_today"], 0)
        self.assertEqual(qc2_mine["kpi_summary"]["actual"], 0)

        pm_mine = self.pm.get(self.f.url("qc2-summary/?scope=mine")).data
        self.assertEqual(pm_mine["stats"]["passed"], 1)
        self.assertEqual(pm_mine["stats"]["audited_today"], 1)
        self.assertEqual(pm_mine["kpi_target"], 2)
        self.assertEqual(pm_mine["kpi_summary"]["achievement_pct"], 50.0)
        self.assertEqual(pm_mine["kpi"]["comparison"]["audited"]["delta"], 1)
        self.assertIsNone(pm_mine["kpi"]["comparison"]["audited"]["pct_change"])

        pm_proj = self.pm.get(self.f.url("qc2-summary/")).data
        self.assertEqual(pm_proj["stats"]["audited_today"], 2)
        self.assertEqual(len(pm_proj["progress_by_batch"]), 2)
        self.assertEqual({r["dataset_name"] for r in pm_proj["progress_by_batch"]}, {"D1", "D2"})

    def test_annotator_analytics_split_hours_merged_wip_and_reassignment_attribution(self) -> None:
        self.f.job(status=JobStatus.APPROVED, annotator=self.f.ann1, object_count=999)
        empty_res = self.ann1.get(self.f.url("annotator/analytics/?range=7d")).data
        self.assertEqual(empty_res["avg_productivity"]["total_objects"], 0)
        self.assertEqual(empty_res["avg_productivity"]["measured_objects"], 0)
        self.assertIsNone(empty_res["avg_productivity"]["objects_per_hour"])
        self.assertEqual(empty_res["avg_productivity"]["status"], "unavailable")
        self.assertEqual(empty_res["avg_productivity"]["hours_provenance"]["source"], "workflow_elapsed_session")
        self.assertEqual(empty_res["avg_productivity"]["hours_provenance"]["status"], "unavailable")
        self.assertIsNone(empty_res["daily_productivity"][-1]["first_pass_per_hour"])
        self.assertIsNone(empty_res["daily_productivity"][-1]["rework_per_hour"])
        self.assertEqual(empty_res["daily_productivity"][-1]["hours_status"], "unavailable")
        self.assertIsNone(empty_res["ranking"]["previous_rank"])

        now = timezone.now()
        j_fp = self.f.job(status=JobStatus.PENDING_ANNOTATION, annotator=self.f.ann1, object_count=0)
        self.ann1.post(self.f.url(f"annotator/jobs/{j_fp.id}/start/"), {}, format="json")
        start_fp = ActivityLog.objects.filter(job=j_fp, action="job.status", after__status=JobStatus.ANNOTATING).first()
        assert start_fp is not None
        ActivityLog.objects.filter(pk=start_fp.pk).update(created_at=now - timedelta(hours=2))
        self.ann1.post(self.f.url(f"annotator/jobs/{j_fp.id}/submit/"), {"object_count": 200}, format="json")

        j_rw = self.f.job(
            status=JobStatus.REWORK,
            annotator=self.f.ann1,
            rework_round=1,
            total_rework_rounds=1,
            rework_scope=ReworkScope.FULL,
            object_count=10,
        )
        self.ann1.post(self.f.url(f"annotator/jobs/{j_rw.id}/start/"), {}, format="json")
        start_rw = ActivityLog.objects.filter(job=j_rw, action="job.status", after__status=JobStatus.ANNOTATING).first()
        assert start_rw is not None
        ActivityLog.objects.filter(pk=start_rw.pk).update(created_at=now - timedelta(hours=1))
        self.ann1.post(self.f.url(f"annotator/jobs/{j_rw.id}/submit/"), {"object_count": 10}, format="json")

        # Giao lại j_fp cho ann2 → sản lượng 200 cuboid vẫn giữ nguyên cho ann1
        self.pm.post(self.f.url(f"jobs/{j_fp.id}/assign/"), {"annotator": self.f.ann2.id}, format="json")

        analytics = self.ann1.get(self.f.url("annotator/analytics/?range=7d")).data
        today_row = analytics["daily_productivity"][-1]
        self.assertEqual(today_row["first_pass_objects"], 200)
        self.assertEqual(today_row["rework_objects"], 10)
        self.assertEqual(today_row["measured_objects"], 210)
        self.assertEqual(today_row["hours_status"], "provisional")
        self.assertAlmostEqual(today_row["first_pass_per_hour"], 100.0, delta=2.0)
        self.assertAlmostEqual(today_row["rework_per_hour"], 10.0, delta=0.5)
        self.assertEqual(analytics["avg_productivity"]["measured_objects"], 210)
        self.assertEqual(analytics["avg_productivity"]["status"], "provisional")

        perf = {r["user"]["id"]: r for r in self.pm.get(self.f.url("member-performance/")).data}
        self.assertEqual(perf[self.f.ann1.id]["total_objects"], 210)
        self.assertEqual(perf[self.f.ann2.id]["total_objects"], 0)

    def test_dh06_deadline_snapshot_and_ns03_mixed_sync_submit_day(self) -> None:
        now = timezone.now()
        j_late = self.f.job(
            status=JobStatus.PENDING_ANNOTATION,
            annotator=self.f.ann1,
            deadline=now - timedelta(hours=2),
            object_count=0,
        )
        self.ann1.post(self.f.url(f"annotator/jobs/{j_late.id}/start/"), {}, format="json")
        self.ann1.post(self.f.url(f"annotator/jobs/{j_late.id}/submit/"), {"object_count": 20}, format="json")
        self.pm.post(
            self.f.url(f"jobs/{j_late.id}/deadline/"),
            {"deadline": (now + timedelta(days=2)).isoformat().replace("+00:00", "Z"), "note": "gia han"},
            format="json",
        )
        dash = self.ann1.get(self.f.url("annotator/dashboard/")).data
        self.assertEqual(dash["kpi_summary"]["on_time_pct"], 0.0)

        # NS03: tách riêng CVAT_SYNC chưa nộp (100) với SUBMIT rework (10+20) trên 2 job chạy song song 1h
        j_uncheck = self.f.job(status=JobStatus.ANNOTATING, annotator=self.f.ann2, object_count=0)
        record_daily_output(
            job=j_uncheck,
            user=self.f.ann2,
            object_count=100,
            is_rework=False,
            rework_round=0,
            source=DailyOutputRecord.Source.CVAT_SYNC,
        )
        j_rw2 = self.f.job(
            status=JobStatus.REWORK,
            annotator=self.f.ann2,
            rework_round=1,
            total_rework_rounds=1,
            rework_scope=ReworkScope.FULL,
            object_count=10,
        )
        j_rw3 = self.f.job(
            status=JobStatus.REWORK,
            annotator=self.f.ann2,
            rework_round=1,
            total_rework_rounds=1,
            rework_scope=ReworkScope.FULL,
            object_count=20,
        )
        for j_r, cnt in ((j_rw2, 10), (j_rw3, 20)):
            self.ann2.post(self.f.url(f"annotator/jobs/{j_r.id}/start/"), {}, format="json")
            st = ActivityLog.objects.filter(job=j_r, action="job.status", after__status=JobStatus.ANNOTATING).first()
            assert st is not None
            ActivityLog.objects.filter(pk=st.pk).update(created_at=now - timedelta(hours=1))
            self.ann2.post(self.f.url(f"annotator/jobs/{j_r.id}/submit/"), {"object_count": cnt}, format="json")

        ann2_ana = self.ann2.get(self.f.url("annotator/analytics/?range=7d")).data
        today_row = ann2_ana["daily_productivity"][-1]
        self.assertEqual(today_row["first_pass_objects"], 100)
        self.assertEqual(today_row["submitted_objects"], 30)
        self.assertEqual(today_row["unsubmitted_cvat_objects"], 100)
        self.assertEqual(today_row["measured_objects"], 30)
        self.assertEqual(today_row["hours_status"], "provisional")
        self.assertIsNone(today_row["first_pass_per_hour"])
        self.assertAlmostEqual(today_row["rework_per_hour"], 30.0, delta=1.5)
        self.assertAlmostEqual(today_row["hours"], 1.0, delta=0.1)
        self.assertEqual(ann2_ana["avg_productivity"]["total_objects"], 130)
        self.assertEqual(ann2_ana["avg_productivity"]["measured_objects"], 30)
        self.assertEqual(ann2_ana["avg_productivity"]["submitted_objects"], 30)
        self.assertEqual(ann2_ana["avg_productivity"]["unsubmitted_cvat_objects"], 100)
        self.assertEqual(ann2_ana["avg_productivity"]["status"], "provisional")
        self.assertAlmostEqual(ann2_ana["avg_productivity"]["objects_per_hour"], 30, delta=2)

    def test_post_escalation_partial_rework_focus(self) -> None:
        job = self.f.job(status=JobStatus.PENDING_ANNOTATION, annotator=self.f.ann1, object_count=0)
        self.ann1.post(self.f.url(f"annotator/jobs/{job.id}/start/"), {}, format="json")
        self.ann1.post(self.f.url(f"annotator/jobs/{job.id}/submit/"), {"object_count": 50}, format="json")
        self.qc1.post(
            self.f.url(f"qc1/jobs/{job.id}/reject/"),
            {
                "rework_scope": ReworkScope.PARTIAL,
                "errors": [
                    {"category": self.f.category.id, "frame_number": 1, "cvat_object_id": 1},
                    {"category": self.f.category.id, "frame_number": 2, "cvat_object_id": 2},
                ],
            },
            format="json",
        )
        Job.objects.filter(pk=job.pk).update(rework_round=3, total_rework_rounds=3, is_escalated=True)
        self.pm.post(self.f.url(f"jobs/{job.id}/resolve-escalation/"), {}, format="json")
        self.ann1.post(self.f.url(f"annotator/jobs/{job.id}/start/"), {}, format="json")
        self.ann1.post(self.f.url(f"annotator/jobs/{job.id}/submit/"), {"object_count": 50}, format="json")
        self.qc1.post(
            self.f.url(f"qc1/jobs/{job.id}/reject/"),
            {
                "rework_scope": ReworkScope.PARTIAL,
                "errors": [
                    {"category": self.f.category.id, "frame_number": 10, "cvat_object_id": 10},
                    {"category": self.f.category.id, "frame_number": 11, "cvat_object_id": 11},
                    {
                        "category": self.f.category.id,
                        "frame_number": 12,
                        "cvat_object_id": None,
                        "is_missing_object": True,
                    },
                ],
            },
            format="json",
        )
        dash_before = self.ann1.get(self.f.url("annotator/dashboard/")).data
        self.assertEqual(dash_before["rework_focus"]["error_count"], 3)
        self.assertEqual(dash_before["rework_focus"]["pending_object_frames"], 3)


class AnalyticsBugFixTests(TestCase):
    """Kiểm thử hồi quy P1 cho analytics: múi giờ VN UTC+7, ?period=day 00:00 +07:00, FPY, QC1/QC2 scope."""

    def setUp(self) -> None:
        self.f = ProjectFixture()
        self.f.project.kpi_annotation_target = 1000
        self.f.project.save(update_fields=["kpi_annotation_target"])
        self.ann1 = self.f.client(self.f.ann1)
        self.ann2 = self.f.client(self.f.ann2)
        self.qc1 = self.f.client(self.f.qc1)
        self.qc2 = self.f.client(self.f.qc2)
        self.pm = self.f.client(self.f.pm)

    def test_vietnam_timezone_cutoff_for_daily_buckets_period_day_and_alert_formatting(self) -> None:
        # 2026-11-26 18:00 UTC == 2026-11-27 01:00 Asia/Ho_Chi_Minh (qua ngày mới ở VN, 00:00 +07 == 17:00 UTC)
        fixed_now = datetime(2026, 11, 26, 18, 0, tzinfo=UTC)
        yesterday_vn = datetime(2026, 11, 26, 16, 30, tzinfo=UTC)  # 26/11 23:30 VN (trước mốc 00:00 +07)
        today_vn = datetime(2026, 11, 26, 17, 30, tzinfo=UTC)  # 27/11 00:30 VN (sau mốc 00:00 +07)

        job = self.f.job(
            status=JobStatus.PENDING_QC2,
            annotator=self.f.ann1,
            object_count=250,
            deadline=today_vn,
        )
        record_daily_output(
            job=job,
            user=self.f.ann1,
            object_count=250,
            is_rework=False,
            rework_round=0,
            source=DailyOutputRecord.Source.SUBMIT,
            at=fixed_now,
        )
        ev_old = ActivityLog.record(
            project=self.f.project,
            actor=self.f.ann1,
            action="job.status",
            target=job,
            job=job,
            after={"status": JobStatus.PENDING_QC1, "event": "annotator.submit", "rework_round": 0, "object_count": 100},
        )
        ActivityLog.objects.filter(pk=ev_old.pk).update(created_at=yesterday_vn)
        ev_new = ActivityLog.record(
            project=self.f.project,
            actor=self.f.ann1,
            action="job.status",
            target=job,
            job=job,
            after={"status": JobStatus.PENDING_QC1, "event": "annotator.submit", "rework_round": 0, "object_count": 250},
        )
        ActivityLog.objects.filter(pk=ev_new.pk).update(created_at=today_vn)

        qc1_ev = ActivityLog.record(
            project=self.f.project,
            actor=self.f.qc1,
            action="qc1.pass",
            target=job,
            job=job,
            after={"status": JobStatus.PENDING_QC2, "rework_round": 0},
        )
        ActivityLog.objects.filter(pk=qc1_ev.pk).update(created_at=fixed_now)

        sample = ensure_qc2_sample(job)
        assert sample is not None
        sample.result = sample.Result.PASS
        sample.reviewed_by = self.f.qc2
        sample.reviewed_at = fixed_now
        sample.save(update_fields=["result", "reviewed_by", "reviewed_at"])

        with patch("django.utils.timezone.now", return_value=fixed_now):
            # ?period=day cắt đúng 00:00:00 +07:00 → chỉ tính ev_new (17:30 UTC), loại ev_old (16:30 UTC)!
            dash = self.ann1.get(self.f.url("annotator/dashboard/?period=day")).data
            self.assertEqual(dash["submitted_in_period"]["value"], 1)
            self.assertEqual(dash["daily_results"][-1]["date"], "2026-11-27")
            self.assertEqual(dash["daily_results"][-1]["first_pass_objects"], 250)
            self.assertEqual(dash["kpi_summary"]["actual_objects"], 250)

            ana = self.ann1.get(self.f.url("annotator/analytics/?range=7d")).data
            self.assertEqual(ana["daily_productivity"][-1]["date"], "2026-11-27")
            self.assertEqual(ana["daily_productivity"][-1]["first_pass_objects"], 250)

            qc1_sum = self.qc1.get(self.f.url("qc1-summary/?period=week")).data
            self.assertEqual(qc1_sum["trend"][-1]["date"], "2026-11-27")
            self.assertEqual(qc1_sum["trend"][-1]["reviewed"], 1)

            qc2_sum = self.qc2.get(self.f.url("qc2-summary/?period=week")).data
            self.assertEqual(qc2_sum["trend"][-1]["date"], "2026-11-27")
            self.assertEqual(qc2_sum["trend"][-1]["audited"], 1)

            overview = self.pm.get(self.f.url("overview/?period=day")).data
            self.assertEqual(overview["metrics"]["submitted_in_period"]["value"], 1)
            overdue_alerts = [a for a in overview["alerts"] if a["type"] == "overdue"]
            self.assertEqual(len(overdue_alerts), 1)
            self.assertIn("27/11 00:30", overdue_alerts[0]["message"])

    def test_annotator_dashboard_zero_today_active_counts_and_rework_focus_beyond_top_10(self) -> None:
        now = timezone.now()
        self.f.project.cvat_synced_at = now - timedelta(minutes=5)
        self.f.project.save(update_fields=["cvat_synced_at"])

        self.f.job(
            status=JobStatus.APPROVED,
            annotator=self.f.ann1,
            object_count=500,
            deadline=now + timedelta(days=1),
            submitted_at=now - timedelta(days=2),
        )
        self.f.job(
            status=JobStatus.ANNOTATING,
            annotator=self.f.ann1,
            deadline=now - timedelta(hours=2),
            target_object_count=100,
        )
        self.f.job(
            status=JobStatus.PENDING_ANNOTATION,
            annotator=self.f.ann1,
            deadline=now + timedelta(hours=6),
            target_object_count=200,
        )
        self.f.job(
            status=JobStatus.PENDING_QC1,
            annotator=self.f.ann1,
            deadline=now - timedelta(hours=3),
            submitted_at=now - timedelta(hours=4),
        )

        dash = self.ann1.get(self.f.url("annotator/dashboard/")).data
        self.assertEqual(dash["kpi_summary"]["actual_objects"], 0)
        self.assertEqual(dash["kpi_summary"]["achievement_pct"], 0.0)
        self.assertEqual(dash["kpi_summary"]["shortfall"], 1000)
        self.assertEqual(dash["counts"]["overdue"], 1)
        self.assertEqual(dash["counts"]["due_soon"], 1)
        self.assertEqual(dash["kpi_summary"]["on_time_count"], 2)
        self.assertEqual(dash["kpi_summary"]["submitted_total"], 3)
        self.assertEqual(dash["kpi_summary"]["on_time_pct"], 66.7)
        self.assertIsNotNone(dash["meta"]["last_cvat_sync_at"])

        for idx in range(11):
            self.f.job(
                status=JobStatus.PENDING_ANNOTATION,
                annotator=self.f.ann1,
                deadline=now + timedelta(hours=1 + idx),
                target_object_count=50,
            )
        rw_job = self.f.job(
            status=JobStatus.REWORK,
            annotator=self.f.ann1,
            rework_round=2,
            total_rework_rounds=2,
            deadline=now + timedelta(days=5),
            target_object_count=80,
        )
        ReviewError.objects.create(job=rw_job, stage=ReviewStage.QC1, rework_round=0, category=self.f.category, severity="minor")
        ReviewError.objects.create(job=rw_job, stage=ReviewStage.QC1, rework_round=0, category=self.f.category, severity="minor")
        ReviewError.objects.create(job=rw_job, stage=ReviewStage.QC1, rework_round=1, category=self.f.category, severity="major")

        dash3 = self.ann1.get(self.f.url("annotator/dashboard/")).data
        self.assertEqual(dash3["meta"]["active_jobs_count"], 14)
        self.assertEqual(dash3["meta"]["active_object_frames"], 100 + 200 + 11 * 50 + 80)
        self.assertEqual(dash3["kpi_summary"]["max_rework_round_active"], 2)
        self.assertIsNotNone(dash3["rework_focus"])
        self.assertEqual(dash3["rework_focus"]["job_id"], rw_job.id)
        self.assertEqual(dash3["rework_focus"]["error_count"], 1)
        self.assertEqual(len(dash3["next_jobs"]), 10)

    def test_first_pass_yield_includes_rework_jobs_and_survives_escalation_reset(self) -> None:
        self.f.job(status=JobStatus.APPROVED, annotator=self.f.ann1, rework_round=0, total_rework_rounds=0)
        for _ in range(9):
            self.f.job(status=JobStatus.REWORK, annotator=self.f.ann1, rework_round=1, total_rework_rounds=1)

        ov = self.pm.get(self.f.url("overview/")).data
        self.assertEqual(ov["metrics"]["first_pass_yield"]["value"], 10.0)
        self.assertEqual(ov["metrics"]["rework_rate"]["value"], 90.0)

        dash = self.ann1.get(self.f.url("annotator/dashboard/")).data
        self.assertEqual(dash["first_pass_yield"]["value"], 10.0)
        self.assertEqual(dash["kpi_summary"]["fpy_passed"], 1)
        self.assertEqual(dash["kpi_summary"]["fpy_total"], 10)

        self.f.job(status=JobStatus.APPROVED, annotator=self.f.ann1, rework_round=0, total_rework_rounds=3)
        ov2 = self.pm.get(self.f.url("overview/")).data
        self.assertEqual(ov2["metrics"]["first_pass_yield"]["value"], 9.1)
        self.assertEqual(ov2["metrics"]["rework_rate"]["value"], 90.9)

        mp = self.pm.get(self.f.url("member-performance/")).data
        ann1_row = next(r for r in mp if r["user"]["id"] == self.f.ann1.id)
        self.assertEqual(ann1_row["rework_rate"], 90.9)

    def test_qc1_summary_mine_sees_pool_restricts_assigned_and_attributes_escapes_by_actor_and_period(self) -> None:
        other_qc1 = make_user("qc1_b", Role.QC1, project=self.f.project)

        pool_job = self.f.job(status=JobStatus.PENDING_QC1, annotator=self.f.ann1)
        Job.objects.filter(pk=pool_job.pk).update(qc1_reviewer=None)
        locked_batch = Batch.objects.create(
            project=self.f.project, dataset=self.f.dataset, name="B_LOCK", status=DataStatus.LOCKED
        )
        locked_pool_job = self.f.job(status=JobStatus.PENDING_QC1, annotator=self.f.ann1, batch=locked_batch)
        Job.objects.filter(pk=locked_pool_job.pk).update(qc1_reviewer=None)

        passed_job = self.f.job(status=JobStatus.PENDING_QC1, annotator=self.f.ann2)
        self.assertEqual(self.qc1.post(self.f.url(f"qc1/jobs/{passed_job.id}/pass/"), {}, format="json").status_code, 200)
        Job.objects.filter(pk=passed_job.pk).update(qc1_reviewer=other_qc1)

        ReviewError.objects.create(
            job=passed_job, stage=ReviewStage.QC2, rework_round=0, category=self.f.category, severity="major"
        )
        old_err = ReviewError.objects.create(
            job=passed_job, stage=ReviewStage.QC2, rework_round=0, category=self.f.category, severity="minor"
        )
        ReviewError.objects.filter(pk=old_err.pk).update(created_at=timezone.now() - timedelta(days=20))

        qc1_mine = self.qc1.get(self.f.url("qc1-summary/?period=week")).data
        other_mine = self.f.client(other_qc1).get(self.f.url("qc1-summary/?period=week")).data

        self.assertEqual(qc1_mine["stats"]["assigned"], 0)
        self.assertEqual(qc1_mine["stats"]["pool_pending"], 1)
        self.assertEqual(qc1_mine["stats"]["pending"], 1)
        self.assertEqual(qc1_mine["qc2_escape_errors"], 1)
        self.assertEqual(qc1_mine["escaped_jobs"], 1)
        self.assertEqual(other_mine["qc2_escape_errors"], 0)
        self.assertEqual(other_mine["escaped_jobs"], 0)

        # scope=project: pool chưa giao KHÔNG bị tính vào assigned, và job thuộc batch khoá bị loại khỏi pending
        pm_proj_before = self.pm.get(self.f.url("qc1-summary/?period=week")).data
        self.assertEqual(pm_proj_before["stats"]["assigned"], 0)
        self.assertEqual(pm_proj_before["stats"]["pool_pending"], 1)
        self.assertEqual(pm_proj_before["stats"]["pending"], 1)

        self.f.job(status=JobStatus.PENDING_QC1, annotator=self.f.ann1, qc1_reviewer=other_qc1)
        pm_proj_after = self.pm.get(self.f.url("qc1-summary/?period=week")).data
        self.assertEqual(pm_proj_after["stats"]["assigned"], 1)
        self.assertEqual(pm_proj_after["stats"]["pool_pending"], 1)
        self.assertEqual(pm_proj_after["stats"]["pending"], 2)

    def test_team_ranking_ranks_zero_output_below_real_output_and_excludes_voided_errors(self) -> None:
        t_zero = Team.objects.create(project=self.f.project, name="Team Zero")
        t_real = Team.objects.create(project=self.f.project, name="Team Real")
        TeamMember.objects.create(team=t_zero, user=self.f.ann1)
        TeamMember.objects.create(team=t_real, user=self.f.ann2)

        done_job = self.f.job(
            status=JobStatus.APPROVED, annotator=self.f.ann2, object_count=200, rework_round=1, total_rework_rounds=1
        )
        self.f.job(status=JobStatus.PENDING_ANNOTATION, annotator=self.f.ann2, object_count=100)
        ReviewError.objects.create(
            job=done_job, stage=ReviewStage.QC2, rework_round=0, category=self.f.category, severity="minor", is_voided=True
        )

        res = self.pm.get(self.f.url("team-ranking/"))
        self.assertEqual(res.status_code, 200, res.data)
        rows = res.data["rows"]
        self.assertEqual([r["team"]["name"] for r in rows], ["Team Real", "Team Zero"])
        self.assertEqual([r["rank"] for r in rows], [1, 2])
        self.assertEqual(rows[0]["rework_rate"], 50.0)
        self.assertEqual(rows[0]["qc2_errors"], 0)

    def test_invalid_date_range_query_returns_400(self) -> None:
        self.assertEqual(self.pm.get(self.f.url("overview/?date_from=invalid")).status_code, 400)
        self.assertEqual(
            self.pm.get(self.f.url("overview/?date_from=2026-11-27&date_to=2026-11-20")).status_code,
            400,
        )

    def test_analytics_permissions_live_cl_metrics_qc1_missed_fail_only_and_kpi_scaling(self) -> None:
        # 403 RBAC isolation checks
        self.assertEqual(self.ann1.get(self.f.url("team-ranking/")).status_code, 403)
        self.assertEqual(self.ann1.get(self.f.url("member-performance/")).status_code, 403)
        self.assertEqual(self.ann1.get(self.f.url("qc2-summary/")).status_code, 403)

        # Scaling kpi_qc1_target & kpi_qc2_target by active reviewer count when scope=project
        self.f.project.kpi_qc1_target = 5
        self.f.project.kpi_qc2_target = 3
        self.f.project.save(update_fields=["kpi_qc1_target", "kpi_qc2_target"])
        make_user("qc1_extra", Role.QC1, project=self.f.project)
        make_user("qc2_extra", Role.QC2, project=self.f.project)
        self.assertEqual(self.pm.get(self.f.url("qc1-summary/?scope=project")).data["kpi_target"], 10)
        self.assertEqual(self.pm.get(self.f.url("qc2-summary/?scope=project")).data["kpi_target"], 6)

        # CL02 / CL05 / CL11 live computation from AuditSample.checked_object_count and FAIL-only qc1_missed_errors
        job_cvat = self.f.job(status=JobStatus.PENDING_QC2, annotator=self.f.ann1, frame_count=10, cvat_job_id=8801)
        sample = ensure_qc2_sample(job_cvat)
        assert sample is not None
        sf0, sf1 = sample.frames[0], sample.frames[1]
        self.assertEqual(
            self.qc2.post(
                self.f.url(f"audit-samples/{sample.id}/reject/"),
                {
                    "errors": [
                        {"category": self.f.category.id, "frame_number": sf0, "cvat_object_id": 11, "severity": "major", "verdict": "fail"},
                        {"category": self.f.category.id, "frame_number": sf1, "cvat_object_id": 12, "severity": "minor", "verdict": "edge"},
                    ]
                },
                format="json",
            ).status_code,
            200,
        )
        AuditSample.objects.filter(pk=sample.pk).update(checked_object_count=10)

        qc2_sum = self.qc2.get(self.f.url("qc2-summary/?scope=mine")).data
        self.assertEqual(qc2_sum["qc1_missed_errors"], 1)
        self.assertEqual(qc2_sum["quality_cl"]["status"], "ok")
        self.assertEqual(qc2_sum["quality_cl"]["value"], 90.0)
        self.assertEqual(qc2_sum["edge_rate"]["value"], 10.0)
        self.assertEqual(qc2_sum["defect_error_rate"]["value"], 10.0)
        self.assertEqual(qc2_sum["defect_rate_by_severity"]["value"]["major"], 10.0)
        self.assertEqual(qc2_sum["defect_rate_by_severity"]["value"]["minor"], 0.0)

        ov = self.pm.get(self.f.url("overview/")).data
        self.assertEqual(ov["metrics"]["quality_cl"]["status"], "ok")
        self.assertEqual(ov["metrics"]["quality_cl"]["value"], 90.0)
        self.assertEqual(ov["metrics"]["edge_rate"]["value"], 10.0)
        self.assertEqual(ov["metrics"]["defect_error_rate"]["value"], 10.0)


class KpiCompletionTests(TestCase):
    def setUp(self) -> None:
        self.f = ProjectFixture()
        self.pm = self.f.client(self.f.pm)
        self.qc1 = self.f.client(self.f.qc1)
        self.qc2 = self.f.client(self.f.qc2)
        self.ann1 = self.f.client(self.f.ann1)

    def test_cl05_max_severity_and_fail_overrides_edge(self) -> None:
        job = self.f.job(status=JobStatus.PENDING_QC2, annotator=self.f.ann1, frame_count=5, cvat_job_id=9001)
        sample = ensure_qc2_sample(job)
        assert sample is not None
        sample.result = AuditSample.Result.REJECT
        sample.checked_object_count = 10
        sample.reviewed_by = self.f.qc2
        sample.reviewed_at = timezone.now()
        sample.save(update_fields=["result", "checked_object_count", "reviewed_by", "reviewed_at"])

        sf = sample.frames[0]
        ReviewError.objects.create(
            job=job,
            audit_sample=sample,
            stage=ReviewStage.QC2,
            rework_round=0,
            category=self.f.category,
            frame_number=sf,
            cvat_object_id=11,
            severity=Severity.MAJOR,
            verdict=ErrorVerdict.FAIL,
        )
        ReviewError.objects.create(
            job=job,
            audit_sample=sample,
            stage=ReviewStage.QC2,
            rework_round=0,
            category=self.f.category,
            frame_number=sf,
            cvat_object_id=11,
            severity=Severity.CRITICAL,
            verdict=ErrorVerdict.FAIL,
        )
        ReviewError.objects.create(
            job=job,
            audit_sample=sample,
            stage=ReviewStage.QC2,
            rework_round=0,
            category=self.f.category,
            frame_number=sf,
            cvat_object_id=11,
            severity=Severity.MINOR,
            verdict=ErrorVerdict.EDGE,
        )

        ov = self.pm.get(self.f.url("overview/")).data
        self.assertEqual(ov["metrics"]["defect_rate_by_severity"]["value"]["critical"], 10.0)
        self.assertEqual(ov["metrics"]["defect_rate_by_severity"]["value"]["major"], 0.0)
        self.assertEqual(ov["metrics"]["edge_rate"]["value"], 0.0)
        self.assertEqual(ov["metrics"]["defect_error_rate"]["value"], 10.0)
        self.assertEqual(ov["metrics"]["quality_cl"]["value"], 90.0)

    def test_zero_checked_object_count_with_missing_object_fail(self) -> None:
        job = self.f.job(status=JobStatus.PENDING_QC2, annotator=self.f.ann1, frame_count=5, cvat_job_id=9002)
        sample = ensure_qc2_sample(job)
        assert sample is not None
        sample.result = AuditSample.Result.REJECT
        sample.checked_object_count = 0
        sample.reviewed_by = self.f.qc2
        sample.reviewed_at = timezone.now()
        sample.save(update_fields=["result", "checked_object_count", "reviewed_by", "reviewed_at"])

        ReviewError.objects.create(
            job=job,
            audit_sample=sample,
            stage=ReviewStage.QC2,
            rework_round=0,
            category=self.f.category,
            frame_number=1,
            cvat_object_id=None,
            is_missing_object=True,
            severity=Severity.MAJOR,
            verdict=ErrorVerdict.FAIL,
        )

        ov = self.pm.get(self.f.url("overview/")).data
        self.assertEqual(ov["metrics"]["defect_error_rate"]["status"], "ok")
        self.assertEqual(ov["metrics"]["defect_error_rate"]["value"], 100.0)
        self.assertEqual(ov["metrics"]["quality_cl"]["value"], 0.0)

    def test_kpi05_06_11_and_overview_permissions(self) -> None:
        self.assertEqual(self.qc1.get(self.f.url("overview/")).status_code, 403)

        ov_unconf = self.pm.get(self.f.url("overview/?period=day")).data
        self.assertEqual(ov_unconf["metrics"]["kpi_compliance_rate"]["status"], "pending_definition")

        self.f.project.kpi_annotation_target = 100
        self.f.project.kpi_qc1_target = None
        self.f.project.kpi_qc2_target = None
        self.f.project.save(update_fields=["kpi_annotation_target", "kpi_qc1_target", "kpi_qc2_target"])

        j1 = self.f.job(status=JobStatus.ANNOTATING, annotator=self.f.ann1)
        j2 = self.f.job(status=JobStatus.ANNOTATING, annotator=self.f.ann2)
        now = timezone.now()
        record_daily_output(
            job=j1, user=self.f.ann1, object_count=120, is_rework=False, rework_round=0, source=DailyOutputRecord.Source.SUBMIT, at=now
        )
        record_daily_output(
            job=j2, user=self.f.ann2, object_count=30, is_rework=False, rework_round=0, source=DailyOutputRecord.Source.SUBMIT, at=now
        )

        ov = self.pm.get(self.f.url("overview/?period=day")).data
        comp = ov["metrics"]["kpi_compliance_rate"]
        self.assertEqual(comp["value"], 50.0)
        self.assertEqual(comp["evaluated"], 2)
        self.assertEqual(comp["workdays"], 1)

        under = ov["metrics"]["under_threshold_rate"]
        self.assertEqual(under["value"], 50.0)
        watchlist = ov["under_threshold_members"]
        self.assertEqual(len(watchlist), 1)
        self.assertEqual(watchlist[0]["user"]["id"], self.f.ann2.id)
        self.assertEqual(watchlist[0]["achievement_pct"], 30.0)

        ann_target = ov["kpi_targets"]["annotator"]
        self.assertEqual(ann_target["target_total"], 200)
        self.assertEqual(ann_target["actual_total"], 150)
        self.assertEqual(ann_target["achievement_pct"], 75.0)

    def test_rw03_avg_rework_rounds(self) -> None:
        self.f.job(status=JobStatus.APPROVED, annotator=self.f.ann1, total_rework_rounds=2, rework_round=2)
        self.f.job(status=JobStatus.APPROVED, annotator=self.f.ann1, total_rework_rounds=0, rework_round=0)

        ov = self.pm.get(self.f.url("overview/")).data
        self.assertEqual(ov["metrics"]["avg_rework_rounds"]["value"], 1.0)
        dash = self.ann1.get(self.f.url("annotator/dashboard/")).data
        self.assertEqual(dash["avg_rework_rounds"]["value"], 1.0)

    def test_workflow_timings_rw06_ns07_ns08(self) -> None:
        now = timezone.now()
        job = self.f.job(
            status=JobStatus.PENDING_QC2,
            annotator=self.f.ann1,
            frame_count=5,
            cvat_job_id=9003,
        )

        events = [
            ("job.assign", self.f.pm, {"annotator": self.f.ann1.pk}, now - timedelta(hours=10)),
            ("qc1.reject", self.f.qc1, {"status": JobStatus.REWORK}, now - timedelta(hours=5)),
            ("job.status", self.f.ann1, {"status": JobStatus.PENDING_QC1}, now - timedelta(hours=2)),
            ("qc1.start", self.f.qc1, {"status": JobStatus.QC1_REVIEWING}, now - timedelta(hours=1)),
            ("qc2.pass", self.f.qc2, {"status": JobStatus.APPROVED}, now),
        ]
        for action, actor, after, ts in events:
            log = ActivityLog.record(
                project=self.f.project,
                actor=actor,
                action=action,
                target=job,
                job=job,
                after=after,
            )
            ActivityLog.objects.filter(pk=log.pk).update(created_at=ts)

        sample = ensure_qc2_sample(job)
        assert sample is not None
        AuditSample.objects.filter(pk=sample.pk).update(
            created_at=now - timedelta(hours=3),
            reviewed_at=now - timedelta(hours=1),
            reviewed_by=self.f.qc2,
            result=AuditSample.Result.PASS,
        )
        Job.objects.filter(pk=job.pk).update(status=JobStatus.APPROVED)

        ov = self.pm.get(self.f.url("overview/?period=week")).data
        self.assertEqual(ov["metrics"]["avg_rework_hours"]["value"], 3.0)
        self.assertEqual(ov["metrics"]["end_to_end_cycle_hours"]["value"], 10.0)
        step_wait = ov["workflow_timings"]["step_wait"]
        self.assertEqual(step_wait["annotation_to_qc1"]["median_hours"], 1.0)
        self.assertEqual(step_wait["qc2_review"]["median_hours"], 2.0)

        ann_analytics = self.ann1.get(self.f.url("annotator/analytics/?range=7d")).data
        self.assertEqual(ann_analytics["rework_cycle"]["mean_hours"], 3.0)
        self.assertNotIn("recent", ann_analytics["rework_cycle"])

    def test_cl12_quality_gate_states_and_open_critical_errors(self) -> None:
        ov0 = self.pm.get(self.f.url("overview/")).data
        self.assertEqual(ov0["quality_gate"]["status"], "unconfigured")

        self.f.project.quality_cl_threshold = Decimal("95.00")
        self.f.project.defect_rate_threshold = Decimal("5.00")
        self.f.project.save(update_fields=["quality_cl_threshold", "defect_rate_threshold"])

        ov_pending = self.pm.get(self.f.url("overview/")).data
        self.assertEqual(ov_pending["quality_gate"]["status"], "pending")

        job = self.f.job(status=JobStatus.PENDING_QC2, annotator=self.f.ann1, frame_count=5, cvat_job_id=9004)
        sample = ensure_qc2_sample(job)
        assert sample is not None
        sample.result = AuditSample.Result.REJECT
        sample.checked_object_count = 10
        sample.reviewed_by = self.f.qc2
        sample.reviewed_at = timezone.now()
        sample.save(update_fields=["result", "checked_object_count", "reviewed_by", "reviewed_at"])
        ReviewError.objects.create(
            job=job,
            audit_sample=sample,
            stage=ReviewStage.QC2,
            rework_round=0,
            category=self.f.category,
            frame_number=sample.frames[0],
            cvat_object_id=1,
            severity=Severity.MAJOR,
            verdict=ErrorVerdict.FAIL,
        )

        ov_fail = self.pm.get(self.f.url("overview/")).data
        self.assertEqual(ov_fail["quality_gate"]["status"], "fail")
        codes = {r["code"] for r in ov_fail["quality_gate"]["reasons"]}
        self.assertIn("quality_cl_below_threshold", codes)
        self.assertIn("defect_rate_above_threshold", codes)

        rework_job = self.f.job(status=JobStatus.REWORK, annotator=self.f.ann1, rework_round=1, total_rework_rounds=1)
        ReviewError.objects.create(
            job=rework_job,
            stage=ReviewStage.QC1,
            rework_round=0,
            category=self.f.category,
            severity=Severity.CRITICAL,
            verdict=ErrorVerdict.FAIL,
        )
        ov_crit = self.pm.get(self.f.url("overview/")).data
        crit_codes = {r["code"] for r in ov_crit["quality_gate"]["reasons"]}
        self.assertIn("open_critical_errors", crit_codes)
        self.assertEqual(ov_crit["quality_gate"]["open_critical_errors"], 1)

    def test_cl12_reconciles_latest_sample_healing_and_critical_parity(self) -> None:
        from analytics.kpi import evaluate_single_batch_cl12

        now = timezone.now()
        self.f.project.quality_cl_threshold = Decimal("95.00")
        self.f.project.defect_rate_threshold = Decimal("5.00")
        self.f.project.save(update_fields=["quality_cl_threshold", "defect_rate_threshold"])

        # Round 0 fails (90% CL, 10% defect) -> both overview and batch CL12 fail.
        job = self.f.job(status=JobStatus.PENDING_QC2, annotator=self.f.ann1, frame_count=5, cvat_job_id=9010)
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
            severity=Severity.CRITICAL,
            verdict=ErrorVerdict.FAIL,
        )

        # Round 1 rework passes clean (100% CL, 0% defect) -> heals BOTH overview and batch CL12.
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

        ov_healed = self.pm.get(self.f.url("overview/")).data
        batch_healed = evaluate_single_batch_cl12(self.f.project, self.f.batch.id)
        self.assertEqual(ov_healed["metrics"]["quality_cl"]["value"], 100.0)
        self.assertEqual(ov_healed["quality_gate"]["status"], "pass")
        self.assertEqual(ov_healed["quality_gate"]["open_critical_errors"], 0)
        self.assertEqual(batch_healed["status"], "pass")
        self.assertEqual(batch_healed["open_critical_errors"], 0)

        # Latest sample critical error on an APPROVED job fails BOTH overview and batch CL12.
        ReviewError.objects.create(
            job=job,
            audit_sample=s1,
            stage=ReviewStage.QC2,
            rework_round=1,
            category=self.f.category,
            frame_number=s1.frames[0],
            cvat_object_id=2,
            severity=Severity.CRITICAL,
            verdict=ErrorVerdict.FAIL,
        )
        ov_latest_crit = self.pm.get(self.f.url("overview/")).data
        batch_latest_crit = evaluate_single_batch_cl12(self.f.project, self.f.batch.id)
        self.assertEqual(ov_latest_crit["quality_gate"]["status"], "fail")
        self.assertEqual(ov_latest_crit["quality_gate"]["open_critical_errors"], 1)
        self.assertEqual(batch_latest_crit["status"], "fail")
        self.assertEqual(batch_latest_crit["open_critical_errors"], 1)

        # Delivered jobs no longer count as open critical errors on overview.
        job.status = JobStatus.DELIVERED
        job.save(update_fields=["status"])
        ov_delivered = self.pm.get(self.f.url("overview/")).data
        self.assertEqual(ov_delivered["quality_gate"]["open_critical_errors"], 0)

    def test_qc1_summary_counts_cvat_synced_decisions(self) -> None:
        job = self.f.job(status=JobStatus.QC1_PASSED, annotator=self.f.ann1, qc1_reviewer=self.f.qc1)
        ActivityLog.record(
            project=self.f.project,
            actor=self.f.qc1,
            action="job.status",
            target=job,
            job=job,
            after={"status": JobStatus.QC1_PASSED, "event": "qc1.pass"},
        )

        proj_res = self.pm.get(self.f.url("qc1-summary/?scope=project")).data
        self.assertEqual(proj_res["stats"]["passed"], 1)
        mine_res = self.qc1.get(self.f.url("qc1-summary/?scope=mine")).data
        self.assertEqual(mine_res["stats"]["passed"], 1)

    def test_qc2_summary_dh06_on_time_stats(self) -> None:
        now = timezone.now()
        job = self.f.job(
            status=JobStatus.PENDING_QC2,
            annotator=self.f.ann1,
            deadline=now + timedelta(hours=4),
            frame_count=5,
            cvat_job_id=9005,
        )
        sample = ensure_qc2_sample(job)
        assert sample is not None
        sample.result = AuditSample.Result.PASS
        sample.reviewed_by = self.f.qc2
        sample.reviewed_at = now
        sample.save(update_fields=["result", "reviewed_by", "reviewed_at"])
        Job.objects.filter(pk=job.pk).update(status=JobStatus.APPROVED)

        res = self.qc2.get(self.f.url("qc2-summary/?scope=mine")).data
        self.assertEqual(res["on_time_count"], 1)
        self.assertEqual(res["on_time_total"], 1)
        self.assertEqual(res["on_time_pct"], 100.0)

    def test_team_ranking_optional_period_kpi_fields(self) -> None:
        team = Team.objects.create(project=self.f.project, name="Team Alpha")
        TeamMember.objects.create(team=team, user=self.f.ann1)
        self.f.project.kpi_annotation_target = 100
        self.f.project.save(update_fields=["kpi_annotation_target"])

        j = self.f.job(status=JobStatus.APPROVED, annotator=self.f.ann1, object_count=50)
        record_daily_output(
            job=j,
            user=self.f.ann1,
            object_count=50,
            is_rework=False,
            rework_round=0,
            source=DailyOutputRecord.Source.SUBMIT,
            at=timezone.now(),
        )

        no_period = self.pm.get(self.f.url("team-ranking/")).data
        self.assertIsNone(no_period["period"])
        self.assertIsNone(no_period["workdays"])
        self.assertIsNone(no_period["rows"][0]["kpi_target"])
        self.assertIsNone(no_period["rows"][0]["kpi_achievement_pct"])

        with_period = self.pm.get(self.f.url("team-ranking/?period=day")).data
        self.assertEqual(with_period["period"], "day")
        self.assertEqual(with_period["workdays"], 1)
        self.assertEqual(with_period["rows"][0]["period_objects"], 50)
        self.assertEqual(with_period["rows"][0]["kpi_target"], 100)
        self.assertEqual(with_period["rows"][0]["kpi_achievement_pct"], 50.0)

        members_with_period = self.pm.get(self.f.url("member-performance/?period=day")).data
        ann1_row = next(r for r in members_with_period if r["user"]["id"] == self.f.ann1.id)
        self.assertEqual(ann1_row["kpi_target"], 100)
        self.assertEqual(ann1_row["kpi_achievement_pct"], 50.0)

    def test_overview_freshness_last_cvat_sync_at(self) -> None:
        now = timezone.now()
        self.f.project.cvat_synced_at = now
        self.f.project.save(update_fields=["cvat_synced_at"])

        ov = self.pm.get(self.f.url("overview/")).data
        self.assertIsNotNone(ov["freshness"]["last_cvat_sync_at"])

    def test_cl13_full_flow_fpy(self) -> None:
        self.f.job(status=JobStatus.APPROVED, annotator=self.f.ann1, total_rework_rounds=0, rework_round=0)
        self.f.job(status=JobStatus.APPROVED, annotator=self.f.ann1, total_rework_rounds=1, rework_round=1)

        ov = self.pm.get(self.f.url("overview/")).data
        fpy = ov["metrics"]["full_flow_fpy"]
        self.assertEqual(fpy["value"], 50.0)
        self.assertEqual(fpy["total"], 2)
        self.assertEqual(fpy["passed"], 1)

    def test_db01_recent_completion_rate(self) -> None:
        now = timezone.now()
        j1 = self.f.job(status=JobStatus.APPROVED, annotator=self.f.ann1)
        j2 = self.f.job(status=JobStatus.APPROVED, annotator=self.f.ann1)
        j3 = self.f.job(status=JobStatus.APPROVED, annotator=self.f.ann1)

        l1 = ActivityLog.record(project=self.f.project, actor=self.f.qc2, action="qc2.pass", target=j1, job=j1)
        l2 = ActivityLog.record(project=self.f.project, actor=self.f.qc2, action="qc2.pass", target=j2, job=j2)
        l3 = ActivityLog.record(project=self.f.project, actor=self.f.qc2, action="qc2.pass", target=j3, job=j3)
        ActivityLog.objects.filter(pk=l1.pk).update(created_at=now)
        ActivityLog.objects.filter(pk=l2.pk).update(created_at=now)
        ActivityLog.objects.filter(pk=l3.pk).update(created_at=now - timedelta(days=20))

        ov = self.pm.get(self.f.url("overview/")).data
        rcr = ov["metrics"]["recent_completion_rate"]
        self.assertEqual(rcr["completed"], 2)
        self.assertEqual(rcr["window_days"], 14)
        self.assertEqual(rcr["value"], round(2 / rcr["workdays"], 2))

    def test_annotator_cross_midnight_session_prorates_measured_objects(self) -> None:
        from datetime import datetime
        from datetime import time as dt_time

        from accounts.datetime_utils import app_timezone, local_date

        tz = app_timezone()
        today = local_date(timezone.now())
        yesterday = today - timedelta(days=1)
        start_ts = datetime.combine(yesterday, dt_time(23, 0), tzinfo=tz)
        submit_ts = datetime.combine(today, dt_time(1, 0), tzinfo=tz)

        job = self.f.job(status=JobStatus.PENDING_QC1, annotator=self.f.ann1, object_count=100)
        l_start = ActivityLog.record(
            project=self.f.project,
            actor=self.f.ann1,
            action="job.status",
            target=job,
            job=job,
            after={"status": JobStatus.ANNOTATING},
        )
        l_sub = ActivityLog.record(
            project=self.f.project,
            actor=self.f.ann1,
            action="job.status",
            target=job,
            job=job,
            after={"status": JobStatus.PENDING_QC1, "event": "annotator.submit", "rework_round": 0},
        )
        ActivityLog.objects.filter(pk=l_start.pk).update(created_at=start_ts)
        ActivityLog.objects.filter(pk=l_sub.pk).update(created_at=submit_ts)
        record_daily_output(
            job=job,
            user=self.f.ann1,
            object_count=100,
            is_rework=False,
            rework_round=0,
            source=DailyOutputRecord.Source.SUBMIT,
            at=submit_ts,
        )

        res = self.ann1.get(self.f.url("annotator/analytics/?range=7d")).data
        by_day = {row["date"]: row for row in res["daily_productivity"]}
        self.assertEqual(by_day[yesterday.isoformat()]["first_pass_per_hour"], 50.0)
        self.assertEqual(by_day[today.isoformat()]["first_pass_per_hour"], 50.0)
        self.assertEqual(res["avg_productivity"]["measured_objects"], 100)

    def test_workflow_timings_end_to_end_real_http_endpoints(self) -> None:
        now = timezone.now()
        job = Job.objects.create(
            project=self.f.project,
            dataset=self.f.dataset,
            batch=self.f.batch,
            name="J_E2E",
            status=JobStatus.PENDING_ANNOTATION,
            annotator=None,
            frame_count=5,
        )

        def at(hours_ago: int):
            return patch("django.utils.timezone.now", return_value=now - timedelta(hours=hours_ago))

        with at(12):
            r = self.ann1.post(self.f.url("annotator/jobs/claim/"), {}, format="json")
            self.assertEqual(r.status_code, 200, r.data)
            self.assertEqual(r.data["id"], job.id)
        with at(11):
            self.assertEqual(self.ann1.post(self.f.url(f"annotator/jobs/{job.id}/start/"), {}, format="json").status_code, 200)
            self.assertEqual(self.ann1.post(self.f.url(f"annotator/jobs/{job.id}/submit/"), {}, format="json").status_code, 200)
        with at(9):
            self.assertEqual(
                self.qc1.post(
                    self.f.url(f"qc1/jobs/{job.id}/reject/"),
                    {"errors": [{"category": self.f.category.id, "description": "err1"}]},
                    format="json",
                ).status_code,
                200,
            )
        with at(6):
            self.assertEqual(self.ann1.post(self.f.url(f"annotator/jobs/{job.id}/start/"), {}, format="json").status_code, 200)
            self.assertEqual(self.ann1.post(self.f.url(f"annotator/jobs/{job.id}/submit/"), {}, format="json").status_code, 200)
        with at(5):
            self.assertEqual(self.qc1.post(self.f.url(f"qc1/jobs/{job.id}/pass/"), {}, format="json").status_code, 200)
        with at(4):
            self.assertEqual(
                self.pm.post(self.f.url(f"batches/{self.f.batch.id}/confirm-qc2/"), {}, format="json").status_code,
                200,
            )
        s1 = AuditSample.objects.get(job=job, result=AuditSample.Result.PENDING)
        AuditSample.objects.filter(pk=s1.pk).update(created_at=now - timedelta(hours=4))
        with at(3):
            self.assertEqual(
                self.qc2.post(
                    self.f.url(f"audit-samples/{s1.id}/reject/"),
                    {"errors": [{"category": self.f.category.id, "frame_number": s1.frames[0]}]},
                    format="json",
                ).status_code,
                200,
            )
        with at(2):
            self.assertEqual(self.ann1.post(self.f.url(f"annotator/jobs/{job.id}/start/"), {}, format="json").status_code, 200)
            self.assertEqual(self.ann1.post(self.f.url(f"annotator/jobs/{job.id}/submit/"), {}, format="json").status_code, 200)
        with at(1):
            self.assertEqual(self.qc1.post(self.f.url(f"qc1/jobs/{job.id}/pass/"), {}, format="json").status_code, 200)
        s2 = AuditSample.objects.get(job=job, result=AuditSample.Result.PENDING)
        AuditSample.objects.filter(pk=s2.pk).update(created_at=now - timedelta(hours=1))
        with at(0):
            self.assertEqual(self.qc2.post(self.f.url(f"audit-samples/{s2.id}/pass/"), {}, format="json").status_code, 200)
            ov = self.pm.get(self.f.url("overview/?period=week")).data
            ann = self.ann1.get(self.f.url("annotator/analytics/?range=7d")).data

        # RW05/RW06: QC1 rework (9h->6h = 3h) + QC2 rework (3h->2h = 1h) => mean 2.0h, median 2.0h, count 2
        self.assertEqual(ov["metrics"]["avg_rework_hours"]["value"], 2.0)
        self.assertEqual(ov["metrics"]["avg_rework_hours"]["median_hours"], 2.0)
        self.assertEqual(ov["metrics"]["avg_rework_hours"]["count"], 2)
        self.assertEqual(ann["rework_cycle"], {"median_hours": 2.0, "mean_hours": 2.0, "count": 2})

        # NS07: annotation_to_qc1 = [2h, 1h, 1h] => median 1.0, count 3; qc1_passed_to_qc2 = [1h, 0h] => count 2; qc2_review = [1h, 1h] => median 1.0
        step_wait = ov["workflow_timings"]["step_wait"]
        self.assertEqual(step_wait["annotation_to_qc1"]["median_hours"], 1.0)
        self.assertEqual(step_wait["annotation_to_qc1"]["count"], 3)
        self.assertEqual(step_wait["qc1_passed_to_qc2"]["count"], 2)
        self.assertEqual(step_wait["qc2_review"]["median_hours"], 1.0)
        self.assertEqual(step_wait["qc2_review"]["count"], 2)

        # NS08: claim (-12h) -> qc2.pass (0h) = 12.0h
        self.assertEqual(ov["metrics"]["end_to_end_cycle_hours"]["value"], 12.0)
        self.assertEqual(ov["metrics"]["end_to_end_cycle_hours"]["count"], 1)

    def test_annotator_rework_cycle_query_scoping_and_out_of_window_samples(self) -> None:
        from analytics.kpi import annotator_rework_cycle, workflow_timings

        now = timezone.now()
        since = now - timedelta(days=7)

        # Noise belonging to ann2 + historical AuditSample outside [since, until]
        j2 = self.f.job(status=JobStatus.PENDING_QC2, annotator=self.f.ann2, frame_count=5, cvat_job_id=9020)
        l_rej = ActivityLog.record(
            project=self.f.project, actor=self.f.qc1, action="qc1.reject", target=j2, job=j2, after={"status": JobStatus.REWORK}
        )
        l_sub = ActivityLog.record(
            project=self.f.project, actor=self.f.ann2, action="job.status", target=j2, job=j2, after={"status": JobStatus.PENDING_QC1}
        )
        ActivityLog.objects.filter(pk=l_rej.pk).update(created_at=now - timedelta(hours=5))
        ActivityLog.objects.filter(pk=l_sub.pk).update(created_at=now - timedelta(hours=2))

        old_sample = ensure_qc2_sample(j2)
        assert old_sample is not None
        AuditSample.objects.filter(pk=old_sample.pk).update(
            created_at=now - timedelta(days=30),
            reviewed_at=now - timedelta(days=29),
            reviewed_by=self.f.qc2,
            result=AuditSample.Result.PASS,
        )

        # ann1 has no submissions in window -> short-circuits in exactly 1 query without scanning other jobs or AuditSample
        with self.assertNumQueries(1):
            empty_rc = annotator_rework_cycle(self.f.project, self.f.ann1, since, now)
        self.assertEqual(empty_rc, {"median_hours": None, "mean_hours": None, "count": 0})

        # ann2 has 1 rework submission -> 2 queries total (distinct job_ids + scoped ActivityLog), zero AuditSample queries
        with self.assertNumQueries(2):
            ann2_rc = annotator_rework_cycle(self.f.project, self.f.ann2, since, now)
        self.assertEqual(ann2_rc, {"median_hours": 3.0, "mean_hours": 3.0, "count": 1})

        # Out-of-window AuditSample is excluded by the bounded DB filter
        timings = workflow_timings(self.f.project, since, now)
        self.assertEqual(timings["step_wait"]["qc2_review"]["count"], 0)

    def test_member_kpi_custom_date_range_workdays_and_pm_not_implied_as_qc2(self) -> None:
        from accounts.datetime_utils import app_timezone

        tz = app_timezone()
        # 2026-11-23 (Mon) .. 2026-11-29 (Sun) = 7 calendar days -> 6 Mon-Sat workdays
        mid_ts = datetime(2026, 11, 25, 10, 0, tzinfo=tz)

        self.f.project.kpi_annotation_target = 10
        self.f.project.kpi_qc1_target = 1
        self.f.project.kpi_qc2_target = 1
        self.f.project.save(update_fields=["kpi_annotation_target", "kpi_qc1_target", "kpi_qc2_target"])

        # Give qc1 6 decisions (meets 1*6=6) and qc2 6 reviewed samples (meets 1*6=6); pm reviews 1 sample but is NOT direct QC2
        for idx in range(6):
            j = self.f.job(status=JobStatus.PENDING_QC2, annotator=self.f.ann1, frame_count=3, cvat_job_id=9100 + idx)
            log = ActivityLog.record(
                project=self.f.project,
                actor=self.f.qc1,
                action="qc1.pass",
                target=j,
                job=j,
                after={"status": JobStatus.QC1_PASSED},
            )
            ActivityLog.objects.filter(pk=log.pk).update(created_at=mid_ts)
            s = ensure_qc2_sample(j)
            assert s is not None
            AuditSample.objects.filter(pk=s.pk).update(
                result=AuditSample.Result.PASS,
                reviewed_by=self.f.qc2,
                reviewed_at=mid_ts,
            )

        pm_job = self.f.job(status=JobStatus.PENDING_QC2, annotator=self.f.ann2, frame_count=3, cvat_job_id=9199)
        pm_sample = ensure_qc2_sample(pm_job)
        assert pm_sample is not None
        AuditSample.objects.filter(pk=pm_sample.pk).update(
            result=AuditSample.Result.PASS,
            reviewed_by=self.f.pm,
            reviewed_at=mid_ts,
        )

        ov = self.pm.get(self.f.url("overview/?date_from=2026-11-23&date_to=2026-11-29")).data
        comp = ov["metrics"]["kpi_compliance_rate"]
        self.assertEqual(comp["workdays"], 6)
        # 2 annotators (0/60) + 1 qc1 (6/6) + 1 direct qc2 (6/6) = 4 evaluated, 2 met (PM excluded from QC2)
        self.assertEqual(comp["evaluated"], 4)
        self.assertEqual(comp["met"], 2)
        self.assertEqual(comp["value"], 50.0)
        self.assertEqual(ov["kpi_targets"]["qc2"]["members"], 1)
        self.assertEqual(ov["kpi_targets"]["qc2"]["actual_total"], 6)
        self.assertEqual(ov["kpi_targets"]["qc1"]["members"], 1)
        self.assertEqual(ov["kpi_targets"]["qc1"]["actual_total"], 6)
        self.assertEqual(ov["kpi_targets"]["annotator"]["members"], 2)


class AnalyticsRegressionFixTests(TestCase):
    """Kiểm thử hồi quy: work_date 7/30 ngày, cross-midnight clamp, multi-day CVAT_SYNC, clamp CL02/CL11, DA03 và tối ưu query."""

    def setUp(self) -> None:
        self.f = ProjectFixture()
        self.pm = self.f.client(self.f.pm)
        self.qc1 = self.f.client(self.f.qc1)
        self.qc2 = self.f.client(self.f.qc2)
        self.ann1 = self.f.client(self.f.ann1)

    def test_output_date_bounds_exact_7_and_30_inclusive_days(self) -> None:
        from datetime import time as dt_time

        from accounts.datetime_utils import app_timezone, local_date

        tz = app_timezone()
        fixed_now = datetime(2026, 11, 29, 12, 0, tzinfo=tz)
        today = local_date(fixed_now)

        self.f.project.kpi_annotation_target = 10
        self.f.project.save(update_fields=["kpi_annotation_target"])
        team = Team.objects.create(project=self.f.project, name="Team Window")
        TeamMember.objects.create(team=team, user=self.f.ann1)

        job = self.f.job(status=JobStatus.APPROVED, annotator=self.f.ann1, object_count=500)
        # Day today - 7 (outside 7-day inclusive window [today-6 .. today], inside 30-day window)
        record_daily_output(
            job=job,
            user=self.f.ann1,
            object_count=50,
            is_rework=False,
            rework_round=0,
            source=DailyOutputRecord.Source.SUBMIT,
            at=datetime.combine(today - timedelta(days=7), dt_time(10, 0), tzinfo=tz),
        )
        # Day today - 6 (boundary day included in 7-day window)
        record_daily_output(
            job=job,
            user=self.f.ann1,
            object_count=40,
            is_rework=False,
            rework_round=0,
            source=DailyOutputRecord.Source.SUBMIT,
            at=datetime.combine(today - timedelta(days=6), dt_time(10, 0), tzinfo=tz),
        )
        # Day today - 30 (outside 30-day inclusive window [today-29 .. today])
        record_daily_output(
            job=job,
            user=self.f.ann1,
            object_count=100,
            is_rework=False,
            rework_round=0,
            source=DailyOutputRecord.Source.SUBMIT,
            at=datetime.combine(today - timedelta(days=30), dt_time(10, 0), tzinfo=tz),
        )
        # Day today - 29 (boundary day included in 30-day window)
        record_daily_output(
            job=job,
            user=self.f.ann1,
            object_count=30,
            is_rework=False,
            rework_round=0,
            source=DailyOutputRecord.Source.SUBMIT,
            at=datetime.combine(today - timedelta(days=29), dt_time(10, 0), tzinfo=tz),
        )

        with patch("django.utils.timezone.now", return_value=fixed_now):
            ov_w = self.pm.get(self.f.url("overview/?period=week")).data
            self.assertEqual(ov_w["kpi_targets"]["annotator"]["actual_total"], 40)

            ov_m = self.pm.get(self.f.url("overview/?period=month")).data
            self.assertEqual(ov_m["kpi_targets"]["annotator"]["actual_total"], 40 + 50 + 30)

            tr_w = self.pm.get(self.f.url("team-ranking/?period=week")).data
            self.assertEqual(tr_w["rows"][0]["period_objects"], 40)

            tr_m = self.pm.get(self.f.url("team-ranking/?period=month")).data
            self.assertEqual(tr_m["rows"][0]["period_objects"], 120)

            mp_w = self.pm.get(self.f.url("member-performance/?period=week")).data
            ann1_w = next(r for r in mp_w if r["user"]["id"] == self.f.ann1.id)
            self.assertEqual(ann1_w["period_objects"], 40)

            ov_d = self.pm.get(self.f.url("overview/?period=day")).data
            self.assertEqual(ov_d["kpi_targets"]["annotator"]["actual_total"], 0)

    def test_annotator_same_day_late_night_short_session_stays_within_submit_day(self) -> None:
        from datetime import time as dt_time

        from accounts.datetime_utils import app_timezone, local_date

        tz = app_timezone()
        fixed_now = datetime(2026, 11, 29, 23, 59, tzinfo=tz)
        today = local_date(fixed_now)

        # Earlier session on Day D: 23:30 -> 23:50 (20 mins)
        j1 = self.f.job(status=JobStatus.PENDING_QC1, annotator=self.f.ann1, object_count=60)
        l1_s = ActivityLog.record(
            project=self.f.project,
            actor=self.f.ann1,
            action="job.status",
            target=j1,
            job=j1,
            after={"status": JobStatus.ANNOTATING},
        )
        l1_e = ActivityLog.record(
            project=self.f.project,
            actor=self.f.ann1,
            action="job.status",
            target=j1,
            job=j1,
            after={"status": JobStatus.PENDING_QC1, "event": "annotator.submit", "rework_round": 0},
        )
        ActivityLog.objects.filter(pk=l1_s.pk).update(created_at=datetime.combine(today, dt_time(23, 30), tzinfo=tz))
        ActivityLog.objects.filter(pk=l1_e.pk).update(created_at=datetime.combine(today, dt_time(23, 50), tzinfo=tz))
        record_daily_output(
            job=j1,
            user=self.f.ann1,
            object_count=60,
            is_rework=False,
            rework_round=0,
            source=DailyOutputRecord.Source.SUBMIT,
            at=datetime.combine(today, dt_time(23, 50), tzinfo=tz),
        )

        # Short late-night session on Day D: 23:55 -> 23:57 (< 15m, must slide backward to [23:45, 24:00) on Day D)
        j2 = self.f.job(status=JobStatus.PENDING_QC1, annotator=self.f.ann1, object_count=90)
        l2_s = ActivityLog.record(
            project=self.f.project,
            actor=self.f.ann1,
            action="job.status",
            target=j2,
            job=j2,
            after={"status": JobStatus.ANNOTATING},
        )
        l2_e = ActivityLog.record(
            project=self.f.project,
            actor=self.f.ann1,
            action="job.status",
            target=j2,
            job=j2,
            after={"status": JobStatus.PENDING_QC1, "event": "annotator.submit", "rework_round": 0},
        )
        ActivityLog.objects.filter(pk=l2_s.pk).update(created_at=datetime.combine(today, dt_time(23, 55), tzinfo=tz))
        ActivityLog.objects.filter(pk=l2_e.pk).update(created_at=datetime.combine(today, dt_time(23, 57), tzinfo=tz))
        record_daily_output(
            job=j2,
            user=self.f.ann1,
            object_count=90,
            is_rework=False,
            rework_round=0,
            source=DailyOutputRecord.Source.SUBMIT,
            at=datetime.combine(today, dt_time(23, 57), tzinfo=tz),
        )

        with patch("django.utils.timezone.now", return_value=fixed_now):
            res = self.ann1.get(self.f.url("annotator/analytics/?range=7d")).data
        today_row = res["daily_productivity"][-1]
        # Merged [23:30, 23:50) + [23:45, 24:00) = 30 mins = 0.5h; zero loss of j2's 90 objects!
        self.assertEqual(today_row["hours"], 0.5)
        self.assertEqual(today_row["measured_objects"], 150)
        self.assertEqual(res["avg_productivity"]["measured_objects"], 150)

    def test_annotator_multiday_presubmit_cvat_sync_attributed_without_double_count(self) -> None:
        from datetime import time as dt_time

        from accounts.datetime_utils import app_timezone

        tz = app_timezone()
        day_d0 = datetime(2026, 11, 25, 10, 0, tzinfo=tz).date()
        day_d1 = datetime(2026, 11, 26, 10, 0, tzinfo=tz).date()
        day_d2 = datetime(2026, 11, 27, 10, 0, tzinfo=tz).date()
        fixed_now = datetime(2026, 11, 29, 12, 0, tzinfo=tz)

        # First-pass job: started D0 22:00 (CVAT_SYNC=80 on D0), submitted D1 02:00 (SUBMIT=20 on D1) -> 100 measured
        j_fp = self.f.job(status=JobStatus.PENDING_QC1, annotator=self.f.ann1, object_count=100)
        l_fp_s = ActivityLog.record(
            project=self.f.project,
            actor=self.f.ann1,
            action="job.status",
            target=j_fp,
            job=j_fp,
            after={"status": JobStatus.ANNOTATING},
        )
        l_fp_e = ActivityLog.record(
            project=self.f.project,
            actor=self.f.ann1,
            action="job.status",
            target=j_fp,
            job=j_fp,
            after={"status": JobStatus.PENDING_QC1, "event": "annotator.submit", "rework_round": 0},
        )
        ActivityLog.objects.filter(pk=l_fp_s.pk).update(created_at=datetime.combine(day_d0, dt_time(22, 0), tzinfo=tz))
        ActivityLog.objects.filter(pk=l_fp_e.pk).update(created_at=datetime.combine(day_d1, dt_time(2, 0), tzinfo=tz))
        record_daily_output(
            job=j_fp,
            user=self.f.ann1,
            object_count=80,
            is_rework=False,
            rework_round=0,
            source=DailyOutputRecord.Source.CVAT_SYNC,
            at=datetime.combine(day_d0, dt_time(23, 0), tzinfo=tz),
        )
        record_daily_output(
            job=j_fp,
            user=self.f.ann1,
            object_count=20,
            is_rework=False,
            rework_round=0,
            source=DailyOutputRecord.Source.SUBMIT,
            at=datetime.combine(day_d1, dt_time(2, 0), tzinfo=tz),
        )

        # Rework job: round 1 submitted on D1 (CVAT_SYNC=10 + SUBMIT=5), round 2 started D1 22:00 and submitted D2 02:00 (SUBMIT=15)
        j_rw = self.f.job(status=JobStatus.PENDING_QC1, annotator=self.f.ann1, rework_round=2, total_rework_rounds=2)
        l_rw1_s = ActivityLog.record(
            project=self.f.project,
            actor=self.f.ann1,
            action="job.status",
            target=j_rw,
            job=j_rw,
            after={"status": JobStatus.ANNOTATING},
        )
        l_rw1_e = ActivityLog.record(
            project=self.f.project,
            actor=self.f.ann1,
            action="job.status",
            target=j_rw,
            job=j_rw,
            after={"status": JobStatus.PENDING_QC1, "event": "annotator.resubmit", "rework_round": 1},
        )
        l_rw2_s = ActivityLog.record(
            project=self.f.project,
            actor=self.f.ann1,
            action="job.status",
            target=j_rw,
            job=j_rw,
            after={"status": JobStatus.ANNOTATING},
        )
        l_rw2_e = ActivityLog.record(
            project=self.f.project,
            actor=self.f.ann1,
            action="job.status",
            target=j_rw,
            job=j_rw,
            after={"status": JobStatus.PENDING_QC1, "event": "annotator.resubmit", "rework_round": 2},
        )
        ActivityLog.objects.filter(pk=l_rw1_s.pk).update(created_at=datetime.combine(day_d1, dt_time(9, 0), tzinfo=tz))
        ActivityLog.objects.filter(pk=l_rw1_e.pk).update(created_at=datetime.combine(day_d1, dt_time(10, 0), tzinfo=tz))
        ActivityLog.objects.filter(pk=l_rw2_s.pk).update(created_at=datetime.combine(day_d1, dt_time(22, 0), tzinfo=tz))
        ActivityLog.objects.filter(pk=l_rw2_e.pk).update(created_at=datetime.combine(day_d2, dt_time(2, 0), tzinfo=tz))
        record_daily_output(
            job=j_rw,
            user=self.f.ann1,
            object_count=10,
            is_rework=True,
            rework_round=1,
            source=DailyOutputRecord.Source.CVAT_SYNC,
            at=datetime.combine(day_d1, dt_time(9, 30), tzinfo=tz),
        )
        record_daily_output(
            job=j_rw,
            user=self.f.ann1,
            object_count=5,
            is_rework=True,
            rework_round=1,
            source=DailyOutputRecord.Source.SUBMIT,
            at=datetime.combine(day_d1, dt_time(10, 0), tzinfo=tz),
        )
        record_daily_output(
            job=j_rw,
            user=self.f.ann1,
            object_count=15,
            is_rework=True,
            rework_round=2,
            source=DailyOutputRecord.Source.SUBMIT,
            at=datetime.combine(day_d2, dt_time(2, 0), tzinfo=tz),
        )

        with patch("django.utils.timezone.now", return_value=fixed_now):
            res = self.ann1.get(self.f.url("annotator/analytics/?range=7d")).data
        by_day = {row["date"]: row for row in res["daily_productivity"]}
        # j_fp: 2h on D0 (50 measured, 25.0/h), 2h on D1 (50 measured, 25.0/h) -> total 100
        self.assertEqual(by_day[day_d0.isoformat()]["first_pass_per_hour"], 25.0)
        self.assertEqual(by_day[day_d1.isoformat()]["first_pass_per_hour"], 25.0)
        # Total measured across D0..D2 = 100 (j_fp) + 10 + 5 + 15 (j_rw, no double count of D1 CVAT_SYNC!) = 130
        self.assertEqual(res["avg_productivity"]["measured_objects"], 130)

    def test_cl02_cl11_clamped_and_aggregate_sample_targets_compat(self) -> None:
        from analytics.metrics import _aggregate_sample_targets, _qc2_quality_metrics_for_sample_ids

        job = self.f.job(status=JobStatus.PENDING_QC2, annotator=self.f.ann1, frame_count=5, cvat_job_id=9501)
        sample = ensure_qc2_sample(job)
        assert sample is not None
        sample.result = AuditSample.Result.REJECT
        sample.checked_object_count = 2
        sample.reviewed_by = self.f.qc2
        sample.reviewed_at = timezone.now()
        sample.save(update_fields=["result", "checked_object_count", "reviewed_by", "reviewed_at"])

        # 4 distinct FAIL targets against checked_object_count=2 -> raw 200% defect / -100% quality_cl -> clamped [0.0, 100.0]
        created_errs = [
            ReviewError.objects.create(
                job=job,
                audit_sample=sample,
                stage=ReviewStage.QC2,
                rework_round=0,
                category=self.f.category,
                frame_number=sample.frames[0],
                cvat_object_id=100 + idx,
                severity=Severity.CRITICAL,
                verdict=ErrorVerdict.FAIL,
            )
            for idx in range(4)
        ]
        agg = _aggregate_sample_targets(created_errs)
        self.assertEqual(agg["fail_total"], 4)

        cl = _qc2_quality_metrics_for_sample_ids([sample.id])
        self.assertEqual(cl["quality_cl"]["value"], 0.0)
        self.assertEqual(cl["defect_error_rate"]["value"], 100.0)
        self.assertEqual(cl["defect_rate_by_severity"]["value"][Severity.CRITICAL], 100.0)
        self.assertEqual(_qc2_quality_metrics_for_sample_ids([])["quality_cl"]["status"], "pending_definition")

    def test_da03_overdue_datasets_count_in_overview(self) -> None:
        now = timezone.now()
        # self.f.dataset has deadline=None -> not overdue
        ds_empty_overdue = Dataset.objects.create(
            project=self.f.project, name="DS Empty Overdue", deadline=now - timedelta(hours=2)
        )
        ds_open_overdue = Dataset.objects.create(
            project=self.f.project, name="DS Open Overdue", deadline=now - timedelta(days=1)
        )
        ds_done_overdue = Dataset.objects.create(
            project=self.f.project, name="DS Done Overdue", deadline=now - timedelta(days=1)
        )
        ds_future = Dataset.objects.create(
            project=self.f.project, name="DS Future", deadline=now + timedelta(days=3)
        )
        self.assertIsNotNone(ds_empty_overdue.id)
        self.assertIsNotNone(ds_future.id)

        b_open = Batch.objects.create(project=self.f.project, dataset=ds_open_overdue, name="B_OPEN")
        b_done = Batch.objects.create(project=self.f.project, dataset=ds_done_overdue, name="B_DONE")
        Job.objects.create(
            project=self.f.project, dataset=ds_open_overdue, batch=b_open, name="J_DONE_1", status=JobStatus.APPROVED
        )
        Job.objects.create(
            project=self.f.project, dataset=ds_open_overdue, batch=b_open, name="J_OPEN_1", status=JobStatus.PENDING_QC1
        )
        Job.objects.create(
            project=self.f.project, dataset=ds_done_overdue, batch=b_done, name="J_DONE_2", status=JobStatus.DELIVERED
        )

        ov = self.pm.get(self.f.url("overview/")).data
        self.assertEqual(ov["counts"]["datasets"], 5)
        self.assertEqual(ov["counts"]["overdue_datasets"], 2)

    def test_query_optimizations_qc1_escape_latest_sample_ids_and_prefetched_submit_logs(self) -> None:
        from analytics.kpi import annotator_rework_cycle
        from analytics.metrics import _latest_decided_sample_ids
        from analytics.views.qc import _qc1_escape_summary

        now = timezone.now()
        since = now - timedelta(days=7)

        # Unrelated job with qc1.pass ActivityLog must not prevent short-circuit when no samples/errors exist in window
        unrelated = self.f.job(status=JobStatus.QC1_PASSED, annotator=self.f.ann1, qc1_reviewer=self.f.qc1)
        ActivityLog.record(
            project=self.f.project,
            actor=self.f.qc1,
            action="qc1.pass",
            target=unrelated,
            job=unrelated,
            after={"status": JobStatus.QC1_PASSED},
        )
        # Empty decided_samples & empty qc2_errors -> only 2 queries (AuditSample + ReviewError), zero ActivityLog queries
        with self.assertNumQueries(2):
            res_empty = _qc1_escape_summary(self.f.project, self.f.qc1, "mine", since, now)
        self.assertEqual(res_empty, (0, 0, None, 0, []))

        # annotator_rework_cycle with prefetched empty submit_logs runs 0 queries
        with self.assertNumQueries(0):
            rc_empty = annotator_rework_cycle(self.f.project, self.f.ann1, since, now, submit_logs=[])
        self.assertEqual(rc_empty, {"median_hours": None, "mean_hours": None, "count": 0})

        # ProjectOverviewView & Qc2SummaryView call _latest_decided_sample_ids at most once per request
        with patch("analytics.views.pm._latest_decided_sample_ids", wraps=_latest_decided_sample_ids) as spy_pm:
            self.assertEqual(self.pm.get(self.f.url("overview/")).status_code, 200)
            self.assertEqual(spy_pm.call_count, 1)

        with patch("analytics.views.qc._latest_decided_sample_ids", wraps=_latest_decided_sample_ids) as spy_qc:
            self.assertEqual(self.pm.get(self.f.url("qc2-summary/")).status_code, 200)
            self.assertEqual(spy_qc.call_count, 1)

        with patch("analytics.views.annotator.annotator_rework_cycle", wraps=annotator_rework_cycle) as spy_rc:
            self.assertEqual(self.ann1.get(self.f.url("annotator/analytics/?range=7d")).status_code, 200)
            self.assertEqual(spy_rc.call_count, 1)
            self.assertIsNotNone(spy_rc.call_args.kwargs.get("submit_logs"))

    def test_dh06_does_not_double_count_late_submitted_job_rejected_to_rework(self) -> None:
        now = timezone.now()
        past_deadline = now - timedelta(hours=4)
        job = self.f.job(
            status=JobStatus.REWORK,
            annotator=self.f.ann1,
            deadline=past_deadline,
            submitted_at=now - timedelta(hours=2),
            rework_round=1,
            total_rework_rounds=1,
        )
        ActivityLog.record(
            project=self.f.project,
            actor=self.f.ann1,
            action="job.status",
            target=job,
            job=job,
            after={"status": JobStatus.PENDING_QC1, "deadline": past_deadline.isoformat()},
        )
        dash = self.ann1.get(self.f.url("annotator/dashboard/")).data
        self.assertEqual(dash["counts"]["overdue"], 1)
        self.assertEqual(dash["kpi_summary"]["on_time_count"], 0)
        self.assertEqual(dash["kpi_summary"]["submitted_total"], 1)
        self.assertEqual(dash["kpi_summary"]["on_time_pct"], 0.0)


class TrackAAnalyticsOpsTests(TestCase):
    """Kiểm thử Track A2 (CL12 coverage/DISTINCT ON) và Track A4-1 (quality_metrics, ops, submissions, production)."""

    def setUp(self) -> None:
        self.f = ProjectFixture()
        self.pm = self.f.client(self.f.pm)
        self.qc1 = self.f.client(self.f.qc1)
        self.qc2 = self.f.client(self.f.qc2)
        self.ann1 = self.f.client(self.f.ann1)

    def test_cl12_coverage_fields_distinct_on_and_target_dedup(self) -> None:
        from analytics.kpi import evaluate_batch_delivery_cl12
        from analytics.metrics import _count_unique_error_targets

        now = timezone.now()
        self.f.project.quality_cl_threshold = Decimal("95.00")
        self.f.project.defect_rate_threshold = Decimal("5.00")
        self.f.project.save(update_fields=["quality_cl_threshold", "defect_rate_threshold"])

        # j1 has an older failing sample and a newer passing measured sample -> DISTINCT ON keeps only the latest.
        j1 = self.f.job(status=JobStatus.PENDING_QC2, annotator=self.f.ann1, frame_count=5, cvat_job_id=9601)
        s1_old = ensure_qc2_sample(j1)
        assert s1_old is not None
        s1_old.result = AuditSample.Result.REJECT
        s1_old.checked_object_count = 10
        s1_old.reviewed_by = self.f.qc2
        s1_old.reviewed_at = now - timedelta(hours=2)
        s1_old.save(update_fields=["result", "checked_object_count", "reviewed_by", "reviewed_at"])
        ReviewError.objects.create(
            job=j1,
            audit_sample=s1_old,
            stage=ReviewStage.QC2,
            rework_round=0,
            category=self.f.category,
            frame_number=s1_old.frames[0],
            cvat_object_id=1,
            severity=Severity.CRITICAL,
            verdict=ErrorVerdict.FAIL,
        )

        Job.objects.filter(pk=j1.pk).update(rework_round=1, total_rework_rounds=1, status=JobStatus.PENDING_QC2)
        j1.refresh_from_db()
        s1_new = ensure_qc2_sample(j1)
        assert s1_new is not None
        s1_new.result = AuditSample.Result.PASS
        s1_new.checked_object_count = 10
        s1_new.reviewed_by = self.f.qc2
        s1_new.reviewed_at = now - timedelta(hours=1)
        s1_new.save(update_fields=["result", "checked_object_count", "reviewed_by", "reviewed_at"])
        Job.objects.filter(pk=j1.pk).update(status=JobStatus.APPROVED)

        # j2 has a decided but unmeasured sample (checked_object_count=None) -> 1/2 measured = 50.0% coverage.
        j2 = self.f.job(status=JobStatus.PENDING_QC2, annotator=self.f.ann2, frame_count=5, cvat_job_id=9602)
        s2 = ensure_qc2_sample(j2)
        assert s2 is not None
        s2.result = AuditSample.Result.PASS
        s2.checked_object_count = None
        s2.reviewed_by = self.f.qc2
        s2.reviewed_at = now - timedelta(minutes=30)
        s2.save(update_fields=["result", "checked_object_count", "reviewed_by", "reviewed_at"])
        Job.objects.filter(pk=j2.pk).update(status=JobStatus.APPROVED)

        batch_empty = Batch.objects.create(project=self.f.project, dataset=self.f.dataset, name="B_EMPTY")
        self.f.job(batch=batch_empty, status=JobStatus.PENDING_QC2, annotator=self.f.ann1, frame_count=5)

        by_batch = evaluate_batch_delivery_cl12(self.f.project, [self.f.batch.id, batch_empty.id])
        b1 = by_batch[self.f.batch.id]
        # Track B1-A: CVAT batch with 1/2 measured decided samples stays "pending" with incomplete_sample_coverage.
        self.assertEqual(b1["status"], "pending")
        self.assertEqual(b1["quality_cl"], 100.0)
        self.assertEqual(b1["measured_samples"], 1)
        self.assertEqual(b1["total_decided_samples"], 2)
        self.assertEqual(b1["coverage_pct"], 50.0)
        self.assertTrue(b1["has_cvat_jobs"])
        self.assertEqual(b1["cvat_decided_samples"], 2)
        self.assertEqual(b1["cvat_measured_samples"], 1)
        self.assertEqual(
            b1["reasons"],
            [{"code": "incomplete_sample_coverage", "message": "Mới đo được 1/2 mẫu QC2 CVAT"}],
        )

        b_empty = by_batch[batch_empty.id]
        self.assertEqual(b_empty["measured_samples"], 0)
        self.assertEqual(b_empty["total_decided_samples"], 0)
        self.assertIsNone(b_empty["coverage_pct"])
        self.assertFalse(b_empty["has_cvat_jobs"])
        self.assertEqual(b_empty["cvat_decided_samples"], 0)
        self.assertEqual(b_empty["cvat_measured_samples"], 0)

        ov = self.pm.get(self.f.url("overview/")).data
        self.assertEqual(ov["quality_gate"]["status"], "pending")
        self.assertEqual(ov["quality_gate"]["measured_samples"], 1)
        self.assertEqual(ov["quality_gate"]["total_decided_samples"], 2)
        self.assertEqual(ov["quality_gate"]["coverage_pct"], 50.0)
        self.assertEqual(ov["quality_gate"]["cvat_measured_samples"], 1)
        self.assertEqual(ov["quality_gate"]["cvat_decided_samples"], 2)

        qc2_sum = self.pm.get(self.f.url("qc2-summary/")).data
        self.assertEqual(qc2_sum["quality_gate"]["status"], "pending")
        self.assertEqual(qc2_sum["quality_gate"]["measured_samples"], 1)
        self.assertEqual(qc2_sum["quality_gate"]["total_decided_samples"], 2)
        self.assertEqual(qc2_sum["quality_gate"]["coverage_pct"], 50.0)

        # Once s2 is measured, 2/2 CVAT coverage transitions CL12 to "pass".
        s2.checked_object_count = 10
        s2.save(update_fields=["checked_object_count"])
        b1_full = evaluate_batch_delivery_cl12(self.f.project, [self.f.batch.id])[self.f.batch.id]
        self.assertEqual(b1_full["status"], "pass")
        self.assertEqual(b1_full["reasons"], [])
        self.assertEqual(b1_full["cvat_measured_samples"], 2)
        self.assertEqual(b1_full["coverage_pct"], 100.0)

        # _count_unique_error_targets reuses _error_target_key for both existing and missing targets.
        errs = [
            ReviewError.objects.create(
                job=j2,
                stage=ReviewStage.QC1,
                rework_round=0,
                category=self.f.category,
                frame_number=1,
                cvat_object_id=10,
            ),
            ReviewError.objects.create(
                job=j2,
                stage=ReviewStage.QC1,
                rework_round=0,
                category=self.f.category,
                frame_number=1,
                cvat_object_id=10,
            ),
            ReviewError.objects.create(
                job=j2,
                stage=ReviewStage.QC1,
                rework_round=0,
                category=self.f.category,
                location="  Left Lane ",
            ),
            ReviewError.objects.create(
                job=j2,
                stage=ReviewStage.QC1,
                rework_round=0,
                category=self.f.category,
                location="left lane",
            ),
            ReviewError.objects.create(
                job=j2,
                stage=ReviewStage.QC1,
                rework_round=0,
                category=self.f.category,
                frame_number=2,
                is_missing_object=True,
            ),
            ReviewError.objects.create(
                job=j2,
                stage=ReviewStage.QC1,
                rework_round=0,
                category=self.f.category,
                frame_number=2,
                is_missing_object=True,
            ),
        ]
        self.assertEqual(_count_unique_error_targets(errs), (2, 1))

    def test_quality_summary_canonical_fpy_immune_to_qc2_reject_and_future_rework(self) -> None:
        from analytics import quality_metrics

        start = quality_metrics.period_start(7)
        end = start + timedelta(days=7)

        # j1: passes QC1 first try -> later rejected by QC2 AND has a future rework event after `end` -> STILL first-pass.
        j1 = self.f.job(status=JobStatus.PENDING_QC1, annotator=self.f.ann1, frame_count=5)
        self.assertEqual(self.qc1.post(self.f.url(f"qc1/jobs/{j1.id}/pass/"), {}, format="json").status_code, 200)
        s1 = AuditSample.objects.get(job=j1, result=AuditSample.Result.PENDING)
        self.assertEqual(
            self.qc2.post(
                self.f.url(f"audit-samples/{s1.id}/reject/"),
                {"errors": [{"category": self.f.category.id, "frame_number": s1.frames[0]}]},
                format="json",
            ).status_code,
            200,
        )
        future_log = ActivityLog.record(
            project=self.f.project,
            actor=self.f.pm,
            action="job.status",
            target=j1,
            job=j1,
            after={"status": JobStatus.REWORK},
        )
        ActivityLog.objects.filter(pk=future_log.pk).update(created_at=end + timedelta(hours=2))

        # j2: rejected at QC1 on first try (never passed) -> MUST count in FPY denominator.
        j2 = self.f.job(status=JobStatus.PENDING_QC1, annotator=self.f.ann2, frame_count=5)
        self.assertEqual(
            self.qc1.post(
                self.f.url(f"qc1/jobs/{j2.id}/reject/"),
                {"errors": [{"category": self.f.category.id}]},
                format="json",
            ).status_code,
            200,
        )

        # j3: first QC1 decision happened BEFORE `start` -> rework pass in window must NOT enter this window's FPY.
        j3 = self.f.job(status=JobStatus.PENDING_QC1, annotator=self.f.ann1, frame_count=5)
        self.assertEqual(
            self.qc1.post(
                self.f.url(f"qc1/jobs/{j3.id}/reject/"),
                {"errors": [{"category": self.f.category.id}]},
                format="json",
            ).status_code,
            200,
        )
        ActivityLog.objects.filter(job=j3, action="qc1.reject").update(created_at=start - timedelta(days=2))
        Job.objects.filter(pk=j3.pk).update(status=JobStatus.PENDING_QC1)
        self.assertEqual(self.qc1.post(self.f.url(f"qc1/jobs/{j3.id}/pass/"), {}, format="json").status_code, 200)

        jobs_qs = Job.objects.filter(project=self.f.project)
        summary = quality_metrics.quality_summary(self.f.project, jobs_qs, start, end)
        self.assertEqual(summary["fpy"], 50.0)
        self.assertEqual(summary["counts"]["qc1_passed"], 2)
        self.assertEqual(summary["counts"]["qc1_returned"], 1)
        self.assertEqual(summary["counts"]["qc2_judged"], 1)
        self.assertEqual(summary["counts"]["qc2_rejected"], 1)

        with patch("analytics.quality_metrics.status_events", wraps=quality_metrics.status_events) as spy_events:
            res = self.pm.get(self.f.url("quality/overview/?days=7"))
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(res.data["summary"]["fpy"], 50.0)
        self.assertEqual(len(res.data["daily"]), 7)
        self.assertEqual(spy_events.call_count, 1)

    def test_people_quality_filters_dataset_batch_team_historical_qc1_and_constant_queries(self) -> None:
        from analytics import quality_metrics

        now = timezone.now()
        t_pass = now - timedelta(hours=2)
        t_rev = now - timedelta(hours=1)

        cat_escape = ErrorCategory.objects.create(project=self.f.project, name="EscapeCat")
        ds2 = Dataset.objects.create(project=self.f.project, name="D2")
        team1 = Team.objects.create(project=self.f.project, name="Team 1")
        team2 = Team.objects.create(project=self.f.project, name="Team 2")
        self.f.batch.team = team1
        self.f.batch.save(update_fields=["team"])
        batch2 = Batch.objects.create(project=self.f.project, dataset=ds2, name="B2", team=team2)

        qc1_b = make_user("pq_qc1_b", Role.QC1, project=self.f.project)
        qc1_c = make_user("pq_qc1_c", Role.QC1, project=self.f.project)
        qc1_d = make_user("pq_qc1_d", Role.QC1, project=self.f.project)
        TeamMember.objects.create(team=team1, user=self.f.ann1)
        TeamMember.objects.create(team=team1, user=self.f.qc1)
        TeamMember.objects.create(team=team2, user=self.f.ann2)
        TeamMember.objects.create(team=team2, user=qc1_b)

        # D1 / B1 / Team 1: qc1 passes j_ds1 -> QC2 PASS (0% miss).
        j_ds1 = self.f.job(
            batch=self.f.batch,
            status=JobStatus.PENDING_QC1,
            annotator=self.f.ann1,
            qc1_reviewer=self.f.qc1,
            frame_count=5,
        )
        self.assertEqual(self.qc1.post(self.f.url(f"qc1/jobs/{j_ds1.id}/pass/"), {}, format="json").status_code, 200)
        ActivityLog.objects.filter(job=j_ds1, action="qc1.pass").update(created_at=t_pass)
        s1 = AuditSample.objects.get(job=j_ds1, result=AuditSample.Result.PENDING)
        AuditSample.objects.filter(pk=s1.pk).update(created_at=t_pass + timedelta(minutes=1))
        self.assertEqual(self.qc2.post(self.f.url(f"audit-samples/{s1.id}/pass/"), {}, format="json").status_code, 200)
        AuditSample.objects.filter(pk=s1.pk).update(reviewed_at=t_rev)

        # D2 / B2 / Team 2: qc1 passes j_ds2 -> QC2 REJECT with EscapeCat -> later reassigned to qc1_b.
        j_ds2 = self.f.job(
            batch=batch2,
            status=JobStatus.PENDING_QC1,
            annotator=self.f.ann2,
            qc1_reviewer=self.f.qc1,
            frame_count=5,
        )
        self.assertEqual(self.qc1.post(self.f.url(f"qc1/jobs/{j_ds2.id}/pass/"), {}, format="json").status_code, 200)
        ActivityLog.objects.filter(job=j_ds2, action="qc1.pass").update(created_at=t_pass)
        s2 = AuditSample.objects.get(job=j_ds2, result=AuditSample.Result.PENDING)
        AuditSample.objects.filter(pk=s2.pk).update(created_at=t_pass + timedelta(minutes=1))
        self.assertEqual(
            self.qc2.post(
                self.f.url(f"audit-samples/{s2.id}/reject/"),
                {"errors": [{"category": cat_escape.id, "frame_number": s2.frames[0]}]},
                format="json",
            ).status_code,
            200,
        )
        AuditSample.objects.filter(pk=s2.pk).update(reviewed_at=t_rev)
        Job.objects.filter(pk=j_ds2.pk).update(qc1_reviewer=qc1_b)

        # Additional QC1 reviewers (qc1_c, qc1_d) with fallback job.qc1_reviewer_id attribution.
        for reviewer in (qc1_c, qc1_d):
            j_extra = self.f.job(
                batch=batch2,
                status=JobStatus.PENDING_QC2,
                annotator=self.f.ann2,
                qc1_reviewer=reviewer,
                frame_count=5,
            )
            s_extra = ensure_qc2_sample(j_extra)
            assert s_extra is not None
            AuditSample.objects.filter(pk=s_extra.pk).update(
                result=AuditSample.Result.PASS,
                reviewed_by=self.f.qc2,
                reviewed_at=t_rev,
            )

        # Filter isolation: dataset, batch, and team filters must NOT leak D2/B2/Team2 AuditSamples.
        for query in (
            f"quality/people/?days=7&project={self.f.dataset.id}",
            f"quality/people/?days=7&task={self.f.batch.id}",
            f"quality/people/?days=7&team={team1.id}",
        ):
            res = self.pm.get(self.f.url(query))
            self.assertEqual(res.status_code, 200, query)
            qc1_rows = [r for r in res.data["rows"] if r["position"] == "qc1" and r["user"]["id"] == self.f.qc1.id]
            self.assertEqual(len(qc1_rows), 1, query)
            self.assertEqual(qc1_rows[0]["rate"], 0.0, query)
            self.assertIsNone(qc1_rows[0]["top_error"], query)

        # Unfiltered: j_ds2 escape is attributed to historical qc1 (50.0% miss, EscapeCat), NOT qc1_b.
        unfiltered = self.pm.get(self.f.url("quality/people/?days=7")).data["rows"]
        qc1_by_uid = {r["user"]["id"]: r for r in unfiltered if r["position"] == "qc1"}
        self.assertEqual(qc1_by_uid[self.f.qc1.id]["rate"], 50.0)
        self.assertEqual(qc1_by_uid[self.f.qc1.id]["top_error"], "EscapeCat")
        self.assertNotIn(qc1_b.id, qc1_by_uid)
        self.assertEqual(qc1_by_uid[qc1_c.id]["rate"], 0.0)
        self.assertEqual(qc1_by_uid[qc1_d.id]["rate"], 0.0)

        # O(1) query count across 4 QC1 reviewers (eliminates 2 * U_qc1 N+1 queries).
        start = quality_metrics.period_start(7)
        prev_start = start - timedelta(days=7)
        with CaptureQueriesContext(connection) as ctx:
            quality_metrics.people_quality(
                self.f.project,
                Job.objects.filter(project=self.f.project),
                start,
                prev_start,
            )
        self.assertLessEqual(len(ctx), 6)

    def test_dashboard_analysis_single_query_output_trend_and_weighted_quality_avg(self) -> None:
        from analytics import quality_metrics
        from jobs.submissions import credited_daily_for_project, log_object_count

        start30 = quality_metrics.period_start(30)
        end30 = start30 + timedelta(days=30)
        day_m5 = start30 + timedelta(days=24, hours=10)
        day_m2 = start30 + timedelta(days=27, hours=10)
        day_today = start30 + timedelta(days=29, hours=10)

        j_out = self.f.job(status=JobStatus.ANNOTATING, annotator=self.f.ann1)
        log_object_count(j_out, 10, at=day_m5)
        log_object_count(j_out, 35, at=day_m2)
        log_object_count(j_out, 50, at=day_today)

        with self.assertNumQueries(1):
            by_day = credited_daily_for_project(self.f.project, start30, end30)
        self.assertEqual(by_day[day_m5.date()], 10)
        self.assertEqual(by_day[day_m2.date()], 25)
        self.assertEqual(by_day[day_today.date()], 15)

        with CaptureQueriesContext(connection) as ctx:
            res_out = self.pm.get(self.f.url("dashboard/analysis/?metric=output&days=30"))
        self.assertEqual(res_out.status_code, 200, res_out.data)
        self.assertEqual(len(res_out.data["rows"]), 30)
        rows_by_date = {r["date"]: r["value"] for r in res_out.data["rows"]}
        self.assertEqual(rows_by_date[day_m5.date().isoformat()], 10)
        self.assertEqual(rows_by_date[day_m2.date().isoformat()], 25)
        self.assertEqual(rows_by_date[day_today.date().isoformat()], 15)
        app_queries = [q["sql"] for q in ctx if "django_cache" not in q["sql"]]
        ocl_queries = [sql for sql in app_queries if "jobs_objectcountlog" in sql]
        self.assertEqual(len(ocl_queries), 1)
        self.assertLessEqual(len(app_queries), 8)

        # DailyOutputRecord fallback when a project has zero ObjectCountLog rows.
        legacy_f = ProjectFixture("LEG_OUT")
        j_leg = legacy_f.job(status=JobStatus.APPROVED, annotator=legacy_f.ann1)
        record_daily_output(
            job=j_leg,
            user=legacy_f.ann1,
            object_count=42,
            is_rework=False,
            rework_round=0,
            source=DailyOutputRecord.Source.SUBMIT,
            at=day_today,
        )
        fallback = credited_daily_for_project(legacy_f.project, start30, end30)
        self.assertEqual(fallback[day_today.date()], 42)

        # Weighted quality average: day A = 1/1 (100%), day B = 0/9 (0%) -> weighted 1/10 = 10.0% (not 50.0%).
        start7 = quality_metrics.period_start(7)
        day_a = start7 + timedelta(days=5, hours=10)
        day_b = start7 + timedelta(days=6, hours=10)
        j_q = self.f.job(status=JobStatus.PENDING_QC1, annotator=self.f.ann1)
        lp = ActivityLog.record(
            project=self.f.project,
            actor=self.f.qc1,
            action="qc1.pass",
            target=j_q,
            job=j_q,
            after={"status": JobStatus.PENDING_QC2},
        )
        ActivityLog.objects.filter(pk=lp.pk).update(created_at=day_a)
        for _ in range(9):
            lr = ActivityLog.record(
                project=self.f.project,
                actor=self.f.qc1,
                action="qc1.reject",
                target=j_q,
                job=j_q,
                after={"status": JobStatus.REWORK},
            )
            ActivityLog.objects.filter(pk=lr.pk).update(created_at=day_b)

        res_q = self.pm.get(self.f.url("dashboard/analysis/?metric=quality&days=7"))
        self.assertEqual(res_q.status_code, 200, res_q.data)
        q_by_date = {r["date"]: r["value"] for r in res_q.data["rows"]}
        self.assertEqual(q_by_date[day_a.date().isoformat()], 100.0)
        self.assertEqual(q_by_date[day_b.date().isoformat()], 0.0)
        self.assertIn("10.0%", res_q.data["insight"])
        self.assertNotIn("50.0%", res_q.data["insight"])

    def test_production_kpi_targets_nullable_and_qc1_activity_log_attribution(self) -> None:
        from analytics import production

        self.f.project.kpi_annotation_target = None
        self.f.project.kpi_qc1_target = None
        self.f.project.kpi_qc2_target = None
        self.f.project.save(update_fields=["kpi_annotation_target", "kpi_qc1_target", "kpi_qc2_target"])

        targets = production.kpi_targets(self.f.project)
        self.assertEqual(targets, {"anno": None, "qc1": None, "qc2": None})
        self.assertEqual(
            production.kpi_line("anno", {"anno": 50}, targets),
            {"key": "anno", "value": 50, "target": None, "unit": "object", "percent": None},
        )
        self.assertEqual(
            production.kpi_line("qc1", {"qc1": 3}, {"qc1": 0}),
            {"key": "qc1", "value": 3, "target": None, "unit": "job", "percent": None},
        )

        my_dash = self.ann1.get(self.f.url("my/dashboard/"))
        self.assertEqual(my_dash.status_code, 200, my_dash.data)
        self.assertIsNone(my_dash.data["target"])
        self.assertIsNone(my_dash.data["kpi_today"]["target"])
        self.assertIsNone(my_dash.data["kpi_today"]["percent"])

        members = self.pm.get(self.f.url("members/"))
        self.assertEqual(members.status_code, 200, members.data)
        for row in members.data:
            self.assertIsNone(row["kpi"]["target"])
            self.assertIsNone(row["kpi"]["percent"])

        self.f.project.kpi_annotation_target = 200
        self.f.project.kpi_qc1_target = 10
        self.f.project.kpi_qc2_target = 4
        self.f.project.save(update_fields=["kpi_annotation_target", "kpi_qc1_target", "kpi_qc2_target"])
        configured = production.kpi_targets(self.f.project)
        self.assertEqual(configured, {"anno": 200, "qc1": 10, "qc2": 4})
        self.assertEqual(
            production.kpi_line("anno", {"anno": 50}, configured),
            {"key": "anno", "value": 50, "target": 200, "unit": "object", "percent": 25},
        )

        # QC1 output uses ActivityLog(QC1_DECISION_Q).actor_id so rework & reassignment don't overwrite history.
        today_start = production.start_of_today()
        yesterday_start = today_start - timedelta(days=1)
        yesterday_mid = yesterday_start + timedelta(hours=10)
        today_mid = today_start + timedelta(hours=10)

        qc1_b = make_user("prod_qc1_b", Role.QC1, project=self.f.project)
        job = self.f.job(
            status=JobStatus.PENDING_QC2,
            annotator=self.f.ann1,
            qc1_reviewer=qc1_b,
            qc1_completed_at=today_mid,
        )
        l_y = ActivityLog.record(
            project=self.f.project,
            actor=self.f.qc1,
            action="qc1.pass",
            target=job,
            job=job,
            after={"status": JobStatus.PENDING_QC2},
        )
        ActivityLog.objects.filter(pk=l_y.pk).update(created_at=yesterday_mid)
        l_t = ActivityLog.record(
            project=self.f.project,
            actor=qc1_b,
            action="qc1.pass",
            target=job,
            job=job,
            after={"status": JobStatus.PENDING_QC2},
        )
        ActivityLog.objects.filter(pk=l_t.pk).update(created_at=today_mid)

        y_out = production.output_between(self.f.project, yesterday_start, today_start)
        self.assertEqual(y_out[self.f.qc1.id]["qc1"], 1)
        self.assertNotIn(qc1_b.id, y_out)

        t_out = production.output_between(self.f.project, today_start, today_start + timedelta(days=1))
        self.assertEqual(t_out[qc1_b.id]["qc1"], 1)
        self.assertNotIn(self.f.qc1.id, t_out)

        d_a = {r["date"]: r["qc1"] for r in production.daily_output(self.f.project, self.f.qc1.id, 7)}
        self.assertEqual(d_a[yesterday_start.date().isoformat()], 1)
        self.assertEqual(d_a[today_start.date().isoformat()], 0)

        d_b = {r["date"]: r["qc1"] for r in production.daily_output(self.f.project, qc1_b.id, 7)}
        self.assertEqual(d_b[yesterday_start.date().isoformat()], 0)
        self.assertEqual(d_b[today_start.date().isoformat()], 1)

        # Safe fallback to Job.qc1_completed_at when a legacy project has zero QC1 ActivityLog rows.
        leg = ProjectFixture("LEG_QC1")
        leg.job(
            status=JobStatus.PENDING_QC2,
            annotator=leg.ann1,
            qc1_reviewer=leg.qc1,
            qc1_completed_at=today_mid,
        )
        leg_out = production.output_between(leg.project, today_start, today_start + timedelta(days=1))
        self.assertEqual(leg_out[leg.qc1.id]["qc1"], 1)
        leg_daily = {r["date"]: r["qc1"] for r in production.daily_output(leg.project, leg.qc1.id, 7)}
        self.assertEqual(leg_daily[today_start.date().isoformat()], 1)


class TrackBAnalyticsTests(TestCase):
    """Kiểm thử Track B: B1-A (CVAT CL12 coverage), B6-1..B6-5 (missing issue dedup, multi-role KPI, pace day, nullable delta, overflow)."""

    def setUp(self) -> None:
        self.f = ProjectFixture()
        self.pm = self.f.client(self.f.pm)
        self.qc1 = self.f.client(self.f.qc1)
        self.qc2 = self.f.client(self.f.qc2)
        self.ann1 = self.f.client(self.f.ann1)

    def test_b1a_cl12_cvat_incomplete_coverage_pending_vs_non_cvat_pass_and_fail_precedence(self) -> None:
        from analytics.kpi import evaluate_batch_delivery_cl12

        now = timezone.now()
        self.f.project.quality_cl_threshold = Decimal("95.00")
        self.f.project.defect_rate_threshold = Decimal("5.00")
        self.f.project.save(update_fields=["quality_cl_threshold", "defect_rate_threshold"])

        # Batch 1: CVAT job with 0 decided samples -> pending + incomplete_sample_coverage (0/0).
        b_cvat_zero = Batch.objects.create(project=self.f.project, dataset=self.f.dataset, name="B_CVAT_ZERO")
        self.f.job(batch=b_cvat_zero, status=JobStatus.APPROVED, annotator=self.f.ann1, frame_count=5, cvat_job_id=9701)

        # Batch 2: CVAT partial coverage (1/2) AND failing quality_cl (50% < 95%) -> stays "fail" (never downgraded).
        b_cvat_fail = Batch.objects.create(project=self.f.project, dataset=self.f.dataset, name="B_CVAT_FAIL")
        jf1 = self.f.job(
            batch=b_cvat_fail, status=JobStatus.PENDING_QC2, annotator=self.f.ann1, frame_count=5, cvat_job_id=9702
        )
        jf2 = self.f.job(
            batch=b_cvat_fail, status=JobStatus.PENDING_QC2, annotator=self.f.ann2, frame_count=5, cvat_job_id=9703
        )
        sf1 = ensure_qc2_sample(jf1)
        sf2 = ensure_qc2_sample(jf2)
        assert sf1 is not None and sf2 is not None
        AuditSample.objects.filter(pk=sf1.pk).update(
            result=AuditSample.Result.PASS, checked_object_count=2, reviewed_by=self.f.qc2, reviewed_at=now
        )
        ReviewError.objects.create(
            job=jf1,
            audit_sample=sf1,
            stage=ReviewStage.QC2,
            rework_round=0,
            category=self.f.category,
            frame_number=sf1.frames[0],
            cvat_object_id=1,
            severity=Severity.MAJOR,
            verdict=ErrorVerdict.FAIL,
        )
        AuditSample.objects.filter(pk=sf2.pk).update(
            result=AuditSample.Result.PASS, checked_object_count=None, reviewed_by=self.f.qc2, reviewed_at=now
        )

        # Batch 3: non-CVAT batch with partial coverage (1/2) and 100% CL -> "pass", no incomplete_sample_coverage.
        b_manual = Batch.objects.create(project=self.f.project, dataset=self.f.dataset, name="B_MANUAL")
        jm1 = self.f.job(batch=b_manual, status=JobStatus.PENDING_QC2, annotator=self.f.ann1, frame_count=5)
        jm2 = self.f.job(batch=b_manual, status=JobStatus.PENDING_QC2, annotator=self.f.ann2, frame_count=5)
        sm1 = ensure_qc2_sample(jm1)
        sm2 = ensure_qc2_sample(jm2)
        assert sm1 is not None and sm2 is not None
        AuditSample.objects.filter(pk=sm1.pk).update(
            result=AuditSample.Result.PASS, checked_object_count=10, reviewed_by=self.f.qc2, reviewed_at=now
        )
        AuditSample.objects.filter(pk=sm2.pk).update(
            result=AuditSample.Result.PASS, checked_object_count=None, reviewed_by=self.f.qc2, reviewed_at=now
        )

        res = evaluate_batch_delivery_cl12(self.f.project, [b_cvat_zero.id, b_cvat_fail.id, b_manual.id])

        r_zero = res[b_cvat_zero.id]
        self.assertEqual(r_zero["status"], "pending")
        self.assertTrue(r_zero["has_cvat_jobs"])
        self.assertEqual(r_zero["cvat_decided_samples"], 0)
        self.assertEqual(r_zero["cvat_measured_samples"], 0)
        self.assertEqual(
            r_zero["reasons"],
            [{"code": "incomplete_sample_coverage", "message": "Mới đo được 0/0 mẫu QC2 CVAT"}],
        )

        r_fail = res[b_cvat_fail.id]
        self.assertEqual(r_fail["status"], "fail")
        self.assertTrue(r_fail["has_cvat_jobs"])
        self.assertEqual(r_fail["cvat_decided_samples"], 2)
        self.assertEqual(r_fail["cvat_measured_samples"], 1)
        fail_codes = {r["code"] for r in r_fail["reasons"]}
        self.assertIn("quality_cl_below_threshold", fail_codes)
        self.assertIn("incomplete_sample_coverage", fail_codes)

        r_manual = res[b_manual.id]
        self.assertEqual(r_manual["status"], "pass")
        self.assertFalse(r_manual["has_cvat_jobs"])
        self.assertEqual(r_manual["cvat_decided_samples"], 0)
        self.assertEqual(r_manual["cvat_measured_samples"], 0)
        self.assertEqual(r_manual["reasons"], [])

        # Unconfigured thresholds keep status="unconfigured" even for CVAT batch with 0/0 samples.
        self.f.project.quality_cl_threshold = None
        self.f.project.defect_rate_threshold = None
        self.f.project.save(update_fields=["quality_cl_threshold", "defect_rate_threshold"])
        r_unconf = evaluate_batch_delivery_cl12(self.f.project, [b_cvat_zero.id])[b_cvat_zero.id]
        self.assertEqual(r_unconf["status"], "unconfigured")
        self.assertEqual(r_unconf["reasons"], [])

    def test_b6_1_missing_object_cvat_issues_do_not_collapse_same_frame_and_category(self) -> None:
        from analytics.kpi import evaluate_batch_delivery_cl12
        from analytics.metrics import (
            _count_unique_error_targets,
            _error_target_key,
            _qc2_quality_metrics_for_sample_ids,
        )

        job = self.f.job(status=JobStatus.PENDING_QC2, annotator=self.f.ann1, frame_count=5, cvat_job_id=9710)
        sample = ensure_qc2_sample(job)
        assert sample is not None
        sample.result = AuditSample.Result.REJECT
        sample.checked_object_count = 8
        sample.reviewed_by = self.f.qc2
        sample.reviewed_at = timezone.now()
        sample.save(update_fields=["result", "checked_object_count", "reviewed_by", "reviewed_at"])

        ji1 = JobIssue.objects.create(project=self.f.project, job=job, cvat_issue_id=501, frame_number=0)
        ji2 = JobIssue.objects.create(project=self.f.project, job=job, cvat_issue_id=502, frame_number=0)
        e1 = ReviewError.objects.create(
            job=job,
            audit_sample=sample,
            job_issue=ji1,
            cvat_issue_id=501,
            stage=ReviewStage.QC2,
            rework_round=0,
            category=self.f.category,
            severity=Severity.MAJOR,
            verdict=ErrorVerdict.FAIL,
            frame_number=0,
            cvat_object_id=None,
            is_missing_object=True,
        )
        e2 = ReviewError.objects.create(
            job=job,
            audit_sample=sample,
            job_issue=ji2,
            cvat_issue_id=502,
            stage=ReviewStage.QC2,
            rework_round=0,
            category=self.f.category,
            severity=Severity.MAJOR,
            verdict=ErrorVerdict.FAIL,
            frame_number=0,
            cvat_object_id=None,
            is_missing_object=True,
        )

        self.assertEqual(_error_target_key(e1), (True, ("missing_issue", ji1.id)))
        self.assertEqual(_error_target_key(e2), (True, ("missing_issue", ji2.id)))
        self.assertEqual(_count_unique_error_targets([e1, e2]), (0, 2))

        cl = _qc2_quality_metrics_for_sample_ids([sample.id])
        self.assertEqual(cl["defect_error_rate"]["fail_objects"], 2)
        self.assertEqual(cl["defect_error_rate"]["checked_objects"], 10)
        self.assertEqual(cl["defect_error_rate"]["value"], 20.0)
        self.assertEqual(cl["quality_cl"]["value"], 80.0)

        batch_cl12 = evaluate_batch_delivery_cl12(self.f.project, [self.f.batch.id])[self.f.batch.id]
        self.assertEqual(batch_cl12["defect_error_rate"], 20.0)
        self.assertEqual(batch_cl12["quality_cl"], 80.0)

        # Fallback: cvat_issue_id-only uses ("missing_issue", cvat_issue_id); unlinked missing collapses by (frame, category).
        e_cvat_only = ReviewError.objects.create(
            job=job,
            job_issue=None,
            cvat_issue_id=601,
            stage=ReviewStage.QC1,
            rework_round=0,
            category=self.f.category,
            severity=Severity.MAJOR,
            verdict=ErrorVerdict.FAIL,
            frame_number=1,
            cvat_object_id=None,
            is_missing_object=True,
        )
        e_unlinked_1 = ReviewError.objects.create(
            job=job,
            stage=ReviewStage.QC1,
            rework_round=0,
            category=self.f.category,
            severity=Severity.MAJOR,
            verdict=ErrorVerdict.FAIL,
            frame_number=1,
            cvat_object_id=None,
            is_missing_object=True,
        )
        e_unlinked_2 = ReviewError.objects.create(
            job=job,
            stage=ReviewStage.QC1,
            rework_round=0,
            category=self.f.category,
            severity=Severity.MAJOR,
            verdict=ErrorVerdict.FAIL,
            frame_number=1,
            cvat_object_id=None,
            is_missing_object=True,
        )
        self.assertEqual(_error_target_key(e_cvat_only), (True, ("missing_issue", 601)))
        self.assertEqual(_count_unique_error_targets([e_unlinked_1, e_unlinked_2]), (0, 1))
        self.assertEqual(_count_unique_error_targets([e_cvat_only, e_unlinked_1, e_unlinked_2]), (0, 2))

    def test_b6_2_member_kpi_deduplicates_multi_role_users(self) -> None:
        from accounts.datetime_utils import app_timezone

        tz = app_timezone()
        fixed_now = datetime(2026, 11, 29, 12, 0, tzinfo=tz)

        f = ProjectFixture("B62")
        f.project.kpi_annotation_target = 100
        f.project.kpi_qc1_target = 2
        f.project.kpi_qc2_target = None
        f.project.save(update_fields=["kpi_annotation_target", "kpi_qc1_target", "kpi_qc2_target"])

        dual_a = make_user("b62_dual_a", Role.ANNOTATOR, Role.QC1, project=f.project)  # met anno, under qc1
        dual_b = make_user("b62_dual_b", Role.ANNOTATOR, Role.QC1, project=f.project)  # under anno, under qc1
        dual_c = make_user("b62_dual_c", Role.ANNOTATOR, Role.QC1, project=f.project)  # met anno, met qc1

        job = f.job(status=JobStatus.ANNOTATING, annotator=f.ann1)
        for user_obj, count in ((f.ann1, 120), (f.ann2, 120), (dual_a, 120), (dual_b, 10), (dual_c, 120)):
            record_daily_output(
                job=job,
                user=user_obj,
                object_count=count,
                is_rework=False,
                rework_round=0,
                source=DailyOutputRecord.Source.SUBMIT,
                at=fixed_now,
            )

        for reviewer in (f.qc1, dual_c):
            for _ in range(2):
                log = ActivityLog.record(
                    project=f.project,
                    actor=reviewer,
                    action="qc1.pass",
                    target=job,
                    job=job,
                    after={"status": JobStatus.PENDING_QC2},
                )
                ActivityLog.objects.filter(pk=log.pk).update(created_at=fixed_now - timedelta(hours=1))

        with patch("django.utils.timezone.now", return_value=fixed_now):
            ov = f.client(f.pm).get(f.url("overview/?period=day")).data

        comp = ov["metrics"]["kpi_compliance_rate"]
        self.assertEqual(comp["evaluated"], 6)
        self.assertEqual(comp["met"], 4)
        self.assertEqual(comp["value"], 66.7)
        self.assertEqual(comp["by_role"]["annotator"], {"evaluated": 5, "met": 4, "rate": 80.0})
        self.assertEqual(comp["by_role"]["qc1"], {"evaluated": 4, "met": 2, "rate": 50.0})

        under = ov["metrics"]["under_threshold_rate"]
        self.assertEqual(under["evaluated"], 6)
        self.assertEqual(under["under"], 2)
        self.assertEqual(under["value"], 33.3)
        self.assertEqual(under["by_role"]["annotator"], {"evaluated": 5, "under": 1, "rate": 20.0})
        self.assertEqual(under["by_role"]["qc1"], {"evaluated": 4, "under": 2, "rate": 50.0})

        self.assertEqual(ov["kpi_targets"]["annotator"]["members"], 5)
        self.assertEqual(ov["kpi_targets"]["qc1"]["members"], 4)

    def test_b6_3_pace_matched_day_window_across_qc1_qc2_and_dashboard(self) -> None:
        from types import SimpleNamespace

        from accounts.datetime_utils import app_timezone
        from analytics.metrics import _period_window, _prev_window_end
        from jobs.submissions import log_object_count

        tz = app_timezone()
        fixed_now = datetime(2026, 11, 29, 10, 0, tzinfo=tz)
        y_early = datetime(2026, 11, 28, 8, 0, tzinfo=tz)
        y_late = datetime(2026, 11, 28, 16, 0, tzinfo=tz)
        t_early = datetime(2026, 11, 29, 9, 0, tzinfo=tz)

        # Direct _prev_window_end helper checks: day pace-matched vs week/custom returning `since`.
        day_req = SimpleNamespace(query_params={"period": "day"})
        since_d, until_d, prev_d, _ = _period_window(day_req, now=fixed_now)
        self.assertEqual(_prev_window_end(since_d, until_d, prev_d, day_req), datetime(2026, 11, 28, 10, 0, tzinfo=tz))

        week_req = SimpleNamespace(query_params={"period": "week"})
        since_w, until_w, prev_w, _ = _period_window(week_req, now=fixed_now)
        self.assertEqual(_prev_window_end(since_w, until_w, prev_w, week_req), since_w)

        custom_req = SimpleNamespace(query_params={"period": "day", "date_from": "2026-11-29"})
        since_c, until_c, prev_c, _ = _period_window(custom_req, now=fixed_now)
        self.assertEqual(_prev_window_end(since_c, until_c, prev_c, custom_req), since_c)

        # Annotator ObjectCountLog: yesterday early=+100, yesterday late=+300 (excluded), today=+150 -> +50.0%.
        j_out = self.f.job(status=JobStatus.ANNOTATING, annotator=self.f.ann1)
        log_object_count(j_out, 100, at=y_early)
        log_object_count(j_out, 400, at=y_late)
        log_object_count(j_out, 550, at=t_early)

        # QC1 ActivityLog & QC2 AuditSample: yesterday early=1, yesterday late=3 (excluded), today=2 -> delta +1, +100.0%.
        for idx, ts in enumerate((y_early, y_late, y_late, y_late, t_early, t_early)):
            j_q = self.f.job(status=JobStatus.PENDING_QC2, annotator=self.f.ann1, frame_count=5, cvat_job_id=9720 + idx)
            log = ActivityLog.record(
                project=self.f.project,
                actor=self.f.qc1,
                action="qc1.pass",
                target=j_q,
                job=j_q,
                after={"status": JobStatus.PENDING_QC2},
            )
            ActivityLog.objects.filter(pk=log.pk).update(created_at=ts)
            sample = ensure_qc2_sample(j_q)
            assert sample is not None
            AuditSample.objects.filter(pk=sample.pk).update(
                result=AuditSample.Result.PASS,
                reviewed_by=self.f.qc2,
                reviewed_at=ts,
            )

        with patch("django.utils.timezone.now", return_value=fixed_now):
            qc1_day = self.qc1.get(self.f.url("qc1-summary/?period=day")).data
            qc2_day = self.qc2.get(self.f.url("qc2-summary/?period=day")).data
            dash = self.pm.get(self.f.url("dashboard/")).data

        self.assertEqual(qc1_day["kpi"]["current"]["reviewed"], 2)
        self.assertEqual(qc1_day["kpi"]["previous"]["reviewed"], 1)
        self.assertEqual(qc1_day["kpi"]["comparison"]["reviewed"], {"delta": 1, "pct_change": 100.0})

        self.assertEqual(qc2_day["kpi"]["current"]["audited"], 2)
        self.assertEqual(qc2_day["kpi"]["previous"]["audited"], 1)
        self.assertEqual(qc2_day["kpi"]["comparison"]["audited"], {"delta": 1, "pct_change": 100.0})

        self.assertEqual(dash["output_today"], 150)
        self.assertEqual(dash["output_change"], 50.0)

    def test_b6_4_kpi_progress_returns_none_shortfall_and_surplus_when_unconfigured(self) -> None:
        from analytics.metrics import _kpi_progress

        self.assertEqual(
            _kpi_progress(50, None),
            {"actual": 50, "target": None, "achievement_pct": None, "shortfall": None, "surplus": None},
        )
        self.assertEqual(
            _kpi_progress(50, 0),
            {"actual": 50, "target": 0, "achievement_pct": None, "shortfall": None, "surplus": None},
        )
        self.assertEqual(
            _kpi_progress(50, 100),
            {"actual": 50, "target": 100, "achievement_pct": 50.0, "shortfall": 50, "surplus": 0},
        )

        self.f.project.kpi_annotation_target = None
        self.f.project.kpi_qc1_target = None
        self.f.project.kpi_qc2_target = None
        self.f.project.save(update_fields=["kpi_annotation_target", "kpi_qc1_target", "kpi_qc2_target"])

        ann_dash = self.ann1.get(self.f.url("annotator/dashboard/")).data
        self.assertIsNone(ann_dash["kpi_summary"]["shortfall"])
        self.assertIsNone(ann_dash["kpi_summary"]["surplus"])
        self.assertIsNone(ann_dash["kpi_summary"]["achievement_pct"])

        qc1_sum = self.qc1.get(self.f.url("qc1-summary/")).data
        self.assertIsNone(qc1_sum["kpi_summary"]["shortfall"])
        self.assertIsNone(qc1_sum["kpi_summary"]["surplus"])

        qc2_sum = self.qc2.get(self.f.url("qc2-summary/")).data
        self.assertIsNone(qc2_sum["kpi_summary"]["shortfall"])
        self.assertIsNone(qc2_sum["kpi_summary"]["surplus"])

    def test_b6_5_qc2_quality_metrics_evidence_overflow_flag(self) -> None:
        from analytics.metrics import _qc2_quality_metrics_for_sample_ids

        # Normal sample: 1 FAIL + 1 EDGE <= 10 checked -> evidence_overflow=False.
        j_ok = self.f.job(status=JobStatus.PENDING_QC2, annotator=self.f.ann1, frame_count=5, cvat_job_id=9740)
        s_ok = ensure_qc2_sample(j_ok)
        assert s_ok is not None
        AuditSample.objects.filter(pk=s_ok.pk).update(
            result=AuditSample.Result.REJECT,
            checked_object_count=10,
            reviewed_by=self.f.qc2,
            reviewed_at=timezone.now(),
        )
        ReviewError.objects.create(
            job=j_ok,
            audit_sample=s_ok,
            stage=ReviewStage.QC2,
            rework_round=0,
            category=self.f.category,
            frame_number=s_ok.frames[0],
            cvat_object_id=1,
            severity=Severity.MAJOR,
            verdict=ErrorVerdict.FAIL,
        )
        ReviewError.objects.create(
            job=j_ok,
            audit_sample=s_ok,
            stage=ReviewStage.QC2,
            rework_round=0,
            category=self.f.category,
            frame_number=s_ok.frames[0],
            cvat_object_id=2,
            severity=Severity.MINOR,
            verdict=ErrorVerdict.EDGE,
        )
        cl_ok = _qc2_quality_metrics_for_sample_ids([s_ok.id])
        for key in ("quality_cl", "edge_rate", "defect_error_rate", "defect_rate_by_severity"):
            self.assertFalse(cl_ok[key]["evidence_overflow"])

        # Overflow sample: 2 FAIL + 1 EDGE = 3 > 2 checked -> evidence_overflow=True with clamped percentages.
        j_ov = self.f.job(status=JobStatus.PENDING_QC2, annotator=self.f.ann2, frame_count=5, cvat_job_id=9741)
        s_ov = ensure_qc2_sample(j_ov)
        assert s_ov is not None
        AuditSample.objects.filter(pk=s_ov.pk).update(
            result=AuditSample.Result.REJECT,
            checked_object_count=2,
            reviewed_by=self.f.qc2,
            reviewed_at=timezone.now(),
        )
        for obj_id, verdict in ((1, ErrorVerdict.FAIL), (2, ErrorVerdict.FAIL), (3, ErrorVerdict.EDGE)):
            ReviewError.objects.create(
                job=j_ov,
                audit_sample=s_ov,
                stage=ReviewStage.QC2,
                rework_round=0,
                category=self.f.category,
                frame_number=s_ov.frames[0],
                cvat_object_id=obj_id,
                severity=Severity.MAJOR,
                verdict=verdict,
            )
        cl_ov = _qc2_quality_metrics_for_sample_ids([s_ov.id])
        self.assertEqual(cl_ov["quality_cl"]["value"], 0.0)
        self.assertEqual(cl_ov["defect_error_rate"]["value"], 100.0)
        self.assertEqual(cl_ov["edge_rate"]["value"], 50.0)
        for key in ("quality_cl", "edge_rate", "defect_error_rate", "defect_rate_by_severity"):
            self.assertTrue(cl_ov[key]["evidence_overflow"])

    def test_zero_checked_object_count_empty_population_and_overflow_cl12(self) -> None:
        from analytics.kpi import evaluate_single_batch_cl12
        from analytics.metrics import _qc2_quality_metrics_for_sample_ids
        from projects.models import Batch

        self.f.project.quality_cl_threshold = Decimal("95.0")
        self.f.project.defect_rate_threshold = Decimal("5.0")
        self.f.project.save(update_fields=["quality_cl_threshold", "defect_rate_threshold"])
        now = timezone.now()

        # 1. 100%-measured empty CVAT batch (checked_object_count=0, 0 errors): value=None, empty_measured_population=True, CL12=pass.
        b_empty = Batch.objects.create(project=self.f.project, dataset=self.f.dataset, name="B-Empty-0")
        j_empty = self.f.job(
            batch=b_empty, status=JobStatus.PENDING_QC2, annotator=self.f.ann1, frame_count=5, cvat_job_id=9750
        )
        s_empty = ensure_qc2_sample(j_empty)
        assert s_empty is not None
        AuditSample.objects.filter(pk=s_empty.pk).update(
            result=AuditSample.Result.PASS,
            checked_object_count=0,
            reviewed_by=self.f.qc2,
            reviewed_at=now,
        )
        cl_empty = _qc2_quality_metrics_for_sample_ids([s_empty.id])
        for key in ("quality_cl", "edge_rate", "defect_error_rate", "defect_rate_by_severity"):
            self.assertIsNone(cl_empty[key]["value"])
            self.assertEqual(cl_empty[key]["status"], "pending_definition")
            self.assertEqual(cl_empty[key]["checked_objects"], 0)
            self.assertFalse(cl_empty[key]["evidence_overflow"])
            self.assertTrue(cl_empty[key]["empty_measured_population"])

        gate_empty = evaluate_single_batch_cl12(self.f.project, b_empty.id)
        self.assertEqual(gate_empty["status"], "pass")
        self.assertEqual(gate_empty["reasons"], [])
        self.assertIsNone(gate_empty["quality_cl"])
        self.assertIsNone(gate_empty["defect_error_rate"])
        self.assertEqual(gate_empty["coverage_pct"], 100.0)

        # 2. Mixed CVAT batch (sample 1: checked=0, sample 2: checked=None) -> remains pending with incomplete_sample_coverage.
        b_mixed = Batch.objects.create(project=self.f.project, dataset=self.f.dataset, name="B-Empty-Mixed")
        j_m1 = self.f.job(
            batch=b_mixed, status=JobStatus.PENDING_QC2, annotator=self.f.ann1, frame_count=5, cvat_job_id=9751
        )
        j_m2 = self.f.job(
            batch=b_mixed, status=JobStatus.PENDING_QC2, annotator=self.f.ann2, frame_count=5, cvat_job_id=9752
        )
        s_m1 = ensure_qc2_sample(j_m1)
        s_m2 = ensure_qc2_sample(j_m2)
        assert s_m1 is not None and s_m2 is not None
        AuditSample.objects.filter(pk=s_m1.pk).update(
            result=AuditSample.Result.PASS, checked_object_count=0, reviewed_by=self.f.qc2, reviewed_at=now
        )
        AuditSample.objects.filter(pk=s_m2.pk).update(
            result=AuditSample.Result.PASS, checked_object_count=None, reviewed_by=self.f.qc2, reviewed_at=now
        )
        gate_mixed = evaluate_single_batch_cl12(self.f.project, b_mixed.id)
        self.assertEqual(gate_mixed["status"], "pending")
        self.assertTrue(any(r["code"] == "incomplete_sample_coverage" for r in gate_mixed["reasons"]))

        # 3. Zero checked objects with non-missing FAIL error -> evidence_overflow=True, CL12=fail.
        b_bad = Batch.objects.create(project=self.f.project, dataset=self.f.dataset, name="B-Empty-Overflow")
        j_bad = self.f.job(
            batch=b_bad, status=JobStatus.PENDING_QC2, annotator=self.f.ann1, frame_count=5, cvat_job_id=9753
        )
        s_bad = ensure_qc2_sample(j_bad)
        assert s_bad is not None
        AuditSample.objects.filter(pk=s_bad.pk).update(
            result=AuditSample.Result.REJECT, checked_object_count=0, reviewed_by=self.f.qc2, reviewed_at=now
        )
        ReviewError.objects.create(
            job=j_bad,
            audit_sample=s_bad,
            stage=ReviewStage.QC2,
            rework_round=0,
            category=self.f.category,
            frame_number=s_bad.frames[0],
            cvat_object_id=42,
            is_missing_object=False,
            severity=Severity.MAJOR,
            verdict=ErrorVerdict.FAIL,
        )
        cl_bad = _qc2_quality_metrics_for_sample_ids([s_bad.id])
        for key in ("quality_cl", "edge_rate", "defect_error_rate", "defect_rate_by_severity"):
            self.assertIsNone(cl_bad[key]["value"])
            self.assertEqual(cl_bad[key]["status"], "pending_definition")
            self.assertTrue(cl_bad[key]["evidence_overflow"])
            self.assertFalse(cl_bad[key]["empty_measured_population"])
        self.assertEqual(cl_bad["quality_cl"]["fail_objects"], 1)
        self.assertEqual(cl_bad["defect_rate_by_severity"]["major_count"], 1)

        gate_bad = evaluate_single_batch_cl12(self.f.project, b_bad.id)
        self.assertEqual(gate_bad["status"], "fail")
        self.assertTrue(any(r["code"] == "inconsistent_zero_population_errors" for r in gate_bad["reasons"]))

    def test_my_dashboard_anno_fpy_matches_cl01_and_excludes_qc2_rework_and_annotation_rejected(self) -> None:
        from accounts.datetime_utils import app_timezone

        tz = app_timezone()
        fixed_now = datetime(2026, 11, 25, 14, 0, tzinfo=tz)
        ts_b_first_qc1_pass = datetime(2026, 11, 11, 10, 0, tzinfo=tz)
        ts_b_qc2_reject = datetime(2026, 11, 17, 10, 0, tzinfo=tz)
        ts_a_qc1_reject = datetime(2026, 11, 24, 10, 0, tzinfo=tz)
        ts_c_ann_reject = datetime(2026, 11, 24, 12, 0, tzinfo=tz)
        ts_b_second_qc1_pass = datetime(2026, 11, 25, 11, 0, tzinfo=tz)

        # Job A: rejected by QC1 on round 0 and still in REWORK -> included in current week denominator.
        job_a = self.f.job(
            status=JobStatus.REWORK,
            annotator=self.f.ann1,
            first_qc1_result=FirstQc1Result.REJECT,
            rework_round=1,
            total_rework_rounds=1,
            status_changed_at=ts_a_qc1_reject,
        )
        log_a = ActivityLog.record(
            project=self.f.project,
            actor=self.f.qc1,
            action="qc1.reject",
            target=job_a,
            job=job_a,
            before={"status": JobStatus.QC1_REVIEWING},
            after={"status": JobStatus.REWORK, "rework_round": 1},
        )
        ActivityLog.objects.filter(pk=log_a.pk).update(created_at=ts_a_qc1_reject)

        # Job B: passed QC1 on round 0, rejected by QC2, then passed QC1 again in a later (current) week ->
        # counted ONLY in the week of its first QC1 pass as first_pass=1.
        job_b = self.f.job(
            status=JobStatus.PENDING_QC2,
            annotator=self.f.ann1,
            first_qc1_result=FirstQc1Result.PASS,
            rework_round=1,
            total_rework_rounds=1,
            qc1_completed_at=ts_b_second_qc1_pass,
            status_changed_at=ts_b_second_qc1_pass,
        )
        log_b1 = ActivityLog.record(
            project=self.f.project,
            actor=self.f.qc1,
            action="qc1.pass",
            target=job_b,
            job=job_b,
            before={"status": JobStatus.QC1_REVIEWING},
            after={"status": JobStatus.PENDING_QC2, "rework_round": 0},
        )
        ActivityLog.objects.filter(pk=log_b1.pk).update(created_at=ts_b_first_qc1_pass)
        log_b2 = ActivityLog.record(
            project=self.f.project,
            actor=self.f.qc2,
            action="qc2.reject",
            target=job_b,
            job=job_b,
            before={"status": JobStatus.PENDING_QC2},
            after={"status": JobStatus.REWORK, "rework_round": 1},
        )
        ActivityLog.objects.filter(pk=log_b2.pk).update(created_at=ts_b_qc2_reject)
        log_b3 = ActivityLog.record(
            project=self.f.project,
            actor=self.f.qc1,
            action="qc1.pass",
            target=job_b,
            job=job_b,
            before={"status": JobStatus.QC1_REVIEWING},
            after={"status": JobStatus.PENDING_QC2, "rework_round": 1},
        )
        ActivityLog.objects.filter(pk=log_b3.pk).update(created_at=ts_b_second_qc1_pass)

        # Job C: moved ANNOTATING -> REWORK via CVAT annotation/rejected -> excluded from both _fpy_stats and _anno_fpy.
        job_c = self.f.job(
            status=JobStatus.REWORK,
            annotator=self.f.ann1,
            first_qc1_result="",
            rework_round=1,
            total_rework_rounds=1,
            cvat_stage="annotation",
            cvat_state="rejected",
            status_changed_at=ts_c_ann_reject,
        )
        log_c = ActivityLog.record(
            project=self.f.project,
            actor=None,
            action="job.status",
            target=job_c,
            job=job_c,
            before={"status": JobStatus.ANNOTATING},
            after={"status": JobStatus.REWORK, "rework_round": 1},
        )
        ActivityLog.objects.filter(pk=log_c.pk).update(created_at=ts_c_ann_reject)

        with patch("django.utils.timezone.now", return_value=fixed_now):
            my_res = self.ann1.get(self.f.url("my/dashboard/"))
            ov_res = self.pm.get(self.f.url("overview/"))

        self.assertEqual(my_res.status_code, 200, my_res.data)
        self.assertEqual(ov_res.status_code, 200, ov_res.data)

        # /overview/ CL01 excludes Job C (annotation/rejected): 1 first-pass (Job B) / 2 decided (Job A + Job B).
        ov_fpy = ov_res.data["metrics"]["first_pass_yield"]
        self.assertEqual(ov_fpy["passed"], 1)
        self.assertEqual(ov_fpy["total"], 2)
        self.assertEqual(ov_fpy["value"], 50.0)

        # /my/dashboard/ _anno_fpy matches CL01 and buckets each job once at its first QC1 decision week.
        week_current = f"T{fixed_now.date().isocalendar()[1]}"
        week_b_first = f"T{ts_b_first_qc1_pass.date().isocalendar()[1]}"
        week_b_qc2 = f"T{ts_b_qc2_reject.date().isocalendar()[1]}"
        self.assertNotEqual(week_b_first, week_current)

        fpy = my_res.data["fpy"]
        self.assertEqual(fpy["week"], week_current)
        self.assertEqual(fpy["total"], 1)
        self.assertEqual(fpy["passed"], 1)
        self.assertEqual(fpy["first_pass"], 0)
        self.assertEqual(fpy["value"], 0.0)
        self.assertEqual(fpy["delta"], -100.0)

        by_week = {row["week"]: row for row in fpy["weeks"]}
        self.assertEqual(len(fpy["weeks"]), 6)
        self.assertEqual(
            by_week[week_b_first],
            {"week": week_b_first, "passed": 1, "total": 1, "first_pass": 1, "value": 100.0},
        )
        self.assertEqual(
            by_week[week_b_qc2],
            {"week": week_b_qc2, "passed": 0, "total": 0, "first_pass": 0, "value": None},
        )
        self.assertEqual(
            by_week[week_current],
            {"week": week_current, "passed": 1, "total": 1, "first_pass": 0, "value": 0.0},
        )
        self.assertEqual(sum(row["total"] for row in fpy["weeks"]), 2)
        self.assertEqual(sum(row["first_pass"] for row in fpy["weeks"]), 1)

    def test_qc2_quality_metrics_expose_sample_coverage_counts(self) -> None:
        from analytics.metrics import _qc2_quality_metrics_for_sample_ids

        now = timezone.now()
        metric_keys = ("quality_cl", "edge_rate", "defect_error_rate", "defect_rate_by_severity")

        j1 = self.f.job(status=JobStatus.PENDING_QC2, annotator=self.f.ann1, frame_count=5, cvat_job_id=9760)
        j2 = self.f.job(status=JobStatus.PENDING_QC2, annotator=self.f.ann2, frame_count=5, cvat_job_id=9761)
        s1 = ensure_qc2_sample(j1)
        s2 = ensure_qc2_sample(j2)
        assert s1 is not None and s2 is not None

        # (a) 0/2 measured -> pending_definition with measured_samples=0, total_decided_samples=2.
        AuditSample.objects.filter(pk__in=[s1.pk, s2.pk]).update(
            result=AuditSample.Result.PASS,
            checked_object_count=None,
            reviewed_by=self.f.qc2,
            reviewed_at=now,
        )
        cl_zero = _qc2_quality_metrics_for_sample_ids([s1.id, s2.id])
        ov_zero = self.pm.get(self.f.url("overview/")).data["metrics"]
        qc2_zero = self.qc2.get(self.f.url("qc2-summary/")).data
        for payload in (cl_zero, ov_zero, qc2_zero):
            for key in metric_keys:
                self.assertEqual(payload[key]["status"], "pending_definition")
                self.assertIsNone(payload[key]["value"])
                self.assertEqual(payload[key]["measured_samples"], 0)
                self.assertEqual(payload[key]["total_decided_samples"], 2)

        # (b) 1/2 partial coverage -> status="ok", measured_samples=1, total_decided_samples=2.
        AuditSample.objects.filter(pk=s1.pk).update(checked_object_count=10)
        ReviewError.objects.create(
            job=j1,
            audit_sample=s1,
            stage=ReviewStage.QC2,
            rework_round=0,
            category=self.f.category,
            frame_number=s1.frames[0],
            cvat_object_id=1,
            severity=Severity.MAJOR,
            verdict=ErrorVerdict.FAIL,
        )
        ReviewError.objects.create(
            job=j1,
            audit_sample=s1,
            stage=ReviewStage.QC2,
            rework_round=0,
            category=self.f.category,
            frame_number=s1.frames[0],
            cvat_object_id=2,
            severity=Severity.MINOR,
            verdict=ErrorVerdict.EDGE,
        )
        cl_partial = _qc2_quality_metrics_for_sample_ids([s1.id, s2.id])
        ov_partial = self.pm.get(self.f.url("overview/")).data["metrics"]
        qc2_partial = self.qc2.get(self.f.url("qc2-summary/")).data
        for payload in (cl_partial, ov_partial, qc2_partial):
            for key in metric_keys:
                self.assertEqual(payload[key]["status"], "ok")
                self.assertEqual(payload[key]["measured_samples"], 1)
                self.assertEqual(payload[key]["total_decided_samples"], 2)
            self.assertEqual(payload["quality_cl"]["value"], 90.0)
            self.assertEqual(payload["edge_rate"]["value"], 10.0)
            self.assertEqual(payload["defect_error_rate"]["value"], 10.0)
            self.assertEqual(
                payload["defect_rate_by_severity"]["value"],
                {"minor": 0.0, "major": 10.0, "critical": 0.0},
            )

        # (c) 2/2 full coverage -> status="ok", measured_samples=2, total_decided_samples=2.
        AuditSample.objects.filter(pk=s2.pk).update(checked_object_count=10)
        cl_full = _qc2_quality_metrics_for_sample_ids([s1.id, s2.id])
        ov_full = self.pm.get(self.f.url("overview/")).data["metrics"]
        qc2_full = self.qc2.get(self.f.url("qc2-summary/")).data
        for payload in (cl_full, ov_full, qc2_full):
            for key in metric_keys:
                self.assertEqual(payload[key]["status"], "ok")
                self.assertEqual(payload[key]["measured_samples"], 2)
                self.assertEqual(payload[key]["total_decided_samples"], 2)
            self.assertEqual(payload["quality_cl"]["value"], 95.0)
            self.assertEqual(payload["edge_rate"]["value"], 5.0)
            self.assertEqual(payload["defect_error_rate"]["value"], 5.0)
            self.assertEqual(
                payload["defect_rate_by_severity"]["value"],
                {"minor": 0.0, "major": 5.0, "critical": 0.0},
            )

    def test_fpy_legacy_fallback_edges_annotation_rejected_import_and_post_pre_qc1_pass(self) -> None:
        from analytics.metrics import _fpy_stats
        from cvat_integration.sync import import_task_jobs

        now = timezone.now()

        class _ImportAnnotationRejectedClient:
            def get_task(self, task_id: int) -> dict[str, object]:
                return {"id": task_id, "name": "Task Import Ann Rej"}

            def list_task_jobs(self, task_id: int) -> list[dict[str, object]]:
                return [
                    {"id": 9901, "type": "annotation", "stage": "annotation", "state": "rejected"},
                ]

        import_task_jobs(self.f.batch, 399, self.f.pm, client=_ImportAnnotationRejectedClient())
        j_imp_ann = self.f.batch.jobs.get(cvat_job_id=9901)
        j_imp_ann.annotator = self.f.ann1
        j_imp_ann.first_qc1_result = ""
        j_imp_ann.status_changed_at = now
        j_imp_ann.save(update_fields=["annotator", "first_qc1_result", "status_changed_at"])

        # Pre-existing direct annotation/rejected import row without after__cvat_stage on job.import log
        j_legacy_imp_ann = self.f.job(
            status=JobStatus.REWORK,
            annotator=self.f.ann1,
            first_qc1_result="",
            rework_round=1,
            total_rework_rounds=1,
            cvat_stage="annotation",
            cvat_state="rejected",
            status_changed_at=now,
        )
        ActivityLog.record(
            project=self.f.project,
            actor=self.f.pm,
            action="job.import",
            target=j_legacy_imp_ann,
            job=j_legacy_imp_ann,
            after={"status": JobStatus.REWORK, "annotator": self.f.ann1.pk},
        )

        # Job hit ANNOTATING -> REWORK (annotation/rejected), then passed its FIRST QC1 review with first_qc1_result=""
        j_pre_then_pass = self.f.job(
            status=JobStatus.PENDING_QC2,
            annotator=self.f.ann1,
            first_qc1_result="",
            rework_round=1,
            total_rework_rounds=1,
            qc1_completed_at=now,
            status_changed_at=now,
        )
        ActivityLog.record(
            project=self.f.project,
            actor=None,
            action="job.status",
            target=j_pre_then_pass,
            job=j_pre_then_pass,
            before={"status": JobStatus.ANNOTATING},
            after={"status": JobStatus.REWORK, "rework_round": 1},
        )
        ActivityLog.record(
            project=self.f.project,
            actor=self.f.qc1,
            action="qc1.pass",
            target=j_pre_then_pass,
            job=j_pre_then_pass,
            before={"status": JobStatus.QC1_REVIEWING},
            after={"status": JobStatus.PENDING_QC2, "rework_round": 1},
        )

        # Imported validation/rejected legacy row (first_qc1_result="") must still count as QC1 reject.
        j_val_rej = self.f.job(
            status=JobStatus.REWORK,
            annotator=self.f.ann1,
            first_qc1_result="",
            rework_round=1,
            total_rework_rounds=1,
            cvat_stage="validation",
            cvat_state="rejected",
            status_changed_at=now,
        )

        stats = _fpy_stats(
            self.f.project.jobs.filter(pk__in=[j_imp_ann.pk, j_legacy_imp_ann.pk, j_pre_then_pass.pk, j_val_rej.pk])
        )
        self.assertEqual(stats, {"passed": 1, "total": 2, "value": 50.0})

        my_res = self.ann1.get(self.f.url("my/dashboard/"))
        self.assertEqual(my_res.status_code, 200, my_res.data)
        self.assertEqual(my_res.data["fpy"]["first_pass"], 1)
        self.assertEqual(my_res.data["fpy"]["total"], 2)
        self.assertEqual(my_res.data["fpy"]["value"], 50.0)
