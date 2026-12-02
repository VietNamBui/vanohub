# SPDX-License-Identifier: MIT
"""
Host-only tests for the 3D ground-truth honeypot comparison. No database, never a live stack.
The stubbed end-to-end test is skipped when the real ``cvat`` package is importable.

    python3 -I -m unittest cvat_ext.tests.test_quality_3d_audit
"""

import importlib.util
import math
import sys
import tempfile
import types
import unittest
from types import SimpleNamespace
from unittest import mock

from cvat_ext.core_3d.cuboid9 import Cuboid9
from cvat_ext.quality_3d_audit import AnnotationRef3D, compare_3d_sequences

_HAS_CVAT = importlib.util.find_spec("cvat") is not None


def ref(obj_id, x, *, y=0.0, label="car", yaw=0.0, dx=4.5, dy=1.9, dz=1.6, obj_type="track", job=1):
    return AnnotationRef3D(
        job_id=job, obj_id=obj_id, obj_type=obj_type, label=label,
        cuboid=Cuboid9.from_cvat([x, y, 0.8, 0, 0, yaw, dx, dy, dz]),
    )


def types_of(rep):
    return [c["type"] for c in rep["conflicts"]]


class CompareTests(unittest.TestCase):
    def test_identical_is_clean(self):
        gt = {f: [ref(1, 10 + f)] for f in range(5)}
        ds = {f: [ref(9, 10 + f, job=2)] for f in range(5)}
        rep = compare_3d_sequences(gt, ds, range(5))
        self.assertEqual(rep["conflicts"], [])
        self.assertEqual(rep["recall"], 1.0)
        self.assertEqual(rep["precision"], 1.0)
        self.assertEqual(rep["missing_gt_objects"], [])

    def test_missing_object_is_reported_per_frame_and_per_gt_object(self):
        gt = {f: [ref(1, 10.0), ref(2, 10.0, y=8.0)] for f in range(6)}
        ds = {f: [ref(9, 10.0, job=2)] for f in range(6)}
        rep = compare_3d_sequences(gt, ds, range(6))
        self.assertEqual(rep["missing_annotations"], 6)
        self.assertEqual(types_of(rep).count("missing_annotation"), 6)
        self.assertEqual(len(rep["missing_gt_objects"]), 1)
        m = rep["missing_gt_objects"][0]
        self.assertEqual(m["gt_obj_id"], 2)
        self.assertEqual(m["num_frames"], 6)
        self.assertEqual(m["severity"], "critical")  # 12.8 m <= 25 m
        self.assertTrue(all(c["taxonomy_code"] == "EXI-MISS" for c in rep["conflicts"]))
        # internal helper keys must not leak into the response
        self.assertFalse(any(k.startswith("_") for c in rep["conflicts"] for k in c))

    def test_far_missing_object_is_major(self):
        gt = {0: [ref(1, 40.0)]}
        rep = compare_3d_sequences(gt, {0: []}, [0])
        self.assertEqual(rep["missing_gt_objects"][0]["severity"], "major")

    def test_extra_object(self):
        gt = {0: [ref(1, 10.0)]}
        ds = {0: [ref(9, 10.0, job=2), ref(8, 30.0, y=5.0, job=2)]}
        rep = compare_3d_sequences(gt, ds, [0])
        self.assertEqual(rep["extra_annotations"], 1)
        self.assertIn("extra_annotation", types_of(rep))

    def test_class_mismatch(self):
        rep = compare_3d_sequences({0: [ref(1, 10.0)]}, {0: [ref(9, 10.0, label="truck", job=2)]}, [0])
        self.assertIn("mismatching_label", types_of(rep))

    def test_heading_flip_is_caught_although_iou_is_identical(self):
        rep = compare_3d_sequences({0: [ref(1, 10.0)]}, {0: [ref(9, 10.0, yaw=math.pi, job=2)]}, [0])
        self.assertIn("mismatching_direction", types_of(rep))
        self.assertEqual(rep["matched_cuboids"], 1)

    def test_loose_box_is_low_overlap(self):
        rep = compare_3d_sequences({0: [ref(1, 10.0)]}, {0: [ref(9, 10.0, dx=6.5, dy=2.8, job=2)]}, [0])
        self.assertIn("low_overlap", types_of(rep))

    def test_id_switch(self):
        gt = {f: [ref(1, 10 + f)] for f in range(4)}
        ds = {f: [ref(9 if f < 2 else 7, 10 + f, job=2)] for f in range(4)}
        rep = compare_3d_sequences(gt, ds, range(4))
        self.assertEqual(rep["track_switches"], 1)

    def test_size_drift(self):
        gt = {f: [ref(1, 10 + f)] for f in range(5)}
        ds = {f: [ref(9, 10 + f, dx=4.5 if f != 2 else 5.2, job=2)] for f in range(5)}
        rep = compare_3d_sequences(gt, ds, range(5))
        self.assertEqual(rep["size_drifts"], 1)

    def test_only_validation_frames_are_compared(self):
        gt = {0: [ref(1, 10.0)], 1: [ref(1, 11.0)]}
        rep = compare_3d_sequences(gt, {}, [1])
        self.assertEqual(rep["missing_annotations"], 1)
        self.assertEqual(rep["evaluated_frames_count"], 1)


# ------------------------------------------------------------------ stubbed end-to-end
if not _HAS_CVAT:
    try:
        from django.conf import settings as dj_settings

        if not dj_settings.configured:
            dj_settings.configure(
                ISSUE_GATE_ENABLED=False,
                ISSUE_GATE_TAXONOMY_PATH=None,
                ISSUE_GATE_JOB_TAXONOMY_FILE=None,
                ISSUE_GATE_UNTYPED_POLICY="block",
                QC_DEFAULT_CONFIG_PATH=None,
                CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}},
            )
        _HAS_DJANGO = True
    except ImportError:  # pragma: no cover
        _HAS_DJANGO = False
else:
    _HAS_DJANGO = False


class _QS(list):
    def select_related(self, *a, **k):
        return self

    def prefetch_related(self, *a, **k):
        return self

    def order_by(self, *a, **k):
        return self

    def all(self):
        return self

    def exclude(self, **k):
        excl = k.get("id")
        return _QS(x for x in self if getattr(x, "id", None) != excl)

    def first(self):
        return self[0] if self else None


def _tshape(frame, x, y=0.0, outside=False):
    return SimpleNamespace(
        frame=frame, points=[x, y, 0.8, 0, 0, 0, 4.5, 1.9, 1.6] + [0] * 7,
        outside=outside, occluded=False, type="cuboid",
    )


def _ltrack(tid, shapes, label="car"):
    return SimpleNamespace(id=tid, label=SimpleNamespace(name=label), shapes=_QS(shapes))


class _JobType:
    ANNOTATION = "annotation"
    GROUND_TRUTH = "ground_truth"


def _models(job, gt_job, tracks_by_job):
    class JobMgr:
        def select_related(self, *a, **k):
            return self

        def get(self, id):
            return job if id == job.id else gt_job

        def filter(self, **k):
            if k.get("type") == _JobType.GROUND_TRUTH:
                return _QS([gt_job] if gt_job is not None else [])
            return _QS()

    class TrackMgr:
        def filter(self, job):
            return _QS(tracks_by_job.get(job.id, []))

    class ShapeMgr:
        def filter(self, **k):
            return _QS()

    m = types.ModuleType("cvat.apps.engine.models")
    m.Job = SimpleNamespace(objects=JobMgr())
    m.JobType = _JobType
    m.LabeledTrack = SimpleNamespace(objects=TrackMgr())
    m.LabeledShape = SimpleNamespace(objects=ShapeMgr())
    m.ShapeType = SimpleNamespace(CUBOID="cuboid")
    return {
        "cvat": types.ModuleType("cvat"),
        "cvat.apps": types.ModuleType("cvat.apps"),
        "cvat.apps.engine": types.ModuleType("cvat.apps.engine"),
        "cvat.apps.engine.models": m,
    }


def _segment(task, frame_set, start, stop):
    return SimpleNamespace(task=task, frame_set=frame_set, start_frame=start, stop_frame=stop, task_id=task.id)


@unittest.skipIf(_HAS_CVAT, "real cvat importable: refusing to run stubbed test inside CVAT")
@unittest.skipUnless(_HAS_DJANGO, "django not installed")
class ComputeAuditStubbed(unittest.TestCase):
    def _run(self, *, data_start=0, step=1, gt=True, deleted=False):
        tmp = tempfile.mkdtemp()
        data = SimpleNamespace(
            start_frame=data_start, get_frame_step=lambda: step, get_data_dirname=lambda: tmp,
        )
        task = SimpleNamespace(id=5, data=data, dimension="3d")
        # data-space frame numbers for task frames 0..9
        data_frames = [data_start + i * step for i in range(10)]
        job = SimpleNamespace(
            id=10, type=_JobType.ANNOTATION, segment=_segment(task, range(data_frames[0], data_frames[-1] + step, step), 0, 9),
            issues=_QS(),
        )
        gt_job = SimpleNamespace(
            id=11, type=_JobType.GROUND_TRUTH,
            segment=_segment(task, {data_frames[2], data_frames[5], data_frames[8]}, 0, 9),
        ) if gt else None
        gt_tracks = [
            _ltrack(100, [_tshape(f, 10 + f) for f in range(10)]),
            _ltrack(101, [_tshape(f, 10 + f, y=8.0) for f in range(10)]),
        ]
        ds_tracks = [_ltrack(200, [_tshape(f, 10 + f) for f in range(10)])]
        if not deleted:
            ds_tracks.append(_ltrack(201, [_tshape(f, 10 + f, y=8.0) for f in range(10)]))
        mods = _models(job, gt_job, {10: ds_tracks, 11: gt_tracks})
        from cvat_ext import defect_matrix as dm
        from cvat_ext import quality_3d_audit as qa

        with mock.patch.dict(sys.modules, mods), mock.patch.object(
            dm, "evaluate_job_qc_rules",
            return_value={"violations": [], "engine": {"ego_covers_all_tracks": False}},
        ):
            return qa.compute_job_3d_quality_audit(10)

    def test_clean_job_against_gt(self):
        res = self._run()
        self.assertEqual(res["ground_truth_status"], "EVALUATED")
        self.assertEqual(res["ground_truth"]["validation_frames"], [2, 5, 8])
        self.assertEqual(res["ground_truth"]["missing_annotations"], 0)
        self.assertNotIn("priority_queue", res)

    def test_deleted_object_is_found_on_every_validation_frame(self):
        res = self._run(deleted=True)
        gtr = res["ground_truth"]
        self.assertEqual(gtr["missing_annotations"], 3)
        self.assertEqual([m["gt_obj_id"] for m in gtr["missing_gt_objects"]], [101])
        self.assertEqual(gtr["missing_gt_objects"][0]["frames"], [2, 5, 8])

    def test_data_space_frames_are_converted_to_task_frames(self):
        """data.start_frame=100, step=2: frame_set holds 104/110/116 for task frames 2/5/8."""
        res = self._run(data_start=100, step=2, deleted=True)
        self.assertEqual(res["ground_truth_status"], "EVALUATED")
        self.assertEqual(res["ground_truth"]["validation_frames"], [2, 5, 8])
        self.assertEqual(res["ground_truth"]["missing_annotations"], 3)

    def test_no_gt_job(self):
        res = self._run(gt=False)
        self.assertEqual(res["ground_truth_status"], "NO_GROUND_TRUTH_JOB")
        self.assertIsNone(res["ground_truth"])


if __name__ == "__main__":
    unittest.main()
