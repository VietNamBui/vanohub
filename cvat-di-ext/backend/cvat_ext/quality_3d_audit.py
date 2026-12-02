# SPDX-License-Identifier: MIT
"""
quality_3d_audit.py - 3D Ground-Truth Honeypot Comparison,
Temporal Track Switch / Size-Drift Checks, and QĐ-002 Wilson Acceptance Audit.

Ports the 3D geometry & multi-frame track comparison logic from `features/quality_3d`
(`oriented_cuboid_iou`, `headings_opposite`, `find_track_switches`, `find_size_drift`)
on top of `cvat_ext.core_3d` (`Cuboid9`, `iou_3d_oriented`, `bev_iou_oriented`,
`Track.materialise`, Hungarian assignment, and Wilson 95% confidence bounds)
with zero upstream CVAT model/migration changes.
"""

from __future__ import annotations

import math
import os
import random
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from statistics import median
from typing import Any

import numpy as np
try:
    from scipy.optimize import linear_sum_assignment
except (ImportError, AttributeError, Exception):
    def linear_sum_assignment(cost_matrix: Any) -> tuple[np.ndarray, np.ndarray]:
        cost = np.array(cost_matrix, copy=True)
        rows, cols = [], []
        for _ in range(min(cost.shape)):
            r, c = np.unravel_index(np.argmin(cost), cost.shape)
            if cost[r, c] == np.inf:
                break
            rows.append(int(r))
            cols.append(int(c))
            cost[r, :] = np.inf
            cost[:, c] = np.inf
        return np.array(rows, dtype=int), np.array(cols, dtype=int)

from cvat_ext.core_3d.stats import wilson_interval
from cvat_ext.core_3d.cuboid9 import Cuboid9
from cvat_ext.core_3d.track import EgoPoses, KeyShape, Track
from cvat_ext.core_3d.triage_3d import bev_iou_oriented, iou_3d_oriented

_MIN_SIZE_DRIFT_OBSERVATIONS = 3
_NARROW_CLASS_TOKENS = ("PEDESTRIAN", "PERSON", "CYCLIST", "BICYCLE", "MOTORCYCLE", "SIGN", "ANIMAL")


@dataclass(frozen=True)
class AnnotationRef3D:
    job_id: int
    obj_id: int
    obj_type: str  # "track" | "shape"
    label: str
    cuboid: Cuboid9


@dataclass(frozen=True)
class MatchedPair3D:
    frame_id: int
    gt: AnnotationRef3D
    ds: AnnotationRef3D
    iou_3d: float
    bev_iou: float
    center_dist_m: float


def headings_opposite_cuboid9(box_a: Cuboid9, box_b: Cuboid9) -> bool:
    """True when two 3D cuboids face > 90° apart along their local +X forward axes.

    3D IoU is invariant to a 180° yaw flip; comparing rotated +X unit vectors in R^3
    avoids Euler wrap-around singularities near +/-pi.
    """
    fwd_a = box_a.rotation[:, 0]
    fwd_b = box_b.rotation[:, 0]
    return float(np.dot(fwd_a, fwd_b)) < 0.0


def _tight_iou_threshold(label: str, range_m: float) -> float:
    up = label.strip().upper()
    is_narrow = any(tok in up for tok in _NARROW_CLASS_TOKENS)
    if is_narrow:
        return 0.50 if range_m < 30.0 else 0.40
    return 0.70 if range_m < 30.0 else 0.55


def _is_narrow_class(label: str) -> bool:
    up = label.strip().upper()
    return any(tok in up for tok in _NARROW_CLASS_TOKENS)


def find_track_switches_3d(pairs: Iterable[MatchedPair3D]) -> list[dict[str, Any]]:
    """Detects frames where a Ground-Truth track switches to matching a different job track ID."""
    by_gt_track: dict[tuple[int, int], list[MatchedPair3D]] = defaultdict(list)
    for pair in pairs:
        if pair.gt.obj_type == "track":
            by_gt_track[(pair.gt.job_id, pair.gt.obj_id)].append(pair)

    conflicts: list[dict[str, Any]] = []
    for gt_key, track_pairs in by_gt_track.items():
        prev: MatchedPair3D | None = None
        for pair in sorted(track_pairs, key=lambda p: p.frame_id):
            if pair.ds.obj_type != "track":
                prev = None
                continue
            if prev is not None and prev.ds.obj_id != pair.ds.obj_id:
                conflicts.append(
                    {
                        "frame": pair.frame_id,
                        "type": "mismatching_track",
                        "taxonomy_code": "TRK-IDSW",
                        "severity": "major",
                        "gt_track_id": gt_key[1],
                        "ds_track_id": pair.ds.obj_id,
                        "prev_ds_track_id": prev.ds.obj_id,
                        "iou_3d": round(pair.iou_3d, 4),
                        "message": (
                            f"Track ID switch on frame {pair.frame_id}: GT track #{gt_key[1]} "
                            f"switched from job track #{prev.ds.obj_id} to #{pair.ds.obj_id}."
                        ),
                    }
                )
            prev = pair
    return conflicts


def find_size_drift_3d(
    pairs: Iterable[MatchedPair3D],
    *,
    tolerance: float = 0.08,
) -> list[dict[str, Any]]:
    """Detects matched job tracks whose dimensions drift > `tolerance` from the track median."""
    by_ds_track: dict[tuple[int, int], list[MatchedPair3D]] = defaultdict(list)
    for pair in pairs:
        if pair.ds.obj_type == "track":
            by_ds_track[(pair.ds.job_id, pair.ds.obj_id)].append(pair)

    conflicts: list[dict[str, Any]] = []
    for ds_key, track_pairs in by_ds_track.items():
        ordered = sorted(track_pairs, key=lambda p: p.frame_id)
        if len(ordered) < _MIN_SIZE_DRIFT_OBSERVATIONS:
            continue
        dims_seq = [p.ds.cuboid.dims for p in ordered]
        med_dims = [
            float(median(d[idx] for d in dims_seq))
            for idx in range(3)
        ]
        for pair in ordered:
            cur = pair.ds.cuboid.dims
            if any(
                exp > 0.0 and abs(float(act) - exp) / exp > tolerance
                for act, exp in zip(cur, med_dims)
            ):
                conflicts.append(
                    {
                        "frame": pair.frame_id,
                        "type": "size_drift",
                        "taxonomy_code": "TRK-SIZE",
                        "severity": "minor",
                        "gt_track_id": pair.gt.obj_id if pair.gt.obj_type == "track" else None,
                        "ds_track_id": ds_key[1],
                        "iou_3d": round(pair.iou_3d, 4),
                        "message": (
                            f"Track #{ds_key[1]} dimensions {[round(float(v), 2) for v in cur]}m on frame "
                            f"{pair.frame_id} deviate >{tolerance * 100:.0f}% from median "
                            f"{[round(v, 2) for v in med_dims]}m."
                        ),
                    }
                )
    return conflicts


def compare_3d_sequences(
    gt_by_frame: Mapping[int, Sequence[AnnotationRef3D]],
    ds_by_frame: Mapping[int, Sequence[AnnotationRef3D]],
    validation_frames: Sequence[int],
    *,
    min_match_iou: float = 0.20,
    size_drift_tolerance: float = 0.08,
) -> dict[str, Any]:
    """Compares Ground-Truth 3D cuboids against Job 3D cuboids across `validation_frames`."""
    conflicts: list[dict[str, Any]] = []
    matched_pairs: list[MatchedPair3D] = []

    total_gt = 0
    total_ds = 0
    matched_count = 0
    tight_tp_count = 0
    same_class_count = 0
    same_heading_count = 0
    missing_count = 0
    extra_count = 0
    low_overlap_count = 0
    iou_values: list[float] = []

    for frame_id in sorted(set(int(f) for f in validation_frames)):
        gt_list = list(gt_by_frame.get(frame_id, ()))
        ds_list = list(ds_by_frame.get(frame_id, ()))
        n_gt = len(gt_list)
        n_ds = len(ds_list)
        total_gt += n_gt
        total_ds += n_ds

        if n_gt == 0 and n_ds == 0:
            continue

        score_mat = np.zeros((n_gt, n_ds), dtype=np.float64)
        iou3d_mat = np.zeros((n_gt, n_ds), dtype=np.float64)
        bev_mat = np.zeros((n_gt, n_ds), dtype=np.float64)
        dist_mat = np.full((n_gt, n_ds), np.inf, dtype=np.float64)

        for i, g in enumerate(gt_list):
            for j, d in enumerate(ds_list):
                dist_c = float(np.linalg.norm(g.cuboid.center - d.cuboid.center))
                dist_mat[i, j] = dist_c
                iou3 = iou_3d_oriented(g.cuboid, d.cuboid)
                bev = bev_iou_oriented(g.cuboid, d.cuboid)
                iou3d_mat[i, j] = iou3
                bev_mat[i, j] = bev
                # Slight class bonus breaks ties between overlapping duplicate predictions
                cls_bonus = 0.01 if g.label.strip().upper() == d.label.strip().upper() else 0.0
                score_mat[i, j] = iou3 + cls_bonus
                if _is_narrow_class(g.label) and dist_c <= 0.30 and bev >= 0.35:
                    score_mat[i, j] = max(score_mat[i, j], 0.55 + cls_bonus)

        matched_gt: set[int] = set()
        matched_ds: set[int] = set()
        if n_gt > 0 and n_ds > 0:
            rows, cols = linear_sum_assignment(1.05 - score_mat)
            for r_idx, c_idx in zip(rows.tolist(), cols.tolist()):
                r = int(r_idx)
                c = int(c_idx)
                g = gt_list[r]
                d = ds_list[c]
                iou3 = float(iou3d_mat[r, c])
                bev = float(bev_mat[r, c])
                dist_c = float(dist_mat[r, c])
                narrow_ok = _is_narrow_class(g.label) and dist_c <= 0.30 and bev >= 0.35
                if iou3 < min_match_iou and not narrow_ok:
                    continue

                matched_gt.add(r)
                matched_ds.add(c)
                matched_count += 1
                iou_values.append(iou3)

                pair = MatchedPair3D(
                    frame_id=frame_id,
                    gt=g,
                    ds=d,
                    iou_3d=iou3,
                    bev_iou=bev,
                    center_dist_m=dist_c,
                )
                matched_pairs.append(pair)

                range_m = float(math.hypot(float(g.cuboid.center[0]), float(g.cuboid.center[1])))
                tight_thresh = _tight_iou_threshold(g.label, range_m)
                is_same_cls = g.label.strip().upper() == d.label.strip().upper()
                is_opp_hdg = headings_opposite_cuboid9(g.cuboid, d.cuboid) and not (
                    "SIGN" in g.label.upper() or "OBSTACLE" in g.label.upper()
                )
                is_tight = (iou3 >= tight_thresh) or narrow_ok

                if is_same_cls:
                    same_class_count += 1
                else:
                    conflicts.append(
                        {
                            "frame": frame_id,
                            "type": "mismatching_label",
                            "taxonomy_code": "CLS-LABEL",
                            "severity": "critical",
                            "gt_track_id": g.obj_id if g.obj_type == "track" else None,
                            "ds_track_id": d.obj_id if d.obj_type == "track" else None,
                            "iou_3d": round(iou3, 4),
                            "message": (
                                f"Class mismatch on frame {frame_id}: GT={g.label!r} vs Job={d.label!r} "
                                f"(3D IoU={iou3:.2f})."
                            ),
                        }
                    )

                if not is_opp_hdg:
                    same_heading_count += 1
                else:
                    conflicts.append(
                        {
                            "frame": frame_id,
                            "type": "mismatching_direction",
                            "taxonomy_code": "GEO-HDG",
                            "severity": "major",
                            "gt_track_id": g.obj_id if g.obj_type == "track" else None,
                            "ds_track_id": d.obj_id if d.obj_type == "track" else None,
                            "iou_3d": round(iou3, 4),
                            "message": (
                                f"Opposite heading (>90° yaw error) on frame {frame_id} for {d.label} "
                                f"(3D IoU={iou3:.2f})."
                            ),
                        }
                    )

                if not is_tight:
                    low_overlap_count += 1
                    conflicts.append(
                        {
                            "frame": frame_id,
                            "type": "low_overlap",
                            "taxonomy_code": "GEO-FIT",
                            "severity": "major",
                            "gt_track_id": g.obj_id if g.obj_type == "track" else None,
                            "ds_track_id": d.obj_id if d.obj_type == "track" else None,
                            "iou_3d": round(iou3, 4),
                            "message": (
                                f"Low 3D IoU ({iou3:.2f} < {tight_thresh:.2f} at {range_m:.1f}m, "
                                f"center shift {dist_c:.2f}m) on frame {frame_id}."
                            ),
                        }
                    )

                if is_same_cls and not is_opp_hdg and is_tight:
                    tight_tp_count += 1

        for r, g in enumerate(gt_list):
            if r not in matched_gt:
                missing_count += 1
                range_m = float(math.hypot(float(g.cuboid.center[0]), float(g.cuboid.center[1])))
                conflicts.append(
                    {
                        "frame": frame_id,
                        "type": "missing_annotation",
                        "taxonomy_code": "EXI-MISS",
                        "severity": "critical" if range_m <= 25.0 else "major",
                        "gt_track_id": g.obj_id if g.obj_type == "track" else None,
                        "ds_track_id": None,
                        "iou_3d": 0.0,
                        "_gt_obj_id": g.obj_id,
                        "_gt_label": g.label,
                        "_range_m": range_m,
                        "message": (
                            f"Missing 3D cuboid (`DROP`) on frame {frame_id}: GT {g.label} "
                            f"at range {range_m:.1f}m has no matching annotation."
                        ),
                    }
                )

        for c, d in enumerate(ds_list):
            if c not in matched_ds:
                extra_count += 1
                conflicts.append(
                    {
                        "frame": frame_id,
                        "type": "extra_annotation",
                        "taxonomy_code": "EXI-EXTRA",
                        "severity": "major",
                        "gt_track_id": None,
                        "ds_track_id": d.obj_id if d.obj_type == "track" else None,
                        "iou_3d": 0.0,
                        "message": (
                            f"Extra / phantom 3D cuboid (`SPAWN`) on frame {frame_id}: "
                            f"Job {d.label} #{d.obj_id} has no matching GT cuboid."
                        ),
                    }
                )

    # A deleted object shows up as one miss per frame; summarise per GT object so a reviewer sees
    # "GT track #12 missing on 40 frames" instead of 40 rows (and so truncation cannot hide it).
    missing_by_gt: dict[tuple[str, int], dict[str, Any]] = {}
    for c in conflicts:
        if c["type"] != "missing_annotation":
            continue
        key = ("track" if c["gt_track_id"] is not None else "shape", c.get("_gt_obj_id", -1))
        entry = missing_by_gt.setdefault(
            key,
            {
                "gt_obj_type": key[0],
                "gt_obj_id": key[1],
                "label": c.get("_gt_label"),
                "frames": [],
                "min_range_m": math.inf,
                "severity": "major",
            },
        )
        entry["frames"].append(int(c["frame"]))
        entry["min_range_m"] = min(entry["min_range_m"], float(c.get("_range_m", math.inf)))
        if c["severity"] == "critical":
            entry["severity"] = "critical"
    missing_gt_objects = sorted(
        (
            {**e, "frames": sorted(e["frames"]), "num_frames": len(e["frames"]),
             "min_range_m": round(e["min_range_m"], 2) if math.isfinite(e["min_range_m"]) else None}
            for e in missing_by_gt.values()
        ),
        key=lambda e: (e["severity"] != "critical", -e["num_frames"]),
    )
    for c in conflicts:
        for k in ("_gt_obj_id", "_gt_label", "_range_m"):
            c.pop(k, None)

    switch_conflicts = find_track_switches_3d(matched_pairs)
    drift_conflicts = find_size_drift_3d(matched_pairs, tolerance=size_drift_tolerance)
    conflicts.extend(switch_conflicts)
    conflicts.extend(drift_conflicts)
    conflicts.sort(key=lambda item: (int(item["frame"]), str(item["type"])))

    precision = (tight_tp_count / float(total_ds)) if total_ds > 0 else (1.0 if total_gt == 0 else 0.0)
    recall = (tight_tp_count / float(total_gt)) if total_gt > 0 else 1.0
    f1 = (2.0 * precision * recall / (precision + recall)) if (precision + recall) > 0.0 else 0.0
    mean_iou = float(sum(iou_values) / len(iou_values)) if iou_values else 0.0
    cls_acc = (same_class_count / float(matched_count)) if matched_count > 0 else 1.0
    hdg_acc = (same_heading_count / float(matched_count)) if matched_count > 0 else 1.0

    return {
        "evaluated_frames_count": len(set(int(f) for f in validation_frames)),
        "total_gt_cuboids": total_gt,
        "total_job_cuboids": total_ds,
        "matched_cuboids": matched_count,
        "tight_true_positives": tight_tp_count,
        "missing_annotations": missing_count,
        "extra_annotations": extra_count,
        "low_overlap_annotations": low_overlap_count,
        "mismatching_labels": matched_count - same_class_count,
        "mismatching_directions": matched_count - same_heading_count,
        "track_switches": len(switch_conflicts),
        "size_drifts": len(drift_conflicts),
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "f1_score": round(f1, 4),
        "mean_3d_iou": round(mean_iou, 4),
        "class_accuracy": round(cls_acc, 4),
        "heading_accuracy": round(hdg_acc, 4),
        "missing_gt_objects": missing_gt_objects,
        "conflicts_count": len(conflicts),
        "conflicts_truncated": len(conflicts) > 200,
        "conflicts": conflicts[:200],
    }


def _compute_wilson_95_ci(error_rate: float, sample_size: int, z: float = 1.96) -> tuple[float, float]:
    low, high = wilson_interval(error_rate * sample_size, sample_size, z=z)
    return (round(low, 4), round(high, 4))


def _materialise_job_3d_annotations(
    job: Any,
    ego: EgoPoses | None = None,
) -> dict[int, list[AnnotationRef3D]]:
    """Materializes both 3D `LabeledTrack` and standalone `LabeledShape` cuboids per frame."""
    from cvat.apps.engine.models import LabeledShape, LabeledTrack, ShapeType

    stop_f = int(getattr(job.segment, "stop_frame", 0) or 0)
    by_frame: dict[int, list[AnnotationRef3D]] = defaultdict(list)

    db_tracks = (
        LabeledTrack.objects.filter(job=job)
        .select_related("label")
        .prefetch_related("shapes")
        .order_by("id")
    )
    for lt in db_tracks:
        lbl = lt.label.name if lt.label else "VEHICLE"
        kshapes: list[KeyShape] = []
        for s in sorted(lt.shapes.all(), key=lambda item: int(item.frame)):
            if getattr(s, "type", ShapeType.CUBOID) != ShapeType.CUBOID:
                continue
            pts = list(s.points or [])
            if len(pts) < 9:
                continue
            try:
                box = Cuboid9.from_cvat([float(v) for v in pts[:9]])
            except (ValueError, TypeError):
                continue
            kshapes.append(
                KeyShape(
                    frame=int(s.frame),
                    cuboid=box,
                    outside=bool(s.outside),
                    occluded=bool(s.occluded),
                )
            )
        if not kshapes:
            continue
        trk = Track(track_id=int(lt.id), label=lbl, shapes=kshapes)
        mat = trk.materialise(ego=ego, use_ego=ego is not None)
        last_kf = kshapes[-1]
        if not last_kf.outside and last_kf.frame < stop_f:
            for hold_f in range(last_kf.frame + 1, stop_f + 1):
                if hold_f not in mat:
                    by_frame[hold_f].append(
                        AnnotationRef3D(
                            job_id=int(job.id),
                            obj_id=int(lt.id),
                            obj_type="track",
                            label=lbl,
                            cuboid=last_kf.cuboid,
                        )
                    )
        for f, st in mat.items():
            if st.visible and f <= stop_f:
                by_frame[int(f)].append(
                    AnnotationRef3D(
                        job_id=int(job.id),
                        obj_id=int(lt.id),
                        obj_type="track",
                        label=lbl,
                        cuboid=st.cuboid,
                    )
                )

    db_shapes = (
        LabeledShape.objects.filter(job=job, type=ShapeType.CUBOID)
        .select_related("label")
        .order_by("id")
    )
    for ls in db_shapes:
        if bool(getattr(ls, "outside", False)):
            continue
        pts = list(ls.points or [])
        if len(pts) < 9:
            continue
        try:
            box = Cuboid9.from_cvat([float(v) for v in pts[:9]])
        except (ValueError, TypeError):
            continue
        lbl = ls.label.name if ls.label else "VEHICLE"
        by_frame[int(ls.frame)].append(
            AnnotationRef3D(
                job_id=int(job.id),
                obj_id=int(ls.id),
                obj_type="shape",
                label=lbl,
                cuboid=box,
            )
        )

    return by_frame


def segment_task_frames(segment: Any) -> list[int]:
    """Task-frame indices (what annotation `frame` fields use) covered by a segment.

    `Segment.frame_set` is in *data* frame space (`data.start_frame + i * step`); annotations are
    stored by task frame index. They only coincide for start_frame=0 and step=1, so convert."""
    data = segment.task.data
    start = int(getattr(data, "start_frame", 0) or 0)
    try:
        step = int(data.get_frame_step())
    except (AttributeError, TypeError, ValueError):
        step = 1
    step = max(step, 1)
    return sorted({(int(f) - start) // step for f in segment.frame_set})


def _ego_for_task(task: Any) -> EgoPoses | None:
    from cvat_ext.tier1_bridge import load_ego_poses

    try:
        data_dir = str(task.data.get_data_dirname())
    except (AttributeError, OSError):
        return None
    return load_ego_poses([os.path.join(data_dir, "raw"), data_dir])


def compute_job_3d_quality_audit(job_id: int) -> dict[str, Any]:
    """3D Ground-Truth honeypot comparison (when the task has a GT job) + QĐ-002 sample audit.

    Returns GT-derived data (including where GT objects are): callers must restrict it to QC."""
    from cvat.apps.engine.models import Job, JobType
    from cvat_ext.defect_matrix import evaluate_job_qc_rules
    from cvat_ext.issue_gate import get_issue_resolution_status

    job = Job.objects.select_related("segment", "segment__task", "segment__task__data").get(id=job_id)
    task = job.segment.task
    ego = _ego_for_task(task)

    eval_res = evaluate_job_qc_rules(job_id)
    job_frames = segment_task_frames(job.segment) or list(
        range(int(job.segment.start_frame), int(job.segment.stop_frame) + 1)
    )

    # Frames with open issues or current auto-check findings. NOTE: this is not a reviewer
    # inspection; it estimates the defect rate a 20% sample would see from known defects only.
    defect_frames: set[int] = set()
    for iss in job.issues.prefetch_related("comments").all():
        st = get_issue_resolution_status(resolved=bool(iss.resolved), comments=list(iss.comments.all()))
        if st not in ("resolved", "not-an-issue"):
            defect_frames.add(int(iss.frame))
    for viol in eval_res.get("violations", ()):
        for vf in viol.get("frames", ()):
            defect_frames.add(int(vf))

    sample_ratio = 0.20
    n_sample = max(1, math.ceil(len(job_frames) * sample_ratio)) if job_frames else 0
    rng = random.Random(42 + int(job_id))
    sampled_frames = sorted(rng.sample(job_frames, min(n_sample, len(job_frames)))) if job_frames else []
    defective_sampled = [f for f in sampled_frames if f in defect_frames]
    obs_rate = (len(defective_sampled) / float(len(sampled_frames))) if sampled_frames else 0.0
    wilson_lo, wilson_hi = _compute_wilson_95_ci(obs_rate, len(sampled_frames))

    gt_job = (
        Job.objects.select_related("segment", "segment__task", "segment__task__data")
        .filter(segment__task_id=task.id, type=JobType.GROUND_TRUTH)
        .exclude(id=job.id)
        .first()
    )

    gt_report: dict[str, Any] | None = None
    gt_status = "NO_GROUND_TRUTH_JOB"
    if getattr(job, "type", None) == JobType.GROUND_TRUTH:
        gt_status = "JOB_IS_GROUND_TRUTH"
    elif gt_job is not None:
        overlap_frames = sorted(set(job_frames) & set(segment_task_frames(gt_job.segment)))
        if overlap_frames:
            gt_map = _materialise_job_3d_annotations(gt_job, ego=ego)
            ds_map = _materialise_job_3d_annotations(job, ego=ego)
            gt_report = compare_3d_sequences(gt_map, ds_map, overlap_frames)
            gt_report["gt_job_id"] = int(gt_job.id)
            gt_report["validation_frames"] = overlap_frames
            gt_status = "EVALUATED"
        else:
            gt_status = "NO_OVERLAPPING_VALIDATION_FRAMES"

    engine = eval_res.get("engine") or {}
    return {
        "job_id": int(job.id),
        "task_id": int(task.id),
        "dimension": str(getattr(task, "dimension", "3d")),
        "has_ground_truth": gt_report is not None,
        "ground_truth_status": gt_status,
        "ground_truth": gt_report,
        "ego_poses_loaded": ego is not None,
        "ego_motion_compensated": bool(engine.get("ego_covers_all_tracks", False)),
        "qd002_sample": {
            "policy": "QD-002-20pct-random",
            "basis": "frames with open issues or auto-check findings; not a reviewer inspection",
            "total_frames": len(job_frames),
            "sample_size": len(sampled_frames),
            "sampled_frames": sampled_frames,
            "defective_sampled_frames": len(defective_sampled),
            "observed_defect_rate": round(obs_rate, 4),
            "wilson_95_ci": [wilson_lo, wilson_hi],
            "max_allowed_defect_rate": 0.10,
            "passed": obs_rate <= 0.10,
        },
    }
