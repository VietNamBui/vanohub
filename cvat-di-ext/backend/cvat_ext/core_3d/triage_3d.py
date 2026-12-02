"""
triage_3d.py - 3D Bipartite PD Scoring, Wilson 95% Priority Queue & Tier-2 Routing.

Implements QĐ-011, QĐ-012, QĐ-013, and ADR-003 for 3D 9-DOF Cuboids (CPU only, 0 VRAM):
1. Exact oriented BEV IoU & 3D IoU via Sutherland-Hodgman polygon clipping (<0.05ms/pair).
2. Hungarian bipartite matching (scipy.optimize.linear_sum_assignment) + Schubert PD:
       PD = (1 + s_other - s_same) / 2
3. Ambiguity band detection (0.45 < PD < 0.65) -> FindingRoute.AMBIGUOUS_TIER2.
4. Prefix-monotone Wilson 95% confidence lower-bound ranking for Top 15% frame triage.
"""

from __future__ import annotations

import math
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

import numpy as np

from .checker_9dof import Finding9DOF, FindingRoute
from .cuboid9 import Cuboid9
from .stats import linear_sum_assignment as _linear_sum_assignment, wilson_lower_bound
from .cuboid9 import Cuboid9
from .stats import wilson_lower_bound


AMBIGUOUS_PD_LOW = 0.45
AMBIGUOUS_PD_HIGH = 0.65

DEFAULT_3D_TYPE_WEIGHTS: Dict[str, float] = {
    "drop": 1.5,
    "flip": 1.5,
    "yaw_inversion_180": 1.5,
    "qd010_axis_swap": 1.5,
    "id_swap": 1.5,
    "id_shift_teleportation": 1.5,
    "shift": 1.0,
    "spawn": 1.0,
}

SEVERITY_BASE_PROB: Dict[str, float] = {
    "BLOCKER": 0.92,
    "WARNING": 0.72,
    "ADVISORY": 0.48,
}


def _bev_corners_ccw(box: Cuboid9) -> List[Tuple[float, float]]:
    """Return 4 counter-clockwise XY corners of ``box`` projected onto BEV."""
    cx, cy = float(box.center[0]), float(box.center[1])
    hx, hy = float(box.dims[0]) * 0.5, float(box.dims[1]) * 0.5
    yaw = box.yaw
    c, s = math.cos(yaw), math.sin(yaw)
    local = ((-hx, -hy), (hx, -hy), (hx, hy), (-hx, hy))
    return [(cx + lx * c - ly * s, cy + lx * s + ly * c) for lx, ly in local]


def _polygon_area_xy(poly: Sequence[Tuple[float, float]]) -> float:
    n = len(poly)
    if n < 3:
        return 0.0
    area2 = 0.0
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        area2 += x1 * y2 - x2 * y1
    return 0.5 * abs(area2)


def _clip_polygon_ccw(
    subject: List[Tuple[float, float]],
    clip: Sequence[Tuple[float, float]],
) -> List[Tuple[float, float]]:
    """Sutherland-Hodgman clipping of convex ``subject`` against CCW convex ``clip``."""
    output: List[Tuple[float, float]] = list(subject)
    n_clip = len(clip)
    for i in range(n_clip):
        if not output:
            return []
        ax, ay = clip[i]
        bx, by = clip[(i + 1) % n_clip]
        edx, edy = bx - ax, by - ay

        def _cross(pt: Tuple[float, float]) -> float:
            return edx * (pt[1] - ay) - edy * (pt[0] - ax)

        inp = output
        output = []
        s_pt = inp[-1]
        s_val = _cross(s_pt)
        for e_pt in inp:
            e_val = _cross(e_pt)
            if e_val >= -1e-12:
                if s_val < -1e-12:
                    denom = s_val - e_val
                    t = s_val / denom if abs(denom) > 1e-15 else 0.0
                    output.append((s_pt[0] + t * (e_pt[0] - s_pt[0]), s_pt[1] + t * (e_pt[1] - s_pt[1])))
                output.append(e_pt)
            elif s_val >= -1e-12:
                denom = s_val - e_val
                t = s_val / denom if abs(denom) > 1e-15 else 0.0
                output.append((s_pt[0] + t * (e_pt[0] - s_pt[0]), s_pt[1] + t * (e_pt[1] - s_pt[1])))
            s_pt, s_val = e_pt, e_val
    return output


def bev_iou_oriented(box_a: Cuboid9, box_b: Cuboid9) -> float:
    """Exact oriented Bird's-Eye-View IoU in ``[0, 1]`` between two :class:`Cuboid9`."""
    r_a = 0.5 * math.hypot(float(box_a.dims[0]), float(box_a.dims[1]))
    r_b = 0.5 * math.hypot(float(box_b.dims[0]), float(box_b.dims[1]))
    dist_xy = math.hypot(
        float(box_a.center[0] - box_b.center[0]),
        float(box_a.center[1] - box_b.center[1]),
    )
    if dist_xy >= r_a + r_b:
        return 0.0

    poly_a = _bev_corners_ccw(box_a)
    poly_b = _bev_corners_ccw(box_b)
    inter_poly = _clip_polygon_ccw(poly_a, poly_b)
    inter = _polygon_area_xy(inter_poly)
    if inter <= 0.0:
        return 0.0
    area_a = float(box_a.dims[0] * box_a.dims[1])
    area_b = float(box_b.dims[0] * box_b.dims[1])
    union = area_a + area_b - inter
    return float(inter / union) if union > 0.0 else 0.0


def iou_3d_oriented(box_a: Cuboid9, box_b: Cuboid9) -> float:
    """Oriented 3D IoU combining BEV polygon intersection and vertical Z overlap."""
    za_min = float(box_a.center[2] - 0.5 * box_a.dims[2])
    za_max = float(box_a.center[2] + 0.5 * box_a.dims[2])
    zb_min = float(box_b.center[2] - 0.5 * box_b.dims[2])
    zb_max = float(box_b.center[2] + 0.5 * box_b.dims[2])
    inter_z = min(za_max, zb_max) - max(za_min, zb_min)
    if inter_z <= 0.0:
        return 0.0

    r_a = 0.5 * math.hypot(float(box_a.dims[0]), float(box_a.dims[1]))
    r_b = 0.5 * math.hypot(float(box_b.dims[0]), float(box_b.dims[1]))
    dist_xy = math.hypot(
        float(box_a.center[0] - box_b.center[0]),
        float(box_a.center[1] - box_b.center[1]),
    )
    if dist_xy >= r_a + r_b:
        return 0.0

    inter_xy = _polygon_area_xy(_clip_polygon_ccw(_bev_corners_ccw(box_a), _bev_corners_ccw(box_b)))
    if inter_xy <= 0.0:
        return 0.0
    inter_vol = inter_xy * inter_z
    union_vol = box_a.volume + box_b.volume - inter_vol
    return float(inter_vol / union_vol) if union_vol > 0.0 else 0.0


def _bipartite_match(iou_matrix: np.ndarray, min_iou: float) -> Tuple[Dict[int, int], Set[int]]:
    """Hungarian 1-to-1 matching maximizing BEV IoU subject to ``iou >= min_iou``."""
    n_h, n_p = iou_matrix.shape
    if n_h == 0 or n_p == 0:
        return {}, set()
    cost = 1.0 - iou_matrix
    rows: np.ndarray
    cols: np.ndarray
    rows, cols = _linear_sum_assignment(cost)
    pairs: List[Tuple[int, int]] = list(zip(rows.tolist(), cols.tolist()))

    matched_h_to_p: Dict[int, int] = {}
    matched_preds: Set[int] = set()
    for r, c in pairs:
        if float(iou_matrix[r, c]) >= min_iou:
            matched_h_to_p[int(r)] = int(c)
            matched_preds.add(int(c))
    return matched_h_to_p, matched_preds


def _coerce_cuboid(obj: Any) -> Cuboid9:
    if isinstance(obj, Cuboid9):
        return obj
    if isinstance(obj, Mapping):
        if isinstance(obj.get("cuboid"), Cuboid9):
            return obj["cuboid"]
        if "points" in obj:
            return Cuboid9.from_cvat(obj["points"][:9])
        return Cuboid9.from_yaw(obj["center"], obj["dims"], float(obj.get("yaw", 0.0)))
    return Cuboid9.from_cvat(obj[:9])


def score_3d_frame_pd(
    humans: Sequence[Mapping[str, Any]],
    predictions: Sequence[Mapping[str, Any]],
    *,
    match_bev_iou: float = 0.30,
    tight_bev_iou: float = 0.70,
    drop_max_bev_iou: float = 0.10,
    flip_min_conf: float = 0.25,
) -> List[Dict[str, Any]]:
    """Score one 3D frame via Hungarian BEV IoU matching + Schubert PD (QĐ-011).

    Each item in ``humans`` has ``{"id", "label", "cuboid" | "points"}``.
    Each item in ``predictions`` has ``{"label", "conf" | "confidence", "cuboid" | "points"}``.
    """
    h_boxes = [_coerce_cuboid(h) for h in humans]
    p_boxes = [_coerce_cuboid(p) for p in predictions]
    h_labels = [str(h.get("label", h.get("class", "VEHICLE"))).strip().upper() for h in humans]
    p_labels = [str(p.get("label", p.get("class", "VEHICLE"))).strip().upper() for p in predictions]
    p_confs = [float(p.get("conf", p.get("confidence", 0.0))) for p in predictions]

    n_h, n_p = len(h_boxes), len(p_boxes)
    iou_mat = np.zeros((n_h, n_p), dtype=float)
    for i in range(n_h):
        for j in range(n_p):
            iou_mat[i, j] = bev_iou_oriented(h_boxes[i], p_boxes[j])

    matched_h, matched_p = _bipartite_match(iou_mat, min_iou=match_bev_iou)
    units: List[Dict[str, Any]] = []

    for i, h in enumerate(humans):
        h_cls = h_labels[i]
        s_same = 0.0
        s_other = 0.0
        best_other_cls: Optional[str] = None
        loc_iou: Optional[float] = None

        j_assigned = matched_h.get(i)
        if j_assigned is not None:
            loc_iou = float(iou_mat[i, j_assigned])
            if p_labels[j_assigned] == h_cls:
                s_same = p_confs[j_assigned]
            else:
                s_other = p_confs[j_assigned]
                best_other_cls = p_labels[j_assigned]

        for j in range(n_p):
            if iou_mat[i, j] < match_bev_iou:
                continue
            if p_labels[j] == h_cls:
                s_same = max(s_same, p_confs[j])
            elif p_confs[j] > s_other:
                s_other = p_confs[j]
                best_other_cls = p_labels[j]

        pd = 0.5 * (1.0 + s_other - s_same)
        shift_score = max(0.0, 1.0 - loc_iou) if loc_iou is not None and loc_iou < tight_bev_iou else 0.0

        if j_assigned is None and s_same == 0.0 and s_other < flip_min_conf:
            u_type = "spawn"
        elif s_other >= flip_min_conf and s_other > s_same:
            u_type = "flip"
        elif shift_score > 0.0:
            u_type = "shift"
        else:
            u_type = "ok"

        ambiguous = AMBIGUOUS_PD_LOW < pd < AMBIGUOUS_PD_HIGH or u_type == "spawn"
        if ambiguous and u_type != "ok":
            route = FindingRoute.AMBIGUOUS_TIER2
        elif u_type in ("flip", "shift"):
            route = FindingRoute.PROPOSAL
        elif u_type == "ok" and AMBIGUOUS_PD_LOW < pd < AMBIGUOUS_PD_HIGH:
            route = FindingRoute.AMBIGUOUS_TIER2
        else:
            route = FindingRoute.CLEAR

        units.append({
            "side": "human",
            "id": h.get("id", i),
            "track_id": h.get("track_id", h.get("id", i)),
            "label": h_cls,
            "model_label": best_other_cls,
            "type": u_type,
            "bev_iou": round(loc_iou, 4) if loc_iou is not None else None,
            "s_same": round(s_same, 4),
            "s_other": round(s_other, 4),
            "score_pd": round(pd, 4),
            "score_shift": round(shift_score, 4),
            "route": route.value,
        })

    for j, p in enumerate(predictions):
        if j in matched_p:
            continue
        if any(iou_mat[i, j] >= drop_max_bev_iou for i in range(n_h)):
            continue
        conf = p_confs[j]
        if AMBIGUOUS_PD_LOW < conf < AMBIGUOUS_PD_HIGH:
            route = FindingRoute.AMBIGUOUS_TIER2
        elif conf >= AMBIGUOUS_PD_HIGH:
            route = FindingRoute.REVIEWER
        else:
            route = FindingRoute.CLEAR
        units.append({
            "side": "model",
            "id": p.get("id", f"pred-{j}"),
            "track_id": None,
            "label": p_labels[j],
            "model_label": p_labels[j],
            "type": "drop",
            "bev_iou": 0.0,
            "s_same": 0.0,
            "s_other": round(conf, 4),
            "score_pd": round(conf, 4),
            "score_shift": 0.0,
            "route": route.value,
        })

    return units


# Delegated to canonical stats.wilson_lower_bound


def wilson_prefix_priority(probs: Iterable[float], min_prob: float = 0.45, z: float = 1.96) -> float:
    """Prefix-monotone Wilson 95% lower-bound priority score for a single frame."""
    cands = sorted(
        (max(0.0, min(1.0, float(p))) for p in probs if float(p) >= min_prob),
        reverse=True,
    )
    if not cands:
        return 0.0
    best = 0.0
    acc = 0.0
    for m, val in enumerate(cands, start=1):
        acc += val
        wl = wilson_lower_bound(acc, m, z=z)
        if wl > best:
            best = wl
    return round(float(best), 6)


def finding_risk_probability(finding: Finding9DOF) -> float:
    """Map a deterministic Tier-1 :class:`Finding9DOF` to a calibrated defect probability in ``[0, 1]``."""
    if finding.route == FindingRoute.AMBIGUOUS_TIER2:
        pd_val = finding.measurements.get("pd_score", finding.measurements.get("support_ratio"))
        if isinstance(pd_val, (int, float)) and math.isfinite(pd_val):
            return max(AMBIGUOUS_PD_LOW + 0.01, min(AMBIGUOUS_PD_HIGH - 0.01, float(pd_val)))
        return 0.55
    base = SEVERITY_BASE_PROB.get(str(finding.severity).upper(), 0.65)
    f_key = str(finding.finding_type).lower()
    wt = DEFAULT_3D_TYPE_WEIGHTS.get(f_key, 1.0)
    return min(0.99, round(base * min(1.05, 0.85 + 0.10 * wt), 4))


def rank_3d_frames_wilson(
    all_frames: Sequence[int],
    findings: Sequence[Finding9DOF],
    *,
    pd_units_by_frame: Optional[Mapping[int, Sequence[Mapping[str, Any]]]] = None,
    budget: float = 0.15,
    min_prob: float = 0.45,
    z: float = 1.96,
) -> Dict[str, Any]:
    """Build Top-15% Wilson 95% lower-bound priority frame queue for a 3D job (QĐ-012 / QĐ-013)."""
    frame_probs: Dict[int, List[float]] = {int(f): [] for f in all_frames}
    not_evaluable_ids: List[str] = []

    for f_obj in findings:
        if getattr(f_obj, "evaluation_status", "EVALUATED") == "NOT_EVALUABLE":
            not_evaluable_ids.append(f_obj.finding_id)
            continue
        prob = finding_risk_probability(f_obj)
        spans = f_obj.intervals or (f_obj.frames,)
        for span in spans:
            for frm in range(int(span[0]), int(span[1]) + 1):
                frame_probs.setdefault(frm, []).append(prob)

    if pd_units_by_frame:
        for frm, units in pd_units_by_frame.items():
            bucket = frame_probs.setdefault(int(frm), [])
            for u in units:
                if u.get("type") == "ok" and u.get("route") != FindingRoute.AMBIGUOUS_TIER2.value:
                    continue
                bucket.append(float(u.get("score_pd", 0.0)))

    wilson_by_frame: Dict[int, float] = {}
    raw_sum_by_frame: Dict[int, float] = {}
    for frm, probs in frame_probs.items():
        wilson_by_frame[frm] = wilson_prefix_priority(probs, min_prob=min_prob, z=z)
        raw_sum_by_frame[frm] = round(sum(p for p in probs if p >= min_prob), 4)

    ordered = sorted(
        frame_probs.keys(),
        key=lambda frm: (-wilson_by_frame[frm], -raw_sum_by_frame[frm], frm),
    )
    budget_clamped = min(max(float(budget), 0.01), 1.0)
    k = max(1, math.ceil(budget_clamped * len(ordered))) if ordered else 0
    top_list = ordered[:k]
    top_set = set(top_list)
    wilson_cutoff = wilson_by_frame[top_list[-1]] if top_list else 0.0

    ranked_records: List[Dict[str, Any]] = [
        {
            "frame": frm,
            "rank": idx + 1,
            "wilson_lower": round(wilson_by_frame[frm], 4),
            "score": raw_sum_by_frame[frm],
            "risk_count": len(frame_probs[frm]),
            "in_priority_budget": frm in top_set,
        }
        for idx, frm in enumerate(ordered)
    ]

    return {
        "ranking_method": "wilson_95_lower_bound",
        "budget_ratio": budget_clamped,
        "total_frames": len(ordered),
        "frames_in_budget": len(top_list),
        "wilson_cutoff": round(wilson_cutoff, 4),
        "top_frames": top_list,
        "not_evaluable_finding_ids": not_evaluable_ids,
        "ranked_frames": ranked_records,
    }

