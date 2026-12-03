from django.test import TestCase

# Create your tests here.


class AnnoSpeedTests(TestCase):
    """Tốc độ object/giờ: chỉ giờ làm của Anno giữ job (ClickHouse giả), object theo cách tính KPI."""

    def test_speed_counts_only_annotator_time(self):
        from datetime import timedelta
        from unittest import mock

        from django.test import override_settings
        from django.utils import timezone

        from accounts.testing import ProjectFixture
        from analytics.working_time import anno_speed
        from cvat_integration.models import CvatAccount
        from jobs.models import ObjectCountLog

        f = ProjectFixture()
        CvatAccount.objects.create(user=f.ann1, cvat_user_id=11, cvat_username="ann1")
        CvatAccount.objects.create(user=f.qc1, cvat_user_id=12, cvat_username="qc1")
        job = f.job(cvat_job_id=900, annotator=f.ann1)
        now = timezone.now()
        ObjectCountLog.objects.create(job=job, annotator=f.ann1, counted_at=now, object_count=30)
        rows = [
            {"job_id": 900, "user_id": 11, "ms": 30 * 60 * 1000},  # Anno làm 30 phút
            {"job_id": 900, "user_id": 12, "ms": 60 * 60 * 1000},
        ]  # QC1 mở job 1 giờ → không tính
        response = mock.Mock(status_code=200, raise_for_status=lambda: None, json=lambda: {"data": rows})
        session = mock.MagicMock()
        session.__enter__.return_value = session
        session.post.return_value = response
        with (
            override_settings(CLICKHOUSE_URL="http://ch"),
            mock.patch("analytics.working_time.requests.Session", return_value=session),
        ):
            speed = anno_speed(f.project, now.replace(hour=0, minute=0), now + timedelta(minutes=1))
        assert speed is not None
        self.assertEqual((speed["objects"], speed["hours"], speed["per_hour"]), (30, 0.5, 60.0))
        self.assertFalse(session.trust_env)
        self.assertFalse(session.post.call_args.kwargs["allow_redirects"])
        self.assertEqual(session.post.call_args.kwargs["timeout"], 10)
        self.assertEqual(session.post.call_args.kwargs["params"]["readonly"], "1")

    def test_no_clickhouse_returns_none(self):
        from django.utils import timezone

        from accounts.testing import ProjectFixture
        from analytics.working_time import anno_speed

        self.assertIsNone(anno_speed(ProjectFixture().project, timezone.now(), timezone.now()))

    def test_clickhouse_rejects_redirect_3xx(self):
        from datetime import timedelta
        from unittest import mock

        from django.test import override_settings
        from django.utils import timezone

        from analytics.working_time import _working_ms

        now = timezone.now()
        session = mock.MagicMock()
        session.__enter__.return_value = session
        session.post.return_value = mock.Mock(status_code=302, json=lambda: {"data": []})
        with (
            override_settings(CLICKHOUSE_URL="http://ch:8123", CLICKHOUSE_DB="cvat"),
            mock.patch("analytics.working_time.requests.Session", return_value=session),
        ):
            res = _working_ms([900], now, now + timedelta(hours=1))
        self.assertIsNone(res)
        self.assertFalse(session.trust_env)
        self.assertFalse(session.post.call_args.kwargs["allow_redirects"])

    def test_clickhouse_rejects_invalid_db_and_url(self):
        from datetime import timedelta
        from unittest import mock

        from django.test import override_settings
        from django.utils import timezone

        from analytics.working_time import _working_ms, available

        now = timezone.now()
        for bad_db in ("cvat; DROP TABLE events", "1bad", "a" * 65, "cvat\n", ""):
            with (
                self.subTest(bad_db=bad_db),
                override_settings(CLICKHOUSE_URL="http://ch:8123", CLICKHOUSE_DB=bad_db),
                mock.patch("analytics.working_time.requests.Session") as session_cls,
            ):
                self.assertFalse(available())
                self.assertIsNone(_working_ms([900], now, now + timedelta(hours=1)))
                session_cls.assert_not_called()

        for bad_url in (
            "ftp://ch:8123",
            "http://user:superpass@ch:8123",
            "http://ch:99999",
            "http://ch:0",
            "http://ch?readonly=0",
            "http://ch#frag",
            "http://ch\r\n",
        ):
            with (
                self.subTest(bad_url=bad_url),
                override_settings(CLICKHOUSE_URL=bad_url, CLICKHOUSE_DB="cvat"),
                mock.patch("analytics.working_time.requests.Session") as session_cls,
            ):
                self.assertFalse(available())
                self.assertIsNone(_working_ms([900], now, now + timedelta(hours=1)))
                session_cls.assert_not_called()

    def test_clickhouse_request_exception_redacts_secrets_in_warning_log(self):
        from datetime import timedelta
        from unittest import mock

        import requests
        from django.test import override_settings
        from django.utils import timezone

        from analytics.working_time import _working_ms

        now = timezone.now()
        session = mock.MagicMock()
        session.__enter__.return_value = session
        session.post.side_effect = requests.ConnectionError("Failed password=ch_secret_pw Bearer tok_secret_12345")
        with (
            override_settings(CLICKHOUSE_URL="http://ch:8123", CLICKHOUSE_DB="cvat"),
            mock.patch("analytics.working_time.requests.Session", return_value=session),
            self.assertLogs("analytics.working_time", level="WARNING") as logs,
        ):
            self.assertIsNone(_working_ms([900], now, now + timedelta(hours=1)))
        joined = "\n".join(logs.output)
        self.assertNotIn("ch_secret_pw", joined)
        self.assertNotIn("tok_secret_12345", joined)
        self.assertIn("[REDACTED]", joined)


class ObjectLeaderboardTests(TestCase):
    """Bảng xếp hạng theo số object: đúng khoảng ngày, cùng object thì cùng hạng, chỉ PM xem được."""

    def setUp(self):
        from datetime import timedelta

        from django.utils import timezone

        from accounts.models import Role
        from accounts.testing import ProjectFixture, make_user
        from jobs.models import ObjectCountLog

        self.f = f = ProjectFixture()
        self.ann3 = make_user("P_ann3", Role.ANNOTATOR, project=f.project)
        now = timezone.now()
        # ann1: 10 object hôm nay. ann2: 6 object cách đây 2 ngày, hôm nay lưu lên 10 → hôm nay tính 4.
        # ann3: chưa làm gì.
        job1, job2 = f.job(annotator=f.ann1), f.job(annotator=f.ann2)
        ObjectCountLog.objects.create(job=job1, annotator=f.ann1, counted_at=now, object_count=10)
        ObjectCountLog.objects.create(job=job2, annotator=f.ann2, counted_at=now - timedelta(days=2), object_count=6)
        ObjectCountLog.objects.create(job=job2, annotator=f.ann2, counted_at=now, object_count=10)

    def _get(self, days, user=None):
        return self.f.client(user or self.f.pm).get(self.f.url(f"dashboard/leaderboard/?days={days}"))

    def test_today_ranks_by_objects(self):
        r = self._get(1)
        self.assertEqual(r.status_code, 200)
        rows = [(x["rank"], x["user"]["id"], x["objects"]) for x in r.data["rows"]]
        self.assertEqual(rows, [(1, self.f.ann1.id, 10), (2, self.f.ann2.id, 4), (3, self.ann3.id, 0)])
        self.assertEqual(r.data["target"], self.f.project.kpi_annotation_target)

    def test_three_days_include_older_work_and_share_rank(self):
        r = self._get(3)
        top = [(x["rank"], x["objects"]) for x in r.data["rows"][:2]]
        self.assertEqual(top, [(1, 10), (1, 10)])  # ann1 = 10, ann2 = 6 + 4 → cùng hạng 1
        self.assertEqual(r.data["rows"][2]["rank"], 3)
        self.assertEqual(r.data["target"], self.f.project.kpi_annotation_target * 3)

    def test_unknown_period_falls_back_to_today(self):
        self.assertEqual(self._get(5).data["days"], 1)

    def test_annotator_cannot_view(self):
        self.assertEqual(self._get(1, user=self.f.ann1).status_code, 403)

    def test_team_sums_member_objects_against_team_kpi(self):
        from teams.models import Team, TeamMember

        team = Team.objects.create(project=self.f.project, name="Alpha")
        TeamMember.objects.create(team=team, user=self.f.ann1)
        TeamMember.objects.create(team=team, user=self.f.ann2)
        r = self.f.client(self.f.pm).get(self.f.url("dashboard/leaderboard/?days=1&role=team"))
        row = r.data["rows"][0]
        self.assertEqual((row["team"]["name"], row["value"]), ("Alpha", 14))  # 10 + 4 hôm nay
        self.assertEqual(row["target"], self.f.project.kpi_annotation_target * 2)  # 2 Anno trong team


class RoleLeaderboardTests(TestCase):
    """Bảng xếp hạng QC1 (lượt kiểm, trả về) và QC2 (lượt chấm, % đạt)."""

    def setUp(self):
        from accounts.testing import ProjectFixture

        self.f = ProjectFixture()

    def _get(self, role):
        return self.f.client(self.f.pm).get(self.f.url(f"dashboard/leaderboard/?days=1&role={role}")).data

    def test_qc1_counts_decisions_and_returns(self):
        from jobs.models import JobStatus
        from projects.models import ActivityLog

        f = self.f
        for after in (JobStatus.PENDING_QC2, JobStatus.REWORK):
            job = f.job(status=after)
            ActivityLog.record(
                project=f.project,
                actor=None,
                action="job.status",
                target=job,
                job=job,
                before={"status": JobStatus.QC1_REVIEWING},
                after={"status": after, "by": f.qc1.id},
            )
        data = self._get("qc1")
        row = next(r for r in data["rows"] if r["user"]["id"] == f.qc1.id)
        self.assertEqual((row["rank"], row["value"], row["returned"], row["return_rate"]), (1, 2, 1, 50.0))
        self.assertEqual(data["target"], f.project.kpi_qc1_target)

    def test_qc2_counts_reviewed_samples_and_pass_rate(self):
        from django.utils import timezone

        from quality.models import Audit, AuditSample

        f = self.f
        audit = Audit.objects.create(
            project=f.project,
            batch=f.batch,
            scope=Audit.Scope.JOB,
            method="random",
            sampling_rate=50,
            seed=0,
            eligible_count=0,
            auditor=f.qc2,
            created_by=f.pm,
        )
        for result in (AuditSample.Result.PASS, AuditSample.Result.REJECT):
            AuditSample.objects.create(
                audit=audit, job=f.job(), result=result, reviewed_by=f.qc2, reviewed_at=timezone.now()
            )
        row = next(r for r in self._get("qc2")["rows"] if r["user"]["id"] == f.qc2.id)
        self.assertEqual((row["value"], row["pass_rate"]), (2, 50.0))


class DashboardGroupedTests(TestCase):
    """Luồng Job (quá hạn, bàn giao), FPY toàn bộ job và biểu đồ theo Ngày / Tuần / Tháng."""

    def setUp(self):
        from accounts.testing import ProjectFixture

        self.f = ProjectFixture()

    def test_pipeline_overdue_and_handover(self):
        from datetime import timedelta

        from django.utils import timezone

        from jobs.models import Job, JobStatus
        from jobs.pipeline import pipeline_counts

        f = self.f
        f.job(status=JobStatus.PENDING_ANNOTATION, deadline=timezone.now() - timedelta(days=1))
        f.job(status=JobStatus.PENDING_ANNOTATION)
        f.job(status=JobStatus.APPROVED)
        f.job(status=JobStatus.DELIVERED)
        counts = pipeline_counts(Job.objects.filter(project=f.project))
        self.assertEqual((counts["anno"]["total"], counts["anno"]["overdue"]), (2, 1))  # quá hạn không cộng vào tổng
        self.assertEqual(counts["handover"], {"waiting": 1, "delivered": 1})

    def test_grouped_output_by_week_and_month(self):
        from django.utils import timezone

        from jobs.models import ObjectCountLog

        f = self.f
        ObjectCountLog.objects.create(job=f.job(), annotator=f.ann1, counted_at=timezone.now(), object_count=12)
        client = f.client(f.pm)
        for group, count in (("day", 7), ("week", 8), ("month", 6)):
            data = client.get(f.url(f"dashboard/analysis/?metric=output&group={group}")).data
            self.assertEqual(len(data["rows"]), count, group)
            self.assertEqual(data["rows"][-1]["value"], 12, group)  # kỳ cuối = kỳ hiện tại
            self.assertEqual(data["total"], 12, group)

    def test_dashboard_has_overall_job_fpy(self):
        data = self.f.client(self.f.pm).get(self.f.url("dashboard/")).data
        self.assertIn("value", data["fpy"])


def _pos_3d(*, track_id=None, shape_id=None):
    pos = [0.0] * 16
    if track_id is not None:
        pos[10] = float(track_id + 1)
    if shape_id is not None:
        pos[11] = float(shape_id + 1)
    return pos


class ThreeLevelFpyTests(TestCase):
    """Kiểm thử đủ 3 cấp FPY + Edge Deviance: per track_id, per job (CL14 micro-avg), per batch/job (CL01)."""

    def test_extract_active_frame_spans_respects_outside_deleted_and_step(self):
        from cvat_integration.fpy_snapshot import extract_active_frame_spans

        annotations = {
            "tracks": [
                {
                    "id": 10,
                    "shapes": [
                        {"frame": 0, "outside": False},
                        {"frame": 10, "outside": True},
                        {"frame": 20, "outside": False},
                    ],
                },
                {
                    "id": 11,
                    "shapes": [{"frame": 0, "outside": True}],  # 0 active frames → excluded from T_r0
                },
            ],
            "shapes": [
                {"id": 10, "frame": 5, "outside": False},  # same numeric id as track 10
                {"id": 12, "frame": 4, "outside": False},  # deleted frame → excluded
            ],
        }
        meta = {
            "start_frame": 0,
            "stop_frame": 29,
            "frame_filter": "step=1",
            "deleted_frames": [4],
        }
        res = extract_active_frame_spans(annotations, meta, start_frame=0, stop_frame=29)
        self.assertEqual(res["tracks"], {"10": [[0, 3], [5, 9], [20, 29]]})
        self.assertEqual(res["shapes"], {"10": [5]})

    def test_per_track_id_and_job_level_fpy_with_frames_span_missing_and_unmapped(self):
        from accounts.testing import ProjectFixture
        from analytics.fpy import evaluate_job_fpy
        from jobs.models import FirstQc1Result

        f = ProjectFixture()
        job = f.job(
            first_qc1_result=FirstQc1Result.REJECT,
            first_qc1_fpy_snapshot={
                "version": 1,
                "result": "reject",
                "tracks": {
                    "1": [
                        [0, 29]
                    ],  # 30f: edge [5..12] (8f) + fail [10..15] (6f) → 6f fail, 5f edge, 19f pass → Fail track
                    "2": [[0, 29]],  # 30f: edge [0..2] (3f) → 3f edge, 27f pass → Edge track
                    "3": [[0, 29]],  # 30f: clean → Pass track
                },
                "shapes": {
                    "1": [10],  # shape id=1 (distinct from track id=1) → clean Pass
                },
                "issues": [
                    {
                        "cvat_issue_id": 1,
                        "track_id": 1,
                        "shape_id": None,
                        "frame": 5,
                        "frame_start": 5,
                        "frame_end": 12,
                        "verdict": "edge",
                        "is_missing_object": False,
                        "unmapped": False,
                    },
                    {
                        "cvat_issue_id": 2,
                        "track_id": 1,
                        "shape_id": None,
                        "frame": 10,
                        "frame_start": 10,
                        "frame_end": 15,
                        "verdict": "fail",
                        "is_missing_object": False,
                        "unmapped": False,
                    },
                    {
                        "cvat_issue_id": 3,
                        "track_id": 2,
                        "shape_id": None,
                        "frame": 0,
                        "frame_start": 0,
                        "frame_end": 2,
                        "verdict": "edge",
                        "is_missing_object": False,
                        "unmapped": False,
                    },
                    {
                        "cvat_issue_id": 4,
                        "track_id": None,
                        "shape_id": None,
                        "frame": 7,
                        "frame_start": None,
                        "frame_end": None,
                        "verdict": "fail",
                        "is_missing_object": True,
                        "unmapped": False,
                    },
                    {
                        "cvat_issue_id": 5,
                        "track_id": None,
                        "shape_id": None,
                        "frame": 8,
                        "frame_start": None,
                        "frame_end": None,
                        "verdict": "fail",
                        "is_missing_object": False,
                        "unmapped": True,
                    },
                ],
                "counts": {"unlinked_owner": 1},
            },
        )
        ev = evaluate_job_fpy(job)
        self.assertTrue(ev["measured"])
        # T_r0 = 4 (3 tracks + 1 shape), T_missing = 1 → denom = 5
        # Pass = 2 (track 3 + shape 1), Edge = 1 (track 2), Fail = 1 (track 1) + 1 missing = 2
        self.assertEqual(ev["total_tracks"], 4)
        self.assertEqual(ev["missing_tracks"], 1)
        self.assertEqual(ev["denominator"], 5)
        self.assertEqual(ev["passed_tracks"], 2)
        self.assertEqual(ev["edge_tracks"], 1)
        self.assertEqual(ev["fail_tracks"], 1)
        self.assertEqual(ev["fpy"], 40.0)
        self.assertEqual(ev["edge_deviance"], 20.0)
        self.assertEqual(ev["fail_rate"], 40.0)
        self.assertEqual(ev["pass_plus_edge"], 60.0)
        self.assertEqual(ev["unmapped_issues"], 1)
        self.assertEqual(ev["unlinked_owner_issues"], 1)

        by_key = {(r["kind"], r["object_id"]): r for r in ev["tracks"]}
        t1 = by_key[("track", 1)]
        self.assertEqual(
            (t1["status"], t1["active_frames"], t1["pass_frames"], t1["edge_frames"], t1["fail_frames"]),
            ("fail", 30, 19, 5, 6),
        )
        self.assertEqual((t1["fpy"], t1["edge_deviance"], t1["fail_rate"]), (63.3, 16.7, 20.0))

        t2 = by_key[("track", 2)]
        self.assertEqual((t2["status"], t2["pass_frames"], t2["edge_frames"], t2["fail_frames"]), ("edge", 27, 3, 0))
        self.assertEqual((t2["fpy"], t2["edge_deviance"]), (90.0, 10.0))

        s1 = by_key[("shape", 1)]
        self.assertEqual((s1["status"], s1["fpy"]), ("pass", 100.0))

    def test_aggregate_micro_average_and_cl01_edge_deviance_and_qc2_isolation(self):
        from django.utils import timezone

        from accounts.testing import ProjectFixture
        from analytics.fpy import aggregate_fpy
        from jobs.models import FirstQc1Result, JobStatus

        f = ProjectFixture()
        now = timezone.now()
        # Job 1: Pass QC1 first try (2 tracks clean), later QC2 rejected → MUST still be CL01 Pass!
        j1 = f.job(
            status=JobStatus.REWORK,
            rework_round=1,
            first_qc1_result=FirstQc1Result.PASS,
            first_qc1_decided_at=now,
            first_qc1_fpy_snapshot={
                "version": 1,
                "result": "pass",
                "tracks": {"1": [[0, 29]], "2": [[0, 29]]},
                "shapes": {},
                "issues": [],
                "counts": {},
            },
        )
        # Job 2: Edge-only reject (4 tracks: 2 pass, 2 edge)
        j2 = f.job(
            status=JobStatus.REWORK,
            rework_round=1,
            first_qc1_result=FirstQc1Result.REJECT,
            first_qc1_decided_at=now,
            first_qc1_fpy_snapshot={
                "version": 1,
                "result": "reject",
                "tracks": {str(i): [[0, 29]] for i in range(1, 5)},
                "shapes": {},
                "issues": [
                    {
                        "cvat_issue_id": 10,
                        "track_id": 1,
                        "shape_id": None,
                        "frame": 0,
                        "frame_start": None,
                        "frame_end": None,
                        "verdict": "edge",
                        "is_missing_object": False,
                        "unmapped": False,
                    },
                    {
                        "cvat_issue_id": 11,
                        "track_id": 2,
                        "shape_id": None,
                        "frame": 1,
                        "frame_start": None,
                        "frame_end": None,
                        "verdict": "edge",
                        "is_missing_object": False,
                        "unmapped": False,
                    },
                ],
                "counts": {},
            },
        )
        # Job 3: Large job rejected with Fail (14 tracks: 12 pass, 1 edge, 1 fail)
        j3 = f.job(
            status=JobStatus.REWORK,
            rework_round=1,
            first_qc1_result=FirstQc1Result.REJECT,
            first_qc1_decided_at=now,
            first_qc1_fpy_snapshot={
                "version": 1,
                "result": "reject",
                "tracks": {str(i): [[0, 29]] for i in range(1, 15)},
                "shapes": {},
                "issues": [
                    {
                        "cvat_issue_id": 20,
                        "track_id": 1,
                        "shape_id": None,
                        "frame": 2,
                        "frame_start": None,
                        "frame_end": None,
                        "verdict": "fail",
                        "is_missing_object": False,
                        "unmapped": False,
                    },
                    {
                        "cvat_issue_id": 21,
                        "track_id": 2,
                        "shape_id": None,
                        "frame": 3,
                        "frame_start": None,
                        "frame_end": None,
                        "verdict": "edge",
                        "is_missing_object": False,
                        "unmapped": False,
                    },
                ],
                "counts": {},
            },
        )

        agg = aggregate_fpy(f.project, [j1, j2, j3], include_breakdowns=True)
        # CL01: 1 pass (j1), 1 edge-only (j2), 1 fail (j3) / 3 jobs
        jf = agg["job_fpy"]
        self.assertEqual((jf["passed"], jf["edge_only"], jf["failed"], jf["total"]), (1, 1, 1, 3))
        self.assertEqual((jf["value"], jf["edge_deviance"], jf["fail_rate"]), (33.3, 33.3, 33.3))

        # CL14 micro-avg: pass = 2 + 2 + 12 = 16; edge = 0 + 2 + 1 = 3; fail = 0 + 0 + 1 = 1; denom = 20
        tf = agg["track_fpy"]
        self.assertEqual((tf["passed_tracks"], tf["edge_tracks"], tf["fail_tracks"], tf["denominator"]), (16, 3, 1, 20))
        self.assertEqual(
            (tf["value"], tf["edge_deviance"], tf["fail_rate"], tf["pass_plus_edge"]), (80.0, 15.0, 5.0, 95.0)
        )
        self.assertEqual(len(agg["by_batch"]), 1)
        self.assertEqual(len(agg["by_dataset"]), 1)

    def test_apply_cvat_job_captures_immutable_round0_snapshot_and_filters_auto_qc(self):
        from unittest import mock

        from accounts.testing import ProjectFixture
        from cvat_integration.models import CvatAccount
        from cvat_integration.workflow import apply_cvat_job
        from jobs.models import FirstQc1Result, JobStatus
        from projects.models import ActivityLog

        f = ProjectFixture()
        CvatAccount.objects.create(user=f.ann1, cvat_user_id=101, cvat_username="ann1")
        CvatAccount.objects.create(user=f.qc1, cvat_user_id=102, cvat_username="qc1")
        job = f.job(
            cvat_job_id=501,
            frame_count=30,
            cvat_start_frame=0,
            annotator=f.ann1,
            status=JobStatus.QC1_REVIEWING,
        )

        client = mock.Mock()
        client.get_job_annotations.return_value = {
            "tracks": [
                {"id": 7, "shapes": [{"frame": 0, "outside": False}]},
                {"id": 8, "shapes": [{"frame": 0, "outside": False}]},
            ],
            "shapes": [],
        }
        client.get_job_meta.return_value = {"start_frame": 0, "stop_frame": 29, "deleted_frames": []}
        client.list_job_issues.return_value = [
            {"id": 1, "frame": 2, "position": _pos_3d(track_id=7), "owner": {"id": 102, "username": "qc1"}},
            {"id": 2, "frame": 3, "position": _pos_3d(track_id=8), "owner": {"id": 999, "username": "auto_qc_bot"}},
            {"id": 3, "frame": 4, "position": _pos_3d(track_id=8), "owner": {"id": 101, "username": "ann1"}},
        ]
        client.list_issue_comments.side_effect = lambda iid: {
            1: [
                {
                    "id": 10,
                    "created_date": "2026-12-01T00:00:00Z",
                    "message": "[E3][minor][PARAMS:verdict=edge][FRAMES:2-4] Rìa FOV",
                }
            ],
            2: [{"id": 11, "created_date": "2026-12-01T00:00:00Z", "message": "[AUTO-QC] Cảnh báo bot"}],
            3: [{"id": 12, "created_date": "2026-12-01T00:00:00Z", "message": "Anno tự ghi chú"}],
        }[iid]

        apply_cvat_job(
            job,
            {"stage": "validation", "state": "rejected", "start_frame": 0, "frame_count": 30, "assignee": {"id": 102}},
            actor=f.qc1,
            client=client,
        )
        job.save()

        self.assertEqual(job.first_qc1_result, FirstQc1Result.REJECT)
        self.assertEqual(job.rework_round, 1)
        snap = job.first_qc1_fpy_snapshot
        self.assertIsNotNone(snap)
        self.assertEqual(len(snap["issues"]), 1)
        self.assertEqual(snap["issues"][0]["track_id"], 7)
        self.assertEqual(snap["issues"][0]["verdict"], "edge")
        self.assertEqual((snap["issues"][0]["frame_start"], snap["issues"][0]["frame_end"]), (2, 4))
        self.assertEqual(snap["counts"]["skipped_auto_qc"], 1)
        self.assertEqual(snap["counts"]["skipped_annotator"], 1)
        self.assertTrue(
            ActivityLog.objects.filter(project=f.project, job=job, action="job.first_qc1_snapshot").exists()
        )

        # Kiểm tra API trả đủ 3 cấp + cô lập 404
        pm_client = f.client(f.pm)
        ov = pm_client.get(f"/api/projects/{f.project.id}/quality/overview/?days=7")
        self.assertEqual(ov.status_code, 200)
        self.assertEqual(ov.data["summary"]["job_fpy"]["edge_deviance"], 100.0)
        self.assertEqual(ov.data["summary"]["track_fpy"]["value"], 50.0)
        self.assertEqual(ov.data["summary"]["track_fpy"]["edge_deviance"], 50.0)
        self.assertEqual(len(ov.data["fpy_by_batch"]), 1)

        detail = pm_client.get(f"/api/projects/{f.project.id}/jobs/{job.id}/")
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.data["fpy"]["fpy"], 50.0)
        self.assertEqual(detail.data["fpy"]["edge_deviance"], 50.0)
        t7 = next(t for t in detail.data["fpy"]["tracks"] if t["track_id"] == 7)
        self.assertEqual((t7["pass_frames"], t7["edge_frames"], t7["fpy"], t7["edge_deviance"]), (27, 3, 90.0, 10.0))

        # Outsider bị cô lập 404
        from accounts.models import User

        outsider_user = User.objects.create_user(username="fpy_outsider", password="pw")
        outsider = f.client(outsider_user)
        self.assertEqual(outsider.get(f"/api/projects/{f.project.id}/quality/overview/").status_code, 404)

    def test_leaderboard_first_pass_matches_aggregate_fpy_for_legacy_jobs(self):
        from django.utils import timezone

        from accounts.testing import ProjectFixture
        from jobs.models import FirstQc1Result, JobStatus

        f = ProjectFixture()
        now = timezone.now()
        # Explicit reject + legacy/fallback pass (first_qc1_result="" nhưng đang PENDING_QC2 ở rework_round=0)
        f.job(
            annotator=f.ann1,
            status=JobStatus.REWORK,
            rework_round=1,
            first_qc1_result=FirstQc1Result.REJECT,
            first_qc1_decided_at=now,
        )
        f.job(
            annotator=f.ann1,
            status=JobStatus.PENDING_QC2,
            rework_round=0,
            first_qc1_result="",
            status_changed_at=now,
        )
        res = f.client(f.pm).get(f.url("dashboard/leaderboard/?days=7&role=anno"))
        self.assertEqual(res.status_code, 200)
        row = next(r for r in res.data["rows"] if r["user"]["id"] == f.ann1.id)
        self.assertEqual(row["first_pass"], 50.0)

    def test_apply_cvat_job_captures_snapshot_when_skipping_pending_qc1_poll(self):
        from unittest import mock

        from accounts.testing import ProjectFixture
        from cvat_integration.models import CvatAccount
        from cvat_integration.workflow import apply_cvat_job
        from jobs.models import FirstQc1Result, JobStatus

        f = ProjectFixture()
        CvatAccount.objects.create(user=f.ann1, cvat_user_id=201, cvat_username="ann1_skip")
        CvatAccount.objects.create(user=f.qc1, cvat_user_id=202, cvat_username="qc1_skip")

        # 1) pending_annotation -> validation/completed trực tiếp (nhảy qua poll pending_qc1)
        pass_job = f.job(
            cvat_job_id=601,
            frame_count=10,
            cvat_start_frame=0,
            annotator=f.ann1,
            status=JobStatus.PENDING_ANNOTATION,
        )
        client = mock.Mock()
        client.get_job_annotations.return_value = {
            "tracks": [{"id": 1, "shapes": [{"frame": 0, "outside": False}]}],
            "shapes": [],
        }
        client.get_job_meta.return_value = {"start_frame": 0, "stop_frame": 9, "deleted_frames": []}
        apply_cvat_job(
            pass_job,
            {"stage": "validation", "state": "completed", "start_frame": 0, "frame_count": 10},
            actor=f.qc1,
            client=client,
        )
        pass_job.save()
        self.assertEqual(pass_job.status, JobStatus.PENDING_QC2)
        self.assertEqual(pass_job.first_qc1_result, FirstQc1Result.PASS)
        self.assertIsNotNone(pass_job.first_qc1_fpy_snapshot)
        self.assertEqual(pass_job.first_qc1_fpy_snapshot["tracks"], {"1": [[0, 9]]})

        # 2) annotating -> validation/rejected trực tiếp vẫn chụp snapshot & issue QC1
        reject_job = f.job(
            cvat_job_id=602,
            frame_count=10,
            cvat_start_frame=0,
            annotator=f.ann1,
            status=JobStatus.ANNOTATING,
        )
        client.list_job_issues.return_value = [
            {"id": 99, "frame": 1, "position": _pos_3d(track_id=1), "owner": {"id": 202, "username": "qc1_skip"}},
        ]
        client.list_issue_comments.return_value = [
            {"id": 1, "created_date": "2026-12-02T00:00:00Z", "message": "[GEO-HDG][major] Lệch hướng"}
        ]
        apply_cvat_job(
            reject_job,
            {"stage": "validation", "state": "rejected", "start_frame": 0, "frame_count": 10},
            actor=f.qc1,
            client=client,
        )
        reject_job.save()
        self.assertEqual(reject_job.status, JobStatus.REWORK)
        self.assertEqual(reject_job.first_qc1_result, FirstQc1Result.REJECT)
        self.assertIsNotNone(reject_job.first_qc1_fpy_snapshot)
        self.assertEqual(len(reject_job.first_qc1_fpy_snapshot["issues"]), 1)

    def test_pass_snapshot_batches_job_comments_skips_resolved_and_captures_open_edge_issues(self):
        from unittest import mock

        from accounts.testing import ProjectFixture
        from analytics.fpy import aggregate_fpy, evaluate_job_fpy
        from cvat_integration.models import CvatAccount
        from cvat_integration.workflow import apply_cvat_job
        from jobs.models import FirstQc1Result, JobStatus

        f = ProjectFixture()
        CvatAccount.objects.create(user=f.ann1, cvat_user_id=301, cvat_username="ann_pass_edge")
        CvatAccount.objects.create(user=f.qc1, cvat_user_id=302, cvat_username="qc1_pass_edge")

        job = f.job(
            cvat_job_id=777,
            frame_count=10,
            cvat_start_frame=0,
            annotator=f.ann1,
            status=JobStatus.QC1_REVIEWING,
        )
        client = mock.Mock()
        client.get_job_annotations.return_value = {
            "tracks": [
                {"id": 10, "shapes": [{"frame": 0, "outside": False}]},
                {"id": 11, "shapes": [{"frame": 0, "outside": False}]},
            ],
            "shapes": [],
        }
        client.get_job_meta.return_value = {"start_frame": 0, "stop_frame": 9, "deleted_frames": []}
        client.list_job_issues.return_value = [
            {
                "id": 51,
                "frame": 2,
                "position": _pos_3d(track_id=10),
                "owner": {"id": 302, "username": "qc1_pass_edge"},
                "resolved": False,
            },
            {
                "id": 52,
                "frame": 4,
                "position": _pos_3d(track_id=11),
                "owner": {"id": 302, "username": "qc1_pass_edge"},
                "resolved": True,
            },
        ]
        client.list_job_comments.return_value = [
            {
                "id": 501,
                "issue": 51,
                "created_date": "2026-12-03T00:00:00Z",
                "message": "[BND-DRIFT][major][PARAMS:verdict=edge] Lệch biên nhẹ [FRAMES:2-3]",
            },
            {
                "id": 502,
                "issue": 52,
                "created_date": "2026-12-03T00:01:00Z",
                "message": "[CLS-WRG][major] Đã đóng trước khi pass",
            },
        ]

        apply_cvat_job(
            job,
            {"stage": "validation", "state": "completed", "start_frame": 0, "frame_count": 10},
            actor=f.qc1,
            client=client,
        )
        job.save()

        # Single batched list_job_comments call used; N+1 list_issue_comments never called
        client.list_job_comments.assert_called_once_with(777)
        client.list_issue_comments.assert_not_called()

        snap = job.first_qc1_fpy_snapshot
        self.assertEqual(job.first_qc1_result, FirstQc1Result.PASS)
        self.assertIsNotNone(snap)
        self.assertEqual(snap["counts"]["skipped_resolved"], 1)
        self.assertEqual(len(snap["issues"]), 1)
        self.assertEqual(snap["issues"][0]["defect_code"], "BND-DRIFT")
        self.assertEqual(snap["issues"][0]["primary_category"], "E3")
        self.assertEqual(snap["issues"][0]["severity"], "major")
        self.assertEqual(snap["issues"][0]["verdict"], "edge")

        ev = evaluate_job_fpy(job)
        self.assertEqual((ev["fpy"], ev["edge_deviance"], ev["passed_tracks"], ev["edge_tracks"]), (50.0, 50.0, 1, 1))
        agg = aggregate_fpy(f.project, [job])
        self.assertEqual(agg["job_fpy"]["value"], 100.0)
        self.assertEqual(agg["track_fpy"]["edge_deviance"], 50.0)


class CvatIssueMetricsFallbackTests(TestCase):
    """severity_counts & error_counts: giữ ReviewError làm chuẩn, bổ sung CvatIssue QC hợp lệ không đếm trùng."""

    def test_fallback_counts_cvat_issues_without_double_counting_review_errors(self):
        from datetime import timedelta

        from django.utils import timezone

        from accounts.models import Role, RoleAssignment
        from accounts.testing import ProjectFixture
        from analytics.metrics import error_counts, severity_counts
        from jobs.models import CvatIssue, Job, JobStatus
        from quality.models import ErrorCategory, ReviewError, ReviewStage, Severity

        f = ProjectFixture()
        now = timezone.now()
        start = now - timedelta(days=1)

        cat = ErrorCategory.objects.create(project=f.project, name="Custom Cat", severity=Severity.MAJOR)
        # Job A: có cả ReviewError lẫn CvatIssue → CHỈ đếm ReviewError (không đếm trùng CvatIssue)
        job_a = f.job(annotator=f.ann1, status=JobStatus.REWORK)
        ReviewError.objects.create(
            job=job_a,
            stage=ReviewStage.QC1,
            rework_round=0,
            category=cat,
            severity=Severity.MAJOR,
            description="Trả về qua VanoHub",
            reported_by=f.qc1,
        )
        CvatIssue.objects.create(
            job=job_a,
            cvat_issue_id=9001,
            frame=0,
            owner=f.qc1,
            annotator=f.ann1,
            message="[DIM-SIZE][critical] Không được đếm trùng",
            defect_code="DIM-SIZE",
            primary_category="E3",
            severity="critical",
            created_at=now,
        )

        # Job B: không có ReviewError (chấm thuần CVAT) → đếm CvatIssue QC hợp lệ, bỏ Auto-QC / Anno / unlinked
        job_b = f.job(annotator=f.ann1, status=JobStatus.REWORK)
        # Dual-role annotator+qc1 tự ghi issue trên job mình annotate → PHẢI bị loại (four-eyes)
        RoleAssignment.objects.get_or_create(user=f.ann1, role=Role.QC1, project=f.project)

        CvatIssue.objects.create(
            job=job_b,
            cvat_issue_id=9002,
            frame=1,
            owner=f.qc1,
            annotator=f.ann1,
            message="[DIM-SIZE][critical] Quá to",
            defect_code="DIM-SIZE",
            primary_category="E3",
            severity="critical",
            created_at=now,
        )
        CvatIssue.objects.create(
            job=job_b,
            cvat_issue_id=9003,
            frame=2,
            owner=f.qc2,
            annotator=f.ann1,
            message="Viết tay thường",
            defect_code="",
            primary_category="",
            severity="minor",
            created_at=now,
        )
        # Các issue PHẢI bị lọc bỏ:
        CvatIssue.objects.create(
            job=job_b,
            cvat_issue_id=9004,
            frame=3,
            owner=f.qc1,
            annotator=f.ann1,
            message="[AUTO-QC] Bot",
            defect_code="EXI-FP",
            primary_category="E4",
            severity="major",
            is_auto_qc=True,
            created_at=now,
        )
        CvatIssue.objects.create(
            job=job_b,
            cvat_issue_id=9005,
            frame=4,
            owner=f.ann1,
            annotator=f.ann1,
            message="[GEO-HDG][major] Anno tự ghi",
            defect_code="GEO-HDG",
            primary_category="E3",
            severity="major",
            created_at=now,
        )
        CvatIssue.objects.create(
            job=job_b,
            cvat_issue_id=9006,
            frame=5,
            owner=None,
            annotator=f.ann1,
            message="[EXI-MISS][major] Unlinked",
            defect_code="EXI-MISS",
            primary_category="E1",
            severity="major",
            created_at=now,
        )

        # Job C: annotator=None (NULL-safe check) + issue của PM (PM bao hàm QC2)
        job_c = f.job(annotator=None, status=JobStatus.PENDING_QC2)
        CvatIssue.objects.create(
            job=job_c,
            cvat_issue_id=9007,
            frame=0,
            owner=f.pm,
            annotator=None,
            message="[EXI-MISS][major] Thiếu xe",
            defect_code="EXI-MISS",
            primary_category="E1",
            severity="major",
            created_at=now,
        )

        jobs = Job.objects.filter(project=f.project)
        # Expected:
        # - job_a: 1 major (ReviewError "Custom Cat", qc1); critical CvatIssue #9001 skipped (no double count!)
        # - job_b: 1 critical (E3, qc1) + 1 minor (Ghi chú CVAT khác, qc2); #9004/#9005/#9006 excluded
        # - job_c: 1 major (E1, qc2 via PM)
        sev = severity_counts(f.project, jobs, start)
        self.assertEqual(sev, {"critical": 1, "major": 2, "minor": 1})

        err_rows = {r["category"]: r for r in error_counts(f.project, jobs, start)}
        self.assertEqual(err_rows["Custom Cat"], {"category": "Custom Cat", "qc1": 1, "qc2": 0, "total": 1})
        self.assertEqual(
            err_rows["E3 · Sai hình học 3D"], {"category": "E3 · Sai hình học 3D", "qc1": 1, "qc2": 0, "total": 1}
        )
        self.assertEqual(
            err_rows["E1 · Thiếu đối tượng"], {"category": "E1 · Thiếu đối tượng", "qc1": 0, "qc2": 1, "total": 1}
        )
        self.assertEqual(
            err_rows["Ghi chú CVAT khác"], {"category": "Ghi chú CVAT khác", "qc1": 0, "qc2": 1, "total": 1}
        )

        # Kiểm chứng qua REST API QualityOverviewView & DashboardAnalysisView
        pm_client = f.client(f.pm)
        ov = pm_client.get(f.url("quality/overview/?days=7"))
        self.assertEqual(ov.status_code, 200)
        self.assertEqual(ov.data["severity"], {"critical": 1, "major": 2, "minor": 1})

        ana = pm_client.get(f.url("dashboard/analysis/?metric=errors&days=7"))
        self.assertEqual(ana.status_code, 200)
        self.assertEqual(ana.data["total"], 4)

    def test_fpy_snapshot_strict_cvat_error_aborts_cleanly_and_cls_unk_does_not_fail_track(self):
        from unittest import mock

        from accounts.testing import ProjectFixture
        from analytics.fpy import evaluate_job_fpy
        from cvat_integration.client import CvatError
        from cvat_integration.models import CvatAccount
        from cvat_integration.workflow import apply_cvat_job
        from jobs.models import FirstQc1Result, JobStatus

        f = ProjectFixture()
        CvatAccount.objects.create(user=f.qc1, cvat_user_id=202, cvat_username="qc1")
        job = f.job(
            cvat_job_id=601, frame_count=10, cvat_start_frame=0, annotator=f.ann1, status=JobStatus.QC1_REVIEWING
        )

        # 1. Transient CvatError on `list_job_issues` during sync MUST NOT stamp `first_qc1_result` with fake empty issues
        flaky_client = mock.Mock()
        flaky_client.get_job_annotations.return_value = {
            "tracks": [{"id": 10, "shapes": [{"frame": 0, "outside": False}]}],
            "shapes": [],
        }
        flaky_client.get_job_meta.return_value = {"start_frame": 0, "stop_frame": 9}
        flaky_client.list_job_issues.side_effect = CvatError("CVAT timeout")

        changed = apply_cvat_job(
            job,
            {"stage": "validation", "state": "rejected", "start_frame": 0, "frame_count": 10},
            actor=f.qc1,
            client=flaky_client,
        )
        self.assertFalse(changed)
        self.assertEqual(job.first_qc1_result, "")
        self.assertIsNone(job.first_qc1_fpy_snapshot)
        self.assertEqual(job.status, JobStatus.QC1_REVIEWING)

        # 2. Once CVAT recovers, CLS-UNK clarification does NOT count as `fail_tracks` (D2-A)
        ok_client = mock.Mock()
        ok_client.get_job_annotations.return_value = {
            "tracks": [
                {"id": 10, "shapes": [{"frame": 0, "outside": False}]},
                {"id": 11, "shapes": [{"frame": 0, "outside": False}]},
            ],
            "shapes": [],
        }
        ok_client.get_job_meta.return_value = {"start_frame": 0, "stop_frame": 9}
        ok_client.list_job_issues.return_value = [
            {"id": 501, "frame": 2, "position": _pos_3d(track_id=10), "owner": {"id": 202, "username": "qc1"}},
            {"id": 502, "frame": 3, "position": _pos_3d(track_id=11), "owner": {"id": 202, "username": "qc1"}},
        ]
        ok_client.list_job_comments.return_value = [
            {
                "id": 1,
                "issue": 501,
                "created_date": "2026-12-01T00:00:00Z",
                "message": "[CLS-UNK][major] Hỏi làm rõ nhãn",
            },
            {
                "id": 2,
                "issue": 502,
                "created_date": "2026-12-01T00:00:01Z",
                "message": "[BND-DRIFT][major] Lệch biên [PARAMS:verdict=edge]",
            },
        ]

        changed_ok = apply_cvat_job(
            job,
            {"stage": "validation", "state": "rejected", "start_frame": 0, "frame_count": 10},
            actor=f.qc1,
            client=ok_client,
        )
        self.assertTrue(changed_ok)
        job.save()
        self.assertEqual(job.first_qc1_result, FirstQc1Result.REJECT)
        fpy_data = evaluate_job_fpy(job)
        self.assertEqual(fpy_data["clarification_issues"], 1)
        self.assertEqual(fpy_data["fail_tracks"], 0)
        self.assertEqual(fpy_data["edge_tracks"], 1)
        self.assertEqual(fpy_data["passed_tracks"], 1)
