"""
linter_7dof.py - Static Schema & 7-DoF Geometric Linter for 3D Annotations.

Autonomous driving 3D perception cuboids have 7 Degrees of Freedom (yaw-only):
  - Translation [cx, cy, cz] (3 DoF, geometric center in metres)
  - Dimensions  [dx, dy, dz] (3 DoF, length/width/height > 0 in metres)
  - Yaw Heading [rz]         (1 DoF, rotation around vertical +Z in radians)

Even when serialized in CVAT's 16-float storage array
``[cx, cy, cz, rx, ry, rz, dx, dy, dz, 0, ...]``, roll ``rx`` and pitch ``ry``
are NOT free robotics degrees of freedom and must remain zero (|rx|, |ry| <= 1e-4 rad).

Stage 1 CI/CD Gate (< 0.1ms per cuboid, CPU only, Zero VRAM):
- Validates 7-DoF [cx, cy, cz, dx, dy, dz, rz] & CVAT 16-float [cx, cy, cz, rx, ry, rz, dx, dy, dz, ...]
- Detects NaN, Inf, and floating-point corruption across all active and roll/pitch slots
- Flags any non-zero roll/pitch (|rx|, |ry| > 1e-4 rad) with previewable LEVEL_PITCH_ROLL proposal
- Asserts strictly positive dimensions: dx, dy, dz > 0
- Enforces QĐ-010 vehicle forward axis constraint (dx >= dy for VEHICLE/CAR/TRUCK/BUS)
- Validates taxonomy compliance against policy_rules.yaml (G01)
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from .checker_9dof import (
    VALID_TAXONOMY,
    Checker9DOF,
    Finding9DOF,
    FindingComponent,
    FindingRoute,
)
from .cuboid9 import MAX_7DOF_ROLL_PITCH_RAD
from .policy import PolicyRules


def _extract_dx_dy_rz(points: Sequence[float]) -> Optional[Tuple[float, float, float]]:
    if len(points) == 7:
        return float(points[3]), float(points[4]), float(points[6])
    if len(points) >= 9:
        return float(points[6]), float(points[7]), float(points[5])
    return None


def _wrap_pi(rad: float) -> float:
    return math.atan2(math.sin(rad), math.cos(rad))


def lint_box_points(
    points: Sequence[float],
    track_id: Any,
    frame: int,
    label: str,
    checker: Checker9DOF,
    *,
    max_roll_pitch_rad: Optional[float] = None,
) -> List[Finding9DOF]:
    """Lints a single cuboid in 7-DoF mode (yaw-only: rx=0, ry=0)."""
    tol_rp = checker.max_7dof_roll_pitch_rad if max_roll_pitch_rad is None else float(max_roll_pitch_rad)
    findings = checker.check_cuboid_schema(
        points,
        track_id=track_id,
        frame=frame,
        label=label,
        enforce_7dof=True,
        max_roll_pitch_rad=tol_rp,
    )
    if any(f.finding_type == "CORRUPTED_COORDINATES" for f in findings):
        return findings

    # QĐ-010 Vehicle forward axis invariant: dx >= dy (yaw-only 90 deg swap proposal)
    clean_label = str(label).upper().strip()
    is_vehicle = any(v in clean_label for v in ("VEHICLE", "CAR", "TRUCK", "BUS"))
    extracted = _extract_dx_dy_rz(points)
    if is_vehicle and extracted is not None:
        dx, dy, rz = extracted
        if dx < dy:
            rz_swapped = _wrap_pi(rz + math.pi / 2.0)
            findings.append(
                Finding9DOF(
                    finding_id=f"{track_id}_axis_swap_{frame}",
                    track_id=track_id,
                    component=FindingComponent.DIMENSION,
                    rule_id="G10",
                    finding_type="QD010_AXIS_SWAP",
                    severity="BLOCKER",
                    frames=(frame, frame),
                    message=(
                        f"Track {track_id} ({label}) on frame {frame} violates QĐ-010: "
                        f"dx ({dx:.2f}m) < dy ({dy:.2f}m). Local +X must be forward along body."
                    ),
                    measurements={"dx": dx, "dy": dy},
                    thresholds={},
                    route=FindingRoute.PROPOSAL,
                    proposal={
                        "action": "SWAP_LENGTH_WIDTH_AND_TURN_90",
                        "after_dims": [round(dy, 4), round(dx, 4)],
                        "after_euler_xyz": [0.0, 0.0, round(rz_swapped, 6)],
                    },
                )
            )
    return findings


def lint_cvat_data(
    data: Dict[str, Any],
    checker: Checker9DOF,
    *,
    max_roll_pitch_rad: Optional[float] = None,
) -> Tuple[List[Finding9DOF], Dict[str, Any]]:
    """Lints CVAT (shapes/tracks) or Datumaro 3D (items) annotation dictionary in 7-DoF mode."""
    findings: List[Finding9DOF] = []
    total_boxes = 0
    start_time = time.perf_counter()

    # 1. Shapes format (standalone frame annotations)
    shapes = data.get("shapes", [])
    for s in shapes:
        if s.get("type") in ("box3d", "cuboid", "points", "cuboid_3d"):
            pts = s.get("points", [])
            tid = s.get("id", s.get("track_id", "untracked"))
            frame = int(s.get("frame", 0))
            label = str(s.get("label", "VEHICLE"))
            box_findings = lint_box_points(
                pts, tid, frame, label, checker, max_roll_pitch_rad=max_roll_pitch_rad
            )
            findings.extend(box_findings)
            total_boxes += 1

    # 2. Tracks format (interpolated / keyframe tracks)
    tracks = data.get("tracks", [])
    for t in tracks:
        tid = t.get("id", "unknown")
        label = str(t.get("label", "VEHICLE"))
        for shape in t.get("shapes", []):
            if shape.get("type", "box3d") in ("box3d", "cuboid", "cuboid_3d") and not shape.get("outside", False):
                pts = shape.get("points", [])
                frame = int(shape.get("frame", 0))
                box_findings = lint_box_points(
                    pts, tid, frame, label, checker, max_roll_pitch_rad=max_roll_pitch_rad
                )
                findings.extend(box_findings)
                total_boxes += 1

    # 3. Datumaro 3D items format (position + rotation + scale)
    categories = (
        data.get("categories", {}).get("label", {}).get("labels", [])
        if isinstance(data.get("categories"), dict)
        else []
    )
    label_names = [str(c.get("name", "VEHICLE")) for c in categories if isinstance(c, dict)]
    for item_idx, item in enumerate(data.get("items", [])):
        if not isinstance(item, dict):
            continue
        frame = int(item.get("attr", {}).get("frame", item_idx)) if isinstance(item.get("attr"), dict) else item_idx
        for ann in item.get("annotations", []):
            if not isinstance(ann, dict) or ann.get("type") != "cuboid_3d":
                continue
            pos = list(ann.get("position", []))
            rot = list(ann.get("rotation", []))
            scl = list(ann.get("scale", []))
            pts = [*pos, *rot, *scl]
            lbl_id = ann.get("label_id")
            if isinstance(lbl_id, int) and 0 <= lbl_id < len(label_names):
                label = label_names[lbl_id]
            else:
                label = str(ann.get("label", "VEHICLE"))
            tid = ann.get("attributes", {}).get("track_id", ann.get("id", "untracked"))
            box_findings = lint_box_points(
                pts, tid, frame, label, checker, max_roll_pitch_rad=max_roll_pitch_rad
            )
            findings.extend(box_findings)
            total_boxes += 1

    elapsed_ms = (time.perf_counter() - start_time) * 1000.0
    ms_per_box = elapsed_ms / max(1, total_boxes)

    stats = {
        "dof_mode": "7-DoF (yaw-only)",
        "total_boxes": total_boxes,
        "total_findings": len(findings),
        "blockers": sum(1 for f in findings if f.severity == "BLOCKER"),
        "warnings": sum(1 for f in findings if f.severity == "WARNING"),
        "elapsed_ms": elapsed_ms,
        "ms_per_box": ms_per_box,
    }
    return findings, stats


def run_self_verification(checker: Checker9DOF) -> bool:
    """Verifies 7-DoF yaw-only linter engine with canonical synthetic fixtures."""
    # 1. Valid 16-float CVAT box with rx=0, ry=0
    valid_pts = [10.0, 0.0, 0.8, 0.0, 0.0, 0.35, 4.5, 2.0, 1.6, 0, 0, 0, 0, 0, 0, 0]
    f_valid = lint_box_points(valid_pts, "t1", 0, "CAR", checker)
    assert len(f_valid) == 0, f"Expected 0 findings on valid yaw-only box, got {len(f_valid)}"

    # 2. Valid 7-float canonical 7-DoF box [cx, cy, cz, dx, dy, dz, rz]
    valid_7dof = [10.0, 0.0, 0.8, 4.5, 2.0, 1.6, 0.35]
    f_valid7 = lint_box_points(valid_7dof, "t1_7", 0, "CAR", checker)
    assert len(f_valid7) == 0, f"Expected 0 findings on canonical 7-DoF box, got {len(f_valid7)}"

    # 3. Non-zero roll/pitch violates 7-DoF yaw-only rule and yields previewable LEVEL_PITCH_ROLL proposal
    tilted_pts = [10.0, 0.0, 0.8, 0.08, -0.05, 0.40, 4.5, 2.0, 1.6, 0, 0, 0, 0, 0, 0, 0]
    f_tilt = lint_box_points(tilted_pts, "t_tilt", 0, "CAR", checker)
    tilt_hits = [f for f in f_tilt if f.finding_type == "NON_ZERO_ROLL_PITCH_7DOF"]
    assert len(tilt_hits) == 1, f"Expected NON_ZERO_ROLL_PITCH_7DOF on tilted box, got {f_tilt}"
    assert tilt_hits[0].severity == "BLOCKER"
    assert tilt_hits[0].proposal is not None and tilt_hits[0].proposal.get("action") == "LEVEL_PITCH_ROLL"
    assert tilt_hits[0].proposal["after_euler_xyz"][:2] == [0.0, 0.0]

    # 4. Axis swap violation (QĐ-010: dx < dy)
    swap_pts = [10.0, 0.0, 0.8, 0.0, 0.0, 0.0, 2.0, 4.5, 1.6, 0, 0, 0, 0, 0, 0, 0]
    f_swap = lint_box_points(swap_pts, "t2", 0, "CAR", checker)
    assert any(f.finding_type == "QD010_AXIS_SWAP" for f in f_swap)

    # 5. NaN corruption (in center and in roll rx)
    nan_pts = [np.nan, 0.0, 0.8, 0.0, 0.0, 0.0, 4.5, 2.0, 1.6, 0, 0, 0, 0, 0, 0, 0]
    f_nan = lint_box_points(nan_pts, "t3", 0, "CAR", checker)
    assert any(f.finding_type == "CORRUPTED_COORDINATES" for f in f_nan)

    nan_rx_pts = [10.0, 0.0, 0.8, np.nan, 0.0, 0.0, 4.5, 2.0, 1.6, 0, 0, 0, 0, 0, 0, 0]
    f_nan_rx = lint_box_points(nan_rx_pts, "t3_rx", 0, "CAR", checker)
    assert any(f.finding_type == "CORRUPTED_COORDINATES" for f in f_nan_rx)

    # 6. Non-positive dimension
    neg_pts = [10.0, 0.0, 0.8, 0.0, 0.0, 0.0, -1.0, 2.0, 1.6, 0, 0, 0, 0, 0, 0, 0]
    f_neg = lint_box_points(neg_pts, "t4", 0, "CAR", checker)
    assert any(f.finding_type == "INVALID_DIMENSIONS" for f in f_neg)

    return True


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="P-004 Tier-1 7-DoF Schema & Geometric Linter (Yaw-Only Autonomous Driving)"
    )
    parser.add_argument("--config", type=str, default="configs/policy_rules.yaml", help="Path to policy_rules.yaml")
    parser.add_argument("--input", type=str, default=None, help="Path to CVAT / Datumaro 3D annotations JSON file")
    parser.add_argument("--output", type=str, default=None, help="Output path for defect report")
    parser.add_argument(
        "--max-roll-pitch-rad",
        type=float,
        default=MAX_7DOF_ROLL_PITCH_RAD,
        help="Max allowed |rx| and |ry| roll/pitch in radians for 7-DoF yaw-only boxes (default: 1e-4)",
    )
    parser.add_argument("--strict", action="store_true", help="Treat warnings as blockers")
    args = parser.parse_args(argv)

    policy_path = Path(args.config)
    policy = PolicyRules.load(policy_path) if policy_path.exists() else None
    checker = Checker9DOF(
        policy=policy,
        enforce_7dof_yaw_only=True,
        max_7dof_roll_pitch_rad=float(args.max_roll_pitch_rad),
    )

    print("==========================================================")
    print(" [Stage 1] 7-DoF Schema & Geometric Linter (Yaw-Only CPU)")
    print("==========================================================")

    if args.input is None:
        print("[INFO] No --input file specified. Running 7-DoF self-verification suite...")
        passed = run_self_verification(checker)
        if passed:
            print("[PASS] Self-verification passed: 7-DoF yaw-only & geometric invariants verified.")
            return 0
        print("[FAIL] Self-verification failed.")
        return 1

    input_path = Path(args.input)
    if not input_path.exists():
        print(f"[ERROR] Input file not found: {input_path}", file=sys.stderr)
        return 1

    with open(input_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    findings, stats = lint_cvat_data(
        data, checker, max_roll_pitch_rad=float(args.max_roll_pitch_rad)
    )

    print(f"DoF Constraint Mode   : {stats['dof_mode']} (|rx|, |ry| <= {args.max_roll_pitch_rad:g} rad)")
    print(f"Total Cuboids Checked : {stats['total_boxes']}")
    print(f"Execution Time        : {stats['elapsed_ms']:.2f} ms ({stats['ms_per_box']:.4f} ms/box)")
    print(
        f"Findings Found        : {stats['total_findings']} "
        f"(Blockers: {stats['blockers']}, Warnings: {stats['warnings']})"
    )

    if stats["blockers"] > 0:
        print("\n--- SAMPLE BLOCKERS ---")
        for finding in [x for x in findings if x.severity == "BLOCKER"][:5]:
            print(f" * [{finding.rule_id}] {finding.finding_type} on Track {finding.track_id} (Frame {finding.frames[0]}): {finding.message}")

    if args.output:
        out_path = Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        report = {
            "stats": stats,
            "findings": [f.to_dict() for f in findings],
        }
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2)
        print(f"\n[REPORT] Saved defect report to {out_path}")

    if stats["blockers"] > 0 or (args.strict and stats["warnings"] > 0):
        print("\n[RESULT] Linter FAILED (blocking errors detected).")
        return 1

    print("\n[RESULT] Linter PASSED.")
    return 0

