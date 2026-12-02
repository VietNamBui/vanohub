# SPDX-License-Identifier: MIT
"""Host-runnable tests for the Tier-1 bridge. No Django, no database, no running stack.

Run from features/di_ext/backend:
    python3 -I -m unittest cvat_ext.tests.test_tier1_bridge
"""

import json
import math
import tempfile
import unittest
from pathlib import Path

import numpy as np

from cvat_ext.core_3d.track import EgoFrame, EgoPoses
from cvat_ext.tier1_bridge import (
    build_tracks,
    invalid_cuboid_violations,
    load_ego_poses,
    run_tier1,
)


def shape(frame, x, *, y=0.0, z=0.8, rz=0.0, dx=4.5, dy=1.9, dz=1.6, outside=False):
    return {
        "frame": frame,
        "points": [x, y, z, 0, 0, rz, dx, dy, dz] + [0] * 7,
        "outside": outside,
        "occluded": False,
    }


def row(tid, label, shapes):
    return {"id": tid, "label": label, "attributes": {}, "shapes": shapes}


def identity_ego(n, dt=0.1):
    return EgoPoses({f: EgoFrame(np.eye(4), f * dt) for f in range(n)})


def moving_ego(n, speed=0.0, dt=0.1):
    """Ego driving +x at `speed` m/s."""
    out = {}
    for f in range(n):
        m = np.eye(4)
        m[0, 3] = speed * f * dt
        out[f] = EgoFrame(m, f * dt)
    return EgoPoses(out)


class BuildTracksTests(unittest.TestCase):
    def test_malformed_cuboid_is_reported_not_repaired(self):
        rows = [
            row(1, "car", [shape(0, 5, dx=0.0)]),  # zero length
            row(2, "car", [shape(0, 5)]),
        ]
        tracks, skipped = build_tracks(rows)
        self.assertEqual([t.track_id for t in tracks], [2])
        self.assertEqual(len(skipped), 1)
        self.assertEqual(skipped[0]["track_id"], 1)
        viol = invalid_cuboid_violations(skipped)
        self.assertEqual(viol[0]["legacy_code"], "GEO-SIZE")
        self.assertEqual(viol[0]["severity"], "critical")

    def test_non_finite_cuboid_skipped(self):
        rows = [row(1, "car", [shape(0, float("nan"))])]
        tracks, skipped = build_tracks(rows)
        self.assertEqual(tracks, [])
        self.assertEqual(len(skipped), 1)

    def test_duplicate_frame_skipped(self):
        rows = [row(1, "car", [shape(0, 1), shape(0, 2)])]
        tracks, skipped = build_tracks(rows)
        self.assertEqual(tracks, [])
        self.assertEqual(len(skipped), 1)


class Tier1RunTests(unittest.TestCase):
    def test_clean_track_with_ego_has_no_violations(self):
        rows = [row(1, "car", [shape(f, 10 + 0.5 * f) for f in range(10)])]
        res = run_tier1(rows, ego=identity_ego(10), job_frames=range(0, 10))
        self.assertTrue(res.ok, res.error)
        self.assertEqual(res.violations, [])
        self.assertTrue(res.engine["ego_covers_all_tracks"])

    def test_dimension_jitter_carries_lock_median_proposal(self):
        shapes = [shape(f, 10 + 0.5 * f) for f in range(10)]
        shapes[4] = shape(4, 12, dx=6.5)
        res = run_tier1([row(1, "car", shapes)], ego=identity_ego(10), job_frames=range(10))
        jit = [v for v in res.violations if v["finding_type"] == "DIMENSION_JITTER"]
        self.assertTrue(jit)
        self.assertEqual(jit[0]["legacy_code"], "TRK-SIZE")
        self.assertEqual(jit[0]["proposal"]["action"], "LOCK_MEDIAN_DIMS")

    def test_replacing_legacy_check_never_weakens_gate_severity(self):
        """Legacy scale_jitter filed `major` (blocking); taxonomy TRK-SIZE defaults to `minor`."""
        shapes = [shape(f, 10 + 0.5 * f) for f in range(10)]
        shapes[4] = shape(4, 12, dx=5.0)  # ~11% jitter: engine says WARNING, legacy said major
        res = run_tier1([row(1, "car", shapes)], ego=identity_ego(10), job_frames=range(10))
        jit = [v for v in res.violations if v["finding_type"] == "DIMENSION_JITTER"]
        self.assertTrue(jit)
        self.assertEqual(jit[0]["severity"], "major")

    def test_sampled_clouds_do_not_fake_zero_support_on_unsampled_frames(self):
        """Engine reads a missing per-frame count as 0; with 1 sampled cloud of 10 frames
        that used to file a ghost on the 9 frames that were simply not loaded."""
        rng = np.random.default_rng(0)
        # dense blob inside the box at x=10 on frame 0 only, plus some ground
        blob = rng.uniform([7.8, -0.9, 0.1], [12.2, 0.9, 1.5], size=(400, 3))
        ground = np.c_[rng.uniform(0, 30, 2000), rng.uniform(-10, 10, 2000), np.zeros(2000)]
        clouds = {0: np.vstack([blob, ground])}
        shapes = [shape(f, 10.0) for f in range(10)]
        res = run_tier1([row(1, "car", shapes)], ego=identity_ego(10), point_clouds=clouds,
                        job_frames=range(10))
        ghosts = [v for v in res.violations if v["finding_type"] == "CLOSE_RANGE_ZERO_SUPPORT"]
        self.assertTrue(all(0 in v["frames"] and len(v["frames"]) == 1 for v in ghosts), ghosts)
        self.assertFalse(any(v["frame"] != 0 for v in ghosts))

    def test_heading_flip_detected_in_world_frame(self):
        shapes = [shape(f, 10 + 0.5 * f) for f in range(10)]
        # moving +x but heading reversed on frames 3..9
        for f in range(3, 10):
            shapes[f] = shape(f, 10 + 0.5 * f, rz=math.pi)
        res = run_tier1([row(1, "car", shapes)], ego=identity_ego(10), job_frames=range(10))
        types = {v["finding_type"] for v in res.violations}
        self.assertTrue(
            types & {"YAW_INVERSION_180", "ANGULAR_JERK_9DOF"},
            f"expected a heading finding, got {types}",
        )

    def test_ego_turn_does_not_make_parked_car_a_jump(self):
        """A parked car stays still in the world; ego motion alone must not raise TRK-JUMP."""
        ego = moving_ego(10, speed=8.0)
        shapes = []
        for f in range(10):
            # car stays at world x=30; in vehicle frame it slides by -8*0.1 per frame
            shapes.append(shape(f, 30 - 8.0 * f * 0.1))
        res = run_tier1([row(1, "car", shapes)], ego=ego, job_frames=range(10))
        jumps = [v for v in res.violations if v["legacy_code"] == "TRK-JUMP"]
        self.assertEqual(jumps, [], jumps)

    def test_no_ego_reports_not_evaluable_instead_of_guessing(self):
        shapes = [shape(f, 10 + 0.5 * f) for f in range(6)]
        res = run_tier1([row(1, "car", shapes)], ego=None, job_frames=range(6))
        self.assertTrue(res.ok, res.error)
        self.assertFalse(res.engine["ego_covers_all_tracks"])
        self.assertTrue(res.not_evaluable)
        self.assertEqual(res.not_evaluable[0]["finding_type"], "WORLD_KINEMATICS_NOT_EVALUABLE")
        # kinematic naive checks must NOT be declared superseded
        self.assertNotIn("step_jump", res.superseded_sub_keys())
        self.assertIn("scale_jitter", res.superseded_sub_keys())

    def test_axis_swap_for_vehicle(self):
        shapes = [shape(f, 10 + 0.5 * f, dx=1.9, dy=4.5) for f in range(6)]
        res = run_tier1([row(1, "car", shapes)], ego=identity_ego(6), job_frames=range(6))
        swap = [v for v in res.violations if v["finding_type"] == "QD010_AXIS_SWAP"]
        self.assertTrue(swap)
        self.assertEqual(swap[0]["proposal"]["action"], "SWAP_LENGTH_WIDTH_AND_TURN_90")

    def test_duplicate_cuboids_flagged(self):
        a = [shape(f, 10) for f in range(4)]
        b = [shape(f, 10.1) for f in range(4)]
        res = run_tier1(
            [row(1, "car", a), row(2, "car", b)], ego=identity_ego(4), job_frames=range(4)
        )
        self.assertTrue(any(v["finding_type"] == "DUPLICATE_CUBOID" for v in res.violations))

    def test_g16_not_demanded_when_track_runs_to_job_end(self):
        shapes = [shape(f, 10 + 0.5 * f) for f in range(4)]
        res = run_tier1([row(1, "car", shapes)], ego=identity_ego(4), job_frames=range(4))
        self.assertFalse(any(v["rule_id"] == "G16" for v in res.violations))

    def test_g16_still_reported_when_track_ends_mid_job(self):
        shapes = [shape(f, 10 + 0.5 * f) for f in range(3)]  # never closed, job is 10 long
        res = run_tier1([row(1, "car", shapes)], ego=identity_ego(10), job_frames=range(10))
        self.assertTrue(any(v["rule_id"] == "G16" for v in res.violations))

    def test_violation_shape_has_what_defect_matrix_needs(self):
        shapes = [shape(f, 10 + 0.5 * f) for f in range(10)]
        shapes[4] = shape(4, 12, dx=6.5)
        res = run_tier1([row(7, "car", shapes)], ego=identity_ego(10), job_frames=range(10))
        v = res.violations[0]
        for k in ("legacy_code", "severity", "track_id", "frame", "frames", "message", "sub_key", "pose"):
            self.assertIn(k, v)
        self.assertEqual(v["track_id"], 7)
        self.assertEqual(len(v["pose"]), 9)
        self.assertIn(v["severity"], ("critical", "major", "minor"))

    def test_engine_failure_returns_ok_false(self):
        bad = [{"id": 1, "label": "car", "shapes": [{"frame": 0}]}]  # no points key
        res = run_tier1(bad, ego=None)
        self.assertTrue(res.ok)  # skipped, reported
        self.assertEqual(len(res.skipped_tracks), 1)


class EgoLoadTests(unittest.TestCase):
    def _write(self, d, frames):
        p = Path(d) / "ego_poses.json"
        p.write_text(json.dumps({"frames": frames}))
        return p

    def test_missing_file(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(load_ego_poses([d]))

    def test_corrupt_file_is_none_not_exception(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "ego_poses.json").write_text("{not json")
            self.assertIsNone(load_ego_poses([d]))

    def test_valid_file(self):
        with tempfile.TemporaryDirectory() as d:
            self._write(
                d,
                [
                    {
                        "cvat_frame_index": 0,
                        "timestamp_seconds": 1.0,
                        "pose_transform_world": np.eye(4).tolist(),
                    }
                ],
            )
            ego = load_ego_poses(["/nonexistent", d])
            self.assertIsNotNone(ego)
            self.assertIn(0, ego)


if __name__ == "__main__":
    unittest.main()
