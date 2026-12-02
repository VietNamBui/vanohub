# SPDX-License-Identifier: MIT

import contextlib
import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

if importlib.util.find_spec("cvat_ext") is None:
    _BACKEND_DIR = str(Path(__file__).resolve().parents[2])
    if _BACKEND_DIR not in sys.path:
        sys.path.insert(0, _BACKEND_DIR)

_HAS_CVAT = importlib.util.find_spec("cvat") is not None
if not _HAS_CVAT:
    from django.conf import settings as dj_settings

    if not dj_settings.configured:
        dj_settings.configure(
            ISSUE_GATE_ENABLED=False,
            ISSUE_GATE_TAXONOMY_PATH=None,
            ISSUE_GATE_JOB_TAXONOMY_FILE=None,
            ISSUE_GATE_UNTYPED_POLICY="block",
            QC_DEFAULT_CONFIG_PATH=None,
            CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}},
        )

from cvat_ext.defect_matrix import evaluate_s0_deleted_prelabels, plan_auto_issue_sync  # noqa: E402
from cvat_ext.preqc import ingest_pre_labels_and_qc  # noqa: E402


class TestPreQcIngestion(unittest.TestCase):
    def setUp(self):
        self._stack = contextlib.ExitStack()
        if not _HAS_CVAT:
            cvat_mod = types.ModuleType("cvat")
            apps_mod = types.ModuleType("cvat.apps")
            engine_mod = types.ModuleType("cvat.apps.engine")
            models = types.ModuleType("cvat.apps.engine.models")
            models.Job = MagicMock()
            models.Issue = MagicMock()
            models.Comment = MagicMock()
            cvat_mod.apps = apps_mod
            apps_mod.engine = engine_mod
            engine_mod.models = models
            mods = {
                "cvat": cvat_mod,
                "cvat.apps": apps_mod,
                "cvat.apps.engine": engine_mod,
                "cvat.apps.engine.models": models,
            }
            self._stack.enter_context(patch.dict(sys.modules, mods))
        self._stack.enter_context(patch("cvat_ext.preqc.transaction.atomic", contextlib.nullcontext))
        self._stack.enter_context(patch("cvat_ext.preqc.append_qc_event"))

    def tearDown(self):
        self._stack.close()
    def test_preqc_plan_reconciliation_recognizes_preqc_ref(self):
        # A preqc issue was created during pre-labelling on track 10
        existing_preqc = [
            (
                MagicMock(frame=5, position=[0.0] * 16),
                "preqc:E3:t10:yaw_jump",
                "open",
                "major",
                "GEO-HDG",
                (5, 5),
            )
        ]

        # Annotator fixed the yaw jump on track 10, so active violations has 0 findings for track 10
        violations = []
        evaluated = ["yaw_jump", "angular_jerk_9dof"]

        plan = plan_auto_issue_sync(
            violations,
            existing_preqc,
            evaluated,
            is_qc=False,
            can_address=True,
        )

        # The preqc issue MUST be planned as fixed (annotator marks [ADDRESSED])
        self.assertEqual(len(plan["fixed"]), 1)
        self.assertEqual(len(plan["create"]), 0)

    def test_preqc_pipeline_hold_identification(self):
        findings = [
            {
                "code": "FMT-NAN",
                "category": "FMT",
                "severity": "critical",
                "track_id": 1,
                "frame": 0,
                "message": "NaN cuboid dimensions",
                "sub_key": "nan_dims",
                "target": "t1",
            }
        ]

        with patch("cvat.apps.engine.models.Job.objects.select_related") as mock_sel:
            mock_job = MagicMock(id=99)
            mock_sel.return_value.get.return_value = mock_job
            with patch("cvat_ext.preqc.read_snapshot", return_value={"rows": []}):
                with patch("cvat_ext.preqc.evaluate_job_qc_rules", return_value={"violations": []}):
                    res = ingest_pre_labels_and_qc(
                        99,
                        MagicMock(id=1),
                        external_findings=findings,
                        capture_s0=False,
                        auto_file_issues=False,
                    )
                    self.assertEqual(res["gate_status"], "PIPELINE_HOLD")
                    self.assertEqual(len(res["pipeline_hold_reasons"]), 1)
                    self.assertIn("FMT-NAN", res["pipeline_hold_reasons"][0])

    def test_preqc_ingests_six_core_defect_categories(self):
        """Verifies prelabelling tools capture:
        1. Size inconsistencies (TRK-SIZE scale jitter, GEO-SIZE bounds)
        2. Hard-to-see cuboids (EXI-MISS cluster, EXI-EXTRA sparse phantom)
        3. Headings (GEO-HDG QD-010 X-forward, YAW-INVERSION-180)
        4. Sudden yaws (TRK-JUMP yaw jump)
        5. Overlapping tracks (EXI-DUP duplicate cuboids)
        6. Road surface clipping (GEO-GND ground ring floating/penetration)
        """
        eval_violations = [
            # 1. Size inconsistencies
            {
                "code": "TRK-SIZE",
                "legacy_code": "TRK-SIZE",
                "category": "E6",
                "severity": "major",
                "track_id": 1,
                "shape_id": None,
                "frame": 2,
                "frames": [2, 3],
                "message": "Track scale jitter: frame dimensions deviate 18% from median",
                "ref_key": "auto:TRK-SIZE:t1:scale_jitter",
                "position": [0.0] * 16,
                "params": {"drift_pct": "18.0%", "patch_action": "LOCK_MEDIAN_DIMS"},
                "proposal": {"action": "LOCK_MEDIAN_DIMS", "new_dims": [4.5, 1.9, 1.6]},
            },
            {
                "code": "GEO-SIZE",
                "legacy_code": "GEO-SIZE",
                "category": "E3",
                "severity": "major",
                "track_id": 2,
                "shape_id": None,
                "frame": 0,
                "frames": [0],
                "message": "Box L is too high (7.20m > max 6.50m) for car",
                "ref_key": "auto:GEO-SIZE:t2:size_bounds",
                "position": [0.0] * 16,
                "params": {"L": "7.20m", "prior_L": "2.20..6.50m"},
                "proposal": None,
            },
            # 2. Hard to see cuboids
            {
                "code": "EXI-MISS",
                "legacy_code": "EXI-MISS",
                "category": "E1",
                "severity": "minor",
                "track_id": None,
                "shape_id": None,
                "frame": 4,
                "frames": [4, 5, 6],
                "message": "Possible missed object: unlabeled car-sized cluster (~42 pts, 4.2x1.8x1.5m)",
                "ref_key": "auto:EXI-MISS:w10_5:exi_miss",
                "position": [10.0, 5.0, 0.0] + [0.0] * 13,
                "params": {"cluster_pts": "42", "range_m": "11.2m"},
                "proposal": None,
            },
            {
                "code": "EXI-EXTRA",
                "legacy_code": "EXI-EXTRA",
                "category": "E1",
                "severity": "major",
                "track_id": 3,
                "shape_id": None,
                "frame": 8,
                "frames": [8, 9, 10, 11, 12, 13],
                "message": "Phantom cuboid: object has 0 < 3 points for 6 frames",
                "ref_key": "auto:EXI-EXTRA:t3:phantom",
                "position": [0.0] * 16,
                "params": {"points_in_box": "0", "min_points": "3"},
                "proposal": None,
            },
            # 3. Headings
            {
                "code": "GEO-HDG",
                "legacy_code": "GEO-HDG",
                "category": "E3",
                "severity": "major",
                "track_id": 4,
                "shape_id": None,
                "frame": 1,
                "frames": [1],
                "message": "Vehicle orientation violation: forward length (1.90m) < lateral width (4.50m)",
                "ref_key": "auto:GEO-HDG:t4:x_forward",
                "position": [0.0] * 16,
                "params": {"dx": "1.90m", "dy": "4.50m", "patch_action": "SWAP_LENGTH_WIDTH_AND_TURN_90"},
                "proposal": {"action": "SWAP_LENGTH_WIDTH_AND_TURN_90", "turn_sign": 1},
            },
            # 4. Sudden yaws
            {
                "code": "TRK-JUMP",
                "legacy_code": "TRK-JUMP",
                "category": "E6",
                "severity": "major",
                "track_id": 5,
                "shape_id": None,
                "frame": 3,
                "frames": [3],
                "message": "Keyframe yaw jump: heading changed 52.4° in 1 frames (exceeds 20.0° threshold)",
                "ref_key": "auto:TRK-JUMP:t5:yaw_jump",
                "position": [0.0] * 16,
                "params": {"yaw_delta_deg": "52.4deg", "max_yaw_deg": "20.0deg"},
                "proposal": None,
            },
            # 5. Overlapping tracks
            {
                "code": "EXI-DUP",
                "legacy_code": "EXI-DUP",
                "category": "E1",
                "severity": "major",
                "track_id": 6,
                "shape_id": None,
                "frame": 0,
                "frames": [0],
                "message": "Duplicate or overlapping 3D cuboid with #7 (center dist 0.22m) on frame 0",
                "ref_key": "auto:EXI-DUP:t6:dup",
                "position": [0.0] * 16,
                "params": {"overlap_with": "#7", "center_dist_m": "0.22m"},
                "proposal": None,
            },
            # 6. Road surface clipping
            {
                "code": "GEO-GND",
                "legacy_code": "GEO-GND",
                "category": "E3",
                "severity": "major",
                "track_id": 8,
                "shape_id": None,
                "frame": 0,
                "frames": [0, 1, 2],
                "message": "Track 8 sinks 0.38 m relative to the local ground (median over 3 frames at ~12 m)",
                "ref_key": "auto:GEO-GND:t8:ground_ring_penetration",
                "position": [0.0] * 16,
                "params": {"clearance_m": "-0.38m", "limit_m": "0.20m", "patch_action": "SNAP_TO_GROUND"},
                "proposal": {"action": "SNAP_TO_GROUND", "offset_z": 0.38},
            },
        ]

        with patch("cvat.apps.engine.models.Job.objects.select_related") as mock_sel:
            mock_job = MagicMock(id=101)
            mock_job.issues.prefetch_related.return_value.all.return_value = []
            mock_sel.return_value.get.return_value = mock_job
            with patch("cvat_ext.preqc.read_snapshot", return_value={"rows": []}):
                with patch("cvat_ext.preqc.evaluate_job_qc_rules", return_value={"violations": eval_violations}):
                    with patch("cvat.apps.engine.models.Issue.objects.create") as mock_create_issue:
                        mock_create_issue.side_effect = lambda **kwargs: MagicMock(id=1000 + mock_create_issue.call_count)
                        with patch("cvat.apps.engine.models.Comment.objects.create") as mock_create_comment:
                            res = ingest_pre_labels_and_qc(
                                101,
                                MagicMock(id=1),
                                capture_s0=False,
                                auto_file_issues=True,
                            )
                            self.assertEqual(res["gate_status"], "REWORK")
                            self.assertEqual(res["violations_count"], 8)
                            self.assertEqual(res["created_issues_count"], 8)
                            self.assertEqual(mock_create_issue.call_count, 8)
                            self.assertEqual(mock_create_comment.call_count, 8)

                            # Verify ref_keys were properly namespaced under preqc:
                            messages = [call.kwargs["message"] for call in mock_create_comment.call_args_list]
                            self.assertTrue(any("[REF:preqc:TRK-SIZE:t1:scale_jitter]" in m for m in messages))
                            self.assertTrue(any("[REF:preqc:GEO-SIZE:t2:size_bounds]" in m for m in messages))
                            self.assertTrue(any("[REF:preqc:EXI-MISS:w10_5:exi_miss]" in m for m in messages))
                            self.assertTrue(any("[REF:preqc:EXI-EXTRA:t3:phantom]" in m for m in messages))
                            self.assertTrue(any("[REF:preqc:GEO-HDG:t4:x_forward]" in m for m in messages))
                            self.assertTrue(any("[REF:preqc:TRK-JUMP:t5:yaw_jump]" in m for m in messages))
                            self.assertTrue(any("[REF:preqc:EXI-DUP:t6:dup]" in m for m in messages))
                            self.assertTrue(any("[REF:preqc:GEO-GND:t8:ground_ring_penetration]" in m for m in messages))

                            # Verify proposals have "(suggested fix available)"
                            scale_msg = next(m for m in messages if "t1:scale_jitter" in m)
                            self.assertIn("(suggested fix available)", scale_msg)
                            gnd_msg = next(m for m in messages if "t8:ground_ring_penetration" in m)
                            self.assertIn("(suggested fix available)", gnd_msg)
                            hdg_msg = next(m for m in messages if "t4:x_forward" in m)
                            self.assertIn("(suggested fix available)", hdg_msg)
                            # Track-bound auto/preqc issues must NOT narrow to [FRAMES:a-b], whereas unbound EXI-MISS keeps span
                            self.assertNotIn("[FRAMES:", scale_msg)
                            self.assertNotIn("[FRAMES:", gnd_msg)
                            miss_msg = next(m for m in messages if "exi_miss" in m)
                            self.assertIn("[FRAMES:4-6]", miss_msg)

    def test_s0_prelabel_delete_to_pass_and_dispute_reconciliation(self):
        """Verifies S0 pre-labels emit 0 deletions when intact, flag deleted tracks/shapes when wiped,
        respect Annotator Disputes on ghosts, and resolve once restored within 3.0m XY."""
        from types import SimpleNamespace
        from cvat_ext.defect_matrix import is_issue_disputed

        s0_rows = [
            {
                "kind": "track",
                "id": 50,
                "label": "truck",
                "shapes": [
                    {"frame": 0, "points": [14.0, -2.0, 1.4, 0.0, 0.0, 0.0, 8.5, 2.5, 2.9], "outside": False},
                    {"frame": 3, "points": [17.0, -2.0, 1.4, 0.0, 0.0, 0.0, 8.5, 2.5, 2.9], "outside": False},
                ],
            }
        ]
        # Intact at S0 capture time -> 0 violations
        intact_cuboids = {
            f: [(50, [14.0 + f, -2.0, 1.4, 0.0, 0.0, 0.0, 8.5, 2.5, 2.9])] for f in range(4)
        }
        self.assertEqual(
            evaluate_s0_deleted_prelabels(s0_rows, intact_cuboids, start_frame=0, stop_frame=3),
            [],
        )

        # Annotator deletes track 50 -> emits major E1 / EXI-MISS violation
        deleted_viols = evaluate_s0_deleted_prelabels(s0_rows, {}, start_frame=0, stop_frame=3)
        self.assertEqual(len(deleted_viols), 1)
        v = deleted_viols[0]
        self.assertEqual(v["ref_key"], "auto:s0_deleted:track_50")
        self.assertEqual(v["code"], "E1")
        self.assertEqual(v["params"]["sub_code"], "EXI-MISS")
        self.assertEqual(v["severity"], "major")

        # Planner creates issue on first run
        p_create = plan_auto_issue_sync(deleted_viols, [], {"s0_deleted"}, is_qc=False)
        self.assertEqual(len(p_create["create"]), 1)

        # Disputed issue stays addressed (not reopened); fake fix is reopened
        disputed_iss = SimpleNamespace(
            id=201,
            frame=0,
            resolved=False,
            position=v["position"],
            comments=[
                SimpleNamespace(id=1, message=f"[E1][major][REF:{v['ref_key']}] {v['message']}"),
                SimpleNamespace(id=2, message="[ADDRESSED] Dispute: Ghost radar return"),
            ],
        )
        self.assertTrue(is_issue_disputed(disputed_iss))
        p_disp = plan_auto_issue_sync(
            deleted_viols,
            [(disputed_iss, v["ref_key"], "addressed", "major", "E1", (0, 3))],
            {"s0_deleted"},
            is_qc=False,
        )
        self.assertEqual(p_disp["reopen"], [])

        # Restored cuboid within 3.0m XY resolves open auto:s0_deleted issue
        open_iss = SimpleNamespace(
            id=202,
            frame=0,
            resolved=False,
            position=v["position"],
            comments=[SimpleNamespace(id=1, message=f"[E1][major][REF:{v['ref_key']}] {v['message']}")],
        )
        restored_cuboids = {2: [(88, [16.0, 0.5, 1.4, 0.0, 0.0, 0.0, 8.5, 2.5, 2.9])]}  # 2.5m XY <= 3.0m
        self.assertEqual(
            evaluate_s0_deleted_prelabels(s0_rows, restored_cuboids, start_frame=0, stop_frame=3),
            [],
        )
        p_fixed = plan_auto_issue_sync(
            [],
            [(open_iss, v["ref_key"], "open", "major", "E1", (0, 3))],
            {"s0_deleted"},
            is_qc=True,
        )
        self.assertEqual(p_fixed["fixed"], [open_iss])

    def test_multiclass_missed_object_violations_for_vru_and_heavy_machinery(self):
        """Verifies Tier-1 missed_object_violation emits EXI-MISS candidates for VRU and heavy machinery
        while rejecting floating roof/tree clusters."""
        from cvat_ext.core_3d.checker_9dof import Finding9DOF, FindingComponent, FindingRoute
        from cvat_ext.tier1_bridge import missed_object_violation
        from cvat_ext.tier1_calibration import load_calibration

        calib = load_calibration()
        gate = (calib.get("missed_objects") or {}).get("gate") if calib else None

        def _cluster(dims, cs):
            return Finding9DOF(
                finding_id="f_drop",
                track_id=None,
                component=FindingComponent.OBSERVABILITY,
                rule_id="G05",
                finding_type="UNLABELED_FOREGROUND_CLUSTER",
                severity="WARNING",
                frames=(2, 5),
                message="cluster",
                measurements={
                    "centroid_sensor_m": list(cs),
                    "centroid_world_m": list(cs),
                    "median_dims_m": list(dims),
                    "frames": [2, 3, 4, 5],
                    "mean_points": 85.0,
                },
                thresholds={},
                route=FindingRoute.REVIEWER,
            )

        v_ped = missed_object_violation(_cluster([0.65, 0.55, 1.70], [10.0, -2.5, 0.85]), gate, calibrated=True)
        self.assertIsNotNone(v_ped)
        self.assertEqual(v_ped["legacy_code"], "EXI-MISS")

        v_excavator = missed_object_violation(_cluster([8.5, 3.4, 3.8], [22.0, 4.0, 2.0]), gate, calibrated=True)
        self.assertIsNotNone(v_excavator)
        self.assertEqual(v_excavator["legacy_code"], "EXI-MISS")

        # Floating canopy (cs[2] - H/2 = 3.1 - 1.3 = 1.8 > 1.2) rejected
        v_tree = missed_object_violation(_cluster([5.5, 3.0, 2.6], [16.0, 3.0, 3.1]), gate, calibrated=True)
        self.assertIsNone(v_tree)

    def test_preqc_switch_case_runner_dispatch_and_error_taxonomy_mapping(self):
        """Verifies Tien QC switch-case dispatcher (`demo`, `builtin_script`, `custom_tool`, `external_findings`)
        and ErrorTaxonomy preliminary evaluation normalization."""
        demo_violations = [
            {
                "code": "GEO-HDG",
                "legacy_code": "GEO-HDG",
                "finding_type": "QD010_AXIS_SWAP",
                "severity": "critical",
                "track_id": 11,
                "frame": 2,
                "frames": [2],
                "message": "Heading rotated 90 deg",
                "ref_key": "auto:GEO-HDG:t11:axis_swap",
                "position": [0.0] * 16,
                "params": {"yaw_offset_deg": 90.0},
            }
        ]
        with patch("cvat.apps.engine.models.Job.objects.select_related") as mock_sel:
            mock_job = MagicMock(id=202)
            mock_job.issues.prefetch_related.return_value.all.return_value = []
            mock_sel.return_value.get.return_value = mock_job

            # 1. demo runner
            with (
                patch("cvat_ext.preqc.read_snapshot", return_value={"rows": []}),
                patch("cvat_ext.preqc.evaluate_job_qc_rules", return_value={"violations": demo_violations}),
                patch("cvat.apps.engine.models.Issue.objects.create", side_effect=lambda **kw: MagicMock(id=5001)),
                patch("cvat.apps.engine.models.Comment.objects.create"),
            ):
                res_demo = ingest_pre_labels_and_qc(
                    202,
                    MagicMock(id=2, username="l1_qc"),
                    capture_s0=False,
                    auto_file_issues=True,
                    runner="demo",
                )
            self.assertEqual(res_demo["runner"], "demo")
            self.assertEqual(res_demo["gate_status"], "REWORK")
            self.assertEqual(res_demo["preliminary_eval"]["by_code"].get("GEO-HDG"), 1)
            self.assertEqual(res_demo["dispatch"]["mode"], "auto_demo_preliminary")

            # 2. builtin_script runner
            with (
                patch("cvat_ext.preqc.read_snapshot", return_value={"rows": []}),
                patch("cvat_ext.preqc.evaluate_job_qc_rules", return_value={"violations": demo_violations}),
            ):
                res_script = ingest_pre_labels_and_qc(
                    202,
                    MagicMock(id=2, username="l1_qc"),
                    capture_s0=False,
                    auto_file_issues=False,
                    runner="builtin_script",
                )
            self.assertEqual(res_script["runner"], "builtin_script")
            self.assertEqual(res_script["dispatch"]["mode"], "tier1_9dof_plus_rules")
            self.assertEqual(res_script["violations_count"], 1)

            # 3. custom_tool runner plugs in registered Pre-QC script/tool and normalizes via ErrorTaxonomy
            fake_tool_findings = [
                {
                    "finding_type": "UNLABELED_FOREGROUND_CLUSTER",
                    "track_id": None,
                    "frame": 5,
                    "frames": [5, 6],
                    "message": "Missed pedestrian cluster at 14m",
                    "params": {"range_m": "14.0m"},
                }
            ]
            with (
                patch("cvat_ext.preqc.read_snapshot", return_value={"rows": []}),
                patch("cvat_ext.integrations.resolve_custom_tool", return_value=("tool-preqc-1", {"slug": "lidar_preqc"})),
                patch(
                    "cvat_ext.integrations.execute_custom_tool_for_job",
                    return_value={"status": "completed", "findings": fake_tool_findings},
                ),
            ):
                res_tool = ingest_pre_labels_and_qc(
                    202,
                    MagicMock(id=2, username="l1_qc"),
                    capture_s0=False,
                    auto_file_issues=False,
                    runner="custom_tool",
                    tool_slug="lidar_preqc",
                )
            self.assertEqual(res_tool["runner"], "custom_tool")
            self.assertEqual(res_tool["violations_count"], 1)
            self.assertEqual(res_tool["preliminary_eval"]["by_code"].get("EXI-MISS"), 1)

            # 4. external_findings runner normalizes pushed findings via ErrorTaxonomy
            with patch("cvat_ext.preqc.read_snapshot", return_value={"rows": []}):
                res_ext = ingest_pre_labels_and_qc(
                    202,
                    MagicMock(id=2, username="l1_qc"),
                    capture_s0=False,
                    auto_file_issues=False,
                    runner="external_findings",
                    external_findings=[
                        {
                            "finding_type": "GROUND_PENETRATION",
                            "track_id": 15,
                            "frame": 3,
                            "message": "Cuboid sinks 0.35m below ground",
                        }
                    ],
                )
            self.assertEqual(res_ext["runner"], "external_findings")
            self.assertEqual(res_ext["preliminary_eval"]["by_code"].get("GEO-GND"), 1)

            # 5. Invalid runner fails loudly
            with patch("cvat_ext.preqc.read_snapshot", return_value={"rows": []}):
                with self.assertRaises(ValueError):
                    ingest_pre_labels_and_qc(
                        202,
                        MagicMock(id=2, username="l1_qc"),
                        capture_s0=False,
                        runner="unknown_runner_xyz",
                    )


if __name__ == "__main__":
    unittest.main()
