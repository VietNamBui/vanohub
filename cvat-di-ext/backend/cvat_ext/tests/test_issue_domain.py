# SPDX-License-Identifier: MIT

import unittest

from cvat_ext.core_3d.stats import wilson_interval, wilson_lower_bound
from cvat_ext.defect_matrix import issue_canonical_ref
from cvat_ext.issue_domain import (
    IssueEnvelope,
    decode_3d_binding,
    encode_3d_position,
    format_frames_tag,
    format_params_tag,
    is_lifecycle_marker,
    parse_frames_tag,
    parse_params_tag,
)
from cvat_ext.issue_gate import summarize_issue_metadata


class DummyIssue:
    def __init__(self, position):
        self.position = position


class TestIssueDomain(unittest.TestCase):
    def test_issue_envelope_parsing_and_formatting(self):
        msg = "[GEO-HDG][major][REF:auto:E3:t10:yaw_jump] Heading flipped [FRAMES:12-25]"
        env = IssueEnvelope.parse(msg)
        self.assertIsNotNone(env)
        self.assertEqual(env.code, "GEO-HDG")
        self.assertEqual(env.severity, "major")
        self.assertEqual(env.ref, "auto:E3:t10:yaw_jump")
        self.assertEqual(env.clean_message, "Heading flipped")
        self.assertEqual(env.frames_span, (12, 25))
        self.assertEqual(env.format(), msg)

    def test_issue_envelope_fmt_pipeline_codes(self):
        msg = "[FMT-NAN][critical][REF:preqc:pipeline:nan_box] Box has NaN coordinates"
        env = IssueEnvelope.parse(msg)
        self.assertIsNotNone(env)
        self.assertEqual(env.code, "FMT-NAN")
        self.assertEqual(env.severity, "critical")
        self.assertEqual(env.ref, "preqc:pipeline:nan_box")
        self.assertEqual(env.clean_message, "Box has NaN coordinates")
        self.assertIsNone(env.frames_span)

    def test_lifecycle_markers(self):
        self.assertTrue(is_lifecycle_marker("[ADDRESSED] Fixed box yaw"))
        self.assertTrue(is_lifecycle_marker("[UNCLEAR]"))
        self.assertTrue(is_lifecycle_marker("[NOT-AN-ISSUE] False alarm"))
        self.assertTrue(is_lifecycle_marker("[REOPENED] Still broken"))
        self.assertTrue(is_lifecycle_marker("[RESOLVED] Auto-check passed"))
        self.assertFalse(is_lifecycle_marker("[GEO-HDG][major] Regular issue"))

    def test_frames_tag_helpers(self):
        self.assertEqual(parse_frames_tag("Some text [FRAMES:3-10]"), (3, 10))
        self.assertIsNone(parse_frames_tag("No frames tag"))
        self.assertEqual(format_frames_tag([5, 2, 8]), " [FRAMES:2-8]")
        self.assertEqual(format_frames_tag([]), "")

    def test_position_3d_binding(self):
        pos_trk = encode_3d_position([1.0, 2.0, 3.0, 0, 0, 0.5, 4.0, 2.0, 1.5], track_id=42)
        self.assertEqual(len(pos_trk), 16)
        self.assertEqual(pos_trk[10], 43.0)
        self.assertEqual(pos_trk[11], 0.0)
        tid, sid = decode_3d_binding(pos_trk)
        self.assertEqual(tid, 42)
        self.assertIsNone(sid)

        pos_shp = encode_3d_position([1.0, 2.0, 3.0], shape_id=99)
        self.assertEqual(pos_shp[11], 100.0)
        tid, sid = decode_3d_binding(pos_shp)
        self.assertIsNone(tid)
        self.assertEqual(sid, 99)

    def test_stats_wilson_interval(self):
        low, high = wilson_interval(0, 0)
        self.assertEqual((low, high), (0.0, 0.0))

        low, high = wilson_interval(10, 100)
        self.assertTrue(0.05 < low < 0.10)
        self.assertTrue(0.10 < high < 0.18)
        self.assertEqual(wilson_lower_bound(10, 100), low)

    def test_issue_canonical_ref_resolves_rebound_track_id(self):
        # Stored ref was generated before rebind on old track 15
        stored_ref = "auto:E3:t15:yaw_jump"
        # Issue was rebound to track 42 (slot 10 = 43.0)
        pos = [0.0] * 16
        pos[10] = 43.0
        iss = DummyIssue(pos)

        canon = issue_canonical_ref(iss, stored_ref)
        # Must resolve to t42 and map yaw_jump to canonical angular_jerk_9dof
        self.assertEqual(canon, "t42:angular_jerk_9dof")

    def test_params_tag_round_trip_and_sanitization(self):
        tag = format_params_tag({
            "class": "car",
            "L": "4.20m",
            "H": "3.10m",
            "violated": "H(oversize)",
            "prior_H": "1.10..2.60m",
            "bad;chars]": "val=1;2",
            "empty": None,
        })
        self.assertIn("[PARAMS:", tag)
        parsed = parse_params_tag(f"Dimensions error{tag}")
        self.assertEqual(parsed["class"], "car")
        self.assertEqual(parsed["H"], "3.10m")
        self.assertEqual(parsed["violated"], "H(oversize)")
        self.assertEqual(parsed["prior_H"], "1.10..2.60m")
        self.assertEqual(parsed["bad_chars"], "val:1 2")
        self.assertNotIn("empty", parsed)

    def test_issue_envelope_with_params_and_summarize_metadata(self):
        env_in = IssueEnvelope(
            code="GEO-SIZE",
            severity="major",
            ref="auto:E3:t7:size_bounds",
            clean_message="Dimensions outside car prior",
            frames_span=(4, 9),
            params={"class": "car", "H": "3.10m", "prior_H": "1.10..2.60m"},
        )
        wire = env_in.format()
        self.assertIn("[PARAMS:class=car;H=3.10m;prior_H=1.10..2.60m]", wire)
        self.assertIn("[FRAMES:4-9]", wire)

        env_out = IssueEnvelope.parse(wire)
        self.assertIsNotNone(env_out)
        self.assertEqual(env_out.clean_message, "Dimensions outside car prior")
        self.assertEqual(env_out.frames_span, (4, 9))
        self.assertEqual(env_out.params, {"class": "car", "H": "3.10m", "prior_H": "1.10..2.60m"})

        class DummyComment:
            def __init__(self, cid, message):
                self.id = cid
                self.message = message

        pos = encode_3d_position([1.0, 2.0, -0.5, 0, 0, 0.2, 4.2, 1.8, 3.1], track_id=7)
        dummy_iss = DummyIssue(pos)
        dummy_iss.resolved = False
        meta = summarize_issue_metadata(dummy_iss, comments=[DummyComment(1, wire)])
        self.assertEqual(meta["defect_code"], "GEO-SIZE")
        self.assertEqual(meta["bound_track_id"], 7)
        self.assertEqual(meta["params"]["H"], "3.10m")
        self.assertEqual(meta["frames_span"], [4, 9])


if __name__ == "__main__":
    unittest.main()
