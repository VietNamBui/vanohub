# SPDX-License-Identifier: MIT
"""Unit tests for coordinate presets, degraded-mode fallbacks, heading fixes,
sloped/RSU ground segmentation, slope-compensated ground ring, and RTS NIS gating."""

import copy
import json
import math
import tempfile
import unittest
from pathlib import Path

import numpy as np

from cvat_ext.coord_frame import (
    detect_vehicle_axis_mismatch_warning,
    resolve_coord_convention,
)
from cvat_ext.core_3d.cuboid9 import Cuboid9
from cvat_ext.core_3d.ground_plane import ConcentricZoneGroundModel
from cvat_ext.core_3d.kinematics_rts import rts_smooth_track_world
from cvat_ext.core_3d.track import EgoFrame, EgoPoses, KeyShape, Track
from cvat_ext.ground_ring import ring_clearance
from cvat_ext.tier1_bridge import run_tier1


def _ego_seq(n: int, dt: float = 0.1) -> EgoPoses:
    return EgoPoses({f: EgoFrame(np.eye(4), f * dt) for f in range(n)})


def _apply_ops(row: dict, patch: dict) -> dict:
    out = copy.deepcopy(row)
    by_f = {s["frame"]: s for s in out["shapes"]}
    for op in patch["ops"]:
        if op["op"] == "set_points":
            by_f[op["frame"]]["points"][:9] = op["after"]
    return out


class CoordAndLidarQATests(unittest.TestCase):
    def test_coord_preset_resolution_and_calibration_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            cal_file = Path(tmp) / "sensor_calibration.json"
            cal_file.write_text(json.dumps({"coord_preset": "wlu_nuscenes"}), encoding="utf-8")

            # Implicit default defers to dataset sensor_calibration.json
            conv_ds = resolve_coord_convention(None, search_dirs=[tmp])
            self.assertEqual(conv_ds.preset, "wlu_nuscenes")
            self.assertEqual(conv_ds.forward_axis, "+Y")
            self.assertEqual(conv_ds.source, "dataset_manifest")

            # Explicit non-default job override wins
            conv_unc = resolve_coord_convention({"coord_preset": "uncalibrated"}, search_dirs=[tmp])
            self.assertEqual(conv_unc.preset, "uncalibrated")
            self.assertIsNone(conv_unc.forward_axis)
            self.assertFalse(conv_unc.allow_sensor_z_bounds)
            self.assertFalse(conv_unc.allow_sensor_frame_jumps)

    def test_vehicle_axis_mismatch_warning_never_silently_mutates(self):
        conv = resolve_coord_convention({"coord_preset": "flu_kitti"})
        rows = [
            {
                "id": idx,
                "label": "car",
                "shapes": [{"frame": 0, "points": [10.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.9, 4.6, 1.6], "outside": False}],
            }
            for idx in range(10)
        ]
        warn = detect_vehicle_axis_mismatch_warning(rows, conv)
        self.assertIsNotNone(warn)
        self.assertIn("wlu_nuscenes", warn["message"])
        self.assertEqual(rows[0]["shapes"][0]["points"][6], 1.9)

    def test_wlu_nuscenes_and_uncalibrated_presets_in_tier1(self):
        # nuScenes W,L,H (+Y forward): dx=1.9 (W), dy=4.5 (L), moving along +Y with rz=0
        shapes = [
            {
                "frame": f,
                "points": [2.0, 10.0 + 0.5 * f, 0.8, 0.0, 0.0, 0.0, 1.9, 4.5, 1.6],
                "outside": False,
                "occluded": False,
            }
            for f in range(6)
        ]
        row = {"id": 1, "label": "car", "shapes": shapes}
        res_wlu = run_tier1([row], ego=_ego_seq(6), job_frames=range(6), coord_preset="wlu_nuscenes")
        self.assertTrue(res_wlu.ok)
        ftypes_wlu = {v["finding_type"] for v in res_wlu.violations}
        self.assertNotIn("QD010_AXIS_SWAP", ftypes_wlu)
        self.assertNotIn("YAW_INVERSION_180", ftypes_wlu)

        # Uncalibrated dataset suppresses forward-axis swap assumption
        res_unc = run_tier1([row], ego=None, job_frames=range(6), coord_preset="uncalibrated")
        self.assertTrue(res_unc.ok)
        ftypes_unc = {v["finding_type"] for v in res_unc.violations}
        self.assertNotIn("QD010_AXIS_SWAP", ftypes_unc)
        self.assertNotIn("qd010_axis_swap", res_unc.evaluated_sub_keys())

    def test_velocity_aligned_swap_and_two_keyframe_inversion_fix(self):
        # Sideways box moving in +X with rz=+pi/2 -> turn_sign=-1 aligns to +X without 180 inversion
        sideways = {
            "id": 1,
            "label": "car",
            "shapes": [
                {"frame": 0, "points": [10.0, 0.0, 0.8, 0.0, 0.0, math.pi / 2, 1.9, 4.5, 1.6], "outside": False},
                {"frame": 5, "points": [15.0, 0.0, 0.8, 0.0, 0.0, math.pi / 2, 1.9, 4.5, 1.6], "outside": False},
            ],
        }
        res = run_tier1([sideways], ego=_ego_seq(6), job_frames=range(6))
        swap_v = next(v for v in res.violations if v["finding_type"] == "QD010_AXIS_SWAP")
        self.assertEqual(swap_v["proposal"]["turn_sign"], -1)
        fixed = _apply_ops(sideways, swap_v["patch"])
        after = run_tier1([fixed], ego=_ego_seq(6), job_frames=range(6))
        self.assertEqual({v["finding_type"] for v in after.violations}, set())

        # 2-keyframe track moving in +X with rz=pi: BOTH keyframes 0 and 5 must be flipped
        inverted = {
            "id": 2,
            "label": "car",
            "shapes": [
                {"frame": 0, "points": [10.0, 0.0, 0.8, 0.0, 0.0, math.pi, 4.5, 1.9, 1.6], "outside": False},
                {"frame": 5, "points": [15.0, 0.0, 0.8, 0.0, 0.0, math.pi, 4.5, 1.9, 1.6], "outside": False},
            ],
        }
        res_inv = run_tier1([inverted], ego=_ego_seq(6), job_frames=range(6))
        inv_v = next(v for v in res_inv.violations if v["finding_type"] == "YAW_INVERSION_180")
        self.assertEqual(len(inv_v["patch"]["ops"]), 2)
        fixed_inv = _apply_ops(inverted, inv_v["patch"])
        after_inv = run_tier1([fixed_inv], ego=_ego_seq(6), job_frames=range(6))
        self.assertNotIn("YAW_INVERSION_180", {v["finding_type"] for v in after_inv.violations})

    def test_ground_plane_accepts_uphill_and_rsu_and_rejects_van_roof(self):
        rng = np.random.default_rng(42)
        # 7 deg uphill road starting at RSU pole height z = -6.0 m, plus underground ghost noise and a van roof
        xs = rng.uniform(4.0, 35.0, 2400)
        ys = rng.uniform(-12.0, 12.0, 2400)
        slope = math.tan(math.radians(7.0))
        zs = -6.0 + slope * xs + rng.normal(0.0, 0.02, 2400)
        road = np.column_stack([xs, ys, zs])

        # Flat van roof 1.8 m above road at x=15..19, y=-1.5..1.5
        rx = rng.uniform(15.0, 19.0, 180)
        ry = rng.uniform(-1.5, 1.5, 180)
        rz = -6.0 + slope * rx + 1.85 + rng.normal(0.0, 0.01, 180)
        roof = np.column_stack([rx, ry, rz])

        # Reflected underground ghost noise 1.2 m below road
        gx = rng.uniform(6.0, 14.0, 40)
        gy = rng.uniform(-3.0, 3.0, 40)
        gz = -6.0 + slope * gx - 1.2
        ghosts = np.column_stack([gx, gy, gz])

        cloud = np.vstack([road, roof, ghosts])
        model = ConcentricZoneGroundModel()
        seg = model.segment_frame_ground(cloud)
        self.assertTrue(seg.has_any_ground)

        # Query uphill road elevation at x=30, y=0 (true z = -6.0 + 30 * tan(7 deg) = -2.316 m, well above +0.80 if shifted)
        plane, ok = seg.query_plane_at_xy(30.0, 0.0)
        self.assertTrue(ok)
        z_est = -(plane[0] * 30.0 + plane[1] * 0.0 + plane[3]) / plane[2]
        self.assertAlmostEqual(z_est, -6.0 + 30.0 * slope, delta=0.18)

        # Van roof points must remain in non_ground_mask
        roof_ng_ratio = float(np.mean(seg.non_ground_mask[2400:2580]))
        self.assertGreater(roof_ng_ratio, 0.90)

    def test_ground_ring_slope_compensation_eliminates_downhill_float_bias(self):
        rng = np.random.default_rng(7)
        cx, cy = 14.0, 0.0
        slope = math.tan(math.radians(7.0))
        # Road z(x, y) = -1.8 + slope * (x - cx); box sits flush on road at center (z_bot = -1.8)
        rx = rng.uniform(-4.0, 4.0, 600)
        ry = rng.uniform(-2.6, 2.6, 600)
        pts = np.column_stack([cx + rx, cy + ry, -1.8 + slope * rx + rng.normal(0.0, 0.015, 600)])
        dz = 1.6
        cz = -1.8 + dz * 0.5
        clr = ring_clearance(pts, [cx, cy, cz], [4.6, 1.9, dz], 0.0)
        self.assertIsNotNone(clr)
        self.assertLess(abs(clr), 0.06)

    def test_rts_posterior_nis_suppresses_occlusion_gap_false_jitter(self):
        # Vehicle accelerating smoothly across a 1.2s occlusion gap between frames 2 and 14
        frames = [0, 1, 2, 14, 15, 16]
        ego = _ego_seq(20, dt=0.1)
        shapes = []
        for f in frames:
            t = f * 0.1
            x = 5.0 + 6.0 * t + 0.5 * 1.4 * (t ** 2)
            shapes.append(KeyShape(f, Cuboid9.from_yaw([x, 0.0, 0.8], [4.5, 1.9, 1.6], 0.0)))
        trk = Track(1, "car", shapes)
        mat = {f: trk.frame_state(f) for f in frames}
        diag = rts_smooth_track_world(mat, ego=ego, is_vehicle=True)
        self.assertIsNotNone(diag)
        self.assertEqual(len(diag.jitter_outliers), 0)


if __name__ == "__main__":
    unittest.main()
