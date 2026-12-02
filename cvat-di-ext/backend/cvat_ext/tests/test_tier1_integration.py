# SPDX-License-Identifier: MIT
"""
Host-only integration test: runs the real ``evaluate_job_qc_rules`` with fake Job/Track objects.

No database, no running CVAT. It is skipped whenever the real ``cvat`` package is importable
(i.e. inside the CVAT image), so it can never touch a live stack's data.

Run from features/di_ext/backend:
    python3 -I -m unittest cvat_ext.tests.test_tier1_integration
"""

import importlib.util
import json
import math
import sys
import tempfile
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

_HAS_CVAT = importlib.util.find_spec("cvat") is not None
try:
    import django  # noqa: F401
    from django.conf import settings as dj_settings

    _HAS_DJANGO = True
except ImportError:  # pragma: no cover
    _HAS_DJANGO = False

if _HAS_DJANGO and not _HAS_CVAT and not dj_settings.configured:
    dj_settings.configure(
        ISSUE_GATE_ENABLED=False,
        ISSUE_GATE_TAXONOMY_PATH=None,
        ISSUE_GATE_JOB_TAXONOMY_FILE=None,
        ISSUE_GATE_UNTYPED_POLICY="block",
        QC_DEFAULT_CONFIG_PATH=None,
        CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}},
    )


class _QS(list):
    """Minimal queryset: chainable no-ops + .all()."""

    def select_related(self, *a, **k):
        return self

    def prefetch_related(self, *a, **k):
        return self

    def order_by(self, *a, **k):
        return self

    def all(self):
        return self


def _shape(frame, x, *, rz=0.0, dx=4.5, dy=1.9, dz=1.6, outside=False):
    return SimpleNamespace(
        frame=frame,
        points=[x, 0.0, 0.8, 0.0, 0.0, rz, dx, dy, dz] + [0.0] * 7,
        outside=outside,
        occluded=False,
        type="cuboid",
        attributes=_QS(),
    )


def _track(tid, label, shapes):
    return SimpleNamespace(
        id=tid,
        label=SimpleNamespace(name=label, color="#ff0000"),
        shapes=_QS(shapes),
        attributes=_QS(),
    )


def _fake_models(tracks, start, stop, data_dir, images=None):
    task_data = SimpleNamespace(
        get_data_dirname=lambda: data_dir,
        images=_QS(images or []),
    )
    task = SimpleNamespace(
        id=1,
        data=task_data,
        get_labels=lambda: [SimpleNamespace(name="car")],
    )
    segment = SimpleNamespace(start_frame=start, stop_frame=stop, task=task, task_id=1)
    job = SimpleNamespace(id=99, segment=segment)

    class _JobMgr:
        def select_related(self, *a, **k):
            return self

        def get(self, id):
            return job

    class _TrackMgr:
        def filter(self, **k):
            return _QS(tracks)

    class _ShapeMgr:
        def filter(self, **k):
            return _QS()

    models = types.ModuleType("cvat.apps.engine.models")
    models.Job = SimpleNamespace(objects=_JobMgr())
    models.LabeledTrack = SimpleNamespace(objects=_TrackMgr())
    models.LabeledShape = SimpleNamespace(objects=_ShapeMgr())
    models.ShapeType = SimpleNamespace(CUBOID="cuboid")
    return {
        "cvat": types.ModuleType("cvat"),
        "cvat.apps": types.ModuleType("cvat.apps"),
        "cvat.apps.engine": types.ModuleType("cvat.apps.engine"),
        "cvat.apps.engine.models": models,
    }


@unittest.skipIf(_HAS_CVAT, "real cvat importable: refusing to run stubbed test inside CVAT")
@unittest.skipUnless(_HAS_DJANGO, "django not installed")
class EvaluateJobQcRulesWithTier1(unittest.TestCase):
    def _run(self, tracks, n_frames, *, ego=True, thresholds=None, pcd_frames=None):
        from cvat_ext import defect_matrix as dm

        with tempfile.TemporaryDirectory() as d:
            raw = Path(d) / "raw"
            raw.mkdir()
            if ego:
                frames = [
                    {
                        "cvat_frame_index": f,
                        "timestamp_seconds": f * 0.1,
                        "pose_transform_world": np.eye(4).tolist(),
                    }
                    for f in range(n_frames)
                ]
                (raw / "ego_poses.json").write_text(json.dumps({"frames": frames}))
            images = []
            for f in pcd_frames or []:
                name = f"f{f:03d}.pcd"
                pts = "\n".join(f"{x:.2f} {y:.2f} 0.0 1" for x in range(-20, 21, 2) for y in range(-20, 21, 2))
                n = pts.count("\n") + 1
                (raw / name).write_text(
                    "VERSION 0.7\nFIELDS x y z intensity\nSIZE 4 4 4 4\nTYPE F F F F\nCOUNT 1 1 1 1\n"
                    f"WIDTH {n}\nHEIGHT 1\nPOINTS {n}\nDATA ascii\n{pts}\n"
                )
                images.append(SimpleNamespace(frame=f, path=name))
            mods = _fake_models(tracks, 0, n_frames - 1, d, images=images)
            base = dm.normalize_thresholds(None)
            base.update(thresholds or {})
            with mock.patch.dict(sys.modules, mods), mock.patch.object(
                dm, "get_job_defect_thresholds", return_value=dm.normalize_thresholds(base)
            ), mock.patch.object(dm, "get_job_task_labels", return_value=["car"]):
                return dm.evaluate_job_qc_rules(99)

    def test_clean_job_passes_and_reports_engine(self):
        t = _track(1, "car", [_shape(f, 10 + 0.5 * f) for f in range(8)] + [_shape(8, 14, outside=True)])
        res = self._run([t], 10)
        self.assertEqual(res["qc_status"], "PASS", res["violations"])
        self.assertTrue(res["engine"]["tier1_ok"])
        self.assertTrue(res["engine"]["ego_poses"])
        self.assertIn("scale_jitter", res["engine"]["superseded_legacy_checks"])
        self.assertTrue(res["engine"]["not_covered"])  # must admit the blind spots

    def test_dimension_jitter_reported_once_with_proposal_not_twice(self):
        shapes = [_shape(f, 10 + 0.5 * f) for f in range(10)]
        shapes[4] = _shape(4, 12, dx=6.5)
        res = self._run([_track(1, "car", shapes)], 10)
        trk_size = [v for v in res["violations"] if "jitter" in v["ref_key"] or v.get("finding_type") == "DIMENSION_JITTER"]
        self.assertEqual(len(trk_size), 1, [v["ref_key"] for v in res["violations"]])
        self.assertEqual(trk_size[0]["proposal"]["action"], "LOCK_MEDIAN_DIMS")
        self.assertEqual(trk_size[0]["source"], "tier1")

    def test_without_ego_kinematics_not_evaluable_and_legacy_fallback_is_labelled(self):
        shapes = [_shape(f, 10 + 0.5 * f) for f in range(5)] + [_shape(5, 40)]
        res = self._run([_track(1, "car", shapes)], 10, ego=False)
        self.assertFalse(res["engine"]["ego_poses"])
        self.assertTrue(res["engine"]["not_evaluable"])
        self.assertNotIn("step_jump", res["engine"]["superseded_legacy_checks"])
        jumps = [v for v in res["violations"] if v["ref_key"].endswith(":step_jump")]
        self.assertTrue(jumps, "legacy jump check must still fire when Tier-1 cannot evaluate")
        self.assertIn("not ego-compensated", jumps[0]["message"])

    def test_tier1_disabled_falls_back_to_legacy_only(self):
        shapes = [_shape(f, 10 + 0.5 * f) for f in range(10)]
        shapes[4] = _shape(4, 12, dx=6.5)
        res = self._run([_track(1, "car", shapes)], 10, thresholds={"enable_tier1_engine": False})
        self.assertEqual(res["engine"].get("superseded_legacy_checks"), [])
        self.assertTrue(any(v["source"] == "legacy" for v in res["violations"]))
        self.assertFalse(any(v["source"] == "tier1" for v in res["violations"]))

    def test_engine_crash_falls_back_to_legacy(self):
        from cvat_ext import defect_matrix as dm

        shapes = [_shape(f, 10 + 0.5 * f) for f in range(10)]
        shapes[4] = _shape(4, 12, dx=6.5)
        with mock.patch.object(
            dm.tier1_bridge.Checker9DOF, "check_sequence", side_effect=RuntimeError("boom")
        ):
            res = self._run([_track(1, "car", shapes)], 10)
        self.assertFalse(res["engine"]["tier1_ok"])
        self.assertIn("boom", res["engine"]["tier1_error"])
        self.assertTrue(any(v["source"] == "legacy" for v in res["violations"]))  # legacy still ran
        # coverage must reflect the crash: no Tier-1 check counts as evaluated
        self.assertNotIn("yaw_inversion_180", res["evaluated_sub_keys"])
        self.assertNotIn("dimension_jitter", res["evaluated_sub_keys"])
        self.assertIn("scale_jitter", res["evaluated_sub_keys"])

    def test_engine_reports_cloud_frames(self):
        shapes = [_shape(f, 10 + 0.1 * f) for f in range(30)]
        off = self._run([_track(1, "car", shapes)], 30)
        self.assertEqual(off["engine"]["cloud_frames"], [])
        self.assertIsNone(off["engine"]["calibration"])
        on = self._run(
            [_track(1, "car", shapes)], 30, pcd_frames=range(30),
            thresholds={"tier1_use_point_clouds": True, "tier1_max_cloud_frames": 20,
                        "tier1_cloud_block_len": 10},
        )
        self.assertTrue(on["engine"]["tier1_ok"], on["engine"]["tier1_error"])
        self.assertEqual(on["engine"]["cloud_frames"], list(range(0, 10)) + list(range(20, 30)))
        self.assertEqual(on["engine"]["calibration"]["status"], "provisional")

    def test_evaluated_sub_keys_with_engine_and_ego(self):
        shapes = [_shape(f, 10 + 0.5 * f) for f in range(10)]
        res = self._run([_track(1, "car", shapes)], 10)
        ev = set(res["evaluated_sub_keys"])
        self.assertIn("dimension_jitter", ev)
        self.assertIn("yaw_inversion_180", ev)
        self.assertNotIn("scale_jitter", ev)  # superseded legacy check did not run
        self.assertNotIn("loose_cuboid", ev)  # point clouds off

    def test_without_ego_kinematic_tier1_checks_not_claimed(self):
        shapes = [_shape(f, 10 + 0.5 * f) for f in range(10)]
        res = self._run([_track(1, "car", shapes)], 10, ego=False)
        ev = set(res["evaluated_sub_keys"])
        self.assertNotIn("yaw_inversion_180", ev)
        self.assertIn("step_jump", ev)  # legacy fallback ran

    def test_malformed_cuboid_becomes_a_violation(self):
        bad = _track(2, "car", [_shape(0, 5, dx=0.0)])
        good = _track(1, "car", [_shape(f, 10) for f in range(3)])
        res = self._run([good, bad], 4)
        self.assertTrue(
            any(v["track_id"] == 2 and v.get("finding_type") == "INVALID_DIMENSIONS" for v in res["violations"]),
            res["violations"],
        )

    def test_capabilities_and_uncalibrated_preset_suppress_axis_and_z_assumptions(self):
        # Vehicle with dx < dy and extreme Z=8.0m under uncalibrated preset must NOT fire x_forward or z_range
        s = _shape(0, 12.0, dx=1.9, dy=4.5)
        s.points[2] = 8.0
        res = self._run([_track(1, "car", [s])], 4, ego=False, thresholds={"coord_preset": "uncalibrated"})
        self.assertEqual(res["capabilities"]["coord_preset"], "uncalibrated")
        self.assertFalse(res["capabilities"]["has_ego_poses"])
        self.assertEqual(res["capabilities"]["world_kinematics"], "disabled_no_ego")
        self.assertEqual(res["capabilities"]["ground_contact"], "disabled_uncalibrated")
        self.assertEqual(res["capabilities"]["heading_checks"], "disabled_uncalibrated")
        sub_keys = [v["ref_key"].split(":")[-1] for v in res["violations"]]
        self.assertNotIn("x_forward", sub_keys)
        self.assertNotIn("qd010_axis_swap", sub_keys)
        self.assertNotIn("z_range", sub_keys)


if __name__ == "__main__":
    unittest.main()
