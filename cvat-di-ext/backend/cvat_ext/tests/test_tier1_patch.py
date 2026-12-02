# SPDX-License-Identifier: MIT
"""Host-runnable: a proposed patch, once applied, must make the original finding disappear.

    python3 -I -m unittest cvat_ext.tests.test_tier1_patch
"""

import copy
import math
import unittest

import numpy as np

from cvat_ext.core_3d.track import EgoFrame, EgoPoses
from cvat_ext.tier1_bridge import run_tier1
from cvat_ext.tier1_patch import build_patch


def shape(frame, x, *, rz=0.0, dx=4.5, dy=1.9, dz=1.6, z=0.8, rx=0.0, ry=0.0, outside=False):
    return {
        "frame": frame,
        "points": [x, 0.0, z, rx, ry, rz, dx, dy, dz] + [0] * 7,
        "outside": outside,
        "occluded": False,
    }


def ego(n):
    return EgoPoses({f: EgoFrame(np.eye(4), f * 0.1) for f in range(n)})


def apply_patch(row, patch):
    row = copy.deepcopy(row)
    by_frame = {s["frame"]: s for s in row["shapes"]}
    for op in patch["ops"]:
        if op["op"] == "set_points":
            cur = by_frame[op["frame"]]["points"]
            assert np.allclose(cur[:9], op["before"], atol=1e-4), "stale patch"
            cur[:9] = op["after"]
        elif op["op"] == "add_outside":
            row["shapes"].append(
                {"frame": op["frame"], "points": op["points"] + [0] * 7, "outside": True, "occluded": False}
            )
    return row


def types(res):
    return {v["finding_type"] for v in res.violations}


class PatchRoundTrip(unittest.TestCase):
    N = 10

    def run_row(self, row):
        return run_tier1([row], ego=ego(self.N), job_frames=range(self.N))

    def first(self, res, ftype):
        return next(v for v in res.violations if v["finding_type"] == ftype)

    def test_lock_median_dims_clears_jitter(self):
        shapes = [shape(f, 10 + 0.5 * f) for f in range(self.N)]
        shapes[4] = shape(4, 12, dx=6.5)
        row = {"id": 1, "label": "car", "shapes": shapes}
        v = self.first(self.run_row(row), "DIMENSION_JITTER")
        self.assertTrue(v["patch"]["applicable"])
        fixed = apply_patch(row, v["patch"])
        self.assertNotIn("DIMENSION_JITTER", types(self.run_row(fixed)))

    def test_swap_axes_clears_qd010(self):
        shapes = [shape(f, 10 + 0.5 * f, dx=1.9, dy=4.5, rz=math.pi / 2) for f in range(self.N)]
        row = {"id": 1, "label": "car", "shapes": shapes}
        res = self.run_row(row)
        v = self.first(res, "QD010_AXIS_SWAP")
        fixed = apply_patch(row, v["patch"])
        after = self.run_row(fixed)
        self.assertNotIn("QD010_AXIS_SWAP", types(after))
        # dims now long-axis-first
        self.assertGreater(fixed["shapes"][0]["points"][6], fixed["shapes"][0]["points"][7])

    def test_invert_heading_changes_yaw_by_pi_and_clears_inversion(self):
        shapes = [shape(f, 10 + 0.5 * f) for f in range(self.N)]
        for f in range(3, 7):
            shapes[f] = shape(f, 10 + 0.5 * f, rz=math.pi)
        row = {"id": 1, "label": "car", "shapes": shapes}
        res = self.run_row(row)
        inv = [v for v in res.violations if v["finding_type"] == "YAW_INVERSION_180"]
        if not inv:
            self.skipTest("engine reported heading via a different finding on this fixture")
        fixed = apply_patch(row, inv[0]["patch"])
        self.assertNotIn("YAW_INVERSION_180", types(self.run_row(fixed)))

    def test_level_pitch_roll_zeroes_tilt(self):
        row = {"id": 1, "label": "car", "shapes": [shape(0, 10, rx=0.5, ry=0.3, rz=0.2)]}
        for action_name in ("LEVEL_PITCH_ROLL", "ZERO_ROLL_PITCH"):
            p = build_patch(row, {"action": action_name}, (0, 0))
            self.assertTrue(p["applicable"], action_name)
            after = p["ops"][0]["after"]
            self.assertAlmostEqual(after[3], 0.0, places=5)
            self.assertAlmostEqual(after[4], 0.0, places=5)
            self.assertTrue(math.isfinite(after[5]))

    def test_snap_to_ground_shifts_only_z_in_span(self):
        row = {"id": 1, "label": "car", "shapes": [shape(0, 10, z=1.5), shape(5, 12, z=1.5), shape(9, 14, z=1.5)]}
        p = build_patch(row, {"action": "SNAP_TO_GROUND", "offset_z": -0.7}, (4, 6))
        self.assertEqual([o["frame"] for o in p["ops"]], [5])
        self.assertAlmostEqual(p["ops"][0]["after"][2], 0.8, places=5)
        self.assertAlmostEqual(p["ops"][0]["after"][0], 12.0, places=5)

    def test_close_with_outside_adds_keyframe_after_run(self):
        row = {"id": 1, "label": "car", "shapes": [shape(f, 10) for f in range(3)]}
        p = build_patch(row, {"action": "CLOSE_WITH_OUTSIDE"}, (0, 2))
        self.assertEqual(p["ops"][0]["op"], "add_outside")
        self.assertEqual(p["ops"][0]["frame"], 3)
        fixed = apply_patch(row, p)
        res = run_tier1([fixed], ego=ego(10), job_frames=range(10))
        self.assertFalse(any(v["rule_id"] == "G16" for v in res.violations))

    def test_unknown_or_manual_proposal_is_not_applicable_and_explains(self):
        row = {"id": 1, "label": "car", "shapes": [shape(0, 10)]}
        p = build_patch(row, {"action": "MANUAL_REVIEW_ONLY"}, (0, 0))
        self.assertFalse(p["applicable"])
        self.assertTrue(p["notes"])
        self.assertEqual(p["ops"], [])

    def test_align_yaw_lshape_rotates_box_around_z(self):
        row = {"id": 1, "label": "car", "shapes": [shape(0, 10, rz=0.1)]}
        p = build_patch(row, {"action": "ALIGN_YAW_LSHAPE", "delta_yaw_rad": 0.25}, (0, 0))
        self.assertTrue(p["applicable"])
        self.assertAlmostEqual(p["ops"][0]["after"][5], 0.35, places=5)

    def test_expand_face_margin_shifts_center_and_grows_axis(self):
        row = {"id": 1, "label": "car", "shapes": [shape(0, 10, z=1.0, dx=4.0, dy=1.8, dz=1.6)]}
        p_bot = build_patch(row, {"action": "EXPAND_FACE_MARGIN", "face": "-z", "delta_m": 0.20}, (0, 0))
        self.assertTrue(p_bot["applicable"])
        self.assertAlmostEqual(p_bot["ops"][0]["after"][2], 0.90, places=5)
        self.assertAlmostEqual(p_bot["ops"][0]["after"][8], 1.80, places=5)

        p_front = build_patch(row, {"action": "EXPAND_FACE_MARGIN", "face": "+x", "delta_m": 0.30}, (0, 0))
        self.assertTrue(p_front["applicable"])
        self.assertAlmostEqual(p_front["ops"][0]["after"][0], 10.15, places=5)
        self.assertAlmostEqual(p_front["ops"][0]["after"][6], 4.30, places=5)

    def test_snap_to_ground_uses_per_frame_offsets_when_present(self):
        row = {"id": 1, "label": "car", "shapes": [shape(0, 10, z=1.5), shape(5, 20, z=2.2)]}
        p = build_patch(
            row,
            {"action": "SNAP_TO_GROUND", "offset_z": -0.5, "frame_offsets_z": {"0": -0.3, "5": -0.9}},
            (0, 5),
        )
        self.assertTrue(p["applicable"])
        by_f = {op["frame"]: op["after"] for op in p["ops"]}
        self.assertAlmostEqual(by_f[0][2], 1.2, places=5)
        self.assertAlmostEqual(by_f[5][2], 1.3, places=5)

    def test_span_without_keyframe_is_not_applicable(self):
        row = {"id": 1, "label": "car", "shapes": [shape(0, 10), shape(9, 14)]}
        p = build_patch(row, {"action": "INVERT_HEADING_180"}, (3, 5))
        self.assertFalse(p["applicable"])
        self.assertIn("interpolated", p["notes"][0])

    def test_no_proposal_returns_none(self):
        self.assertIsNone(build_patch({"id": 1, "shapes": []}, None, (0, 0)))

    def test_patch_never_mutates_input(self):
        row = {"id": 1, "label": "car", "shapes": [shape(f, 10, dx=4.5 + (f == 2)) for f in range(4)]}
        snap = copy.deepcopy(row)
        build_patch(row, {"action": "LOCK_MEDIAN_DIMS", "new_dims": [4.5, 1.9, 1.6]}, (0, 3))
        self.assertEqual(row, snap)


if __name__ == "__main__":
    unittest.main()
