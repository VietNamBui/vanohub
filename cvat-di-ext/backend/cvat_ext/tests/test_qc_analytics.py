# SPDX-License-Identifier: MIT
# pyright: reportMissingImports=false, reportMissingModuleSource=false

from __future__ import annotations

import json
import logging
import os
import tempfile
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest import mock

from django.conf import settings as dj_settings

if not dj_settings.configured:
    dj_settings.configure(
        SECRET_KEY="test-secret-key-for-qc-analytics",
        ISSUE_GATE_ENABLED=True,
        REST_FRAMEWORK={},
        INSTALLED_APPS=["django.contrib.auth", "django.contrib.contenttypes"],
        CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}},
    )

from cvat_ext import qc_analytics, qc_event_log


class _FakeClickHouse:
    def __init__(self, results=None, existing=None):
        self.results = list(results or [])
        self.existing = existing or []
        self.queries: list[tuple[str, dict]] = []
        self.inserted: list[tuple[str, list, list]] = []

    def query(self, sql, parameters=None):
        self.queries.append((sql, dict(parameters or {})))
        if "SELECT scope, timestamp FROM events" in sql:
            return SimpleNamespace(result_rows=self.existing)
        return SimpleNamespace(result_rows=self.results.pop(0))

    def insert(self, table, rows, column_names=None):
        self.inserted.append((table, rows, column_names))

    def close(self):
        pass


class BuildAnalyticsEventTests(unittest.TestCase):
    def test_maps_qc_entry_onto_clickhouse_columns(self):
        entry = {
            "timestamp_utc": "2026-11-13T02:29:01.969754+00:00",
            "event_type": "issue_created",
            "job_id": 15,
            "task_id": 14,
            "project_id": 2,
            "user_id": 95,
            "username": "l1",
            "actor_role": "l1_qc",
            "issue_id": 701,
            "defect_code": "GEO-POS",
            "severity": "major",
            "params": {"dwell_ms": 600},
            "track_id": None,
        }
        ev = qc_event_log.build_analytics_event(entry)
        self.assertEqual(ev["scope"], "qc:issue_created")
        self.assertEqual(ev["source"], "server")
        self.assertEqual((ev["job_id"], ev["task_id"], ev["project_id"]), (15, 14, 2))
        self.assertEqual((ev["user_id"], ev["user_name"]), (95, "l1"))
        self.assertEqual((ev["obj_name"], ev["obj_id"], ev["obj_val"]), ("GEO-POS", 701, "l1_qc"))
        self.assertEqual(ev["duration"], 600)
        self.assertAlmostEqual(
            float(ev["timestamp"]),
            datetime(2026, 11, 13, 2, 29, 1, 969754, tzinfo=timezone.utc).timestamp(),
            places=3,
        )
        self.assertEqual(json.loads(ev["payload"])["severity"], "major")

    def test_omits_null_columns(self):
        ev = qc_event_log.build_analytics_event({"event_type": "job_submitted", "job_id": 3})
        for col in ("task_id", "user_id", "obj_name", "obj_id", "obj_val", "duration"):
            self.assertNotIn(col, ev)


class ForwardingTests(unittest.TestCase):
    def _append(self, env):
        fake_vlogger = mock.MagicMock()
        fake_log_mod = SimpleNamespace(vlogger=fake_vlogger)
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(
            os.environ, {"CVAT_EXT_LOG_ROOT": tmp, **env}
        ), mock.patch.dict(
            "sys.modules",
            {
                "cvat": SimpleNamespace(),
                "cvat.apps": SimpleNamespace(),
                "cvat.apps.engine": SimpleNamespace(log=fake_log_mod),
                "cvat.apps.engine.log": fake_log_mod,
            },
        ):
            entry = qc_event_log.append_qc_event(
                7,
                "job_returned_for_rework",
                task_id=5,
                project_id=1,
                stage="annotation",
                user_id=9,
                username="dh",
                actor_role="dept_head",
            )
            stored = qc_event_log.read_qc_events(7)
        return entry, stored, fake_vlogger

    def test_append_writes_jsonl_and_forwards_to_vector(self):
        entry, stored, vlogger = self._append({})
        self.assertIsNotNone(entry)
        self.assertEqual(len(stored), 1)
        vlogger.info.assert_called_once()
        sent = json.loads(vlogger.info.call_args[0][0])
        self.assertEqual(sent["scope"], "qc:job_returned_for_rework")
        self.assertEqual((sent["job_id"], sent["task_id"], sent["obj_val"]), (7, 5, "dept_head"))

    def test_forwarding_can_be_disabled(self):
        entry, stored, vlogger = self._append({"CVAT_EXT_QC_ANALYTICS": "false"})
        self.assertIsNotNone(entry)
        self.assertEqual(len(stored), 1)
        vlogger.info.assert_not_called()

    def test_forwarding_failure_does_not_lose_the_jsonl_row(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(
            os.environ, {"CVAT_EXT_LOG_ROOT": tmp}
        ), mock.patch.object(
            qc_event_log, "build_analytics_event", side_effect=RuntimeError("boom")
        ):
            logging.disable(logging.CRITICAL)
            try:
                entry = qc_event_log.append_qc_event(8, "job_submitted", task_id=1, project_id=1, stage="annotation")
            finally:
                logging.disable(logging.NOTSET)
            self.assertIsNotNone(entry)
            self.assertEqual(len(qc_event_log.read_qc_events(8)), 1)


class FetchActivityTests(unittest.TestCase):
    def test_empty_scope_skips_clickhouse(self):
        ch = _FakeClickHouse()
        out = qc_analytics.fetch_activity([], [], client=ch)
        self.assertTrue(out["available"])
        self.assertEqual(ch.queries, [])

    def test_aggregates_rows_and_scopes_every_query(self):
        last = datetime(2026, 11, 13, 2, 0, 0)
        ch = _FakeClickHouse(
            results=[
                [(12, 400, 7_200_000, 3, 4, 1)],
                [("qc:issue_created", 9), ("qc:job_submitted", 3)],
                [("2026-11-12", 5, 3_600_000), ("2026-11-13", 7, 3_600_000)],
                [(95, "l1", "l1_qc", 5_000_000, 10, 9, last)],
                [(14, 7_200_000, 12, 4, 1, 3)],
                [("GEO-POS", 6)],
            ]
        )
        out = qc_analytics.fetch_activity([14, 14], [15], days=500, client=ch)
        self.assertEqual(out["window_days"], qc_analytics.MAX_WINDOW_DAYS)
        self.assertEqual(out["totals"]["qc_events"], 12)
        self.assertEqual(out["totals"]["working_time_ms"], 7_200_000)
        self.assertEqual(out["totals"]["rework_returns"], 1)
        self.assertEqual(out["qc_events_by_type"][0], {"event_type": "issue_created", "count": 9})
        self.assertEqual(out["timeline"][1]["qc_events"], 7)
        self.assertEqual(out["users"][0]["qc_role"], "l1_qc")
        self.assertEqual(out["users"][0]["last_activity"], "2026-11-13T02:00:00+00:00")
        self.assertEqual(out["tasks"][0]["task_id"], 14)
        self.assertEqual(out["defect_codes"], [{"code": "GEO-POS", "count": 6}])
        self.assertEqual(len(ch.queries), 6)
        for sql, params in ch.queries:
            self.assertIn("task_id IN {tasks:Array(UInt64)} OR job_id IN {jobs:Array(UInt64)}", sql)
            self.assertEqual((params["tasks"], params["jobs"]), ([14], [15]))

    def test_query_failure_reports_unavailable(self):
        ch = mock.MagicMock()
        ch.query.side_effect = RuntimeError("down")
        logging.disable(logging.CRITICAL)
        try:
            out = qc_analytics.fetch_activity([1], client=ch)
        finally:
            logging.disable(logging.NOTSET)
        self.assertFalse(out["available"])
        self.assertEqual(out["totals"]["qc_events"], 0)


class BackfillTests(unittest.TestCase):
    def test_backfill_inserts_missing_rows_once(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(
            os.environ, {"CVAT_EXT_LOG_ROOT": tmp, "CVAT_EXT_QC_ANALYTICS": "false"}
        ):
            job_dir = os.path.join(tmp, "job_15")
            os.makedirs(job_dir)
            rows = [
                {"timestamp_utc": "2026-11-13T02:29:01.100000+00:00", "event_type": "preqc_ingest", "job_id": 15, "task_id": 14},
                {"timestamp_utc": "2026-11-13T02:29:01.100400+00:00", "event_type": "preqc_ingest", "job_id": 15, "task_id": 14},
                {"timestamp_utc": "2026-11-13T02:30:00+00:00", "event_type": "job_submitted", "job_id": 15, "task_id": 14},
            ]
            with open(os.path.join(job_dir, "qc_events.jsonl"), "w", encoding="utf-8") as fh:
                fh.write("\n".join(json.dumps(r) for r in rows) + "\nnot-json\n")

            ch = _FakeClickHouse()
            stats = qc_analytics.backfill_jsonl(client=ch)
            self.assertEqual(stats, {"jobs": 1, "read": 3, "inserted": 3, "skipped": 0})
            table, inserted, cols = ch.inserted[0]
            self.assertEqual(table, "events")
            self.assertEqual(cols, list(qc_analytics._INSERT_COLUMNS))
            self.assertEqual(inserted[0][0], "qc:preqc_ingest")

            existing = [(r[0], r[2]) for r in inserted]
            again = _FakeClickHouse(existing=existing)
            stats2 = qc_analytics.backfill_jsonl(client=again)
            self.assertEqual((stats2["inserted"], stats2["skipped"]), (0, 3))
            self.assertEqual(again.inserted, [])

            dry = _FakeClickHouse()
            self.assertEqual(qc_analytics.backfill_jsonl(dry_run=True, client=dry)["inserted"], 3)
            self.assertEqual(dry.inserted, [])


class QcActivityAnalyticsViewTests(unittest.TestCase):
    @staticmethod
    def _fake_cvat_modules(fake_models):
        fake_perms = SimpleNamespace(IssuePermission=mock.MagicMock(), JobPermission=mock.MagicMock())
        fake_iam = SimpleNamespace(get_iam_context=lambda *_: {})
        fake_serializers = SimpleNamespace(CommentReadSerializer=SimpleNamespace)
        return {
            "cvat": SimpleNamespace(),
            "cvat.apps": SimpleNamespace(),
            "cvat.apps.engine": SimpleNamespace(
                models=fake_models, permissions=fake_perms, serializers=fake_serializers
            ),
            "cvat.apps.engine.models": fake_models,
            "cvat.apps.engine.permissions": fake_perms,
            "cvat.apps.engine.serializers": fake_serializers,
            "cvat.apps.iam": SimpleNamespace(permissions=fake_iam),
            "cvat.apps.iam.permissions": fake_iam,
        }

    def _call(self, *, user, sup, query="", staff_task_ids=()):
        from rest_framework.test import APIRequestFactory

        fake_models = SimpleNamespace(
            Task=SimpleNamespace(
                objects=SimpleNamespace(
                    filter=lambda **_: SimpleNamespace(values_list=lambda *a, **k: list(staff_task_ids))
                )
            ),
            Job=mock.MagicMock(),
            Issue=mock.MagicMock(),
            Comment=mock.MagicMock(),
            StageChoice=SimpleNamespace(ANNOTATION="annotation", VALIDATION="validation", ACCEPTANCE="acceptance"),
            StateChoice=SimpleNamespace(NEW="new", IN_PROGRESS="in progress", COMPLETED="completed", REJECTED="rejected"),
        )
        with mock.patch.dict("sys.modules", self._fake_cvat_modules(fake_models)):
            import importlib

            ext_views = importlib.import_module("cvat_ext.views")
            job_roster = importlib.import_module("cvat_ext.job_roster")

            captured = {}

            def fake_fetch(task_ids, job_ids=(), *, days):
                captured.update(tasks=set(task_ids), jobs=set(job_ids), days=days)
                return qc_analytics.empty_activity(days)

            with mock.patch.object(ext_views, "models", fake_models), mock.patch.object(
                job_roster, "get_user_qc_supervisor_job_and_task_ids", return_value=sup
            ), mock.patch.object(qc_analytics, "fetch_activity", side_effect=fake_fetch):
                req = APIRequestFactory().get(f"/api/server/qc-activity-analytics{query}")
                req.user = user
                resp = ext_views.QcActivityAnalyticsView.as_view()(req)
        return resp, captured

    @staticmethod
    def _user(**kw):
        base = dict(id=20, is_authenticated=True, is_active=True, is_superuser=False, is_staff=False)
        return SimpleNamespace(**{**base, **kw})

    def test_user_without_supervisor_role_is_denied(self):
        resp, captured = self._call(user=self._user(), sup=(set(), set()))
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(captured, {})

    def test_supervisor_is_scoped_to_rostered_tasks_and_jobs(self):
        resp, captured = self._call(user=self._user(), sup=({91}, {14}), query="?days=30")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(captured, {"tasks": {14}, "jobs": {91}, "days": 30})

    def test_supervisor_cannot_filter_to_a_foreign_task(self):
        resp, captured = self._call(user=self._user(), sup=(set(), {14}), query="?task_id=99")
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(captured, {})

    def test_staff_sees_all_3d_tasks_and_can_filter(self):
        staff = self._user(is_staff=True)
        resp, captured = self._call(user=staff, sup=(set(), set()), staff_task_ids=[14, 15])
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(captured["tasks"], {14, 15})
        resp, captured = self._call(
            user=staff, sup=(set(), set()), staff_task_ids=[14, 15], query="?task_id=15"
        )
        self.assertEqual(captured["tasks"], {15})
        self.assertEqual(resp.data["task_id"], 15)

    def test_requires_authentication(self):
        import importlib

        from rest_framework.permissions import IsAuthenticated

        with mock.patch.dict("sys.modules", self._fake_cvat_modules(mock.MagicMock())):
            ext_views = importlib.import_module("cvat_ext.views")
            for view_cls in (ext_views.QcActivityAnalyticsView, ext_views.ExecutiveQcSummaryView):
                self.assertEqual(
                    [f"{c.__module__}.{c.__name__}" for c in view_cls.permission_classes],
                    ["rest_framework.permissions.IsAuthenticated"],
                )
        anon = SimpleNamespace(user=SimpleNamespace(is_authenticated=False))
        self.assertFalse(IsAuthenticated().has_permission(anon, None))
        self.assertFalse(IsAuthenticated().has_permission(SimpleNamespace(user=None), None))

    def test_rejects_bad_days(self):
        resp, _ = self._call(user=self._user(), sup=({1}, {1}), query="?days=abc")
        self.assertEqual(resp.status_code, 400)


if __name__ == "__main__":
    unittest.main()
