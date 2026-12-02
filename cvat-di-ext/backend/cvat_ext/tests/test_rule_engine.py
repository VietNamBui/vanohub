# SPDX-License-Identifier: MIT

import struct
import tempfile
import unittest
from pathlib import Path
import numpy as np

from cvat_ext.defect_matrix import (
    load_pcd_points,
    count_points_in_frame_cuboids,
    evaluate_job_qc_rules,
    normalize_thresholds,
)
from cvat_ext.issue_gate import (
    UNCLEAR_MARKER,
    is_issue_unclear,
    get_issue_resolution_status,
)


class RuleEngineAndPCDTests(unittest.TestCase):
    def test_load_pcd_points_ascii(self):
        ascii_content = (
            "# .PCD v0.7 - Point Cloud Data file format\n"
            "VERSION 0.7\n"
            "FIELDS x y z intensity\n"
            "SIZE 4 4 4 4\n"
            "TYPE F F F F\n"
            "COUNT 1 1 1 1\n"
            "WIDTH 3\n"
            "HEIGHT 1\n"
            "VIEWPOINT 0 0 0 1 0 0 0\n"
            "POINTS 3\n"
            "DATA ascii\n"
            "1.0 2.0 3.0 10\n"
            "4.0 5.0 6.0 20\n"
            "7.0 8.0 9.0 30\n"
        )
        with tempfile.NamedTemporaryFile("w+", suffix=".pcd", delete=False) as f:
            f.write(ascii_content)
            f.flush()
            temp_path = f.name

        try:
            pts = load_pcd_points(temp_path)
            self.assertIsNotNone(pts)
            self.assertEqual(pts.shape, (3, 3))
            np.testing.assert_allclose(pts[0], [1.0, 2.0, 3.0])
            np.testing.assert_allclose(pts[1], [4.0, 5.0, 6.0])
            np.testing.assert_allclose(pts[2], [7.0, 8.0, 9.0])
        finally:
            Path(temp_path).unlink(missing_ok=True)

    def test_load_pcd_points_binary(self):
        header = (
            "# .PCD v0.7 - Point Cloud Data file format\n"
            "VERSION 0.7\n"
            "FIELDS x y z intensity\n"
            "SIZE 4 4 4 4\n"
            "TYPE F F F F\n"
            "COUNT 1 1 1 1\n"
            "WIDTH 2\n"
            "HEIGHT 1\n"
            "VIEWPOINT 0 0 0 1 0 0 0\n"
            "POINTS 2\n"
            "DATA binary\n"
        ).encode("ascii")

        # 2 points, 16 bytes each: x, y, z, intensity (all float32)
        pt1 = struct.pack("ffff", 1.5, -2.5, 3.5, 100.0)
        pt2 = struct.pack("ffff", -4.0, 5.0, 0.0, 50.0)
        data = header + pt1 + pt2

        with tempfile.NamedTemporaryFile("wb+", suffix=".pcd", delete=False) as f:
            f.write(data)
            f.flush()
            temp_path = f.name

        try:
            pts = load_pcd_points(temp_path)
            self.assertIsNotNone(pts)
            self.assertEqual(pts.shape, (2, 3))
            np.testing.assert_allclose(pts[0], [1.5, -2.5, 3.5])
            np.testing.assert_allclose(pts[1], [-4.0, 5.0, 0.0])
        finally:
            Path(temp_path).unlink(missing_ok=True)

    def test_count_points_in_frame_cuboids(self):
        # 10 points: 5 inside box at origin [0,0,0, 0,0,0, 2,2,2], 5 outside
        pts = np.array([
            [0.0, 0.0, 0.0],
            [0.5, 0.5, 0.5],
            [-0.8, 0.2, 0.1],
            [0.1, -0.7, 0.9],
            [0.9, 0.9, 0.9],
            [5.0, 5.0, 5.0],    # outside
            [0.0, 0.0, 3.0],    # outside Z
            [2.5, 0.0, 0.0],    # outside X
            [-10.0, 0.0, 0.0],  # outside
            [20.0, 20.0, 20.0], # outside
        ], dtype=np.float32)

        cuboids = [
            (101, [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 2.0, 2.0, 2.0]),
            (102, [5.0, 5.0, 5.0, 0.0, 0.0, 0.0, 1.0, 1.0, 1.0]),
            (103, [50.0, 50.0, 50.0, 0.0, 0.0, 0.0, 1.0, 1.0, 1.0]),
        ]

        counts = count_points_in_frame_cuboids(pts, cuboids)
        self.assertEqual(counts[101], 5)
        self.assertEqual(counts[102], 1)
        self.assertEqual(counts[103], 0)

    def test_unclear_marker_and_status(self):
        self.assertEqual(UNCLEAR_MARKER, "[UNCLEAR]")

        class DummyComment:
            def __init__(self, id_val, message):
                self.id = id_val
                self.message = message

        # Open issue with UNCLEAR marker
        comments_unclear = [
            DummyComment(1, "Why is this here?"),
            DummyComment(2, "[UNCLEAR] need lead check"),
        ]
        self.assertTrue(is_issue_unclear(comments_unclear))
        self.assertEqual(get_issue_resolution_status(resolved=False, comments=comments_unclear), "unclear")

        # Open issue without UNCLEAR marker
        comments_open = [DummyComment(1, "Normal issue")]
        self.assertFalse(is_issue_unclear(comments_open))
        self.assertEqual(get_issue_resolution_status(resolved=False, comments=comments_open), "open")

        # Resolved issue
        self.assertEqual(get_issue_resolution_status(resolved=True, comments=comments_unclear), "resolved")

    def test_normalize_thresholds_includes_simplified_taxonomy(self):
        thresh = normalize_thresholds({
            "use_simplified_taxonomy": True,
            "min_points_in_box": 5,
            "max_tilt_deg": 12.0,
            "aspect_ratio_priors": {
                "Car": {"min_ratio": 1.2, "max_ratio": 3.2}
            }
        })
        self.assertTrue(thresh["use_simplified_taxonomy"])
        self.assertEqual(thresh["min_points_in_box"], 5)
        self.assertEqual(thresh["max_tilt_deg"], 12.0)
        self.assertIn("car", thresh["aspect_ratio_priors"])
        self.assertEqual(thresh["aspect_ratio_priors"]["car"], [1.2, 3.2])

    def test_normalize_qc_round_rates_and_policy(self):
        from cvat_ext.defect_matrix import (
            DEFAULT_THRESHOLDS,
            normalize_l2_qc_round_rates,
            normalize_qc_round_policy,
            normalize_qc_round_rates,
            normalize_stage_cuboid_rate,
        )

        self.assertEqual(DEFAULT_THRESHOLDS["annotator_cuboid_rate"], 1.00)
        self.assertEqual(DEFAULT_THRESHOLDS["qc_round_cuboid_rates"], [1.00, 1.00, 1.00])
        self.assertEqual(DEFAULT_THRESHOLDS["l2_qc_round_cuboid_rates"], [1.00, 1.00])
        self.assertEqual(DEFAULT_THRESHOLDS["dept_head_cuboid_rate"], 1.00)
        self.assertEqual(DEFAULT_THRESHOLDS["qc_round_policy"], "warn")
        self.assertEqual(DEFAULT_THRESHOLDS["qc_min_dwell_ms"], 600)

        self.assertEqual(normalize_qc_round_rates([20, 50, 100]), [0.2, 0.5, 1.0])
        self.assertEqual(normalize_qc_round_rates("25, 60, 100"), [0.25, 0.6, 1.0])
        self.assertEqual(normalize_qc_round_rates([0.001, 150]), [0.01, 1.0])
        self.assertEqual(normalize_qc_round_rates([]), [1.0, 1.0, 1.0])
        self.assertEqual(normalize_l2_qc_round_rates([]), [1.0, 1.0])
        self.assertEqual(normalize_qc_round_rates("invalid", base=[0.3, 0.8]), [0.3, 0.8])
        self.assertEqual(normalize_stage_cuboid_rate(75, base=1.0), 0.75)
        self.assertEqual(normalize_stage_cuboid_rate(0.4, base=1.0), 0.4)
        self.assertEqual(normalize_stage_cuboid_rate(0, base=1.0), 0.0)
        self.assertEqual(normalize_stage_cuboid_rate("invalid", base=1.0), 1.0)

        self.assertEqual(normalize_qc_round_policy("BLOCK"), "block")
        self.assertEqual(normalize_qc_round_policy("Off"), "off")
        self.assertEqual(normalize_qc_round_policy("WARN"), "warn")
        self.assertEqual(normalize_qc_round_policy("invalid"), "warn")
        self.assertEqual(normalize_qc_round_policy("invalid", base="block"), "block")

        thresh = normalize_thresholds({
            "annotator_cuboid_rate": 85,
            "qc_round_cuboid_rates": "30, 70, 100",
            "l2_qc_round_cuboid_rates": [40, 80],
            "dept_head_cuboid_rate": 60,
            "qc_round_policy": "BLOCK",
            "qc_min_dwell_ms": 50,
        })
        self.assertEqual(thresh["annotator_cuboid_rate"], 0.85)
        self.assertEqual(thresh["qc_round_cuboid_rates"], [0.3, 0.7, 1.0])
        self.assertEqual(thresh["l2_qc_round_cuboid_rates"], [0.4, 0.8])
        self.assertEqual(thresh["dept_head_cuboid_rate"], 0.6)
        self.assertEqual(thresh["qc_round_policy"], "block")
        self.assertEqual(thresh["qc_min_dwell_ms"], 100)

