"""Track-continuity and size-prior checks (pure Python, no Django needed)."""

import math
import unittest

from cvat_ext.core_3d import continuity_checks as cc


def shape(frame, x=10.0, y=0.0, yaw=0.0, dims=(4.5, 1.9, 1.6), outside=False):
    return {
        "frame": frame,
        "points": [x, y, 0.8, 0, 0, yaw, *dims, 0, 0, 0, 0, 0, 0, 0],
        "outside": outside,
    }


def moving(frames, **kw):
    return [shape(f, x=10 + 0.5 * f, **kw) for f in frames]


class InterruptionTests(unittest.TestCase):
    def run_gap(self, shapes, **kw):
        return cc.find_track_interruptions(
            1, "car", shapes, max_gap_frames=kw.get("gap", 3), link_distance_m=2.5
        )

    def test_drop_at_y_returns_at_y_plus_2_is_flagged(self):
        # visible 0..4, outside at 5, back at 7 (missing frames 5 and 6)
        shapes = moving(range(0, 5)) + [shape(5, x=12.5, outside=True)] + moving(range(7, 12))
        out = self.run_gap(shapes)
        self.assertEqual(len(out), 1)
        f = out[0]
        self.assertEqual(f.frames, (5, 7))
        self.assertEqual(f.severity, "major")  # reappears where it should be
        self.assertEqual(f.measurements["gap_frames"], 2)
        self.assertIn("5-7", f.recommendation)

    def test_long_gap_is_not_flagged(self):
        shapes = moving(range(0, 5)) + [shape(5, outside=True)] + moving(range(12, 15))
        self.assertEqual(self.run_gap(shapes), [])

    def test_reappearing_far_away_is_minor(self):
        shapes = moving(range(0, 5)) + [shape(5, outside=True)] + [shape(7, x=40.0)]
        out = self.run_gap(shapes)
        self.assertEqual([f.severity for f in out], ["minor"])

    def test_track_that_just_ends_is_not_an_interruption(self):
        shapes = moving(range(0, 5)) + [shape(5, outside=True)]
        self.assertEqual(self.run_gap(shapes), [])


class FragmentTests(unittest.TestCase):
    def tracks(self, b_x=13.0, b_label="truck", b_dims=(4.5, 1.9, 1.6)):
        a = {"id": 1, "label": "car", "shapes": moving(range(0, 5)) + [shape(5, outside=True)]}
        b = {"id": 2, "label": b_label, "shapes": [shape(7, x=b_x, dims=b_dims), shape(12, x=16, dims=b_dims)]}
        return [a, b]

    def find(self, tracks, gap=3):
        return cc.find_track_fragments(tracks, max_gap_frames=gap, link_distance_m=2.5)

    def test_split_object_is_linked(self):
        out = self.find(self.tracks())  # car/truck are one vehicle family
        self.assertEqual(len(out), 1)
        self.assertEqual((out[0].track_id, out[0].other_track_id), (1, 2))
        self.assertEqual(out[0].frames, (4, 7))
        self.assertIn("G15", out[0].recommendation)

    def test_far_away_new_track_is_not_linked(self):
        self.assertEqual(self.find(self.tracks(b_x=40.0)), [])

    def test_different_class_family_is_not_linked(self):
        self.assertEqual(self.find(self.tracks(b_label="pedestrian")), [])

    def test_very_different_size_is_not_linked(self):
        self.assertEqual(self.find(self.tracks(b_dims=(9.0, 3.0, 3.5))), [])

    def test_late_start_beyond_gap_is_not_linked(self):
        self.assertEqual(self.find(self.tracks(), gap=1), [])


class KeyframeYawTests(unittest.TestCase):
    def find(self, shapes, **kw):
        return cc.find_keyframe_yaw_jumps(1, shapes, max_yaw_deg=20, **kw)

    def test_delta_between_keyframes_is_flagged(self):
        out = self.find([shape(0), shape(4, yaw=math.radians(60))])
        self.assertEqual(len(out), 1)
        self.assertAlmostEqual(out[0].measurements["yaw_delta_deg"], 60, places=1)

    def test_within_threshold_is_clean(self):
        self.assertEqual(self.find([shape(0), shape(4, yaw=math.radians(18))]), [])

    def test_wraparound_is_not_a_jump(self):
        s = [shape(0, yaw=math.radians(179)), shape(3, yaw=math.radians(-179))]
        self.assertEqual(self.find(s), [])

    def test_flip_is_called_out(self):
        out = self.find([shape(0), shape(3, yaw=math.pi)])
        self.assertIn("flip", out[0].message)

    def test_span_one_and_wide_spans_are_left_to_other_checks(self):
        self.assertEqual(self.find([shape(0), shape(1, yaw=1.0)]), [])
        self.assertEqual(self.find([shape(0), shape(20, yaw=1.0)]), [])


class PriorTests(unittest.TestCase):
    def test_volume_and_height_ratio(self):
        self.assertAlmostEqual(cc.cuboid_volume(4.5, 1.9, 1.6), 13.68, places=2)
        self.assertTrue(cc.range_violation(cc.cuboid_volume(9, 3.5, 3.5), [4.0, 22.0]))
        self.assertFalse(cc.range_violation(13.68, [4.0, 22.0]))
        self.assertTrue(cc.range_violation(cc.height_over_width(4.5, 1.9, 0.5), [0.5, 1.4]))
        self.assertIsNone(cc.height_over_width(1, 0.01, 1))
        self.assertFalse(cc.range_violation(None, [0.5, 1.4]))


if __name__ == "__main__":
    unittest.main()
