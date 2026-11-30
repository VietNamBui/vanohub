from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from django.db import IntegrityError, connection
from django.db.models import RestrictedError
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from accounts.models import Role, RoleAssignment
from accounts.testing import ProjectFixture, make_user
from cvat_integration.client import CvatError
from cvat_integration.models import CvatAccount
from jobs.models import FirstQc1Result, Job, JobStatus, ReworkScope
from projects.models import ActivityLog, Batch, DataStatus, EscalationPolicy, UserNotification
from teams.models import Team, TeamMember

from .models import Audit, AuditSample, ErrorCategory, ErrorVerdict, ReviewError, ReviewStage
from .qc1 import qc1_pass, qc1_reject
from .qc2 import ensure_qc2_sample, four_eyes_conflicts, get_stage_history, pick_auditor, pick_frames


class FrameSamplingTests(TestCase):
    """QC2 kiểm MỌI job qua QC1, mỗi job sampling_rate % số frame (làm tròn lên, ít nhất 1)."""

    def setUp(self) -> None:
        self.f = ProjectFixture()
        self.f.project.sampling_rate = 20
        self.f.project.save()

    def test_frame_count_rounds_up_with_minimum_one(self) -> None:
        job = self.f.job(frame_count=10, cvat_start_frame=100)
        frames = pick_frames(job, 20)
        self.assertEqual(len(frames), 2)
        self.assertTrue(all(100 <= f < 110 for f in frames))
        self.assertEqual(len(pick_frames(self.f.job(frame_count=11), 20)), 3)
        self.assertEqual(len(pick_frames(self.f.job(frame_count=1), 20)), 1)

    def test_same_job_and_round_gives_same_frames(self) -> None:
        job = self.f.job(frame_count=50)
        self.assertEqual(pick_frames(job, 20), pick_frames(job, 20))

    def test_every_pending_qc2_job_gets_one_open_sample_in_task_audit(self) -> None:
        jobs = [self.f.job(frame_count=10) for _ in range(3)]
        for job in jobs:
            ensure_qc2_sample(job)
            ensure_qc2_sample(job)
        self.assertEqual(AuditSample.objects.count(), 3)
        self.assertEqual(Audit.objects.filter(batch=self.f.batch).count(), 1)
        first = AuditSample.objects.first()
        assert first is not None
        self.assertEqual(first.auditor, self.f.qc2)

    def test_jobs_not_waiting_for_qc2_get_no_sample(self) -> None:
        self.assertIsNone(ensure_qc2_sample(self.f.job(status=JobStatus.PENDING_QC1)))
        self.assertIsNone(ensure_qc2_sample(self.f.job(status=JobStatus.QC1_PASSED)))

    def test_auto_assign_respects_four_eyes(self) -> None:
        job = self.f.job(annotator=self.f.qc2, frame_count=5)
        sample = ensure_qc2_sample(job)
        assert sample is not None
        self.assertIsNone(sample.auditor)

    def test_pick_frames_supports_frame_step_deleted_included_and_stop_frame(self) -> None:
        from cvat_integration.schemas import CvatJobMetaPayload

        job = self.f.job(frame_count=5, cvat_start_frame=10)
        # step=2 trên [10..18] trừ frame 12 → hợp lệ: [10, 14, 16, 18] (4 frame, rate 50% → 2 frame)
        sampled = pick_frames(job, 50, frame_step=2, deleted_frames=[12], stop_frame=18)
        self.assertEqual(len(sampled), 2)
        self.assertTrue(all(f in {10, 14, 16, 18} for f in sampled))
        self.assertEqual(sampled, pick_frames(job, 50, frame_step=2, deleted_frames=[12], stop_frame=18))

        # Hỗ trợ truyền CvatJobMetaPayload và included_frames
        meta = CvatJobMetaPayload.model_validate(
            {
                "size": 5,
                "start_frame": 10,
                "stop_frame": 18,
                "frame_filter": "step=2",
                "deleted_frames": [14],
                "included_frames": [10, 14, 16, 20],
            }
        )
        sampled_meta = pick_frames(job, 50, meta=meta)
        self.assertEqual(len(sampled_meta), 1)
        self.assertIn(sampled_meta[0], {10, 16})

        # Tất cả frame bị xoá → trả [] an toàn
        self.assertEqual(pick_frames(job, 20, included_frames=[14], deleted_frames=[14]), [])


class Qc2ReviewTests(TestCase):
    def setUp(self) -> None:
        self.f = ProjectFixture()
        self.pm = self.f.client(self.f.pm)
        self.qc2 = self.f.client(self.f.qc2)
        self.job = self.f.job(frame_count=10)
        sample = ensure_qc2_sample(self.job)
        assert sample is not None
        self.sample = sample

    def test_audits_create_validates_capability_and_payload(self) -> None:
        self.assertEqual(self.qc2.post(self.f.url("audits/"), {}, format="json").status_code, 403)
        bad = self.pm.post(self.f.url("audits/"), {"batch": self.f.batch.id}, format="json")
        self.assertEqual(bad.status_code, 400)
        listed = self.pm.get(self.f.url("audits/")).data
        self.assertEqual((len(listed), listed[0]["sample_count"]), (1, 1))

    def test_qc2_passes_job_and_leaves_checked_object_count_none(self) -> None:
        listed = self.qc2.get(self.f.url("audit-samples/?result=pending")).data
        self.assertEqual([s["id"] for s in listed], [self.sample.id])
        self.assertEqual(len(listed[0]["frames"]), 5)  # 50% của 10 frame
        self.assertEqual(listed[0]["job_name"], self.job.name)
        self.assertEqual(listed[0]["batch_name"], self.f.batch.name)
        self.assertEqual(listed[0]["dataset_name"], self.f.dataset.name)
        response = self.qc2.post(self.f.url(f"audit-samples/{self.sample.id}/pass/"), {}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        self.job.refresh_from_db()
        self.sample.refresh_from_db()
        self.assertEqual(self.job.status, JobStatus.APPROVED)
        # Không ghi khống checked_object_count=0 trên job chưa chốt mẫu số theo frame
        self.assertIsNone(self.sample.checked_object_count)

    def test_reject_sends_job_to_rework_and_next_round_gets_new_sample(self) -> None:
        sampled_frame = self.sample.frames[0]
        body = {
            "errors": [
                {
                    "category": self.f.category.id,
                    "frame_number": sampled_frame,
                    "cvat_object_id": 7,
                    "verdict": ErrorVerdict.FAIL,
                    "location": f"frame {sampled_frame}",
                }
            ],
            "comment": "x",
        }
        response = self.qc2.post(self.f.url(f"audit-samples/{self.sample.id}/reject/"), body, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        job = Job.objects.get(pk=self.job.pk)
        self.assertEqual((job.status, job.rework_round, job.total_rework_rounds), (JobStatus.REWORK, 1, 1))
        err = ReviewError.objects.get(job=job, stage=ReviewStage.QC2)
        self.assertEqual((err.frame_number, err.cvat_object_id, err.verdict, err.is_missing_object), (sampled_frame, 7, "fail", False))
        # Sửa xong, qua QC1 lại → vào Chờ QC2 → lượt QC2 mới
        job.status = JobStatus.PENDING_QC2
        job.save(update_fields=["status"])
        second = ensure_qc2_sample(job)
        assert second is not None
        self.assertNotEqual(second.pk, self.sample.pk)
        self.assertEqual(second.rework_round, 1)

    def test_structured_review_error_validation(self) -> None:
        # 1. is_missing_object=True kèm cvat_object_id bị từ chối (400)
        res_obj = self.qc2.post(
            self.f.url(f"audit-samples/{self.sample.id}/reject/"),
            {
                "errors": [
                    {
                        "category": self.f.category.id,
                        "frame_number": 2,
                        "cvat_object_id": 9,
                        "is_missing_object": True,
                    }
                ]
            },
            format="json",
        )
        self.assertEqual(res_obj.status_code, 400)

        # 2. is_missing_object=True kèm verdict="edge" bị từ chối (400)
        res_edge = self.qc2.post(
            self.f.url(f"audit-samples/{self.sample.id}/reject/"),
            {
                "errors": [
                    {
                        "category": self.f.category.id,
                        "frame_number": 2,
                        "is_missing_object": True,
                        "verdict": ErrorVerdict.EDGE,
                    }
                ]
            },
            format="json",
        )
        self.assertEqual(res_edge.status_code, 400)

        # 3. cvat_object_id=0 bị từ chối (phải >= 1)
        res_zero = self.qc2.post(
            self.f.url(f"audit-samples/{self.sample.id}/reject/"),
            {"errors": [{"category": self.f.category.id, "cvat_object_id": 0}]},
            format="json",
        )
        self.assertEqual(res_zero.status_code, 400)

        # 4. Hợp lệ: is_missing_object=True, cvat_object_id=None, verdict="fail" trên frame thuộc mẫu
        sampled_frame = self.sample.frames[0]
        res_ok = self.qc2.post(
            self.f.url(f"audit-samples/{self.sample.id}/reject/"),
            {
                "errors": [
                    {
                        "category": self.f.category.id,
                        "frame_number": sampled_frame,
                        "is_missing_object": True,
                        "verdict": ErrorVerdict.FAIL,
                    }
                ]
            },
            format="json",
        )
        self.assertEqual(res_ok.status_code, 200, res_ok.data)
        err = ReviewError.objects.get(job=self.job, stage=ReviewStage.QC2)
        self.assertTrue(err.is_missing_object)
        self.assertIsNone(err.cvat_object_id)
        self.assertEqual(err.verdict, ErrorVerdict.FAIL)

    def test_reject_without_errors_is_refused(self) -> None:
        response = self.qc2.post(self.f.url(f"audit-samples/{self.sample.id}/reject/"), {"errors": []}, format="json")
        self.assertEqual(response.status_code, 400)

    def test_exceeding_max_rework_rounds_escalates_and_respects_warn_only(self) -> None:
        Job.objects.filter(pk=self.job.pk).update(rework_round=2, total_rework_rounds=2)
        self.f.project.escalation_policy = EscalationPolicy.WARN_ONLY
        self.f.project.save(update_fields=["escalation_policy"])

        body = {"errors": [{"category": self.f.category.id, "frame_number": self.sample.frames[0]}]}
        res = self.qc2.post(self.f.url(f"audit-samples/{self.sample.id}/reject/"), body, format="json")
        self.assertEqual(res.status_code, 200, res.data)

        self.job.refresh_from_db()
        self.assertTrue(self.job.is_escalated)
        self.assertTrue(
            UserNotification.objects.filter(
                recipient=self.f.pm, job=self.job, category=UserNotification.Category.ESCALATED
            ).exists()
        )
        # Với WARN_ONLY, annotator vẫn được tiếp tục sửa dù is_escalated=True
        ann_client = self.f.client(self.job.annotator)
        self.assertEqual(
            ann_client.post(self.f.url(f"annotator/jobs/{self.job.id}/start/"), {}, format="json").status_code,
            200,
        )

    def test_four_eyes_blocks_auditing_own_annotation(self) -> None:
        Job.objects.filter(pk=self.job.pk).update(annotator=self.f.pm)
        response = self.pm.post(self.f.url(f"audit-samples/{self.sample.id}/pass/"), {}, format="json")
        self.assertEqual(response.status_code, 403)

    def test_qc2_cannot_review_sample_assigned_to_someone_else(self) -> None:
        other = make_user("qc2_other", Role.QC2, project=self.f.project)
        AuditSample.objects.filter(pk=self.sample.pk).update(auditor=other)
        response = self.qc2.post(self.f.url(f"audit-samples/{self.sample.id}/pass/"), {}, format="json")
        self.assertIn(response.status_code, (403, 404))

    def test_qc2_only_can_read_error_categories_but_not_edit(self) -> None:
        self.assertEqual(self.qc2.get(self.f.url("error-categories/")).status_code, 200)
        response = self.qc2.post(self.f.url("error-categories/"), {"name": "X"}, format="json")
        self.assertEqual(response.status_code, 403)


class DeletionRulesTests(TestCase):
    """Loại lỗi đang được dùng không xoá riêng được, nhưng xoá cả organization thì được."""

    def setUp(self) -> None:
        self.f = ProjectFixture()
        job = self.f.job()
        ReviewError.objects.create(job=job, stage=ReviewStage.QC2, rework_round=0, category=self.f.category, severity="minor")

    def test_category_in_use_cannot_be_deleted(self) -> None:
        with self.assertRaises(RestrictedError):
            self.f.category.delete()

    def test_project_with_review_errors_can_be_deleted(self) -> None:
        self.f.project.delete()
        self.assertFalse(ReviewError.objects.exists())


class Qc2ScreensTests(TestCase):
    """Mọi tài khoản QC2 có Tổng quan (số liệu của mình). Quy tắc QC2 (tỉ lệ frame) chỉ PM xem."""

    def setUp(self) -> None:
        self.f = ProjectFixture()
        self.jobs = [self.f.job(frame_count=10) for _ in range(3)]
        self.samples = [ensure_qc2_sample(job) for job in self.jobs]
        self.pm = self.f.client(self.f.pm)
        self.qc2 = self.f.client(self.f.qc2)

    def test_qc2_only_sees_own_dashboard_but_no_strategy(self) -> None:
        summary = self.qc2.get(self.f.url("qc2-summary/"))
        self.assertEqual(summary.status_code, 200)
        self.assertEqual(summary.data["scope"], "mine")
        self.assertEqual(self.qc2.get(self.f.url("audit-strategy/")).status_code, 403)

    def test_pm_strategy_with_history_and_stats(self) -> None:
        self.pm.patch(self.f.url("settings/"), {"sampling_rate": 30}, format="json")
        data = self.pm.get(self.f.url("audit-strategy/")).data
        self.assertTrue(data["can_edit"])
        self.assertEqual(data["sampling_rate"], 30)
        self.assertEqual(data["history"][0]["after"], {"sampling_rate": 30})
        self.assertEqual(data["stats"]["pending"], 3)

    def test_pm_summary_has_kpi_comparison_trend_and_pending_definition_metrics(self) -> None:
        sample0 = self.samples[0]
        assert sample0 is not None
        self.qc2.post(self.f.url(f"audit-samples/{sample0.id}/pass/"), {}, format="json")
        data = self.pm.get(self.f.url("qc2-summary/?period=week")).data
        self.assertEqual(data["kpi"]["current"]["passed"], 1)
        self.assertEqual(data["kpi"]["previous"]["audited"], 0)
        self.assertEqual(len(data["trend"]), 7)
        self.assertEqual(data["trend"][-1]["audited"], 1)
        self.assertEqual(data["audit_speed"]["status"], "pending_definition")
        self.assertEqual(data["error_percent_in_job"]["status"], "pending_definition")
        self.assertIsNone(data["error_percent_in_job"]["value"])
        self.assertEqual(data["quality_cl"]["status"], "pending_definition")
        self.assertIsNone(data["quality_cl"]["value"])
        self.assertEqual(data["defect_rate_by_severity"]["status"], "pending_definition")
        self.assertIsNone(data["defect_rate_by_severity"]["value"])


class Qc1WorkflowTests(TestCase):
    """Kiểm thử Level 1 QC: phân quyền, Hybrid A2 anti-deadlock, luật bốn mắt, pool team, atomic rollback."""

    def setUp(self) -> None:
        self.f = ProjectFixture()
        self.job = self.f.job(status=JobStatus.PENDING_QC1, annotator=self.f.ann1)
        self.pm = self.f.client(self.f.pm)
        self.qc1 = self.f.client(self.f.qc1)
        self.ann1 = self.f.client(self.f.ann1)

    def test_annotator_and_qc2_only_cannot_use_qc1_api(self) -> None:
        self.assertEqual(self.ann1.get(self.f.url("qc1/jobs/")).status_code, 403)
        self.assertEqual(self.f.client(self.f.qc2).get(self.f.url("qc1/jobs/")).status_code, 403)

    def test_linear_qc1_pass_transitions_directly_to_pending_qc2_with_sample(self) -> None:
        started = self.qc1.post(self.f.url(f"qc1/jobs/{self.job.id}/start/"), {}, format="json")
        self.assertEqual(started.status_code, 200, started.data)
        self.assertEqual(started.data["status"], JobStatus.QC1_REVIEWING)

        passed = self.qc1.post(self.f.url(f"qc1/jobs/{self.job.id}/pass/"), {"comment": "dat chuan"}, format="json")
        self.assertEqual(passed.status_code, 200, passed.data)
        self.assertEqual(passed.data["status"], JobStatus.PENDING_QC2)
        self.assertEqual(passed.data["first_qc1_result"], FirstQc1Result.PASS)
        self.assertEqual([e["action"] for e in passed.data["timeline"]], ["qc1.start", "qc1.pass"])
        sample = AuditSample.objects.filter(job=self.job, result=AuditSample.Result.PENDING).first()
        self.assertIsNotNone(sample)
        assert sample is not None
        self.assertEqual(sample.auditor_id, self.f.qc2.id)
        self.assertTrue(
            UserNotification.objects.filter(
                recipient=self.f.qc2, category=UserNotification.Category.ASSIGNED, job=self.job
            ).exists()
        )

    def test_hybrid_a2_post_confirm_rework_transitions_directly_to_pending_qc2_with_sample(self) -> None:
        self.f.batch.qc2_confirmed_by = self.f.pm
        self.f.batch.qc2_confirmed_at = timezone.now()
        self.f.batch.save(update_fields=["qc2_confirmed_by", "qc2_confirmed_at"])

        qc1_pool = make_user("qc1_pool_user", Role.QC1, project=self.f.project)
        pool_job = self.f.job(status=JobStatus.PENDING_QC1, annotator=self.f.ann2, frame_count=10)
        Job.objects.filter(pk=pool_job.pk).update(qc1_reviewer=None)

        client = self.f.client(qc1_pool)
        listed = client.get(self.f.url("qc1/jobs/?scope=pool")).data
        self.assertEqual([r["id"] for r in listed["results"]], [pool_job.id])

        passed = client.post(self.f.url(f"qc1/jobs/{pool_job.id}/pass/"), {"comment": "ok"}, format="json")
        self.assertEqual(passed.status_code, 200, passed.data)
        self.assertEqual(passed.data["status"], JobStatus.PENDING_QC2)
        self.assertEqual(passed.data["qc1_reviewer"]["id"], qc1_pool.id)
        sample = AuditSample.objects.get(job=pool_job, result=AuditSample.Result.PENDING)
        self.assertTrue(sample.frames)
        self.assertEqual(sample.auditor_id, self.f.qc2.id)

    def test_qc1_pass_does_not_flip_cvat_rejected_job_to_first_qc1_pass(self) -> None:
        cvat_rw = self.f.job(
            status=JobStatus.PENDING_QC1,
            annotator=self.f.ann2,
            rework_round=1,
            total_rework_rounds=1,
            first_qc1_result="",
        )
        res = self.qc1.post(self.f.url(f"qc1/jobs/{cvat_rw.id}/pass/"), {}, format="json")
        self.assertEqual(res.status_code, 200, res.data)
        cvat_rw.refresh_from_db()
        self.assertEqual(cvat_rw.first_qc1_result, "")

    def test_qc1_reject_records_structured_errors_increments_rework_and_escalates(self) -> None:
        qc2_only_cat = ErrorCategory.objects.create(
            project=self.f.project, name="Chi QC2", applies_to=ErrorCategory.AppliesTo.QC2
        )
        self.assertEqual(
            self.qc1.post(self.f.url(f"qc1/jobs/{self.job.id}/reject/"), {"errors": []}, format="json").status_code,
            400,
        )
        self.assertEqual(
            self.qc1.post(
                self.f.url(f"qc1/jobs/{self.job.id}/reject/"),
                {"errors": [{"category": qc2_only_cat.id}]},
                format="json",
            ).status_code,
            400,
        )

        body = {
            "errors": [
                {
                    "category": self.f.category.id,
                    "frame_number": 5,
                    "cvat_object_id": 12,
                    "verdict": ErrorVerdict.EDGE,
                    "location": "frame 5",
                    "description": "lech box",
                }
            ],
            "comment": "sua lai",
        }
        r1 = self.qc1.post(self.f.url(f"qc1/jobs/{self.job.id}/reject/"), body, format="json")
        self.assertEqual(r1.status_code, 200, r1.data)
        self.assertEqual(r1.data["status"], JobStatus.REWORK)
        self.assertEqual(r1.data["rework_round"], 1)
        self.assertEqual(r1.data["first_qc1_result"], FirstQc1Result.REJECT)
        self.assertFalse(r1.data["is_escalated"])
        err = ReviewError.objects.get(job=self.job, stage=ReviewStage.QC1, rework_round=0)
        self.assertEqual((err.frame_number, err.cvat_object_id, err.verdict), (5, 12, ErrorVerdict.EDGE))

        # Vòng 2 -> 3 (vượt max_rework_rounds=2 → tự bật is_escalated)
        Job.objects.filter(pk=self.job.pk).update(status=JobStatus.QC1_REVIEWING, rework_round=2, total_rework_rounds=2)
        r2 = self.qc1.post(self.f.url(f"qc1/jobs/{self.job.id}/reject/"), body, format="json")
        self.assertEqual(r2.status_code, 200, r2.data)
        self.assertEqual(r2.data["rework_round"], 3)
        self.assertTrue(r2.data["is_escalated"])
        self.assertEqual(ReviewError.objects.filter(job=self.job, stage=ReviewStage.QC1).count(), 2)

    def test_four_eyes_blocks_qc1_on_own_annotated_job(self) -> None:
        dual = make_user("dual_ann_qc1", Role.ANNOTATOR, Role.QC1, project=self.f.project)
        own_job = self.f.job(status=JobStatus.PENDING_QC1, annotator=dual)
        Job.objects.filter(pk=own_job.pk).update(qc1_reviewer=None)

        client = self.f.client(dual)
        self.assertEqual(client.get(self.f.url("qc1/jobs/?scope=all")).data["count"], 0)
        self.assertEqual(client.post(self.f.url(f"qc1/jobs/{own_job.id}/start/"), {}, format="json").status_code, 403)
        self.assertEqual(client.post(self.f.url(f"qc1/jobs/{own_job.id}/pass/"), {}, format="json").status_code, 403)

    def test_qc1_cannot_review_job_assigned_to_another_qc1(self) -> None:
        other_qc1 = make_user("qc1_other", Role.QC1, project=self.f.project)
        client = self.f.client(other_qc1)
        self.assertEqual(client.get(self.f.url(f"qc1/jobs/{self.job.id}/")).status_code, 404)
        self.assertEqual(client.post(self.f.url(f"qc1/jobs/{self.job.id}/pass/"), {}, format="json").status_code, 403)

    def test_end_to_end_hybrid_a2_pipeline_including_post_qc2_rework(self) -> None:
        """Toàn luồng Hybrid A2:
        Anno -> QC1 reject -> Rework -> QC1 pass (QC1_PASSED) -> PM confirm-qc2 -> QC2 reject
        -> Rework -> QC1 pass (thẳng PENDING_QC2 + auto sample) -> QC2 pass (APPROVED).
        """
        job = self.f.job(status=JobStatus.PENDING_ANNOTATION, annotator=self.f.ann1, frame_count=10)
        qc2 = self.f.client(self.f.qc2)

        self.assertEqual(self.ann1.post(self.f.url(f"annotator/jobs/{job.id}/start/"), {}, format="json").status_code, 200)
        self.assertEqual(self.ann1.post(self.f.url(f"annotator/jobs/{job.id}/submit/"), {}, format="json").status_code, 200)
        self.assertEqual(self.qc1.post(self.f.url(f"qc1/jobs/{job.id}/start/"), {}, format="json").status_code, 200)
        self.assertEqual(
            self.qc1.post(
                self.f.url(f"qc1/jobs/{job.id}/reject/"),
                {"errors": [{"category": self.f.category.id, "description": "sai"}]},
                format="json",
            ).status_code,
            200,
        )

        detail = self.ann1.get(self.f.url(f"annotator/jobs/{job.id}/")).data
        self.assertEqual(detail["status"], JobStatus.REWORK)
        self.assertEqual(len(detail["errors"]), 1)

        self.assertEqual(self.ann1.post(self.f.url(f"annotator/jobs/{job.id}/start/"), {}, format="json").status_code, 200)
        self.assertEqual(self.ann1.post(self.f.url(f"annotator/jobs/{job.id}/submit/"), {}, format="json").status_code, 200)
        p1 = self.qc1.post(self.f.url(f"qc1/jobs/{job.id}/pass/"), {}, format="json")
        self.assertEqual(p1.status_code, 200)
        self.assertEqual(p1.data["status"], JobStatus.PENDING_QC2)

        # Đưa job setUp sang QC1_PASSED để kiểm thử cầu nối legacy confirm-qc2
        Job.objects.filter(pk=self.job.pk).update(status=JobStatus.QC1_PASSED)
        confirm = self.pm.post(self.f.url(f"batches/{self.f.batch.id}/confirm-qc2/"), {}, format="json")
        self.assertEqual(confirm.status_code, 200, confirm.data)

        sample1 = AuditSample.objects.get(job=job, result=AuditSample.Result.PENDING)
        # QC2 trả về rework hậu confirm-qc2
        self.assertEqual(
            qc2.post(
                self.f.url(f"audit-samples/{sample1.id}/reject/"),
                {"errors": [{"category": self.f.category.id, "frame_number": sample1.frames[0]}]},
                format="json",
            ).status_code,
            200,
        )
        # Annotator sửa xong, QC1 pass → chuyển THẲNG PENDING_QC2 và tự tạo sample2 (anti-deadlock!)
        self.assertEqual(self.ann1.post(self.f.url(f"annotator/jobs/{job.id}/start/"), {}, format="json").status_code, 200)
        self.assertEqual(self.ann1.post(self.f.url(f"annotator/jobs/{job.id}/submit/"), {}, format="json").status_code, 200)
        p2 = self.qc1.post(self.f.url(f"qc1/jobs/{job.id}/pass/"), {}, format="json")
        self.assertEqual(p2.status_code, 200, p2.data)
        self.assertEqual(p2.data["status"], JobStatus.PENDING_QC2)

        sample2 = AuditSample.objects.get(job=job, result=AuditSample.Result.PENDING)
        self.assertNotEqual(sample2.pk, sample1.pk)
        self.assertEqual(qc2.post(self.f.url(f"audit-samples/{sample2.id}/pass/"), {}, format="json").status_code, 200)

        job.refresh_from_db()
        self.assertEqual(job.status, JobStatus.APPROVED)

    def test_qc1_pool_strictly_scoped_to_own_team(self) -> None:
        team_a = Team.objects.create(project=self.f.project, name="Team A")
        team_b = Team.objects.create(project=self.f.project, name="Team B")
        TeamMember.objects.create(team=team_a, user=self.f.qc1)
        batch_b = Batch.objects.create(project=self.f.project, dataset=self.f.dataset, name="Batch B", team=team_b)
        foreign_job = Job.objects.create(
            project=self.f.project,
            dataset=self.f.dataset,
            batch=batch_b,
            name="FOREIGN-1",
            status=JobStatus.PENDING_QC1,
            annotator=self.f.ann2,
        )
        pool_ids = [r["id"] for r in self.qc1.get(self.f.url("qc1/jobs/?scope=pool")).data["results"]]
        self.assertNotIn(foreign_job.id, pool_ids)
        self.assertEqual(self.qc1.post(self.f.url(f"qc1/jobs/{foreign_job.id}/start/"), {}, format="json").status_code, 403)

    def test_qc1_reject_rolls_back_atomically_on_failure(self) -> None:
        from projects.models import ActivityLog

        body = {"errors": [{"category": self.f.category.id, "description": "loi"}]}
        with (
            patch.object(ActivityLog, "record", side_effect=RuntimeError("db failure")),
            self.assertRaises(RuntimeError),
        ):
            self.qc1.post(self.f.url(f"qc1/jobs/{self.job.id}/reject/"), body, format="json")

        self.job.refresh_from_db()
        self.assertEqual(self.job.status, JobStatus.PENDING_QC1)
        self.assertEqual(self.job.rework_round, 0)
        self.assertEqual(ReviewError.objects.filter(job=self.job).count(), 0)


class QualityBugFixTests(TestCase):
    """Kiểm thử hồi quy các lỗi P0/P1 ở quality (khoá/escalation, 4-eyes lịch sử, timezone, param validation)."""

    def setUp(self) -> None:
        self.f = ProjectFixture()
        self.pm = self.f.client(self.f.pm)
        self.qc1 = self.f.client(self.f.qc1)
        self.qc2 = self.f.client(self.f.qc2)
        self.ann1 = self.f.client(self.f.ann1)

    def test_qc2_actions_blocked_on_locked_job_batch_dataset_escalated_and_completed_audit(self) -> None:
        job = self.f.job(status=JobStatus.PENDING_QC2, frame_count=10)
        sample = ensure_qc2_sample(job)
        assert sample is not None
        reject_body = {"errors": [{"category": self.f.category.id, "description": "loi"}]}
        other_qc2 = make_user("qc2_alt", Role.QC2, project=self.f.project)

        # 1. Locked job
        Job.objects.filter(pk=job.pk).update(is_locked=True)
        self.assertEqual(self.qc2.post(self.f.url(f"audit-samples/{sample.id}/pass/"), {}, format="json").status_code, 400)
        self.assertEqual(self.qc2.post(self.f.url(f"audit-samples/{sample.id}/reject/"), reject_body, format="json").status_code, 400)
        self.assertEqual(self.pm.post(self.f.url(f"audit-samples/{sample.id}/assign/"), {"auditor": other_qc2.id}, format="json").status_code, 400)
        Job.objects.filter(pk=job.pk).update(is_locked=False)

        # 2. Locked batch
        self.f.batch.status = DataStatus.LOCKED
        self.f.batch.save(update_fields=["status"])
        self.assertEqual(self.qc2.post(self.f.url(f"audit-samples/{sample.id}/pass/"), {}, format="json").status_code, 400)
        self.assertEqual(self.qc2.post(self.f.url(f"audit-samples/{sample.id}/reject/"), reject_body, format="json").status_code, 400)
        self.assertEqual(self.pm.post(self.f.url(f"audit-samples/{sample.id}/assign/"), {"auditor": other_qc2.id}, format="json").status_code, 400)
        self.f.batch.status = DataStatus.ACTIVE
        self.f.batch.save(update_fields=["status"])

        # 3. Locked dataset
        self.f.dataset.status = DataStatus.LOCKED
        self.f.dataset.save(update_fields=["status"])
        self.assertEqual(self.qc2.post(self.f.url(f"audit-samples/{sample.id}/pass/"), {}, format="json").status_code, 400)
        self.f.dataset.status = DataStatus.ACTIVE
        self.f.dataset.save(update_fields=["status"])

        # 4. Escalated job (BLOCK policy)
        Job.objects.filter(pk=job.pk).update(is_escalated=True)
        self.assertEqual(self.qc2.post(self.f.url(f"audit-samples/{sample.id}/pass/"), {}, format="json").status_code, 400)
        self.assertEqual(self.qc2.post(self.f.url(f"audit-samples/{sample.id}/reject/"), reject_body, format="json").status_code, 400)
        self.assertEqual(self.pm.post(self.f.url(f"audit-samples/{sample.id}/assign/"), {"auditor": other_qc2.id}, format="json").status_code, 400)
        Job.objects.filter(pk=job.pk).update(is_escalated=False)

        # 5. Completed audit
        Audit.objects.filter(pk=sample.audit_id).update(status=Audit.Status.COMPLETED)
        self.assertEqual(self.qc2.post(self.f.url(f"audit-samples/{sample.id}/pass/"), {}, format="json").status_code, 400)
        self.assertEqual(self.qc2.post(self.f.url(f"audit-samples/{sample.id}/reject/"), reject_body, format="json").status_code, 400)
        self.assertEqual(self.pm.post(self.f.url(f"audit-samples/{sample.id}/assign/"), {"auditor": other_qc2.id}, format="json").status_code, 400)

    def test_qc2_reject_creates_pinned_notification_in_vn_tz_sets_scope_and_total_rework_rounds(self) -> None:
        # 2026-11-26 18:30 UTC == 2026-11-27 01:30 Asia/Ho_Chi_Minh
        deadline_utc = datetime(2026, 11, 26, 18, 30, tzinfo=UTC)
        job = self.f.job(status=JobStatus.PENDING_QC2, annotator=self.f.ann1, deadline=deadline_utc)
        sample = ensure_qc2_sample(job)
        assert sample is not None

        res = self.qc2.post(
            self.f.url(f"audit-samples/{sample.id}/reject/?result=pending"),
            {
                "errors": [{"category": self.f.category.id, "location": "frame 1"}],
                "rework_scope": ReworkScope.FULL,
            },
            format="json",
        )
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(res.data["result"], AuditSample.Result.REJECT)

        job.refresh_from_db()
        self.assertEqual(job.status, JobStatus.REWORK)
        self.assertEqual(job.rework_round, 1)
        self.assertEqual(job.total_rework_rounds, 1)
        self.assertEqual(job.rework_scope, ReworkScope.FULL)

        notif = UserNotification.objects.get(
            recipient=self.f.ann1,
            job=job,
            category=UserNotification.Category.REWORK,
        )
        self.assertTrue(notif.is_pinned_pending)
        self.assertIn("27/11 01:30", notif.body)

    def test_qc2_pass_with_pending_query_param_returns_200(self) -> None:
        job = self.f.job(status=JobStatus.PENDING_QC2)
        sample = ensure_qc2_sample(job)
        assert sample is not None
        res = self.qc2.post(self.f.url(f"audit-samples/{sample.id}/pass/?result=pending"), {}, format="json")
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(res.data["result"], AuditSample.Result.PASS)

    def test_historical_and_cross_stage_four_eyes_blocks_qc1_and_qc2_after_reassignment(self) -> None:
        multi = make_user("multi_stage", Role.ANNOTATOR, Role.QC1, Role.QC2, project=self.f.project)
        self.f.batch.qc2_confirmed_by = self.f.pm
        self.f.batch.qc2_confirmed_at = timezone.now()
        self.f.batch.save(update_fields=["qc2_confirmed_by", "qc2_confirmed_at"])

        job = self.f.job(status=JobStatus.PENDING_ANNOTATION, annotator=multi)
        Job.objects.filter(pk=job.pk).update(qc1_reviewer=None)

        multi_client = self.f.client(multi)
        self.assertEqual(multi_client.post(self.f.url(f"annotator/jobs/{job.id}/start/"), {}, format="json").status_code, 200)
        self.assertEqual(multi_client.post(self.f.url(f"annotator/jobs/{job.id}/submit/"), {}, format="json").status_code, 200)

        Job.objects.filter(pk=job.pk).update(annotator=self.f.ann2)
        job.refresh_from_db()

        ann_ids, _, _ = get_stage_history(job)
        self.assertIn(multi.id, ann_ids)
        self.assertIn(multi.id, four_eyes_conflicts(job))

        # multi bị chặn ở QC1 (ẩn khỏi pool và 403 khi gọi thẳng)
        self.assertEqual(multi_client.get(self.f.url("qc1/jobs/?scope=pool")).data["count"], 0)
        self.assertEqual(multi_client.post(self.f.url(f"qc1/jobs/{job.id}/start/"), {}, format="json").status_code, 403)
        self.assertEqual(multi_client.post(self.f.url(f"qc1/jobs/{job.id}/pass/"), {}, format="json").status_code, 403)

        # qc1 duyệt job (batch đã confirm-qc2 → thẳng PENDING_QC2 + auto sample)
        self.assertEqual(self.qc1.post(self.f.url(f"qc1/jobs/{job.id}/pass/"), {}, format="json").status_code, 200)
        sample = AuditSample.objects.get(job=job, result=AuditSample.Result.PENDING)
        self.assertNotEqual(sample.auditor_id, multi.id)
        self.assertEqual(
            self.pm.post(self.f.url(f"audit-samples/{sample.id}/assign/"), {"auditor": multi.id}, format="json").status_code,
            400,
        )
        AuditSample.objects.filter(pk=sample.pk).update(auditor=None)
        self.assertEqual(multi_client.post(self.f.url(f"audit-samples/{sample.id}/pass/"), {}, format="json").status_code, 404)
        AuditSample.objects.filter(pk=sample.pk).update(auditor=multi)
        self.assertEqual(multi_client.post(self.f.url(f"audit-samples/{sample.id}/pass/"), {}, format="json").status_code, 403)

        # Ngược lại: người đã audit QC2 không được QC1 lại job đó sau rework
        RoleAssignment.objects.create(user=self.f.qc2, role=Role.QC1, project=self.f.project)
        AuditSample.objects.filter(pk=sample.pk).update(auditor=self.f.qc2)
        self.assertEqual(
            self.qc2.post(
                self.f.url(f"audit-samples/{sample.id}/reject/"),
                {"errors": [{"category": self.f.category.id, "description": "sai"}]},
                format="json",
            ).status_code,
            200,
        )
        Job.objects.filter(pk=job.pk).update(status=JobStatus.PENDING_QC1, qc1_reviewer=None)
        self.assertEqual(self.qc2.get(self.f.url("qc1/jobs/?scope=pool")).data["count"], 0)
        self.assertEqual(self.qc2.post(self.f.url(f"qc1/jobs/{job.id}/start/"), {}, format="json").status_code, 403)

        # pick_auditor bỏ qua user không hoạt động (is_active=False)
        self.f.qc2.is_active = False
        self.f.qc2.save(update_fields=["is_active"])
        fresh_job = self.f.job(status=JobStatus.PENDING_QC2, annotator=self.f.ann1)
        self.assertEqual(pick_auditor(fresh_job), multi)

    def test_ensure_qc2_sample_idempotent_and_handles_concurrent_integrity_error(self) -> None:
        job = self.f.job(status=JobStatus.PENDING_QC2, frame_count=10)
        first = ensure_qc2_sample(job)
        second = ensure_qc2_sample(job)
        assert first is not None and second is not None
        self.assertEqual(first.pk, second.pk)
        self.assertEqual(Audit.objects.filter(batch=self.f.batch, status=Audit.Status.IN_PROGRESS).count(), 1)
        self.assertEqual(AuditSample.objects.filter(job=job, result=AuditSample.Result.PENDING).count(), 1)

        real_filter = AuditSample.objects.filter
        call_count = {"n": 0}

        def fake_filter(*args, **kwargs):
            qs = real_filter(*args, **kwargs)
            if kwargs.get("result") == AuditSample.Result.PENDING and call_count["n"] == 0:
                call_count["n"] += 1
                return AuditSample.objects.none()
            return qs

        with (
            patch.object(AuditSample.objects, "filter", side_effect=fake_filter),
            patch.object(AuditSample.objects, "create", side_effect=IntegrityError("duplicate pending")),
        ):
            recovered = ensure_qc2_sample(job)
        assert recovered is not None
        self.assertEqual(recovered.pk, first.pk)

    def test_qc1_pool_excludes_locked_batch_and_dataset_and_reject_formats_vn_deadline(self) -> None:
        pool_job = self.f.job(
            status=JobStatus.PENDING_QC1,
            annotator=self.f.ann1,
            deadline=datetime(2026, 11, 26, 19, 15, tzinfo=UTC),  # 27/11 02:15 VN
        )
        Job.objects.filter(pk=pool_job.pk).update(qc1_reviewer=None)

        self.f.batch.status = DataStatus.LOCKED
        self.f.batch.save(update_fields=["status"])
        self.assertEqual(self.qc1.get(self.f.url("qc1/jobs/?scope=pool")).data["count"], 0)
        self.f.batch.status = DataStatus.ACTIVE
        self.f.batch.save(update_fields=["status"])

        self.f.dataset.status = DataStatus.LOCKED
        self.f.dataset.save(update_fields=["status"])
        self.assertEqual(self.qc1.get(self.f.url("qc1/jobs/?scope=pool")).data["count"], 0)
        self.f.dataset.status = DataStatus.ACTIVE
        self.f.dataset.save(update_fields=["status"])

        self.assertEqual(self.qc1.get(self.f.url("qc1/jobs/?scope=pool")).data["count"], 1)
        res = self.qc1.post(
            self.f.url(f"qc1/jobs/{pool_job.id}/reject/"),
            {"errors": [{"category": self.f.category.id, "description": "thieu"}]},
            format="json",
        )
        self.assertEqual(res.status_code, 200, res.data)
        pool_job.refresh_from_db()
        self.assertEqual(pool_job.total_rework_rounds, 1)
        notif = UserNotification.objects.get(
            recipient=self.f.ann1, job=pool_job, category=UserNotification.Category.REWORK
        )
        self.assertIn("27/11 02:15", notif.body)

    def test_invalid_int_params_return_400_and_large_search_does_not_500(self) -> None:
        job = self.f.job(status=JobStatus.PENDING_QC2)
        sample = ensure_qc2_sample(job)
        assert sample is not None

        self.assertEqual(self.pm.get(self.f.url("audits/?batch=abc")).status_code, 400)
        self.assertEqual(self.pm.get(self.f.url("audits/?batch=9999999999999")).status_code, 400)
        self.assertEqual(self.pm.get(self.f.url("audit-samples/?audit=abc")).status_code, 400)
        self.assertEqual(
            self.pm.post(self.f.url(f"audit-samples/{sample.id}/assign/"), {"auditor": "not_int"}, format="json").status_code,
            400,
        )
        self.assertEqual(
            self.pm.post(self.f.url(f"audit-samples/{sample.id}/assign/"), {"auditor": 9999999999999}, format="json").status_code,
            400,
        )
        self.assertEqual(self.qc1.get(self.f.url("qc1/jobs/?batch=abc")).status_code, 400)
        self.assertEqual(self.qc1.get(self.f.url("qc1/jobs/?annotator=abc")).status_code, 400)
        search_res = self.qc1.get(self.f.url("qc1/jobs/?search=999999999999999999"))
        self.assertEqual(search_res.status_code, 200)

    def test_audit_sample_assign_enforces_four_eyes_and_blocks_non_pending_or_completed_audit(self) -> None:
        RoleAssignment.objects.create(user=self.f.ann1, role=Role.QC2, project=self.f.project)
        RoleAssignment.objects.create(user=self.f.qc1, role=Role.QC2, project=self.f.project)
        valid_qc2 = make_user("qc2_valid_assign", Role.QC2, project=self.f.project)

        job = self.f.job(
            status=JobStatus.PENDING_QC2,
            annotator=self.f.ann1,
            qc1_reviewer=self.f.qc1,
            frame_count=10,
        )
        sample = ensure_qc2_sample(job)
        assert sample is not None

        for conflicting_user in (self.f.ann1, self.f.qc1):
            resp = self.pm.post(
                self.f.url(f"audit-samples/{sample.id}/assign/"),
                {"auditor": conflicting_user.id},
                format="json",
            )
            self.assertEqual(resp.status_code, 400)
            self.assertIn("Luật bốn mắt", str(resp.data))

        non_qc2_resp = self.pm.post(
            self.f.url(f"audit-samples/{sample.id}/assign/"),
            {"auditor": self.f.ann2.id},
            format="json",
        )
        self.assertEqual(non_qc2_resp.status_code, 400)

        with patch("quality.views.audits.schedule_assignee_push") as mock_push:
            ok = self.pm.post(
                self.f.url(f"audit-samples/{sample.id}/assign/"),
                {"auditor": valid_qc2.id},
                format="json",
            )
        self.assertEqual(ok.status_code, 200, ok.data)
        sample.refresh_from_db()
        self.assertEqual(sample.auditor, valid_qc2)
        mock_push.assert_called_once_with([job.id])
        self.assertTrue(ActivityLog.objects.filter(job=job, action="qc2.assign_auditor").exists())

        AuditSample.objects.filter(pk=sample.pk).update(result=AuditSample.Result.PASS)
        self.assertEqual(
            self.pm.post(
                self.f.url(f"audit-samples/{sample.id}/assign/"),
                {"auditor": self.f.qc2.id},
                format="json",
            ).status_code,
            400,
        )

        AuditSample.objects.filter(pk=sample.pk).update(result=AuditSample.Result.PENDING)
        Audit.objects.filter(pk=sample.audit_id).update(status=Audit.Status.COMPLETED)
        self.assertEqual(
            self.pm.post(
                self.f.url(f"audit-samples/{sample.id}/assign/"),
                {"auditor": self.f.qc2.id},
                format="json",
            ).status_code,
            400,
        )


class P0RegressionTests(TestCase):
    def setUp(self) -> None:
        self.f = ProjectFixture()
        self.pm = self.f.client(self.f.pm)
        self.ann1 = self.f.client(self.f.ann1)

    def test_qc1_pass_locks_batch_before_job_and_assign_blocks_qc1_passed(self) -> None:
        job = self.f.job(status=JobStatus.PENDING_QC1, annotator=self.f.ann1)
        with CaptureQueriesContext(connection) as queries:
            updated = qc1_pass(job.id, project=self.f.project, actor=self.f.qc1)
        self.assertEqual(updated.status, JobStatus.PENDING_QC2)
        for_update = [q["sql"] for q in queries if "FOR UPDATE" in q["sql"]]
        self.assertTrue(for_update)
        self.assertIn("projects_batch", for_update[0])
        self.assertTrue(any("jobs_job" in sql for sql in for_update[1:]))

        res = self.pm.post(self.f.url(f"jobs/{job.id}/assign/"), {"annotator": self.f.ann2.id}, format="json")
        self.assertEqual(res.status_code, 400)

    def test_reassign_preserves_prior_annotator_and_claim_excludes_qc2_auditor(self) -> None:
        job = self.f.job(status=JobStatus.ANNOTATING, annotator=self.f.ann1)
        res = self.pm.post(self.f.url(f"jobs/{job.id}/assign/"), {"annotator": self.f.ann2.id}, format="json")
        self.assertEqual(res.status_code, 200, res.data)
        ann_ids, _, _ = get_stage_history(job)
        self.assertIn(self.f.ann1.id, ann_ids)
        self.assertIn(self.f.ann2.id, ann_ids)

        pool_job = self.f.job(status=JobStatus.PENDING_ANNOTATION, annotator=None)
        audit = Audit.objects.create(
            project=self.f.project, batch=self.f.batch, method="random", sampling_rate=20, seed=0, eligible_count=1
        )
        AuditSample.objects.create(audit=audit, job=pool_job, auditor=self.f.ann1, result=AuditSample.Result.PASS)
        self.assertEqual(self.ann1.post(self.f.url("annotator/jobs/claim/"), {}, format="json").status_code, 400)

    def test_open_error_count_tracks_active_round_after_resolve_escalation(self) -> None:
        job = self.f.job(
            status=JobStatus.REWORK,
            annotator=self.f.ann1,
            rework_round=3,
            total_rework_rounds=3,
            is_escalated=True,
        )
        ReviewError.objects.create(
            job=job, stage=ReviewStage.QC1, rework_round=0, category=self.f.category, severity="minor"
        )
        res = self.pm.post(
            self.f.url(f"jobs/{job.id}/resolve-escalation/"),
            {"note": "Reset vòng để làm lại"},
            format="json",
        )
        self.assertEqual(res.status_code, 200, res.data)

        self.assertEqual(self.ann1.post(self.f.url(f"annotator/jobs/{job.id}/start/"), {}, format="json").status_code, 200)
        self.assertEqual(
            self.ann1.post(self.f.url(f"annotator/jobs/{job.id}/submit/"), {}, format="json").status_code,
            200,
        )
        qc1_reject(
            job.id,
            project=self.f.project,
            actor=self.f.qc1,
            errors=[
                {"category": self.f.category, "location": "f1", "description": "e1"},
                {"category": self.f.category, "location": "f2", "description": "e2"},
            ],
        )
        job.refresh_from_db()
        self.assertEqual((job.rework_round, job.total_rework_rounds), (1, 4))
        list_row = next(r for r in self.pm.get(self.f.url("jobs/")).data["results"] if r["id"] == job.id)
        detail = self.pm.get(self.f.url(f"jobs/{job.id}/")).data
        self.assertEqual(list_row["open_error_count"], 2)
        self.assertEqual(detail["open_error_count"], 2)

    def test_qc1_respects_escalation_policy_block_vs_warn_only(self) -> None:
        from projects.models import EscalationPolicy

        qc1 = self.f.client(self.f.qc1)
        job = self.f.job(
            status=JobStatus.PENDING_QC1,
            annotator=self.f.ann1,
            qc1_reviewer=None,
            rework_round=4,
            total_rework_rounds=4,
            is_escalated=True,
        )

        # Chế độ BLOCK: ẩn khỏi pool và chặn start/pass/reject
        self.f.project.escalation_policy = EscalationPolicy.BLOCK
        self.f.project.save(update_fields=["escalation_policy"])
        self.assertEqual(qc1.get(self.f.url("qc1/jobs/?scope=pool")).data["count"], 0)
        self.assertEqual(qc1.post(self.f.url(f"qc1/jobs/{job.id}/start/"), {}, format="json").status_code, 400)
        self.assertEqual(qc1.post(self.f.url(f"qc1/jobs/{job.id}/pass/"), {}, format="json").status_code, 400)

        # Chế độ WARN_ONLY: hiện trong pool và cho phép start + pass
        self.f.project.escalation_policy = EscalationPolicy.WARN_ONLY
        self.f.project.save(update_fields=["escalation_policy"])
        pool_ids = [r["id"] for r in qc1.get(self.f.url("qc1/jobs/?scope=pool")).data["results"]]
        self.assertIn(job.id, pool_ids)
        self.assertEqual(qc1.post(self.f.url(f"qc1/jobs/{job.id}/start/"), {}, format="json").status_code, 200)
        pass_res = qc1.post(self.f.url(f"qc1/jobs/{job.id}/pass/"), {}, format="json")
        self.assertEqual(pass_res.status_code, 200, pass_res.data)
        self.assertEqual(pass_res.data["status"], JobStatus.PENDING_QC2)

    def test_error_category_duplicate_integrity_error_returns_400(self) -> None:
        with patch.object(ErrorCategory, "save", side_effect=IntegrityError("unique_error_category")):
            res = self.pm.post(
                self.f.url("error-categories/"),
                {"name": "Loại lỗi race", "severity": "minor"},
                format="json",
            )
            self.assertEqual(res.status_code, 400)

        with patch.object(ErrorCategory, "save", side_effect=IntegrityError("unique_error_category")):
            upd = self.pm.patch(
                self.f.url(f"error-categories/{self.f.category.id}/"),
                {"name": "Đổi tên race"},
                format="json",
            )
            self.assertEqual(upd.status_code, 400)

    def test_audit_sample_assign_requires_pending_qc2_status_and_locks_auditor(self) -> None:
        other_qc2 = make_user("qc2_lock_assign", Role.QC2, project=self.f.project)
        job = self.f.job(status=JobStatus.PENDING_QC2, frame_count=10)
        sample = ensure_qc2_sample(job)
        assert sample is not None

        with CaptureQueriesContext(connection) as q_assign:
            ok = self.pm.post(
                self.f.url(f"audit-samples/{sample.id}/assign/"),
                {"auditor": other_qc2.id},
                format="json",
            )
        self.assertEqual(ok.status_code, 200, ok.data)
        locks = [q["sql"] for q in q_assign if "FOR UPDATE" in q["sql"]]
        self.assertGreaterEqual(len(locks), 4)
        self.assertIn("projects_batch", locks[0])
        self.assertIn("quality_auditsample", locks[1])
        self.assertIn("jobs_job", locks[2])
        self.assertIn("accounts_user", locks[3])

        # Nếu job không còn ở trạng thái PENDING_QC2 → chặn phân auditor (400)
        Job.objects.filter(pk=job.pk).update(status=JobStatus.APPROVED)
        blocked = self.pm.post(
            self.f.url(f"audit-samples/{sample.id}/assign/"),
            {"auditor": self.f.qc2.id},
            format="json",
        )
        self.assertEqual(blocked.status_code, 400)

    def test_qc2_reject_unpins_confirm_qc2_notification_when_last_sample_resolved(self) -> None:
        job = self.f.job(status=JobStatus.PENDING_QC2, annotator=self.f.ann1, frame_count=10)
        sample = ensure_qc2_sample(job)
        assert sample is not None
        notif = UserNotification.objects.create(
            recipient=self.f.qc2,
            project=self.f.project,
            batch=self.f.batch,
            category=UserNotification.Category.REVIEW_NEEDED,
            title=f"Task {self.f.batch.name} đã được xác nhận chuyển QC2",
            is_pinned_pending=True,
        )
        res = self.f.client(self.f.qc2).post(
            self.f.url(f"audit-samples/{sample.id}/reject/"),
            {"errors": [{"category": self.f.category.id, "frame_number": sample.frames[0], "description": "sai"}]},
            format="json",
        )
        self.assertEqual(res.status_code, 200, res.data)
        notif.refresh_from_db()
        self.assertFalse(notif.is_pinned_pending)

    def test_pick_auditor_locks_candidate_user_and_skips_revoked_role(self) -> None:
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        from quality.qc2 import pick_auditor

        job = self.f.job(status=JobStatus.PENDING_QC2, annotator=self.f.ann1, frame_count=10)
        with CaptureQueriesContext(connection) as ctx:
            picked = pick_auditor(job)
        self.assertEqual(picked, self.f.qc2)
        self.assertTrue(
            any("accounts_user" in q["sql"] and "FOR UPDATE" in q["sql"] for q in ctx),
            "pick_auditor phải khoá dòng accounts_user với FOR UPDATE",
        )

    def test_error_category_id_oracle_uniform_for_foreign_and_missing_ids(self) -> None:
        other = ProjectFixture(name="err_oracle")
        foreign_cat_id = other.category.id
        missing_cat_id = foreign_cat_id + 99999

        # QC1 reject: foreign category ID và nonexistent ID trả cùng 400 payload
        qc1_job = self.f.job(status=JobStatus.QC1_REVIEWING, annotator=self.f.ann1, qc1_reviewer=self.f.qc1)
        qc1 = self.f.client(self.f.qc1)
        r_foreign_qc1 = qc1.post(
            self.f.url(f"qc1/jobs/{qc1_job.id}/reject/"),
            {"errors": [{"category": foreign_cat_id, "description": "x"}]},
            format="json",
        )
        r_missing_qc1 = qc1.post(
            self.f.url(f"qc1/jobs/{qc1_job.id}/reject/"),
            {"errors": [{"category": missing_cat_id, "description": "x"}]},
            format="json",
        )
        self.assertEqual(r_foreign_qc1.status_code, 400)
        self.assertEqual(r_missing_qc1.status_code, 400)
        self.assertEqual(r_foreign_qc1.data, r_missing_qc1.data)

        # QC2 reject: foreign category ID và nonexistent ID trả cùng 400 payload
        qc2_job = self.f.job(status=JobStatus.PENDING_QC2, annotator=self.f.ann1, frame_count=10)
        sample = ensure_qc2_sample(qc2_job)
        assert sample is not None
        qc2 = self.f.client(self.f.qc2)
        r_foreign_qc2 = qc2.post(
            self.f.url(f"audit-samples/{sample.id}/reject/"),
            {"errors": [{"category": foreign_cat_id, "description": "x"}]},
            format="json",
        )
        r_missing_qc2 = qc2.post(
            self.f.url(f"audit-samples/{sample.id}/reject/"),
            {"errors": [{"category": missing_cat_id, "description": "x"}]},
            format="json",
        )
        self.assertEqual(r_foreign_qc2.status_code, 400)
        self.assertEqual(r_missing_qc2.status_code, 400)
        self.assertEqual(r_foreign_qc2.data, r_missing_qc2.data)

    def test_non_pm_qc2_gets_404_on_unassigned_or_other_auditor_sample(self) -> None:
        other_qc2 = make_user("qc2_other_iso", Role.QC2, project=self.f.project)
        job = self.f.job(status=JobStatus.PENDING_QC2, annotator=self.f.ann1, frame_count=10)
        sample = ensure_qc2_sample(job)
        assert sample is not None

        # Assigned to self.f.qc2 -> other_qc2 gets 404 on pass/reject
        other_client = self.f.client(other_qc2)
        self.assertEqual(other_client.post(self.f.url(f"audit-samples/{sample.id}/pass/"), {}, format="json").status_code, 404)
        self.assertEqual(
            other_client.post(
                self.f.url(f"audit-samples/{sample.id}/reject/"),
                {"errors": [{"category": self.f.category.id, "description": "x"}]},
                format="json",
            ).status_code,
            404,
        )

        # Unassigned (auditor=None) -> non-PM QC2 gets 404 (no silent auto-claim), PM can still pass
        AuditSample.objects.filter(pk=sample.pk).update(auditor=None)
        self.assertEqual(other_client.post(self.f.url(f"audit-samples/{sample.id}/pass/"), {}, format="json").status_code, 404)
        self.assertEqual(self.f.client(self.f.pm).post(self.f.url(f"audit-samples/{sample.id}/pass/"), {}, format="json").status_code, 200)


class Worker3QualityRegressionTests(TestCase):
    """Hồi quy Opt-in pagination cho audits/audit-samples, start_qc1 lock/role check, và inactive annotator cleanup."""

    def setUp(self) -> None:
        self.f = ProjectFixture("W3Q")
        self.pm = self.f.client(self.f.pm)
        self.qc1 = self.f.client(self.f.qc1)
        self.qc2 = self.f.client(self.f.qc2)

    def test_audits_and_audit_samples_optional_pagination(self) -> None:
        b2 = Batch.objects.create(project=self.f.project, dataset=self.f.dataset, name="B2")
        j1 = self.f.job(batch=self.f.batch, status=JobStatus.PENDING_QC2, frame_count=10)
        j2 = self.f.job(batch=b2, status=JobStatus.PENDING_QC2, frame_count=10)
        ensure_qc2_sample(j1)
        ensure_qc2_sample(j2)

        for ep in ("audits/", "audit-samples/"):
            plain = self.pm.get(self.f.url(ep))
            self.assertEqual(plain.status_code, 200)
            self.assertIsInstance(plain.data, list)
            self.assertEqual(len(plain.data), 2)

            paged = self.pm.get(self.f.url(f"{ep}?page=1&page_size=1"))
            self.assertEqual(paged.status_code, 200)
            self.assertEqual(paged.data["count"], 2)
            self.assertEqual(len(paged.data["results"]), 1)

    def test_start_qc1_locks_job_then_user_and_rejects_inactive_or_revoked_actor(self) -> None:
        from rest_framework.exceptions import PermissionDenied

        from quality.qc1 import start_qc1

        job = self.f.job(status=JobStatus.PENDING_QC1, annotator=self.f.ann1, qc1_reviewer=None)
        with CaptureQueriesContext(connection) as ctx:
            started = self.qc1.post(self.f.url(f"qc1/jobs/{job.id}/start/"), {}, format="json")
        self.assertEqual(started.status_code, 200, started.data)
        locks = [q["sql"] for q in ctx if "FOR UPDATE" in q["sql"]]
        self.assertGreaterEqual(len(locks), 2)
        self.assertIn("jobs_job", locks[0])
        self.assertIn("accounts_user", locks[1])

        # Revoked QC1 role or inactive actor raises PermissionDenied inside start_qc1
        pool_job = self.f.job(status=JobStatus.PENDING_QC1, annotator=self.f.ann1, qc1_reviewer=None)
        RoleAssignment.objects.filter(project=self.f.project, user=self.f.qc1, role=Role.QC1).delete()
        with self.assertRaises(PermissionDenied):
            start_qc1(pool_job.id, project=self.f.project, actor=self.f.qc1)

        RoleAssignment.objects.create(project=self.f.project, user=self.f.qc1, role=Role.QC1)
        self.f.qc1.is_active = False
        self.f.qc1.save(update_fields=["is_active"])
        with self.assertRaises(PermissionDenied):
            start_qc1(pool_job.id, project=self.f.project, actor=self.f.qc1)

    def test_qc1_and_qc2_reject_clear_inactive_annotator_and_notify_pm(self) -> None:
        inactive_ann = make_user("inactive_qc_ann", Role.ANNOTATOR, project=self.f.project)
        j_qc1 = self.f.job(status=JobStatus.QC1_REVIEWING, annotator=inactive_ann, qc1_reviewer=self.f.qc1)
        j_qc2 = self.f.job(status=JobStatus.PENDING_QC2, annotator=inactive_ann, frame_count=10)
        sample = ensure_qc2_sample(j_qc2)
        assert sample is not None

        inactive_ann.is_active = False
        inactive_ann.save(update_fields=["is_active"])

        with patch("quality.qc1.schedule_assignee_push"):
            r1 = self.qc1.post(
                self.f.url(f"qc1/jobs/{j_qc1.id}/reject/"),
                {"errors": [{"category": self.f.category.id, "description": "loi"}]},
                format="json",
            )
        self.assertEqual(r1.status_code, 200, r1.data)
        j_qc1.refresh_from_db()
        self.assertIsNone(j_qc1.annotator)
        log1 = ActivityLog.objects.filter(job=j_qc1, action="qc1.reject").latest("id")
        assert log1.after is not None
        self.assertTrue(log1.after["annotator_cleared_inactive"])
        self.assertTrue(
            UserNotification.objects.filter(
                recipient=self.f.pm, job=j_qc1, category=UserNotification.Category.ASSIGNED, is_pinned_pending=True
            ).exists()
        )
        self.assertFalse(UserNotification.objects.filter(recipient=inactive_ann, job=j_qc1).exists())

        with patch("quality.views.audits.schedule_assignee_push"):
            r2 = self.qc2.post(
                self.f.url(f"audit-samples/{sample.id}/reject/"),
                {"errors": [{"category": self.f.category.id, "frame_number": sample.frames[0]}]},
                format="json",
            )
        self.assertEqual(r2.status_code, 200, r2.data)
        j_qc2.refresh_from_db()
        self.assertIsNone(j_qc2.annotator)
        log2 = ActivityLog.objects.filter(job=j_qc2, action="qc2.reject").latest("id")
        assert log2.after is not None
        self.assertTrue(log2.after["annotator_cleared_inactive"])
        self.assertTrue(
            UserNotification.objects.filter(
                recipient=self.f.pm, job=j_qc2, category=UserNotification.Category.ASSIGNED, is_pinned_pending=True
            ).exists()
        )
        self.assertFalse(UserNotification.objects.filter(recipient=inactive_ann, job=j_qc2).exists())

    def test_qc2_reject_empty_sample_frames_blocks_out_of_sample_frame_number(self) -> None:
        job = self.f.job(status=JobStatus.PENDING_QC2, annotator=self.f.ann1, frame_count=0)
        sample = ensure_qc2_sample(job)
        assert sample is not None
        self.assertEqual(sample.frames, [])

        bad = self.qc2.post(
            self.f.url(f"audit-samples/{sample.id}/reject/"),
            {"errors": [{"category": self.f.category.id, "frame_number": 5, "description": "ngoai mau"}]},
            format="json",
        )
        self.assertEqual(bad.status_code, 400)

        with patch("quality.views.audits.schedule_assignee_push"):
            ok = self.qc2.post(
                self.f.url(f"audit-samples/{sample.id}/reject/"),
                {"errors": [{"category": self.f.category.id, "description": "loi chung 0 frame"}]},
                format="json",
            )
        self.assertEqual(ok.status_code, 200, ok.data)


class Qc2CountCaptureAndLockOrderTests(TestCase):
    """Kiểm thử A2-1 (đếm checked_object_count từ CVAT ngoài transaction, fail-open) và H1 (khoá Batch → Sample → Job)."""

    def setUp(self) -> None:
        self.f = ProjectFixture("Q2C")
        self.f.project.cvat_org_slug = "acme-qc2"
        self.f.project.save(update_fields=["cvat_org_slug"])
        self.qc2 = self.f.client(self.f.qc2)

    @override_settings(CVAT_URL="http://cvat.local")
    def test_qc2_pass_and_reject_capture_checked_object_count_outside_tx(self) -> None:
        job_pass = self.f.job(
            status=JobStatus.PENDING_QC2,
            annotator=self.f.ann1,
            frame_count=10,
            cvat_job_id=7701,
            cvat_start_frame=100,
            cvat_stop_frame=109,
        )
        sample_pass = ensure_qc2_sample(job_pass)
        assert sample_pass is not None
        self.assertIsNone(sample_pass.checked_object_count)
        self.assertTrue(sample_pass.frames)

        calls: list[dict[str, object]] = []
        created_clients: list[object] = []
        baseline_savepoints = len(connection.savepoint_ids)

        class _FakeCvatClient:
            def __init__(
                self,
                *,
                organization: str | None = None,
                timeout: int = 10,
                max_duration_seconds: float = 12.0,
            ) -> None:
                self.organization = organization
                self.timeout = timeout
                self.max_duration_seconds = max_duration_seconds
                self.closed = False
                created_clients.append(self)

            def count_job_objects(
                self,
                job_id: int,
                *,
                start_frame: int | None = None,
                stop_frame: int | None = None,
                included_frames: list[int] | None = None,
                allow_missing_meta: bool = False,
            ) -> int:
                calls.append({
                    "job_id": job_id,
                    "start_frame": start_frame,
                    "stop_frame": stop_frame,
                    "included_frames": list(included_frames or []),
                    "allow_missing_meta": allow_missing_meta,
                    "savepoint_depth": len(connection.savepoint_ids),
                    "organization": self.organization,
                    "timeout": self.timeout,
                    "max_duration_seconds": self.max_duration_seconds,
                })
                return 14 if job_id == 7701 else 9

            def close(self) -> None:
                self.closed = True

        with (
            patch("quality.views.audits.CvatClient", _FakeCvatClient),
            patch("quality.views.audits.schedule_assignee_push"),
        ):
            res_pass = self.qc2.post(self.f.url(f"audit-samples/{sample_pass.id}/pass/"), {}, format="json")
        self.assertEqual(res_pass.status_code, 200, res_pass.data)
        sample_pass.refresh_from_db()
        self.assertEqual(sample_pass.checked_object_count, 14)
        self.assertEqual(res_pass.data["checked_object_count"], 14)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["job_id"], 7701)
        self.assertEqual(calls[0]["start_frame"], 100)
        self.assertEqual(calls[0]["stop_frame"], 109)
        self.assertEqual(calls[0]["included_frames"], sample_pass.frames)
        self.assertTrue(calls[0]["allow_missing_meta"])
        self.assertEqual(calls[0]["organization"], "acme-qc2")
        self.assertEqual(calls[0]["timeout"], 10)
        self.assertEqual(calls[0]["max_duration_seconds"], 12.0)
        self.assertEqual(calls[0]["savepoint_depth"], baseline_savepoints)
        self.assertTrue(getattr(created_clients[0], "closed", False))

        # Reject path also captures checked_object_count
        job_reject = self.f.job(
            status=JobStatus.PENDING_QC2,
            annotator=self.f.ann2,
            frame_count=10,
            cvat_job_id=7702,
            cvat_start_frame=200,
            cvat_stop_frame=209,
        )
        sample_reject = ensure_qc2_sample(job_reject)
        assert sample_reject is not None
        baseline_savepoints_reject = len(connection.savepoint_ids)

        with (
            patch("quality.views.audits.CvatClient", _FakeCvatClient),
            patch("quality.views.audits.schedule_assignee_push"),
        ):
            res_reject = self.qc2.post(
                self.f.url(f"audit-samples/{sample_reject.id}/reject/"),
                {"errors": [{"category": self.f.category.id, "frame_number": sample_reject.frames[0]}]},
                format="json",
            )
        self.assertEqual(res_reject.status_code, 200, res_reject.data)
        sample_reject.refresh_from_db()
        self.assertEqual(sample_reject.checked_object_count, 9)
        self.assertEqual(res_reject.data["checked_object_count"], 9)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[1]["job_id"], 7702)
        self.assertEqual(calls[1]["included_frames"], sample_reject.frames)
        self.assertEqual(calls[1]["savepoint_depth"], baseline_savepoints_reject)
        self.assertTrue(getattr(created_clients[1], "closed", False))

    @override_settings(CVAT_URL="http://cvat.local")
    def test_qc2_pass_and_reject_fail_open_on_cvat_error_and_guard_stale_frames(self) -> None:
        job_pass = self.f.job(status=JobStatus.PENDING_QC2, annotator=self.f.ann1, frame_count=10, cvat_job_id=7711)
        sample_pass = ensure_qc2_sample(job_pass)
        assert sample_pass is not None

        job_reject = self.f.job(status=JobStatus.PENDING_QC2, annotator=self.f.ann2, frame_count=10, cvat_job_id=7712)
        sample_reject = ensure_qc2_sample(job_reject)
        assert sample_reject is not None

        closed_flags: list[bool] = []

        class _FailingCvatClient:
            def __init__(self, **_kwargs: object) -> None:
                self.closed = False

            def count_job_objects(self, *_args: object, **_kwargs: object) -> int:
                raise CvatError("CVAT unavailable")

            def close(self) -> None:
                self.closed = True
                closed_flags.append(True)

        with (
            patch("quality.views.audits.CvatClient", _FailingCvatClient),
            patch("quality.views.audits.schedule_assignee_push"),
            self.assertLogs("quality.views.audits", level="WARNING") as pass_logs,
        ):
            r_pass = self.qc2.post(self.f.url(f"audit-samples/{sample_pass.id}/pass/"), {}, format="json")
        self.assertEqual(r_pass.status_code, 200, r_pass.data)
        sample_pass.refresh_from_db()
        job_pass.refresh_from_db()
        self.assertEqual(job_pass.status, JobStatus.APPROVED)
        self.assertIsNone(sample_pass.checked_object_count)
        self.assertTrue(any("checked_object_count prefetch failed" in line for line in pass_logs.output))

        with (
            patch("quality.views.audits.CvatClient", _FailingCvatClient),
            patch("quality.views.audits.schedule_assignee_push"),
            self.assertLogs("quality.views.audits", level="WARNING") as reject_logs,
        ):
            r_reject = self.qc2.post(
                self.f.url(f"audit-samples/{sample_reject.id}/reject/"),
                {"errors": [{"category": self.f.category.id, "frame_number": sample_reject.frames[0]}]},
                format="json",
            )
        self.assertEqual(r_reject.status_code, 200, r_reject.data)
        sample_reject.refresh_from_db()
        job_reject.refresh_from_db()
        self.assertEqual(job_reject.status, JobStatus.REWORK)
        self.assertIsNone(sample_reject.checked_object_count)
        self.assertEqual(len(closed_flags), 2)
        self.assertTrue(any("checked_object_count prefetch failed" in line for line in reject_logs.output))

        # Stale frames between prefetch and _finish() must NOT persist checked_object_count
        job_stale = self.f.job(status=JobStatus.PENDING_QC2, annotator=self.f.ann1, frame_count=10, cvat_job_id=7713)
        sample_stale = ensure_qc2_sample(job_stale)
        assert sample_stale is not None

        class _MutatingFramesClient:
            def __init__(self, **_kwargs: object) -> None:
                pass

            def count_job_objects(self, *_args: object, **_kwargs: object) -> int:
                AuditSample.objects.filter(pk=sample_stale.pk).update(frames=[999])
                return 25

            def close(self) -> None:
                return None

        with (
            patch("quality.views.audits.CvatClient", _MutatingFramesClient),
            patch("quality.views.audits.schedule_assignee_push"),
        ):
            r_stale = self.qc2.post(self.f.url(f"audit-samples/{sample_stale.id}/pass/"), {}, format="json")
        self.assertEqual(r_stale.status_code, 200, r_stale.data)
        sample_stale.refresh_from_db()
        self.assertIsNone(sample_stale.checked_object_count)

    def test_qc2_pass_and_reject_lock_batch_before_audit_sample_and_job(self) -> None:
        job_pass = self.f.job(status=JobStatus.PENDING_QC2, annotator=self.f.ann1, frame_count=10)
        sample_pass = ensure_qc2_sample(job_pass)
        assert sample_pass is not None

        job_reject = self.f.job(status=JobStatus.PENDING_QC2, annotator=self.f.ann2, frame_count=10)
        sample_reject = ensure_qc2_sample(job_reject)
        assert sample_reject is not None

        with (
            patch("quality.views.audits.schedule_assignee_push"),
            CaptureQueriesContext(connection) as ctx_pass,
        ):
            res_pass = self.qc2.post(self.f.url(f"audit-samples/{sample_pass.id}/pass/"), {}, format="json")
        self.assertEqual(res_pass.status_code, 200, res_pass.data)
        pass_locks = [q["sql"] for q in ctx_pass if "FOR UPDATE" in q["sql"]]
        self.assertGreaterEqual(len(pass_locks), 3)
        self.assertIn("projects_batch", pass_locks[0])
        self.assertIn("quality_auditsample", pass_locks[1])
        self.assertIn("jobs_job", pass_locks[2])

        with (
            patch("quality.views.audits.schedule_assignee_push"),
            CaptureQueriesContext(connection) as ctx_reject,
        ):
            res_reject = self.qc2.post(
                self.f.url(f"audit-samples/{sample_reject.id}/reject/"),
                {"errors": [{"category": self.f.category.id, "frame_number": sample_reject.frames[0]}]},
                format="json",
            )
        self.assertEqual(res_reject.status_code, 200, res_reject.data)
        reject_locks = [q["sql"] for q in ctx_reject if "FOR UPDATE" in q["sql"]]
        self.assertGreaterEqual(len(reject_locks), 3)
        self.assertIn("projects_batch", reject_locks[0])
        self.assertIn("quality_auditsample", reject_locks[1])
        self.assertIn("jobs_job", reject_locks[2])

    def test_qc2_finish_stamps_reviewed_cvat_updated_at_and_flags_post_review_drift(self) -> None:
        t0 = datetime(2026, 11, 29, 10, 0, tzinfo=UTC)
        t1 = t0 + timedelta(minutes=15)

        job_pass = self.f.job(
            status=JobStatus.PENDING_QC2,
            annotator=self.f.ann1,
            frame_count=10,
            cvat_job_id=7721,
            cvat_updated_at=t0,
        )
        sample_pass = ensure_qc2_sample(job_pass)
        assert sample_pass is not None

        before = self.qc2.get(self.f.url(f"audit-samples/{sample_pass.id}/"))
        self.assertEqual(before.status_code, 200, before.data)
        self.assertIsNone(before.data["reviewed_cvat_updated_at"])
        self.assertFalse(before.data["annotation_modified_after_review"])

        with patch("quality.views.audits.schedule_assignee_push"):
            res_pass = self.qc2.post(self.f.url(f"audit-samples/{sample_pass.id}/pass/"), {}, format="json")
        self.assertEqual(res_pass.status_code, 200, res_pass.data)
        sample_pass.refresh_from_db()
        self.assertEqual(sample_pass.reviewed_cvat_updated_at, t0)
        self.assertEqual(res_pass.data["reviewed_cvat_updated_at"], "2026-11-29T10:00:00Z")
        self.assertFalse(res_pass.data["annotation_modified_after_review"])

        # Subsequent CVAT annotation edit after QC2 review raises drift flag
        job_pass.cvat_updated_at = t1
        job_pass.save(update_fields=["cvat_updated_at"])
        after_drift = self.qc2.get(self.f.url(f"audit-samples/{sample_pass.id}/"))
        self.assertEqual(after_drift.status_code, 200, after_drift.data)
        self.assertTrue(after_drift.data["annotation_modified_after_review"])

        # Reject also stamps reviewed_cvat_updated_at
        job_reject = self.f.job(
            status=JobStatus.PENDING_QC2,
            annotator=self.f.ann2,
            frame_count=10,
            cvat_job_id=7722,
            cvat_updated_at=t0,
        )
        sample_reject = ensure_qc2_sample(job_reject)
        assert sample_reject is not None
        with patch("quality.views.audits.schedule_assignee_push"):
            res_reject = self.qc2.post(
                self.f.url(f"audit-samples/{sample_reject.id}/reject/"),
                {"errors": [{"category": self.f.category.id, "frame_number": sample_reject.frames[0]}]},
                format="json",
            )
        self.assertEqual(res_reject.status_code, 200, res_reject.data)
        sample_reject.refresh_from_db()
        self.assertEqual(sample_reject.reviewed_cvat_updated_at, t0)
        self.assertFalse(res_reject.data["annotation_modified_after_review"])

        # Non-CVAT job without cvat_updated_at stays None and never reports drift
        job_local = self.f.job(status=JobStatus.PENDING_QC2, annotator=self.f.ann1, frame_count=10)
        sample_local = ensure_qc2_sample(job_local)
        assert sample_local is not None
        with patch("quality.views.audits.schedule_assignee_push"):
            res_local = self.qc2.post(self.f.url(f"audit-samples/{sample_local.id}/pass/"), {}, format="json")
        self.assertEqual(res_local.status_code, 200, res_local.data)
        self.assertIsNone(res_local.data["reviewed_cvat_updated_at"])
        self.assertFalse(res_local.data["annotation_modified_after_review"])

    def test_qc2_start_requires_cvat_account_only_for_cvat_jobs_when_cvat_url_set(self) -> None:
        job_cvat = self.f.job(
            status=JobStatus.PENDING_QC2,
            annotator=self.f.ann1,
            frame_count=10,
            cvat_job_id=7731,
        )
        sample_cvat = ensure_qc2_sample(job_cvat)
        assert sample_cvat is not None

        job_local = self.f.job(status=JobStatus.PENDING_QC2, annotator=self.f.ann2, frame_count=10)
        sample_local = ensure_qc2_sample(job_local)
        assert sample_local is not None

        with override_settings(CVAT_URL="http://cvat.local"):
            blocked = self.qc2.post(self.f.url(f"audit-samples/{sample_cvat.id}/start/"), {}, format="json")
            self.assertEqual(blocked.status_code, 400)
            self.assertIn("liên kết tài khoản CVAT", str(blocked.data))

            # Non-CVAT job is allowed even when CVAT_URL is set and user is unlinked
            ok_local = self.qc2.post(self.f.url(f"audit-samples/{sample_local.id}/start/"), {}, format="json")
            self.assertEqual(ok_local.status_code, 200, ok_local.data)

            # Linking CvatAccount unblocks starting the CVAT job
            CvatAccount.objects.create(user=self.f.qc2, cvat_user_id=77310, cvat_username="qc2_linked")
            ok_cvat = self.qc2.post(self.f.url(f"audit-samples/{sample_cvat.id}/start/"), {}, format="json")
            self.assertEqual(ok_cvat.status_code, 200, ok_cvat.data)
            self.assertEqual(ok_cvat.data["cvat_state"], "in progress")

        # Offline mode (CVAT_URL="") allows unlinked QC2 to start a CVAT job
        qc2_offline = make_user("qc2_offline_start", Role.QC2, project=self.f.project)
        job_offline = self.f.job(
            status=JobStatus.PENDING_QC2,
            annotator=self.f.ann1,
            frame_count=10,
            cvat_job_id=7732,
        )
        sample_offline = ensure_qc2_sample(job_offline, auditor=qc2_offline)
        assert sample_offline is not None
        with override_settings(CVAT_URL=""):
            ok_offline = self.f.client(qc2_offline).post(
                self.f.url(f"audit-samples/{sample_offline.id}/start/"), {}, format="json"
            )
            self.assertEqual(ok_offline.status_code, 200, ok_offline.data)
