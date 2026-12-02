# SPDX-License-Identifier: MIT
"""Host-runnable tests for Tier-1 point-cloud calibration helpers and the bridge's cloud wiring.

    python3 -I -m unittest cvat_ext.tests.test_tier1_calibration
"""

import math
import unittest

import numpy as np

from cvat_ext.core_3d.checker_9dof import Finding9DOF, FindingComponent, FindingRoute
from cvat_ext.core_3d.track import EgoFrame, EgoPoses
from cvat_ext.tier1_bridge import missed_object_violation, run_tier1
from cvat_ext.tier1_calibration import (
    _threshold_at_budget,
    drop_candidate_passes,
    ground_thresholds,
    passes_filter,
    plan_cloud_frames,
    split_tracks,
)


def ego(n):
    return EgoPoses({f: EgoFrame(np.eye(4), f * 0.1) for f in range(n)})


def shape(frame, x, *, z, dx=4.5, dy=1.9, dz=1.6):
    return {"frame": frame, "points": [x, 0.0, z, 0, 0, 0, dx, dy, dz] + [0] * 7,
            "outside": False, "occluded": False}


def flat_ground_cloud(rng, *, extent=25.0, n=12000):
    xy = rng.uniform(-extent, extent, size=(n, 2))
    return np.c_[xy, rng.normal(0.0, 0.01, n)].astype(np.float32)


def car_body(rng, cx, *, bottom, n=600):
    pts = rng.uniform([cx - 2.2, -0.9, bottom + 0.1], [cx + 2.2, 0.9, bottom + 1.5], size=(n, 3))
    return pts.astype(np.float32)


CALIB_FLOAT_03 = {
    "version": 1,
    "status": "provisional",
    "filters": {},
    "ground_ring": {"bands": {"0-15": {"floating_m": 0.3, "penetration_m": 0.3}}},
}


class HelperTests(unittest.TestCase):
    def test_threshold_at_budget(self):
        self.assertEqual(_threshold_at_budget([5, 4, 3, 2, 1], 100, 0.02), 3)  # 2 allowed -> flag 5,4
        self.assertEqual(_threshold_at_budget([5], 100, 0.02), 0.0)  # within budget
        self.assertEqual(_threshold_at_budget([0.4, 2.2], 31, 0.01), 2.2)  # 0 allowed -> max

    def test_split_is_deterministic_disjoint_and_roughly_half(self):
        ids = [f"t{i}" for i in range(400)]
        a1, b1 = split_tracks(ids)
        a2, b2 = split_tracks(list(reversed(ids)))
        self.assertEqual((a1, b1), (a2, b2))
        self.assertFalse(a1 & b1)
        self.assertEqual(a1 | b1, set(ids))
        self.assertTrue(150 < len(a1) < 250)

    def test_plan_cloud_frames_uses_consecutive_blocks(self):
        plan = plan_cloud_frames(range(80), max_frames=20, block_len=10)
        self.assertEqual(plan, list(range(0, 10)) + list(range(70, 80)))
        self.assertEqual(plan_cloud_frames(range(12), max_frames=20), list(range(12)))
        self.assertEqual(plan_cloud_frames([], max_frames=20), [])
        # stable on repeated calls (refs of missed-object candidates depend on it)
        self.assertEqual(plan, plan_cloud_frames(range(80), max_frames=20, block_len=10))

    def test_drop_gate(self):
        car = {"centroid_sensor_m": [20.0, 3.0, 0.8], "median_dims_m": [4.4, 1.9, 1.5], "frames": [1, 2, 3, 4]}
        self.assertTrue(drop_candidate_passes(car))
        self.assertFalse(drop_candidate_passes({**car, "median_dims_m": [8.0, 0.5, 3.8]}))  # wall
        self.assertFalse(drop_candidate_passes({**car, "centroid_sensor_m": [55.0, 0, 0.8]}))  # far
        self.assertFalse(drop_candidate_passes({**car, "centroid_sensor_m": [20.0, 0, 3.3]}))  # roof
        self.assertFalse(drop_candidate_passes({**car, "frames": [1, 2]}))  # too short
        self.assertFalse(drop_candidate_passes({}))

    def test_passes_filter_and_band_lookup(self):
        calib = {"filters": {"LOOSE_CUBOID": {"min_metric": 0.5}, "BOTTOM_TRUNCATED": {"disabled": True}}}
        self.assertTrue(passes_filter("LOOSE_CUBOID", {"max_observable_slack_m": 0.6}, calib))
        self.assertFalse(passes_filter("LOOSE_CUBOID", {"max_observable_slack_m": 0.4}, calib))
        self.assertFalse(passes_filter("BOTTOM_TRUNCATED", {"under_box_drop_m": 3.0}, calib))
        self.assertTrue(passes_filter("TRUNCATED_CUBOID", {}, calib))  # uncalibrated type kept
        self.assertEqual(ground_thresholds(CALIB_FLOAT_03, 10.0)["floating_m"], 0.3)
        self.assertIsNone(ground_thresholds(CALIB_FLOAT_03, 20.0)["floating_m"])
        self.assertIsNone(ground_thresholds(None, 10.0)["floating_m"])


class MissedObjectViolationTests(unittest.TestCase):
    def _finding(self, dims, cs=(20.0, 3.0, 0.8), cw=(120.3, -40.1, 0.5)):
        return Finding9DOF(
            finding_id="drop_x", track_id=None, component=FindingComponent.OBSERVABILITY,
            rule_id="G05", finding_type="UNLABELED_FOREGROUND_CLUSTER", severity="WARNING",
            frames=(3, 9), message="m",
            measurements={"centroid_sensor_m": list(cs), "centroid_world_m": list(cw),
                          "median_dims_m": list(dims), "frames": list(range(3, 10)), "mean_points": 220.0},
            thresholds={}, route=FindingRoute.REVIEWER,
        )

    def test_car_shaped_cluster_is_a_minor_candidate_with_stable_ref(self):
        v = missed_object_violation(self._finding([4.4, 1.9, 1.5]), None, calibrated=True)
        self.assertEqual(v["legacy_code"], "EXI-MISS")
        self.assertEqual(v["severity"], "minor")
        self.assertIsNone(v["track_id"])
        self.assertEqual(v["ref_id"], "w60_-21")  # 2 m world grid
        self.assertEqual(v["sub_key"], "exi_miss")
        self.assertEqual(len(v["pose"]), 9)
        self.assertNotIn("[uncalibrated]", v["message"])
        # the same object found again 0.5 m away keeps its ref
        v2 = missed_object_violation(self._finding([4.4, 1.9, 1.5], cw=(120.8, -40.4, 0.5)), None, calibrated=True)
        self.assertEqual(v2["ref_id"], v["ref_id"])

    def test_wall_shaped_cluster_rejected(self):
        self.assertIsNone(missed_object_violation(self._finding([9.0, 0.6, 3.5]), None, calibrated=True))

    def test_uncalibrated_suffix(self):
        v = missed_object_violation(self._finding([4.4, 1.9, 1.5]), None, calibrated=False)
        self.assertTrue(v["message"].endswith("[uncalibrated]"))


class BridgeCloudTests(unittest.TestCase):
    N = 4

    def _clouds(self, *, bottom):
        rng = np.random.default_rng(0)
        out = {}
        for f in range(self.N):
            g = flat_ground_cloud(rng)
            # remove ground under the car footprint (occluded by the body)
            under = (np.abs(g[:, 0] - 10.0) < 2.25) & (np.abs(g[:, 1]) < 0.95)
            out[f] = np.vstack([g[~under], car_body(rng, 10.0, bottom=bottom)])
        return out

    def _run(self, *, bottom, calibration):
        z = bottom + 0.8  # centre of a 1.6 m tall box
        row = {"id": 1, "label": "car", "shapes": [shape(f, 10.0, z=z) for f in range(self.N)]}
        return run_tier1([row], ego=ego(self.N), point_clouds=self._clouds(bottom=bottom),
                         job_frames=range(self.N), calibration=calibration)

    def test_floating_box_flagged_only_with_calibration(self):
        res = self._run(bottom=0.6, calibration=CALIB_FLOAT_03)
        self.assertTrue(res.ok, res.error)
        fl = [v for v in res.violations if v["finding_type"] == "GROUND_RING_FLOATING"]
        self.assertEqual(len(fl), 1, [v["finding_type"] for v in res.violations])
        self.assertEqual(fl[0]["legacy_code"], "GEO-GND")
        self.assertTrue(fl[0]["cloud_derived"])
        self.assertEqual(fl[0]["proposal"]["action"], "SNAP_TO_GROUND")
        self.assertTrue(fl[0]["patch"]["applicable"])
        self.assertEqual(len(fl[0]["patch"]["ops"]), self.N)  # every keyframe shifted
        self.assertAlmostEqual(fl[0]["patch"]["ops"][0]["after"][2], 0.8, delta=0.1)
        self.assertIn("ground_ring_floating", res.evaluated_sub_keys())
        self.assertIn(1, res.ground_ring)

        res_nc = self._run(bottom=0.6, calibration=None)
        self.assertFalse(any(v["finding_type"].startswith("GROUND_RING") for v in res_nc.violations))
        self.assertIn(1, res_nc.ground_ring)  # measured, just not filed
        self.assertNotIn("ground_ring_floating", res_nc.evaluated_sub_keys())

    def test_grounded_box_not_flagged(self):
        res = self._run(bottom=0.0, calibration=CALIB_FLOAT_03)
        self.assertFalse(any(v["finding_type"].startswith("GROUND_RING") for v in res.violations),
                         [v["message"] for v in res.violations])

    def test_engine_ground_findings_never_filed_with_clouds(self):
        res = self._run(bottom=0.6, calibration=None)
        self.assertFalse(any(v["finding_type"] in ("GROUND_PENETRATION", "FLOATING_OBJECT")
                             for v in res.violations))
        self.assertNotIn("floating_object", res.evaluated_sub_keys())

    def test_uncalibrated_cloud_findings_are_minor_with_suffix(self):
        # empty box at 10 m over flat ground: engine reports a ghost-box candidate
        rng = np.random.default_rng(1)
        clouds = {f: flat_ground_cloud(rng) for f in range(self.N)}
        row = {"id": 1, "label": "car", "shapes": [shape(f, 10.0, z=0.8) for f in range(self.N)]}
        res = run_tier1([row], ego=ego(self.N), point_clouds=clouds, job_frames=range(self.N))
        cloud = [v for v in res.violations if v.get("cloud_derived")]
        self.assertTrue(cloud, [v["finding_type"] for v in res.violations])
        for v in cloud:
            self.assertEqual(v["severity"], "minor")
            self.assertTrue(v["message"].endswith("[uncalibrated]"))
        # calibrated with a filter that drops ghost candidates below a huge expected-points bar
        calib = {"version": 1, "status": "provisional", "ground_ring": {"bands": {}},
                 "filters": {t: {"min_metric": 1e9} for t in
                             ("GHOST_BOX_CANDIDATE", "GHOST_BOX_CONFIRMED_PASSTHROUGH", "CLOSE_RANGE_ZERO_SUPPORT")}}
        res2 = run_tier1([row], ego=ego(self.N), point_clouds=clouds, job_frames=range(self.N), calibration=calib)
        self.assertFalse(any(v["finding_type"].startswith("GHOST") for v in res2.violations))
        self.assertTrue(any(c["finding_type"].startswith("GHOST") for c in res2.cloud_findings))


if __name__ == "__main__":
    unittest.main()
