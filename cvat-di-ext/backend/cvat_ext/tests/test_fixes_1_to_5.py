# SPDX-License-Identifier: MIT
# pyright: reportMissingImports=false, reportMissingModuleSource=false

from __future__ import annotations

import contextlib
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import importlib.util
import sys

from django.conf import settings as dj_settings

if not dj_settings.configured:
    _tax_path = str(Path(__file__).resolve().parent.parent / "core_3d" / "configs" / "3d_error_taxonomy.json")
    dj_settings.configure(
        SECRET_KEY="test-secret-key-for-fixes",
        ISSUE_GATE_ENABLED=True,
        ISSUE_GATE_TAXONOMY_PATH=_tax_path,
        ISSUE_GATE_JOB_TAXONOMY_FILE=None,
        ISSUE_GATE_UNTYPED_POLICY="warn",
        QC_DEFAULT_CONFIG_PATH=None,
        REST_FRAMEWORK={},
        INSTALLED_APPS=[
            "django.contrib.auth",
            "django.contrib.contenttypes",
        ],
        CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}},
    )

_HAS_CVAT = importlib.util.find_spec("cvat") is not None
if not _HAS_CVAT:
    fake_stage_choice = SimpleNamespace(ANNOTATION="annotation", VALIDATION="validation", ACCEPTANCE="acceptance")
    fake_state_choice = SimpleNamespace(NEW="new", IN_PROGRESS="in progress", COMPLETED="completed", REJECTED="rejected")
    fake_status_choice = SimpleNamespace(ANNOTATION="annotation", VALIDATION="validation", COMPLETED="completed")
    fake_models = SimpleNamespace(
        StageChoice=fake_stage_choice,
        StateChoice=fake_state_choice,
        StatusChoice=fake_status_choice,
        Job=mock.MagicMock(),
        Task=mock.MagicMock(),
        Issue=mock.MagicMock(),
        Comment=mock.MagicMock(),
        Project=mock.MagicMock(),
        Segment=mock.MagicMock(),
    )
    fake_perms = SimpleNamespace(
        IssuePermission=SimpleNamespace(create=lambda *_: None),
        JobPermission=SimpleNamespace(create=lambda *_: None),
    )
    fake_iam = SimpleNamespace(get_iam_context=lambda *_: {})
    fake_serializers = SimpleNamespace(CommentReadSerializer=SimpleNamespace)

    import types

    def _make_mod(name: str):
        m = types.ModuleType(name)
        m.__spec__ = types.SimpleNamespace(origin="mock", loader=None, submodule_search_locations=[])
        return m

    cvat_mod = _make_mod("cvat")
    cvat_apps_mod = _make_mod("cvat.apps")
    cvat_engine_mod = _make_mod("cvat.apps.engine")
    cvat_engine_mod.models = fake_models
    cvat_engine_mod.permissions = fake_perms
    cvat_engine_mod.serializers = fake_serializers
    cvat_iam_mod = _make_mod("cvat.apps.iam")
    cvat_iam_mod.permissions = fake_iam

    cvat_mod.apps = cvat_apps_mod
    cvat_apps_mod.engine = cvat_engine_mod
    cvat_apps_mod.iam = cvat_iam_mod

    _MOCK_CVAT_MODULES = {
        "cvat": cvat_mod,
        "cvat.apps": cvat_apps_mod,
        "cvat.apps.engine": cvat_engine_mod,
        "cvat.apps.engine.models": fake_models,
        "cvat.apps.engine.permissions": fake_perms,
        "cvat.apps.engine.serializers": fake_serializers,
        "cvat.apps.iam": cvat_iam_mod,
        "cvat.apps.iam.permissions": fake_iam,
    }
else:
    _MOCK_CVAT_MODULES = {}

from django.test import override_settings
from rest_framework.exceptions import PermissionDenied, ValidationError


class FixesOneToFiveAndPipelineV2Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if not _HAS_CVAT:
            cls._patcher = mock.patch.dict(sys.modules, _MOCK_CVAT_MODULES)
            cls._patcher.start()

    @classmethod
    def tearDownClass(cls):
        if not _HAS_CVAT and hasattr(cls, "_patcher"):
            cls._patcher.stop()
        super().tearDownClass()
    def test_fix3_multi_cuboid_passive_dwell_credits_zero_while_focused_inspect_credits_validated_cuboids(self):
        from cvat_ext import issue_gate
        from cvat_ext.job_roster import clear_roster_cache, get_db_inspection_state, record_db_cuboid_inspection
        from cvat_ext.qc_event_log import append_qc_event

        clear_roster_cache()
        issue_gate.clear_recent_qc_client_events()

        # Frame 0 has 3 cuboids (tracks 101, 102, 103); Frame 1 has 1 cuboid (track 104)
        live_cuboids = [
            {"key": "t:101", "track_id": 101, "shape_id": None, "frames": {0}, "label": "Car"},
            {"key": "t:102", "track_id": 102, "shape_id": None, "frames": {0}, "label": "Car"},
            {"key": "t:103", "track_id": 103, "shape_id": None, "frames": {0}, "label": "Truck"},
            {"key": "t:104", "track_id": 104, "shape_id": None, "frames": {1}, "label": "Pedestrian"},
        ]
        job = SimpleNamespace(
            id=951,
            stage="validation",
            state="in progress",
            assignee_id=20,
            segment=SimpleNamespace(
                start_frame=0,
                stop_frame=1,
                frame_count=2,
                task_id=51,
                task=SimpleNamespace(id=51, dimension="3d"),
            ),
            issues=SimpleNamespace(
                select_related=lambda *_: SimpleNamespace(
                    prefetch_related=lambda *_: SimpleNamespace(all=lambda: [])
                ),
                prefetch_related=lambda *_: SimpleNamespace(all=lambda: []),
            ),
        )
        l1_req = SimpleNamespace(user=SimpleNamespace(id=20, username="l1_qc", is_superuser=False))

        with tempfile.TemporaryDirectory() as tmp:
            roster_file = str(Path(tmp) / "roster.json")
            snap_dir = str(Path(tmp) / "snaps")
            log_dir = str(Path(tmp) / "logs")
            with override_settings(
                QC_ROLE_ROSTER_FILE=roster_file,
                ISSUE_GATE_ENABLED=True,
            ), mock.patch.dict(
                os.environ,
                {"CVAT_EXT_SNAPSHOT_ROOT": snap_dir, "CVAT_EXT_LOG_ROOT": log_dir},
            ), mock.patch.object(issue_gate, "resolve_user_qc_role", return_value="l1_qc"):
                # 1) Passive dwell on multi-cuboid Frame 0 (3 cuboids) must credit 0 cuboids even if legacy track_ids passed!
                append_qc_event(
                    951,
                    event_type="qc_frame_dwell",
                    actor_role="l1_qc",
                    frame_number=0,
                    params={"dwell_ms": 800, "track_ids": [101, 102, 103]},
                )
                st_after_multi_dwell = issue_gate.compute_qc_sampling_status(
                    job,
                    request=l1_req,
                    live_cuboids_override=live_cuboids,
                )
                self.assertEqual(st_after_multi_dwell["inspected_cuboids"], 0)
                self.assertEqual(len(st_after_multi_dwell["uninspected_target_cuboids"]), 4)

                # 2) Passive dwell on single-cuboid Frame 1 (1 cuboid) credits track 104 (= 1 cuboid)
                append_qc_event(
                    951,
                    event_type="qc_frame_dwell",
                    actor_role="l1_qc",
                    frame_number=1,
                    params={"dwell_ms": 800, "track_ids": [104]},
                )
                st_after_single_dwell = issue_gate.compute_qc_sampling_status(
                    job,
                    request=l1_req,
                    live_cuboids_override=live_cuboids,
                )
                self.assertEqual(st_after_single_dwell["inspected_cuboids"], 1)

                # 3) Active cuboid focus (`record_db_cuboid_inspection`) credits t:101, while bogus ID t:999999 is rejected!
                record_db_cuboid_inspection(
                    951,
                    review_round=1,
                    role="l1_qc",
                    cuboid_keys=["t:101", "t:999999"],
                    frames=[0],
                    method="cuboid_focus",
                )
                record_db_cuboid_inspection(
                    951,
                    review_round=1,
                    role="annotator",
                    cuboid_keys=["t:101", "t:102"],
                    frames=[0],
                    method="cuboid_focus",
                )
                self.assertIn("t:101", get_db_inspection_state(951, review_round=1, role="l1_qc")["inspected_cuboids"])
                st_after_focus = issue_gate.compute_qc_sampling_status(
                    job,
                    request=l1_req,
                    live_cuboids_override=live_cuboids,
                )
                # Only validated live cuboids t:101 and t:104 count (= 2), NOT bogus t:999999!
                self.assertEqual(st_after_focus["inspected_cuboids"], 2)
                self.assertEqual(st_after_focus["annotator_inspected_cuboids"], 2)
                self.assertEqual(st_after_focus["annotator_coverage_pct"], 50.0)

    def test_fix3_anti_rubber_stamp_blocks_unchanged_cuboid_and_passes_after_edit(self):
        from cvat_ext import snapshots
        from cvat_ext.issue_outcomes import detect_single_issue_object_change

        base_track_row = {
            "kind": "track",
            "id": "t101",
            "frame": 0,
            "label": "Car",
            "attributes": {},
            "shapes": [
                {
                    "frame": 0,
                    "type": "cuboid",
                    "outside": False,
                    "occluded": False,
                    "points": [10.0, 5.0, 0.0, 0.0, 0.0, 0.0, 4.5, 1.9, 1.5, 0, 0, 0, 0, 0, 0, 0],
                    "rotation": 0.0,
                    "attributes": {},
                }
            ],
        }
        s0_snapshot = {
            "stage": "S0",
            "rows": [base_track_row],
        }
        live_rows_unchanged = [dict(base_track_row, shapes=[dict(base_track_row["shapes"][0])])]
        live_rows_relabelled = [dict(base_track_row, label="Truck", shapes=[dict(base_track_row["shapes"][0])])]

        # TRACK_ID_SLOT (index 10) stores track_id + 1 => 102 for track 101
        issue = SimpleNamespace(
            id=501,
            frame=0,
            position=[10.0, 5.0, 0.0, 0, 0, 0, 4.5, 1.9, 1.5, 0, 102, 0, 0, 0, 0, 0],
            comments=[
                SimpleNamespace(id=1, message="[CLS-LABEL][major] Wrong class [PARAMS:tid=101]"),
                SimpleNamespace(id=2, message='[REOPENED][RULING:class=Truck] Ruling (l1_qc): Set label to "Truck"'),
            ],
        )
        job = SimpleNamespace(id=952)

        with mock.patch.object(snapshots, "read_snapshot", return_value=s0_snapshot):
            with mock.patch.object(snapshots, "job_rows", return_value=live_rows_unchanged):
                res_unchanged = detect_single_issue_object_change(job, issue)
                self.assertIsNotNone(res_unchanged)
                self.assertTrue(res_unchanged["unchanged"])
                self.assertEqual(res_unchanged["expected_label"], "Truck")

            with mock.patch.object(snapshots, "job_rows", return_value=live_rows_relabelled):
                res_changed = detect_single_issue_object_change(job, issue)
                self.assertIsNotNone(res_changed)
                self.assertFalse(res_changed["unchanged"])

    def test_fix4_ruling_blocks_annotator_submission_until_addressed(self):
        from cvat_ext import issue_domain, issue_gate

        comments = [
            SimpleNamespace(id=1, message="[CLS-UNCL][major] Unclear vehicle [PARAMS:sub_code=CLS-UNCL;tid=101]"),
            SimpleNamespace(id=2, message='[REOPENED][RULING:class=Bus] Ruling (l1_qc): Set label to "Bus"'),
        ]
        ruling = issue_domain.extract_ruling_from_comments(comments)
        self.assertIsNotNone(ruling)
        self.assertEqual(ruling["ruling_label"], "Bus")
        self.assertTrue(issue_domain.has_active_ruling(comments))

        # Without ruling, CLS-UNCL is BlockReason.HOLD; WITH ruling (`has_ruling=True`), it becomes BlockReason.FIX!
        hold_issue = issue_gate.OpenIssue(
            id=76,
            frame=0,
            message="[CLS-UNCL][major] Unclear vehicle [PARAMS:sub_code=CLS-UNCL;tid=101]",
            has_ruling=False,
        )
        ruling_issue = issue_gate.OpenIssue(
            id=77,
            frame=0,
            message="[CLS-UNCL][major] Unclear vehicle [PARAMS:sub_code=CLS-UNCL;tid=101]",
            has_ruling=True,
        )
        hold_blockers = issue_gate.find_blocking_issues([hold_issue], issue_gate.SIMPLIFIED_PRIMARY_CODES)
        self.assertEqual(len(hold_blockers), 1)
        self.assertEqual(hold_blockers[0].reason, issue_gate.BlockReason.HOLD)

        fix_blockers = issue_gate.find_blocking_issues([ruling_issue], issue_gate.SIMPLIFIED_PRIMARY_CODES)
        self.assertEqual(len(fix_blockers), 1)
        self.assertEqual(fix_blockers[0].reason, issue_gate.BlockReason.FIX)

    def test_fix5_durable_review_round_and_s0_skips_pre_qc_chunked_writes(self):
        from cvat.apps.engine import models as engine_models
        from cvat_ext import snapshots
        from cvat_ext.job_roster import clear_roster_cache, get_job_review_round, set_job_pipeline_step

        clear_roster_cache()
        job = SimpleNamespace(
            id=953,
            stage="annotation",
            state="new",
            segment=SimpleNamespace(task_id=53, task=SimpleNamespace(id=53, dimension="3d")),
        )
        with tempfile.TemporaryDirectory() as tmp:
            roster_file = str(Path(tmp) / "roster.json")
            with override_settings(QC_ROLE_ROSTER_FILE=roster_file), mock.patch.dict(
                os.environ, {"CVAT_EXT_SNAPSHOT_ROOT": tmp}
            ):
                set_job_pipeline_step(953, "pre_qc", work_state="new")
                self.assertEqual(get_job_review_round(job)[0], 1)

                # Multi-chunk writes during pre_qc MUST NOT prematurely freeze S0!
                with mock.patch.object(
                    engine_models.Job.objects,
                    "filter",
                    return_value=SimpleNamespace(first=lambda: job),
                ), mock.patch.object(snapshots, "capture") as cap_mock:
                    res = snapshots.ensure_s0_before_write(953)
                    self.assertFalse(res)
                    cap_mock.assert_not_called()

                # Releasing pre_qc -> annotator transitions to Round 1; rejecting l1_qc -> annotator increments Round 2!
                set_job_pipeline_step(953, "annotator", work_state="new")
                set_job_pipeline_step(953, "l1_qc", work_state="new")
                self.assertEqual(get_job_review_round(job)[0], 1)
                set_job_pipeline_step(
                    953,
                    "annotator",
                    work_state="rejected",
                    rejection_note={"note": "Missing boxes", "author": "l1", "from_step": "l1_qc"},
                )
                self.assertEqual(get_job_review_round(job)[0], 2)

    def test_pipeline_v2_final_acceptance_dept_head_only_required_rejection_note_and_l1_only_fp_reopen(self):
        from cvat_ext import views as ext_views
        from cvat_ext.job_roster import clear_roster_cache, save_job_roster, set_job_pipeline_step

        clear_roster_cache()
        job = SimpleNamespace(
            id=954,
            stage="acceptance",
            state="in progress",
            status="validation",
            assignee_id=50,
            segment=SimpleNamespace(task_id=54, task=SimpleNamespace(id=54, dimension="3d")),
            save=mock.Mock(),
            issues=SimpleNamespace(
                select_related=lambda *_: SimpleNamespace(
                    prefetch_related=lambda *_: SimpleNamespace(all=lambda: [])
                )
            ),
        )
        trans_view = ext_views.JobQcStageTransitionView()
        roster_view = ext_views.JobQcRosterView()

        with tempfile.TemporaryDirectory() as tmp:
            roster_file = str(Path(tmp) / "roster.json")
            with override_settings(QC_ROLE_ROSTER_FILE=roster_file, ISSUE_GATE_ENABLED=True), \
                    mock.patch("cvat_ext.views.transaction.atomic", contextlib.nullcontext), \
                    mock.patch.object(ext_views, "_get_authorized_job", return_value=job), \
                    mock.patch.object(ext_views, "check_job_can_be_accepted"):
                save_job_roster(954, {"annotator_id": 10, "l1_qc_id": 20, "l2_qc_id": 40, "dept_head_id": 50})
                set_job_pipeline_step(954, "dept_head", work_state="in_progress")

                # 1) L2 QC is blocked from Final Acceptance (Dept Head ONLY)
                with mock.patch.object(ext_views, "resolve_user_qc_role", return_value="l2_qc"):
                    with self.assertRaises(PermissionDenied):
                        trans_view.post(SimpleNamespace(user=SimpleNamespace(id=40), data={"action": "accept_final"}), 954)
                    with self.assertRaises(PermissionDenied):
                        trans_view.post(SimpleNamespace(user=SimpleNamespace(id=40), data={"action": "advance"}), 954)
                    # L2 QC CAN assign junior roster slots (annotator_id, l1_qc_id), NOT senior slots (l2_qc_id, dept_head_id)
                    junior_resp = roster_view.post(SimpleNamespace(user=SimpleNamespace(id=40), data={"annotator_id": 11}), 954)
                    self.assertEqual(junior_resp.data["roster"]["annotator_id"], 11)
                    with self.assertRaises(PermissionDenied):
                        roster_view.post(SimpleNamespace(user=SimpleNamespace(id=40), data={"dept_head_id": 51}), 954)

                # 2) Rejection without a reason raises ValidationError (400)
                with mock.patch.object(ext_views, "resolve_user_qc_role", return_value="dept_head"):
                    with self.assertRaises(ValidationError):
                        trans_view.post(SimpleNamespace(user=SimpleNamespace(id=50), data={"action": "reject", "reason": "   "}), 954)
                    with self.assertRaises(ValidationError):
                        trans_view.post(SimpleNamespace(user=SimpleNamespace(id=50), data={"action": "return_to_annotator"}), 954)

                    # Dept Head Final Acceptance succeeds
                    ok_resp = trans_view.post(
                        SimpleNamespace(user=SimpleNamespace(id=50, username="dh"), data={"action": "accept_final"}),
                        954,
                    )
                    self.assertEqual(ok_resp.data["pipeline_step"], "completed")
                    self.assertEqual(ok_resp.data["work_state"], "completed")

    def test_auto_sync_caps_issues_to_2_to_3_per_defect_type_while_preserving_fmt_holds(self):
        from cvat_ext.defect_matrix import plan_auto_issue_sync

        violations = []
        for idx in range(10):
            violations.append(
                {
                    "ref_key": f"auto:E3:t{idx}:max_dist",
                    "code": "E3",
                    "severity": "major",
                    "frame": idx,
                    "params": {"sub_code": "GEO-POS"},
                }
            )
            violations.append(
                {
                    "ref_key": f"auto:E1:t{100 + idx}:phantom",
                    "code": "E1",
                    "severity": "major",
                    "frame": idx,
                    "params": {"sub_code": "EXI-EXTRA"},
                }
            )
        for idx in range(5):
            violations.append(
                {
                    "ref_key": f"auto:FMT-NAN:t{200 + idx}:nan",
                    "code": "FMT-NAN",
                    "severity": "critical",
                    "frame": idx,
                    "params": {"sub_code": "FMT-NAN"},
                }
            )

        plan = plan_auto_issue_sync(
            violations,
            [],
            set(),
            is_qc=True,
            max_per_type=3,
            existing_type_counts={"GEO-POS": 1},
            pipeline_codes={"FMT-NAN"},
        )
        created_by_sub = {}
        for v in plan["create"]:
            sub = v["params"]["sub_code"]
            created_by_sub[sub] = created_by_sub.get(sub, 0) + 1

        # GEO-POS already had 1 active -> creates 2 more (total 3)
        self.assertEqual(created_by_sub.get("GEO-POS"), 2)
        # EXI-EXTRA had 0 active -> creates 3 (total 3)
        self.assertEqual(created_by_sub.get("EXI-EXTRA"), 3)
        # FMT-NAN pipeline hold is never capped -> creates all 5
        self.assertEqual(created_by_sub.get("FMT-NAN"), 5)

    def test_unknown_and_unclear_allow_annotator_submit_with_warning_but_block_qc_accept(self):
        from cvat_ext import issue_gate, views as ext_views
        from cvat_ext.job_roster import save_job_roster, set_job_pipeline_step

        unk_issue = SimpleNamespace(
            id=201,
            frame=0,
            resolved=False,
            comments=SimpleNamespace(all=lambda: [SimpleNamespace(id=1, message="[CLS-UNK][major] Unknown model [PARAMS:sub_code=CLS-UNK]")]),
        )
        uncl_issue = SimpleNamespace(
            id=202,
            frame=2,
            resolved=False,
            comments=SimpleNamespace(
                all=lambda: [
                    SimpleNamespace(id=2, message="[E3][major] Check geometry [PARAMS:sub_code=GEO-SIZE]"),
                    SimpleNamespace(id=3, message="[UNCLEAR] Ambiguous point cloud occlusion"),
                ]
            ),
        )
        fake_qs = SimpleNamespace(
            filter=lambda **kw: SimpleNamespace(prefetch_related=lambda *a: [unk_issue, uncl_issue])
        )
        job = SimpleNamespace(
            id=955,
            stage="annotation",
            state="in progress",
            status="annotation",
            assignee_id=10,
            segment=SimpleNamespace(task_id=50, task=SimpleNamespace(dimension="3d", project_id=None)),
            issues=fake_qs,
            save=lambda **kw: None,
        )

        # Annotator submission succeeds despite open CLS-UNK and [UNCLEAR]
        with mock.patch.object(issue_gate, "_is_qc", return_value=False):
            issue_gate.check_user_can_submit_job(SimpleNamespace(user=SimpleNamespace(id=10)), job)

        # Warning helper identifies both open Unknown/Unclear items
        warns = issue_gate.find_open_unknown_unclear_issues(job)
        self.assertEqual([w["id"] for w in warns], [201, 202])

        # Stage transition endpoint returns 200 OK with warnings payload
        trans_view = ext_views.JobQcStageTransitionView()
        with tempfile.TemporaryDirectory() as tmp:
            roster_file = str(Path(tmp) / "roster.json")
            with override_settings(QC_ROLE_ROSTER_FILE=roster_file):
                with mock.patch.object(ext_views, "_get_authorized_job", return_value=job), \
                        mock.patch.object(ext_views, "resolve_user_qc_role", return_value="annotator"), \
                        mock.patch.object(ext_views.transaction, "atomic", contextlib.nullcontext), \
                        mock.patch.object(ext_views, "_set_job_assignee_id"), \
                        mock.patch.object(issue_gate, "_is_qc", return_value=False):
                    save_job_roster(955, {"annotator_id": 10, "l1_qc_id": 20, "l2_qc_id": 40, "dept_head_id": 50})
                    set_job_pipeline_step(955, "annotator", work_state="in_progress")
                    resp = trans_view.post(
                        SimpleNamespace(user=SimpleNamespace(id=10, username="ann"), data={"action": "advance"}),
                        955,
                    )
                    self.assertEqual(resp.data["pipeline_step"], "l1_qc")
                    self.assertEqual(resp.data["pending_escalation_count"], 2)
                    self.assertTrue(resp.data.get("warnings"))

        # L1 QC acceptance STILL blocks until both escalations are adjudicated/resolved
        with mock.patch.object(issue_gate, "resolve_user_qc_role", return_value="l1_qc"):
            with self.assertRaises(ValidationError):
                issue_gate.check_job_can_be_accepted(job, request=SimpleNamespace(user=SimpleNamespace(id=20)))

    def test_l1_20_50_100_vs_l2_20_50_cuboid_rates_and_inspection_isolation(self):
        from cvat_ext import issue_gate
        from cvat_ext.job_roster import record_db_cuboid_inspection, set_job_pipeline_step

        live_cuboids = [
            {"key": f"t:{i}", "track_id": i, "frames": {0}, "xy": {0: (float(i * 10), 0.0)}}
            for i in range(1, 11)
        ]  # 10 cuboids -> 20%=2, 50%=5, 100%=10
        s0_rows = [
            {
                "type": "track",
                "id": i,
                "shapes": [{"frame": 0, "points": [float(i * 10), 0.0] + [1.0] * 7, "outside": False}],
            }
            for i in range(1, 11)
        ]
        fake_qs = SimpleNamespace(filter=lambda **kw: SimpleNamespace(prefetch_related=lambda *a: []))
        job = SimpleNamespace(
            id=961,
            stage="validation",
            state="in progress",
            status="validation",
            assignee_id=20,
            segment=SimpleNamespace(task_id=61, start_frame=0, stop_frame=0, task=SimpleNamespace(dimension="3d", project_id=None)),
            issues=fake_qs,
            save=lambda **kw: None,
        )

        with tempfile.TemporaryDirectory() as tmp:
            roster_file = str(Path(tmp) / "roster.json")
            thresh_file = str(Path(tmp) / "thresholds.json")
            with override_settings(
                QC_ROLE_ROSTER_FILE=roster_file,
                DEFECT_MATRIX_THRESHOLDS_FILE=thresh_file,
                QC_L1_THRESHOLD_CONFIGURABLE=True,
            ):
                # Fresh defaults: 100% across all stages (L1=10, L2=10, DeptHead=10)
                set_job_pipeline_step(961, "l1_qc", work_state="in progress")
                def _sampling_for_round(r: int):
                    rework_evs = [{"event_type": "job_returned_for_rework"} for _ in range(max(0, r - 1))]
                    return issue_gate.compute_qc_sampling_status(
                        job,
                        live_cuboids_override=live_cuboids,
                        s0_rows_override=s0_rows,
                        qc_events_override=rework_evs,
                        clickhouse_events_override=[],
                        all_task_job_ids=[961],
                    )

                s_l1_default = _sampling_for_round(1)
                self.assertEqual(s_l1_default["target_cuboid_rate"], 1.0)
                self.assertEqual(s_l1_default["required_cuboids"], 10)

                # Configure custom L1 20/50/100 vs L2 20/50 schedules
                from cvat_ext.defect_matrix import save_job_defect_thresholds
                save_job_defect_thresholds(
                    961,
                    {
                        "qc_round_cuboid_rates": [0.20, 0.50, 1.00],
                        "l2_qc_round_cuboid_rates": [0.20, 0.50],
                    },
                    task_id=61,
                )

                # L1 QC Round 1, 2, 3 -> 20% (2), 50% (5), 100% (10)
                s_l1_r1 = _sampling_for_round(1)
                s_l1_r2 = _sampling_for_round(2)
                s_l1_r3 = _sampling_for_round(3)
                self.assertEqual(s_l1_r1["qc_tier"], "l1_qc")
                self.assertEqual((s_l1_r1["required_cuboids"], s_l1_r2["required_cuboids"], s_l1_r3["required_cuboids"]), (2, 5, 10))

                # Record L1 cuboid inspections in Round 1 -> completes L1 quota (2/2)
                l1_keys = [t["key"] for t in s_l1_r1["uninspected_target_cuboids"][:2]]
                record_db_cuboid_inspection(961, 1, "l1_qc", cuboid_keys=l1_keys)
                s_l1_done = _sampling_for_round(1)
                self.assertTrue(s_l1_done["threshold_met"])
                self.assertEqual(s_l1_done["inspected_cuboids"], 2)

                # Advance to L2 QC: L2 Round 1 = 20% (2), Round 2 = 50% (5), Round 3+ stays 50% (5) (never 100%)
                # AND L1's inspected cuboids do NOT pre-fill L2's cuboid quota!
                job.stage = "l2_qc"
                set_job_pipeline_step(961, "l2_qc", work_state="in progress")
                s_l2_r1 = _sampling_for_round(1)
                s_l2_r2 = _sampling_for_round(2)
                s_l2_r3 = _sampling_for_round(3)
                self.assertEqual(s_l2_r1["qc_tier"], "l2_qc")
                self.assertEqual((s_l2_r1["required_cuboids"], s_l2_r2["required_cuboids"], s_l2_r3["required_cuboids"]), (2, 5, 5))
                self.assertEqual(s_l2_r1["inspected_cuboids"], 0)
                self.assertFalse(s_l2_r1["threshold_met"])

                # Once L2 inspects its own 2 sampled cuboids, L2 quota is satisfied
                l2_keys = [t["key"] for t in s_l2_r1["uninspected_target_cuboids"][:2]]
                record_db_cuboid_inspection(961, 1, "l2_qc", cuboid_keys=l2_keys)
                s_l2_done = _sampling_for_round(1)
                self.assertTrue(s_l2_done["threshold_met"])
                self.assertEqual(s_l2_done["inspected_cuboids"], 2)

    def test_l2_50_percent_job_sampling_routes_unsampled_to_dept_head(self):
        from cvat_ext import issue_gate, views as ext_views
        from cvat_ext.job_roster import get_job_pipeline_step, save_job_roster, set_job_pipeline_step

        task_job_ids = [971, 972, 973, 974]
        sampled = issue_gate.compute_task_l2_sampled_job_ids(70, task_job_ids, sample_rate=0.50)
        self.assertEqual(len(sampled), 2)
        unsampled = [jid for jid in task_job_ids if jid not in sampled]
        self.assertEqual(len(unsampled), 2)

        sampled_jid = sorted(sampled)[0]
        unsampled_jid = unsampled[0]
        escalated_unsampled_jid = unsampled[1]

        def _make_job(jid):
            return SimpleNamespace(
                id=jid,
                stage="validation",
                state="in progress",
                status="validation",
                assignee_id=20,
                segment=SimpleNamespace(task_id=70, task=SimpleNamespace(dimension="3d", project_id=None)),
                issues=SimpleNamespace(filter=lambda **kw: SimpleNamespace(prefetch_related=lambda *a: [])),
                save=lambda **kw: None,
            )

        trans_view = ext_views.JobQcStageTransitionView()
        with tempfile.TemporaryDirectory() as tmp:
            roster_file = str(Path(tmp) / "roster.json")
            with override_settings(QC_ROLE_ROSTER_FILE=roster_file):
                for jid in (sampled_jid, unsampled_jid, escalated_unsampled_jid):
                    save_job_roster(jid, {"annotator_id": 10, "l1_qc_id": 20, "l2_qc_id": 40, "dept_head_id": 50})
                    set_job_pipeline_step(jid, "l1_qc", work_state="in progress")

                orig_sel = issue_gate.is_job_selected_for_l2_qc
                with mock.patch.object(
                    ext_views,
                    "is_job_selected_for_l2_qc",
                    side_effect=lambda j, **kw: orig_sel(j, all_task_job_ids=task_job_ids, qc_events=[], **kw),
                ), \
                        mock.patch.object(ext_views, "check_job_can_be_accepted"), \
                        mock.patch.object(ext_views, "resolve_user_qc_role", return_value="l1_qc"), \
                        mock.patch.object(ext_views.transaction, "atomic", contextlib.nullcontext), \
                        mock.patch.object(ext_views, "_set_job_assignee_id"):
                    # 1. Sampled job advances l1_qc -> l2_qc
                    j_sampled = _make_job(sampled_jid)
                    with mock.patch.object(ext_views, "_get_authorized_job", return_value=j_sampled):
                        r1 = trans_view.post(
                            SimpleNamespace(user=SimpleNamespace(id=20, username="l1"), data={"action": "advance"}),
                            sampled_jid,
                        )
                    self.assertEqual(r1.data["pipeline_step"], "l2_qc")
                    self.assertEqual(j_sampled.stage, "l2_qc")

                    # 2. Unsampled job advances straight l1_qc -> dept_head (acceptance)
                    j_unsampled = _make_job(unsampled_jid)
                    with mock.patch.object(ext_views, "_get_authorized_job", return_value=j_unsampled):
                        r2 = trans_view.post(
                            SimpleNamespace(user=SimpleNamespace(id=20, username="l1"), data={"action": "advance"}),
                            unsampled_jid,
                        )
                    self.assertEqual(r2.data["pipeline_step"], "dept_head")
                    self.assertEqual(j_unsampled.stage, "acceptance")
                    self.assertEqual(get_job_pipeline_step(j_unsampled), "dept_head")

                    # 3. Unsampled job explicitly escalated with escalate_l2 STILL routes to l2_qc
                    j_esc = _make_job(escalated_unsampled_jid)
                    with mock.patch.object(ext_views, "_get_authorized_job", return_value=j_esc):
                        r3 = trans_view.post(
                            SimpleNamespace(user=SimpleNamespace(id=20, username="l1"), data={"action": "escalate_l2"}),
                            escalated_unsampled_jid,
                        )
                    self.assertEqual(r3.data["pipeline_step"], "l2_qc")
                    self.assertEqual(j_esc.stage, "l2_qc")

                    # 4. Dept Head rejection on unsampled job routes directly back to l1_qc (not l2_qc)
                    with mock.patch.object(ext_views, "_get_authorized_job", return_value=j_unsampled), \
                         mock.patch.object(ext_views, "resolve_user_qc_role", return_value="dept_head"):
                        r_reject = trans_view.post(
                            SimpleNamespace(user=SimpleNamespace(id=50, username="dh"), data={"action": "reject", "reason": "Audit defect found"}),
                            unsampled_jid,
                        )
                    self.assertEqual(r_reject.data["pipeline_step"], "l1_qc")
                    self.assertEqual(j_unsampled.stage, "validation")
                    self.assertEqual(j_unsampled.state, "rejected")
                    self.assertEqual(j_unsampled.assignee_id, 20)

    def test_supervisor_roster_visibility_includes_l1_l2_dept_head_not_annotator(self):
        from cvat_ext.job_roster import get_user_qc_supervisor_job_and_task_ids, save_job_roster

        with tempfile.TemporaryDirectory() as tmp:
            roster_file = str(Path(tmp) / "roster.json")
            with override_settings(QC_ROLE_ROSTER_FILE=roster_file):
                roster_slots = {
                    "annotator_id": 910,
                    "l1_qc_id": 920,
                    "l2_qc_id": 930,
                    "dept_head_id": 940,
                }
                save_job_roster(8802, roster_slots, task_id=8801, apply_to_task=True)
                save_job_roster(8802, roster_slots, apply_to_task=False)

                for sup_uid in (920, 930, 940):
                    jids, tids = get_user_qc_supervisor_job_and_task_ids(sup_uid)
                    self.assertIn(8802, jids)
                    self.assertIn(8801, tids)

                ann_jids, ann_tids = get_user_qc_supervisor_job_and_task_ids(910)
                self.assertNotIn(8802, ann_jids)
                self.assertNotIn(8801, ann_tids)

    def test_error_messages_do_not_leak_raw_markers_or_internal_endpoints(self):
        from rest_framework.exceptions import ValidationError
        from cvat.apps.engine import models as engine_models
        from cvat.apps.engine.views import JobViewSet
        from cvat_ext import issue_gate
        from cvat_ext.permissions import IssueGateEnforcer

        # 1. Submission gate message uses user-facing action names instead of raw [ADDRESSED]
        job = SimpleNamespace(
            id=None,
            issues=SimpleNamespace(
                filter=lambda **kw: SimpleNamespace(
                    prefetch_related=lambda *a: [
                        SimpleNamespace(
                            id=11,
                            frame=0,
                            resolved=False,
                            comments=SimpleNamespace(
                                all=lambda: [SimpleNamespace(id=1, message="[E2][major] Wrong class")]
                            ),
                        )
                    ]
                )
            ),
        )
        with mock.patch.object(issue_gate, "_is_qc", return_value=False):
            with self.assertRaises(ValidationError) as sub_ctx:
                issue_gate.check_user_can_submit_job(SimpleNamespace(user=SimpleNamespace(id=99)), job)
        sub_msg = str(sub_ctx.exception)
        self.assertNotIn("[ADDRESSED]", sub_msg)
        self.assertIn("Fixed Full Track", sub_msg)

        # 2. Direct stage PATCH guard does not leak internal URL (/qc-stage-transition) or legacy 5-tier wording
        enforcer = IssueGateEnforcer()
        task_3d = engine_models.Task(dimension="3d")
        seg_3d = engine_models.Segment()
        seg_3d._state.fields_cache["task"] = task_3d
        job_3d = engine_models.Job(id=201, stage="annotation", state="in progress", assignee_id=10)
        job_3d._state.fields_cache["segment"] = seg_3d
        view = JobViewSet()
        view.action = "partial_update"
        req = SimpleNamespace(
            method="PATCH",
            data={"stage": "acceptance"},
            user=SimpleNamespace(id=10, is_superuser=False),
        )
        with override_settings(ISSUE_GATE_ENABLED=True):
            with self.assertRaises(ValidationError) as patch_ctx:
                enforcer.has_object_permission(req, view, job_3d)
        patch_msg = str(patch_ctx.exception)
        self.assertNotIn("/qc-stage-transition", patch_msg)
        self.assertNotIn("5-tier", patch_msg)

    def test_defect_editing_rbac_and_atomic_edit_transition(self):
        from rest_framework.exceptions import PermissionDenied, ValidationError
        from cvat_ext import issue_gate, views as ext_views
        from cvat_ext.issue_category import (
            ensure_issue_category_meta,
            get_issue_category_info,
        )
        from cvat_ext.job_roster import clear_roster_cache, save_job_roster, set_job_pipeline_step

        clear_roster_cache()
        job = SimpleNamespace(
            id=985,
            stage="validation",
            state="in progress",
            status="validation",
            assignee_id=20,
            segment=SimpleNamespace(
                task_id=85,
                start_frame=0,
                stop_frame=20,
                task=SimpleNamespace(dimension="3d", project_id=None, assignee_id=None),
            ),
            save=lambda **kw: None,
        )

        class FakeCommentMgr:
            def __init__(self, items):
                self._items = items

            def order_by(self, *_args):
                return self

            def first(self):
                return self._items[0] if self._items else None

            def all(self):
                return list(self._items)

        first_comment = SimpleNamespace(
            id=1,
            owner_id=10,
            message="[E3][minor][REF:auto:104:size] Auto size warning [FRAMES:2-4] [PARAMS:sub_code=GEO-SIZE]",
            save=lambda **kw: None,
        )
        issue = SimpleNamespace(
            id=9851,
            job_id=985,
            job=job,
            owner_id=10,
            assignee_id=10,
            frame=2,
            position=[0.0] * 10 + [105.0] + [0.0] * 5,
            resolved=False,
            comments=FakeCommentMgr([first_comment]),
            save=lambda **kw: None,
        )
        ensure_issue_category_meta(issue, first_message=first_comment.message)
        self.assertEqual(get_issue_category_info(issue).get("category"), "prelabel")

        class FakeIssueQs:
            def __init__(self, target):
                self._target = target

            def select_related(self, *_args):
                return self

            def filter(self, id=None, **_kw):
                self._match = self._target if (id is None or int(id) == self._target.id) else None
                return self

            def first(self):
                return self._match

        req_ann = SimpleNamespace(user=SimpleNamespace(id=10, username="ann", is_superuser=False, is_staff=False))
        req_l1 = SimpleNamespace(user=SimpleNamespace(id=20, username="l1", is_superuser=False, is_staff=False))
        req_l2 = SimpleNamespace(user=SimpleNamespace(id=40, username="l2", is_superuser=False, is_staff=False))
        req_dh = SimpleNamespace(user=SimpleNamespace(id=50, username="dh", is_superuser=False, is_staff=False))
        req_other = SimpleNamespace(user=SimpleNamespace(id=99, username="other", is_superuser=False, is_staff=False))

        trans_view = ext_views.IssueQcTransitionView()
        events_logged = []

        with tempfile.TemporaryDirectory() as tmp:
            roster_file = str(Path(tmp) / "roster.json")
            with override_settings(QC_ROLE_ROSTER_FILE=roster_file, ISSUE_GATE_ENABLED=True):
                save_job_roster(985, {"annotator_id": 10, "l1_qc_id": 20, "l2_qc_id": 40, "dept_head_id": 50})

                # 1. Hierarchical RBAC matrix across active pipeline steps
                set_job_pipeline_step(985, "annotator", work_state="in progress")
                job.stage = "annotation"
                with self.assertRaises(PermissionDenied):
                    issue_gate.check_user_can_edit_issue(req_ann, issue)
                for qc_req in (req_l1, req_l2, req_dh):
                    issue_gate.check_user_can_edit_issue(qc_req, issue)

                for step, allowed_reqs, denied_reqs in (
                    ("pre_qc", (req_l1, req_l2, req_dh), (req_ann, req_other)),
                    ("l1_qc", (req_l1, req_l2, req_dh), (req_ann, req_other)),
                    ("l2_qc", (req_l2, req_dh), (req_ann, req_l1, req_other)),
                    ("dept_head", (req_dh,), (req_ann, req_l1, req_l2, req_other)),
                ):
                    set_job_pipeline_step(985, step, work_state="in progress")
                    job.stage = "validation" if step in ("pre_qc", "l1_qc") else ("l2_qc" if step == "l2_qc" else "acceptance")
                    for ok_req in allowed_reqs:
                        issue_gate.check_user_can_edit_issue(ok_req, issue)
                    for bad_req in denied_reqs:
                        with self.assertRaises(PermissionDenied):
                            issue_gate.check_user_can_edit_issue(bad_req, issue)

                # Completed job lock
                set_job_pipeline_step(985, "completed", work_state="completed")
                job.stage = "acceptance"
                job.state = "completed"
                with self.assertRaises(PermissionDenied):
                    issue_gate.check_user_can_edit_issue(req_dh, issue)

                # Reset to L1 QC active step; check resolved & FMT-* pipeline hold guards
                job.state = "in progress"
                job.stage = "validation"
                set_job_pipeline_step(985, "l1_qc", work_state="in progress")

                issue.resolved = True
                with self.assertRaises(ValidationError):
                    issue_gate.check_user_can_edit_issue(req_l1, issue)
                issue.resolved = False

                saved_msg = first_comment.message
                first_comment.message = "[FMT-NAN][critical] Corrupt coordinate pose"
                with self.assertRaises(PermissionDenied):
                    issue_gate.check_user_can_edit_issue(req_l1, issue)
                first_comment.message = saved_msg

                # 2. Atomic edit_defect transitions through IssueQcTransitionView for L1 QC, L2 QC, and Dept Head
                with mock.patch.object(ext_views.transaction, "atomic", contextlib.nullcontext), \
                        mock.patch.object(ext_views.models.Issue.objects, "select_for_update", return_value=FakeIssueQs(issue)), \
                        mock.patch.object(ext_views, "_check_issue_update_access"), \
                        mock.patch.object(ext_views, "validate_3d_issue_position"), \
                        mock.patch.object(ext_views, "CommentReadSerializer", side_effect=lambda obj, **_kw: SimpleNamespace(data={"id": obj.id, "message": obj.message})), \
                        mock.patch.object(ext_views, "append_qc_event", side_effect=lambda *args, **kw: events_logged.append(kw)):
                    # L1 QC edits prelabel issue -> human_qc, strips auto REF, updates code/severity/params/frame/position
                    pos_track_104 = [1.0, 2.0, 0.5, 0, 0, 0, 0.8, 0.8, 1.7, 0.0, 105.0, 0.0, 0.0, 0.0, 0.0, 0.0]
                    r_l1 = trans_view.post(
                        SimpleNamespace(
                            user=req_l1.user,
                            data={
                                "transition": "edit_defect",
                                "defect_code": "CLS-LABEL",
                                "severity": "critical",
                                "message": "Wrong class (should be Pedestrian) — fix across full track: Clearly a pedestrian",
                                "params": {"sub_code": "CLS-LABEL", "expected_class": "Pedestrian"},
                                "frames": [],
                                "frame": 5,
                                "position": pos_track_104,
                            },
                        ),
                        issue.id,
                    )
                    self.assertEqual(len(issue.comments.all()), 1)
                    self.assertNotIn("[REF:auto:", first_comment.message)
                    self.assertNotIn("[FRAMES:", first_comment.message)
                    # requested severity=critical is ignored: CLS-LABEL is defined as major
                    self.assertIn("[CLS-LABEL][major]", first_comment.message)
                    self.assertNotIn("[critical]", first_comment.message)
                    self.assertIn("sub_code=CLS-LABEL", first_comment.message)
                    self.assertIn("expected_class=Pedestrian", first_comment.message)
                    self.assertEqual(issue.frame, 5)
                    self.assertEqual(issue.position, pos_track_104)
                    self.assertEqual(r_l1.data["frame"], 5)
                    self.assertEqual(r_l1.data["position"], pos_track_104)
                    meta_after_l1 = get_issue_category_info(issue)
                    self.assertEqual(meta_after_l1.get("category"), "human_qc")
                    self.assertEqual(meta_after_l1.get("source"), "manual")
                    self.assertEqual(meta_after_l1.get("defect_code"), "CLS-LABEL")
                    self.assertEqual(events_logged[-1]["event_type"], "issue_edit_defect")

                    # Validation rejections during edit_defect (FMT code, lifecycle marker body, out-of-range frame)
                    for bad_payload in (
                        {"transition": "edit_defect", "defect_code": "FMT-NAN"},
                        {"transition": "edit_defect", "message": "[RESOLVED] sneaky lifecycle prefix"},
                        {"transition": "edit_defect", "frame": 99},
                    ):
                        with self.assertRaises(ValidationError):
                            trans_view.post(SimpleNamespace(user=req_l1.user, data=bad_payload), issue.id)

                    # L2 QC edits defect when job reaches l2_qc
                    set_job_pipeline_step(985, "l2_qc", work_state="in progress")
                    job.stage = "l2_qc"
                    r_l2 = trans_view.post(
                        SimpleNamespace(
                            user=req_l2.user,
                            data={
                                "transition": "edit_defect",
                                "defect_code": "GEO-HDG",
                                "severity": "major",
                                "message": "Heading Flipped (GEO-HDG) — check & fix across frame F5-8 only: Backwards yaw",
                                "params": {"sub_code": "GEO-HDG"},
                                "frames": [5, 8],
                            },
                        ),
                        issue.id,
                    )
                    self.assertNotIn("[FRAMES:", first_comment.message)
                    self.assertIn("sub_code=GEO-HDG", first_comment.message)
                    self.assertIn(r_l2.data["defect_code"], ("GEO-HDG", "E3"))

                    # Dept Head edits defect when job reaches dept_head (switches to EXI-MISS point)
                    set_job_pipeline_step(985, "dept_head", work_state="in progress")
                    job.stage = "acceptance"
                    point_pos = [14.0, -3.0, 0.5] + [0.0] * 13
                    r_dh = trans_view.post(
                        SimpleNamespace(
                            user=req_dh.user,
                            data={
                                "transition": "edit_defect",
                                "defect_code": "EXI-MISS",
                                "severity": "major",
                                "message": "Missing object (Pedestrian) at (14.0, -3.0, 0.5)m [seen/estimated: LiDAR] — track across all visible frames",
                                "params": {"sub_code": "EXI-MISS", "visibility": "lidar", "expected_class": "Pedestrian"},
                                "frames": [],
                                "frame": 6,
                                "position": point_pos,
                            },
                        ),
                        issue.id,
                    )
                    self.assertEqual(issue.frame, 6)
                    self.assertEqual(issue.position, point_pos)
                    self.assertIn("sub_code=EXI-MISS", first_comment.message)
                    self.assertIn("visibility=lidar", first_comment.message)
                    self.assertEqual(r_dh.data["frame"], 6)
                    self.assertEqual(events_logged[-1]["event_type"], "issue_edit_defect")

        clear_roster_cache()

    def test_faulty_track_requires_every_visible_frame_checked(self):
        from rest_framework.exceptions import ValidationError
        from cvat_ext import issue_gate
        from cvat_ext.issue_domain import encode_3d_position
        from cvat_ext.job_roster import (
            clear_roster_cache,
            record_db_cuboid_inspection,
            save_job_roster,
            set_job_pipeline_step,
        )

        clear_roster_cache()
        job = SimpleNamespace(
            id=990,
            stage="annotation",
            state="in progress",
            assignee_id=10,
            segment=SimpleNamespace(
                task_id=90,
                start_frame=0,
                stop_frame=4,
                task=SimpleNamespace(dimension="3d", project_id=None, assignee_id=None),
            ),
            issues=SimpleNamespace(
                all=lambda: [],
                filter=lambda **_kw: SimpleNamespace(prefetch_related=lambda *_a: []),
            ),
        )
        save_job_roster(990, {"annotator_id": 10, "l1_qc_id": 20}, task_id=90)
        set_job_pipeline_step(990, "annotator", work_state="in progress")

        iss_comments = [
            SimpleNamespace(
                id=1,
                owner_id=20,
                message="[E3][major][REF:m:1] Misaligned box [PARAMS:sub_code=GEO-POS]",
                created_date="2026-11-15T10:00:00Z",
            )
        ]
        open_issue = SimpleNamespace(
            id=9901,
            job=job,
            job_id=990,
            owner_id=20,
            frame=0,
            resolved=False,
            track_id=10,
            position=encode_3d_position([0.0] * 9, track_id=10),
            message="[E3][major][REF:m:1] Misaligned box [PARAMS:sub_code=GEO-POS]",
            comments=SimpleNamespace(all=lambda: iss_comments),
        )
        job.issues = SimpleNamespace(
            all=lambda: [open_issue],
            filter=lambda **_kw: SimpleNamespace(prefetch_related=lambda *_a: [open_issue]),
        )

        live_cub = [
            {
                "key": "t:10",
                "track_id": 10,
                "shape_id": None,
                "label": "Car",
                "frames": {0, 1, 2, 3, 4},
            }
        ]
        ann_req = SimpleNamespace(user=SimpleNamespace(id=10, is_superuser=False))
        # Annotator only checked/fixed frame 0 out of frames 0..4
        record_db_cuboid_inspection(990, 1, "annotator", cuboid_keys=["t:10"], frames=[0])

        with mock.patch.object(issue_gate, "_collect_live_cuboid_pool", return_value=live_cub), \
                mock.patch.object(issue_gate, "_is_qc", return_value=False), \
                mock.patch("cvat_ext.qc_event_log.read_qc_events", return_value=[]):
            st = issue_gate.compute_qc_sampling_status(job, request=ann_req, qc_tier="annotator")
            self.assertFalse(st["faulty_track_frames_complete"])
            self.assertEqual(len(st["faulty_track_checks"]), 1)
            self.assertEqual(st["faulty_track_checks"][0]["checked_frames"], 1)
            self.assertEqual(st["faulty_track_checks"][0]["total_frames"], 5)
            self.assertEqual(st["faulty_track_checks"][0]["missing_frames"], [1, 2, 3, 4])

            # Attempting to mark Fixed Full Track must fail until frames 1..4 are inspected
            with self.assertRaises(ValidationError):
                issue_gate.check_track_frames_inspected_for_issue(job, open_issue, request=ann_req)

            # Even if already addressed, submit_job blocks incomplete faulty track
            iss_comments.append(
                SimpleNamespace(id=2, owner_id=10, message="[ADDRESSED] fixed f0", created_date="2026-11-15T10:05:00Z")
            )
            with self.assertRaises(ValidationError):
                issue_gate.check_user_can_submit_job(ann_req, job)

            # Checking remaining frames 1..4 completes the track and unblocks both gates
            record_db_cuboid_inspection(990, 1, "annotator", cuboid_keys=["t:10"], frames=[1, 2, 3, 4])
            st2 = issue_gate.compute_qc_sampling_status(job, request=ann_req, qc_tier="annotator")
            self.assertTrue(st2["faulty_track_frames_complete"])
            issue_gate.check_track_frames_inspected_for_issue(job, open_issue, request=ann_req)
            issue_gate.check_user_can_submit_job(ann_req, job)

        # Long 80-frame interpolated track with stride-10 keyframes scopes checks to keyframes + endpoints
        long_cub = {
            "key": "t:20",
            "track_id": 20,
            "shape_id": None,
            "label": "Vehicle",
            "frames": set(range(80)),
            "keyframes": {0, 10, 20, 30, 40, 50, 60, 70},
        }
        req_80 = issue_gate._required_faulty_track_frames(long_cub)
        self.assertEqual(req_80, [0, 10, 20, 30, 40, 50, 60, 70, 79])

        # Single-keyframe extrapolated 80-frame track still enforces >= 7 checkpoints across the track
        extrap_cub = {
            "key": "t:21",
            "track_id": 21,
            "shape_id": None,
            "label": "Vehicle",
            "frames": set(range(80)),
            "keyframes": {0},
        }
        req_extrap = issue_gate._required_faulty_track_frames(extrap_cub)
        self.assertGreaterEqual(len(req_extrap), 7)
        self.assertIn(0, req_extrap)
        self.assertIn(79, req_extrap)

        clear_roster_cache()

    def test_patch_issue_resolved_blocks_unaddressed_minor_defect(self):
        from cvat.apps.engine import models as engine_models
        from cvat.apps.engine.views import IssueViewSet
        from cvat_ext.permissions import IssueGateEnforcer
        from rest_framework.exceptions import ValidationError

        task = engine_models.Task(dimension="3d")
        seg = engine_models.Segment()
        seg._state.fields_cache["task"] = task
        job = engine_models.Job(id=991, stage="validation", state="in progress", assignee_id=20)
        job._state.fields_cache["segment"] = seg
        issue = engine_models.Issue(id=9911, frame=0, resolved=False, owner_id=20)
        issue._state.fields_cache["job"] = job
        minor_cmt = SimpleNamespace(
            id=1,
            owner_id=20,
            message="[E3][minor][REF:m:1] Slightly small box [PARAMS:sub_code=GEO-SIZE]",
        )
        enforcer = IssueGateEnforcer()
        view = IssueViewSet()
        view.action = "partial_update"
        req = SimpleNamespace(
            method="PATCH",
            data={"resolved": True},
            user=SimpleNamespace(id=20, is_superuser=True),
        )
        with override_settings(ISSUE_GATE_ENABLED=True), \
                mock.patch("cvat_ext.permissions.check_user_has_job_role", return_value="l1_qc"), \
                mock.patch("cvat_ext.permissions.check_user_can_change_issue_resolution"), \
                mock.patch("cvat_ext.issue_gate._first_comment_message", return_value=minor_cmt.message), \
                mock.patch("cvat_ext.issue_gate._all_issue_comments", return_value=[minor_cmt]):
            with self.assertRaises(ValidationError):
                enforcer.has_object_permission(req, view, issue)
