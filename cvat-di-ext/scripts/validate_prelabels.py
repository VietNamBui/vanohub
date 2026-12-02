#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""
validate_prelabels.py - Standalone 3D Pre-labelling QA & Pre-QC Validator.

Pre-checks model pre-annotations before human annotation or QC review across
the 6 core 3D defect scenarios:
1. Size Inconsistencies:
   - Within-track scale jitter (TRK-SIZE / DIMENSION_JITTER)
   - Class size anomalies & bounds (GEO-SIZE / CLASS_SIZE_ANOMALY)
   - Malformed/non-positive cuboid dimensions (INVALID_DIMENSIONS)
2. Hard-to-See Cuboids & Existence Errors:
   - Low LiDAR point support & phantom boxes (EXI-EXTRA / CLOSE_RANGE_ZERO_SUPPORT)
   - Unlabeled foreground clusters & candidate missed objects (EXI-MISS)
3. Headings & Orientation:
   - QĐ-010 X-Forward vehicle convention: length >= width (GEO-HDG / QD010_AXIS_SWAP)
   - 180° Heading Inversion against world velocity vector (YAW_INVERSION_180)
   - Static L-shape yaw misalignment (STATIC_YAW_MISALIGNMENT)
4. Sudden Yaws & Angular Continuity:
   - Abrupt yaw jump across consecutive frames or keyframes (TRK-JUMP / ANGULAR_JERK_9DOF)
5. Overlapping Tracks:
   - Same-frame duplicate cuboids & spatial overlaps (EXI-DUP / DUPLICATE_CUBOID)
   - Physical vehicle bounding box penetration (SOLID_BODY_COLLISION)
6. Road Surface Clipping Above or Below LiDAR Rings:
   - Local road surface clearance from annular LiDAR rings (GEO-GND / GROUND_RING_FLOATING / GROUND_RING_PENETRATION)
   - Elevation Z boundary limits (GEO-GND / z_range)

Operates in two modes:
- Offline / Standalone: Evaluates a JSON prelabel file (no Django or database required).
- Live CVAT Job: Connects to a CVAT job, evaluates annotations, and optionally stages pre-QC issues.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import warnings
from pathlib import Path
from typing import Any, Mapping, Sequence

warnings.filterwarnings("ignore")
os.environ["PYTHONWARNINGS"] = "ignore"

import numpy as np

# Ensure backend is on sys.path
_REPO_ROOT = Path(__file__).resolve().parents[1]
_BACKEND_DIR = _REPO_ROOT / "backend"
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from cvat_ext.core_3d.cuboid9 import Cuboid9
from cvat_ext.core_3d.track import EgoPoses
from cvat_ext.ground_ring import track_ground_clearance
from cvat_ext.tier1_bridge import run_tier1


def validate_prelabels_offline(
    rows: Sequence[Mapping[str, Any]],
    *,
    ego_poses: Mapping[str, Any] | None = None,
    point_clouds: Mapping[int, np.ndarray] | None = None,
    coord_preset: str = "flu_kitti",
    scale_tolerance_pct: float = 10.0,
    max_yaw_jump_deg: float = 20.0,
    max_tilt_deg: float = 15.0,
    class_priors: Mapping[str, Any] | None = None,
    overlap_radius_ratio: float = 0.35,
) -> dict[str, Any]:
    """Validates 3D track annotations offline using the Tier-1 deterministic 9-DOF engine."""
    scale_ratio = scale_tolerance_pct / 100.0
    ego = EgoPoses.from_dict(ego_poses) if ego_poses else None

    if class_priors is None:
        cfg_file = _BACKEND_DIR / "cvat_ext" / "default_qc_config.json"
        if cfg_file.is_file():
            try:
                cfg = json.loads(cfg_file.read_text(encoding="utf-8"))
                class_priors = cfg.get("default_thresholds", {}).get("class_priors", {})
            except Exception:
                pass

    # Run Tier-1 9-DOF engine
    tier1_res = run_tier1(
        rows,
        ego=ego,
        scale_tolerance_ratio=scale_ratio,
        max_yaw_jump_deg=max_yaw_jump_deg,
        max_tilt_deg=max_tilt_deg,
        point_clouds=point_clouds,
        coord_preset=coord_preset,
    )

    violations: list[dict[str, Any]] = list(tier1_res.violations)

    # Check frame-level spatial overlaps (EXI-DUP)
    frame_cuboids: dict[int, list[tuple[Any, list[float]]]] = {}
    for r in rows:
        tid = r.get("id")
        for sh in r.get("shapes") or []:
            if bool(sh.get("outside")):
                continue
            pts = list(sh.get("points") or [])
            if len(pts) >= 9:
                f = int(sh.get("frame", 0))
                frame_cuboids.setdefault(f, []).append((tid, [float(x) for x in pts[:9]]))

    # Overlap detection
    for f, cuboids in frame_cuboids.items():
        n = len(cuboids)
        if n < 2:
            continue
        for i in range(n):
            tid1, p1 = cuboids[i]
            r1 = 0.5 * math.hypot(p1[6], p1[7])
            for j in range(i + 1, n):
                tid2, p2 = cuboids[j]
                r2 = 0.5 * math.hypot(p2[6], p2[7])
                dist_c = math.hypot(p1[0] - p2[0], p1[1] - p2[1])
                thresh = (r1 + r2) * overlap_radius_ratio
                if dist_c <= thresh:
                    violations.append(
                        {
                            "legacy_code": "EXI-DUP",
                            "severity": "major",
                            "track_id": tid1 if isinstance(tid1, int) else None,
                            "frame": f,
                            "frames": [f],
                            "message": (
                                f"Overlapping track #{tid1} and #{tid2} on frame {f} "
                                f"(center dist {dist_c:.2f}m <= threshold {thresh:.2f}m)"
                            ),
                            "sub_key": "dup",
                            "pose": p1,
                            "params": {
                                "overlap_with": f"#{tid2}",
                                "center_dist_m": f"{dist_c:.2f}m",
                            },
                            "proposal": None,
                            "finding_type": "DUPLICATE_CUBOID",
                            "source": "preqc_validator",
                        }
                    )

    # Class size bounds checks (GEO-SIZE)
    if class_priors:
        for r in rows:
            label_k = str(r.get("label") or "").strip().lower()
            priors = class_priors.get(label_k)
            if not priors:
                continue
            min_l, max_l = priors.get("length", (0.0, 100.0))
            min_w, max_w = priors.get("width", (0.0, 100.0))
            min_h, max_h = priors.get("height", (0.0, 100.0))
            tid = r.get("id")
            for sh in r.get("shapes") or []:
                if bool(sh.get("outside")):
                    continue
                pts = list(sh.get("points") or [])
                if len(pts) >= 9:
                    f = int(sh.get("frame", 0))
                    dx, dy, dz = pts[6], pts[7], pts[8]
                    l_box = max(dx, dy)
                    w_box = min(dx, dy)
                    reasons: list[str] = []
                    if l_box < min_l or l_box > max_l:
                        reasons.append(f"L={l_box:.2f}m not in [{min_l:.2f}..{max_l:.2f}]m")
                    if w_box < min_w or w_box > max_w:
                        reasons.append(f"W={w_box:.2f}m not in [{min_w:.2f}..{max_w:.2f}]m")
                    if dz < min_h or dz > max_h:
                        reasons.append(f"H={dz:.2f}m not in [{min_h:.2f}..{max_h:.2f}]m")
                    if reasons:
                        violations.append(
                            {
                                "legacy_code": "GEO-SIZE",
                                "severity": "major",
                                "track_id": tid if isinstance(tid, int) else None,
                                "frame": f,
                                "frames": [f],
                                "message": f"Box size out of bounds for {label_k}: {', '.join(reasons)}",
                                "sub_key": "size_bounds",
                                "pose": pts[:9],
                                "params": {"class": label_k, "violated": ", ".join(reasons)},
                                "proposal": None,
                                "finding_type": "CLASS_SIZE_ANOMALY",
                                "source": "preqc_validator",
                            }
                        )

    # Categorize by target defect groups + align with ErrorTaxonomy
    from cvat_ext.core_3d.error_taxonomy import (
        ErrorTaxonomy,
        FINDING_TO_MATRIX_SYMBOL,
        FINDING_TO_TAXONOMY_CODE,
    )

    taxonomy = ErrorTaxonomy.load()
    summary_by_code: dict[str, int] = {}
    by_taxonomy_code: dict[str, int] = {}
    by_category: dict[str, int] = {}
    by_matrix_symbol: dict[str, int] = {}
    by_owner: dict[str, int] = {}
    by_severity: dict[str, int] = {"critical": 0, "major": 0, "minor": 0}

    for v in violations:
        c = v.get("legacy_code") or v.get("code") or "UNKNOWN"
        summary_by_code[c] = summary_by_code.get(c, 0) + 1
        ft = str(v.get("finding_type") or "").strip().upper()
        tax_code = str(v.get("taxonomy_code") or FINDING_TO_TAXONOMY_CODE.get(ft) or "").strip()
        if not tax_code and str(c).upper() in taxonomy:
            tax_code = str(c).upper()
        spec = taxonomy[tax_code] if tax_code in taxonomy else None
        sev = str(v.get("severity") or (spec.default_severity if spec else "major")).lower()
        mat_sym = str(v.get("matrix_symbol") or FINDING_TO_MATRIX_SYMBOL.get(ft) or "").strip()
        if tax_code:
            v["taxonomy_code"] = tax_code
            by_taxonomy_code[tax_code] = by_taxonomy_code.get(tax_code, 0) + 1
        if spec is not None:
            v["taxonomy_category"] = spec.category
            v["taxonomy_owner"] = spec.owner
            by_category[spec.category] = by_category.get(spec.category, 0) + 1
            by_owner[spec.owner] = by_owner.get(spec.owner, 0) + 1
        if mat_sym:
            v["matrix_symbol"] = mat_sym
            by_matrix_symbol[mat_sym] = by_matrix_symbol.get(mat_sym, 0) + 1
        by_severity[sev if sev in by_severity else "major"] += 1

    preliminary_evaluation = {
        "runner": "builtin_script",
        "taxonomy_name": taxonomy.name,
        "taxonomy_version": taxonomy.version,
        "total_findings": len(violations),
        "gate_recommendation": "REWORK" if violations else "PASS",
        "by_taxonomy_code": by_taxonomy_code,
        "by_category": by_category,
        "by_matrix_symbol": by_matrix_symbol,
        "by_owner": by_owner,
        "by_severity": by_severity,
    }

    return {
        "status": "REWORK" if violations else "PASS",
        "total_tracks": len(rows),
        "total_violations": len(violations),
        "summary_by_code": summary_by_code,
        "taxonomy_summary": by_taxonomy_code,
        "preliminary_evaluation": preliminary_evaluation,
        "violations": violations,
        "skipped_tracks": tier1_res.skipped_tracks,
        "ground_ring": tier1_res.ground_ring,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--input", type=str, help="Path to input tracks JSON file")
    parser.add_argument("--job", type=int, help="CVAT Job ID to validate (requires Django environment)")
    parser.add_argument("--out", type=str, help="Optional output JSON path for findings")
    parser.add_argument("--stage-issues", action="store_true", help="Stage findings into CVAT pre-QC issues (Job mode only)")
    parser.add_argument(
        "--runner",
        type=str,
        default="demo",
        choices=["demo", "builtin_script", "custom_tool", "external_findings"],
        help="Pre-QC runner switch-case backend (Job mode only, default: demo)",
    )
    parser.add_argument("--tool-slug", type=str, default=None, help="Registered custom tool id/slug when --runner=custom_tool")
    parser.add_argument("--coord-preset", type=str, default="flu_kitti", choices=["flu_kitti", "wlu_nuscenes", "uncalibrated"])
    args = parser.parse_args()

    if not args.input and not args.job:
        parser.error("Must supply either --input <file.json> or --job <job_id>")

    if args.input:
        in_path = Path(args.input)
        if not in_path.is_file():
            print(f"Error: input file not found: {in_path}", file=sys.stderr)
            return 1
        data = json.loads(in_path.read_text(encoding="utf-8"))
        rows = data if isinstance(data, list) else data.get("tracks", data.get("rows", []))
        result = validate_prelabels_offline(rows, coord_preset=args.coord_preset)
        print(f"Pre-label Validation Status: {result['status']}")
        print(f"Total Tracks Checked: {result['total_tracks']}")
        print(f"Total Violations: {result['total_violations']}")
        print("Breakdown by Code:")
        for code, count in sorted(result["summary_by_code"].items()):
            print(f"  [{code}]: {count}")

        if args.out:
            out_p = Path(args.out)
            out_p.parent.mkdir(parents=True, exist_ok=True)
            out_p.write_text(json.dumps(result, indent=2), encoding="utf-8")
            print(f"Exported findings to: {out_p}")
        return 0

    if args.job:
        from cvat_ext.preqc import ingest_pre_labels_and_qc
        from django.contrib.auth import get_user_model
        User = get_user_model()
        user = User.objects.filter(is_superuser=True).first() or User.objects.first()
        res = ingest_pre_labels_and_qc(
            args.job,
            user,
            capture_s0=True,
            auto_file_issues=bool(args.stage_issues),
            runner=args.runner,
            tool_slug=args.tool_slug,
        )
        peval = res.get("preliminary_eval") or res.get("preliminary_evaluation") or {}
        print(f"CVAT Job {args.job} Pre-QC Ingest Result (runner={res.get('runner', args.runner)}):")
        print(f"  Gate Status: {res['gate_status']}")
        print(f"  S0 Captured: {res['s0_captured']}")
        print(f"  Violations Count: {res['violations_count']}")
        print(f"  Issues Staged: {res['created_issues_count']}")
        print(f"  Taxonomy Codes: {peval.get('by_taxonomy_code', {})}")
        return 0

    return 0


if __name__ == "__main__":
    sys.exit(main())
