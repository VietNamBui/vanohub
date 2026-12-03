"""Cross-module API integration tests for project configuration on main (d750d93).

Covers KPI & Ngưỡng, Audit sampling & actions, auto-lock overdue, notification preferences,
error catalog lifecycle, and storage-only CL12 threshold behavior on main.
"""

import logging
from datetime import timedelta
from decimal import Decimal
from typing import Any
from unittest.mock import patch

from django.conf import settings
from django.core import mail
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from accounts.models import Role, RoleAssignment, User
from accounts.testing import ProjectFixture
from config.exceptions import SkipAlreadyLoggedApiResponseFilter
from config.settings import SecretRedactionFilter, redact_secrets
from cvat_integration.workflow import lock_overdue_jobs
from jobs.models import Job, JobStatus
from projects.models import ActivityLog, Batch, Dataset
from quality.models import Audit, AuditSample, ErrorCategory, ReviewError, ReviewStage, Severity
from quality.qc2 import ensure_qc2_sample


class MainConfigCrossModuleInteractionTests(TestCase):
    """Cross-module propagation tests for project settings on main (d750d93)."""

    def setUp(self) -> None:
        self.f = ProjectFixture("MainCfg")
        self.pm = self.f.client(self.f.pm)
        self.ann1 = self.f.client(self.f.ann1)
        self.qc1 = self.f.client(self.f.qc1)
        self.qc2 = self.f.client(self.f.qc2)

    def _patch_settings(self, payload: dict[str, Any]) -> dict[str, Any]:
        res = self.pm.patch(self.f.url("settings/"), payload, format="json")
        self.assertEqual(res.status_code, 200, res.data)
        self.f.project.refresh_from_db()
        return res.data

    def test_kpi_targets_propagate_to_dashboards_members_and_quality_overview(self) -> None:
        self._patch_settings(
            {
                "kpi_annotation_target": 1200,
                "kpi_qc1_target": 4,
                "kpi_qc2_target": 2,
                "kpi_fpy_target": 92,
                "kpi_qc1_return_max": 6,
                "kpi_qc2_pass_min": 96,
                "kpi_qc1_miss_max": 2,
            }
        )

        # Annotator submits a 600-object job -> 50% of 1200 target; QC1 passes -> 25% of 4 target;
        # QC2 passes -> 50% of 2 target.
        job = self.f.job(
            status=JobStatus.ANNOTATING,
            annotator=self.f.ann1,
            object_count=600,
            frame_count=20,
        )
        sub_res = self.ann1.post(self.f.url(f"my/jobs/{job.id}/submit/"), {}, format="json")
        self.assertEqual(sub_res.status_code, 200, sub_res.data)
        pass_qc1 = self.qc1.post(self.f.url(f"qc1/jobs/{job.id}/pass/"), {}, format="json")
        self.assertEqual(pass_qc1.status_code, 200, pass_qc1.data)
        job.refresh_from_db()

        sample = ensure_qc2_sample(job, auditor=self.f.qc2, actor=self.f.pm)
        self.assertIsNotNone(sample)
        assert sample is not None
        pass_qc2 = self.qc2.post(self.f.url(f"audit-samples/{sample.id}/pass/"), {}, format="json")
        self.assertEqual(pass_qc2.status_code, 200, pass_qc2.data)

        dashboard = self.pm.get(self.f.url("dashboard/")).data
        self.assertEqual(dashboard["kpi_person"], 1200)
        # ProjectFixture has 2 annotators (ann1, ann2) -> team_kpi = 2 * 1200 = 2400
        self.assertEqual(dashboard["team_kpi"], 2400)

        out_analysis = self.pm.get(self.f.url("dashboard/analysis/?metric=output&days=7")).data
        self.assertEqual(out_analysis["kpi"], 2400)

        qual_analysis = self.pm.get(self.f.url("dashboard/analysis/?metric=quality&days=7")).data
        self.assertEqual(qual_analysis["kpi"], 94)  # 100 - kpi_qc1_return_max (6)

        overview = self.pm.get(self.f.url("quality/overview/?days=7")).data
        self.assertEqual(
            overview["targets"],
            {"fpy": 92, "qc1_return_max": 6, "qc2_pass_min": 96, "qc1_miss_max": 2},
        )

        members = {m["user"]["id"]: m for m in self.pm.get(self.f.url("members/")).data}
        self.assertEqual(members[self.f.ann1.id]["kpi"]["target"], 1200)
        self.assertEqual(members[self.f.ann1.id]["kpi"]["percent"], 50)
        self.assertEqual(members[self.f.qc1.id]["kpi"]["target"], 4)
        self.assertEqual(members[self.f.qc1.id]["kpi"]["percent"], 25)
        self.assertEqual(members[self.f.qc2.id]["kpi"]["target"], 2)
        self.assertEqual(members[self.f.qc2.id]["kpi"]["percent"], 50)

        my_dash = self.ann1.get(self.f.url("my/dashboard/")).data
        self.assertEqual(my_dash["target"], 1200)
        self.assertEqual(my_dash["kpi_today"]["value"], 600)
        self.assertEqual(my_dash["kpi_today"]["percent"], 50)

        qc1_dash = self.qc1.get(self.f.url("qc1/dashboard/")).data
        self.assertEqual(qc1_dash["target"], 4)
        self.assertEqual(qc1_dash["kpi_today"]["value"], 1)
        self.assertEqual(qc1_dash["kpi_today"]["percent"], 25)

        qc2_dash = self.qc2.get(self.f.url("qc2/dashboard/")).data
        self.assertEqual(qc2_dash["target"], 2)
        self.assertEqual(qc2_dash["kpi_today"]["value"], 1)
        self.assertEqual(qc2_dash["kpi_today"]["percent"], 50)

    def test_overload_job_threshold_and_notification_prefs_drive_members_and_alerts(self) -> None:
        User.objects.filter(pk=self.f.ann1.id).update(last_seen_at=timezone.now())
        for _ in range(2):
            self.f.job(status=JobStatus.ANNOTATING, annotator=self.f.ann1)

        self._patch_settings({"overload_job_threshold": 3})
        members = {m["user"]["id"]: m for m in self.pm.get(self.f.url("members/")).data}
        self.assertEqual(members[self.f.ann1.id]["status"], "onboard")
        self.assertNotIn("overload", {a["kind"] for a in self.pm.get(self.f.url("alerts/")).data})

        self._patch_settings({"overload_job_threshold": 2})
        members = {m["user"]["id"]: m for m in self.pm.get(self.f.url("members/")).data}
        self.assertEqual(members[self.f.ann1.id]["status"], "overloaded")
        self.assertIn("overload", {a["kind"] for a in self.pm.get(self.f.url("alerts/")).data})

        # Disabling overload.app hides overload alert
        self._patch_settings({"notifications": {"overload": {"app": False, "email": False}}})
        self.assertNotIn("overload", {a["kind"] for a in self.pm.get(self.f.url("alerts/")).data})

        # Partial event-key PATCH merges with existing prefs instead of wiping omitted keys
        data = self._patch_settings({"notifications": {"audit_fail": {"app": False, "email": False}}})
        self.assertFalse(data["notifications"]["overload"]["app"])
        self.assertFalse(data["notifications"]["audit_fail"]["app"])
        self.assertNotIn("overload", {a["kind"] for a in self.pm.get(self.f.url("alerts/")).data})

        # Partial channel-key PATCH preserves canonical DEFAULT_EMAIL (overdue.email=True) and saved app
        data = self._patch_settings({"notifications": {"overdue": {"app": False}}})
        self.assertFalse(data["notifications"]["overdue"]["app"])
        self.assertTrue(data["notifications"]["overdue"]["email"])
        data = self._patch_settings({"notifications": {"overdue": {"email": False}}})
        self.assertFalse(data["notifications"]["overdue"]["app"])
        self.assertFalse(data["notifications"]["overdue"]["email"])
        self.assertEqual(data["notifications"]["rework"]["label"], "Job bị trả về vượt ngưỡng")

        # Malformed payloads are rejected with 400 rather than silently coerced
        self.assertEqual(
            self.pm.patch(self.f.url("settings/"), {"notifications": "invalid"}, format="json").status_code,
            400,
        )
        self.assertEqual(
            self.pm.patch(
                self.f.url("settings/"), {"notifications": {"overload": {"app": "false"}}}, format="json"
            ).status_code,
            400,
        )

    def test_max_rework_rounds_drives_qc2_escalation_rework_alert_and_four_eyes(self) -> None:
        self._patch_settings({"max_rework_rounds": 1})
        job = self.f.job(status=JobStatus.PENDING_QC2, annotator=self.f.ann1, frame_count=20)

        # Four-eyes: dual-role annotator+QC2 cannot be assigned to audit their own job
        RoleAssignment.objects.create(project=self.f.project, user=self.f.ann1, role=Role.QC2)
        bad_audit = self.pm.post(
            self.f.url("audits/"),
            {"scope": "job", "jobs": [job.id], "rate": 20, "auditor": self.f.ann1.id},
            format="json",
        )
        self.assertEqual(bad_audit.status_code, 400)

        # Create valid job-scope audit for qc2
        good_audit = self.pm.post(
            self.f.url("audits/"),
            {"scope": "job", "jobs": [job.id], "rate": 20, "auditor": self.f.qc2.id},
            format="json",
        )
        self.assertEqual(good_audit.status_code, 201, good_audit.data)
        sample1 = AuditSample.objects.get(job=job, result=AuditSample.Result.PENDING)

        # Four-eyes also blocks reassigning pending sample to job's annotator
        bad_assign = self.pm.post(
            self.f.url(f"audit-samples/{sample1.id}/assign/"),
            {"auditor": self.f.ann1.id},
            format="json",
        )
        self.assertEqual(bad_assign.status_code, 400)

        # Reject #1: rework_round becomes 1 (== max_rework_rounds -> rework alert fires, not escalated yet)
        rej1 = self.qc2.post(
            self.f.url(f"audit-samples/{sample1.id}/reject/"),
            {"errors": [{"category": self.f.category.id, "description": "Lỗi lần 1"}], "to": "anno"},
            format="json",
        )
        self.assertEqual(rej1.status_code, 200, rej1.data)
        job.refresh_from_db()
        self.assertEqual(job.status, JobStatus.REWORK)
        self.assertEqual(job.rework_round, 1)
        self.assertFalse(job.is_escalated)
        self.assertIn("rework", {a["kind"] for a in self.pm.get(self.f.url("alerts/")).data})

        # Resubmit -> QC1 pass -> Reject #2: rework_round becomes 2 (> max_rework_rounds=1) -> escalated
        self.assertEqual(self.ann1.post(self.f.url(f"my/jobs/{job.id}/submit/"), {}, format="json").status_code, 200)
        self.assertEqual(self.qc1.post(self.f.url(f"qc1/jobs/{job.id}/pass/"), {}, format="json").status_code, 200)
        audit2 = self.pm.post(
            self.f.url("audits/"),
            {"scope": "job", "jobs": [job.id], "rate": 20, "auditor": self.f.qc2.id},
            format="json",
        )
        self.assertEqual(audit2.status_code, 201, audit2.data)
        sample2 = AuditSample.objects.get(job=job, result=AuditSample.Result.PENDING)
        rej2 = self.qc2.post(
            self.f.url(f"audit-samples/{sample2.id}/reject/"),
            {"errors": [{"category": self.f.category.id, "description": "Lỗi lần 2"}], "to": "anno"},
            format="json",
        )
        self.assertEqual(rej2.status_code, 200, rej2.data)
        job.refresh_from_db()
        self.assertEqual(job.rework_round, 2)
        self.assertTrue(job.is_escalated)

    def test_audit_fail_error_rate_drives_audit_verdict_and_alerts(self) -> None:
        audit = Audit.objects.create(
            project=self.f.project,
            batch=self.f.batch,
            scope=Audit.Scope.TASK,
            method="random",
            sampling_rate=20,
            seed=0,
            eligible_count=2,
            status=Audit.Status.COMPLETED,
            completed_at=timezone.now(),
            created_by=self.f.pm,
            auditor=self.f.qc2,
        )
        j1 = self.f.job(status=JobStatus.APPROVED)
        j2 = self.f.job(status=JobStatus.REWORK)
        AuditSample.objects.create(audit=audit, job=j1, frames=[0], result=AuditSample.Result.PASS, auditor=self.f.qc2)
        AuditSample.objects.create(
            audit=audit, job=j2, frames=[0], result=AuditSample.Result.REJECT, auditor=self.f.qc2
        )

        # 50% rejection rate vs 5% threshold -> fail + audit_fail alert
        self._patch_settings({"audit_fail_error_rate": 5})
        audits = {a["id"]: a for a in self.pm.get(self.f.url("audits/")).data}
        self.assertEqual(audits[audit.id]["conclusion"]["error_rate"], 50.0)
        self.assertEqual(audits[audit.id]["conclusion"]["verdict"], "fail")
        alert_kinds = {a["kind"] for a in self.pm.get(self.f.url("alerts/")).data}
        self.assertIn("audit_fail", alert_kinds)

        # Raising threshold to 60% dynamically reclassifies completed audit to pass
        self._patch_settings({"audit_fail_error_rate": 60})
        audits = {a["id"]: a for a in self.pm.get(self.f.url("audits/")).data}
        self.assertEqual(audits[audit.id]["conclusion"]["verdict"], "pass")
        alert_kinds = {a["kind"] for a in self.pm.get(self.f.url("alerts/")).data}
        self.assertNotIn("audit_fail", alert_kinds)
        self.assertIn("audit", alert_kinds)

    def test_auto_lock_after_hours_locks_overdue_jobs_and_blocks_submit(self) -> None:
        opt_in_batch = Batch.objects.create(
            project=self.f.project, dataset=self.f.dataset, name="B-AutoLock", auto_lock_overdue=True
        )
        opt_out_batch = Batch.objects.create(
            project=self.f.project, dataset=self.f.dataset, name="B-NoAutoLock", auto_lock_overdue=False
        )
        five_hours_ago = timezone.now() - timedelta(hours=5)
        j_in = self.f.job(
            status=JobStatus.ANNOTATING, batch=opt_in_batch, annotator=self.f.ann1, deadline=five_hours_ago
        )
        j_out = self.f.job(
            status=JobStatus.ANNOTATING, batch=opt_out_batch, annotator=self.f.ann1, deadline=five_hours_ago
        )

        # Threshold 6h > 5h overdue -> nothing locked
        self._patch_settings({"auto_lock_after_hours": 6})
        self.assertEqual(lock_overdue_jobs(self.f.project, actor=self.f.pm), [])

        # Threshold 4h < 5h overdue -> only opt-in batch job gets locked, and submit is blocked
        self._patch_settings({"auto_lock_after_hours": 4})
        locked_ids = lock_overdue_jobs(self.f.project, actor=self.f.pm)
        self.assertEqual(locked_ids, [j_in.id])
        j_in.refresh_from_db()
        j_out.refresh_from_db()
        self.assertTrue(j_in.is_locked)
        self.assertFalse(j_out.is_locked)
        self.assertTrue(ActivityLog.objects.filter(project=self.f.project, action="job.lock", job=j_in).exists())

        blocked_submit = self.ann1.post(self.f.url(f"my/jobs/{j_in.id}/submit/"), {}, format="json")
        self.assertEqual(blocked_submit.status_code, 400)

    def test_sampling_rate_dataset_override_and_audit_actions(self) -> None:
        # main validates sampling_rate strictly in 10..100
        self.assertEqual(self.pm.patch(self.f.url("settings/"), {"sampling_rate": 9}, format="json").status_code, 400)
        self.assertEqual(self.pm.patch(self.f.url("settings/"), {"sampling_rate": 101}, format="json").status_code, 400)
        self._patch_settings({"sampling_rate": 20})

        strategy = self.pm.get(self.f.url("audit-strategy/")).data
        self.assertEqual(strategy["sampling_rate"], 20)
        self.assertGreaterEqual(len(strategy["history"]), 1)

        # Default dataset uses project.sampling_rate = 20% -> 4 of 20 frames
        j_default = self.f.job(status=JobStatus.PENDING_QC2, frame_count=20)
        s_default = ensure_qc2_sample(j_default, auditor=self.f.qc2, actor=self.f.pm)
        assert s_default is not None
        self.assertEqual(len(s_default.frames), 4)

        # Dataset sampling_rate_override = 50% overrides project 20% -> 10 of 20 frames
        ds2 = Dataset.objects.create(project=self.f.project, name="D-Override")
        ds_patch = self.pm.patch(self.f.url(f"datasets/{ds2.id}/"), {"sampling_rate_override": 50}, format="json")
        self.assertEqual(ds_patch.status_code, 200, ds_patch.data)
        ds2.refresh_from_db()
        b2 = Batch.objects.create(project=self.f.project, dataset=ds2, name="B-Override")
        j_override = self.f.job(status=JobStatus.PENDING_QC2, dataset=ds2, batch=b2, frame_count=20)
        s_override = ensure_qc2_sample(j_override, auditor=self.f.qc2, actor=self.f.pm)
        assert s_override is not None
        self.assertEqual(len(s_override.frames), 10)

        # Task-scope audit auto-assigns jobs entering PENDING_QC2 from QC1 pass, and supports raise-rate / reopen
        b3 = Batch.objects.create(project=self.f.project, dataset=self.f.dataset, name="B-TaskAudit")
        j_task = self.f.job(status=JobStatus.PENDING_QC1, batch=b3, frame_count=20)
        create_res = self.pm.post(
            self.f.url("audits/"),
            {"scope": "task", "tasks": [b3.id], "rate": 30, "auditor": self.f.qc2.id},
            format="json",
        )
        self.assertEqual(create_res.status_code, 201, create_res.data)
        audit_id = create_res.data[0]["id"]

        self.assertEqual(self.qc1.post(self.f.url(f"qc1/jobs/{j_task.id}/pass/"), {}, format="json").status_code, 200)
        s_task = AuditSample.objects.get(audit_id=audit_id, job=j_task)
        self.assertEqual(s_task.auditor_id, self.f.qc2.id)
        self.assertEqual(len(s_task.frames), 6)  # 30% of 20

        # Pass closes task-scope audit -> raise-rate reopens and bumps rate +10 to 40%
        self.assertEqual(
            self.qc2.post(self.f.url(f"audit-samples/{s_task.id}/pass/"), {}, format="json").status_code, 200
        )
        audit = Audit.objects.get(pk=audit_id)
        self.assertEqual(audit.status, Audit.Status.COMPLETED)

        raised = self.pm.post(self.f.url(f"audits/{audit_id}/raise-rate/"), {}, format="json")
        self.assertEqual(raised.status_code, 200, raised.data)
        self.assertEqual(raised.data["sampling_rate"], 40)
        self.assertEqual(raised.data["status"], Audit.Status.IN_PROGRESS)

        # Close again and test explicit reopen
        Audit.objects.filter(pk=audit_id).update(status=Audit.Status.COMPLETED, completed_at=timezone.now())
        reopened = self.pm.post(self.f.url(f"audits/{audit_id}/reopen/"), {}, format="json")
        self.assertEqual(reopened.status_code, 200, reopened.data)
        self.assertEqual(reopened.data["status"], Audit.Status.IN_PROGRESS)

    def test_error_category_lifecycle_interacts_with_qc1_return_and_qc2_reject(self) -> None:
        used_res = self.pm.post(
            self.f.url("error-categories/"),
            {
                "name": "Sai kích thước cuboid",
                "severity": Severity.MAJOR,
                "applies_to": "both",
                "weight": 3,
                "auto_return": True,
            },
            format="json",
        )
        self.assertEqual(used_res.status_code, 201, used_res.data)
        used_id = used_res.data["id"]
        self.assertEqual(used_res.data["weight"], 3)
        self.assertTrue(used_res.data["auto_return"])

        unused_res = self.pm.post(
            self.f.url("error-categories/"),
            {"name": "Lỗi tạm chưa dùng", "severity": Severity.MINOR, "applies_to": "both"},
            format="json",
        )
        self.assertEqual(unused_res.status_code, 201, unused_res.data)
        unused_id = unused_res.data["id"]

        # QC1 returns job using custom category
        job = self.f.job(status=JobStatus.PENDING_QC1, annotator=self.f.ann1, frame_count=20)
        ret_res = self.qc1.post(
            self.f.url(f"qc1/jobs/{job.id}/return/"),
            {"category": used_id, "location": "12", "description": "Box quá rộng"},
            format="json",
        )
        self.assertEqual(ret_res.status_code, 200, ret_res.data)
        self.assertTrue(ReviewError.objects.filter(job=job, stage=ReviewStage.QC1, category_id=used_id).exists())

        # Anno resubmits -> QC1 passes -> QC2 rejects back to Anno using custom category -> Anno resubmits
        self.assertEqual(self.ann1.post(self.f.url(f"my/jobs/{job.id}/submit/"), {}, format="json").status_code, 200)
        self.assertEqual(self.qc1.post(self.f.url(f"qc1/jobs/{job.id}/pass/"), {}, format="json").status_code, 200)
        job.refresh_from_db()
        sample = ensure_qc2_sample(job, auditor=self.f.qc2, actor=self.f.pm)
        assert sample is not None
        qc2_rej = self.qc2.post(
            self.f.url(f"audit-samples/{sample.id}/reject/"),
            {
                "errors": [{"category": used_id, "location": "12", "description": "QC1 bỏ sót"}],
                "to": "anno",
                "comment": "Anno sửa lại",
            },
            format="json",
        )
        self.assertEqual(qc2_rej.status_code, 200, qc2_rej.data)
        job.refresh_from_db()
        self.assertEqual(job.status, JobStatus.REWORK)
        self.assertTrue(ReviewError.objects.filter(job=job, stage=ReviewStage.QC2, category_id=used_id).exists())
        self.assertEqual(self.ann1.post(self.f.url(f"my/jobs/{job.id}/submit/"), {}, format="json").status_code, 200)

        # Delete unused -> hard delete; delete referenced -> soft deactivate & block reuse
        self.assertEqual(self.pm.delete(self.f.url(f"error-categories/{unused_id}/")).status_code, 204)
        self.assertFalse(ErrorCategory.objects.filter(pk=unused_id).exists())

        self.assertEqual(self.pm.delete(self.f.url(f"error-categories/{used_id}/")).status_code, 204)
        cat = ErrorCategory.objects.get(pk=used_id)
        self.assertFalse(cat.is_active)
        self.assertTrue(ActivityLog.objects.filter(project=self.f.project, action="error_category.deactivate").exists())
        self.assertEqual(ReviewError.objects.filter(category_id=used_id).count(), 2)

        # Deactivated category cannot be used for new QC1 returns
        reuse_res = self.qc1.post(
            self.f.url(f"qc1/jobs/{job.id}/return/"),
            {"category": used_id, "description": "Không hợp lệ"},
            format="json",
        )
        self.assertEqual(reuse_res.status_code, 400)

    def test_cl12_thresholds_persist_to_overview_without_gating_delivery_on_main(self) -> None:
        self._patch_settings({"quality_cl_threshold": "99.00", "defect_rate_threshold": "1.00"})

        overview = self.pm.get(self.f.url("overview/")).data
        self.assertEqual(Decimal(str(overview["thresholds"]["quality_cl"])), Decimal("99.00"))
        self.assertEqual(Decimal(str(overview["thresholds"]["defect_error_rate"])), Decimal("1.00"))
        self.assertEqual(overview["metrics"]["quality_cl"]["status"], "pending_definition")
        self.assertEqual(overview["metrics"]["defect_error_rate"]["status"], "pending_definition")

        # On main (d750d93), delivery checks only APPROVED jobs + 0 pending samples, not CL12 thresholds
        batch = Batch.objects.create(project=self.f.project, dataset=self.f.dataset, name="B-Deliver")
        job = Job.objects.create(
            project=self.f.project,
            dataset=self.f.dataset,
            batch=batch,
            name="Deliver-1",
            status=JobStatus.APPROVED,
            annotator=self.f.ann1,
            qc1_reviewer=self.f.qc1,
        )
        audit = Audit.objects.create(
            project=self.f.project,
            batch=batch,
            scope=Audit.Scope.JOB,
            method="random",
            sampling_rate=20,
            seed=0,
            eligible_count=1,
            status=Audit.Status.COMPLETED,
            completed_at=timezone.now(),
            created_by=self.f.pm,
        )
        AuditSample.objects.create(
            audit=audit, job=job, frames=[0], result=AuditSample.Result.REJECT, auditor=self.f.qc2
        )

        self.assertIn("ready", {a["kind"] for a in self.pm.get(self.f.url("alerts/")).data})
        deliver_res = self.pm.post(self.f.url("deliveries/"), {"batch": batch.id, "note": "Giao"}, format="json")
        self.assertEqual(deliver_res.status_code, 201, deliver_res.data)

    def test_alerts_filter_before_cap_honor_pm_progress_and_include_personal_qc2(self) -> None:
        now = timezone.now()
        User.objects.filter(pk=self.f.ann1.id).update(last_seen_at=now)
        self._patch_settings({"overload_job_threshold": 1})
        # Create 20 overdue + 20 due_soon jobs (40 alerts) while disabling both kinds in app
        for i in range(20):
            self.f.job(
                status=JobStatus.ANNOTATING,
                annotator=self.f.ann1,
                deadline=now - timedelta(hours=i + 2),
            )
            self.f.job(
                status=JobStatus.ANNOTATING,
                annotator=self.f.ann2,
                deadline=now + timedelta(hours=2),
            )
        self._patch_settings(
            {
                "notifications": {
                    "overdue": {"app": False, "email": False},
                    "due_soon": {"app": False, "email": False},
                    "overload": {"app": True, "email": False},
                }
            }
        )
        # Filtering happens before [:40], so overload is not evicted by 40 disabled overdue/due_soon alerts
        kinds = {a["kind"] for a in self.pm.get(self.f.url("alerts/")).data}
        self.assertIn("overload", kinds)
        self.assertNotIn("overdue", kinds)
        self.assertNotIn("due_soon", kinds)

        # PM personal notify_prefs.progress=False suppresses progress kinds (overdue/due_soon/audit/audit_fail)
        self._patch_settings({"notifications": {"overdue": {"app": True}}})
        self.assertIn("overdue", {a["kind"] for a in self.pm.get(self.f.url("alerts/")).data})
        pref_off = self.pm.patch("/api/auth/me/", {"notify_prefs": {"progress": False}}, format="json")
        self.assertEqual(pref_off.status_code, 200, pref_off.data)
        self.f.pm.refresh_from_db()
        pm_kinds = {a["kind"] for a in self.pm.get(self.f.url("alerts/")).data}
        self.assertNotIn("overdue", pm_kinds)
        self.assertIn("overload", pm_kinds)

        # PM with progress=True also sees personal QC2 sample assignments (implied QC2 role)
        pref_on = self.pm.patch("/api/auth/me/", {"notify_prefs": {"progress": True}}, format="json")
        self.assertEqual(pref_on.status_code, 200, pref_on.data)
        self.f.pm.refresh_from_db()
        qc2_job = self.f.job(status=JobStatus.PENDING_QC2, annotator=self.f.ann1, frame_count=10)
        sample = ensure_qc2_sample(qc2_job, auditor=self.f.pm, actor=self.f.pm)
        assert sample is not None
        pm_keys = {a["key"] for a in self.pm.get(self.f.url("alerts/")).data}
        self.assertIn(f"qc2_sample:{sample.pk}", pm_keys)

    def test_send_alert_emails_handles_empty_pm_emails_order_and_smtp_rollback(self) -> None:
        now = timezone.now()
        self.f.job(status=JobStatus.ANNOTATING, annotator=self.f.ann1, deadline=now - timedelta(hours=3))
        self._patch_settings({"notifications": {"overdue": {"app": True, "email": True}}})

        # No PM has email yet -> must NOT record keys in emailed_alert_keys
        mail.outbox.clear()
        call_command("send_alert_emails")
        self.f.project.refresh_from_db()
        self.assertEqual(len(mail.outbox), 0)
        self.assertEqual(self.f.project.emailed_alert_keys, [])

        # Add PM email, simulate SMTP failure -> claimed keys must be rolled back for retry
        User.objects.filter(pk=self.f.pm.id).update(email="pm@example.test")
        with (
            patch(
                "projects.management.commands.send_alert_emails.send_mail",
                side_effect=RuntimeError("smtp down"),
            ),
            self.assertRaises(RuntimeError),
        ):
            call_command("send_alert_emails")
        self.f.project.refresh_from_db()
        self.assertEqual(self.f.project.emailed_alert_keys, [])

        # Retry succeeds -> sends once, records keys in order; second run sends nothing
        mail.outbox.clear()
        call_command("send_alert_emails")
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["pm@example.test"])
        self.f.project.refresh_from_db()
        self.assertTrue(any(k.startswith("overdue:") for k in self.f.project.emailed_alert_keys))

        mail.outbox.clear()
        call_command("send_alert_emails")
        self.assertEqual(len(mail.outbox), 0)

    def test_activity_log_reconciliation_for_qc2_metrics_assignment_and_notes(self) -> None:
        # 1. Submit -> QC1 pass -> assign QC2 -> reassign QC2 via AuditSampleViewSet.assign
        qc2_alt = User.objects.create_user("MainCfg_qc2_alt", password="pw")
        RoleAssignment.objects.create(project=self.f.project, user=qc2_alt, role=Role.QC2)

        job1 = self.f.job(status=JobStatus.ANNOTATING, annotator=self.f.ann1, frame_count=20)
        self.assertEqual(self.ann1.post(self.f.url(f"my/jobs/{job1.id}/submit/"), {}, format="json").status_code, 200)
        sub_log = ActivityLog.objects.filter(job=job1, action="job.status").order_by("-id").first()
        assert sub_log is not None
        self.assertIn("chuyển sang QC1", sub_log.note)

        self.assertEqual(self.qc1.post(self.f.url(f"qc1/jobs/{job1.id}/pass/"), {}, format="json").status_code, 200)
        job1.refresh_from_db()
        sample1 = ensure_qc2_sample(job1, auditor=self.f.qc2, actor=self.f.pm)
        assert sample1 is not None

        reassign = self.pm.post(
            self.f.url(f"audit-samples/{sample1.id}/assign/"),
            {"auditor": qc2_alt.id},
            format="json",
        )
        self.assertEqual(reassign.status_code, 200, reassign.data)
        assign_log = ActivityLog.objects.filter(job=job1, action="qc2.assign_auditor").order_by("-id").first()
        assert assign_log is not None
        assert isinstance(assign_log.after, dict)
        self.assertEqual(assign_log.after["auditor_id"], qc2_alt.id)

        job_detail = self.pm.get(self.f.url(f"jobs/{job1.id}/")).data
        step_labels = [s["label"] for s in job_detail["steps"]]
        self.assertIn("Đổi QC2", step_labels)
        participant_qc2_ids = {p["user"]["id"] for p in job_detail["participants"] if p["role"] == "QC2"}
        self.assertIn(qc2_alt.id, participant_qc2_ids)

        # 2. VanoHub QC2 reject to anno is now visible in quality/people and member detail return rate
        qc2_alt_client = self.f.client(qc2_alt)
        rej = qc2_alt_client.post(
            self.f.url(f"audit-samples/{sample1.id}/reject/"),
            {"errors": [{"category": self.f.category.id, "description": "Lỗi QC2"}], "to": "anno"},
            format="json",
        )
        self.assertEqual(rej.status_code, 200, rej.data)

        # 3. QC2 reject to qc1 is strictly disallowed (400) — all rejects return to Anno
        job2 = self.f.job(status=JobStatus.PENDING_QC2, annotator=self.f.ann1, frame_count=20)
        sample2 = ensure_qc2_sample(job2, auditor=self.f.qc2, actor=self.f.pm)
        assert sample2 is not None
        rej_qc1 = self.qc2.post(
            self.f.url(f"audit-samples/{sample2.id}/reject/"),
            {"errors": [{"category": self.f.category.id, "description": "QC1 sót"}], "to": "qc1"},
            format="json",
        )
        self.assertEqual(rej_qc1.status_code, 400)

        # ann1 had 1 real submission (job1) and 1 rework return (job1) -> 100.0% return rate (not 50.0% or 0%)
        people = self.pm.get(self.f.url("quality/people/?days=7")).data["rows"]
        ann_row = next(r for r in people if r["user"]["id"] == self.f.ann1.id and r["position"] == "anno")
        self.assertEqual(ann_row["rate"], 100.0)

        member_detail = self.pm.get(self.f.url(f"members/{self.f.ann1.id}/detail/")).data
        self.assertEqual(member_detail["stat"]["value"], 100.0)

    def test_operational_logging_and_secret_redaction_are_wired(self) -> None:
        self.assertEqual(
            settings.REST_FRAMEWORK["EXCEPTION_HANDLER"],
            "config.exceptions.vanohub_exception_handler",
        )
        self.assertIn("skip_logged_api", settings.LOGGING["loggers"]["django.request"]["filters"])

        with self.assertLogs("config.exceptions", level="WARNING") as captured:
            res = self.qc2.patch(self.f.url("settings/"), {"sampling_rate": 30}, format="json")
        self.assertEqual(res.status_code, 403)
        self.assertTrue(any("api.denied" in msg and "status=403" in msg for msg in captured.output))

        # SkipAlreadyLoggedApiResponseFilter drops duplicate django.request log for same status
        filt = SkipAlreadyLoggedApiResponseFilter()
        rec = logging.LogRecord("django.request", logging.WARNING, __file__, 1, "Forbidden", (), None)
        rec.request = res.wsgi_request
        rec.status_code = 403
        self.assertFalse(filt.filter(rec))

        # Secret redaction masks Bearer tokens, JWTs, and password parameters
        jwt_sample = "eyJhbGciOiJIUzI1NiJ9.eyJ1c2VyX2lkIjoxfQ.signature12345678"
        raw = f"Authorization: Bearer supersecrettoken123 jwt={jwt_sample} password=my_secret_pw"
        cleaned = redact_secrets(raw)
        self.assertNotIn("supersecrettoken123", cleaned)
        self.assertNotIn(jwt_sample, cleaned)
        self.assertNotIn("my_secret_pw", cleaned)

        sec_filter = SecretRedactionFilter()
        log_rec = logging.LogRecord("test", logging.WARNING, __file__, 1, "token=%s", ("Bearer abcd12345678",), None)
        self.assertTrue(sec_filter.filter(log_rec))
        self.assertNotIn("abcd12345678", str(log_rec.msg))
