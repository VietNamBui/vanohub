# SPDX-License-Identifier: MIT

import math
import random
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured
from django.test import override_settings

from cvat_ext.apps import verify_upstream_contracts
from cvat_ext.defect_matrix import (
    compute_spatial_frame_overlaps,
    get_task_defect_thresholds,
    interpolate_track_poses,
    normalize_thresholds,
    save_task_defect_thresholds,
)


def _naive_overlaps(items: list[tuple[int, list[float]]], ratio: float) -> set[int]:
    out: set[int] = set()
    n = len(items)
    for i in range(n):
        tid_a, pa = items[i]
        ra = ratio * min(pa[6], pa[7])
        for j in range(i + 1, n):
            tid_b, pb = items[j]
            rb = ratio * min(pb[6], pb[7])
            if abs(pa[2] - pb[2]) < 0.5 * (pa[8] + pb[8]):
                if math.hypot(pa[0] - pb[0], pa[1] - pb[1]) < (ra + rb):
                    out.add(tid_a)
                    out.add(tid_b)
    return out


class HardeningContractAndMatrixTests(unittest.TestCase):
    def test_upstream_contracts_pass_against_live_cvat(self):
        verify_upstream_contracts()

    def test_upstream_contracts_fail_fast_on_renamed_viewset_or_action(self):
        from cvat.apps.engine import views as engine_views

        with mock.patch.object(engine_views, "IssueViewSet", None):
            with self.assertRaises(ImproperlyConfigured):
                verify_upstream_contracts()

        class DummyBrokenJobViewSet(engine_views.JobViewSet):
            annotations = None  # type: ignore[assignment]

        with mock.patch.object(engine_views, "JobViewSet", DummyBrokenJobViewSet):
            with self.assertRaises(ImproperlyConfigured):
                verify_upstream_contracts()

    def test_spatial_grid_overlaps_match_naive_pairwise_exact(self):
        rng = random.Random(20261104)
        items: list[tuple[int, list[float]]] = []
        for tid in range(1, 160):
            x = rng.uniform(-35.0, 35.0)
            y = rng.uniform(-35.0, 35.0)
            z = rng.uniform(-1.5, 2.0)
            dx = rng.uniform(0.5, 8.0)
            dy = rng.uniform(0.5, 3.5)
            dz = rng.uniform(1.0, 3.5)
            items.append((tid, [x, y, z, 0.0, 0.0, 0.0, dx, dy, dz]))

        for ratio in (0.20, 0.35, 0.65):
            expected = _naive_overlaps(items, ratio)
            actual = compute_spatial_frame_overlaps(items, ratio)
            self.assertEqual(actual, expected)

    def test_shared_task_thresholds_roundtrip_and_clamp(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store_file = Path(tmpdir) / "thresholds.json"
            with override_settings(DEFECT_MATRIX_THRESHOLDS_FILE=str(store_file)):
                cache.delete("cvat_ext:defect_matrix:thresholds:task:99991")
                saved = save_task_defect_thresholds(
                    99991,
                    {
                        "scaleTolerancePct": 15,
                        "minZ": 4.0,
                        "maxZ": -2.5,  # intentionally inverted -> should normalize to [-2.5, 4.0]
                        "maxYawJumpDeg": 30,
                    },
                )
                self.assertEqual(saved["scale_tolerance_pct"], 15.0)
                self.assertEqual(saved["min_z"], -2.5)
                self.assertEqual(saved["max_z"], 4.0)
                self.assertEqual(saved["max_yaw_jump_deg"], 30.0)

                # Clear Redis cache to verify persistent file reload
                cache.delete("cvat_ext:defect_matrix:thresholds:task:99991")
                reloaded = get_task_defect_thresholds(99991)
                self.assertEqual(reloaded, saved)

    def test_interpolate_track_poses_wraps_yaw_across_pi_and_stops_at_outside(self):
        shapes = [
            {"frame": 0, "outside": False, "points": [0, 0, 0, 0, 0, 3.04, 4, 2, 1.5]},
            {"frame": 2, "outside": False, "points": [4, 0, 0, 0, 0, -3.04, 4, 2, 1.5]},
            {"frame": 4, "outside": True, "points": [8, 0, 0, 0, 0, -3.04, 4, 2, 1.5]},
        ]
        poses = interpolate_track_poses(shapes, stop_frame=6)
        self.assertEqual(sorted(poses.keys()), [0, 1, 2, 3])
        # Shortest angular path between +3.04 and -3.04 passes near +/-pi, NOT 0!
        self.assertGreater(abs(poses[1][5]), 2.9)

    def test_normalize_thresholds_rejects_nan_and_bounds(self):
        norm = normalize_thresholds({"scale_tolerance_pct": "nan", "max_distance_m": 99999})
        self.assertEqual(norm["scale_tolerance_pct"], 10.0)
        self.assertEqual(norm["max_distance_m"], 500.0)

