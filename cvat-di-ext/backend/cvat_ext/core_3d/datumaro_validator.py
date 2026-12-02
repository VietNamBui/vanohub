"""
datumaro_validator.py - Datumaro 3D Export Schema Validator & S/K/Z/H/O/D Matrix Exporter.

Implements:
1. Datumaro 3D pipeline validators FMT-SCHEMA, FMT-FRAME, FMT-ROT and TRK-CLS.
2. S/K/Z/H/O/D Track x Frame color-coded .xlsx exporter (zero external
   dependencies via standard OOXML zipfile).
"""

from __future__ import annotations

import json
import math
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple, Union
from xml.sax.saxutils import escape as xml_escape

import numpy as np

from .checker_9dof import Finding9DOF, FindingComponent, FindingRoute
from .cuboid9 import Cuboid9
from .error_taxonomy import (
    DEFAULT_LEGEND_CODES,
    DEFAULT_LEGEND_COLORS,
    FINDING_TO_MATRIX_SYMBOL,
    MATRIX_CODE_ORDER,
    TaxonomyError,
    coerce_float64,
)
from .rotation import euler_xyz_to_matrix, geodesic_distance, matrix_to_euler_xyz
from .track import EgoPoses, KeyShape, Track, TrackFrame


def validate_datumaro_3d_export(
    raw_export: Union[str, Path, Mapping[str, Any]],
    *,
    point_clouds: Optional[Mapping[int, np.ndarray]] = None,
) -> Tuple[List[Track], List[Finding9DOF]]:
    """
    Validates a Datumaro 3D dataset export and detects pipeline/annotator taxonomy errors:
    - ``FMT-SCHEMA`` (critical, pipeline): unreadable JSON, missing categories/items, invalid cuboid_3d fields.
    - ``FMT-ROT``    (critical, pipeline): degree-vs-radian export or SO(3) Euler XYZ round-trip mismatch.
    - ``FMT-FRAME``  (critical, pipeline): coordinate-frame mismatch (0 enclosed points across close-range sample).
    - ``TRK-CLS``    (major, annotator)  : label changes within a single ``track_id`` across frames.
    """
    findings: List[Finding9DOF] = []

    if isinstance(raw_export, (str, Path)):
        p = Path(raw_export)
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception as exc:
            return [], [
                Finding9DOF(
                    finding_id="fmt_schema_json_parse",
                    track_id=None,
                    component=FindingComponent.SCHEMA,
                    rule_id="G04",
                    finding_type="EXPORT_UNREADABLE",
                    severity="BLOCKER",
                    frames=(0, 0),
                    message=f"Datumaro 3D export unreadable ({type(exc).__name__}: {exc}).",
                    measurements={},
                    thresholds={},
                    route=FindingRoute.REVIEWER,
                )
            ]
    elif isinstance(raw_export, Mapping):
        data = raw_export
    else:
        return [], [
            Finding9DOF(
                finding_id="fmt_schema_type",
                track_id=None,
                component=FindingComponent.SCHEMA,
                rule_id="G04",
                finding_type="EXPORT_UNREADABLE",
                severity="BLOCKER",
                frames=(0, 0),
                message=f"Datumaro 3D export expected JSON object, got {type(raw_export).__name__}.",
                measurements={},
                thresholds={},
                route=FindingRoute.REVIEWER,
            )
        ]

    items = data.get("items")
    categories = data.get("categories")
    if not isinstance(items, list) or not isinstance(categories, Mapping):
        return [], [
            Finding9DOF(
                finding_id="fmt_schema_top_keys",
                track_id=None,
                component=FindingComponent.SCHEMA,
                rule_id="G04",
                finding_type="EXPORT_UNREADABLE",
                severity="BLOCKER",
                frames=(0, 0),
                message="Datumaro 3D export missing required top-level 'items' list or 'categories' mapping.",
                measurements={"keys": list(data.keys())},
                thresholds={},
                route=FindingRoute.REVIEWER,
            )
        ]

    label_entries = ((categories.get("label") or {}).get("labels")) or []
    label_map: Dict[int, str] = {
        idx: str(entry.get("name", f"CLASS_{idx}")) for idx, entry in enumerate(label_entries) if isinstance(entry, Mapping)
    }

    shapes_by_tid: Dict[Union[int, str], List[KeyShape]] = {}
    labels_by_tid: Dict[Union[int, str], Dict[str, List[int]]] = {}
    rot_anomaly_detected = False
    rot_anomaly_detail: Dict[str, Any] = {}

    for item_idx, item in enumerate(items):
        if not isinstance(item, Mapping):
            continue
        frame_idx = int(item.get("attr", {}).get("frame", item_idx) if isinstance(item.get("attr"), Mapping) else item_idx)
        for ann_idx, ann in enumerate(item.get("annotations") or []):
            if not isinstance(ann, Mapping) or str(ann.get("type", "")).lower() != "cuboid_3d":
                continue
            pos = ann.get("position")
            scl = ann.get("scale")
            rot = ann.get("rotation")
            if (
                not isinstance(pos, (list, tuple)) or len(pos) != 3
                or not isinstance(scl, (list, tuple)) or len(scl) != 3
                or not isinstance(rot, (list, tuple)) or len(rot) != 3
            ):
                findings.append(
                    Finding9DOF(
                        finding_id=f"fmt_schema_item_{frame_idx}_{ann_idx}",
                        track_id=None,
                        component=FindingComponent.SCHEMA,
                        rule_id="G04",
                        finding_type="EXPORT_UNREADABLE",
                        severity="BLOCKER",
                        frames=(frame_idx, frame_idx),
                        message=f"cuboid_3d annotation on frame {frame_idx} missing 3-element position/scale/rotation.",
                        measurements={"frame": frame_idx},
                        thresholds={},
                        route=FindingRoute.REVIEWER,
                    )
                )
                continue

            try:
                pos_f = [coerce_float64(v, "position") for v in pos]
                scl_f = [coerce_float64(v, "scale") for v in scl]
                rot_f = [coerce_float64(v, "rotation") for v in rot]
            except TaxonomyError as exc:
                findings.append(
                    Finding9DOF(
                        finding_id=f"fmt_schema_nan_{frame_idx}_{ann_idx}",
                        track_id=None,
                        component=FindingComponent.SCHEMA,
                        rule_id="G04",
                        finding_type="EXPORT_UNREADABLE",
                        severity="BLOCKER",
                        frames=(frame_idx, frame_idx),
                        message=f"cuboid_3d non-finite value on frame {frame_idx}: {exc}",
                        measurements={"frame": frame_idx},
                        thresholds={},
                        route=FindingRoute.REVIEWER,
                    )
                )
                continue

            if any(d <= 0.0 for d in scl_f):
                findings.append(
                    Finding9DOF(
                        finding_id=f"fmt_schema_scale_{frame_idx}_{ann_idx}",
                        track_id=None,
                        component=FindingComponent.SCHEMA,
                        rule_id="G04",
                        finding_type="EXPORT_UNREADABLE",
                        severity="BLOCKER",
                        frames=(frame_idx, frame_idx),
                        message=f"cuboid_3d on frame {frame_idx} has non-positive scale {scl_f}.",
                        measurements={"scale": scl_f},
                        thresholds={},
                        route=FindingRoute.REVIEWER,
                    )
                )
                continue

            # FMT-ROT: Detect degrees exported instead of radians (|angle| > 2*pi + 0.05) or broken SO(3) round-trip
            max_abs_rot = max(abs(r) for r in rot_f)
            R_mat = euler_xyz_to_matrix(rot_f[0], rot_f[1], rot_f[2])
            rt_euler = matrix_to_euler_xyz(R_mat)
            R_rt = euler_xyz_to_matrix(rt_euler[0], rt_euler[1], rt_euler[2])
            rt_err = geodesic_distance(R_mat, R_rt)
            if max_abs_rot > (2.0 * math.pi + 0.05) or rt_err > 1e-4:
                rot_anomaly_detected = True
                rot_anomaly_detail = {
                    "frame": frame_idx,
                    "rotation": rot_f,
                    "max_abs_rotation": round(max_abs_rot, 4),
                    "roundtrip_geodesic_err_rad": round(float(rt_err), 7),
                }

            attrs = dict(ann.get("attributes") or {})
            raw_tid = attrs.get("track_id") if attrs.get("track_id") is not None else ann.get("id")
            tid: int | str = raw_tid if raw_tid is not None else f"untracked_{frame_idx}_{ann_idx}"
            lbl_id = ann.get("label")
            lbl_name = label_map.get(int(lbl_id), str(lbl_id)) if isinstance(lbl_id, int) else str(lbl_id or "UNKNOWN")

            labels_by_tid.setdefault(tid, {}).setdefault(lbl_name, []).append(frame_idx)
            cuboid = Cuboid9.from_cvat([*pos_f, *rot_f, *scl_f])
            shapes_by_tid.setdefault(tid, []).append(
                KeyShape(
                    frame=frame_idx,
                    cuboid=cuboid,
                    outside=bool(attrs.get("outside", False)),
                    occluded=bool(attrs.get("occluded", False)),
                    attributes=attrs,
                )
            )

    if rot_anomaly_detected:
        f_rot = int(rot_anomaly_detail.get("frame", 0))
        findings.append(
            Finding9DOF(
                finding_id=f"fmt_rot_convention_{f_rot}",
                track_id=None,
                component=FindingComponent.ORIENTATION,
                rule_id="G04",
                finding_type="ROTATION_CONVENTION_MISMATCH",
                severity="BLOCKER",
                frames=(f_rot, f_rot),
                message=(
                    f"Rotation convention/unit mismatch detected on frame {f_rot}: "
                    f"rotation={rot_anomaly_detail.get('rotation')} (expected radians in Three.js XYZ)."
                ),
                measurements=rot_anomaly_detail,
                thresholds={"max_abs_rad": round(2.0 * math.pi, 4)},
                route=FindingRoute.REVIEWER,
            )
        )

    # TRK-CLS: Detect multiple labels within one track_id
    tracks: List[Track] = []
    for tid, shapes in shapes_by_tid.items():
        shapes_sorted = sorted(shapes, key=lambda s: s.frame)
        lbl_frames = labels_by_tid.get(tid, {})
        primary_label = max(lbl_frames.items(), key=lambda kv: len(kv[1]))[0] if lbl_frames else "VEHICLE"
        if len(lbl_frames) > 1:
            findings.append(
                Finding9DOF(
                    finding_id=f"trk_cls_{tid}",
                    track_id=tid,
                    component=FindingComponent.TAXONOMY,
                    rule_id="G01",
                    finding_type="TRACK_CLASS_CHANGE",
                    severity="BLOCKER",
                    frames=(shapes_sorted[0].frame, shapes_sorted[-1].frame),
                    message=(
                        f"Track {tid} changes class label mid-track across frames: "
                        f"{ {k: len(v) for k, v in lbl_frames.items()} }."
                    ),
                    measurements={"labels_frame_counts": {k: len(v) for k, v in lbl_frames.items()}},
                    thresholds={"max_labels_per_track": 1},
                    route=FindingRoute.REVIEWER,
                    intervals=((shapes_sorted[0].frame, shapes_sorted[-1].frame),),
                )
            )
        tracks.append(Track(track_id=tid, label=primary_label.upper(), shapes=shapes_sorted))

    # FMT-FRAME: Sanity check that close-range cuboids (< 35m) actually contain points in sampled frames
    if point_clouds and tracks:
        boxes_checked = 0
        boxes_with_points = 0
        sampled_frames: List[int] = []
        for f, pts in sorted(point_clouds.items())[:5]:
            pts_arr = np.asarray(pts, dtype=np.float64)
            if pts_arr.ndim != 2 or pts_arr.shape[1] < 3 or len(pts_arr) == 0:
                continue
            xyz = pts_arr[:, :3]
            sampled_frames.append(int(f))
            for trk in tracks:
                ks = trk.shape_at(int(f))
                if ks is None or ks.outside:
                    continue
                r = float(math.hypot(ks.cuboid.center[0], ks.cuboid.center[1]))
                if r <= 35.0:
                    boxes_checked += 1
                    local_q = (xyz - np.asarray(ks.cuboid.center, dtype=np.float64)) @ np.asarray(ks.cuboid.rotation, dtype=np.float64)
                    half_d = 0.5 * np.asarray(ks.cuboid.dims, dtype=np.float64)
                    inside_mask = np.all(np.abs(local_q) <= half_d, axis=1)
                    if int(np.count_nonzero(inside_mask)) > 0:
                        boxes_with_points += 1

        if boxes_checked >= 3 and boxes_with_points == 0:
            f0 = sampled_frames[0] if sampled_frames else 0
            f1 = sampled_frames[-1] if sampled_frames else 0
            findings.append(
                Finding9DOF(
                    finding_id="fmt_frame_mismatch",
                    track_id=None,
                    component=FindingComponent.POSITION,
                    rule_id="G04",
                    finding_type="COORDINATE_FRAME_MISMATCH",
                    severity="BLOCKER",
                    frames=(f0, f1),
                    message=(
                        f"Coordinate frame mismatch: 0 of {boxes_checked} close-range cuboids (<=35m) "
                        f"contain any LiDAR points across sampled frames {sampled_frames}."
                    ),
                    measurements={"boxes_checked": boxes_checked, "boxes_with_points": 0, "sampled_frames": sampled_frames},
                    thresholds={"min_non_empty_boxes_in_sample": 1},
                    route=FindingRoute.REVIEWER,
                )
            )

    return tracks, findings


# ==============================================================================
# S / K / Z / H / O / D Track x Frame Matrix Builder & Zero-Dependency .xlsx Writer
# ==============================================================================

def build_skzhod_matrix(
    tracks: Sequence[Track],
    findings: Sequence[Finding9DOF],
    *,
    ego: Optional[EgoPoses] = None,
    frame_ids: Optional[Sequence[int]] = None,
    max_range_m: Optional[float] = 80.0,
) -> Dict[str, Any]:
    """
    Constructs the Track x Frame ``S | K | Z | H | O | D`` matrix:
    - ``S`` = Scale không đồng bộ (``DIMENSION_JITTER``)
    - ``K`` = Kích thước ngoài ngưỡng (``CLASS_SIZE_ANOMALY``, ``INVALID_DIMENSIONS``, ``QD010_AXIS_SWAP``)
    - ``Z`` = Z ngoài ngưỡng (``GROUND_PENETRATION``, ``FLOATING_OBJECT``)
    - ``H`` = Đổi hướng đột ngột (``ANGULAR_JERK_9DOF``, ``YAW_INVERSION_180``)
    - ``O`` = Chồng lấn (``DUPLICATE_CUBOID``, ``SOLID_BODY_COLLISION``)
    - ``D`` = Quá xa (``OUT_OF_BOUNDS_SPATIAL`` or radial distance > ``max_range_m``)
    """
    range_cap = coerce_float64(max_range_m, "max_range_m") if max_range_m is not None else None

    mat_by_tid: Dict[Union[int, str], Dict[int, TrackFrame]] = {}
    keyframes_by_tid: Dict[Union[int, str], Set[int]] = {}
    all_frames_set: Set[int] = set(int(f) for f in (frame_ids or []))

    for t in tracks:
        mat = t.materialise(ego=ego, use_ego=True)
        mat_by_tid[t.track_id] = mat
        keyframes_by_tid[t.track_id] = {ks.frame for ks in t.shapes if not ks.outside}
        for f, st in mat.items():
            if st.visible:
                all_frames_set.add(int(f))

    frames_sorted = sorted(all_frames_set)
    # cell_codes[track_id][frame] -> set of symbols in MATRIX_CODE_ORDER
    cell_codes: Dict[Union[int, str], Dict[int, Set[str]]] = {
        t.track_id: {f: set() for f in frames_sorted if f in mat_by_tid[t.track_id] and mat_by_tid[t.track_id][f].visible}
        for t in tracks
    }
    proposals_by_tid: Dict[Union[int, str], List[str]] = {t.track_id: [] for t in tracks}

    # 1. Direct radial range check for `D` (Quá xa)
    if range_cap is not None:
        for t in tracks:
            for f, codes_set in cell_codes[t.track_id].items():
                c = mat_by_tid[t.track_id][f].cuboid.center
                if float(math.hypot(float(c[0]), float(c[1]))) > range_cap:
                    codes_set.add("D")

    # 2. Populate symbols from Checker9DOF findings
    for fin in findings:
        sym = FINDING_TO_MATRIX_SYMBOL.get(fin.finding_type)
        if sym is None:
            continue
        target_tids: List[Union[int, str]] = []
        if fin.related_track_ids:
            target_tids.extend(fin.related_track_ids)
        elif fin.track_id is not None:
            target_tids.append(fin.track_id)

        spans = fin.intervals if fin.intervals else ((int(fin.frames[0]), int(fin.frames[1])),)
        for tid in target_tids:
            if tid not in cell_codes:
                continue
            if fin.proposal and fin.proposal.get("action"):
                act = str(fin.proposal["action"])
                if act not in proposals_by_tid[tid]:
                    proposals_by_tid[tid].append(act)
            for s0, s1 in spans:
                for f in range(int(s0), int(s1) + 1):
                    if f in cell_codes[tid]:
                        cell_codes[tid][f].add(sym)

    rows: List[Dict[str, Any]] = []
    green_cells = 0
    yellow_cells = 0
    orange_cells = 0
    yellow_tracks = 0
    orange_tracks = 0

    for t in tracks:
        tid = t.track_id
        kf_set = keyframes_by_tid[tid]
        row_cells: Dict[int, Dict[str, Any]] = {}
        max_codes_in_track = 0

        for f in frames_sorted:
            if f not in cell_codes[tid]:
                row_cells[f] = {"present": False, "text": "", "color": "blank", "codes": [], "is_keyframe": False}
                continue
            ordered = [c for c in MATRIX_CODE_ORDER if c in cell_codes[tid][f]]
            n_codes = len(ordered)
            max_codes_in_track = max(max_codes_in_track, n_codes)
            is_kf = f in kf_set
            if n_codes == 0:
                color = "green"
                green_cells += 1
                text = ""
            elif n_codes == 1:
                color = "yellow"
                yellow_cells += 1
                text = f"{ordered[0]}*" if is_kf else ordered[0]
            else:
                color = "orange"
                orange_cells += 1
                joined = ",".join(ordered)
                text = f"{joined}*" if is_kf else joined

            row_cells[f] = {
                "present": True,
                "text": text,
                "color": color,
                "codes": ordered,
                "is_keyframe": is_kf,
            }

        if max_codes_in_track >= 2:
            orange_tracks += 1
        elif max_codes_in_track == 1:
            yellow_tracks += 1

        rows.append({
            "track_id": tid,
            "label": t.label,
            "cells": row_cells,
            "proposals": proposals_by_tid[tid],
        })

    total_tracks = len(tracks)
    return {
        "frames": frames_sorted,
        "rows": rows,
        "summary": {
            "total_tracks": total_tracks,
            "total_frames": len(frames_sorted),
            "green_cells": green_cells,
            "yellow_cells": yellow_cells,
            "orange_cells": orange_cells,
            "yellow_tracks": yellow_tracks,
            "orange_tracks": orange_tracks,
            "yellow_track_ratio": round(yellow_tracks / max(1, total_tracks), 4),
            "orange_track_ratio": round(orange_tracks / max(1, total_tracks), 4),
        },
    }


def _col_letter(col_idx_1based: int) -> str:
    res = ""
    n = col_idx_1based
    while n > 0:
        n, rem = divmod(n - 1, 26)
        res = chr(65 + rem) + res
    return res


def export_skzhod_xlsx(
    matrix_report: Mapping[str, Any],
    output_path: Union[str, Path],
    *,
    legend_codes: str = DEFAULT_LEGEND_CODES,
    legend_colors: str = DEFAULT_LEGEND_COLORS,
) -> Path:
    """
    Writes a formatted Excel ``.xlsx`` workbook with the Vietnamese legend rows and
    exact cell fills:
    - Light Green (``#D9EAD3``): track present, 0 issues
    - Yellow      (``#FFF2CC``): 1 issue code
    - Orange      (``#F9CB9C``): >= 2 issue codes
    - Blank                    : track absent on frame

    Uses standard OOXML via Python's built-in ``zipfile`` module (zero external dependencies).
    """
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    frames: List[int] = list(matrix_report.get("frames") or [])
    rows: List[Mapping[str, Any]] = list(matrix_report.get("rows") or [])

    # Style index map in xl/styles.xml:
    # 0 = default blank, 1 = header/legend bold, 2 = green (#D9EAD3), 3 = yellow (#FFF2CC), 4 = orange (#F9CB9C)
    color_to_style = {"blank": 0, "header": 1, "green": 2, "yellow": 3, "orange": 4}

    shared_strings: List[str] = []
    str_to_idx: Dict[str, int] = {}

    def _s_idx(text: str) -> int:
        if text not in str_to_idx:
            str_to_idx[text] = len(shared_strings)
            shared_strings.append(text)
        return str_to_idx[text]

    def _str_cell(ref: str, text: str, style_id: int) -> str:
        if text == "":
            return f'<c r="{ref}" s="{style_id}"/>'
        sid = _s_idx(text)
        return f'<c r="{ref}" t="s" s="{style_id}"><v>{sid}</v></c>'

    xml_rows: List[str] = []
    # Row 1 & Row 2: Legend rows matching the team's exact template
    xml_rows.append(f'<row r="1">{_str_cell("A1", legend_codes, 1)}</row>')
    xml_rows.append(f'<row r="2">{_str_cell("A2", legend_colors, 1)}</row>')

    # Row 4: Table Header
    header_cells = [
        _str_cell("A4", "Track ID", 1),
        _str_cell("B4", "Class", 1),
    ]
    for f_i, frm in enumerate(frames):
        col = _col_letter(3 + f_i)
        header_cells.append(_str_cell(f"{col}4", f"F{frm:03d}", 1))
    prop_col = _col_letter(3 + len(frames))
    header_cells.append(_str_cell(f"{prop_col}4", "Autofix Proposals", 1))
    xml_rows.append(f'<row r="4">{"".join(header_cells)}</row>')

    # Row 5+: Track rows
    for r_offset, trk_row in enumerate(rows):
        r_num = 5 + r_offset
        r_cells = [
            _str_cell(f"A{r_num}", f"#{trk_row['track_id']}", 0),
            _str_cell(f"B{r_num}", str(trk_row["label"]), 0),
        ]
        cells_map = trk_row.get("cells") or {}
        for f_i, frm in enumerate(frames):
            col = _col_letter(3 + f_i)
            c_info = cells_map.get(frm) or {"color": "blank", "text": ""}
            st_id = color_to_style.get(str(c_info.get("color", "blank")), 0)
            r_cells.append(_str_cell(f"{col}{r_num}", str(c_info.get("text", "")), st_id))

        props_txt = ", ".join(trk_row.get("proposals") or [])
        r_cells.append(_str_cell(f"{prop_col}{r_num}", props_txt, 0))
        xml_rows.append(f'<row r="{r_num}">{"".join(r_cells)}</row>')

    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<sheetViews><sheetView workbookViewId="0">'
        '<pane xSplit="2" ySplit="4" topLeftCell="C5" activePane="bottomRight" state="frozen"/>'
        '</sheetView></sheetViews>'
        f'<sheetData>{"".join(xml_rows)}</sheetData>'
        '</worksheet>'
    )

    sst_items = "".join(f"<si><t>{xml_escape(s)}</t></si>" for s in shared_strings)
    shared_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        f'count="{len(shared_strings)}" uniqueCount="{len(shared_strings)}">'
        f"{sst_items}</sst>"
    )

    styles_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<fonts count="2">'
        '<font><sz val="10"/><name val="Calibri"/></font>'
        '<font><b/><sz val="10"/><name val="Calibri"/></font>'
        '</fonts>'
        '<fills count="5">'
        '<fill><patternFill patternType="none"/></fill>'
        '<fill><patternFill patternType="gray125"/></fill>'
        '<fill><patternFill patternType="solid"><fgColor rgb="FFD9EAD3"/><bgColor indexed="64"/></patternFill></fill>'
        '<fill><patternFill patternType="solid"><fgColor rgb="FFFFF2CC"/><bgColor indexed="64"/></patternFill></fill>'
        '<fill><patternFill patternType="solid"><fgColor rgb="FFF9CB9C"/><bgColor indexed="64"/></patternFill></fill>'
        '</fills>'
        '<borders count="2">'
        '<border><left/><right/><top/><bottom/><diagonal/></border>'
        '<border>'
        '<left style="thin"><color rgb="FFD0D7DE"/></left>'
        '<right style="thin"><color rgb="FFD0D7DE"/></right>'
        '<top style="thin"><color rgb="FFD0D7DE"/></top>'
        '<bottom style="thin"><color rgb="FFD0D7DE"/></bottom>'
        '<diagonal/>'
        '</border>'
        '</borders>'
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
        '<cellXfs count="5">'
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="1" applyBorder="1"/>'
        '<xf numFmtId="0" fontId="1" fillId="0" borderId="1" applyFont="1" applyBorder="1"/>'
        '<xf numFmtId="0" fontId="0" fillId="2" borderId="1" applyFill="1" applyBorder="1"/>'
        '<xf numFmtId="0" fontId="1" fillId="3" borderId="1" applyFont="1" applyFill="1" applyBorder="1"/>'
        '<xf numFmtId="0" fontId="1" fillId="4" borderId="1" applyFont="1" applyFill="1" applyBorder="1"/>'
        '</cellXfs>'
        '</styleSheet>'
    )

    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets><sheet name="SKZHOD_Matrix" sheetId="1" r:id="rId1"/></sheets>'
        '</workbook>'
    )

    wb_rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
        '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" Target="sharedStrings.xml"/>'
        '</Relationships>'
    )

    root_rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        '</Relationships>'
    )

    content_types_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
        '<Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>'
        '</Types>'
    )

    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types_xml)
        zf.writestr("_rels/.rels", root_rels_xml)
        zf.writestr("xl/workbook.xml", workbook_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", wb_rels_xml)
        zf.writestr("xl/styles.xml", styles_xml)
        zf.writestr("xl/sharedStrings.xml", shared_xml)
        zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)

    return out
