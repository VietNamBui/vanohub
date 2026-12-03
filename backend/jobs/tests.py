from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from accounts.models import Role
from accounts.testing import ProjectFixture, make_user
from projects.models import ActivityLog

from .models import JobStatus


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

    def test_history_keeps_removed_assignee(self):
        """Gỡ người phụ trách: lịch sử vẫn ghi cả lần giao lẫn lần gỡ."""
        self.pm.post(self.f.url(f"jobs/{self.job.id}/assign/"), {"annotator": self.f.ann2.id}, format="json")
        response = self.pm.post(self.f.url(f"jobs/{self.job.id}/assign/"), {"annotator": None}, format="json")
        name = self.f.ann2.get_full_name() or self.f.ann2.username
        summaries = [h["summary"] for h in response.data["history"]]
        self.assertIn(f"Gỡ {name} khỏi Anno", summaries[0])
        self.assertTrue(any(f"{name}" in s and ("Giao Anno" in s or "Đổi Anno" in s) for s in summaries[1:]))
        # Cột "Nhân sự tham gia" vẫn giữ người đã gỡ, đánh dấu không còn làm.
        row = next(j for j in self.pm.get(self.f.url("jobs/")).data["results"] if j["id"] == self.job.id)
        removed = [p for p in row["participants"] if p["user"]["id"] == self.f.ann2.id]
        self.assertEqual([(p["role"], p["current"]) for p in removed], [("Anno", False)])

    def test_history_steps_follow_the_work_including_rework(self):
        """Mục "Lịch sử": Giao job → Anno → QC1 trả về → Anno làm lại (lần 1) → QC1 → đang Audit (QC2) → Delivery."""
        from cvat_integration.workflow import apply_cvat_job

        job = self.f.job(status=JobStatus.PENDING_ANNOTATION)
        type(job).objects.filter(pk=job.pk).update(annotator=None, qc1_reviewer=None)  # job chưa giao ai
        self.pm.post(
            self.f.url(f"jobs/{job.id}/assign/"),
            {"annotator": self.f.ann1.id, "qc1_reviewer": self.f.qc1.id},
            format="json",
        )
        job.refresh_from_db()
        for stage, state in [
            ("annotation", "completed"),
            ("validation", "rejected"),
            ("annotation", "completed"),
            ("validation", "completed"),
        ]:
            apply_cvat_job(job, {"id": 1, "stage": stage, "state": state})
            job.save()
        steps = self.pm.get(self.f.url(f"jobs/{job.id}/")).data["steps"]
        self.assertEqual(
            [(s["label"], s["state"]) for s in steps],
            [
                ("Giao job", "done"),
                ("Giao QC1", "done"),
                ("Anno", "done"),
                ("QC1 trả về", "returned"),
                ("Anno làm lại (lần 1)", "done"),
                ("QC1", "done"),
                ("Audit (QC2)", "current"),
                ("Delivery", "todo"),
            ],
        )
        qc1_name = self.f.qc1.get_full_name() or self.f.qc1.username
        self.assertEqual(steps[3]["who"]["full_name"], qc1_name)  # người QC1 trả về được ghi đúng tên

    def test_reassigning_locked_job_unlocks_it(self):
        """Job khoá vì quá hạn → PM giao lại: gỡ người cũ và mở khoá."""
        self.pm.post(self.f.url(f"jobs/{self.job.id}/lock/"))
        response = self.pm.post(self.f.url(f"jobs/{self.job.id}/assign/"), {"annotator": self.f.ann2.id}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual((response.data["annotator"]["id"], response.data["is_locked"]), (self.f.ann2.id, False))

    def test_bulk_deadline_and_overdue_filter(self):
        other = self.f.job(status=JobStatus.PENDING_QC1)
        past = (timezone.now() - timedelta(hours=1)).isoformat()
        body = {"ids": [self.job.id, other.id], "deadline": past}
        self.assertEqual(self.pm.post(self.f.url("jobs/bulk-deadline/"), body, format="json").status_code, 200)
        self.assertEqual(self.pm.get(self.f.url("jobs/?overdue=1")).data["count"], 2)

    def test_resolve_escalation(self):
        self.job.is_escalated, self.job.rework_round = True, 3
        self.job.save()
        response = self.pm.post(
            self.f.url(f"jobs/{self.job.id}/resolve-escalation/"), {"annotator": self.f.ann2.id}, format="json"
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertFalse(response.data["is_escalated"])
        self.assertEqual(response.data["rework_round"], 0)

    def test_job_queue_counts_by_stage(self):
        self.f.job(status=JobStatus.PENDING_QC2)
        data = self.pm.get(self.f.url("job-queue/")).data
        stages = {s["stage"]: s["total"] for s in data["stages"]}
        self.assertEqual(stages, {"annotation": 1, "qc1": 0, "qc2": 1})


class JobQc2ColumnTests(TestCase):
    def test_job_list_exposes_open_audit_sample_auditor(self):
        from accounts.testing import ProjectFixture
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


class AnnotatorScreenTests(TestCase):
    """Màn hình Anno: Job của tôi (chỉ job của mình, chia nhóm), Nộp / Nộp lại, Dashboard Anno."""

    def setUp(self):
        self.f = ProjectFixture()
        self.ann = self.f.client(self.f.ann1)
        self.doing = self.f.job(status=JobStatus.ANNOTATING, annotator=self.f.ann1)
        self.fix = self.f.job(status=JobStatus.REWORK, annotator=self.f.ann1, rework_round=1)
        self.sent = self.f.job(status=JobStatus.PENDING_QC1, annotator=self.f.ann1)
        self.other = self.f.job(status=JobStatus.ANNOTATING, annotator=self.f.ann2)

    def test_lists_only_my_jobs_grouped(self):
        data = self.ann.get(self.f.url("my/jobs/")).data
        self.assertEqual(
            {r["id"]: r["bucket"] for r in data["results"]},
            {self.doing.id: "doing", self.fix.id: "fix", self.sent.id: "submitted"},
        )
        self.assertEqual(data["counts"], {"all": 3, "doing": 1, "submitted": 1, "fix": 1, "autoqc": 0})
        self.assertEqual(data["results"][0]["id"], self.fix.id)  # Cần sửa lên đầu

    def test_reopened_rework_job_still_needs_fixing(self):
        """Mở lại job bị trả về trên CVAT (state in progress) vẫn thuộc nhóm Cần sửa."""
        type(self.fix).objects.filter(pk=self.fix.pk).update(status=JobStatus.ANNOTATING)
        rows = self.ann.get(self.f.url("my/jobs/")).data["results"]
        self.assertEqual(next(r for r in rows if r["id"] == self.fix.id)["bucket"], "fix")

    def test_cannot_open_someone_elses_job(self):
        self.assertEqual(self.ann.get(self.f.url(f"my/jobs/{self.other.id}/")).status_code, 404)
        self.assertEqual(self.ann.post(self.f.url(f"my/jobs/{self.other.id}/submit/")).status_code, 404)

    def test_pm_without_annotator_role_is_forbidden(self):
        self.assertEqual(self.f.client(self.f.pm).get(self.f.url("my/jobs/")).status_code, 403)

    def test_submit_moves_job_to_qc1_and_logs_history(self):
        response = self.ann.post(self.f.url(f"my/jobs/{self.doing.id}/submit/"))
        self.assertEqual(response.status_code, 200, response.data)
        self.doing.refresh_from_db()
        self.assertEqual(self.doing.status, JobStatus.PENDING_QC1)
        self.assertIsNotNone(self.doing.annotation_completed_at)
        submission = self.doing.submissions.get()
        self.assertEqual((submission.round, submission.source, submission.annotator), (0, "vanohub", self.f.ann1))
        self.assertEqual(response.data["bucket"], "submitted")
        self.assertIn(("Anno", "done"), [(s["label"], s["state"]) for s in response.data["steps"]])
        log = ActivityLog.objects.filter(job=self.doing, action="job.status").latest("id")
        self.assertEqual(log.after["by"], self.f.ann1.id)
        self.assertIn("Anno nộp", log.note)

    def test_resubmit_after_return_shows_reason_first(self):
        from quality.models import ErrorCategory, ReviewError

        category = ErrorCategory.objects.create(project=self.f.project, name="Sai hướng")
        ActivityLog.record(
            project=self.f.project,
            actor=self.f.qc1,
            action="job.status",
            target=self.fix,
            job=self.fix,
            before={"status": JobStatus.QC1_REVIEWING},
            after={"status": JobStatus.REWORK, "by": self.f.qc1.id, "round": 1},
        )
        ReviewError.objects.create(
            job=self.fix,
            stage="qc1",
            rework_round=0,
            category=category,
            severity="major",
            location="#02 và #07",
            description="Căn lại hướng cuboid.",
            reported_by=self.f.qc1,
        )
        detail = self.ann.get(self.f.url(f"my/jobs/{self.fix.id}/")).data
        self.assertEqual(detail["last_return"]["stage"], "QC1")
        self.assertIn("Sai hướng · frame #02 và #07", detail["last_return"]["note"])
        response = self.ann.post(self.f.url(f"my/jobs/{self.fix.id}/submit/"))
        self.assertEqual(response.status_code, 200, response.data)
        self.assertIn("Anno làm lại (lần 1)", [s["label"] for s in response.data["steps"]])

    def test_cannot_submit_twice_or_locked(self):
        self.assertEqual(self.ann.post(self.f.url(f"my/jobs/{self.sent.id}/submit/")).status_code, 400)
        type(self.doing).objects.filter(pk=self.doing.pk).update(is_locked=True)
        self.assertEqual(self.ann.post(self.f.url(f"my/jobs/{self.doing.id}/submit/")).status_code, 400)

    def test_dashboard_counts_today_output_and_held_jobs(self):
        from jobs.models import ObjectCountLog

        type(self.sent).objects.filter(pk=self.sent.pk).update(annotation_completed_at=timezone.now(), object_count=120)
        ObjectCountLog.objects.create(job=self.sent, annotator=self.f.ann1, counted_at=timezone.now(), object_count=120)
        data = self.ann.get(self.f.url("my/dashboard/")).data
        self.assertEqual(data["kpi_today"]["value"], 120)
        self.assertEqual(data["daily"][-1]["value"], 120)
        self.assertEqual((data["held"]["total"], data["held"]["fix"], data["held"]["doing"]), (2, 1, 1))
        self.assertEqual(data["held"]["jobs"][0]["bucket"], "fix")
        self.assertEqual(data["on_time"]["total"], 1)

    def test_alerts_and_search_only_cover_my_jobs(self):
        type(self.doing).objects.filter(pk=self.doing.pk).update(assigned_at=timezone.now(), cvat_job_id=9001)
        type(self.other).objects.filter(pk=self.other.pk).update(cvat_job_id=9002)
        alerts = self.ann.get(self.f.url("alerts/")).data
        kinds = {(a["kind"], a["link"]["id"]) for a in alerts}
        self.assertIn(("assigned", self.doing.id), kinds)
        self.assertIn(("rework", self.fix.id), kinds)
        self.assertNotIn(self.other.id, {a["link"]["id"] for a in alerts})
        self.assertEqual([j["id"] for j in self.ann.get(self.f.url("search/?q=J-9001")).data["jobs"]], [self.doing.id])
        self.assertEqual(self.ann.get(self.f.url("search/?q=J-9002")).data["jobs"], [])
        # Tắt "Giao job và trả về" → không còn thông báo giao job / trả về.
        self.f.ann1.notify_prefs = {"progress": False}
        self.f.ann1.save(update_fields=["notify_prefs"])
        self.assertEqual(
            [a for a in self.ann.get(self.f.url("alerts/")).data if a["kind"] in ("assigned", "rework")], []
        )


class Qc1ScreenTests(TestCase):
    """Màn hình QC1: hàng đợi (chỉ job mình là QC1), Đạt QC1, Trả về kèm lỗi, dashboard."""

    def setUp(self):
        self.f = ProjectFixture()
        self.qc1 = self.f.client(self.f.qc1)
        self.waiting = self.f.job(status=JobStatus.PENDING_QC1)
        self.doing = self.f.job(status=JobStatus.QC1_REVIEWING)
        self.recheck = self.f.job(status=JobStatus.PENDING_QC1, rework_round=1)
        self.not_yet = self.f.job(status=JobStatus.ANNOTATING)

    def test_queue_groups(self):
        data = self.qc1.get(self.f.url("qc1/jobs/")).data
        self.assertEqual(
            {r["id"]: r["bucket"] for r in data["results"]},
            {self.waiting.id: "waiting", self.doing.id: "doing", self.recheck.id: "recheck"},
        )
        self.assertEqual(self.f.client(self.f.ann1).get(self.f.url("qc1/jobs/")).status_code, 403)

    def test_pass_moves_to_qc2_and_counts_as_done(self):
        response = self.qc1.post(self.f.url(f"qc1/jobs/{self.waiting.id}/pass/"))
        self.assertEqual(response.status_code, 200, response.data)
        self.waiting.refresh_from_db()
        self.assertEqual(self.waiting.status, JobStatus.PENDING_QC2)
        self.assertIsNotNone(self.waiting.qc1_completed_at)
        self.assertEqual(response.data["bucket"], "done")
        self.assertEqual(self.qc1.post(self.f.url(f"qc1/jobs/{self.waiting.id}/pass/")).status_code, 400)
        dash = self.qc1.get(self.f.url("qc1/dashboard/")).data
        self.assertEqual((dash["kpi_today"]["value"], dash["today"]["first"]), (1, 1))
        self.assertEqual(dash["queue"]["total"], 2)

    def test_return_requires_category_and_reason_then_goes_to_anno(self):
        url = self.f.url(f"qc1/jobs/{self.doing.id}/return/")
        self.assertEqual(self.qc1.post(url, {"category": self.f.category.id}, format="json").status_code, 400)
        body = {"category": self.f.category.id, "description": "Thiếu cuboid xe máy", "location": "480"}
        response = self.qc1.post(url, body, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        self.doing.refresh_from_db()
        self.assertEqual((self.doing.status, self.doing.rework_round), (JobStatus.REWORK, 1))
        # Anno thấy lý do trả về.
        note = self.f.client(self.doing.annotator).get(self.f.url(f"my/jobs/{self.doing.id}/")).data["last_return"]
        self.assertEqual(note["stage"], "QC1")
        self.assertIn("Thiếu cuboid xe máy", note["note"])

    def test_only_assigned_qc1_can_decide(self):
        other = make_user("qc1b", Role.QC1, project=self.f.project)
        self.assertEqual(self.f.client(other).post(self.f.url(f"qc1/jobs/{self.waiting.id}/pass/")).status_code, 403)


class DataQueuePipelineTests(TestCase):
    """Data Queue: mỗi bước chia Chưa assign / Chưa bắt đầu / Đang làm; bấm ô → trang Job lọc đúng ô đó."""

    def setUp(self):
        from quality.qc2 import ensure_qc2_sample

        self.f = ProjectFixture()
        self.pm = self.f.client(self.f.pm)
        J = type(self.f.job(status=JobStatus.PENDING_ANNOTATION))  # 1 anno_waiting
        self.unassigned = self.f.job(status=JobStatus.PENDING_ANNOTATION)
        J.objects.filter(pk=self.unassigned.pk).update(annotator=None)
        self.f.job(status=JobStatus.REWORK, rework_round=1)  # anno_waiting
        self.f.job(status=JobStatus.ANNOTATING)  # anno_doing
        self.f.job(status=JobStatus.QC1_REVIEWING)  # qc1_doing
        self.qc2_free = self.f.job(status=JobStatus.PENDING_QC2)  # qc2_unassigned
        self.qc2_doing = self.f.job(status=JobStatus.PENDING_QC2, cvat_state="in progress")
        ensure_qc2_sample(self.qc2_doing, auditor=self.f.qc2)
        self.f.job(status=JobStatus.APPROVED)

    def test_counts_per_cell(self):
        pipe = self.pm.get(self.f.url("job-queue/")).data["pipeline"]
        self.assertEqual(pipe["anno"], {"unassigned": 1, "waiting": 2, "doing": 1, "total": 4, "overdue": 0})
        self.assertEqual(pipe["qc1"], {"unassigned": 0, "waiting": 0, "doing": 1, "total": 1, "overdue": 0})
        self.assertEqual(pipe["qc2"], {"unassigned": 1, "waiting": 0, "doing": 1, "total": 2, "overdue": 0})
        self.assertEqual(pipe["done"], 1)

    def test_counts_for_one_team(self):
        from teams.models import Team

        team = Team.objects.create(project=self.f.project, name="Team X")
        other = self.f.job(status=JobStatus.ANNOTATING)
        type(self.f.batch).objects.filter(pk=self.f.batch.pk).update(team=team)
        pipe = self.pm.get(self.f.url(f"job-queue/?team={team.id}")).data["pipeline"]
        self.assertEqual(pipe["anno"]["doing"], 2)  # cả 2 job Đang làm đều thuộc task của team
        self.assertEqual(
            self.pm.get(self.f.url(f"job-queue/?team={team.id + 999}")).data["pipeline"]["anno"]["total"], 0
        )
        self.assertIsNotNone(other)

    def test_job_list_filters_by_cell(self):
        ids = [j["id"] for j in self.pm.get(self.f.url("jobs/?pipeline=anno_unassigned")).data["results"]]
        self.assertEqual(ids, [self.unassigned.id])
        ids = [j["id"] for j in self.pm.get(self.f.url("jobs/?pipeline=qc2_doing")).data["results"]]
        self.assertEqual(ids, [self.qc2_doing.id])


class OpenCvatStartsJobTests(TestCase):
    """Bấm "Mở CVAT" trên VanoHub: job new / bị trả về → in progress (CVAT không tự đổi khi mở job)."""

    def setUp(self):
        self.f = ProjectFixture()

    def test_annotator_open_moves_new_and_rework_to_in_progress(self):
        job = self.f.job(
            status=JobStatus.PENDING_ANNOTATION, annotator=self.f.ann1, cvat_stage="annotation", cvat_state="new"
        )
        data = self.f.client(self.f.ann1).post(self.f.url(f"my/jobs/{job.id}/start/")).data
        self.assertEqual((data["status"], data["cvat_state"]), (JobStatus.ANNOTATING, "in progress"))
        rework = self.f.job(
            status=JobStatus.REWORK,
            annotator=self.f.ann1,
            rework_round=1,
            cvat_stage="annotation",
            cvat_state="rejected",
        )
        self.f.client(self.f.ann1).post(self.f.url(f"my/jobs/{rework.id}/start/"))
        rework.refresh_from_db()
        self.assertEqual((rework.status, rework.rework_round), (JobStatus.ANNOTATING, 1))
        # Vẫn thuộc nhóm "Cần sửa" của Anno.
        row = next(
            r for r in self.f.client(self.f.ann1).get(self.f.url("my/jobs/")).data["results"] if r["id"] == rework.id
        )
        self.assertEqual(row["bucket"], "fix")

    def test_other_people_cannot_start(self):
        job = self.f.job(
            status=JobStatus.PENDING_ANNOTATION, annotator=self.f.ann1, cvat_stage="annotation", cvat_state="new"
        )
        self.assertEqual(self.f.client(self.f.ann2).post(self.f.url(f"my/jobs/{job.id}/start/")).status_code, 404)

    def test_qc1_open_moves_to_reviewing(self):
        job = self.f.job(status=JobStatus.PENDING_QC1, cvat_stage="validation", cvat_state="new")
        data = self.f.client(self.f.qc1).post(self.f.url(f"qc1/jobs/{job.id}/start/")).data
        self.assertEqual(data["status"], JobStatus.QC1_REVIEWING)

    def test_history_shows_when_current_step_started(self):
        job = self.f.job(
            status=JobStatus.PENDING_ANNOTATION, annotator=self.f.ann1, cvat_stage="annotation", cvat_state="new"
        )
        ann = self.f.client(self.f.ann1)
        step = next(s for s in ann.get(self.f.url(f"my/jobs/{job.id}/")).data["steps"] if s["state"] == "current")
        self.assertEqual((step["label"], step["sub"], step["at"]), ("Anno", "Chưa bắt đầu", None))
        ann.post(self.f.url(f"my/jobs/{job.id}/start/"))
        step = next(s for s in ann.get(self.f.url(f"my/jobs/{job.id}/")).data["steps"] if s["state"] == "current")
        self.assertEqual((step["label"], step["sub"]), ("Anno", "Đang làm"))
        self.assertIsNotNone(step["at"])


class JobDetailIssuesTests(TestCase):
    """Ngăn chi tiết job (PM / Anno / QC1): danh sách issue QC kèm frame / nội dung, không gồm issue Auto QC hay Anno tự ghi."""

    def test_detail_lists_qc_issues_without_auto_qc(self):
        from accounts.testing import ProjectFixture
        from jobs.models import CvatIssue

        f = ProjectFixture()
        job = f.job(status=JobStatus.REWORK, annotator=f.ann1)
        CvatIssue.objects.create(
            job=job, cvat_issue_id=501, frame=7, owner=f.qc1, message="Lệch lông mày", created_at=timezone.now()
        )
        CvatIssue.objects.create(
            job=job, cvat_issue_id=502, frame=8, message="[AUTO-QC] ...", is_auto_qc=True, created_at=timezone.now()
        )
        issues = f.client(f.pm).get(f.url(f"jobs/{job.id}/")).data["issues"]
        self.assertEqual([(i["id"], i["frame"], i["message"]) for i in issues], [(501, 7, "Lệch lông mày")])

    def test_anno_and_qc1_details_list_issues_on_first_round_and_unlinked_owners(self):
        from accounts.testing import ProjectFixture
        from jobs.models import CvatIssue

        f = ProjectFixture()
        now = timezone.now()
        job = f.job(status=JobStatus.QC1_REVIEWING, annotator=f.ann1, rework_round=0)
        CvatIssue.objects.create(job=job, cvat_issue_id=601, frame=2, owner=None, message="Cuboid lệch", created_at=now)
        CvatIssue.objects.create(
            job=job, cvat_issue_id=602, frame=0, owner=f.qc1, message="Thiếu xe", resolved=True, created_at=now
        )
        CvatIssue.objects.create(job=job, cvat_issue_id=603, frame=1, owner=f.ann1, message="Anno note", created_at=now)
        CvatIssue.objects.create(
            job=job, cvat_issue_id=604, frame=3, message="[AUTO-QC]", is_auto_qc=True, created_at=now
        )
        expected = [(601, 2, False), (602, 0, True)]
        anno_issues = f.client(f.ann1).get(f.url(f"my/jobs/{job.id}/")).data["issues"]
        qc1_issues = f.client(f.qc1).get(f.url(f"qc1/jobs/{job.id}/")).data["issues"]
        self.assertEqual([(i["id"], i["frame"], i["resolved"]) for i in anno_issues], expected)
        self.assertEqual([(i["id"], i["frame"], i["resolved"]) for i in qc1_issues], expected)

    def test_reassigned_job_excludes_previous_annotator_self_issue(self):
        from django.db.models import Prefetch

        from accounts.testing import ProjectFixture
        from jobs.anno_views import job_issues
        from jobs.models import CvatIssue, Job

        f = ProjectFixture()
        now = timezone.now()
        job = f.job(status=JobStatus.ANNOTATING, annotator=f.ann2, rework_round=0)
        CvatIssue.objects.create(
            job=job, cvat_issue_id=611, frame=0, owner=f.ann1, annotator=f.ann1, message="Old anno note", created_at=now
        )
        CvatIssue.objects.create(
            job=job, cvat_issue_id=612, frame=1, owner=None, annotator=f.ann1, message="Unlinked QC", created_at=now
        )
        CvatIssue.objects.create(
            job=job, cvat_issue_id=613, frame=2, owner=f.qc1, annotator=f.ann1, message="QC1 issue", created_at=now
        )
        # Kiểm cả nhánh ORM và nhánh prefetched (kèm defense-in-depth lọc is_auto_qc=True).
        CvatIssue.objects.create(
            job=job, cvat_issue_id=614, frame=3, message="[AUTO-QC]", is_auto_qc=True, created_at=now
        )
        self.assertEqual([i["id"] for i in job_issues(job)], [612, 613])
        prefetched_job = Job.objects.prefetch_related(
            Prefetch("cvat_issues", queryset=CvatIssue.objects.select_related("owner"), to_attr="qc_issues")
        ).get(pk=job.pk)
        self.assertEqual([i["id"] for i in job_issues(prefetched_job)], [612, 613])

    def test_sync_issues_flags_preqc_and_auto_qc_envelopes(self):
        from accounts.testing import ProjectFixture
        from cvat_integration.issues import sync_issues
        from cvat_integration.models import CvatAccount
        from jobs.anno_views import job_issues
        from jobs.models import CvatIssue

        f = ProjectFixture()
        f.project.cvat_org_slug = "acme"
        f.project.save()
        CvatAccount.objects.create(user=f.qc1, cvat_user_id=61, cvat_username="qc1")
        job = f.job(status=JobStatus.REWORK, cvat_job_id=501, annotator=f.ann1)

        def raw_issue(iid, owner=None):
            return {
                "id": iid,
                "job": 501,
                "frame": 0,
                "owner": {"id": owner} if owner else None,
                "resolved": False,
                "created_date": timezone.now().isoformat(),
            }

        class Fake:
            def _get_all(self, path, params=None):
                return {
                    "issues": [raw_issue(11), raw_issue(12), raw_issue(13), raw_issue(14, owner=61)],
                    "comments": [
                        {"id": 1, "issue": 11, "message": "[E6][major][REF:auto:E6:t240:jump] Auto check"},
                        {"id": 2, "issue": 12, "message": "[E3][major][REF:preqc:E3:s1] Pre-QC check"},
                        {"id": 3, "issue": 13, "message": "[AUTO-QC] Rule violation"},
                        {"id": 4, "issue": 14, "message": "[GEO-SIZE][major] Cuboid lệch"},
                    ],
                }[path]

        sync_issues(f.project, Fake())
        flags = dict(CvatIssue.objects.filter(job=job).values_list("cvat_issue_id", "is_auto_qc"))
        self.assertEqual(flags, {11: True, 12: True, 13: True, 14: False})
        self.assertEqual([i["id"] for i in job_issues(job)], [14])

    def test_vanohub_issue_resolve_rbac_four_eyes_and_sync_preservation(self):
        from accounts.models import Role, RoleAssignment
        from accounts.testing import ProjectFixture, make_user
        from cvat_integration.issues import sync_issues
        from cvat_integration.models import CvatAccount
        from jobs.models import CvatIssue
        from projects.models import ActivityLog
        from quality.models import Audit, AuditSample, SamplingMethod

        f = ProjectFixture()
        f.project.cvat_org_slug = "acme"
        f.project.save()
        CvatAccount.objects.create(user=f.qc1, cvat_user_id=61, cvat_username="qc1")
        other_qc1 = make_user("other_qc1", Role.QC1, project=f.project)
        outsider = make_user("outsider_issue")

        job = f.job(
            status=JobStatus.QC1_REVIEWING,
            cvat_job_id=701,
            annotator=f.ann1,
        )
        issue = CvatIssue.objects.create(
            job=job,
            cvat_issue_id=901,
            frame=4,
            owner=f.qc1,
            owner_cvat_id=61,
            annotator=f.ann1,
            message="[GEO-SIZE][major] Cuboid lệch",
            resolved=False,
            cvat_resolved=False,
            created_at=timezone.now(),
        )
        endpoint = f.url(f"jobs/{job.id}/issues/{issue.cvat_issue_id}/resolve/")

        # Cross-project outsider gets 404 isolation
        self.assertEqual(f.client(outsider).post(endpoint, {"resolved": True}).status_code, 404)
        # Annotator cannot resolve QC issues (403)
        self.assertEqual(f.client(f.ann1).post(endpoint, {"resolved": True}).status_code, 403)
        # Unassigned QC1 cannot resolve (403)
        self.assertEqual(f.client(other_qc1).post(endpoint, {"resolved": True}).status_code, 403)

        # Dual PM + Annotator on own annotated job blocked by four-eyes (403)
        RoleAssignment.objects.create(user=f.pm, project=f.project, role=Role.ANNOTATOR)
        own_job = f.job(status=JobStatus.QC1_REVIEWING, cvat_job_id=702, annotator=f.pm)
        own_issue = CvatIssue.objects.create(
            job=own_job,
            cvat_issue_id=902,
            frame=1,
            owner=f.qc1,
            annotator=f.pm,
            message="[E2][major] Sai lớp",
            created_at=timezone.now(),
        )
        self.assertEqual(
            f.client(f.pm)
            .post(f.url(f"jobs/{own_job.id}/issues/{own_issue.cvat_issue_id}/resolve/"), {"resolved": True})
            .status_code,
            403,
        )

        # PM (unassigned as QC1/QC2 auditor) is blocked from resolving on behalf of Anno/QC (403)
        self.assertEqual(f.client(f.pm).post(endpoint, {"resolved": True}).status_code, 403)

        # Assigned QC1 is blocked (400) while job is in REWORK (before Anno resubmits)
        job.status = JobStatus.REWORK
        job.save(update_fields=["status"])
        self.assertEqual(f.client(f.qc1).post(endpoint, {"resolved": True}).status_code, 400)
        job.status = JobStatus.QC1_REVIEWING
        job.save(update_fields=["status"])

        # Assigned QC1 resolves issue in QC1 stage -> persisted + ActivityLog recorded
        resp = f.client(f.qc1).post(endpoint, {"resolved": True})
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.data["resolved"])
        self.assertIsNotNone(resp.data["resolved_by"])
        issue.refresh_from_db()
        self.assertTrue(issue.resolved)
        self.assertEqual(issue.resolved_by_id, f.qc1.id)
        self.assertTrue(ActivityLog.objects.filter(job=job, action="issue.resolve").exists())

        # Subsequent CVAT sync where CVAT still reports resolved=False MUST NOT overwrite VanoHub resolved=True
        class FakeCvat:
            def _get_all(self, path, params=None):
                return {
                    "issues": [
                        {
                            "id": 901,
                            "job": 701,
                            "frame": 4,
                            "owner": {"id": 61},
                            "resolved": False,
                            "created_date": timezone.now().isoformat(),
                        }
                    ],
                    "comments": [{"id": 1, "issue": 901, "message": "[GEO-SIZE][major] Cuboid lệch"}],
                }[path]

        sync_issues(f.project, FakeCvat())
        issue.refresh_from_db()
        self.assertTrue(issue.resolved)
        self.assertFalse(issue.cvat_resolved)

        # Assigned QC2 auditor can reopen the issue ONLY when job reaches PENDING_QC2
        job.status = JobStatus.PENDING_QC2
        job.save(update_fields=["status"])
        audit = Audit.objects.create(
            project=f.project,
            batch=job.batch,
            method=SamplingMethod.RANDOM,
            sampling_rate=50,
            seed=1,
            eligible_count=1,
            created_by=f.pm,
        )
        AuditSample.objects.create(audit=audit, job=job, auditor=f.qc2, frames=[4])
        reopen = f.client(f.qc2).post(endpoint, {"resolved": False})
        self.assertEqual(reopen.status_code, 200)
        self.assertFalse(reopen.data["resolved"])
        self.assertTrue(ActivityLog.objects.filter(job=job, action="issue.reopen").exists())

        # Delivered job cannot mutate issue resolution (400 for assigned QC2, 403 for unassigned PM)
        job.status = JobStatus.DELIVERED
        job.save(update_fields=["status"])
        self.assertEqual(f.client(f.qc2).post(endpoint, {"resolved": True}).status_code, 400)
        self.assertEqual(f.client(f.pm).post(endpoint, {"resolved": True}).status_code, 403)

    def test_sync_issues_extracts_3d_targets_envelope_fields_and_enforces_db_constraints(self):
        from django.core.exceptions import ValidationError
        from django.db import IntegrityError, transaction

        from accounts.testing import ProjectFixture
        from cvat_integration.issues import sync_issues
        from cvat_integration.models import CvatAccount
        from jobs.anno_views import job_issues
        from jobs.models import CvatIssue

        f = ProjectFixture()
        f.project.cvat_org_slug = "lidar-org"
        f.project.save()
        CvatAccount.objects.create(user=f.qc1, cvat_user_id=88, cvat_username="qc1_lidar")
        job = f.job(status=JobStatus.REWORK, cvat_job_id=801, annotator=f.ann1)

        pos_track = [1.0, 2.0, 0.5, 0.0, 0.0, 1.2, 4.5, 1.9, 1.6, 0.0, 43.0, 0.0, 0.0, 0.0, 0.0, 0.0]
        pos_shape = [3.0, 4.0, 0.2, 0.0, 0.0, 0.0, 1.0, 1.0, 1.7, 0.0, 0.0, 12.0, 0.0, 0.0, 0.0, 0.0]

        class FakeLidarCvat:
            def _get_all(self, path, params=None):
                return {
                    "issues": [
                        {
                            "id": 201,
                            "job": 801,
                            "frame": 5,
                            "position": pos_track,
                            "owner": {"id": 88},
                            "resolved": False,
                            "created_date": timezone.now().isoformat(),
                        },
                        {
                            "id": 202,
                            "job": 801,
                            "frame": 8,
                            "position": pos_shape,
                            "owner": {"id": 88},
                            "resolved": False,
                            "created_date": timezone.now().isoformat(),
                        },
                        {
                            "id": 203,
                            "job": 801,
                            "frame": 9,
                            "position": [10.0, 20.0],
                            "owner": {"id": 88},
                            "resolved": False,
                            "created_date": timezone.now().isoformat(),
                        },
                    ],
                    "comments": [
                        {"id": 1, "issue": 201, "message": "[TRK-BRK][minor] Đứt track xe tải [FRAMES:5-14]"},
                        {"id": 2, "issue": 202, "message": "[OCC-WRG][minor] Sai cờ che khuất"},
                        {"id": 3, "issue": 203, "message": "Ghi chú viết tay không theo mẫu"},
                    ],
                }[path]

        sync_issues(f.project, FakeLidarCvat())
        rows = {r.cvat_issue_id: r for r in CvatIssue.objects.filter(job=job)}
        self.assertEqual(rows[201].defect_code, "TRK-BRK")
        self.assertEqual(rows[201].primary_category, "E6")
        self.assertEqual(rows[201].severity, "major")  # clamped up to E6 major floor
        self.assertEqual((rows[201].frame_start, rows[201].frame_end), (5, 14))
        self.assertEqual((rows[201].track_id, rows[201].shape_id), (42, None))

        self.assertEqual(rows[202].defect_code, "OCC-WRG")
        self.assertEqual(rows[202].primary_category, "E5")
        self.assertEqual(rows[202].severity, "minor")
        self.assertEqual((rows[202].track_id, rows[202].shape_id), (None, 11))

        self.assertEqual(rows[203].defect_code, "")
        self.assertEqual(rows[203].primary_category, "")
        self.assertEqual(rows[203].severity, "minor")
        self.assertEqual((rows[203].track_id, rows[203].shape_id), (None, None))

        serialized = {item["id"]: item for item in job_issues(job)}
        self.assertEqual(serialized[201]["track_id"], 42)
        self.assertEqual(serialized[201]["primary_category"], "E6")
        self.assertEqual((serialized[201]["frame_start"], serialized[201]["frame_end"]), (5, 14))

        # Model clean() & PostgreSQL CheckConstraints reject invalid spans and dual 3D targets
        bad_dual = CvatIssue(
            job=job,
            cvat_issue_id=9991,
            frame=0,
            track_id=1,
            shape_id=2,
            created_at=timezone.now(),
        )
        with self.assertRaises(ValidationError):
            bad_dual.full_clean()
        with self.assertRaises(IntegrityError), transaction.atomic():
            bad_dual.save()

        with self.assertRaises(IntegrityError), transaction.atomic():
            CvatIssue.objects.create(
                job=job,
                cvat_issue_id=9992,
                frame=0,
                frame_start=10,
                frame_end=3,
                created_at=timezone.now(),
            )

        # Tamper defense (G3-A): Annotator downgrading severity, wiping 3D track_id, or injecting [REF:auto:]
        # in CVAT opening comment sets `tampered=True` while preserving locked fields.
        class TamperedLidarCvat:
            def _get_all(self, path, params=None):
                assert (params or {}).get("sort") == "id"
                return {
                    "issues": [
                        {
                            "id": 201,
                            "job": 801,
                            "frame": 5,
                            "position": [1.0, 2.0],  # wiped 3D track_id!
                            "owner": {"id": 88},
                            "resolved": True,
                            "created_date": timezone.now().isoformat(),
                        }
                    ],
                    "comments": [
                        {
                            "id": 1,
                            "issue": 201,
                            "message": "[OCC-WRG][minor][REF:auto:spoof] Downgraded & spoofed",
                        }
                    ],
                }[path]

        sync_issues(f.project, TamperedLidarCvat())
        r201 = CvatIssue.objects.get(cvat_issue_id=201)
        self.assertTrue(r201.tampered)
        self.assertFalse(r201.is_auto_qc)
        self.assertEqual(r201.defect_code, "TRK-BRK")
        self.assertEqual(r201.primary_category, "E6")
        self.assertEqual(r201.severity, "major")
        self.assertEqual(r201.track_id, 42)
        self.assertEqual((r201.frame_start, r201.frame_end), (5, 14))
