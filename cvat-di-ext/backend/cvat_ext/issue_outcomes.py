# SPDX-License-Identifier: MIT
"""
Issue outcomes: was an issue right (TP), wrong (FP), or not yet known?

"The annotator interacted with it" cannot answer that under the issue gate: blocking issues
*must* be interacted with, and "Mark fixed" can be clicked without changing anything. So an
outcome combines two independent facts:

1. **Did the object change?** The issue's object is looked up in the snapshot that was in force
   when the issue was filed (S0 = pre-labels, or S1 = submission for issues raised in review),
   and matched against the current annotations with P-004's geometric matcher
   (`core_3d.snapshot_diff`: Hungarian on oriented BEV IoU + centre distance; IDs are not used
   because CVAT re-creates track rows on save).
2. **What did QC decide?** (from the issue's lifecycle markers).

Verdicts:
  tp                    object changed (or a box was added for a missing object) and QC resolved
  fp                    QC marked it [NOT-AN-ISSUE]
  resolved_unchanged    QC resolved but nothing changed (accepted as-is, or fixed elsewhere):
                        reported, never counted as TP
  fixed_pending_qc      marked fixed and the object changed; QC has not verified yet
  rubber_stamp_suspect  marked fixed but the object is unchanged
  changed_unmarked      object changed but nobody marked the issue
  pending               open/unclear and unchanged
  no_baseline           no snapshot existed when the issue was filed
  unmatched             the issue's position matches no box in the baseline (unknown)

Precision = tp / (tp + fp). Everything else is excluded rather than guessed.
Django-free: inputs are plain rows/dicts.
"""

from __future__ import annotations

import json
import math
import re
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from typing import Any

import numpy as np

from cvat_ext.core_3d.snapshot_diff import (
    SnapshotDiffConfig,
    _clean_attributes,
    _extract_instances_by_frame,
    _match_frame_instances,
)
from cvat_ext.core_3d.rotation import geodesic_distance
from cvat_ext.core_3d.stats import linear_sum_assignment
from cvat_ext.issue_domain import extract_resolution_basis as _domain_extract_resolution_basis
from cvat_ext.tier1_bridge import build_tracks

OBJECT_RADIUS_M = 2.0
_REF_RE = re.compile(r"\[REF:([^\]\r\n]+)\]")
_CODE_RE = re.compile(r"^\[(E[1-6]|[A-Z]{3}-[A-Z0-9]{2,8})\]")
_FRAMES_RE = re.compile(r"\[FRAMES:(\d+)(?:-(\d+))?\]")
# Matches both wire formats:
#   semicolon-separated  [PARAMS:key=value;key2=value2]  (emitted by issue_domain.format_params_tag)
#   legacy JSON          [PARAMS:{"sub_code":"GEO-HDG"}]  (hand-written in older tests / comments)
_PARAMS_RE = re.compile(r"\[PARAMS:([^\r\n\]]+)\]")
_QC_FIXED_RE = re.compile(r"\[QC-FIXED\]", re.IGNORECASE)

_DEFECT_REQUIRED_AXIS: dict[str, str] = {
    # Full-taxonomy codes
    "CLS-LABEL": "label",
    "CLS-ATTR": "attr",
    "GEO-HDG": "yaw",
    "GEO-YAW": "yaw",
    "GEO-SIZE": "size",
    "TRK-SIZE": "size",
    # Unambiguous simplified-taxonomy outer codes (E1=Existence, E3=mixed GEO-POS/SIZE/YAW/GND,
    # E5=Logic, E6=mixed TRK-IDSW/FRAG/JUMP/SIZE — those resolve via sub_code or REF sub_key)
    "E2": "label",   # CLS-LABEL (CLS-UNK escalations cannot be marked addressed by annotators)
    "E4": "attr",    # CLS-ATTR
}

_REF_SUBKEY_TO_CODE: dict[str, str] = {
    "unknown_class": "CLS-LABEL",
    "missing_attr": "CLS-ATTR",
    "heading_flipped": "GEO-HDG",
    "yaw_inversion_180": "GEO-HDG",
    "qd010_axis_swap": "GEO-HDG",
    "vehicle_fwd_axis": "GEO-HDG",
    "heading_consistency": "GEO-HDG",
    "hdg": "GEO-HDG",
    "yaw_outlier": "GEO-YAW",
    "lshape_yaw": "GEO-YAW",
    "size_prior": "GEO-SIZE",
    "box_truncation": "GEO-SIZE",
    "bottom_truncated": "GEO-SIZE",
    "top_truncated": "GEO-SIZE",
    "face_margin": "GEO-SIZE",
    "dimension_jitter": "TRK-SIZE",
    "size_drift": "TRK-SIZE",
    "z_elevation": "GEO-GND",
    "ground_snap": "GEO-GND",
    "max_distance": "GEO-POS",
    "excessive_tilt": "GEO-TILT",
    "non_zero_roll_pitch_7dof": "GEO-TILT",
}


def extract_defect_code(first_message: str) -> str | None:
    """Extracts the specific defect code from `[PARAMS:...]` or `[REF:...]`, falling back to outer code.

    Handles:
      - Semicolon-separated `[PARAMS:sub_code=GEO-HDG;...]` (emitted by `issue_domain.format_params_tag`)
      - Legacy JSON `[PARAMS:{"sub_code":"GEO-HDG"}]`
      - Auto/Pre-QC `[REF:auto:E3:t1:<sub_key>]` when outer code is simplified `E1`..`E6`
    """
    msg = (first_message or "").strip()
    m = _CODE_RE.match(msg)
    outer = m.group(1).upper() if m else None
    pm = _PARAMS_RE.search(msg)
    if pm:
        raw = pm.group(1).strip()
        sub: str | None = None
        if raw.startswith("{"):
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict) and isinstance(parsed.get("sub_code"), str):
                    sub = parsed["sub_code"].strip().upper() or None
            except (ValueError, TypeError):
                pass
        if sub is None:
            for token in re.split(r"[;&]", raw):
                if "=" in token:
                    k, _, v = token.partition("=")
                    if k.strip().lower() == "sub_code":
                        sub = v.strip().upper() or None
                        break
        if sub:
            return sub

    if outer in ("E1", "E2", "E3", "E4", "E5", "E6"):
        rm = _REF_RE.search(msg)
        if rm:
            sub_key = rm.group(1).rsplit(":", 1)[-1].strip().lower()
            mapped = _REF_SUBKEY_TO_CODE.get(sub_key)
            if mapped:
                return mapped

    return outer


def issue_source(first_message: str) -> str:
    """'auto' (filed by Auto-Check), 'ext:<prefix>' (another tool's REF), or 'manual'."""
    m = _REF_RE.search(first_message or "")
    if m:
        ref = m.group(1)
        if ref.startswith("auto:"):
            return "auto"
        return f"ext:{ref.split(':', 1)[0]}"
    return "manual"


def is_missing_object_issue(first_message: str) -> bool:
    msg = first_message or ""
    eff_code = extract_defect_code(msg)
    ref = _REF_RE.search(msg)
    ref_val = ref.group(1).lower() if ref else ""
    return bool(
        eff_code in ("EXI-MISS", "CLS-UNK", "CLS-UNCL")
        or ref_val.endswith((":exi_miss", ":cls_unk", ":cls_uncl"))
        or ":s0_deleted:" in ref_val
    )


def extract_resolution_basis(messages: Sequence[Any]) -> str | None:
    """Returns `'consensus'` or `'customer'` when the latest closing `[RESOLVED]` comment carries a `[BASIS:...]` tag."""
    return _domain_extract_resolution_basis(messages)


def extract_frames_span(message: str) -> tuple[int, int] | None:
    """Extracts `(start_frame, end_frame)` from `[FRAMES:a-b]` or `[FRAMES:a]` tag if present."""
    m = _FRAMES_RE.search(message or "")
    if not m:
        return None
    a = int(m.group(1))
    b = int(m.group(2)) if m.group(2) is not None else a
    return (min(a, b), max(a, b))


def is_qc_fixed_issue(messages: Sequence[str]) -> bool:
    """True if any comment on the issue carries the `[QC-FIXED]` atomic in-place fix marker."""
    return any(bool(_QC_FIXED_RE.search(m or "")) for m in messages)


class SnapshotIndex:
    """Per-frame box instances of one snapshot, materialised once."""

    def __init__(self, rows: Sequence[Mapping[str, Any]], *, ego: Any = None) -> None:
        tracks, self.skipped = build_tracks(rows)
        self.by_frame = _extract_instances_by_frame(tracks, ego=ego, materialise=True)

    def at(self, frame: int) -> list[Any]:
        return list(self.by_frame.get(int(frame), []))


def _nearest(instances: Sequence[Any], xy: Sequence[float], radius: float) -> int | None:
    best, best_d = None, radius
    for i, inst in enumerate(instances):
        d = math.hypot(float(inst.cuboid.center[0]) - xy[0], float(inst.cuboid.center[1]) - xy[1])
        if d <= best_d:
            best, best_d = i, d
    return best


def _single_frame_object_change(
    baseline: SnapshotIndex,
    target: SnapshotIndex,
    frame: int,
    xy: tuple[float, float],
    *,
    missing_object: bool,
    radius: float,
    cfg: SnapshotDiffConfig,
    defect_code: str | None = None,
) -> dict[str, Any]:
    src = baseline.at(frame)
    tgt = target.at(frame)

    if missing_object:
        near_src = _nearest(src, xy, radius)
        near_tgt = _nearest(tgt, xy, radius)
        if near_tgt is not None and near_src is None:
            return {"status": "added", "frame": frame}
        if near_tgt is not None and near_src is not None:
            return {"status": "added", "frame": frame, "note": "a box existed nearby before; one exists now"}
        return {"status": "still_missing", "frame": frame}

    s_idx = _nearest(src, xy, radius)
    if s_idx is None:
        return {"status": "no_object", "reason": f"no box within {radius} m in the baseline"}

    matched, _un_s, _un_t = _match_frame_instances(
        src, tgt,
        min_bev_iou=float(cfg.min_bev_iou or 0.03),
        max_center_dist_m=float(cfg.max_center_dist_m or 2.0),
        same_class_only=False,
    )
    pair = next(((t, b, d) for s, t, b, d in matched if s == s_idx), None)
    if pair is None:
        return {"status": "deleted", "frame": frame}
    sb, tb = src[s_idx], tgt[pair[0]]
    d_center = float(math.dist(sb.cuboid.center, tb.cuboid.center))
    rel = max(
        abs(float(tb.cuboid.dims[k]) - float(sb.cuboid.dims[k])) / max(float(sb.cuboid.dims[k]), 1e-6)
        for k in range(3)
    )
    geo = float(geodesic_distance(sb.cuboid.rotation, tb.cuboid.rotation))
    attrs_s = _clean_attributes(sb.attributes, sb.occluded, bool(cfg.include_occlusion_in_attr))
    attrs_t = _clean_attributes(tb.attributes, tb.occluded, bool(cfg.include_occlusion_in_attr))
    changes = {
        "center": d_center > float(cfg.eps_center_m or 0.10),
        "size": rel > float(cfg.eps_size_ratio or 0.05),
        "yaw": geo > float(cfg.eps_yaw_rad or math.radians(3.0)),
        "label": sb.label != tb.label,
        "attr": attrs_s != attrs_t,
    }
    norm_code = str(defect_code or "").strip().upper()
    req_axis = _DEFECT_REQUIRED_AXIS.get(norm_code)
    any_changed = any(changes.values())
    axis_unfixed = req_axis is not None and not changes.get(req_axis, False)
    status = "unchanged" if (not any_changed or axis_unfixed) else "changed"
    out: dict[str, Any] = {
        "status": status,
        "changes": changes,
        "center_m": round(d_center, 3),
        "max_rel_size": round(rel, 3),
        "yaw_deg": round(math.degrees(geo), 2),
    }
    if axis_unfixed:
        out["relevant_axis_unchanged"] = True
        out["required_axis"] = req_axis
    return out


def object_change(
    baseline: SnapshotIndex,
    target: SnapshotIndex,
    frame: int,
    position: Sequence[float],
    *,
    missing_object: bool = False,
    radius: float = OBJECT_RADIUS_M,
    config: SnapshotDiffConfig | None = None,
    frames_span: tuple[int, int] | None = None,
    defect_code: str | None = None,
) -> dict[str, Any]:
    """What happened to the issue's object between baseline and target on its frame or `[FRAMES:a-b]` span.

    status: changed | unchanged | deleted | added | still_missing | no_object
    """
    cfg = config or SnapshotDiffConfig.provisional_iaa_defaults()
    if position is None or len(position) < 3:
        return {"status": "no_object", "reason": "issue has no 3D position"}
    xy = (float(position[0]), float(position[1]))

    primary = _single_frame_object_change(
        baseline, target, frame, xy,
        missing_object=missing_object, radius=radius, cfg=cfg,
        defect_code=defect_code,
    )
    if primary["status"] in ("changed", "deleted", "added") or frames_span is None:
        primary.pop("frame", None)
        return primary

    lo, hi = frames_span
    if hi <= lo:
        primary.pop("frame", None)
        return primary

    for f in range(lo, min(hi + 1, lo + 65)):
        if f == frame:
            continue
        res = _single_frame_object_change(
            baseline, target, f, xy,
            missing_object=missing_object, radius=radius, cfg=cfg,
            defect_code=defect_code,
        )
        if res["status"] in ("changed", "deleted", "added"):
            res["span_frame_matched"] = f
            res.pop("frame", None)
            return res

    primary.pop("frame", None)
    return primary


def classify(
    lifecycle: str,
    change_status: str | None,
    *,
    qc_fixed: bool = False,
    resolution_basis: str | None = None,
) -> str:
    """Verdict from the issue's lifecycle status and what happened to its object."""
    if lifecycle == "resolved":
        norm_basis = (resolution_basis or "").strip().lower()
        if norm_basis == "consensus":
            return "accepted_consensus"
        if norm_basis == "customer":
            return "accepted_customer"
    if qc_fixed and lifecycle in ("resolved", "addressed"):
        return "tp"
    if lifecycle in ("not-an-issue", "prelabel-fp"):
        return "fp"
    if change_status is None:
        return "no_baseline"
    if change_status == "no_object":
        return "unmatched"
    acted = change_status in ("changed", "deleted", "added")
    if lifecycle == "resolved":
        return "tp" if acted else "resolved_unchanged"
    if lifecycle == "addressed":
        return "fixed_pending_qc" if acted else "rubber_stamp_suspect"
    return "changed_unmarked" if acted else "pending"


def summarize(outcomes: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Per-source verdict counts and precision (tp / (tp + fp)); None when there is no evidence."""
    by_source: dict[str, Counter] = defaultdict(Counter)
    qc_fixed_count = 0
    for o in outcomes:
        by_source[o["source"]][o["verdict"]] += 1
        by_source["all"][o["verdict"]] += 1
        if o.get("qc_fixed"):
            qc_fixed_count += 1
    out: dict[str, Any] = {}
    for src, c in sorted(by_source.items()):
        tp, fp = c.get("tp", 0), c.get("fp", 0)
        out[src] = {
            "counts": dict(c),
            "precision": round(tp / (tp + fp), 4) if (tp + fp) else None,
            "decided": tp + fp,
            "rubber_stamp_suspects": c.get("rubber_stamp_suspect", 0),
            "qc_fixed_count": qc_fixed_count if src == "all" else sum(
                1 for o in outcomes if o["source"] == src and o.get("qc_fixed")
            ),
        }
    return out


def pick_baseline(snapshots: Mapping[str, Mapping[str, Any]], issue_created: str) -> str | None:
    """Latest snapshot captured at or before the issue was filed (ISO-8601 strings compare)."""
    best, best_at = None, ""
    for stage, snap in snapshots.items():
        at = str(snap.get("captured_at") or "")
        if at and at <= issue_created and at >= best_at:
            best, best_at = stage, at
    return best


def _index_rows_by_track_frame(
    rows: Sequence[Mapping[str, Any]],
    reference_idx: Mapping[tuple[str, int], Mapping[str, Any]] | None = None,
    *,
    max_dist_m: float = OBJECT_RADIUS_M,
) -> dict[tuple[str, int], dict[str, Any]]:
    raw: dict[tuple[str, int], dict[str, Any]] = {}
    for r in rows or []:
        tid = str(r.get("id"))
        lbl = str(r.get("label") or "unknown")
        base_attrs = dict(r.get("attributes") or {})
        for s in r.get("shapes") or []:
            if s.get("outside"):
                continue
            pts = s.get("points") or []
            if len(pts) >= 9:
                sh_attrs = {**base_attrs, **dict(s.get("attributes") or {})}
                raw[(tid, int(s["frame"]))] = {
                    "track_id": r.get("id"),
                    "label": lbl,
                    "points": [float(v) for v in pts[:9]],
                    "occluded": bool(s.get("occluded", False)),
                    "attributes": sh_attrs,
                }
    if not reference_idx or not raw:
        return raw

    ref_by_frame: dict[int, list[tuple[str, int]]] = defaultdict(list)
    for rk in reference_idx:
        ref_by_frame[rk[1]].append(rk)
    raw_by_frame: dict[int, list[tuple[str, int]]] = defaultdict(list)
    for k in raw:
        raw_by_frame[k[1]].append(k)

    aligned: dict[tuple[str, int], dict[str, Any]] = {}
    direct_gate_m = max(float(max_dist_m) * 4.0, 8.0)

    for f_num, raw_keys in raw_by_frame.items():
        ref_keys = ref_by_frame.get(f_num)
        if not ref_keys:
            for k in raw_keys:
                aligned[k] = raw[k]
            continue

        used_ref: set[tuple[str, int]] = set()
        used_raw: set[tuple[str, int]] = set()

        # 1. Same canonical key when spatially plausible
        for k in raw_keys:
            if k in reference_idx and k not in used_ref:
                if math.dist(reference_idx[k]["points"][:3], raw[k]["points"][:3]) <= direct_gate_m:
                    aligned[k] = raw[k]
                    used_ref.add(k)
                    used_raw.add(k)

        # 2. Same underlying DB track_id across chained stages (e.g. S2 -> S3 after S1 -> S2 redraw)
        for k in raw_keys:
            if k in used_raw:
                continue
            raw_tid_str = str(raw[k].get("track_id"))
            for ref_k in ref_keys:
                if ref_k in used_ref:
                    continue
                if (
                    str(reference_idx[ref_k].get("track_id")) == raw_tid_str
                    and math.dist(reference_idx[ref_k]["points"][:3], raw[k]["points"][:3]) <= direct_gate_m
                ):
                    entry = dict(raw[k])
                    if ref_k[0] != raw_tid_str:
                        entry["relinked_from_track_id"] = ref_k[0]
                    aligned[ref_k] = entry
                    used_ref.add(ref_k)
                    used_raw.add(k)
                    break

        # 3. 3D Hungarian centroid fallback within max_dist_m (default 2.0 m) for deleted & redrawn tracks
        un_ref = [rk for rk in ref_keys if rk not in used_ref]
        un_raw = [k for k in raw_keys if k not in used_raw]
        if un_ref and un_raw:
            big_cost = 1e6
            cost = np.full((len(un_ref), len(un_raw)), big_cost, dtype=float)
            for i, ref_k in enumerate(un_ref):
                p_ref = reference_idx[ref_k]["points"]
                for j, raw_k in enumerate(un_raw):
                    p_raw = raw[raw_k]["points"]
                    d = math.dist(p_ref[:3], p_raw[:3])
                    if d <= max_dist_m:
                        cost[i, j] = d
            r_ind, c_ind = linear_sum_assignment(cost)
            for i, j in zip(r_ind.tolist(), c_ind.tolist()):
                if cost[i, j] <= max_dist_m:
                    ref_k = un_ref[i]
                    raw_k = un_raw[j]
                    entry = dict(raw[raw_k])
                    if str(entry.get("track_id")) != ref_k[0]:
                        entry["relinked_from_track_id"] = ref_k[0]
                    aligned[ref_k] = entry
                    used_ref.add(ref_k)
                    used_raw.add(raw_k)

        # 4. Remaining unmatched boxes are genuinely newly added tracks/shapes
        for k in raw_keys:
            if k not in used_raw:
                out_key = k if k not in aligned else (f"{k[0]}_new", k[1])
                aligned[out_key] = raw[k]

    return aligned


def _compute_stage_pair_deltas(
    src_idx: Mapping[tuple[str, int], Mapping[str, Any]],
    tgt_idx: Mapping[tuple[str, int], Mapping[str, Any]],
    *,
    include_semantic_changes: bool = False,
) -> dict[str, Any]:
    deltas_l: list[float] = []
    deltas_w: list[float] = []
    deltas_h: list[float] = []
    deltas_center: list[float] = []
    deltas_yaw: list[float] = []

    for key, tgt_box in tgt_idx.items():
        src_box = src_idx.get(key)
        if not src_box:
            continue
        p1 = src_box["points"]
        p2 = tgt_box["points"]
        dc = math.dist(p1[:3], p2[:3])
        dl = p2[6] - p1[6]
        dw = p2[7] - p1[7]
        dh = p2[8] - p1[8]
        dyaw = math.degrees(math.atan2(math.sin(p2[5] - p1[5]), math.cos(p2[5] - p1[5])))
        geom_changed = dc > 0.02 or abs(dl) > 0.01 or abs(dw) > 0.01 or abs(dh) > 0.01 or abs(dyaw) > 0.5
        sem_changed = include_semantic_changes and (
            src_box.get("label") != tgt_box.get("label")
            or src_box.get("occluded") != tgt_box.get("occluded")
            or src_box.get("attributes") != tgt_box.get("attributes")
        )
        if geom_changed or sem_changed:
            deltas_center.append(dc)
            deltas_l.append(dl)
            deltas_w.append(dw)
            deltas_h.append(dh)
            deltas_yaw.append(dyaw)

    n_mod = len(deltas_center)
    return {
        "modified_boxes": n_mod,
        "added_boxes": len(set(tgt_idx) - set(src_idx)),
        "deleted_boxes": len(set(src_idx) - set(tgt_idx)),
        "mean_dL_m": round(sum(deltas_l) / n_mod, 4) if n_mod else 0.0,
        "mean_dW_m": round(sum(deltas_w) / n_mod, 4) if n_mod else 0.0,
        "mean_dH_m": round(sum(deltas_h) / n_mod, 4) if n_mod else 0.0,
        "mean_center_shift_m": round(sum(deltas_center) / n_mod, 4) if n_mod else 0.0,
        "mean_abs_yaw_deg": round(sum(abs(y) for y in deltas_yaw) / n_mod, 2) if n_mod else 0.0,
    }


def compute_four_pillars(
    snaps: Mapping[str, Mapping[str, Any]],
    live_rows: Sequence[Mapping[str, Any]],
    outcomes: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Computes the 4-Pillar S0 -> S1 -> S2 (-> S3) Telemetry & Lineage metrics:
    1. reviewer_drift (S1 -> S2/S3 QA bias & stability) + s2_to_s3 (L1-escape summary when S2 & S3 exist)
    2. annotator_tax (S0 -> S1 vs S1 -> S2/S3 ROI & utility score)
    3. object_lineage (multi-stage pose history per track, relinked across redraws via 3D Hungarian)
    4. prelabel_training_pairs ((S0, S1, S2, S3, residual_9dof) tuples)
    """
    s0_rows = snaps.get("S0", {}).get("rows") or []
    s1_latest_present = "S1_LATEST" in snaps and snaps["S1_LATEST"].get("rows") is not None
    s1_present = "S1" in snaps and snaps["S1"].get("rows") is not None
    s1_rows = (
        snaps["S1_LATEST"]["rows"]
        if s1_latest_present
        else (snaps["S1"]["rows"] if s1_present else None)
    )
    has_s2 = "S2" in snaps and snaps["S2"].get("rows") is not None
    has_s3 = "S3" in snaps and snaps["S3"].get("rows") is not None
    s2_rows = snaps["S2"]["rows"] if has_s2 else (live_rows or [])
    s3_rows = snaps["S3"]["rows"] if has_s3 else None

    s0_idx = _index_rows_by_track_frame(s0_rows)
    s1_idx = (
        _index_rows_by_track_frame(s1_rows, reference_idx=s0_idx if s0_idx else None)
        if s1_rows is not None
        else s0_idx
    )
    s2_idx = _index_rows_by_track_frame(s2_rows, reference_idx=s1_idx if s1_idx else None)
    s3_idx = (
        _index_rows_by_track_frame(
            s3_rows,
            reference_idx=s2_idx if s2_idx else (s1_idx if s1_idx else None),
        )
        if s3_rows is not None
        else None
    )
    final_qa_idx = s3_idx if s3_idx is not None else s2_idx

    # 1. Reviewer Drift (S1 -> final QA stage) & L1-to-L2 Escape Summary (S2 -> S3)
    qa_stats = _compute_stage_pair_deltas(s1_idx, final_qa_idx, include_semantic_changes=False)
    n_qa_mod = qa_stats["modified_boxes"]
    mean_dl = qa_stats["mean_dL_m"]
    mean_dw = qa_stats["mean_dW_m"]
    mean_dh = qa_stats["mean_dH_m"]
    mean_dc = qa_stats["mean_center_shift_m"]
    mean_dyaw = qa_stats["mean_abs_yaw_deg"]

    reviewer_drift = {
        "qa_modified_boxes": n_qa_mod,
        "mean_dL_m": mean_dl,
        "mean_dW_m": mean_dw,
        "mean_dH_m": mean_dh,
        "mean_center_shift_m": mean_dc,
        "mean_abs_yaw_deg": mean_dyaw,
        "drift_warning": bool(
            n_qa_mod >= 3 and (abs(mean_dl) > 0.08 or abs(mean_dw) > 0.08 or abs(mean_dh) > 0.08)
        ),
        "qa_user": (
            snaps.get("S3", {}).get("user")
            if has_s3
            else snaps.get("S2", {}).get("user")
        ),
    }

    s2_to_s3: dict[str, Any] | None = None
    if has_s2 and has_s3 and s3_idx is not None:
        esc = _compute_stage_pair_deltas(s2_idx, s3_idx, include_semantic_changes=True)
        escape_count = esc["modified_boxes"] + esc["added_boxes"] + esc["deleted_boxes"]
        s2_denom = max(1, len(s2_idx) + esc["added_boxes"])
        s2_to_s3 = {
            "stage_pair": "S2->S3",
            "l2_modified_boxes": esc["modified_boxes"],
            "l2_added_boxes": esc["added_boxes"],
            "l2_deleted_boxes": esc["deleted_boxes"],
            "l1_escape_count": escape_count,
            "l1_escape_rate": round(escape_count / s2_denom, 4) if (s2_idx or s3_idx) else 0.0,
            "mean_dL_m": esc["mean_dL_m"],
            "mean_dW_m": esc["mean_dW_m"],
            "mean_dH_m": esc["mean_dH_m"],
            "mean_center_shift_m": esc["mean_center_shift_m"],
            "mean_abs_yaw_deg": esc["mean_abs_yaw_deg"],
            "l1_user": snaps.get("S2", {}).get("user"),
            "l2_user": snaps.get("S3", {}).get("user"),
        }

    # 2. Annotator Tax (S0 -> S1 vs S1 -> S2/S3)
    total_s0 = max(1, len(s0_idx))
    total_s1 = max(1, len(s1_idx))
    ann_modified = 0
    for key, s1_box in s1_idx.items():
        s0_box = s0_idx.get(key)
        if not s0_box:
            ann_modified += 1
            continue
        p0, p1 = s0_box["points"], s1_box["points"]
        if (
            math.dist(p0[:3], p1[:3]) > 0.02
            or abs(p1[6] - p0[6]) > 0.01
            or abs(p1[7] - p0[7]) > 0.01
            or abs(p1[8] - p0[8]) > 0.01
            or abs(math.atan2(math.sin(p1[5] - p0[5]), math.cos(p1[5] - p0[5]))) > 0.01
            or s0_box.get("label") != s1_box.get("label")
            or s0_box.get("occluded") != s1_box.get("occluded")
            or s0_box.get("attributes") != s1_box.get("attributes")
        ):
            ann_modified += 1

    qc_fixed_issues = sum(1 for o in outcomes if o.get("qc_fixed"))
    rubber_stamps = sum(1 for o in outcomes if o.get("verdict") == "rubber_stamp_suspect")
    total_issues = max(1, len(outcomes))
    qa_override_rate = round(min(1.0, (n_qa_mod + qc_fixed_issues) / total_s1), 4) if (s1_rows or qc_fixed_issues) else 0.0
    rubber_rate = round(rubber_stamps / total_issues, 4) if outcomes else 0.0
    utility_score = round(max(0.0, 1.0 - qa_override_rate) * (1.0 - rubber_rate), 4)

    annotator_tax = {
        "annotator_user": snaps.get("S1", {}).get("user"),
        "annotator_touch_rate": round(ann_modified / total_s0, 4) if s0_rows else 0.0,
        "qa_override_rate": qa_override_rate,
        "qa_rework_rate": qa_override_rate,
        "qc_fixed_issues_count": qc_fixed_issues,
        "rubber_stamp_suspects": rubber_stamps,
        "annotator_utility_score": utility_score,
        "over_edit_warning": bool(qa_override_rate > 0.25 or rubber_stamps > 0),
        "retrain_recommended": bool(qa_override_rate > 0.25 or rubber_stamps > 0),
    }

    # 3. Multi-Stage Object Lineage & 4. Pre-Labeler Residual Training Pairs
    all_keys = sorted(
        set(s0_idx) | set(s1_idx) | set(s2_idx) | (set(s3_idx) if s3_idx is not None else set())
    )
    lineage: list[dict[str, Any]] = []
    training_pairs: list[dict[str, Any]] = []

    for key in all_keys[:250]:
        tid_str, f_num = key
        b0 = s0_idx.get(key)
        b1 = s1_idx.get(key)
        b2 = s2_idx.get(key)
        b3 = s3_idx.get(key) if s3_idx is not None else None
        p0 = b0["points"] if b0 else None
        p1 = b1["points"] if b1 else None
        p2 = b2["points"] if b2 else None
        p3 = b3["points"] if b3 else None
        p_final = p3 if p3 is not None else p2
        lbl = (b3 or b2 or b1 or b0 or {}).get("label", "unknown")

        if p0 and p_final:
            residual = [round(p_final[i] - p0[i], 4) for i in range(9)]
            residual[5] = round(
                math.atan2(math.sin(p_final[5] - p0[5]), math.cos(p_final[5] - p0[5])), 4
            )
            changed_s0_final = any(abs(v) > 0.01 for v in residual)
            if changed_s0_final:
                pair_entry: dict[str, Any] = {
                    "track_id": tid_str,
                    "frame": f_num,
                    "label_class": lbl,
                    "s0_9dof": [round(v, 4) for v in p0],
                    "s1_9dof": [round(v, 4) for v in p1] if p1 else None,
                    "s2_9dof": [round(v, 4) for v in p2] if p2 else None,
                    "residual_9dof": residual,
                }
                if s3_idx is not None:
                    pair_entry["s3_9dof"] = [round(v, 4) for v in p3] if p3 else None
                training_pairs.append(pair_entry)

        lin_entry: dict[str, Any] = {
            "track_id": tid_str,
            "frame": f_num,
            "label_class": lbl,
            "s0_9dof": [round(v, 3) for v in p0] if p0 else None,
            "s1_9dof": [round(v, 3) for v in p1] if p1 else None,
            "s2_9dof": [round(v, 3) for v in p2] if p2 else None,
        }
        if s3_idx is not None:
            lin_entry["s3_9dof"] = [round(v, 3) for v in p3] if p3 else None
        lineage.append(lin_entry)

    used_live_fallback = bool(
        s0_rows and (s1_present or s1_latest_present) and live_rows and not has_s2 and not has_s3
    )
    three_way = compute_three_way_diff_matrix(
        s0_idx,
        s1_idx,
        final_qa_idx,
        s0_present=bool(s0_rows),
        s1_present=bool(s1_present or s1_latest_present),
        s2_present=bool(has_s2 or has_s3),
    )
    if used_live_fallback and three_way.get("evaluable"):
        three_way["provisional_live"] = True

    return {
        "reviewer_drift": reviewer_drift,
        "s2_to_s3": s2_to_s3,
        "annotator_tax": annotator_tax,
        "object_lineage": lineage,
        "prelabel_training_pairs": training_pairs,
        "three_way_diff": three_way,
    }


def _classify_pair_axes(
    box_a: Mapping[str, Any] | None,
    box_b: Mapping[str, Any] | None,
) -> tuple[bool, list[str]]:
    if box_a is None and box_b is None:
        return False, []
    if box_a is None or box_b is None:
        return True, ["existence"]
    pa = box_a["points"]
    pb = box_b["points"]
    axes: list[str] = []
    if box_a.get("label") != box_b.get("label"):
        axes.append("label")
    if (
        bool(box_a.get("occluded", False)) != bool(box_b.get("occluded", False))
        or (box_a.get("attributes") or {}) != (box_b.get("attributes") or {})
    ):
        axes.append("attributes")
    if math.dist(pa[:3], pb[:3]) > 0.05:
        axes.append("center")
    dyaw = abs(math.degrees(math.atan2(math.sin(pb[5] - pa[5]), math.cos(pb[5] - pa[5]))))
    if dyaw > 3.0:
        axes.append("yaw")
    if abs(pb[6] - pa[6]) > 0.03 or abs(pb[7] - pa[7]) > 0.03 or abs(pb[8] - pa[8]) > 0.03:
        axes.append("size")
    return bool(axes), axes


def compute_three_way_diff_matrix(
    s0_idx: Mapping[tuple[str, int], Mapping[str, Any]],
    s1_idx: Mapping[tuple[str, int], Mapping[str, Any]],
    s2_idx: Mapping[tuple[str, int], Mapping[str, Any]],
    *,
    s0_present: bool = True,
    s1_present: bool = True,
    s2_present: bool = True,
) -> dict[str, Any]:
    """Classifies each (track_id, frame) across S0 -> S1 -> S2 without ground truth:
    - unchanged:           S0 == S1 == S2
    - good_work:           S0 != S1 and S1 == S2
    - missed_error:        S0 == S1 and S1 != S2  (annotator trusted/missed pre-label defect)
    - made_worse_reverted: S0 != S1 and S1 != S2 and S2 == S0 (annotator broke valid box; QC reverted)
    - disagreement:        S0 != S1 and S1 != S2 and S2 != S0 (candidate for ruling precedent)
    Also breaks down QC diffs by error axis and detects systematic misunderstanding vs scattered slips.
    """
    all_keys = sorted(set(s0_idx) | set(s1_idx) | set(s2_idx))
    counts = {
        "total_objects": len(all_keys),
        "unchanged": 0,
        "good_work": 0,
        "missed_error": 0,
        "made_worse_reverted": 0,
        "disagreement": 0,
    }
    axis_names = ("existence", "label", "center", "yaw", "size", "attributes")
    by_axis: dict[str, dict[str, int]] = {
        ax: {
            "good_work": 0,
            "missed_error": 0,
            "made_worse_reverted": 0,
            "disagreement": 0,
            "qc_diff_total": 0,
        }
        for ax in axis_names
    }
    disagreement_candidates: list[dict[str, Any]] = []

    signed_deltas: dict[str, list[float]] = {"size_dl": [], "size_dw": [], "size_dh": [], "yaw_deg": [], "center_dx": []}
    for key in all_keys:
        b0 = s0_idx.get(key)
        b1 = s1_idx.get(key)
        b2 = s2_idx.get(key)

        c01, ax01 = _classify_pair_axes(b0, b1)
        c12, ax12 = _classify_pair_axes(b1, b2)
        c02, _ax02 = _classify_pair_axes(b0, b2)

        if not c01 and not c12:
            bucket = "unchanged"
        elif c01 and not c12:
            bucket = "good_work"
        elif not c01 and c12:
            bucket = "missed_error"
        elif c01 and c12 and not c02:
            bucket = "made_worse_reverted"
        else:
            bucket = "disagreement"

        counts[bucket] += 1
        relevant_axes = sorted(set(ax12 if c12 else ax01))
        for ax in relevant_axes:
            if ax in by_axis:
                by_axis[ax][bucket] += 1
                if bucket in ("missed_error", "made_worse_reverted", "disagreement"):
                    by_axis[ax]["qc_diff_total"] += 1

        if bucket == "disagreement" and len(disagreement_candidates) < 50:
            lbl = (b2 or b1 or b0 or {}).get("label", "unknown")
            disagreement_candidates.append({
                "track_id": key[0],
                "frame": int(key[1]),
                "label": str(lbl),
                "axes": sorted(set(ax01) | set(ax12)),
            })

        if c12 and b1 is not None and b2 is not None:
            p1, p2 = b1["points"], b2["points"]
            if "size" in ax12:
                signed_deltas["size_dl"].append(p2[6] - p1[6])
                signed_deltas["size_dw"].append(p2[7] - p1[7])
                signed_deltas["size_dh"].append(p2[8] - p1[8])
            if "yaw" in ax12:
                signed_deltas["yaw_deg"].append(
                    math.degrees(math.atan2(math.sin(p2[5] - p1[5]), math.cos(p2[5] - p1[5])))
                )
            if "center" in ax12:
                signed_deltas["center_dx"].append(p2[0] - p1[0])

    total_n = max(1, len(all_keys))
    qc_diff_total = counts["missed_error"] + counts["made_worse_reverted"] + counts["disagreement"]

    def _pattern(vals: list[float], min_mag: float) -> dict[str, Any] | None:
        if len(vals) < 2:
            return None
        mean_v = sum(vals) / len(vals)
        mean_abs = sum(abs(v) for v in vals) / len(vals)
        ratio = abs(mean_v) / max(mean_abs, 1e-6)
        kind = "systematic_misunderstanding" if (ratio >= 0.70 and abs(mean_v) >= min_mag) else "scattered_slip"
        return {
            "count": len(vals),
            "mean": round(mean_v, 4),
            "mean_abs": round(mean_abs, 4),
            "directional_consistency": round(ratio, 3),
            "classification": kind,
        }

    patterns = {}
    for metric_key, min_mag in (
        ("size_dl", 0.04),
        ("size_dw", 0.04),
        ("size_dh", 0.04),
        ("yaw_deg", 5.0),
        ("center_dx", 0.08),
    ):
        res = _pattern(signed_deltas[metric_key], min_mag)
        if res is not None:
            patterns[metric_key] = res

    axis_summary = {}
    for ax, st in by_axis.items():
        if any(st.values()):
            axis_summary[ax] = {
                **st,
                "qc_diff_rate": round(st["qc_diff_total"] / total_n, 4) if all_keys else 0.0,
            }

    return {
        "evaluable": bool(s0_present and (s1_present or s2_present) and len(all_keys) > 0),
        "stages_present": {
            "S0": bool(s0_present),
            "S1": bool(s1_present),
            "S2": bool(s2_present),
        },
        "counts": counts,
        "qc_diff_total": qc_diff_total,
        "qc_diff_rate": round(qc_diff_total / total_n, 4) if all_keys else 0.0,
        "missed_error_rate": round(counts["missed_error"] / total_n, 4) if all_keys else 0.0,
        "by_axis": axis_summary,
        "directional_patterns": patterns,
        "disagreement_candidates": disagreement_candidates,
    }


def detect_single_issue_object_change(job: Any, issue: Any) -> dict[str, Any] | None:
    """Checks whether an edit-requiring defect has actual geometry/label/attribute/existence
    change relative to the latest baseline snapshot (`S1` if present in round >= 2, else `S0`).
    Returns `None` when no baseline snapshot exists or when the defect code does not require a box edit.
    """
    job_id = getattr(job, "id", None)
    if not isinstance(job_id, int) or isinstance(job_id, bool):
        return None
    try:
        from cvat_ext.issue_domain import (
            ISSUE_PREFIX_RE,
            decode_3d_binding,
            extract_ruling_from_comments,
            parse_params_tag,
        )
        from cvat_ext.job_roster import get_job_review_round
        from cvat_ext.snapshots import LATEST_SUBMISSION_STAGE, job_rows, read_snapshot

        rev_round, _ = get_job_review_round(job)
        snap = None
        base_stage = "S0"
        if rev_round > 1:
            snap = read_snapshot(job_id, LATEST_SUBMISSION_STAGE)
            if snap is not None:
                base_stage = LATEST_SUBMISSION_STAGE
            else:
                snap = read_snapshot(job_id, "S1")
                if snap is not None:
                    base_stage = "S1"
        if snap is None:
            snap = read_snapshot(job_id, "S0")
            base_stage = "S0"
        if not isinstance(snap, dict) or not isinstance(snap.get("rows"), list):
            return None

        comments_rel = getattr(issue, "comments", None)
        comments = list(comments_rel.all()) if hasattr(comments_rel, "all") else list(comments_rel or ())
        comments.sort(key=lambda c: getattr(c, "id", 0) or 0)
        first_msg = str(getattr(comments[0], "message", "") if comments else getattr(issue, "message", "") or "").strip()
        m = ISSUE_PREFIX_RE.match(first_msg)
        code = (m.group("code") if m else "").upper()
        params = parse_params_tag(first_msg)
        eff_code = (params.get("sub_code") or code).strip().upper()
        active_ruling = extract_ruling_from_comments(comments)

        edit_codes = {
            "E1", "E2", "E3", "E4", "E6",
            "EXI-MISS", "EXI-EXTRA", "EXI-DUP",
            "CLS-LABEL", "CLS-ATTR",
            "GEO-POS", "GEO-SIZE", "GEO-YAW", "GEO-HDG", "GEO-TILT", "GEO-GND", "GEO-FIT",
            "TRK-IDSW", "TRK-FRAG", "TRK-JUMP", "TRK-SIZE", "TRK-CLS",
        }
        if eff_code in ("CLS-UNK", "CLS-UNCL") and active_ruling is None:
            return None
        if eff_code not in edit_codes and active_ruling is None:
            return None

        base_rows = snap["rows"]
        live_rows = job_rows(job)
        raw_pos = getattr(issue, "position", None)
        pos_list = [float(v) for v in raw_pos] if isinstance(raw_pos, (list, tuple)) else []
        bound_tid, bound_sid = decode_3d_binding(pos_list)
        if bound_tid is None and str(params.get("tid") or "").isdigit():
            bound_tid = int(params["tid"])
        if bound_sid is None and str(params.get("sid") or "").isdigit():
            bound_sid = int(params["sid"])

        if eff_code == "EXI-MISS" and bound_tid is None and bound_sid is None:
            if len(pos_list) < 3:
                return None
            px, py, pz = pos_list[0], pos_list[1], pos_list[2]
            iss_frame = int(getattr(issue, "frame", 0) or 0)

            def _count_near(rows_list: list[dict[str, Any]]) -> int:
                cnt = 0
                for r in rows_list:
                    for sh in r.get("shapes") or ():
                        if bool(sh.get("outside")):
                            continue
                        pts = sh.get("points") or ()
                        if len(pts) >= 3 and int(sh.get("frame", -1)) == iss_frame:
                            if math.dist((px, py, pz), (float(pts[0]), float(pts[1]), float(pts[2]))) <= 2.5:
                                cnt += 1
                                break
                return cnt

            if _count_near(live_rows) <= _count_near(base_rows):
                return {"unchanged": True, "baseline_stage": base_stage, "code": eff_code}
            return {"unchanged": False, "baseline_stage": base_stage, "code": eff_code}

        def _find_obj(rows_seq: list[dict[str, Any]]) -> dict[str, Any] | None:
            if bound_tid is not None:
                tid_str = f"t{bound_tid}"
                for r in rows_seq:
                    rid = r.get("id")
                    if (
                        (r.get("kind") == "track" and str(rid) == str(bound_tid))
                        or rid == tid_str
                    ):
                        return r
            if bound_sid is not None:
                sid_str = f"s{bound_sid}"
                for r in rows_seq:
                    rid = r.get("id")
                    if (
                        (r.get("kind") == "shape" and str(rid) == str(bound_sid))
                        or rid == sid_str
                    ):
                        return r
            return None

        if bound_tid is None and bound_sid is None:
            return None

        base_obj = _find_obj(base_rows)
        live_obj = _find_obj(live_rows)
        if base_obj is None:
            return None
        if live_obj is None:
            return {"unchanged": False, "baseline_stage": base_stage, "code": eff_code}

        if active_ruling and active_ruling.get("ruling_label"):
            expected_lbl = str(active_ruling["ruling_label"]).strip().lower()
            if str(live_obj.get("label") or "").strip().lower() != expected_lbl:
                return {
                    "unchanged": True,
                    "baseline_stage": base_stage,
                    "code": eff_code,
                    "expected_label": active_ruling["ruling_label"],
                }
            return {"unchanged": False, "baseline_stage": base_stage, "code": eff_code}

        if (
            base_obj.get("label") != live_obj.get("label")
            or (base_obj.get("attributes") or {}) != (live_obj.get("attributes") or {})
            or len(base_obj.get("shapes") or ()) != len(live_obj.get("shapes") or ())
        ):
            return {"unchanged": False, "baseline_stage": base_stage, "code": eff_code}

        for sh0, sh1 in zip(base_obj.get("shapes") or (), live_obj.get("shapes") or ()):
            if (
                sh0.get("frame") != sh1.get("frame")
                or bool(sh0.get("outside")) != bool(sh1.get("outside"))
                or bool(sh0.get("occluded")) != bool(sh1.get("occluded"))
            ):
                return {"unchanged": False, "baseline_stage": base_stage, "code": eff_code}
            p0 = sh0.get("points") or ()
            p1 = sh1.get("points") or ()
            if len(p0) != len(p1):
                return {"unchanged": False, "baseline_stage": base_stage, "code": eff_code}
            for idx_p, (a, b) in enumerate(zip(p0, p1)):
                fa, fb = float(a), float(b)
                diff_v = abs(math.atan2(math.sin(fb - fa), math.cos(fb - fa))) if idx_p in (3, 4, 5) else abs(fa - fb)
                if diff_v > 1e-3:
                    return {"unchanged": False, "baseline_stage": base_stage, "code": eff_code}

        return {"unchanged": True, "baseline_stage": base_stage, "code": eff_code}
    except Exception:
        return None
