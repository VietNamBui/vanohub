"""
snapshot_diff.py - 3D Cuboid Snapshot Diff, Touched Rate & EffortScore Engine.

Implements the offline S0 (pre-label) -> S1 (submission) -> S2 (post-QC) diff
and review-effort protocol specified in ``docs/3d_qc/IAA_REVIEW_EFFORT.md`` (§8.2-§8.3)
and ``docs/3d_qc/QA_QC_PAIN_POINTS.md`` (§2):

1. Frame-level Hungarian bipartite matching (QĐ-011) on oriented BEV IoU
   (``bev_iou_oriented``) with planar center-distance fallback (``< 2.0 m``).
2. Geodesic 9-DOF orientation difference on SO(3) (``geodesic_distance``) —
   never raw Euler subtraction — plus explicit >150 deg heading-flip counting.
3. Along-track / cross-track / vertical center error decomposition and nuScenes
   Aligned Size Error (``ASE = 1 - aligned_3d_iou``).
4. Exact diff counts: Added (A), Deleted (D), Unchanged (U), per-attribute
   modifications M_k (center, size, yaw, label, attr), Touched Rate, and
   weighted EffortScore:
       TouchedRate = (A + D + sum_k M_k) / N_source
       EffortScore = w_A * A + w_D * D + sum_k w_k * M_k + w_U * U
5. Stratification by range (0-30 m, 30-50 m, 50 m+) and occlusion, rubber-stamping
   detection (< 5% touch rate on far/occluded boxes), and modal Track ID continuity.
6. Strict ``null`` threshold semantics: any ``None`` parameter in a user-supplied
   config marks the diff ``not_evaluable`` without silent default substitution.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple, Union

import numpy as np

from .cuboid9 import Cuboid9
from .stats import linear_sum_assignment as _linear_sum_assignment
from .error_taxonomy import TaxonomyError, TaxonomyParameterMissing, coerce_float64, coerce_int_param
from .geometry_3d import _fast_percentile_1d
from .rotation import geodesic_distance
from .track import EgoPoses, Track
from .triage_3d import bev_iou_oriented, iou_3d_oriented

ATTR_KEYS: Tuple[str, ...] = ("center", "size", "yaw", "label", "attr")
RANGE_BUCKETS: Tuple[str, ...] = ("0_30m", "30_50m", "50m_plus")
OCCLUSION_BUCKETS: Tuple[str, ...] = ("visible_clear", "occluded")

_IGNORED_DIFF_ATTRS = frozenset({"track_id", "outside", "occluded", "keyframe"})


@dataclass(frozen=True)
class SnapshotDiffConfig:
    """Configuration for 3D cuboid snapshot matching, tolerances, and EffortScore weights.

    Any continuous parameter set to ``None`` is treated as ``null`` (non-evaluable)
    in compliance with P-004 policy rules. Use :meth:`provisional_iaa_defaults` for
    the documented ``IAA_REVIEW_EFFORT.md`` §8.2-§8.3 baseline parameters.
    """

    # Matching gates (IAA_REVIEW_EFFORT.md §8.2)
    min_bev_iou: Optional[float] = 0.03
    max_center_dist_m: Optional[float] = 2.0
    match_same_class_only: bool = False
    materialise_tracks: bool = True

    # Modification tolerances epsilon_k (IAA_REVIEW_EFFORT.md §8.3)
    eps_center_m: Optional[float] = 0.10
    eps_yaw_rad: Optional[float] = math.radians(3.0)
    eps_size_ratio: Optional[float] = 0.05
    heading_flip_rad: Optional[float] = math.radians(150.0)
    include_occlusion_in_attr: bool = True

    # EffortScore weights (IAA_REVIEW_EFFORT.md §8.3)
    w_add: Optional[float] = 1.0
    w_delete: Optional[float] = 0.5
    w_center: Optional[float] = 0.35
    w_size: Optional[float] = 0.35
    w_yaw: Optional[float] = 0.35
    w_label: Optional[float] = 0.25
    w_attr: Optional[float] = 0.25
    w_unchanged: Optional[float] = 0.10

    # Rubber-stamping diagnostic (QA_QC_PAIN_POINTS.md §2)
    rubber_stamp_touch_floor: Optional[float] = 0.05
    rubber_stamp_min_boxes: Optional[int] = 5

    status: str = "provisional_iaa_v1"

    @classmethod
    def provisional_iaa_defaults(cls) -> "SnapshotDiffConfig":
        """Returns the documented provisional baseline from IAA_REVIEW_EFFORT.md §8.2-§8.3."""
        return cls()

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> "SnapshotDiffConfig":
        """Loads configuration from a parsed YAML/JSON dict, preserving ``None`` (``null``) values."""
        float_fields = (
            "min_bev_iou",
            "max_center_dist_m",
            "eps_center_m",
            "eps_yaw_rad",
            "eps_size_ratio",
            "heading_flip_rad",
            "w_add",
            "w_delete",
            "w_center",
            "w_size",
            "w_yaw",
            "w_label",
            "w_attr",
            "w_unchanged",
            "rubber_stamp_touch_floor",
        )
        kwargs: Dict[str, Any] = {}
        defaults = cls()

        # Convenience degree aliases if caller supplies eps_yaw_deg / heading_flip_deg
        raw_dict = dict(raw)
        if "eps_yaw_deg" in raw_dict and "eps_yaw_rad" not in raw_dict:
            v_deg = raw_dict.pop("eps_yaw_deg")
            raw_dict["eps_yaw_rad"] = None if v_deg is None else math.radians(coerce_float64(v_deg, "eps_yaw_deg"))
        if "heading_flip_deg" in raw_dict and "heading_flip_rad" not in raw_dict:
            v_flip = raw_dict.pop("heading_flip_deg")
            raw_dict["heading_flip_rad"] = (
                None if v_flip is None else math.radians(coerce_float64(v_flip, "heading_flip_deg"))
            )

        for fname in float_fields:
            if fname in raw_dict:
                val = raw_dict[fname]
                kwargs[fname] = None if val is None else coerce_float64(val, fname)
            else:
                kwargs[fname] = getattr(defaults, fname)

        if "rubber_stamp_min_boxes" in raw_dict:
            v_min = raw_dict["rubber_stamp_min_boxes"]
            kwargs["rubber_stamp_min_boxes"] = None if v_min is None else coerce_int_param(v_min, "rubber_stamp_min_boxes")

        for bname in ("match_same_class_only", "materialise_tracks", "include_occlusion_in_attr"):
            if bname in raw_dict:
                val_b = raw_dict[bname]
                if not isinstance(val_b, bool):
                    raise TaxonomyError(f"Parameter {bname!r} must be bool, got {type(val_b).__name__}")
                kwargs[bname] = val_b

        if "status" in raw_dict and raw_dict["status"] is not None:
            kwargs["status"] = str(raw_dict["status"])

        return cls(**kwargs)

    def missing_parameters(self) -> Tuple[str, ...]:
        """Lists any ``None`` (``null``) numeric parameters preventing full evaluation."""
        checked = (
            "min_bev_iou",
            "max_center_dist_m",
            "eps_center_m",
            "eps_yaw_rad",
            "eps_size_ratio",
            "heading_flip_rad",
            "w_add",
            "w_delete",
            "w_center",
            "w_size",
            "w_yaw",
            "w_label",
            "w_attr",
            "w_unchanged",
            "rubber_stamp_touch_floor",
            "rubber_stamp_min_boxes",
        )
        return tuple(name for name in checked if getattr(self, name) is None)

    def require_evaluable(self) -> None:
        missing = self.missing_parameters()
        if missing:
            raise TaxonomyParameterMissing("SNAPSHOT-DIFF", missing)


@dataclass(frozen=True)
class _BoxInstance:
    frame: int
    track_id: Union[int, str]
    label: str
    cuboid: Cuboid9
    occluded: bool
    attributes: Mapping[str, Any]
    range_m: float
    range_bucket: str
    occlusion_bucket: str


def _classify_range_bucket(range_m: float) -> str:
    if range_m < 30.0:
        return "0_30m"
    if range_m < 50.0:
        return "30_50m"
    return "50m_plus"


def aligned_size_error(dims_a: Union[np.ndarray, Sequence[float]], dims_b: Union[np.ndarray, Sequence[float]]) -> float:
    """Computes nuScenes Aligned Size Error ``ASE = 1 - IoU_aligned(dims_a, dims_b)`` in ``[0, 1]``."""
    da = np.asarray(dims_a, dtype=np.float64)
    db = np.asarray(dims_b, dtype=np.float64)
    inter = float(np.prod(np.minimum(da, db)))
    vol_a = float(np.prod(da))
    vol_b = float(np.prod(db))
    union = vol_a + vol_b - inter
    if union <= 0.0:
        return 1.0
    return float(max(0.0, min(1.0, 1.0 - inter / union)))


def _clean_attributes(attrs: Mapping[str, Any], occluded: bool, include_occlusion: bool) -> Dict[str, Any]:
    out = {str(k): v for k, v in attrs.items() if str(k) not in _IGNORED_DIFF_ATTRS}
    if include_occlusion:
        out["__occluded__"] = bool(occluded)
    return out


def _extract_instances_by_frame(
    tracks: Sequence[Track],
    *,
    ego: Optional[EgoPoses] = None,
    materialise: bool = True,
) -> Dict[int, List[_BoxInstance]]:
    by_frame: Dict[int, List[_BoxInstance]] = {}
    for trk in tracks:
        norm_label = str(trk.label).strip().upper()
        base_attrs = dict(trk.attributes)
        if materialise:
            mat = trk.materialise(ego=ego, use_ego=True)
            for f, tf in mat.items():
                if not tf.visible:
                    continue
                ks = trk.shape_at(f)
                if ks is None:
                    ks, _ = trk._neighbours(f)
                merged_attrs = {**base_attrs, **(dict(ks.attributes) if ks is not None else {})}
                r_m = float(math.hypot(float(tf.cuboid.center[0]), float(tf.cuboid.center[1])))
                by_frame.setdefault(int(f), []).append(
                    _BoxInstance(
                        frame=int(f),
                        track_id=trk.track_id,
                        label=norm_label,
                        cuboid=tf.cuboid,
                        occluded=bool(tf.occluded),
                        attributes=merged_attrs,
                        range_m=r_m,
                        range_bucket=_classify_range_bucket(r_m),
                        occlusion_bucket="occluded" if tf.occluded else "visible_clear",
                    )
                )
        else:
            for ks in trk.shapes:
                if not ks.visible:
                    continue
                merged_attrs = {**base_attrs, **dict(ks.attributes)}
                r_m = float(math.hypot(float(ks.cuboid.center[0]), float(ks.cuboid.center[1])))
                by_frame.setdefault(int(ks.frame), []).append(
                    _BoxInstance(
                        frame=int(ks.frame),
                        track_id=trk.track_id,
                        label=norm_label,
                        cuboid=ks.cuboid,
                        occluded=bool(ks.occluded),
                        attributes=merged_attrs,
                        range_m=r_m,
                        range_bucket=_classify_range_bucket(r_m),
                        occlusion_bucket="occluded" if ks.occluded else "visible_clear",
                    )
                )
    return by_frame


def _match_frame_instances(
    src_list: Sequence[_BoxInstance],
    tgt_list: Sequence[_BoxInstance],
    *,
    min_bev_iou: float,
    max_center_dist_m: float,
    same_class_only: bool,
) -> Tuple[List[Tuple[int, int, float, float]], List[int], List[int]]:
    """Hungarian 1-to-1 matching on oriented BEV IoU + planar center distance gate."""
    n_s = len(src_list)
    n_t = len(tgt_list)
    if n_s == 0 or n_t == 0:
        return [], list(range(n_s)), list(range(n_t))

    # Disallowed pairs receive large penalty cost so valid pairs are always preferred.
    invalid_cost = 1e6
    cost = np.full((n_s, n_t), invalid_cost, dtype=np.float64)
    bev_mat = np.zeros((n_s, n_t), dtype=np.float64)
    dist_mat = np.zeros((n_s, n_t), dtype=np.float64)
    eligible = np.zeros((n_s, n_t), dtype=bool)

    for i, a in enumerate(src_list):
        for j, b in enumerate(tgt_list):
            if same_class_only and a.label != b.label:
                continue
            d_xy = float(
                math.hypot(
                    float(b.cuboid.center[0] - a.cuboid.center[0]),
                    float(b.cuboid.center[1] - a.cuboid.center[1]),
                )
            )
            b_iou = bev_iou_oriented(a.cuboid, b.cuboid)
            bev_mat[i, j] = b_iou
            dist_mat[i, j] = d_xy

            # IAA_REVIEW_EFFORT.md §8.2: BEV IoU > 0.03 OR planar center distance < 2.0 m
            if b_iou > min_bev_iou or d_xy < max_center_dist_m:
                eligible[i, j] = True
                prox_bonus = 0.05 * max(0.0, 1.0 - d_xy / max(max_center_dist_m, 1e-6))
                cls_bonus = 0.01 if a.label == b.label else 0.0
                similarity = b_iou + prox_bonus + cls_bonus
                cost[i, j] = 2.0 - similarity

    rows, cols = _linear_sum_assignment(cost)
    matched: List[Tuple[int, int, float, float]] = []
    matched_s = set()
    matched_t = set()
    for r_idx, c_idx in zip(rows.tolist(), cols.tolist()):
        if eligible[r_idx, c_idx]:
            matched.append((int(r_idx), int(c_idx), float(bev_mat[r_idx, c_idx]), float(dist_mat[r_idx, c_idx])))
            matched_s.add(int(r_idx))
            matched_t.add(int(c_idx))

    unmatched_s = [i for i in range(n_s) if i not in matched_s]
    unmatched_t = [j for j in range(n_t) if j not in matched_t]
    return matched, unmatched_s, unmatched_t


def _summarize_stratum(
    n_source: int,
    n_target: int,
    added: int,
    deleted: int,
    pair_records: Sequence[Mapping[str, Any]],
    cfg: SnapshotDiffConfig,
) -> Dict[str, Any]:
    assert cfg.w_add is not None and cfg.w_delete is not None and cfg.w_unchanged is not None
    assert cfg.w_center is not None and cfg.w_size is not None and cfg.w_yaw is not None
    assert cfg.w_label is not None and cfg.w_attr is not None

    attr_counts: Dict[str, int] = {k: 0 for k in ATTR_KEYS}
    unchanged = 0
    modified_boxes = 0
    heading_flips = 0

    iou_3d_vals: List[float] = []
    iou_bev_vals: List[float] = []
    dxy_vals: List[float] = []
    dz_vals: List[float] = []
    along_vals: List[float] = []
    cross_vals: List[float] = []
    yaw_deg_vals: List[float] = []
    ase_vals: List[float] = []

    for rec in pair_records:
        changes: Mapping[str, bool] = rec["changes"]
        any_change = False
        for k in ATTR_KEYS:
            if changes[k]:
                attr_counts[k] += 1
                any_change = True
        if any_change:
            modified_boxes += 1
        else:
            unchanged += 1
        if rec["is_heading_flip"]:
            heading_flips += 1

        iou_3d_vals.append(float(rec["iou_3d"]))
        iou_bev_vals.append(float(rec["iou_bev"]))
        dxy_vals.append(float(rec["center_err_xy_m"]))
        dz_vals.append(float(rec["delta_z_m"]))
        along_vals.append(float(rec["along_track_err_m"]))
        cross_vals.append(float(rec["cross_track_err_m"]))
        yaw_deg_vals.append(float(rec["geodesic_err_deg"]))
        ase_vals.append(float(rec["ase"]))

    matched_count = len(pair_records)
    total_attr_mods = sum(attr_counts.values())

    # IAA_REVIEW_EFFORT.md §8.3:
    # TouchedRate = (A + D + sum_k M_k) / N_prelabel
    # EffortScore = w_A*A + w_D*D + sum_k w_k*M_k + w_U*U
    if n_source > 0:
        touched_rate: Optional[float] = float((added + deleted + total_attr_mods) / n_source)
        source_box_touch_rate: Optional[float] = float((deleted + modified_boxes) / n_source)
        box_edit_rate: Optional[float] = float((added + deleted + modified_boxes) / n_source)
    else:
        touched_rate = None
        source_box_touch_rate = None
        box_edit_rate = None

    effort_score = float(
        cfg.w_add * added
        + cfg.w_delete * deleted
        + cfg.w_center * attr_counts["center"]
        + cfg.w_size * attr_counts["size"]
        + cfg.w_yaw * attr_counts["yaw"]
        + cfg.w_label * attr_counts["label"]
        + cfg.w_attr * attr_counts["attr"]
        + cfg.w_unchanged * unchanged
    )

    denom_f1 = n_source + n_target
    detection_f1: Optional[float] = float(2.0 * matched_count / denom_f1) if denom_f1 > 0 else None

    def _stats(vals: List[float]) -> Tuple[Optional[float], Optional[float], Optional[float]]:
        if not vals:
            return None, None, None
        arr = np.asarray(vals, dtype=np.float64)
        return (
            round(float(np.mean(arr)), 6),
            round(_fast_percentile_1d(arr, 50.0), 6),
            round(_fast_percentile_1d(arr, 90.0), 6),
        )

    mean_3d, med_3d, _ = _stats(iou_3d_vals)
    mean_bev, med_bev, _ = _stats(iou_bev_vals)
    _, med_dxy, p90_dxy = _stats(dxy_vals)
    _, med_dz, p90_dz = _stats(dz_vals)
    _, med_along, p90_along = _stats(along_vals)
    _, med_cross, p90_cross = _stats(cross_vals)
    _, med_yaw, p90_yaw = _stats(yaw_deg_vals)
    _, med_ase, p90_ase = _stats(ase_vals)

    return {
        "n_source": n_source,
        "n_target": n_target,
        "matched_pairs": matched_count,
        "detection_f1": round(detection_f1, 6) if detection_f1 is not None else None,
        "added": added,
        "deleted": deleted,
        "unchanged": unchanged,
        "modified_boxes": modified_boxes,
        "modified_by_attr": attr_counts,
        "total_attr_modifications": total_attr_mods,
        "heading_flips": heading_flips,
        "touched_rate": round(touched_rate, 6) if touched_rate is not None else None,
        "source_box_touch_rate": round(source_box_touch_rate, 6) if source_box_touch_rate is not None else None,
        "box_edit_rate": round(box_edit_rate, 6) if box_edit_rate is not None else None,
        "effort_score": round(effort_score, 6),
        "geometry": {
            "mean_iou_3d": mean_3d,
            "median_iou_3d": med_3d,
            "mean_iou_bev": mean_bev,
            "median_iou_bev": med_bev,
            "median_center_xy_m": med_dxy,
            "p90_center_xy_m": p90_dxy,
            "median_along_track_m": med_along,
            "p90_along_track_m": p90_along,
            "median_cross_track_m": med_cross,
            "p90_cross_track_m": p90_cross,
            "median_delta_z_m": med_dz,
            "p90_delta_z_m": p90_dz,
            "median_geodesic_deg": med_yaw,
            "p90_geodesic_deg": p90_yaw,
            "median_ase": med_ase,
            "p90_ase": p90_ase,
        },
    }


def compute_snapshot_diff(
    source_tracks: Sequence[Track],
    target_tracks: Sequence[Track],
    *,
    config: Optional[SnapshotDiffConfig] = None,
    ego: Optional[EgoPoses] = None,
    stage_pair: str = "S0->S1",
    strict_null: bool = False,
) -> Dict[str, Any]:
    """Computes full 3D cuboid diff, Touched Rate, EffortScore, and strata between two snapshots."""
    cfg = config if config is not None else SnapshotDiffConfig.provisional_iaa_defaults()
    missing = cfg.missing_parameters()
    if missing:
        if strict_null:
            cfg.require_evaluable()
        return {
            "stage_pair": stage_pair,
            "status": "not_evaluable",
            "evaluable": False,
            "missing_parameters": list(missing),
            "reason": f"not evaluable (parameter missing: {', '.join(missing)})",
        }

    assert cfg.min_bev_iou is not None and cfg.max_center_dist_m is not None
    assert cfg.eps_center_m is not None and cfg.eps_yaw_rad is not None
    assert cfg.eps_size_ratio is not None and cfg.heading_flip_rad is not None
    assert cfg.rubber_stamp_touch_floor is not None and cfg.rubber_stamp_min_boxes is not None

    src_by_frame = _extract_instances_by_frame(source_tracks, ego=ego, materialise=cfg.materialise_tracks)
    tgt_by_frame = _extract_instances_by_frame(target_tracks, ego=ego, materialise=cfg.materialise_tracks)
    all_frames = sorted(set(src_by_frame.keys()) | set(tgt_by_frame.keys()))

    all_pairs: List[Dict[str, Any]] = []
    added_instances: List[_BoxInstance] = []
    deleted_instances: List[_BoxInstance] = []

    # Per-stratum accumulators (assigned by source box stratum; added boxes assigned by target stratum)
    range_pairs: Dict[str, List[Dict[str, Any]]] = {b: [] for b in RANGE_BUCKETS}
    range_n_src: Dict[str, int] = {b: 0 for b in RANGE_BUCKETS}
    range_n_tgt: Dict[str, int] = {b: 0 for b in RANGE_BUCKETS}
    range_add: Dict[str, int] = {b: 0 for b in RANGE_BUCKETS}
    range_del: Dict[str, int] = {b: 0 for b in RANGE_BUCKETS}

    occ_pairs: Dict[str, List[Dict[str, Any]]] = {b: [] for b in OCCLUSION_BUCKETS}
    occ_n_src: Dict[str, int] = {b: 0 for b in OCCLUSION_BUCKETS}
    occ_n_tgt: Dict[str, int] = {b: 0 for b in OCCLUSION_BUCKETS}
    occ_add: Dict[str, int] = {b: 0 for b in OCCLUSION_BUCKETS}
    occ_del: Dict[str, int] = {b: 0 for b in OCCLUSION_BUCKETS}

    # Track ID mapping history: src_tid -> list of (frame, tgt_tid)
    track_mappings: Dict[Union[int, str], List[Tuple[int, Union[int, str]]]] = {}

    for f in all_frames:
        s_list = src_by_frame.get(f, [])
        t_list = tgt_by_frame.get(f, [])

        for s_box in s_list:
            range_n_src[s_box.range_bucket] += 1
            occ_n_src[s_box.occlusion_bucket] += 1
        for t_box in t_list:
            range_n_tgt[t_box.range_bucket] += 1
            occ_n_tgt[t_box.occlusion_bucket] += 1

        matched, un_s, un_t = _match_frame_instances(
            s_list,
            t_list,
            min_bev_iou=cfg.min_bev_iou,
            max_center_dist_m=cfg.max_center_dist_m,
            same_class_only=cfg.match_same_class_only,
        )

        for s_idx in un_s:
            sb = s_list[s_idx]
            deleted_instances.append(sb)
            range_del[sb.range_bucket] += 1
            occ_del[sb.occlusion_bucket] += 1

        for t_idx in un_t:
            tb = t_list[t_idx]
            added_instances.append(tb)
            range_add[tb.range_bucket] += 1
            occ_add[tb.occlusion_bucket] += 1

        for s_idx, t_idx, b_iou, d_xy in matched:
            sb = s_list[s_idx]
            tb = t_list[t_idx]

            delta_vec = tb.cuboid.center - sb.cuboid.center
            d_3d = float(np.linalg.norm(delta_vec))
            d_z = abs(float(delta_vec[2]))

            # Decompose XY error along source box local X (forward/along-track) and Y (lateral/cross-track)
            yaw_s = sb.cuboid.yaw
            cos_y, sin_y = math.cos(yaw_s), math.sin(yaw_s)
            along_err = abs(float(delta_vec[0]) * cos_y + float(delta_vec[1]) * sin_y)
            cross_err = abs(-float(delta_vec[0]) * sin_y + float(delta_vec[1]) * cos_y)

            geo_rad = geodesic_distance(sb.cuboid.rotation, tb.cuboid.rotation)
            geo_deg = math.degrees(geo_rad)
            is_flip = geo_rad > cfg.heading_flip_rad

            rel_dims = np.abs(tb.cuboid.dims - sb.cuboid.dims) / np.maximum(sb.cuboid.dims, 1e-6)
            max_rel_dim = float(np.max(rel_dims))
            ase_val = aligned_size_error(sb.cuboid.dims, tb.cuboid.dims)
            iou_3d = iou_3d_oriented(sb.cuboid, tb.cuboid)

            attrs_s = _clean_attributes(sb.attributes, sb.occluded, cfg.include_occlusion_in_attr)
            attrs_t = _clean_attributes(tb.attributes, tb.occluded, cfg.include_occlusion_in_attr)

            changes = {
                "center": bool(d_3d > cfg.eps_center_m),
                "size": bool(max_rel_dim > cfg.eps_size_ratio),
                "yaw": bool(geo_rad > cfg.eps_yaw_rad),
                "label": bool(sb.label != tb.label),
                "attr": bool(attrs_s != attrs_t),
            }

            rec: Dict[str, Any] = {
                "frame": f,
                "source_track_id": sb.track_id,
                "target_track_id": tb.track_id,
                "source_label": sb.label,
                "target_label": tb.label,
                "iou_3d": round(iou_3d, 6),
                "iou_bev": round(b_iou, 6),
                "center_err_3d_m": round(d_3d, 6),
                "center_err_xy_m": round(d_xy, 6),
                "along_track_err_m": round(along_err, 6),
                "cross_track_err_m": round(cross_err, 6),
                "delta_z_m": round(d_z, 6),
                "geodesic_err_rad": round(geo_rad, 6),
                "geodesic_err_deg": round(geo_deg, 6),
                "is_heading_flip": is_flip,
                "max_rel_size_err": round(max_rel_dim, 6),
                "ase": round(ase_val, 6),
                "changes": changes,
            }
            all_pairs.append(rec)
            range_pairs[sb.range_bucket].append(rec)
            occ_pairs[sb.occlusion_bucket].append(rec)
            track_mappings.setdefault(sb.track_id, []).append((f, tb.track_id))

    overall = _summarize_stratum(
        n_source=sum(range_n_src.values()),
        n_target=sum(range_n_tgt.values()),
        added=len(added_instances),
        deleted=len(deleted_instances),
        pair_records=all_pairs,
        cfg=cfg,
    )

    by_range = {
        b: _summarize_stratum(
            n_source=range_n_src[b],
            n_target=range_n_tgt[b],
            added=range_add[b],
            deleted=range_del[b],
            pair_records=range_pairs[b],
            cfg=cfg,
        )
        for b in RANGE_BUCKETS
    }
    by_occlusion = {
        b: _summarize_stratum(
            n_source=occ_n_src[b],
            n_target=occ_n_tgt[b],
            added=occ_add[b],
            deleted=occ_del[b],
            pair_records=occ_pairs[b],
            cfg=cfg,
        )
        for b in OCCLUSION_BUCKETS
    }

    # Modal Track ID Continuity (IAA_REVIEW_EFFORT.md §8.2: flag every mapping switch)
    per_track_continuity: List[Dict[str, Any]] = []
    mapping_switches: List[Dict[str, Any]] = []
    modal_hits = 0
    total_mapped_frames = 0

    for src_tid, seq in sorted(track_mappings.items(), key=lambda kv: str(kv[0])):
        counts: Dict[str, int] = {}
        raw_id_lookup: Dict[str, Union[int, str]] = {}
        for _, tgt_tid in seq:
            key = str(tgt_tid)
            counts[key] = counts.get(key, 0) + 1
            raw_id_lookup[key] = tgt_tid

        modal_key = max(counts.items(), key=lambda kv: kv[1])[0]
        modal_cnt = counts[modal_key]
        n_frames = len(seq)
        modal_hits += modal_cnt
        total_mapped_frames += n_frames
        ratio = float(modal_cnt / n_frames)

        # Count frame-to-frame transitions between different target track IDs
        transitions: List[Dict[str, Any]] = []
        for idx in range(1, len(seq)):
            prev_f, prev_tid = seq[idx - 1]
            curr_f, curr_tid = seq[idx]
            if str(prev_tid) != str(curr_tid):
                transitions.append(
                    {
                        "from_frame": prev_f,
                        "to_frame": curr_f,
                        "from_target_track_id": prev_tid,
                        "to_target_track_id": curr_tid,
                    }
                )

        entry = {
            "source_track_id": src_tid,
            "matched_frames": n_frames,
            "modal_target_track_id": raw_id_lookup[modal_key],
            "modal_continuity_ratio": round(ratio, 6),
            "distinct_target_tracks": len(counts),
            "transitions": transitions,
        }
        per_track_continuity.append(entry)
        if len(counts) > 1:
            mapping_switches.append(entry)

    overall_modal_ratio = float(modal_hits / total_mapped_frames) if total_mapped_frames > 0 else None

    # Rubber-stamping diagnostic on distant (50m_plus) and occluded strata (QA_QC_PAIN_POINTS.md §2)
    suspect_strata: List[Dict[str, Any]] = []
    for stratum_label, s_metrics in (("range:50m_plus", by_range["50m_plus"]), ("occlusion:occluded", by_occlusion["occluded"])):
        n_s = int(s_metrics["n_source"])
        t_rate = s_metrics["touched_rate"]
        if n_s >= cfg.rubber_stamp_min_boxes and t_rate is not None and float(t_rate) < cfg.rubber_stamp_touch_floor:
            suspect_strata.append(
                {
                    "stratum": stratum_label,
                    "n_source": n_s,
                    "touched_rate": t_rate,
                    "floor": cfg.rubber_stamp_touch_floor,
                }
            )

    return {
        "stage_pair": stage_pair,
        "status": cfg.status,
        "evaluable": True,
        "frames_evaluated": len(all_frames),
        "config": {
            "min_bev_iou": cfg.min_bev_iou,
            "max_center_dist_m": cfg.max_center_dist_m,
            "match_same_class_only": cfg.match_same_class_only,
            "materialise_tracks": cfg.materialise_tracks,
            "eps_center_m": cfg.eps_center_m,
            "eps_yaw_deg": round(math.degrees(cfg.eps_yaw_rad), 6),
            "eps_size_ratio": cfg.eps_size_ratio,
            "heading_flip_deg": round(math.degrees(cfg.heading_flip_rad), 6),
            "weights": {
                "w_add": cfg.w_add,
                "w_delete": cfg.w_delete,
                "w_center": cfg.w_center,
                "w_size": cfg.w_size,
                "w_yaw": cfg.w_yaw,
                "w_label": cfg.w_label,
                "w_attr": cfg.w_attr,
                "w_unchanged": cfg.w_unchanged,
            },
        },
        "overall": overall,
        "by_range": by_range,
        "by_occlusion": by_occlusion,
        "track_continuity": {
            "overall_modal_continuity_ratio": round(overall_modal_ratio, 6) if overall_modal_ratio is not None else None,
            "tracks_with_mapping_switch": len(mapping_switches),
            "switches": mapping_switches,
            "per_track": per_track_continuity,
        },
        "rubber_stamping": {
            "suspect": len(suspect_strata) > 0,
            "floor": cfg.rubber_stamp_touch_floor,
            "min_boxes": cfg.rubber_stamp_min_boxes,
            "flagged_strata": suspect_strata,
        },
        "added_boxes": [
            {"frame": b.frame, "track_id": b.track_id, "label": b.label, "range_m": round(b.range_m, 3)}
            for b in added_instances
        ],
        "deleted_boxes": [
            {"frame": b.frame, "track_id": b.track_id, "label": b.label, "range_m": round(b.range_m, 3)}
            for b in deleted_instances
        ],
    }


def analyze_snapshot_chain(
    *,
    s0_tracks: Optional[Sequence[Track]] = None,
    s1_tracks: Optional[Sequence[Track]] = None,
    s2_tracks: Optional[Sequence[Track]] = None,
    config: Optional[SnapshotDiffConfig] = None,
    ego: Optional[EgoPoses] = None,
    strict_null: bool = False,
) -> Dict[str, Any]:
    """Evaluates all available diffs along the ``S0 -> S1 -> S2`` lifecycle chain.

    - ``S0->S1``: Annotator correction effort & rubber-stamping check vs. pre-labels.
    - ``S1->S2``: QC adjudication rework vs. annotator submission (R1 First-Pass Yield).
    - ``S0->S2``: Net pre-label model quality vs. final post-QC truth (feedback to model team).
    """
    cfg = config if config is not None else SnapshotDiffConfig.provisional_iaa_defaults()
    transitions: Dict[str, Dict[str, Any]] = {}

    if s0_tracks is not None and s1_tracks is not None:
        transitions["S0->S1"] = compute_snapshot_diff(
            s0_tracks, s1_tracks, config=cfg, ego=ego, stage_pair="S0->S1", strict_null=strict_null
        )
    if s1_tracks is not None and s2_tracks is not None:
        transitions["S1->S2"] = compute_snapshot_diff(
            s1_tracks, s2_tracks, config=cfg, ego=ego, stage_pair="S1->S2", strict_null=strict_null
        )
    if s0_tracks is not None and s2_tracks is not None:
        transitions["S0->S2"] = compute_snapshot_diff(
            s0_tracks, s2_tracks, config=cfg, ego=ego, stage_pair="S0->S2", strict_null=strict_null
        )

    if not transitions:
        raise ValueError("At least two snapshots among (S0, S1, S2) are required to compute a diff.")

    summary: Dict[str, Any] = {
        "available_stages": [
            stage
            for stage, trks in (("S0", s0_tracks), ("S1", s1_tracks), ("S2", s2_tracks))
            if trks is not None
        ],
        "transitions_computed": list(transitions.keys()),
    }

    s01 = transitions.get("S0->S1")
    if s01 and s01.get("evaluable"):
        ov01 = s01["overall"]
        summary["annotator_touched_rate"] = ov01["touched_rate"]
        summary["annotator_source_box_touch_rate"] = ov01["source_box_touch_rate"]
        summary["annotator_effort_score"] = ov01["effort_score"]
        summary["rubber_stamping_suspect"] = s01["rubber_stamping"]["suspect"]

    s12 = transitions.get("S1->S2")
    if s12 and s12.get("evaluable"):
        ov12 = s12["overall"]
        qc_edits = int(ov12["added"]) + int(ov12["deleted"]) + int(ov12["modified_boxes"])
        summary["qc_touched_rate"] = ov12["touched_rate"]
        summary["qc_effort_score"] = ov12["effort_score"]
        summary["qc_total_box_edits"] = qc_edits
        summary["r1_first_pass_clean"] = qc_edits == 0

    s02 = transitions.get("S0->S2")
    if s02 and s02.get("evaluable"):
        ov02 = s02["overall"]
        n_s0 = int(ov02["n_source"])
        n_s2 = int(ov02["n_target"])
        matched = int(ov02["matched_pairs"])
        summary["prelabel_precision_vs_s2"] = round(matched / n_s0, 6) if n_s0 > 0 else None
        summary["prelabel_recall_vs_s2"] = round(matched / n_s2, 6) if n_s2 > 0 else None

    return {
        "summary": summary,
        "transitions": transitions,
    }


def _serialize_bev_box(
    inst: _BoxInstance,
    *,
    is_keyframe: bool,
    diff_status: str,
    matched_track_id: Optional[Union[int, str]] = None,
    changes: Optional[Mapping[str, bool]] = None,
    metrics: Optional[Mapping[str, float]] = None,
) -> Dict[str, Any]:
    c = inst.cuboid.center
    d = inst.cuboid.dims
    yaw = float(inst.cuboid.yaw)
    return {
        "track_id": inst.track_id,
        "label": inst.label,
        "cx": round(float(c[0]), 4),
        "cy": round(float(c[1]), 4),
        "cz": round(float(c[2]), 4),
        "dx": round(float(d[0]), 4),
        "dy": round(float(d[1]), 4),
        "dz": round(float(d[2]), 4),
        "yaw_rad": round(yaw, 5),
        "yaw_deg": round(math.degrees(yaw), 2),
        "range_m": round(float(inst.range_m), 3),
        "range_bucket": inst.range_bucket,
        "occluded": bool(inst.occluded),
        "is_keyframe": bool(is_keyframe),
        "diff_status": diff_status,
        "matched_track_id": matched_track_id,
        "changes": dict(changes) if changes is not None else None,
        "metrics": dict(metrics) if metrics is not None else None,
    }


def compute_frame_bev_diff(
    source_tracks: Optional[Sequence[Track]],
    target_tracks: Sequence[Track],
    frame: int,
    *,
    config: Optional[SnapshotDiffConfig] = None,
    ego: Optional[EgoPoses] = None,
) -> Dict[str, Any]:
    """Computes materialised single-frame 2D BEV cuboid descriptors and Hungarian diff overlay."""
    cfg = config if config is not None else SnapshotDiffConfig.provisional_iaa_defaults()
    f_idx = int(frame)

    def _frame_boxes(tracks: Sequence[Track]) -> Tuple[List[_BoxInstance], Dict[Union[int, str], bool]]:
        out: List[_BoxInstance] = []
        kf_lookup: Dict[Union[int, str], bool] = {}
        for trk in tracks:
            norm_label = str(trk.label).strip().upper()
            base_attrs = dict(trk.attributes)
            ks = trk.shape_at(f_idx)
            is_kf = bool(ks is not None and ks.visible)
            kf_lookup[trk.track_id] = is_kf
            if cfg.materialise_tracks:
                mat = trk.materialise(ego=ego, use_ego=True)
                tf = mat.get(f_idx)
                if tf is None or not tf.visible:
                    continue
                cuboid = tf.cuboid
                occ = bool(tf.occluded)
            else:
                if ks is None or not ks.visible:
                    continue
                cuboid = ks.cuboid
                occ = bool(ks.occluded)
            merged_attrs = {**base_attrs, **(dict(ks.attributes) if ks is not None else {})}
            r_m = float(math.hypot(float(cuboid.center[0]), float(cuboid.center[1])))
            out.append(
                _BoxInstance(
                    frame=f_idx,
                    track_id=trk.track_id,
                    label=norm_label,
                    cuboid=cuboid,
                    occluded=occ,
                    attributes=merged_attrs,
                    range_m=r_m,
                    range_bucket=_classify_range_bucket(r_m),
                    occlusion_bucket="occluded" if occ else "visible_clear",
                )
            )
        return out, kf_lookup

    t_list, t_kf = _frame_boxes(target_tracks)
    if source_tracks is None:
        return {
            "frame": f_idx,
            "source_available": False,
            "source_boxes": [],
            "target_boxes": [
                _serialize_bev_box(tb, is_keyframe=t_kf.get(tb.track_id, False), diff_status="live_only")
                for tb in t_list
            ],
            "frame_summary": {
                "source_count": 0,
                "target_count": len(t_list),
                "matched": 0,
                "unchanged": 0,
                "modified": 0,
                "added": 0,
                "deleted": 0,
                "heading_flips": 0,
            },
        }

    s_list, s_kf = _frame_boxes(source_tracks)
    min_bev = cfg.min_bev_iou if cfg.min_bev_iou is not None else 0.03
    max_dist = cfg.max_center_dist_m if cfg.max_center_dist_m is not None else 2.0
    eps_c = cfg.eps_center_m if cfg.eps_center_m is not None else 0.10
    eps_y = cfg.eps_yaw_rad if cfg.eps_yaw_rad is not None else math.radians(3.0)
    eps_s = cfg.eps_size_ratio if cfg.eps_size_ratio is not None else 0.05
    flip_rad = cfg.heading_flip_rad if cfg.heading_flip_rad is not None else math.radians(150.0)

    matched, un_s, un_t = _match_frame_instances(
        s_list,
        t_list,
        min_bev_iou=min_bev,
        max_center_dist_m=max_dist,
        same_class_only=cfg.match_same_class_only,
    )

    source_boxes: List[Dict[str, Any]] = []
    target_boxes: List[Dict[str, Any]] = []
    unchanged = 0
    modified = 0
    heading_flips = 0

    for s_idx, t_idx, b_iou, d_xy in matched:
        sb = s_list[s_idx]
        tb = t_list[t_idx]
        d_3d = float(np.linalg.norm(tb.cuboid.center - sb.cuboid.center))
        geo_rad = geodesic_distance(sb.cuboid.rotation, tb.cuboid.rotation)
        geo_deg = math.degrees(geo_rad)
        is_flip = geo_rad > flip_rad
        rel_dims = np.abs(tb.cuboid.dims - sb.cuboid.dims) / np.maximum(sb.cuboid.dims, 1e-6)
        max_rel_dim = float(np.max(rel_dims))
        ase_val = aligned_size_error(sb.cuboid.dims, tb.cuboid.dims)
        iou_3d = iou_3d_oriented(sb.cuboid, tb.cuboid)

        attrs_s = _clean_attributes(sb.attributes, sb.occluded, cfg.include_occlusion_in_attr)
        attrs_t = _clean_attributes(tb.attributes, tb.occluded, cfg.include_occlusion_in_attr)
        changes = {
            "center": bool(d_3d > eps_c),
            "size": bool(max_rel_dim > eps_s),
            "yaw": bool(geo_rad > eps_y),
            "label": bool(sb.label != tb.label),
            "attr": bool(attrs_s != attrs_t),
        }
        any_change = any(changes.values())
        if is_flip:
            heading_flips += 1
            modified += 1
            st_label = "heading_flip"
        elif any_change:
            modified += 1
            st_label = "modified"
        else:
            unchanged += 1
            st_label = "unchanged"

        metrics = {
            "iou_bev": round(b_iou, 4),
            "iou_3d": round(iou_3d, 4),
            "center_err_3d_m": round(d_3d, 4),
            "center_err_xy_m": round(d_xy, 4),
            "geodesic_err_deg": round(geo_deg, 2),
            "ase": round(ase_val, 4),
        }
        source_boxes.append(
            _serialize_bev_box(
                sb,
                is_keyframe=s_kf.get(sb.track_id, False),
                diff_status=st_label,
                matched_track_id=tb.track_id,
                changes=changes,
                metrics=metrics,
            )
        )
        target_boxes.append(
            _serialize_bev_box(
                tb,
                is_keyframe=t_kf.get(tb.track_id, False),
                diff_status=st_label,
                matched_track_id=sb.track_id,
                changes=changes,
                metrics=metrics,
            )
        )

    for s_idx in un_s:
        sb = s_list[s_idx]
        source_boxes.append(
            _serialize_bev_box(sb, is_keyframe=s_kf.get(sb.track_id, False), diff_status="deleted")
        )
    for t_idx in un_t:
        tb = t_list[t_idx]
        target_boxes.append(
            _serialize_bev_box(tb, is_keyframe=t_kf.get(tb.track_id, False), diff_status="added")
        )

    return {
        "frame": f_idx,
        "source_available": True,
        "source_boxes": source_boxes,
        "target_boxes": target_boxes,
        "frame_summary": {
            "source_count": len(s_list),
            "target_count": len(t_list),
            "matched": len(matched),
            "unchanged": unchanged,
            "modified": modified,
            "added": len(un_t),
            "deleted": len(un_s),
            "heading_flips": heading_flips,
        },
    }


