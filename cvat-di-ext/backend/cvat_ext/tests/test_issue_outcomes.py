# SPDX-License-Identifier: MIT
# pyright: reportMissingImports=false, reportMissingModuleSource=false, reportOptionalSubscript=false
"""Host-only: issue outcome verdicts and snapshot storage. No DB, never touches a live stack.

    python3 -I -m unittest cvat_ext.tests.test_issue_outcomes
"""

import copy
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

if importlib.util.find_spec("cvat_ext") is None:
    _BACKEND_DIR = str(Path(__file__).resolve().parents[2])
    if _BACKEND_DIR not in sys.path:
        sys.path.insert(0, _BACKEND_DIR)

from cvat_ext.issue_outcomes import (
    SnapshotIndex,
    _index_rows_by_track_frame,
    classify,
    compute_four_pillars,
    extract_defect_code,
    extract_frames_span,
    is_missing_object_issue,
    is_qc_fixed_issue,
    issue_source,
    object_change,
    pick_baseline,
    summarize,
)
from cvat_ext import qc_event_log


def box(frame, x, y=0.0, *, rz=0.0, dx=4.5, dy=1.9, dz=1.6, outside=False):
    return {"frame": frame, "points": [x, y, 0.8, 0, 0, rz, dx, dy, dz], "outside": outside}


def track(tid, shapes, label="car"):
    return {"kind": "track", "id": tid, "label": label, "shapes": shapes}


S0 = [track(1, [box(0, 10.0), box(9, 14.5)]), track(2, [box(0, 30.0, 5.0), box(9, 30.0, 5.0)])]


def edited(fn):
    rows = copy.deepcopy(S0)
    fn(rows)
    return rows


class ObjectChangeTests(unittest.TestCase):
    def setUp(self):
        self.base = SnapshotIndex(S0)

    def test_untouched_object_is_unchanged(self):
        r = object_change(self.base, SnapshotIndex(copy.deepcopy(S0)), 0, [10.0, 0.0, 0.8])
        self.assertEqual(r["status"], "unchanged")

    def test_resized_object_is_changed(self):
        def f(rows):
            rows[0]["shapes"][0]["points"][6] = 5.5
        r = object_change(self.base, SnapshotIndex(edited(f)), 0, [10.0, 0.0, 0.8])
        self.assertEqual(r["status"], "changed")
        self.assertTrue(r["changes"]["size"])

    def test_flipped_heading_is_changed(self):
        def f(rows):
            rows[0]["shapes"][0]["points"][5] = 3.14159
        r = object_change(self.base, SnapshotIndex(edited(f)), 0, [10.0, 0.0, 0.8])
        self.assertTrue(r["changes"]["yaw"])

    def test_track_recreated_with_new_id_is_still_matched(self):
        """CVAT re-creates track rows on save: matching must not rely on IDs."""
        def f(rows):
            rows[0]["id"] = 999
        r = object_change(self.base, SnapshotIndex(edited(f)), 0, [10.0, 0.0, 0.8])
        self.assertEqual(r["status"], "unchanged")

    def test_deleted_object(self):
        r = object_change(self.base, SnapshotIndex([S0[1]]), 0, [10.0, 0.0, 0.8])
        self.assertEqual(r["status"], "deleted")

    def test_position_off_any_box_is_no_object(self):
        r = object_change(self.base, SnapshotIndex(S0), 0, [60.0, 40.0, 0.8])
        self.assertEqual(r["status"], "no_object")

    def test_missing_object_then_added(self):
        later = S0 + [track(3, [box(0, 50.0, 10.0)])]
        r = object_change(self.base, SnapshotIndex(later), 0, [50.2, 10.1, 0.8], missing_object=True)
        self.assertEqual(r["status"], "added")

    def test_missing_object_still_missing(self):
        r = object_change(self.base, SnapshotIndex(S0), 0, [50.2, 10.1, 0.8], missing_object=True)
        self.assertEqual(r["status"], "still_missing")

    def test_attribute_only_edit_is_detected_as_changed_not_rubber_stamped(self):
        s0_with_attr = copy.deepcopy(S0)
        s0_with_attr[0]["attributes"] = {"parked": "true"}
        s0_with_attr[0]["shapes"][0]["attributes"] = {"activity": "stopped"}

        s1_with_attr = copy.deepcopy(s0_with_attr)
        s1_with_attr[0]["shapes"][0]["attributes"] = {"activity": "moving"}

        r = object_change(
            SnapshotIndex(s0_with_attr),
            SnapshotIndex(s1_with_attr),
            0,
            [10.0, 0.0, 0.8],
        )
        self.assertEqual(r["status"], "changed")
        self.assertTrue(r["changes"]["attr"])
        self.assertFalse(r["changes"]["center"])
        self.assertEqual(classify("addressed", r["status"]), "fixed_pending_qc")

        # Interpolated frames between keyframes (0..9) also inherit the keyframe attribute change
        r_interp = object_change(
            SnapshotIndex(s0_with_attr),
            SnapshotIndex(s1_with_attr),
            4,
            [12.0, 0.0, 0.8],
        )
        self.assertEqual(r_interp["status"], "changed")
        self.assertTrue(r_interp["changes"]["attr"])


class VerdictTests(unittest.TestCase):
    def test_matrix(self):
        cases = {
            ("resolved", "changed"): "tp",
            ("resolved", "added"): "tp",
            ("resolved", "unchanged"): "resolved_unchanged",
            ("not-an-issue", "changed"): "fp",
            ("not-an-issue", "unchanged"): "fp",
            ("addressed", "changed"): "fixed_pending_qc",
            ("addressed", "unchanged"): "rubber_stamp_suspect",
            ("addressed", "still_missing"): "rubber_stamp_suspect",
            ("open", "changed"): "changed_unmarked",
            ("open", "unchanged"): "pending",
            ("open", None): "no_baseline",
            ("resolved", "no_object"): "unmatched",
        }
        for (life, ch), want in cases.items():
            self.assertEqual(classify(life, ch), want, (life, ch))

    def test_interaction_alone_is_never_a_tp(self):
        """The user's first rule ("annotator interacted = TP") fails under the gate."""
        self.assertNotEqual(classify("addressed", "unchanged"), "tp")
        self.assertNotEqual(classify("resolved", "unchanged"), "tp")

    def test_precision_excludes_unknowns(self):
        outs = [
            {"source": "auto", "verdict": "tp"},
            {"source": "auto", "verdict": "tp"},
            {"source": "auto", "verdict": "fp"},
            {"source": "auto", "verdict": "pending"},
            {"source": "manual", "verdict": "rubber_stamp_suspect"},
        ]
        s = summarize(outs)
        self.assertAlmostEqual(s["auto"]["precision"], 2 / 3, places=4)
        self.assertIsNone(s["manual"]["precision"])
        self.assertEqual(s["manual"]["rubber_stamp_suspects"], 1)
        self.assertEqual(s["all"]["decided"], 3)


class SourceAndBaselineTests(unittest.TestCase):
    def test_sources(self):
        self.assertEqual(issue_source("[E6][major][REF:auto:E6:t1:dimension_jitter] x"), "auto")
        self.assertEqual(issue_source("[GEO-HDG][major][REF:prelabel:42] x"), "ext:prelabel")
        self.assertEqual(issue_source("[GEO-HDG][major] flipped"), "manual")
        self.assertEqual(issue_source("Wrong position"), "manual")

    def test_missing_object_detection(self):
        self.assertTrue(is_missing_object_issue("[EXI-MISS][major] car"))
        self.assertTrue(is_missing_object_issue("[E1][minor][REF:auto:E1:w3_4:exi_miss] c"))
        self.assertFalse(is_missing_object_issue("[E1][major][REF:auto:E1:t2:dup] d"))

        # s0_deleted simplified-mode issues ([E1] + sub_code=EXI-MISS / :s0_deleted:) must be treated as missing_object:
        s0_del_msg = (
            "[E1][major][REF:auto:s0_deleted:track_1] Pre-label car (S0 #1) was deleted "
            "[PARAMS:class=car;s0_ref=track_1;sub_code=EXI-MISS] [FRAMES:0-9]"
        )
        self.assertTrue(is_missing_object_issue(s0_del_msg))
        base = SnapshotIndex(S0)
        # Leaving S0 track #1 deleted + marking [ADDRESSED] -> still_missing -> rubber_stamp_suspect
        ch_still_deleted = object_change(
            base, SnapshotIndex([S0[1]]), 0, [10.0, 0.0, 0.8], missing_object=is_missing_object_issue(s0_del_msg)
        )
        self.assertEqual(ch_still_deleted["status"], "still_missing")
        self.assertEqual(classify("addressed", ch_still_deleted["status"]), "rubber_stamp_suspect")
        # Restoring S0 track #1 at its original pose + marking [ADDRESSED] -> added -> fixed_pending_qc -> tp
        ch_restored = object_change(
            base, SnapshotIndex(copy.deepcopy(S0)), 0, [10.0, 0.0, 0.8], missing_object=is_missing_object_issue(s0_del_msg)
        )
        self.assertEqual(ch_restored["status"], "added")
        self.assertEqual(classify("addressed", ch_restored["status"]), "fixed_pending_qc")
        self.assertEqual(classify("resolved", ch_restored["status"]), "tp")

    def test_baseline_is_latest_snapshot_before_issue(self):
        snaps = {
            "S0": {"captured_at": "2026-11-01T10:00:00.000000+00:00"},
            "S1": {"captured_at": "2026-11-03T10:00:00.000000+00:00"},
        }
        self.assertEqual(pick_baseline(snaps, "2026-11-02T00:00:00.000000+00:00"), "S0")
        self.assertEqual(pick_baseline(snaps, "2026-11-04T00:00:00.000000+00:00"), "S1")
        self.assertIsNone(pick_baseline(snaps, "2026-10-30T00:00:00.000000+00:00"))


class SnapshotStorageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"CVAT_EXT_SNAPSHOT_ROOT": self.tmp.name})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_s0_is_write_once(self):
        from cvat_ext import snapshots as sn

        a = sn.write_snapshot(7, "S0", S0, {"trigger": "t1"}, overwrite=False)
        b = sn.write_snapshot(7, "S0", [], {"trigger": "t2"}, overwrite=False)
        self.assertIsNotNone(a)
        self.assertIsNone(b)
        self.assertEqual(sn.read_snapshot(7, "S0")["trigger"], "t1")
        self.assertEqual(len(sn.read_snapshot(7, "S0")["rows"]), 2)

    def test_s1_overwrites(self):
        from cvat_ext import snapshots as sn

        sn.write_snapshot(7, "S1", S0, {"trigger": "a"}, overwrite=True)
        sn.write_snapshot(7, "S1", S0[:1], {"trigger": "b"}, overwrite=True)
        self.assertEqual(sn.read_snapshot(7, "S1")["trigger"], "b")

    def test_tampered_snapshot_is_ignored(self):
        from cvat_ext import snapshots as sn

        sn.write_snapshot(7, "S0", S0, {}, overwrite=False)
        p = os.path.join(self.tmp.name, "job_7", "S0.json")
        with open(p, encoding="utf-8") as fh:
            data = json.load(fh)
        data["rows"][0]["shapes"][0]["points"][0] = 99.0
        with open(p, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        self.assertIsNone(sn.read_snapshot(7, "S0"))

    def test_no_temp_files_left(self):
        from cvat_ext import snapshots as sn

        sn.write_snapshot(7, "S0", S0, {}, overwrite=False)
        sn.write_snapshot(7, "S0", S0, {}, overwrite=False)
        self.assertEqual(sorted(os.listdir(os.path.join(self.tmp.name, "job_7"))), ["S0.json"])


class FourPillarsAndQcFixedTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"CVAT_EXT_LOG_ROOT": self.tmp.name})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_extract_frames_span_and_qc_fixed_marker(self):
        self.assertEqual(extract_frames_span("[EXI-MISS][major] Missing Car [FRAMES:10-40]"), (10, 40))
        self.assertEqual(extract_frames_span("[E6][major] Gap [FRAMES:25-12]"), (12, 25))
        self.assertIsNone(extract_frames_span("[GEO-HDG][major] Flipped"))
        self.assertTrue(is_qc_fixed_issue(["[GEO-HDG][minor] Flipped", "[QC-FIXED] Flipped 180 deg"]))
        self.assertFalse(is_qc_fixed_issue(["[GEO-HDG][minor] Flipped", "[ADDRESSED]"]))

    def test_qc_fixed_verdict_and_summary(self):
        self.assertEqual(classify("resolved", "changed", qc_fixed=True), "tp")
        outs = [
            {"source": "auto", "verdict": "tp"},
            {"source": "manual", "verdict": "tp", "qc_fixed": True},
            {"source": "auto", "verdict": "fp"},
        ]
        s = summarize(outs)
        self.assertEqual(s["all"]["qc_fixed_count"], 1)
        self.assertEqual(s["all"]["decided"], 3)
        self.assertAlmostEqual(s["all"]["precision"], 2 / 3, places=4)

    def test_multiframe_span_missing_and_edited_detection(self):
        base = SnapshotIndex(S0)
        later = copy.deepcopy(S0) + [track(3, [box(15, 50.0, 10.0)])]
        r_added = object_change(
            base, SnapshotIndex(later), 10, [50.1, 10.0, 0.8],
            missing_object=True, frames_span=(10, 20),
        )
        self.assertEqual(r_added["status"], "added")
        self.assertEqual(r_added["span_frame_matched"], 15)

        later_edit = copy.deepcopy(S0)
        later_edit[0]["shapes"][1]["points"][6] = 5.4
        r_changed = object_change(
            base, SnapshotIndex(later_edit), 0, [10.0, 0.0, 0.8],
            missing_object=False, frames_span=(0, 9),
        )
        self.assertEqual(r_changed["status"], "changed")
        self.assertGreaterEqual(r_changed["span_frame_matched"], 1)

    def test_compute_four_pillars_s0_s1_s2(self):
        s0_rows = [track(1, [box(0, 10.0, 0.0, rz=0.0, dx=4.5, dy=1.9, dz=1.6)])]
        s1_rows = [track(1, [box(0, 10.2, 0.0, rz=0.0, dx=4.5, dy=1.9, dz=1.6)])]
        s2_rows = [track(1, [box(0, 10.35, -0.05, rz=3.14159, dx=4.6, dy=1.95, dz=1.6)])]
        snaps = {
            "S0": {"rows": s0_rows},
            "S1": {"rows": s1_rows},
            "S2": {"rows": s2_rows},
        }
        outcomes = [{"verdict": "tp", "qc_fixed": True}, {"verdict": "rubber_stamp_suspect"}]
        pillars = compute_four_pillars(snaps, s2_rows, outcomes)

        self.assertEqual(pillars["reviewer_drift"]["qa_modified_boxes"], 1)
        self.assertAlmostEqual(pillars["reviewer_drift"]["mean_dL_m"], 0.1, places=3)
        self.assertEqual(pillars["annotator_tax"]["qc_fixed_issues_count"], 1)
        self.assertEqual(pillars["annotator_tax"]["rubber_stamp_suspects"], 1)
        self.assertGreater(pillars["annotator_tax"]["qa_rework_rate"], 0.0)
        self.assertEqual(
            pillars["annotator_tax"]["qa_rework_rate"],
            pillars["annotator_tax"]["qa_override_rate"],
        )
        self.assertTrue(pillars["annotator_tax"]["over_edit_warning"])
        self.assertTrue(pillars["annotator_tax"]["retrain_recommended"])
        self.assertGreater(pillars["annotator_tax"]["annotator_touch_rate"], 0.0)
        self.assertEqual(len(pillars["object_lineage"]), 1)
        self.assertEqual(len(pillars["prelabel_training_pairs"]), 1)
        self.assertAlmostEqual(pillars["prelabel_training_pairs"][0]["residual_9dof"][6], 0.1, places=3)

    def test_qc_event_log_append_and_read(self):
        ev1 = qc_event_log.append_qc_event(42, {
            "event_type": "issue_qc_fixed",
            "actor": "qa_user",
            "actor_role": "qa_reviewer",
            "issue_id": 101,
            "frame": 5,
            "code": "GEO-HDG",
        })
        self.assertIsNotNone(ev1)
        rows = qc_event_log.read_qc_events(42)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["event_type"], "issue_qc_fixed")
        self.assertEqual(rows[0]["issue_id"], 101)

        for idx in range(2, 12):
            qc_event_log.append_qc_event(42, {"event_type": "issue_resolved", "issue_id": 100 + idx})
        tail = qc_event_log.read_qc_events(42, limit=3)
        self.assertEqual([r["issue_id"] for r in tail], [109, 110, 111])

    def test_defect_axis_rubber_stamp_detection(self):
        base_rows = copy.deepcopy(S0)
        base_rows[0]["attributes"] = {"parked": "true"}
        base = SnapshotIndex(base_rows)

        # 1. Unrelated micro-nudge (15 cm center + attribute toggle) on GEO-HDG / GEO-YAW -> unchanged!
        nudged_rows = copy.deepcopy(base_rows)
        nudged_rows[0]["shapes"][0]["points"][0] = 10.15  # > 0.10m center threshold
        nudged_rows[0]["attributes"] = {"parked": "false"}
        for code in ("GEO-HDG", "GEO-YAW"):
            r_yaw = object_change(
                base, SnapshotIndex(nudged_rows), 0, [10.0, 0.0, 0.8], defect_code=code
            )
            self.assertEqual(r_yaw["status"], "unchanged", code)
            self.assertTrue(r_yaw["relevant_axis_unchanged"], code)
            self.assertEqual(r_yaw["required_axis"], "yaw")
            self.assertTrue(r_yaw["changes"]["center"])
            self.assertTrue(r_yaw["changes"]["attr"])
            self.assertFalse(r_yaw["changes"]["yaw"])
            self.assertEqual(classify("addressed", r_yaw["status"]), "rubber_stamp_suspect")

        # Flipping yaw satisfies GEO-HDG
        yaw_fixed = copy.deepcopy(base_rows)
        yaw_fixed[0]["shapes"][0]["points"][5] = 3.14159
        r_yaw_ok = object_change(
            base, SnapshotIndex(yaw_fixed), 0, [10.0, 0.0, 0.8], defect_code="GEO-HDG"
        )
        self.assertEqual(r_yaw_ok["status"], "changed")
        self.assertFalse(r_yaw_ok.get("relevant_axis_unchanged", False))

        # 2. Unrelated center/yaw edit on CLS-LABEL -> unchanged; label change -> changed
        r_cls_bad = object_change(
            base, SnapshotIndex(yaw_fixed), 0, [10.0, 0.0, 0.8], defect_code="CLS-LABEL"
        )
        self.assertEqual(r_cls_bad["status"], "unchanged")
        self.assertTrue(r_cls_bad["relevant_axis_unchanged"])
        self.assertEqual(r_cls_bad["required_axis"], "label")

        cls_fixed = copy.deepcopy(base_rows)
        cls_fixed[0]["label"] = "truck"
        r_cls_ok = object_change(
            base, SnapshotIndex(cls_fixed), 0, [10.0, 0.0, 0.8], defect_code="CLS-LABEL"
        )
        self.assertEqual(r_cls_ok["status"], "changed")

        # 3. Unrelated center/attr edit on GEO-SIZE / TRK-SIZE -> unchanged; resize -> changed
        for sz_code in ("GEO-SIZE", "TRK-SIZE"):
            r_sz_bad = object_change(
                base, SnapshotIndex(nudged_rows), 0, [10.0, 0.0, 0.8], defect_code=sz_code
            )
            self.assertEqual(r_sz_bad["status"], "unchanged", sz_code)
            self.assertTrue(r_sz_bad["relevant_axis_unchanged"], sz_code)
            self.assertEqual(r_sz_bad["required_axis"], "size")

        sz_fixed = copy.deepcopy(base_rows)
        sz_fixed[0]["shapes"][0]["points"][6] = 5.4
        r_sz_ok = object_change(
            base, SnapshotIndex(sz_fixed), 0, [10.0, 0.0, 0.8], defect_code="TRK-SIZE"
        )
        self.assertEqual(r_sz_ok["status"], "changed")

        # 4. Deleting the box still counts as deleted (not rubber-stamped)
        r_del = object_change(
            base, SnapshotIndex([base_rows[1]]), 0, [10.0, 0.0, 0.8], defect_code="GEO-HDG"
        )
        self.assertEqual(r_del["status"], "deleted")

        # 5. extract_defect_code resolves real format_params_tag semicolon wire format,
        #    [REF:...:<sub_key>] simplified auto-check format, and legacy JSON sub_code tags
        from cvat_ext.issue_domain import format_params_tag

        wire_params = format_params_tag({"sub_code": "GEO-HDG", "H": "3.10m"})
        self.assertIn("sub_code=GEO-HDG", wire_params)
        self.assertEqual(
            extract_defect_code(f"[E3][major][REF:auto:E3:t1:x] flipped{wire_params}"),
            "GEO-HDG",
        )
        self.assertEqual(
            extract_defect_code("[E3][major][REF:auto:E3:t1:heading_flipped] flipped"),
            "GEO-HDG",
        )
        self.assertEqual(
            extract_defect_code("[E3][major][REF:auto:E3:t1:max_distance] too far"),
            "GEO-POS",
        )
        # Non-yaw E3 (GEO-POS) fixed via center shift must count as changed, NOT rubber_stamp_suspect!
        r_pos_ok = object_change(
            base,
            SnapshotIndex(nudged_rows),
            0,
            [10.0, 0.0, 0.8],
            defect_code=extract_defect_code("[E3][major][REF:auto:E3:t1:max_distance] too far"),
        )
        self.assertEqual(r_pos_ok["status"], "changed")
        self.assertEqual(extract_defect_code("[GEO-HDG][major] flipped"), "GEO-HDG")
        self.assertEqual(
            extract_defect_code(
                '[E3][major][REF:auto:E3:t1:hdg] flipped [PARAMS:{"sub_code":"GEO-HDG"}]'
            ),
            "GEO-HDG",
        )

    def test_hungarian_relink_and_s3_escape_in_four_pillars(self):
        # Two adjacent cars in S1 (track 1 at x=10.0, track 2 at x=11.5) are deleted and redrawn
        # in S2 with swapped new DB IDs (track 98 near 11.5, track 99 near 10.0) within 2.0 m.
        s0_rows = [
            track(1, [box(0, 10.0, 0.0, dx=4.5)]),
            track(2, [box(0, 11.5, 0.0, dx=4.4)]),
        ]
        s1_rows = [
            track(1, [box(0, 10.1, 0.0, dx=4.5)]),
            track(2, [box(0, 11.5, 0.0, dx=4.4)]),
        ]
        s2_rows = [
            track(98, [box(0, 11.45, 0.05, dx=4.4)]),  # matches S1 track 2
            track(99, [box(0, 10.25, -0.05, dx=4.8)]),  # matches S1 track 1 (+0.3m L)
        ]
        # In S3, L2 tweaks track 98's length (+0.2m) and adds a missed pedestrian (track 200 > 2.0m away)
        s3_rows = [
            track(98, [box(0, 11.45, 0.05, dx=4.6)]),
            track(99, [box(0, 10.25, -0.05, dx=4.8)]),
            track(200, [box(0, 35.0, -4.0, dx=0.7, dy=0.7, dz=1.7)], label="pedestrian"),
        ]

        s1_idx = _index_rows_by_track_frame(s1_rows)
        s2_idx = _index_rows_by_track_frame(s2_rows, reference_idx=s1_idx)
        self.assertIn(("1", 0), s2_idx)
        self.assertIn(("2", 0), s2_idx)
        self.assertEqual(s2_idx[("1", 0)]["track_id"], 99)
        self.assertEqual(s2_idx[("2", 0)]["track_id"], 98)

        snaps = {
            "S0": {"rows": s0_rows, "user": "model"},
            "S1": {"rows": s1_rows, "user": "ann1"},
            "S2": {"rows": s2_rows, "user": "qc_l1"},
            "S3": {"rows": s3_rows, "user": "qc_l2"},
        }
        pillars = compute_four_pillars(snaps, s3_rows, [])
        self.assertEqual(pillars["reviewer_drift"]["qa_modified_boxes"], 2)
        self.assertEqual(pillars["reviewer_drift"]["qa_user"], "qc_l2")
        self.assertIsNotNone(pillars["s2_to_s3"])
        self.assertEqual(pillars["s2_to_s3"]["stage_pair"], "S2->S3")
        self.assertEqual(pillars["s2_to_s3"]["l2_modified_boxes"], 1)
        self.assertEqual(pillars["s2_to_s3"]["l2_added_boxes"], 1)
        self.assertEqual(pillars["s2_to_s3"]["l2_deleted_boxes"], 0)
        self.assertEqual(pillars["s2_to_s3"]["l1_escape_count"], 2)
        self.assertEqual(pillars["s2_to_s3"]["l1_user"], "qc_l1")
        self.assertEqual(pillars["s2_to_s3"]["l2_user"], "qc_l2")
        self.assertEqual(len(pillars["object_lineage"]), 3)
        lin_by_tid = {r["track_id"]: r for r in pillars["object_lineage"]}
        self.assertIsNotNone(lin_by_tid["1"]["s3_9dof"])
        self.assertIsNone(lin_by_tid["200"]["s2_9dof"])
        self.assertIsNotNone(lin_by_tid["200"]["s3_9dof"])

    def test_s3_snapshot_stage_and_lifecycle_signal(self):
        from cvat_ext import snapshots as sn

        snap_tmp = tempfile.TemporaryDirectory()
        self.addCleanup(snap_tmp.cleanup)
        with mock.patch.dict(
            os.environ,
            {"CVAT_EXT_SNAPSHOT_ROOT": snap_tmp.name, "CVAT_EXT_LOG_ROOT": self.tmp.name},
        ):
            self.assertEqual(sn.STAGES, ("S0", "S1", "S2", "S3"))
            sn.write_snapshot(91, "S0", S0, {"trigger": "pre"}, overwrite=False)

            fake_stage_choice = SimpleNamespace(
                ANNOTATION="annotation", VALIDATION="validation", ACCEPTANCE="acceptance"
            )
            fake_state_choice = SimpleNamespace(
                NEW="new", IN_PROGRESS="in progress", COMPLETED="completed", REJECTED="rejected"
            )
            fake_models = SimpleNamespace(
                StageChoice=fake_stage_choice, StateChoice=fake_state_choice, Job=mock.MagicMock()
            )
            need_cvat_stub = importlib.util.find_spec("cvat") is None
            mod_patches = (
                mock.patch.dict(
                    sys.modules,
                    {
                        "cvat": SimpleNamespace(),
                        "cvat.apps": SimpleNamespace(),
                        "cvat.apps.engine": SimpleNamespace(models=fake_models),
                        "cvat.apps.engine.models": fake_models,
                    },
                )
                if need_cvat_stub
                else mock.patch.dict(os.environ, {})
            )
            if need_cvat_stub:
                from django.conf import settings as dj_settings

                if not dj_settings.configured:
                    dj_settings.configure(ISSUE_GATE_ENABLED=True)

            with mod_patches, mock.patch.object(sn, "job_rows", side_effect=lambda j: j.mock_rows):
                from cvat_ext import apps as ext_apps

                seg = SimpleNamespace(task_id=55, task=SimpleNamespace(id=55, project_id=12))
                job_obj = SimpleNamespace(
                    pk=91,
                    id=91,
                    stage="annotation",
                    state="completed",
                    segment=seg,
                    mock_rows=copy.deepcopy(S0[:1]),
                )

                # 1. Submission -> S1 + job_submitted
                setattr(job_obj, ext_apps._OLD_JOB_STAGE_STATE_ATTR, ("annotation", "in progress"))
                setattr(job_obj, sn.JOB_STAGE_ACTOR_ATTR, SimpleNamespace(id=10, username="ann1"))
                setattr(job_obj, sn.JOB_STAGE_ACTOR_ROLE_ATTR, "annotator")
                ext_apps._capture_job_lifecycle_snapshot(None, job_obj)
                self.assertIsNotNone(sn.read_snapshot(91, "S1"))

                # 2. L1 Accept -> validation -> acceptance (new) captures S2 + job_accepted_l1
                job_obj.stage = "acceptance"
                job_obj.state = "new"
                job_obj.mock_rows = copy.deepcopy(S0)
                setattr(job_obj, ext_apps._OLD_JOB_STAGE_STATE_ATTR, ("validation", "in progress"))
                setattr(job_obj, sn.JOB_STAGE_ACTOR_ATTR, SimpleNamespace(id=20, username="l1_user"))
                setattr(job_obj, sn.JOB_STAGE_ACTOR_ROLE_ATTR, "l1_qc")
                ext_apps._capture_job_lifecycle_snapshot(None, job_obj)
                self.assertEqual(sn.read_snapshot(91, "S2")["user"], "l1_user")
                self.assertIsNone(sn.read_snapshot(91, "S3"))

                # 3. L2 Final Accept -> acceptance (new) -> acceptance (completed) captures S3, preserving S2!
                l3_rows = copy.deepcopy(S0)
                l3_rows[0]["shapes"][0]["points"][6] = 4.9
                job_obj.stage = "acceptance"
                job_obj.state = "completed"
                job_obj.mock_rows = l3_rows
                setattr(job_obj, ext_apps._OLD_JOB_STAGE_STATE_ATTR, ("acceptance", "new"))
                setattr(job_obj, sn.JOB_STAGE_ACTOR_ATTR, SimpleNamespace(id=30, username="l2_user"))
                setattr(job_obj, sn.JOB_STAGE_ACTOR_ROLE_ATTR, "l2_qc")
                ext_apps._capture_job_lifecycle_snapshot(None, job_obj)
                self.assertEqual(sn.read_snapshot(91, "S2")["user"], "l1_user")
                self.assertEqual(sn.read_snapshot(91, "S2")["rows"][0]["shapes"][0]["points"][6], 4.5)
                self.assertEqual(sn.read_snapshot(91, "S3")["user"], "l2_user")
                self.assertEqual(sn.read_snapshot(91, "S3")["trigger"], "l2_acceptance")
                self.assertEqual(sn.read_snapshot(91, "S3")["rows"][0]["shapes"][0]["points"][6], 4.9)

                # 4. Return for rework -> job_returned_for_rework
                job_obj.stage = "annotation"
                job_obj.state = "rejected"
                setattr(job_obj, ext_apps._OLD_JOB_STAGE_STATE_ATTR, ("validation", "in progress"))
                setattr(job_obj, sn.JOB_STAGE_ACTOR_ATTR, SimpleNamespace(id=20, username="l1_user"))
                setattr(job_obj, sn.JOB_STAGE_ACTOR_ROLE_ATTR, "l1_qc")
                ext_apps._capture_job_lifecycle_snapshot(None, job_obj)

                events = qc_event_log.read_qc_events(91)
                self.assertEqual(
                    [e["event_type"] for e in events],
                    [
                        "job_submitted",
                        "job_accepted_l1",
                        "job_completed_l2",
                        "job_returned_for_rework",
                    ],
                )
                self.assertEqual(events[1]["project_id"], 12)
                self.assertEqual(events[1]["task_id"], 55)
                self.assertEqual(events[1]["actor_role"], "l1_qc")
                self.assertEqual(events[1]["user_id"], 20)
                self.assertEqual(events[2]["actor_role"], "l2_qc")
                self.assertEqual(events[2]["user_id"], 30)


if importlib.util.find_spec("cvat") is not None:
    from rest_framework.exceptions import PermissionDenied as DrfPermissionDenied
    from cvat_ext import qc_event_log as _qcel
    from cvat_ext import snapshots as _sn
    from cvat_ext import views as _ext_views
    from cvat_ext.issue_gate import TaxonomyCode as _TaxCode

    class ViewSecurityAndStageTransitionTests(unittest.TestCase):
        def _fake_job(self, stage: str = "validation", state: str = "in progress") -> SimpleNamespace:
            seg = SimpleNamespace(task_id=55, task=SimpleNamespace(id=55, project_id=12))
            saved_calls: list[bool] = []
            job = SimpleNamespace(
                id=77,
                pk=77,
                stage=stage,
                state=state,
                status="validation",
                assignee_id=21,
                segment=seg,
                _saved=saved_calls,
            )
            job.save = lambda *a, **kw: saved_calls.append(True)
            return job

        def test_qc_events_post_enforces_client_namespace_and_server_identity(self):
            view = _ext_views.JobQcEventsView()
            job = self._fake_job(stage="annotation")
            req = SimpleNamespace(
                user=SimpleNamespace(id=42, username="real_ann"),
                data={
                    "event_type": "issue_created",
                    "user_id": 999,
                    "username": "spoofed_admin",
                    "actor_role": "dept_head",
                    "stage": "acceptance",
                    "project_id": 888,
                    "task_id": 777,
                    "code": "GEO-SIZE",
                },
            )
            with tempfile.TemporaryDirectory() as tmp, \
                    mock.patch.object(_qcel, "log_root", return_value=Path(tmp)), \
                    mock.patch.object(_ext_views, "_get_authorized_job", return_value=job), \
                    mock.patch.object(_ext_views, "resolve_user_qc_role", return_value="annotator"):
                resp = view.post(req, 77)
                self.assertEqual(resp.data["written_count"], 1)
                rec = resp.data["events"][0]
                self.assertEqual(rec["event_type"], "client_issue_created")
                self.assertEqual(rec["user_id"], 42)
                self.assertEqual(rec["username"], "real_ann")
                self.assertEqual(rec["actor_role"], "annotator")
                self.assertEqual(rec["stage"], "annotation")
                self.assertEqual(rec["project_id"], 12)
                self.assertEqual(rec["task_id"], 55)

        def test_qc_stage_transition_view_enforces_roles_and_sets_stage_actor(self):
            view = _ext_views.JobQcStageTransitionView()

            for forbidden_role in ("annotator", None):
                job = self._fake_job()
                req = SimpleNamespace(
                    user=SimpleNamespace(id=50, username=forbidden_role or "unassigned"),
                    data={"action": "return_for_rework"},
                )
                with mock.patch.object(_ext_views.transaction, "atomic", return_value=mock.MagicMock()), \
                        mock.patch.object(_ext_views, "_get_authorized_job", return_value=job), \
                        mock.patch.object(_ext_views, "resolve_user_qc_role", return_value=forbidden_role):
                    with self.assertRaises(DrfPermissionDenied):
                        view.post(req, 77)

            # L1 QC advances to l2_qc (stage="l2_qc")
            job_l1 = self._fake_job()
            l1_user = SimpleNamespace(id=21, username="l1_reviewer")
            with mock.patch.object(_ext_views.transaction, "atomic", return_value=mock.MagicMock()), \
                    mock.patch.object(_ext_views, "_get_authorized_job", return_value=job_l1), \
                    mock.patch.object(_ext_views, "resolve_user_qc_role", return_value="l1_qc"), \
                    mock.patch.object(_ext_views, "get_job_pipeline_step", return_value="l1_qc"), \
                    mock.patch.object(_ext_views, "user_is_senior_qc", return_value=False), \
                    mock.patch.object(_ext_views, "check_job_can_be_accepted") as gate_mock:
                resp = view.post(SimpleNamespace(user=l1_user, data={"action": "advance"}), 77)
                gate_mock.assert_called_once()
                self.assertEqual(resp.data["pipeline_step"], "l2_qc")
                self.assertEqual(resp.data["stage"], "l2_qc")
                self.assertEqual(resp.data["state"], "new")
                self.assertEqual(resp.data["work_state"], "new")
                self.assertIs(getattr(job_l1, _sn.JOB_STAGE_ACTOR_ATTR), l1_user)

                with self.assertRaises(DrfPermissionDenied):
                    view.post(SimpleNamespace(user=l1_user, data={"action": "accept_final"}), 77)

            # L2 QC advances from stage="l2_qc" to dept_head (stage="acceptance")
            job_l2 = self._fake_job(stage="l2_qc", state="new")
            l2_user = SimpleNamespace(id=31, username="l2_reviewer")
            with mock.patch.object(_ext_views.transaction, "atomic", return_value=mock.MagicMock()), \
                    mock.patch.object(_ext_views, "_get_authorized_job", return_value=job_l2), \
                    mock.patch.object(_ext_views, "resolve_user_qc_role", return_value="l2_qc"), \
                    mock.patch.object(_ext_views, "get_job_pipeline_step", return_value="l2_qc"), \
                    mock.patch.object(_ext_views, "user_is_senior_qc", return_value=True), \
                    mock.patch.object(_ext_views, "check_job_can_be_accepted") as gate_mock2:
                resp2 = view.post(SimpleNamespace(user=l2_user, data={"action": "advance"}), 77)
                gate_mock2.assert_called_once()
                self.assertEqual(resp2.data["pipeline_step"], "dept_head")
                self.assertEqual(resp2.data["stage"], "acceptance")
                self.assertEqual(resp2.data["state"], "new")
                self.assertEqual(resp2.data["work_state"], "new")
                self.assertIs(getattr(job_l2, _sn.JOB_STAGE_ACTOR_ATTR), l2_user)
                self.assertEqual(getattr(job_l2, _sn.JOB_STAGE_ACTOR_ROLE_ATTR), "l2_qc")

            # Dept Head does final completion
            job_dh = self._fake_job(stage="acceptance", state="in progress")
            dh_user = SimpleNamespace(id=41, username="dh_lead")
            with mock.patch.object(_ext_views.transaction, "atomic", return_value=mock.MagicMock()), \
                    mock.patch.object(_ext_views, "_get_authorized_job", return_value=job_dh), \
                    mock.patch.object(_ext_views, "resolve_user_qc_role", return_value="dept_head"), \
                    mock.patch.object(_ext_views, "user_is_senior_qc", return_value=True), \
                    mock.patch.object(_ext_views, "check_job_can_be_accepted") as gate_mock3, \
                    mock.patch.object(_ext_views, "get_job_pipeline_step", return_value="dept_head"):
                resp3 = view.post(SimpleNamespace(user=dh_user, data={"action": "advance"}), 77)
                gate_mock3.assert_called_once()
                self.assertEqual(resp3.data["pipeline_step"], "completed")
                self.assertEqual(resp3.data["stage"], "acceptance")
                self.assertEqual(resp3.data["state"], "completed")

        def test_senior_qc_gates_and_cls_unk_taxonomy_target_scope(self):
            job = self._fake_job()
            l1_req = SimpleNamespace(
                user=SimpleNamespace(id=21, username="l1_qc"),
                query_params={"job_id": "77"},
                data={"scale_tolerance_pct": 50},
            )
            with mock.patch.object(_ext_views, "_get_authorized_job", return_value=job), \
                    mock.patch.object(_ext_views, "user_is_job_qc", return_value=True), \
                    mock.patch.object(_ext_views, "user_is_senior_qc", return_value=False):
                with self.assertRaises(DrfPermissionDenied):
                    _ext_views.JobIssueClearView().post(l1_req, 77)
                with self.assertRaises(DrfPermissionDenied):
                    _ext_views.JobDefectMatrixThresholdsView().put(l1_req, 77)
                with self.assertRaises(DrfPermissionDenied):
                    _ext_views.IssueTaxonomyView().put(l1_req)

            fake_qs = mock.MagicMock()
            fake_qs.count.return_value = 4
            l2_req = SimpleNamespace(user=SimpleNamespace(id=31, username="l2_qc"), data={})
            with tempfile.TemporaryDirectory() as tmp, \
                    mock.patch.object(_qcel, "log_root", return_value=Path(tmp)), \
                    mock.patch.object(_ext_views, "_get_authorized_job", return_value=job), \
                    mock.patch.object(_ext_views, "user_is_job_qc", return_value=True), \
                    mock.patch.object(_ext_views, "user_is_senior_qc", return_value=True), \
                    mock.patch.object(_ext_views, "resolve_user_qc_role", return_value="l2_qc"), \
                    mock.patch.object(_ext_views.transaction, "atomic", return_value=mock.MagicMock()), \
                    mock.patch.object(_ext_views.models.Issue.objects, "filter", return_value=fake_qs):
                resp = _ext_views.JobIssueClearView().post(l2_req, 77)
                self.assertEqual(resp.data, {"job_id": 77, "deleted": 4})
                evs = _qcel.read_qc_events(77)
                self.assertEqual(len(evs), 1)
                self.assertEqual(evs[0]["event_type"], "job_issues_cleared")
                self.assertEqual(evs[0]["params"]["deleted"], 4)
                self.assertEqual(evs[0]["extra"]["deleted"], 4)
                self.assertEqual(evs[0]["actor_role"], "l2_qc")

            tax_payload = _ext_views._serialize_taxonomy_payload(
                {
                    "CLS-UNK": _TaxCode(
                        name="Unknown / Ambiguous Class",
                        category="CLS",
                        owner="escalation",
                        severity="major",
                    ),
                    "EXI-MISS": _TaxCode(
                        name="Missing Object",
                        category="EXI",
                        owner="annotator",
                        severity="major",
                    ),
                },
                job_id=77,
                can_flag=True,
            )
            by_code = {c["code"]: c for c in tax_payload["codes"]}
            self.assertEqual(by_code["CLS-UNK"]["target_scope"], "point_cloud")
            self.assertEqual(by_code["EXI-MISS"]["target_scope"], "point_cloud")

        def test_pipeline_roster_auto_routing_and_snapshot_audit_locks(self):
            from cvat_ext import apps as _ext_apps
            from cvat_ext.job_roster import clear_roster_cache
            from django.test import override_settings
            from rest_framework.exceptions import ValidationError as DrfValidationError

            roster_view = _ext_views.JobQcRosterView()
            trans_view = _ext_views.JobQcStageTransitionView()

            with tempfile.TemporaryDirectory() as tmp:
                roster_file = str(Path(tmp) / "roster.json")
                with override_settings(ISSUE_GATE_ENABLED=True, QC_ROLE_ROSTER_FILE=roster_file), \
                        mock.patch.object(_qcel, "log_root", return_value=Path(tmp)):
                    clear_roster_cache()
                    job = self._fake_job(stage="annotation", state="in progress")
                    job.assignee_id = 42

                    # L1 QC can assign annotator_id & l1_qc_id, but NOT l2_qc_id
                    l1_req_bad = SimpleNamespace(
                        user=SimpleNamespace(id=21, username="l1_lead"),
                        data={"l2_qc_id": 31},
                    )
                    with mock.patch.object(_ext_views.transaction, "atomic", return_value=mock.MagicMock()), \
                            mock.patch.object(_ext_views, "_get_authorized_job", return_value=job), \
                            mock.patch.object(_ext_views, "resolve_user_qc_role", return_value="l1_qc"):
                        with self.assertRaises(DrfPermissionDenied):
                            roster_view.put(l1_req_bad, 77)

                        # Self-QC guard blocks annotator_id == l1_qc_id
                        with self.assertRaises(DrfValidationError):
                            roster_view.put(
                                SimpleNamespace(
                                    user=SimpleNamespace(id=21, username="l1_lead"),
                                    data={"annotator_id": 42, "l1_qc_id": 42},
                                ),
                                77,
                            )

                        roster_resp = roster_view.put(
                            SimpleNamespace(
                                user=SimpleNamespace(id=21, username="l1_lead"),
                                data={"annotator_id": 42, "l1_qc_id": 21, "apply_to_task": True},
                            ),
                            77,
                        )
                        self.assertEqual(roster_resp.data["roster"]["l1_qc_id"], 21)

                    # Dept Head sets l2_qc_id
                    with mock.patch.object(_ext_views.transaction, "atomic", return_value=mock.MagicMock()), \
                            mock.patch.object(_ext_views, "_get_authorized_job", return_value=job), \
                            mock.patch.object(_ext_views, "resolve_user_qc_role", return_value="dept_head"):
                        roster_view.put(
                            SimpleNamespace(
                                user=SimpleNamespace(id=1, username="dh"),
                                data={"l2_qc_id": 31, "apply_to_task": True},
                            ),
                            77,
                        )

                    # 1) Annotator submit_for_review auto-routes to validation/new + assignee_id=21 (l1_qc)
                    ann_user = SimpleNamespace(id=42, username="ann1")
                    with mock.patch.object(_ext_views.transaction, "atomic", return_value=mock.MagicMock()), \
                            mock.patch.object(_ext_views, "_get_authorized_job", return_value=job), \
                            mock.patch.object(_ext_views, "resolve_user_qc_role", return_value="annotator"), \
                            mock.patch.object(_ext_views, "check_user_can_submit_job"):
                        sub_resp = trans_view.post(
                            SimpleNamespace(user=ann_user, data={"action": "submit_for_review"}), 77
                        )
                    self.assertEqual(sub_resp.data["stage"], "validation")
                    self.assertEqual(sub_resp.data["state"], "new")
                    self.assertEqual(sub_resp.data["assignee_id"], 21)
                    self.assertEqual(getattr(job, _sn.JOB_TRANSITION_ACTION_ATTR), "submit_for_review")

                    # Verify lifecycle signal captures S1 even when submit routed straight to validation!
                    setattr(job, _ext_apps._OLD_JOB_STAGE_STATE_ATTR, ("annotation", "in progress"))
                    with mock.patch("cvat_ext.snapshots.capture_safely") as cap_s1:
                        _ext_apps._capture_job_lifecycle_snapshot(None, job)
                        # S1 (first submission, write-once) + S1_LATEST (latest submission, always refreshed)
                        self.assertEqual(
                            cap_s1.call_args_list,
                            [
                                mock.call(job, "S1", trigger="submission", user=ann_user),
                                mock.call(job, "S1_LATEST", trigger="submission", user=ann_user),
                            ],
                        )

                    # 2) L1 QC return_for_rework auto-restores assignee_id=42 (annotator)
                    l1_user = SimpleNamespace(id=21, username="l1_qc")
                    with mock.patch.object(_ext_views.transaction, "atomic", return_value=mock.MagicMock()), \
                            mock.patch.object(_ext_views, "_get_authorized_job", return_value=job), \
                            mock.patch.object(_ext_views, "resolve_user_qc_role", return_value="l1_qc"):
                        ret_resp = trans_view.post(
                            SimpleNamespace(
                                user=l1_user,
                                data={"action": "return_for_rework", "reason": "Cuboid bounds need correction"},
                            ),
                            77,
                        )
                    self.assertEqual(ret_resp.data["stage"], "annotation")
                    self.assertEqual(ret_resp.data["state"], "rejected")
                    self.assertEqual(ret_resp.data["assignee_id"], 42)

                    # 3) L1 QC escalate_l2 routes to l2_qc/in progress + assignee_id=31 WITHOUT capturing S2,
                    #    while blocking annotators, unassigned users, or non-validation steps!
                    with mock.patch.object(_ext_views.transaction, "atomic", return_value=mock.MagicMock()), \
                            mock.patch.object(_ext_views, "_get_authorized_job", return_value=job), \
                            mock.patch.object(_ext_views, "resolve_user_qc_role", return_value="annotator"):
                        with self.assertRaises(DrfPermissionDenied):
                            trans_view.post(
                                SimpleNamespace(user=ann_user, data={"action": "escalate_l2"}), 77
                            )

                    job.stage = "validation"
                    job.state = "in progress"
                    job.assignee_id = 21
                    _ext_views.set_job_pipeline_step(77, "l1_qc", work_state="in progress")
                    with mock.patch.object(_ext_views.transaction, "atomic", return_value=mock.MagicMock()), \
                            mock.patch.object(_ext_views, "_get_authorized_job", return_value=job), \
                            mock.patch.object(_ext_views, "resolve_user_qc_role", return_value="l1_qc"):
                        esc_resp = trans_view.post(
                            SimpleNamespace(user=l1_user, data={"action": "escalate_l2"}), 77
                        )
                    self.assertEqual(esc_resp.data["stage"], "l2_qc")
                    self.assertEqual(esc_resp.data["state"], "in progress")
                    self.assertEqual(esc_resp.data["assignee_id"], 31)
                    setattr(job, _ext_apps._OLD_JOB_STAGE_STATE_ATTR, ("validation", "in progress"))
                    with mock.patch("cvat_ext.snapshots.capture_safely") as cap_esc:
                        _ext_apps._capture_job_lifecycle_snapshot(None, job)
                        cap_esc.assert_not_called()
                    evs = _qcel.read_qc_events(77)
                    self.assertIn("job_escalated_to_l2", {e["event_type"] for e in evs})

                    # 4) JobSnapshotsView force=True blocked for L1 QC; JobQcEventsView.get blocked for annotator
                    with mock.patch.object(_ext_views, "_get_authorized_job", return_value=job), \
                            mock.patch.object(_ext_views, "user_is_job_qc", return_value=True), \
                            mock.patch.object(_ext_views, "user_is_senior_qc", return_value=False):
                        with self.assertRaises(DrfPermissionDenied):
                            _ext_views.JobSnapshotsView().post(
                                SimpleNamespace(user=l1_user, data={"stage": "S1", "force": True}),
                                77,
                            )

                    with mock.patch.object(_ext_views, "_get_authorized_job", return_value=job), \
                            mock.patch.object(_ext_views, "resolve_user_qc_role", return_value="annotator"):
                        with self.assertRaises(DrfPermissionDenied):
                            _ext_views.JobQcEventsView().get(
                                SimpleNamespace(user=ann_user, query_params={}),
                                77,
                            )


class FiveTierSnapshotLineageTests(unittest.TestCase):
    def test_five_tier_snapshot_lineage_and_l1_escape_rate_under_readonly_reviewers(self):
        """Proves S0 -> S1 -> S2 -> S3 in the 5-tier pipeline preserves Round-1 S1 and certified S2
        across rework rounds so read-only reviewers still yield accurate L1 rework & L1->L2 escape metrics."""
        import math

        from cvat_ext import apps as ext_apps
        from cvat_ext import snapshots as sn

        with tempfile.TemporaryDirectory() as tmpdir, mock.patch.dict(
            os.environ, {"CVAT_EXT_SNAPSHOT_ROOT": tmpdir}
        ):
            job_id = 505
            live_rows = [
                track(1, [box(0, 10.0, dx=4.5)]),
                track(2, [box(0, 20.0, rz=0.0)]),
            ]
            job = SimpleNamespace(id=job_id, stage="annotation", state="in progress")

            with mock.patch.object(sn, "job_rows", side_effect=lambda _j: copy.deepcopy(live_rows)):
                # 0) Capture S0 pre-label baseline
                sn.capture(job, "S0", trigger="preqc_ingest", user=SimpleNamespace(username="preqc"), overwrite=False)

                # 1) Annotator Round-1 edit on Track 1 (dx: 4.5 -> 4.8) & submit ("annotator" -> "l1_qc") -> S1
                live_rows[0] = track(1, [box(0, 10.0, dx=4.8)])
                job.stage, job.state = "validation", "new"
                setattr(job, ext_apps._OLD_JOB_STAGE_STATE_ATTR, ("annotation", "in progress"))
                setattr(job, sn.JOB_STAGE_ACTOR_ATTR, SimpleNamespace(id=11, username="ann1"))
                setattr(job, sn.JOB_STAGE_ACTOR_ROLE_ATTR, "annotator")
                setattr(job, sn.JOB_TRANSITION_ACTION_ATTR, "submit_for_review")
                setattr(job, sn.JOB_PIPELINE_STEP_TRANSITION_ATTR, ("annotator", "l1_qc"))
                ext_apps._capture_job_lifecycle_snapshot(None, job)
                s1_first = sn.read_snapshot(job_id, "S1")
                self.assertIsNotNone(s1_first)

                # L1 QC flags Track 1 size still needs dx=5.2, rejects to annotator
                t_issue_l1 = sn.now_iso()
                live_rows[0] = track(1, [box(0, 10.0, dx=5.2)])

                # 2) Annotator Round-2 re-submit ("annotator" -> "l1_qc"): S1 MUST NOT be overwritten!
                job.stage, job.state = "validation", "new"
                setattr(job, ext_apps._OLD_JOB_STAGE_STATE_ATTR, ("annotation", "rejected"))
                setattr(job, sn.JOB_STAGE_ACTOR_ATTR, SimpleNamespace(id=11, username="ann1"))
                setattr(job, sn.JOB_STAGE_ACTOR_ROLE_ATTR, "annotator")
                setattr(job, sn.JOB_TRANSITION_ACTION_ATTR, "submit_for_review")
                setattr(job, sn.JOB_PIPELINE_STEP_TRANSITION_ATTR, ("annotator", "l1_qc"))
                ext_apps._capture_job_lifecycle_snapshot(None, job)
                self.assertEqual(sn.read_snapshot(job_id, "S1")["captured_at"], s1_first["captured_at"])

                # 3) L1 QC certifies ("l1_qc" -> "l2_qc") -> captures S2!
                job.stage, job.state = "l2_qc", "new"
                setattr(job, ext_apps._OLD_JOB_STAGE_STATE_ATTR, ("validation", "in progress"))
                setattr(job, sn.JOB_STAGE_ACTOR_ATTR, SimpleNamespace(id=21, username="l1_user"))
                setattr(job, sn.JOB_STAGE_ACTOR_ROLE_ATTR, "l1_qc")
                setattr(job, sn.JOB_TRANSITION_ACTION_ATTR, "advance")
                setattr(job, sn.JOB_PIPELINE_STEP_TRANSITION_ATTR, ("l1_qc", "l2_qc"))
                ext_apps._capture_job_lifecycle_snapshot(None, job)
                s2_first = sn.read_snapshot(job_id, "S2")
                self.assertIsNotNone(s2_first)

                # 4) L2 QC catches escaped heading inversion on Track 2 (rz: 0 -> pi) & rejects for rework
                t_issue_l2 = sn.now_iso()
                live_rows[1] = track(2, [box(0, 20.0, rz=math.pi)])

                # Re-advance up ("annotator"->"l1_qc"->"l2_qc"): S1 & S2 preserved!
                for step_pair, actor_role, old_ss, new_ss in (
                    (("annotator", "l1_qc"), "annotator", ("annotation", "rejected"), ("validation", "new")),
                    (("l1_qc", "l2_qc"), "l1_qc", ("validation", "in progress"), ("l2_qc", "new")),
                ):
                    job.stage, job.state = new_ss
                    setattr(job, ext_apps._OLD_JOB_STAGE_STATE_ATTR, old_ss)
                    setattr(job, sn.JOB_STAGE_ACTOR_ROLE_ATTR, actor_role)
                    setattr(job, sn.JOB_TRANSITION_ACTION_ATTR, "advance")
                    setattr(job, sn.JOB_PIPELINE_STEP_TRANSITION_ATTR, step_pair)
                    ext_apps._capture_job_lifecycle_snapshot(None, job)
                self.assertEqual(sn.read_snapshot(job_id, "S1")["captured_at"], s1_first["captured_at"])
                self.assertEqual(sn.read_snapshot(job_id, "S2")["captured_at"], s2_first["captured_at"])

                # 5) L2 approves ("l2_qc" -> "dept_head") & Dept Head finalizes ("dept_head" -> "completed") -> S3
                for step_pair, actor_u, role_u, old_stage in (
                    (("l2_qc", "dept_head"), SimpleNamespace(id=41, username="l2_user"), "l2_qc", "l2_qc"),
                    (("dept_head", "completed"), SimpleNamespace(id=51, username="dh_user"), "dept_head", "acceptance"),
                ):
                    job.stage, job.state = "acceptance", ("completed" if step_pair[1] == "completed" else "new")
                    setattr(job, ext_apps._OLD_JOB_STAGE_STATE_ATTR, (old_stage, "in progress"))
                    setattr(job, sn.JOB_STAGE_ACTOR_ATTR, actor_u)
                    setattr(job, sn.JOB_STAGE_ACTOR_ROLE_ATTR, role_u)
                    setattr(job, sn.JOB_TRANSITION_ACTION_ATTR, "advance")
                    setattr(job, sn.JOB_PIPELINE_STEP_TRANSITION_ATTR, step_pair)
                    ext_apps._capture_job_lifecycle_snapshot(None, job)

            snaps = sn.list_snapshots(job_id)
            self.assertEqual(set(snaps.keys()), {"S0", "S1", "S2", "S3"})

            # Verify issue baselines & TP verdicts for both L1 and L2 issues
            base_l1 = pick_baseline(snaps, t_issue_l1)
            base_l2 = pick_baseline(snaps, t_issue_l2)
            self.assertEqual(base_l1, "S1")
            self.assertEqual(base_l2, "S2")

            target_idx = SnapshotIndex(live_rows)
            chg_l1 = object_change(
                SnapshotIndex(snaps[base_l1]["rows"]),
                target_idx,
                0,
                [10.0, 0.0, 0.8],
                defect_code="GEO-SIZE",
            )
            chg_l2 = object_change(
                SnapshotIndex(snaps[base_l2]["rows"]),
                target_idx,
                0,
                [20.0, 0.0, 0.8],
                defect_code="GEO-HDG",
            )
            self.assertEqual(classify("resolved", chg_l1["status"]), "tp")
            self.assertEqual(classify("resolved", chg_l2["status"]), "tp")

            pillars = compute_four_pillars(snaps, live_rows, [])
            self.assertEqual(pillars["reviewer_drift"]["qa_modified_boxes"], 2)
            self.assertIsNotNone(pillars["s2_to_s3"])
            self.assertEqual(pillars["s2_to_s3"]["l1_escape_count"], 1)
            self.assertEqual(pillars["s2_to_s3"]["l1_escape_rate"], 0.5)

    def test_consensus_and_customer_resolution_basis_excluded_from_tp_fp(self):
        from cvat_ext.issue_outcomes import (
            classify,
            extract_resolution_basis,
            is_missing_object_issue,
            summarize,
        )

        self.assertTrue(is_missing_object_issue("[CLS-UNCL][major] Unclear [PARAMS:unclear_aspect=both]"))
        self.assertTrue(
            is_missing_object_issue("[E2][major] Unclear [PARAMS:sub_code=CLS-UNCL;unclear_aspect=class]")
        )

        consensus_msgs = [
            "[E2][major] Wrong class",
            "[ADDRESSED] Dispute: looks like van in lidar",
            "[UNCLEAR] Escalated to TL",
            "[RESOLVED][BASIS:consensus] Estimation accepted with consensus: agreed in sync",
        ]
        customer_msgs = [
            "[CLS-UNCL][major] Unclear attribute [PARAMS:unclear_aspect=attribute]",
            "[RESOLVED][BASIS:customer] Estimation accepted from customer",
        ]
        reopened_msgs = consensus_msgs + ["[REOPENED]"]

        self.assertEqual(extract_resolution_basis(consensus_msgs), "consensus")
        self.assertEqual(extract_resolution_basis(customer_msgs), "customer")
        self.assertIsNone(extract_resolution_basis(reopened_msgs))
        self.assertIsNone(extract_resolution_basis(["[E2][major] x", "[RESOLVED] fixed"]))

        self.assertEqual(
            classify("resolved", "unchanged", resolution_basis="consensus"),
            "accepted_consensus",
        )
        self.assertEqual(
            classify("resolved", "changed", resolution_basis="customer"),
            "accepted_customer",
        )
        self.assertEqual(
            classify("not-an-issue", "unchanged", resolution_basis="consensus"),
            "fp",
        )

        summary = summarize(
            [
                {"source": "manual", "verdict": "tp"},
                {"source": "manual", "verdict": "fp"},
                {"source": "manual", "verdict": "accepted_consensus"},
                {"source": "clarification", "verdict": "accepted_customer"},
            ]
        )
        self.assertEqual(summary["all"]["counts"]["tp"], 1)
        self.assertEqual(summary["all"]["counts"]["fp"], 1)
        self.assertEqual(summary["all"]["decided"], 2)
        self.assertEqual(summary["all"]["precision"], 0.5)
        self.assertEqual(summary["all"]["counts"]["accepted_consensus"], 1)
        self.assertEqual(summary["all"]["counts"]["accepted_customer"], 1)


if __name__ == "__main__":
    unittest.main()
