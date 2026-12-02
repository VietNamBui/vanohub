# SPDX-License-Identifier: MIT
# pyright: reportMissingImports=false, reportMissingModuleSource=false

from __future__ import annotations

import math
import time
from typing import Any

import numpy as np

from cvat_ext.core_3d.checker_9dof import Checker9DOF
from cvat_ext.core_3d.cuboid9 import Cuboid9
from cvat_ext.core_3d.track import EgoFrame, EgoPoses, KeyShape, Track
from cvat_ext.issue_outcomes import _index_rows_by_track_frame, compute_three_way_diff_matrix
from cvat_ext.precedents import match_precedents


def _box(cx: float, cy: float, cz: float, l: float, w: float, h: float, yaw: float = 0.0, *, roll: float = 0.0, pitch: float = 0.0) -> Cuboid9:
    return Cuboid9.from_cvat([cx, cy, cz, roll, pitch, yaw, l, w, h])


def _make_ego_poses(n_frames: int = 4) -> EgoPoses:
    frames = {}
    for f in range(n_frames):
        pose = np.eye(4, dtype=float)
        pose[0, 3] = float(f) * 0.5
        frames[f] = EgoFrame(pose=pose, timestamp=float(f) * 0.1)
    return EgoPoses(frames)


def _sample_ground_and_box_points(cuboids: list[tuple[float, float, float, float, float, float]], rng: np.random.Generator) -> np.ndarray:
    """Generates clean synthetic LiDAR ground plane points + surface/interior points on cuboids."""
    gx = rng.uniform(-35.0, 35.0, size=1800)
    gy = rng.uniform(-25.0, 25.0, size=1800)
    gz = rng.normal(0.0, 0.015, size=1800)
    chunks = [np.column_stack([gx, gy, gz])]
    for cx, cy, cz, l, w, h in cuboids:
        px = cx + rng.uniform(-l * 0.42, l * 0.42, size=90)
        py = cy + rng.uniform(-w * 0.42, w * 0.42, size=90)
        pz = cz + rng.uniform(-h * 0.40, h * 0.45, size=90)
        chunks.append(np.column_stack([px, py, pz]))
    return np.vstack(chunks).astype(np.float32)


def run_synthetic_detection_benchmark(seed: int = 42) -> dict[str, Any]:
    """Benchmarks Checker9DOF detection recall on 5 injected defect modes + false flags on clean tracks."""
    rng = np.random.default_rng(seed)
    ego = _make_ego_poses(4)
    checker = Checker9DOF(require_ego_for_kinematics=True)

    # Clean control scene: 2 valid moving/parked Car tracks across frames 0..3 with well-supported LiDAR points
    p_clouds: dict[int, np.ndarray] = {}
    clean_tracks: list[Track] = [
        Track(
            track_id=101,
            label="Car",
            shapes=[
                KeyShape(
                    frame=f,
                    cuboid=_box(12.0 + 0.5 * f, 3.0, 0.75, 4.5, 1.85, 1.50),
                )
                for f in range(4)
            ],
        ),
        Track(
            track_id=102,
            label="Car",
            shapes=[
                KeyShape(
                    frame=f,
                    cuboid=_box(20.0 + 0.4 * f, -4.0, 0.75, 4.4, 1.80, 1.50),
                )
                for f in range(4)
            ],
        ),
    ]
    for f in range(4):
        p_clouds[f] = _sample_ground_and_box_points(
            [
                (12.0 + 0.5 * f, 3.0, 0.75, 4.5, 1.85, 1.50),
                (20.0 + 0.4 * f, -4.0, 0.75, 4.4, 1.80, 1.50),
            ],
            rng,
        )

    t0 = time.perf_counter()
    clean_findings = checker.check_sequence(clean_tracks, ego=ego, point_clouds=p_clouds)
    clean_errors = [
        fn for fn in clean_findings if str(getattr(fn, "severity", "")).lower() in ("error", "critical", "major")
    ]
    flagged_clean_tracks = {int(fn.track_id) for fn in clean_errors if getattr(fn, "track_id", None) is not None}

    # Test 5 injected defect scenarios
    scenarios: list[tuple[str, Track, dict[int, np.ndarray]]] = []

    # 1. shifted_center (sudden lateral/longitudinal jump on frame 2 without motion continuity)
    sc_shifted = Track(
        track_id=201,
        label="Car",
        shapes=[
            KeyShape(frame=0, cuboid=_box(12.0, 3.0, 0.75, 4.5, 1.85, 1.50)),
            KeyShape(frame=1, cuboid=_box(12.5, 3.0, 0.75, 4.5, 1.85, 1.50)),
            KeyShape(frame=2, cuboid=_box(18.5, 8.5, 0.75, 4.5, 1.85, 1.50)),
            KeyShape(frame=3, cuboid=_box(13.5, 3.0, 0.75, 4.5, 1.85, 1.50)),
        ],
    )
    scenarios.append(("shifted_center", sc_shifted, p_clouds))

    # 2. flipped_heading_180 (yaw flipped pi radians on frame 2)
    sc_yaw = Track(
        track_id=202,
        label="Car",
        shapes=[
            KeyShape(frame=0, cuboid=_box(12.0, 3.0, 0.75, 4.5, 1.85, 1.50)),
            KeyShape(frame=1, cuboid=_box(12.5, 3.0, 0.75, 4.5, 1.85, 1.50)),
            KeyShape(frame=2, cuboid=_box(13.0, 3.0, 0.75, 4.5, 1.85, 1.50, yaw=math.pi)),
            KeyShape(frame=3, cuboid=_box(13.5, 3.0, 0.75, 4.5, 1.85, 1.50)),
        ],
    )
    scenarios.append(("flipped_heading_180", sc_yaw, p_clouds))

    # 3. wrong_size (giant 18m length Car violating Car class prior + dimension stability)
    sc_size = Track(
        track_id=203,
        label="Car",
        shapes=[
            KeyShape(frame=0, cuboid=_box(12.0, 3.0, 0.75, 4.5, 1.85, 1.50)),
            KeyShape(frame=1, cuboid=_box(12.5, 3.0, 0.75, 18.0, 4.20, 4.10)),
            KeyShape(frame=2, cuboid=_box(13.0, 3.0, 0.75, 18.0, 4.20, 4.10)),
            KeyShape(frame=3, cuboid=_box(13.5, 3.0, 0.75, 4.5, 1.85, 1.50)),
        ],
    )
    scenarios.append(("wrong_size", sc_size, p_clouds))

    # 4. floating_above_ground (box floating 1.8m off ground plane)
    sc_float = Track(
        track_id=204,
        label="Car",
        shapes=[
            KeyShape(frame=f, cuboid=_box(12.0 + 0.5 * f, 3.0, 2.6, 4.5, 1.85, 1.50))
            for f in range(4)
        ],
    )
    scenarios.append(("floating_above_ground", sc_float, p_clouds))

    # 5. clipped_points (tiny short box clipping dense exterior points / oversized residual)
    sc_clip = Track(
        track_id=205,
        label="Car",
        shapes=[
            KeyShape(frame=f, cuboid=_box(12.0 + 0.5 * f, 3.0, -0.5, 1.1, 0.7, 0.9))
            for f in range(4)
        ],
    )
    scenarios.append(("clipped_points", sc_clip, p_clouds))

    per_type: dict[str, dict[str, Any]] = {}
    caught = 0
    for mode_name, trk, clouds in scenarios:
        res = checker.check_sequence([trk], ego=ego, point_clouds=clouds)
        hits = [
            str(fn.rule_id)
            for fn in res
            if int(getattr(fn, "track_id", -1) or -1) == int(trk.track_id)
        ]
        detected = len(hits) > 0
        if detected:
            caught += 1
        per_type[mode_name] = {
            "detected": detected,
            "rule_hits": sorted(set(hits)),
            "hit_count": len(hits),
        }

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return {
        "injected_total": len(scenarios),
        "injected_caught": caught,
        "detection_recall_pct": round((caught / len(scenarios)) * 100.0, 1),
        "clean_tracks_total": len(clean_tracks),
        "clean_tracks_false_flagged": len(flagged_clean_tracks),
        "false_flag_rate_pct": round((len(flagged_clean_tracks) / max(1, len(clean_tracks))) * 100.0, 1),
        "per_injected_type": per_type,
        "runtime_ms": elapsed_ms,
    }


def run_synthetic_precedent_benchmark() -> dict[str, Any]:
    """Benchmarks top-1 and top-3 precedent matching accuracy across representative queries."""
    library = [
        {
            "id": 1,
            "code": "PREC-0001",
            "defect_code": "GEO-SIZE",
            "object_label": "Truck",
            "situation_tags": ["occluded", "trailer", "edge_of_range"],
            "decision": "Include articulated trailer extent using visible rear corners when occluded",
            "guideline_rule": "Section 4.2: Articulate truck boxes include attached trailer.",
            "citation_count": 7,
            "is_active": True,
        },
        {
            "id": 2,
            "code": "PREC-0002",
            "defect_code": "EXI-MISS",
            "object_label": "Pedestrian",
            "situation_tags": ["sparse_points", "edge_of_range"],
            "decision": "Skip isolated <4pt cluster beyond 60m without camera confirmation",
            "guideline_rule": "Section 2.1: Minimum 4 LiDAR points for distant Pedestrian.",
            "citation_count": 5,
            "is_active": True,
        },
        {
            "id": 3,
            "code": "PREC-0003",
            "defect_code": "GEO-HDG",
            "object_label": "Car",
            "situation_tags": ["flipped_heading", "occluded"],
            "decision": "Use lane flow direction when front bumper is occluded in parked row",
            "guideline_rule": "Section 3.4: +X axis follows travel/lane direction.",
            "citation_count": 4,
            "is_active": True,
        },
        {
            "id": 4,
            "code": "PREC-0004",
            "defect_code": "GEO-GND",
            "object_label": "Car",
            "situation_tags": ["ground_clip", "curb"],
            "decision": "Snap bottom face to wheel-contact height, keep curb separate",
            "guideline_rule": "Section 3.1: Avoid sinking box z-min into ground plane.",
            "citation_count": 3,
            "is_active": True,
        },
        {
            "id": 5,
            "code": "PREC-0005",
            "defect_code": "CLS-LABEL",
            "object_label": "Cyclist",
            "situation_tags": ["truncated", "occluded"],
            "decision": "Classify rider + bicycle as Cyclist, empty parked bike as Bicycle",
            "guideline_rule": "Section 1.3: Mounted rider is Cyclist.",
            "citation_count": 6,
            "is_active": True,
        },
    ]

    queries = [
        {"defect_code": "GEO-SIZE", "label": "Truck", "tags": ["occluded", "trailer"], "q": "semi trailer extent", "expected": "PREC-0001"},
        {"defect_code": "EXI-MISS", "label": "Pedestrian", "tags": ["sparse_points", "edge_of_range"], "q": "weak return distant person", "expected": "PREC-0002"},
        {"defect_code": "GEO-HDG", "label": "Car", "tags": ["flipped_heading"], "q": "parked car 180 heading backward", "expected": "PREC-0003"},
        {"defect_code": "GEO-GND", "label": "Car", "tags": ["ground_clip"], "q": "box sunk into ground z-min", "expected": "PREC-0004"},
        {"defect_code": "CLS-LABEL", "label": "Cyclist", "tags": ["occluded"], "q": "rider on bicycle truncated", "expected": "PREC-0005"},
        {"defect_code": "E3", "label": "Truck", "tags": ["trailer"], "q": "articulated truck box length", "expected": "PREC-0001"},
    ]

    top1 = 0
    top3 = 0
    details = []
    for item in queries:
        hits = match_precedents(
            defect_code=item["defect_code"],
            label=item["label"],
            situation_tags=item["tags"],
            query=item["q"],
            limit=3,
            candidates=library,
        )
        codes = [h["code"] for h in hits]
        in_top1 = bool(codes and codes[0] == item["expected"])
        in_top3 = item["expected"] in codes
        if in_top1:
            top1 += 1
        if in_top3:
            top3 += 1
        details.append({"expected": item["expected"], "returned": codes, "top1": in_top1, "top3": in_top3})

    n = max(1, len(queries))
    return {
        "queries_total": len(queries),
        "top1_hits": top1,
        "top3_hits": top3,
        "top1_hit_rate_pct": round((top1 / n) * 100.0, 1),
        "top3_hit_rate_pct": round((top3 / n) * 100.0, 1),
        "details": details,
    }


def run_synthetic_three_way_benchmark() -> dict[str, Any]:
    """Simulates S0 -> S1 -> S2 rows exercising all 5 matrix classifications and bias detection."""
    def _row(tid: int, frame: int, *, cx=10.0, cy=2.0, cz=0.8, l=4.5, w=1.8, h=1.5, yaw=0.0, label="Car"):
        return {
            "id": tid,
            "label": label,
            "attributes": {},
            "shapes": [
                {
                    "frame": frame,
                    "outside": False,
                    "occluded": False,
                    "attributes": {},
                    "points": [cx, cy, cz, 0.0, 0.0, yaw, l, w, h],
                }
            ],
        }

    # 6 tracks simulating each row + systematic length bias:
    # 1: unchanged (S0 == S1 == S2)
    # 2: good_work (S0 wrong l=3.5 -> S1 fixed l=4.5 -> S2 kept l=4.5)
    # 3: missed_error (S0 wrong yaw=pi -> S1 untouched yaw=pi -> S2 QC fixed yaw=0)
    # 4: made_worse_reverted (S0 right l=4.5 -> S1 shrunk l=3.9 -> S2 QC reverted to l=4.5)
    # 5: disagreement (S0 l=3.5 -> S1 l=4.0 -> S2 l=5.2, systematically +0.6..+1.2)
    # 6: systematic missed size error (S0 l=3.8 -> S1 untouched l=3.8 -> S2 l=4.6)
    s0_rows = [
        _row(1, 0, l=4.5),
        _row(2, 0, cx=15.0, l=3.5),
        _row(3, 0, cx=20.0, yaw=math.pi),
        _row(4, 0, cx=25.0, l=4.5),
        _row(5, 0, cx=30.0, l=3.5, label="Truck"),
        _row(6, 0, cx=35.0, l=3.8, label="Truck"),
    ]
    s1_rows = [
        _row(1, 0, l=4.5),
        _row(2, 0, cx=15.0, l=4.5),
        _row(3, 0, cx=20.0, yaw=math.pi),
        _row(4, 0, cx=25.0, l=3.9),
        _row(5, 0, cx=30.0, l=4.0, label="Truck"),
        _row(6, 0, cx=35.0, l=3.8, label="Truck"),
    ]
    s2_rows = [
        _row(1, 0, l=4.5),
        _row(2, 0, cx=15.0, l=4.5),
        _row(3, 0, cx=20.0, yaw=0.0),
        _row(4, 0, cx=25.0, l=4.5),
        _row(5, 0, cx=30.0, l=5.2, label="Truck"),
        _row(6, 0, cx=35.0, l=4.6, label="Truck"),
    ]
    s0_idx = _index_rows_by_track_frame(s0_rows)
    s1_idx = _index_rows_by_track_frame(s1_rows, reference_idx=s0_idx)
    s2_idx = _index_rows_by_track_frame(s2_rows, reference_idx=s1_idx)
    return compute_three_way_diff_matrix(s0_idx, s1_idx, s2_idx, s0_present=True, s1_present=True, s2_present=True)


def run_all_synthetic_benchmarks() -> dict[str, Any]:
    return {
        "detection": run_synthetic_detection_benchmark(),
        "precedent_matching": run_synthetic_precedent_benchmark(),
        "three_way_diff": run_synthetic_three_way_benchmark(),
    }
