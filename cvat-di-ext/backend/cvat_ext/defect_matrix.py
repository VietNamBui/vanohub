# SPDX-License-Identifier: MIT
# pyright: reportMissingImports=false, reportMissingModuleSource=false, reportUnknownVariableType=false, reportUnknownMemberType=false, reportUnknownParameterType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false

from __future__ import annotations

import fcntl
import hashlib
import json
import math
import os
import re
import statistics
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np
from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ObjectDoesNotExist
from django.db import transaction

from cvat_ext import snapshots, tier1_bridge, tier1_calibration
from cvat_ext.coord_frame import (
    VALID_COORD_PRESETS,
    detect_vehicle_axis_mismatch_warning,
    resolve_coord_convention,
)
from cvat_ext.core_3d import continuity_checks
from cvat_ext.pcd_io import load_pcd_points as load_pcd_points  # noqa: F401  (re-exported; used by tests)
from cvat_ext.core_3d.rotation import euler_xyz_to_matrix, wrap_angle
from cvat_ext.issue_domain import (
    decode_3d_binding,
    encode_3d_position,
    format_frames_tag,
    format_params_tag,
    parse_frames_tag,
    parse_params_tag,
)
from cvat_ext.issue_gate import (
    ADDRESSED_MARKER,
    ISSUE_PREFIX,
    NOT_AN_ISSUE_MARKER,
    REOPENED_MARKER,
    SHAPE_ID_SLOT,
    TRACK_ID_SLOT,
    UNCLEAR_MARKER,
    TaxonomyCode,
    extract_3d_issue_binding,
    get_configured_taxonomy,
    get_issue_resolution_status,
    map_code_to_primary_category,
    needs_reopen_marker,
)

_DEFAULT_CONFIG_FILE = Path(__file__).resolve().parent / "default_qc_config.json"


def load_qc_default_config(path: str | Path | None = None) -> dict[str, Any]:
    cfg_path = Path(path) if path else _DEFAULT_CONFIG_FILE
    if cfg_path.is_file():
        try:
            data = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return {str(k): v for k, v in data.items()}
        except (OSError, ValueError):
            pass
    return {}


def count_points_in_frame_cuboids(
    pts: np.ndarray,
    cuboids: list[tuple[int, list[float]]],
) -> dict[int, int]:
    """Returns {track_or_shape_id: count} of LiDAR points inside each 3D OBB cuboid."""
    if pts.size == 0 or not cuboids:
        return {cid: 0 for cid, _ in cuboids}

    pts64 = np.asarray(pts, dtype=np.float64)
    out: dict[int, int] = {}
    for cid, pose in cuboids:
        cx, cy, cz, rx, ry, rz, dx, dy, dz = (float(v) for v in pose[:9])
        half_dx = dx / 2.0
        half_dy = dy / 2.0
        half_dz = dz / 2.0
        max_r = 0.5 * math.hypot(dx, math.hypot(dy, dz))

        rel = pts64 - np.array([cx, cy, cz], dtype=np.float64)
        if abs(rx) > 1e-6 or abs(ry) > 1e-6:
            r_mask = np.sum(rel * rel, axis=1) <= (max_r**2)
            if not np.any(r_mask):
                out[cid] = 0
                continue
            cand = rel[r_mask]
            rot_inv = euler_xyz_to_matrix(rx, ry, rz).T
            local = cand @ rot_inv.T
            in_box = (
                (np.abs(local[:, 0]) <= half_dx)
                & (np.abs(local[:, 1]) <= half_dy)
                & (np.abs(local[:, 2]) <= half_dz)
            )
            out[cid] = int(np.count_nonzero(in_box))
            continue

        z_mask = np.abs(rel[:, 2]) <= half_dz
        if not np.any(z_mask):
            out[cid] = 0
            continue

        rel_z = rel[z_mask]
        xy_max_r = 0.5 * math.hypot(dx, dy)
        r_mask = (rel_z[:, 0] ** 2 + rel_z[:, 1] ** 2) <= (xy_max_r**2)
        if not np.any(r_mask):
            out[cid] = 0
            continue

        cand = rel_z[r_mask]
        cos_y = math.cos(rz)
        sin_y = math.sin(rz)
        xl = cand[:, 0] * cos_y + cand[:, 1] * sin_y
        yl = -cand[:, 0] * sin_y + cand[:, 1] * cos_y
        in_box = (np.abs(xl) <= half_dx) & (np.abs(yl) <= half_dy)
        out[cid] = int(np.count_nonzero(in_box))

    return out


def _priors_dict_to_bounds_tuples(
    priors: Mapping[str, Any],
) -> dict[str, tuple[tuple[float, float], tuple[float, float], tuple[float, float]]]:
    out: dict[
        str, tuple[tuple[float, float], tuple[float, float], tuple[float, float]]
    ] = {}
    for cls_name, raw in priors.items():
        norm = _normalize_single_class_prior(raw)
        if norm is not None:
            l_b, w_b, h_b = norm["length"], norm["width"], norm["height"]
            out[str(cls_name).strip().lower()] = (
                (float(l_b[0]), float(l_b[1])),
                (float(w_b[0]), float(w_b[1])),
                (float(h_b[0]), float(h_b[1])),
            )
    return out


def _normalize_axis_pair(
    raw_pair: Any,
    default_pair: list[float] | tuple[float, float] = (0.1, 25.0),
) -> list[float]:
    if not isinstance(raw_pair, (list, tuple)) or len(raw_pair) < 2:
        return [float(default_pair[0]), float(default_pair[1])]
    lo = _to_float(raw_pair[0], float(default_pair[0]), min_val=0.01, max_val=200.0)
    hi = _to_float(raw_pair[1], float(default_pair[1]), min_val=0.01, max_val=200.0)
    if lo > hi:
        lo, hi = hi, lo
    return [round(lo, 4), round(hi, 4)]


def _normalize_single_class_prior(raw: Any) -> dict[str, list[float]] | None:
    if isinstance(raw, Mapping):
        l_raw = raw.get("length", raw.get("dx", raw.get("l")))
        w_raw = raw.get("width", raw.get("dy", raw.get("w")))
        h_raw = raw.get("height", raw.get("dz", raw.get("h")))
        if l_raw is None and w_raw is None and h_raw is None:
            return None
        return {
            "length": _normalize_axis_pair(l_raw, (0.2, 20.0)),
            "width": _normalize_axis_pair(w_raw, (0.2, 5.0)),
            "height": _normalize_axis_pair(h_raw, (0.2, 5.0)),
        }
    if isinstance(raw, (list, tuple)) and len(raw) == 3:
        return {
            "length": _normalize_axis_pair(raw[0], (0.2, 20.0)),
            "width": _normalize_axis_pair(raw[1], (0.2, 5.0)),
            "height": _normalize_axis_pair(raw[2], (0.2, 5.0)),
        }
    return None


def normalize_class_priors(
    raw: Any,
    base: Mapping[str, Any] | None = None,
) -> dict[str, dict[str, list[float]]]:
    source = raw if isinstance(raw, Mapping) else base
    if not isinstance(source, Mapping):
        return {}
    out: dict[str, dict[str, list[float]]] = {}
    for cls_name, bounds in source.items():
        key = str(cls_name).strip().lower()
        if not key or bounds is None:
            continue
        norm = _normalize_single_class_prior(bounds)
        if norm is not None:
            out[key] = norm
    return out


def normalize_valid_classes(raw: Any, base: list[str] | None = None) -> list[str]:
    source = raw if raw is not None else base
    if isinstance(source, str):
        items = [x.strip() for x in source.split(",") if x.strip()]
    elif isinstance(source, (list, tuple, set)):
        items = [str(x).strip() for x in source if str(x).strip()]
    else:
        items = list(base or [])
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        low = item.lower()
        if low not in seen:
            seen.add(low)
            out.append(low)
    return out


def normalize_aspect_ratio_priors(
    raw: Any, base: Mapping[str, Any] | None = None
) -> dict[str, list[float]]:
    source = raw if isinstance(raw, Mapping) else base
    if not isinstance(source, Mapping):
        return {}
    out: dict[str, list[float]] = {}
    for cls_name, bounds in source.items():
        key = str(cls_name).strip().lower()
        if not key:
            continue
        try:
            if isinstance(bounds, (list, tuple)) and len(bounds) >= 2:
                lo = float(bounds[0])
                hi = float(bounds[1])
            elif isinstance(bounds, Mapping):
                raw_lo = (
                    bounds.get("min_ratio")
                    if "min_ratio" in bounds
                    else bounds.get("min", 0.1)
                )
                raw_hi = (
                    bounds.get("max_ratio")
                    if "max_ratio" in bounds
                    else bounds.get("max", 10.0)
                )
                lo = float(raw_lo) if raw_lo is not None else 0.1
                hi = float(raw_hi) if raw_hi is not None else 10.0
            else:
                continue
            lo = max(0.1, lo)
            hi = max(0.1, hi)
            if lo > hi:
                lo, hi = hi, lo
            out[key] = [round(lo, 3), round(hi, 3)]
        except (ValueError, TypeError):
            continue
    return out


def normalize_validation_rules(
    raw: Any, base: list[Any] | None = None
) -> list[dict[str, Any]]:
    source = raw if isinstance(raw, list) else base
    if not isinstance(source, list):
        return []
    out: list[dict[str, Any]] = []
    for item in source:
        if not isinstance(item, Mapping):
            continue
        rule_id = str(item.get("id", f"rule_{len(out) + 1}")).strip()
        code = str(item.get("code", "E5")).strip().upper()
        severity = str(item.get("severity", "major")).strip().lower()
        if severity not in ("critical", "major", "minor"):
            severity = "major"
        desc = str(item.get("description", "Rule / Logic Violation")).strip()
        enabled = _to_bool(item.get("enabled"), True)
        when = (
            dict(item.get("when") or {})
            if isinstance(item.get("when"), Mapping)
            else {}
        )
        require = (
            dict(item.get("require") or {})
            if isinstance(item.get("require"), Mapping)
            else {}
        )
        out.append(
            {
                "id": rule_id,
                "code": code,
                "severity": severity,
                "description": desc,
                "enabled": enabled,
                "when": when,
                "require": require,
            }
        )
    return out


def _to_bool(val: Any, default: bool) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        lowered = val.strip().lower()
        if lowered in ("1", "true", "yes", "on"):
            return True
        if lowered in ("0", "false", "no", "off"):
            return False
    return default


def _to_float(val: Any, default: float, *, min_val: float, max_val: float) -> float:
    try:
        num = float(val)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(num):
        return default
    return max(min_val, min(max_val, num))


DEFAULT_ANNOTATOR_CUBOID_RATE: float = 1.00
DEFAULT_QC_ROUND_CUBOID_RATES: tuple[float, ...] = (1.00, 1.00, 1.00)
DEFAULT_L2_QC_ROUND_CUBOID_RATES: tuple[float, ...] = (1.00, 1.00)
DEFAULT_L2_QC_JOB_SAMPLE_RATE: float = 0.50
DEFAULT_DEPT_HEAD_CUBOID_RATE: float = 1.00
VALID_QC_ROUND_POLICIES: tuple[str, ...] = ("warn", "block", "off")


def normalize_stage_cuboid_rate(
    raw: Any,
    base: float = 1.00,
) -> float:
    """Normalizes a single-stage cuboid check rate into `[0.0, 1.0]` (accepts fractions or `0..100` percentages)."""

    def _coerce(val: Any) -> float | None:
        if isinstance(val, bool) or val is None or val == "":
            return None
        try:
            num = float(val)
        except (TypeError, ValueError):
            return None
        if not math.isfinite(num) or num < 0.0:
            return None
        if num > 1.0:
            num = num / 100.0
        return round(min(1.0, max(0.0, num)), 4)

    coerced = _coerce(raw)
    if coerced is not None:
        return coerced
    base_coerced = _coerce(base)
    return base_coerced if base_coerced is not None else 1.00


def normalize_qc_round_rates(
    raw: Any,
    base: Sequence[Any] | None = None,
) -> list[float]:
    def _parse_seq(candidate: Any) -> list[float]:
        items: list[Any]
        if isinstance(candidate, str):
            stripped = candidate.strip()
            if not stripped:
                return []
            if stripped.startswith("[") and stripped.endswith("]"):
                try:
                    parsed_json = json.loads(stripped)
                    items = list(parsed_json) if isinstance(parsed_json, (list, tuple)) else []
                except ValueError:
                    items = [p.strip() for p in stripped.strip("[]").split(",") if p.strip()]
            else:
                items = [p.strip() for p in stripped.split(",") if p.strip()]
        elif isinstance(candidate, (list, tuple)):
            items = list(candidate)
        else:
            return []

        parsed: list[float] = []
        for item in items:
            if isinstance(item, bool) or item is None or item == "":
                continue
            try:
                num = float(item)
            except (TypeError, ValueError):
                continue
            if not math.isfinite(num) or num <= 0.0:
                continue
            if num > 1.0:
                num = num / 100.0
            clamped = min(1.0, max(0.01, num))
            parsed.append(round(clamped, 4))
        return parsed

    if raw is not None:
        parsed_raw = _parse_seq(raw)
        if parsed_raw:
            return parsed_raw
    if base is not None:
        parsed_base = _parse_seq(list(base))
        if parsed_base:
            return parsed_base
    return [1.00, 1.00, 1.00]


def normalize_l2_qc_round_rates(
    raw: Any,
    base: Sequence[Any] | None = None,
) -> list[float]:
    parsed = normalize_qc_round_rates(
        raw,
        base=base if base is not None else DEFAULT_L2_QC_ROUND_CUBOID_RATES,
    )
    return parsed if parsed else [1.00, 1.00]


def normalize_qc_job_sample_rate(
    raw: Any,
    base: float = DEFAULT_L2_QC_JOB_SAMPLE_RATE,
) -> float:
    def _coerce(val: Any) -> float | None:
        if isinstance(val, bool) or val is None or val == "":
            return None
        try:
            num = float(val)
        except (TypeError, ValueError):
            return None
        if not math.isfinite(num) or num < 0.0:
            return None
        if num > 1.0:
            num = num / 100.0
        return round(min(1.0, max(0.0, num)), 4)

    coerced = _coerce(raw)
    if coerced is not None:
        return coerced
    base_coerced = _coerce(base)
    return base_coerced if base_coerced is not None else DEFAULT_L2_QC_JOB_SAMPLE_RATE


def is_l1_threshold_configurable() -> bool:
    """Whether Q1 / L1 QC (and Annotator) thresholds may be relaxed below 100% block."""
    if not getattr(settings, "configured", False):
        return False
    return bool(getattr(settings, "QC_L1_THRESHOLD_CONFIGURABLE", False))


def normalize_qc_round_policy(
    raw: Any,
    base: str | None = None,
) -> str:
    fallback = "warn"
    if isinstance(base, str):
        base_clean = base.strip().lower()
        if base_clean in VALID_QC_ROUND_POLICIES:
            fallback = base_clean
    if isinstance(raw, str):
        clean = raw.strip().lower()
        if clean in VALID_QC_ROUND_POLICIES:
            return clean
    return fallback


def normalize_optional_qc_round_policy(
    raw: Any,
    base: str | None = None,
) -> str | None:
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        if isinstance(base, str):
            base_clean = base.strip().lower()
            if base_clean in VALID_QC_ROUND_POLICIES:
                return base_clean
        return None
    if isinstance(raw, str):
        clean = raw.strip().lower()
        if clean in VALID_QC_ROUND_POLICIES:
            return clean
    if isinstance(base, str):
        base_clean = base.strip().lower()
        if base_clean in VALID_QC_ROUND_POLICIES:
            return base_clean
    return None


_INITIAL_CFG = load_qc_default_config()
TAXONOMY_TO_SHORT: dict[str, str] = {
    str(k): str(v) for k, v in (_INITIAL_CFG.get("taxonomy_to_short") or {}).items()
}
CODE_ORDER: list[str] = [str(c) for c in (_INITIAL_CFG.get("code_order") or [])]
CATEGORY_TITLES: dict[str, str] = {
    str(k): str(v) for k, v in (_INITIAL_CFG.get("category_titles") or {}).items()
}
LEGEND_ROW: str = str(_INITIAL_CFG.get("legend_row") or "")
COLOR_GUIDE_ROW: str = str(_INITIAL_CFG.get("color_guide_row") or "")

_raw_default_thresholds: dict[str, Any] = dict(
    _INITIAL_CFG.get("default_thresholds") or {}
)
DEFAULT_THRESHOLDS: dict[str, Any] = {
    "enable_auto_checks": bool(_raw_default_thresholds.get("enable_auto_checks", True)),
    "use_simplified_taxonomy": bool(
        _raw_default_thresholds.get("use_simplified_taxonomy", True)
    ),
    "scale_tolerance_pct": float(
        _raw_default_thresholds.get("scale_tolerance_pct", 10.0)
    ),
    "enable_size_bounds": bool(_raw_default_thresholds.get("enable_size_bounds", True)),
    "enforce_vehicle_x_forward": bool(
        _raw_default_thresholds.get("enforce_vehicle_x_forward", True)
    ),
    "enforce_valid_classes": bool(
        _raw_default_thresholds.get("enforce_valid_classes", False)
    ),
    "valid_classes": normalize_valid_classes(
        _raw_default_thresholds.get("valid_classes", [])
    ),
    "class_priors": normalize_class_priors(
        _raw_default_thresholds.get("class_priors", {})
    ),
    "aspect_ratio_priors": normalize_aspect_ratio_priors(
        _raw_default_thresholds.get("aspect_ratio_priors", {})
    ),
    "volume_priors": normalize_aspect_ratio_priors(
        _raw_default_thresholds.get("volume_priors", {})
    ),
    "height_width_ratio_priors": normalize_aspect_ratio_priors(
        _raw_default_thresholds.get("height_width_ratio_priors", {})
    ),
    "enable_track_continuity_check": bool(
        _raw_default_thresholds.get("enable_track_continuity_check", True)
    ),
    "max_track_gap_frames": int(_raw_default_thresholds.get("max_track_gap_frames", 3)),
    "track_link_distance_m": float(
        _raw_default_thresholds.get("track_link_distance_m", 2.5)
    ),
    "keyframe_yaw_max_span_frames": int(
        _raw_default_thresholds.get("keyframe_yaw_max_span_frames", 5)
    ),
    "min_z": float(_raw_default_thresholds.get("min_z", -3.0)),
    "max_z": float(_raw_default_thresholds.get("max_z", 3.0)),
    "max_tilt_deg": float(_raw_default_thresholds.get("max_tilt_deg", 15.0)),
    "enable_min_points_check": bool(
        _raw_default_thresholds.get("enable_min_points_check", True)
    ),
    "min_points_in_box": int(_raw_default_thresholds.get("min_points_in_box", 3)),
    "point_check_max_distance_m": float(
        _raw_default_thresholds.get("point_check_max_distance_m", 50.0)
    ),
    "max_empty_hold_frames": int(
        _raw_default_thresholds.get("max_empty_hold_frames", 5)
    ),
    "max_yaw_jump_deg": float(_raw_default_thresholds.get("max_yaw_jump_deg", 20.0)),
    "max_step_m": float(_raw_default_thresholds.get("max_step_m", 8.0)),
    "enable_tier1_engine": bool(
        _raw_default_thresholds.get("enable_tier1_engine", True)
    ),
    "coord_preset": str(
        _raw_default_thresholds.get("coord_preset", "flu_kitti")
    ),
    "enforce_sensor_z_bounds": bool(
        _raw_default_thresholds.get("enforce_sensor_z_bounds", True)
    ),
    "tier1_use_point_clouds": bool(
        _raw_default_thresholds.get("tier1_use_point_clouds", False)
    ),
    "tier1_max_cloud_frames": int(
        _raw_default_thresholds.get("tier1_max_cloud_frames", 20)
    ),
    "tier1_cloud_block_len": int(
        _raw_default_thresholds.get("tier1_cloud_block_len", 10)
    ),
    "enable_lane_neighbor_heading_check": bool(
        _raw_default_thresholds.get("enable_lane_neighbor_heading_check", False)
    ),
    "neighbor_longitudinal_m": float(
        _raw_default_thresholds.get("neighbor_longitudinal_m", 12.0)
    ),
    "neighbor_lateral_m": float(_raw_default_thresholds.get("neighbor_lateral_m", 1.8)),
    "min_agreeing_neighbors": int(
        _raw_default_thresholds.get("min_agreeing_neighbors", 2)
    ),
    "overlap_radius_ratio": float(
        _raw_default_thresholds.get("overlap_radius_ratio", 0.35)
    ),
    "max_distance_m": float(_raw_default_thresholds.get("max_distance_m", 70.0)),
    "enable_attribute_checks": bool(
        _raw_default_thresholds.get("enable_attribute_checks", True)
    ),
    "enable_temporal_attribute_check": bool(
        _raw_default_thresholds.get("enable_temporal_attribute_check", True)
    ),
    "required_attributes": dict(
        _raw_default_thresholds.get("required_attributes") or {}
    ),
    "validation_rules": normalize_validation_rules(
        _raw_default_thresholds.get("validation_rules", [])
    ),
    "enable_s0_deletion_check": bool(
        _raw_default_thresholds.get("enable_s0_deletion_check", True)
    ),
    "s0_deletion_match_distance_m": float(
        _raw_default_thresholds.get("s0_deletion_match_distance_m", 3.0)
    ),
    "annotator_cuboid_rate": normalize_stage_cuboid_rate(
        _raw_default_thresholds.get("annotator_cuboid_rate"),
        DEFAULT_ANNOTATOR_CUBOID_RATE,
    ),
    "annotator_policy": normalize_qc_round_policy(
        _raw_default_thresholds.get("annotator_policy"),
        "block",
    ),
    "annotator_require_all_track_frames": bool(
        _raw_default_thresholds.get("annotator_require_all_track_frames", True)
    ),
    "qc_round_cuboid_rates": normalize_qc_round_rates(
        _raw_default_thresholds.get("qc_round_cuboid_rates"),
        DEFAULT_QC_ROUND_CUBOID_RATES,
    ),
    "l1_qc_policy": normalize_optional_qc_round_policy(
        _raw_default_thresholds.get("l1_qc_policy"),
    ),
    "l1_qc_require_all_track_frames": bool(
        _raw_default_thresholds.get("l1_qc_require_all_track_frames", True)
    ),
    "l1_qc_require_all_job_frames": bool(
        _raw_default_thresholds.get("l1_qc_require_all_job_frames", True)
    ),
    "l2_qc_round_cuboid_rates": normalize_l2_qc_round_rates(
        _raw_default_thresholds.get("l2_qc_round_cuboid_rates"),
        DEFAULT_L2_QC_ROUND_CUBOID_RATES,
    ),
    "l2_qc_job_sample_rate": normalize_qc_job_sample_rate(
        _raw_default_thresholds.get("l2_qc_job_sample_rate"),
        DEFAULT_L2_QC_JOB_SAMPLE_RATE,
    ),
    "l2_qc_policy": normalize_optional_qc_round_policy(
        _raw_default_thresholds.get("l2_qc_policy")
    ),
    "dept_head_cuboid_rate": normalize_stage_cuboid_rate(
        _raw_default_thresholds.get("dept_head_cuboid_rate"),
        DEFAULT_DEPT_HEAD_CUBOID_RATE,
    ),
    "dept_head_policy": normalize_optional_qc_round_policy(
        _raw_default_thresholds.get("dept_head_policy")
    ),
    "qc_round_policy": normalize_qc_round_policy(
        _raw_default_thresholds.get("qc_round_policy"),
        "warn",
    ),
    "qc_min_dwell_ms": int(
        _to_float(
            _raw_default_thresholds.get("qc_min_dwell_ms"),
            600.0,
            min_val=100.0,
            max_val=10000.0,
        )
    ),
    "max_rework_count": int(
        _to_float(
            _raw_default_thresholds.get("max_rework_count"),
            1.0,
            min_val=0.0,
            max_val=20.0,
        )
    ),
    "max_auto_issues_per_type": int(
        _to_float(
            _raw_default_thresholds.get("max_auto_issues_per_type"),
            3.0,
            min_val=0.0,
            max_val=500.0,
        )
    ),
}
CLASS_SIZE_BOUNDS: dict[
    str, tuple[tuple[float, float], tuple[float, float], tuple[float, float]]
] = _priors_dict_to_bounds_tuples(DEFAULT_THRESHOLDS["class_priors"])

_CAMEL_TO_SNAKE_THRESHOLD_KEYS: dict[str, str] = {
    "enableAutoChecks": "enable_auto_checks",
    "useSimplifiedTaxonomy": "use_simplified_taxonomy",
    "scaleTolerancePct": "scale_tolerance_pct",
    "enableSizeBounds": "enable_size_bounds",
    "enforceVehicleXForward": "enforce_vehicle_x_forward",
    "enforceValidClasses": "enforce_valid_classes",
    "validClasses": "valid_classes",
    "classPriors": "class_priors",
    "aspectRatioPriors": "aspect_ratio_priors",
    "volumePriors": "volume_priors",
    "heightWidthRatioPriors": "height_width_ratio_priors",
    "enableTrackContinuityCheck": "enable_track_continuity_check",
    "maxTrackGapFrames": "max_track_gap_frames",
    "trackLinkDistanceM": "track_link_distance_m",
    "keyframeYawMaxSpanFrames": "keyframe_yaw_max_span_frames",
    "minZ": "min_z",
    "maxZ": "max_z",
    "maxTiltDeg": "max_tilt_deg",
    "enableMinPointsCheck": "enable_min_points_check",
    "minPointsInBox": "min_points_in_box",
    "pointCheckMaxDistanceM": "point_check_max_distance_m",
    "maxEmptyHoldFrames": "max_empty_hold_frames",
    "maxYawJumpDeg": "max_yaw_jump_deg",
    "maxStepM": "max_step_m",
    "coordPreset": "coord_preset",
    "enforceSensorZBounds": "enforce_sensor_z_bounds",
    "enableTier1Engine": "enable_tier1_engine",
    "tier1UsePointClouds": "tier1_use_point_clouds",
    "tier1MaxCloudFrames": "tier1_max_cloud_frames",
    "tier1CloudBlockLen": "tier1_cloud_block_len",
    "enableLaneNeighborHeadingCheck": "enable_lane_neighbor_heading_check",
    "neighborLongitudinalM": "neighbor_longitudinal_m",
    "neighborLateralM": "neighbor_lateral_m",
    "minAgreeingNeighbors": "min_agreeing_neighbors",
    "overlapRadiusRatio": "overlap_radius_ratio",
    "maxDistanceM": "max_distance_m",
    "enableAttributeChecks": "enable_attribute_checks",
    "enableTemporalAttributeCheck": "enable_temporal_attribute_check",
    "requiredAttributes": "required_attributes",
    "validationRules": "validation_rules",
    "enableS0DeletionCheck": "enable_s0_deletion_check",
    "s0DeletionMatchDistanceM": "s0_deletion_match_distance_m",
    "annotatorCuboidRate": "annotator_cuboid_rate",
    "annotatorPolicy": "annotator_policy",
    "annotatorRequireAllTrackFrames": "annotator_require_all_track_frames",
    "qcRoundCuboidRates": "qc_round_cuboid_rates",
    "l1QcPolicy": "l1_qc_policy",
    "l1QcRequireAllTrackFrames": "l1_qc_require_all_track_frames",
    "l1QcRequireAllJobFrames": "l1_qc_require_all_job_frames",
    "l2QcRoundCuboidRates": "l2_qc_round_cuboid_rates",
    "l2QcJobSampleRate": "l2_qc_job_sample_rate",
    "l2QcPolicy": "l2_qc_policy",
    "deptHeadCuboidRate": "dept_head_cuboid_rate",
    "deptHeadPolicy": "dept_head_policy",
    "qcRoundPolicy": "qc_round_policy",
    "qcMinDwellMs": "qc_min_dwell_ms",
    "maxReworkCount": "max_rework_count",
    "maxAutoIssuesPerType": "max_auto_issues_per_type",
}

_ISSUE_CODE_FALLBACK_RE = re.compile(r"^\[(?P<code>E[1-6]|[A-Z]{3}-[A-Z0-9]{2,8})\]")


def get_runtime_qc_config() -> dict[str, Any]:
    custom_path = getattr(settings, "QC_DEFAULT_CONFIG_PATH", None) if getattr(settings, "configured", False) else None
    if custom_path:
        loaded = load_qc_default_config(custom_path)
        if loaded:
            return loaded
    return _INITIAL_CFG


def normalize_thresholds(
    raw: Mapping[str, Any] | None,
    base: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    runtime_cfg = get_runtime_qc_config()
    runtime_defaults = runtime_cfg.get("default_thresholds") or DEFAULT_THRESHOLDS
    merged: dict[str, Any] = {
        **DEFAULT_THRESHOLDS,
        **(runtime_defaults if isinstance(runtime_defaults, Mapping) else {}),
    }
    if base:
        merged.update(base)
    if raw:
        for k, v in raw.items():
            canon = _CAMEL_TO_SNAKE_THRESHOLD_KEYS.get(k, k)
            if v is None or v == "":
                if canon in ("annotator_policy", "l1_qc_policy", "l2_qc_policy", "dept_head_policy"):
                    merged[canon] = None
                continue
            if canon in DEFAULT_THRESHOLDS:
                if canon in (
                    "class_priors",
                    "valid_classes",
                    "aspect_ratio_priors",
                    "volume_priors",
                    "height_width_ratio_priors",
                    "validation_rules",
                    "required_attributes",
                ) and isinstance(v, str):
                    try:
                        v = json.loads(v)
                    except ValueError:
                        if canon == "valid_classes":
                            v = [s.strip() for s in v.split(",") if s.strip()]
                        else:
                            continue
                merged[canon] = v

    min_z = _to_float(merged["min_z"], -3.0, min_val=-100.0, max_val=100.0)
    max_z = _to_float(merged["max_z"], 3.0, min_val=-100.0, max_val=100.0)
    if min_z > max_z:
        min_z, max_z = max_z, min_z

    base_priors = (
        base.get("class_priors")
        if isinstance(base, Mapping) and isinstance(base.get("class_priors"), Mapping)
        else DEFAULT_THRESHOLDS["class_priors"]
    )
    base_classes = (
        base.get("valid_classes")
        if isinstance(base, Mapping) and isinstance(base.get("valid_classes"), list)
        else DEFAULT_THRESHOLDS["valid_classes"]
    )
    base_aspect = (
        base.get("aspect_ratio_priors")
        if isinstance(base, Mapping)
        and isinstance(base.get("aspect_ratio_priors"), Mapping)
        else DEFAULT_THRESHOLDS["aspect_ratio_priors"]
    )
    base_rules = (
        base.get("validation_rules")
        if isinstance(base, Mapping) and isinstance(base.get("validation_rules"), list)
        else DEFAULT_THRESHOLDS["validation_rules"]
    )
    base_annotator_rate = (
        float(base.get("annotator_cuboid_rate"))
        if isinstance(base, Mapping)
        and isinstance(base.get("annotator_cuboid_rate"), (int, float))
        and not isinstance(base.get("annotator_cuboid_rate"), bool)
        else float(DEFAULT_THRESHOLDS["annotator_cuboid_rate"])
    )
    base_qc_rates = (
        base.get("qc_round_cuboid_rates")
        if isinstance(base, Mapping)
        and isinstance(base.get("qc_round_cuboid_rates"), (list, tuple))
        else DEFAULT_THRESHOLDS["qc_round_cuboid_rates"]
    )
    base_l2_qc_rates = (
        base.get("l2_qc_round_cuboid_rates")
        if isinstance(base, Mapping)
        and isinstance(base.get("l2_qc_round_cuboid_rates"), (list, tuple))
        else DEFAULT_THRESHOLDS["l2_qc_round_cuboid_rates"]
    )
    base_l2_job_sample_rate = (
        float(base.get("l2_qc_job_sample_rate"))
        if isinstance(base, Mapping)
        and isinstance(base.get("l2_qc_job_sample_rate"), (int, float))
        and not isinstance(base.get("l2_qc_job_sample_rate"), bool)
        else float(DEFAULT_THRESHOLDS["l2_qc_job_sample_rate"])
    )
    base_dept_head_rate = (
        float(base.get("dept_head_cuboid_rate"))
        if isinstance(base, Mapping)
        and isinstance(base.get("dept_head_cuboid_rate"), (int, float))
        and not isinstance(base.get("dept_head_cuboid_rate"), bool)
        else float(DEFAULT_THRESHOLDS["dept_head_cuboid_rate"])
    )
    base_annotator_policy = (
        base.get("annotator_policy")
        if isinstance(base, Mapping)
        else DEFAULT_THRESHOLDS["annotator_policy"]
    )
    base_annotator_req_track = _to_bool(
        base.get("annotator_require_all_track_frames") if isinstance(base, Mapping) else None,
        bool(DEFAULT_THRESHOLDS["annotator_require_all_track_frames"]),
    )
    base_l1_policy = (
        base.get("l1_qc_policy")
        if isinstance(base, Mapping)
        else DEFAULT_THRESHOLDS["l1_qc_policy"]
    )
    base_l1_req_track = _to_bool(
        base.get("l1_qc_require_all_track_frames") if isinstance(base, Mapping) else None,
        bool(DEFAULT_THRESHOLDS["l1_qc_require_all_track_frames"]),
    )
    base_l1_req_frames = _to_bool(
        base.get("l1_qc_require_all_job_frames") if isinstance(base, Mapping) else None,
        bool(DEFAULT_THRESHOLDS["l1_qc_require_all_job_frames"]),
    )
    base_l2_policy = (
        base.get("l2_qc_policy")
        if isinstance(base, Mapping)
        else DEFAULT_THRESHOLDS["l2_qc_policy"]
    )
    base_dh_policy = (
        base.get("dept_head_policy")
        if isinstance(base, Mapping)
        else DEFAULT_THRESHOLDS["dept_head_policy"]
    )
    base_qc_policy = (
        str(base.get("qc_round_policy"))
        if isinstance(base, Mapping) and isinstance(base.get("qc_round_policy"), str)
        else str(DEFAULT_THRESHOLDS["qc_round_policy"])
    )

    return {
        "enable_auto_checks": _to_bool(merged["enable_auto_checks"], True),
        "use_simplified_taxonomy": _to_bool(
            merged.get("use_simplified_taxonomy"), True
        ),
        "scale_tolerance_pct": _to_float(
            merged["scale_tolerance_pct"], 10.0, min_val=1.0, max_val=100.0
        ),
        "enable_size_bounds": _to_bool(merged["enable_size_bounds"], True),
        "enforce_vehicle_x_forward": _to_bool(
            merged.get("enforce_vehicle_x_forward"), True
        ),
        "enforce_valid_classes": _to_bool(merged.get("enforce_valid_classes"), False),
        "valid_classes": normalize_valid_classes(
            merged.get("valid_classes"), base=base_classes
        ),
        "class_priors": normalize_class_priors(
            merged.get("class_priors"), base=base_priors
        ),
        "aspect_ratio_priors": normalize_aspect_ratio_priors(
            merged.get("aspect_ratio_priors"), base=base_aspect
        ),
        "volume_priors": normalize_aspect_ratio_priors(
            merged.get("volume_priors"), base=DEFAULT_THRESHOLDS["volume_priors"]
        ),
        "height_width_ratio_priors": normalize_aspect_ratio_priors(
            merged.get("height_width_ratio_priors"),
            base=DEFAULT_THRESHOLDS["height_width_ratio_priors"],
        ),
        "enable_track_continuity_check": _to_bool(
            merged.get("enable_track_continuity_check"), True
        ),
        "max_track_gap_frames": int(
            _to_float(merged.get("max_track_gap_frames"), 3, min_val=1, max_val=50)
        ),
        "track_link_distance_m": _to_float(
            merged.get("track_link_distance_m"), 2.5, min_val=0.2, max_val=20.0
        ),
        "keyframe_yaw_max_span_frames": int(
            _to_float(merged.get("keyframe_yaw_max_span_frames"), 5, min_val=2, max_val=50)
        ),
        "min_z": min_z,
        "max_z": max_z,
        "max_tilt_deg": _to_float(
            merged.get("max_tilt_deg"), 15.0, min_val=1.0, max_val=90.0
        ),
        "enable_min_points_check": _to_bool(
            merged.get("enable_min_points_check"), True
        ),
        "min_points_in_box": int(
            _to_float(merged.get("min_points_in_box"), 3, min_val=0, max_val=1000)
        ),
        "point_check_max_distance_m": _to_float(
            merged.get("point_check_max_distance_m"), 50.0, min_val=1.0, max_val=500.0
        ),
        "max_empty_hold_frames": int(
            _to_float(merged.get("max_empty_hold_frames"), 5, min_val=1, max_val=50)
        ),
        "max_yaw_jump_deg": _to_float(
            merged["max_yaw_jump_deg"], 20.0, min_val=1.0, max_val=180.0
        ),
        "max_step_m": _to_float(
            merged.get("max_step_m"), 8.0, min_val=0.5, max_val=100.0
        ),
        "coord_preset": (
            str(merged.get("coord_preset") or "flu_kitti").strip().lower()
            if str(merged.get("coord_preset") or "flu_kitti").strip().lower()
            in VALID_COORD_PRESETS
            else "flu_kitti"
        ),
        "enforce_sensor_z_bounds": _to_bool(
            merged.get("enforce_sensor_z_bounds"), True
        ),
        "enable_tier1_engine": _to_bool(merged.get("enable_tier1_engine"), True),
        "tier1_use_point_clouds": _to_bool(
            merged.get("tier1_use_point_clouds"), False
        ),
        "tier1_max_cloud_frames": int(
            _to_float(merged.get("tier1_max_cloud_frames"), 20, min_val=3, max_val=200)
        ),
        "tier1_cloud_block_len": int(
            _to_float(merged.get("tier1_cloud_block_len"), 10, min_val=3, max_val=200)
        ),
        "enable_lane_neighbor_heading_check": _to_bool(
            merged.get("enable_lane_neighbor_heading_check"), False
        ),
        "neighbor_longitudinal_m": _to_float(
            merged.get("neighbor_longitudinal_m"), 12.0, min_val=1.0, max_val=50.0
        ),
        "neighbor_lateral_m": _to_float(
            merged.get("neighbor_lateral_m"), 1.8, min_val=0.5, max_val=10.0
        ),
        "min_agreeing_neighbors": int(
            _to_float(merged.get("min_agreeing_neighbors"), 2, min_val=1, max_val=10)
        ),
        "overlap_radius_ratio": _to_float(
            merged["overlap_radius_ratio"], 0.35, min_val=0.05, max_val=1.0
        ),
        "max_distance_m": _to_float(
            merged["max_distance_m"], 70.0, min_val=5.0, max_val=500.0
        ),
        "enable_attribute_checks": _to_bool(
            merged.get("enable_attribute_checks"), True
        ),
        "enable_temporal_attribute_check": _to_bool(
            merged.get("enable_temporal_attribute_check"), True
        ),
        "required_attributes": dict(merged.get("required_attributes") or {})
        if isinstance(merged.get("required_attributes"), Mapping)
        else {},
        "validation_rules": normalize_validation_rules(
            merged.get("validation_rules"), base=base_rules
        ),
        "enable_s0_deletion_check": _to_bool(
            merged.get("enable_s0_deletion_check"), True
        ),
        "s0_deletion_match_distance_m": _to_float(
            merged.get("s0_deletion_match_distance_m"), 3.0, min_val=0.1, max_val=50.0
        ),
        "annotator_cuboid_rate": normalize_stage_cuboid_rate(
            merged.get("annotator_cuboid_rate"),
            base=base_annotator_rate,
        ),
        "annotator_policy": (
            None
            if "annotator_policy" in merged and merged["annotator_policy"] in (None, "")
            else normalize_optional_qc_round_policy(
                merged.get("annotator_policy"),
                base=base_annotator_policy,
            )
        ),
        "annotator_require_all_track_frames": _to_bool(
            merged.get("annotator_require_all_track_frames"),
            base_annotator_req_track,
        ),
        "qc_round_cuboid_rates": normalize_qc_round_rates(
            merged.get("qc_round_cuboid_rates"),
            base=base_qc_rates,
        ),
        "l1_qc_policy": (
            None
            if "l1_qc_policy" in merged and merged["l1_qc_policy"] in (None, "")
            else normalize_optional_qc_round_policy(
                merged.get("l1_qc_policy"),
                base=base_l1_policy,
            )
        ),
        "l1_qc_require_all_track_frames": _to_bool(
            merged.get("l1_qc_require_all_track_frames"),
            base_l1_req_track,
        ),
        "l1_qc_require_all_job_frames": _to_bool(
            merged.get("l1_qc_require_all_job_frames"),
            base_l1_req_frames,
        ),
        "l2_qc_round_cuboid_rates": normalize_l2_qc_round_rates(
            merged.get("l2_qc_round_cuboid_rates"),
            base=base_l2_qc_rates,
        ),
        "l2_qc_job_sample_rate": normalize_qc_job_sample_rate(
            merged.get("l2_qc_job_sample_rate"),
            base=base_l2_job_sample_rate,
        ),
        "l2_qc_policy": normalize_optional_qc_round_policy(
            merged.get("l2_qc_policy"),
            base=base_l2_policy,
        ),
        "dept_head_cuboid_rate": normalize_stage_cuboid_rate(
            merged.get("dept_head_cuboid_rate"),
            base=base_dept_head_rate,
        ),
        "dept_head_policy": normalize_optional_qc_round_policy(
            merged.get("dept_head_policy"),
            base=base_dh_policy,
        ),
        "qc_round_policy": normalize_qc_round_policy(
            merged.get("qc_round_policy"),
            base=base_qc_policy,
        ),
        "qc_min_dwell_ms": int(
            _to_float(
                merged.get("qc_min_dwell_ms"),
                600.0,
                min_val=100.0,
                max_val=10000.0,
            )
        ),
        "max_rework_count": int(
            _to_float(
                merged.get("max_rework_count"),
                float(DEFAULT_THRESHOLDS.get("max_rework_count", 1)),
                min_val=0.0,
                max_val=20.0,
            )
        ),
        "max_auto_issues_per_type": int(
            _to_float(
                merged.get("max_auto_issues_per_type"),
                float(DEFAULT_THRESHOLDS.get("max_auto_issues_per_type", 3)),
                min_val=0.0,
                max_val=500.0,
            )
        ),
    }


def get_max_rework_count_for_job(
    job_id: int | None = None,
    *,
    task_id: int | None = None,
    thresholds: Mapping[str, Any] | None = None,
    has_saved_override: bool = False,
) -> int:
    """Resolves the maximum allowed returns to Annotator (`max_rework_count`, default `1`)."""
    cfg_default = int(DEFAULT_THRESHOLDS.get("max_rework_count", 1))
    global_cap = (
        int(getattr(settings, "QC_MAX_REWORK_COUNT", cfg_default))
        if getattr(settings, "configured", False)
        else cfg_default
    )
    global_cap = max(0, min(20, global_cap))

    saved_override = has_saved_override
    if not saved_override and (job_id is not None or task_id is not None):
        try:
            saved_override = has_saved_thresholds_entry(job_id, task_id=task_id)
        except Exception:
            saved_override = False

    if saved_override:
        eff = thresholds
        if eff is None:
            try:
                eff = get_job_defect_thresholds(job_id, task_id=task_id)
            except Exception:
                eff = None
        if isinstance(eff, Mapping) and isinstance(eff.get("max_rework_count"), (int, float)) and not isinstance(eff.get("max_rework_count"), bool):
            return max(0, min(20, int(eff["max_rework_count"])))

    if (
        isinstance(thresholds, Mapping)
        and isinstance(thresholds.get("max_rework_count"), (int, float))
        and not isinstance(thresholds.get("max_rework_count"), bool)
        and int(thresholds["max_rework_count"]) != cfg_default
    ):
        return max(0, min(20, int(thresholds["max_rework_count"])))

    return global_cap


def has_saved_thresholds_entry(
    job_id: int | None,
    *,
    task_id: int | None = None,
) -> bool:
    """Returns True if explicit per-job or per-task thresholds have been saved in cache or store."""
    try:
        if job_id is not None and isinstance(cache.get(_cache_key_for_job(job_id)), Mapping):
            return True
        if task_id is not None and isinstance(cache.get(_cache_key_for_task(task_id)), Mapping):
            return True
    except Exception:
        pass

    path = _thresholds_store_path()
    if path is not None and path.is_file():
        try:
            store = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(store, Mapping):
                jobs_map = store.get("jobs") if isinstance(store.get("jobs"), Mapping) else {}
                if job_id is not None and (
                    isinstance(jobs_map.get(str(int(job_id))), Mapping)
                    or isinstance(store.get(f"job:{int(job_id)}"), Mapping)
                ):
                    return True
                tasks_map = store.get("tasks") if isinstance(store.get("tasks"), Mapping) else {}
                if task_id is not None and (
                    isinstance(tasks_map.get(str(int(task_id))), Mapping)
                    or isinstance(store.get(str(int(task_id))), Mapping)
                ):
                    return True
        except (OSError, ValueError):
            pass
    return False


def _thresholds_store_path() -> Path | None:
    explicit = getattr(settings, "DEFECT_MATRIX_THRESHOLDS_FILE", None)
    if explicit:
        return Path(explicit)
    data_root = getattr(settings, "DATA_ROOT", None)
    if data_root:
        return Path(data_root) / "cvat_ext_defect_matrix_thresholds.json"
    return None


def _thresholds_cache_ns() -> str:
    explicit = getattr(settings, "DEFECT_MATRIX_THRESHOLDS_FILE", None)
    if explicit:
        digest = hashlib.sha256(str(explicit).encode("utf-8")).hexdigest()[:10]
        return f":{digest}"
    return ""


def _cache_key_for_task(task_id: int) -> str:
    return f"cvat_ext:defect_matrix:thresholds{_thresholds_cache_ns()}:task:{int(task_id)}"


def _cache_key_for_job(job_id: int) -> str:
    return f"cvat_ext:defect_matrix:thresholds{_thresholds_cache_ns()}:job:{int(job_id)}"


def get_task_defect_thresholds(task_id: int) -> dict[str, Any]:
    base_cfg = getattr(settings, "DEFECT_MATRIX_DEFAULT_THRESHOLDS", None)
    defaults = normalize_thresholds(base_cfg)

    cached = cache.get(_cache_key_for_task(task_id))
    if isinstance(cached, Mapping):
        return normalize_thresholds(cached, base=defaults)

    path = _thresholds_store_path()
    if path and path.is_file():
        try:
            store = json.loads(path.read_text(encoding="utf-8"))
            tasks_map = (
                store.get("tasks") if isinstance(store.get("tasks"), Mapping) else {}
            )
            task_entry = tasks_map.get(str(int(task_id))) or store.get(
                str(int(task_id))
            )
            if isinstance(task_entry, Mapping):
                resolved = normalize_thresholds(task_entry, base=defaults)
                cache.set(_cache_key_for_task(task_id), resolved, timeout=30 * 86400)
                return resolved
        except (OSError, ValueError):
            pass

    return defaults


def _atomic_update_thresholds_json(
    path: Path, mutator: Callable[[dict[str, Any]], None]
) -> None:
    """Serializes concurrent threshold file updates across gunicorn workers via flock."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_suffix(".json.lock")
    with open(lock_path, "a+", encoding="utf-8") as lock_fh:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
        try:
            store: dict[str, Any] = {}
            if path.is_file():
                try:
                    loaded = json.loads(path.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        store = loaded
                except ValueError:
                    store = {}
            mutator(store)
            tmp_path = path.with_name(f"{path.name}.{os.getpid()}.tmp")
            tmp_path.write_text(
                json.dumps(store, indent=2, sort_keys=True), encoding="utf-8"
            )
            os.replace(tmp_path, path)
        finally:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)


def save_task_defect_thresholds(
    task_id: int, updates: Mapping[str, Any]
) -> dict[str, Any]:
    current = get_task_defect_thresholds(task_id)
    updated = normalize_thresholds(updates, base=current)
    cache.set(_cache_key_for_task(task_id), updated, timeout=30 * 86400)

    path = _thresholds_store_path()
    if path is not None:
        try:
            def _mut(store: dict[str, Any]) -> None:
                store[str(int(task_id))] = updated
                if isinstance(store.get("tasks"), dict):
                    store["tasks"][str(int(task_id))] = updated

            _atomic_update_thresholds_json(path, _mut)
        except OSError:
            pass

    return updated


def get_job_defect_thresholds(
    job_id: int,
    *,
    task_id: int | None = None,
    task_labels: list[str] | None = None,
) -> dict[str, Any]:
    """Resolves per-job QA/QC thresholds and class priors, falling back to task and global config."""
    fallback = (
        get_task_defect_thresholds(task_id)
        if task_id is not None
        else normalize_thresholds(
            getattr(settings, "DEFECT_MATRIX_DEFAULT_THRESHOLDS", None)
        )
    )
    if task_labels:
        merged_classes = normalize_valid_classes(
            list(fallback.get("valid_classes", [])) + list(task_labels)
        )
        fallback = {**fallback, "valid_classes": merged_classes}

    cached = cache.get(_cache_key_for_job(job_id))
    if isinstance(cached, Mapping):
        return normalize_thresholds(cached, base=fallback)

    path = _thresholds_store_path()
    if path and path.is_file():
        try:
            store = json.loads(path.read_text(encoding="utf-8"))
            jobs_map = (
                store.get("jobs") if isinstance(store.get("jobs"), Mapping) else {}
            )
            job_entry = jobs_map.get(str(int(job_id))) or store.get(
                f"job:{int(job_id)}"
            )
            if isinstance(job_entry, Mapping):
                resolved = normalize_thresholds(job_entry, base=fallback)
                cache.set(_cache_key_for_job(job_id), resolved, timeout=30 * 86400)
                return resolved
        except (OSError, ValueError):
            pass

    return fallback


def save_job_defect_thresholds(
    job_id: int,
    updates: Mapping[str, Any],
    *,
    task_id: int | None = None,
    task_labels: list[str] | None = None,
    apply_to_task: bool = False,
) -> dict[str, Any]:
    """Persists QA/QC thresholds, valid classes, and class dimension priors for `job_id`."""
    if bool(updates.get("reset")):
        cache.delete(_cache_key_for_job(job_id))
        path = _thresholds_store_path()
        if path is not None and path.is_file():
            try:
                def _reset_mut(loaded: dict[str, Any]) -> None:
                    if isinstance(loaded.get("jobs"), dict):
                        loaded["jobs"].pop(str(int(job_id)), None)
                    loaded.pop(f"job:{int(job_id)}", None)

                _atomic_update_thresholds_json(path, _reset_mut)
            except OSError:
                pass
        return get_job_defect_thresholds(
            job_id, task_id=task_id, task_labels=task_labels
        )

    current = get_job_defect_thresholds(
        job_id, task_id=task_id, task_labels=task_labels
    )
    updated = normalize_thresholds(updates, base=current)
    cache.set(_cache_key_for_job(job_id), updated, timeout=30 * 86400)

    path = _thresholds_store_path()
    if path is not None:
        try:
            def _save_mut(store: dict[str, Any]) -> None:
                jobs_map = store.get("jobs")
                if not isinstance(jobs_map, dict):
                    jobs_map = {}
                    store["jobs"] = jobs_map
                jobs_map[str(int(job_id))] = updated
                if apply_to_task and task_id is not None:
                    store[str(int(task_id))] = updated
                    cache.set(_cache_key_for_task(task_id), updated, timeout=30 * 86400)

            _atomic_update_thresholds_json(path, _save_mut)
        except OSError:
            pass

    return updated


def normalize_angle(rad: float) -> float:
    return float(wrap_angle(rad))


def interpolate_angle(a0: float, a1: float, t: float) -> float:
    return normalize_angle(a0 + normalize_angle(a1 - a0) * t)


def interpolate_track_poses(
    shapes: list[Any], stop_frame: int
) -> dict[int, list[float]]:
    """Interpolates active 3D cuboid poses `[x, y, z, rx, ry, rz, dx, dy, dz]` across frames."""

    def _frame(s: Any) -> int:
        return int(s["frame"] if isinstance(s, Mapping) else s.frame)

    def _outside(s: Any) -> bool:
        return bool(s.get("outside", False) if isinstance(s, Mapping) else s.outside)

    def _points(s: Any) -> list[Any]:
        pts = s.get("points") if isinstance(s, Mapping) else s.points
        return list(pts) if pts is not None else []

    sorted_shapes = sorted(shapes, key=_frame)
    poses: dict[int, list[float]] = {}
    if not sorted_shapes:
        return poses

    for idx, s0 in enumerate(sorted_shapes):
        if _outside(s0):
            continue
        raw_p0 = _points(s0)
        if len(raw_p0) < 9:
            continue
        p0 = [float(v) for v in raw_p0[:9]]
        f0 = _frame(s0)

        if idx + 1 < len(sorted_shapes):
            s1 = sorted_shapes[idx + 1]
            f1 = _frame(s1)
            raw_p1 = _points(s1)
            span = max(1, f1 - f0)
            if _outside(s1) or len(raw_p1) < 9:
                for f in range(f0, f1):
                    poses[f] = list(p0)
            else:
                p1 = [float(v) for v in raw_p1[:9]]
                for f in range(f0, f1):
                    t = (f - f0) / span
                    poses[f] = [
                        p0[0] + (p1[0] - p0[0]) * t,
                        p0[1] + (p1[1] - p0[1]) * t,
                        p0[2] + (p1[2] - p0[2]) * t,
                        interpolate_angle(p0[3], p1[3], t),
                        interpolate_angle(p0[4], p1[4], t),
                        interpolate_angle(p0[5], p1[5], t),
                        p0[6] + (p1[6] - p0[6]) * t,
                        p0[7] + (p1[7] - p0[7]) * t,
                        p0[8] + (p1[8] - p0[8]) * t,
                    ]
        else:
            for f in range(f0, stop_frame + 1):
                poses[f] = list(p0)

    return poses


def compute_spatial_frame_overlap_details(
    items: list[tuple[int, list[float]]],
    overlap_radius_ratio: float,
) -> dict[int, tuple[int, float]]:
    """Finds overlapping cuboid IDs in one frame, returning `{id: (other_id, center_dist_m)}`."""
    if len(items) < 2:
        return {}

    entries: list[tuple[int, list[float], float]] = []
    max_r = 0.0
    for tid, pose in items:
        r = overlap_radius_ratio * min(pose[6], pose[7])
        max_r = max(max_r, r)
        entries.append((tid, pose, r))

    if max_r <= 0.0:
        return {}

    cell_size = max(2.0 * max_r, 0.5)
    grid: dict[tuple[int, int], list[int]] = defaultdict(list)
    for idx, (_tid, pose, _r) in enumerate(entries):
        gx = math.floor(pose[0] / cell_size)
        gy = math.floor(pose[1] / cell_size)
        grid[(gx, gy)].append(idx)

    overlaps: dict[int, tuple[int, float]] = {}
    for (gx, gy), cell_indices in grid.items():
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                neighbor = grid.get((gx + dx, gy + dy))
                if not neighbor:
                    continue
                for idx_a in cell_indices:
                    tid_a, pa, ra = entries[idx_a]
                    for idx_b in neighbor:
                        if idx_b <= idx_a:
                            continue
                        tid_b, pb, rb = entries[idx_b]
                        xy_d = math.hypot(pa[0] - pb[0], pa[1] - pb[1])
                        if abs(pa[2] - pb[2]) < 0.5 * (pa[8] + pb[8]) and xy_d < (ra + rb):
                            d3 = math.hypot(xy_d, pa[2] - pb[2])
                            if tid_a not in overlaps or d3 < overlaps[tid_a][1]:
                                overlaps[tid_a] = (tid_b, d3)
                            if tid_b not in overlaps or d3 < overlaps[tid_b][1]:
                                overlaps[tid_b] = (tid_a, d3)

    return overlaps


def compute_spatial_frame_overlaps(
    items: list[tuple[int, list[float]]],
    overlap_radius_ratio: float,
) -> set[int]:
    """Finds overlapping track IDs in a single frame using an exact 2D spatial hash grid (`O(N)`)."""
    return set(compute_spatial_frame_overlap_details(items, overlap_radius_ratio).keys())


def extract_issue_short_code(
    issue: Any,
    taxonomy: Mapping[str, TaxonomyCode] | None = None,
) -> tuple[str | None, str]:
    comments_rel = getattr(issue, "comments", None)
    comments = list(comments_rel.all()) if comments_rel is not None else []
    first_comment = min(comments, key=lambda c: getattr(c, "id", 0) or 0, default=None)
    msg = (first_comment.message if first_comment else "").strip()
    match = ISSUE_PREFIX.match(msg) or _ISSUE_CODE_FALLBACK_RE.match(msg)
    if match:
        code = match.group("code")
        if taxonomy and code in taxonomy and taxonomy[code].short_code:
            return code, taxonomy[code].short_code
        runtime_short = (
            get_runtime_qc_config().get("taxonomy_to_short") or TAXONOMY_TO_SHORT
        )
        return code, str(runtime_short.get(code, TAXONOMY_TO_SHORT.get(code, code[:2])))
    return None, "I"


def _order_codes(codes: set[str]) -> list[str]:
    runtime_order = get_runtime_qc_config().get("code_order") or CODE_ORDER
    return sorted(
        codes, key=lambda c: runtime_order.index(c) if c in runtime_order else 99
    )


def get_job_task_labels(job: Any) -> list[str]:
    task = getattr(getattr(job, "segment", None), "task", None)
    if task is None or not hasattr(task, "get_labels"):
        return []
    try:
        return [
            str(lbl.name).strip()
            for lbl in task.get_labels()
            if getattr(lbl, "name", None) and str(lbl.name).strip()
        ]
    except (AttributeError, ObjectDoesNotExist):
        return []


def evaluate_s0_deleted_prelabels(
    s0_rows: Sequence[Mapping[str, Any]],
    frame_cuboids: Mapping[int, Sequence[tuple[int, Sequence[float]]]],
    *,
    start_frame: int,
    stop_frame: int,
    use_simplified: bool = True,
    match_distance_m: float = 3.0,
) -> list[dict[str, Any]]:
    """Detects S0 pre-label tracks/shapes completely deleted in current job annotations."""
    if not s0_rows:
        return []

    out: list[dict[str, Any]] = []
    for row in s0_rows:
        if not isinstance(row, Mapping):
            continue
        raw_id = row.get("id")
        if raw_id is None or str(raw_id).strip() == "":
            continue
        raw_kind = str(row.get("kind") or "").strip().lower()
        if raw_kind in ("track", "shape"):
            s0_kind = raw_kind
        elif isinstance(raw_id, str) and raw_id.startswith("s") and raw_id[1:].isdigit():
            s0_kind = "shape"
        else:
            s0_kind = "track"

        if (
            s0_kind == "shape"
            and isinstance(raw_id, str)
            and raw_id.startswith("s")
            and len(raw_id) > 1
            and raw_id[1:].isdigit()
        ):
            s0_id: Any = raw_id[1:]
        else:
            s0_id = raw_id

        s0_label = str(row.get("label") or "Unknown").strip() or "Unknown"
        raw_shapes = row.get("shapes") or []
        if not isinstance(raw_shapes, Sequence):
            continue

        s0_poses: dict[int, list[float]] = {}
        if s0_kind == "track":
            interp = interpolate_track_poses(list(raw_shapes), stop_frame)
            for f, p in interp.items():
                if start_frame <= f <= stop_frame and len(p) >= 9:
                    s0_poses[int(f)] = [float(v) for v in p[:9]]
        else:
            for sh in raw_shapes:
                if not isinstance(sh, Mapping) or bool(sh.get("outside", False)):
                    continue
                pts = sh.get("points") or []
                try:
                    f = int(sh.get("frame", -1))
                except (TypeError, ValueError):
                    continue
                if start_frame <= f <= stop_frame and len(pts) >= 9:
                    s0_poses[f] = [float(v) for v in list(pts)[:9]]

        if not s0_poses:
            continue

        vis_frames = sorted(s0_poses.keys())
        matched = False
        for f in vis_frames:
            s0_p = s0_poses[f]
            sx, sy = float(s0_p[0]), float(s0_p[1])
            for _cid, cur_p in frame_cuboids.get(f, ()):
                if (
                    len(cur_p) >= 2
                    and math.hypot(float(cur_p[0]) - sx, float(cur_p[1]) - sy)
                    <= match_distance_m
                ):
                    matched = True
                    break
            if matched:
                break

        if matched:
            continue

        first_s0_frame = vis_frames[0]
        s0_first_9dof_pose = list(s0_poses[first_s0_frame][:9])
        code = "E1" if use_simplified else "EXI-MISS"
        ref_key = f"auto:s0_deleted:{s0_kind}_{s0_id}"
        pos_16 = encode_3d_position(s0_first_9dof_pose, track_id=None, shape_id=None)
        msg = (
            f"Pre-label {s0_label} (S0 #{s0_id}) was deleted — "
            f"restore & track across visible frames or Dispute if ghost"
        )
        out.append(
            {
                "category": "E1",
                "legacy_code": "EXI-MISS",
                "code": code,
                "severity": "major",
                "track_id": None,
                "shape_id": None,
                "frame": first_s0_frame,
                "frames": vis_frames,
                "message": msg,
                "ref_key": ref_key,
                "position": pos_16,
                "params": {
                    "sub_code": "EXI-MISS",
                    "class": s0_label,
                    "s0_ref": f"{s0_kind}_{s0_id}",
                    "s0_frames": len(vis_frames),
                    "dims": f"{s0_first_9dof_pose[6]:.2f}x{s0_first_9dof_pose[7]:.2f}x{s0_first_9dof_pose[8]:.2f}m",
                },
                "source": "s0_snapshot",
                "proposal": None,
            }
        )
    return out


def evaluate_job_qc_rules(
    job_id: int,
    *,
    thresholds_override: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Evaluates rule-based 3D validation logic covering the 6 primary error categories (E1..E6).
    Flags suspicious annotations for reviewer inspection without mutating data.
    """
    from cvat.apps.engine.models import Job, LabeledShape, LabeledTrack, ShapeType

    job: Any = Job.objects.select_related(
        "segment", "segment__task", "segment__task__data"
    ).get(id=job_id)
    task = job.segment.task
    task_id = int(getattr(job.segment, "task_id", getattr(task, "id", 0)))
    start_frame = int(job.segment.start_frame)
    stop_frame = int(job.segment.stop_frame)
    frames = list(range(start_frame, stop_frame + 1))

    task_labels = get_job_task_labels(job)
    saved_thresholds = get_job_defect_thresholds(
        job_id, task_id=task_id, task_labels=task_labels
    )
    thresholds = (
        normalize_thresholds(thresholds_override, base=saved_thresholds)
        if thresholds_override
        else saved_thresholds
    )

    use_simplified = bool(thresholds.get("use_simplified_taxonomy", True))
    scale_tol = thresholds["scale_tolerance_pct"] / 100.0
    max_yaw_rad = math.radians(thresholds["max_yaw_jump_deg"])
    max_step_m = thresholds["max_step_m"]
    max_tilt_rad = math.radians(thresholds.get("max_tilt_deg", 15.0))
    min_z = thresholds["min_z"]
    max_z = thresholds["max_z"]
    max_dist = thresholds["max_distance_m"]
    use_size_bounds = thresholds["enable_size_bounds"]
    enforce_vehicle_x_forward = bool(thresholds.get("enforce_vehicle_x_forward", True))
    enforce_valid_classes = bool(thresholds.get("enforce_valid_classes", False))
    valid_class_set = {
        str(c).strip().lower()
        for c in (thresholds.get("valid_classes") or [])
        if str(c).strip()
    }
    bounds_map = (
        _priors_dict_to_bounds_tuples(thresholds.get("class_priors") or {})
        if use_size_bounds
        else {}
    )
    aspect_priors = thresholds.get("aspect_ratio_priors") or {}
    volume_priors = thresholds.get("volume_priors") or {}
    height_ratio_priors = thresholds.get("height_width_ratio_priors") or {}
    enable_continuity = bool(thresholds.get("enable_track_continuity_check", True))
    max_gap_frames = int(thresholds.get("max_track_gap_frames", 3))
    link_dist_m = float(thresholds.get("track_link_distance_m", 2.5))
    kf_yaw_span = int(thresholds.get("keyframe_yaw_max_span_frames", 5))
    validation_rules = thresholds.get("validation_rules") or []

    tracks: Any = (
        LabeledTrack.objects.filter(job=job)
        .select_related("label")
        .prefetch_related("shapes", "attributes__spec", "shapes__attributes__spec")
        .order_by("id")
    )
    track_poses: dict[int, dict[int, list[float]]] = {}
    track_keyframes: dict[int, set[int]] = {}
    track_meta: dict[int, dict[str, Any]] = {}
    frame_cuboids: dict[int, list[tuple[int, list[float]]]] = defaultdict(list)
    track_attrs: dict[int, dict[str, str]] = {}
    shape_attrs: dict[int, dict[int, dict[str, str]]] = defaultdict(dict)

    vehicle_classes = {"vehicle", "car", "truck", "bus"}
    tier1_rows: list[dict[str, Any]] = []

    for trk in tracks:
        label_name = trk.label.name if trk.label else "Unknown"
        label_color = (
            trk.label.color if trk.label and trk.label.color else None
        ) or "#c1c1c1"
        track_meta[trk.id] = {
            "name": label_name,
            "label_key": label_name.strip().lower(),
            "color": label_color,
            "first_frame": None,
        }
        trk_shapes = list(trk.shapes.all())
        track_keyframes[trk.id] = {
            int(s.frame)
            for s in trk_shapes
            if not bool(s.outside) and len(s.points) >= 9
        }
        tier1_rows.append(
            {
                "id": trk.id,
                "label": label_name,
                "shapes": [
                    {
                        "frame": int(s.frame),
                        "points": list(s.points) if len(s.points) >= 9 else [0.0] * 9,
                        "outside": bool(s.outside),
                        "occluded": bool(getattr(s, "occluded", False)),
                    }
                    for s in trk_shapes
                    if len(s.points) >= 9 or bool(s.outside)
                ],
            }
        )
        poses = interpolate_track_poses(trk_shapes, stop_frame)
        track_poses[trk.id] = poses
        for f, pose in poses.items():
            frame_cuboids[f].append((trk.id, pose))
            if (
                track_meta[trk.id]["first_frame"] is None
                or f < track_meta[trk.id]["first_frame"]
            ):
                track_meta[trk.id]["first_frame"] = f

        t_attrs = {
            a.spec.name.strip().lower(): str(a.value).strip()
            for a in trk.attributes.all()
            if getattr(a, "spec", None) and getattr(a.spec, "name", None)
        }
        track_attrs[trk.id] = t_attrs
        for s in trk.shapes.all():
            s_map = {
                a.spec.name.strip().lower(): str(a.value).strip()
                for a in s.attributes.all()
                if getattr(a, "spec", None) and getattr(a.spec, "name", None)
            }
            shape_attrs[trk.id][int(s.frame)] = s_map

    single_shapes_meta: list[tuple[int, str, str, int, list[float]]] = []
    db_shapes = (
        LabeledShape.objects.filter(job=job, type=ShapeType.CUBOID)
        .select_related("label")
        .order_by("id")
    )
    for shp in db_shapes:
        if len(shp.points) < 9 or bool(getattr(shp, "outside", False)):
            continue
        shp_label = shp.label.name if shp.label else "Unknown"
        shp_frame = int(shp.frame)
        shp_pts = [float(v) for v in list(shp.points)[:9]]
        single_shapes_meta.append((int(shp.id), shp_label, shp_label.lower(), shp_frame, shp_pts))
        tier1_rows.append(
            {
                "id": f"s{int(shp.id)}",
                "label": shp_label,
                "shapes": [
                    {
                        "frame": shp_frame,
                        "points": shp_pts,
                        "outside": False,
                        "occluded": bool(getattr(shp, "occluded", False)),
                    }
                ],
            }
        )
        frame_cuboids[shp_frame].append((shp.id, shp_pts))

    # Check Point Cloud density if enabled
    enable_min_points = bool(thresholds.get("enable_min_points_check", True))
    min_pts_in_box = int(thresholds.get("min_points_in_box", 3))
    pt_max_dist = float(thresholds.get("point_check_max_distance_m", 50.0))
    max_empty_hold = int(thresholds.get("max_empty_hold_frames", 5))

    pcd_cuboid_counts: dict[int, dict[int, int]] = defaultdict(dict)
    loaded_pcds: dict[int, np.ndarray] = {}
    task_data: Any = getattr(task, "data", None)
    ego_dirs: list[str] = []
    if task_data is not None:
        try:
            data_dir = str(task_data.get_data_dirname())
            ego_dirs = [os.path.join(data_dir, "raw"), data_dir]
        except (AttributeError, OSError):
            ego_dirs = []
    coord_conv = resolve_coord_convention(thresholds, search_dirs=ego_dirs)
    axis_mismatch_warning = detect_vehicle_axis_mismatch_warning(tier1_rows, coord_conv)
    allow_sensor_z_bounds = bool(coord_conv.allow_sensor_z_bounds)
    allow_sensor_jumps = bool(coord_conv.allow_sensor_frame_jumps)
    enforce_fwd_axis = bool(enforce_vehicle_x_forward and coord_conv.forward_axis is not None)

    if enable_min_points and task_data is not None:
        try:
            raw_root = Path(raw_dir := os.path.join(str(task_data.get_data_dirname()), "raw")).resolve()
            images_by_frame = {
                int(img.frame): str(img.path) for img in task_data.images.all()
            }
            for frame_idx in frames:
                if frame_idx in images_by_frame and frame_idx in frame_cuboids:
                    rel_img = str(images_by_frame[frame_idx]).lstrip("/")
                    pcd_resolved = (raw_root / rel_img).resolve()
                    if not pcd_resolved.is_relative_to(raw_root):
                        continue
                    if pcd_resolved.is_file():
                        pts = load_pcd_points(str(pcd_resolved))
                        if pts is not None and len(pts):
                            loaded_pcds[frame_idx] = pts
                        pcd_cuboid_counts[frame_idx] = count_points_in_frame_cuboids(
                            pts, frame_cuboids[frame_idx]
                        )
        except (AttributeError, OSError, ValueError):
            pass

    tier1 = tier1_bridge.Tier1Result()
    tier1_point_clouds: dict[int, np.ndarray] | None = None
    tier1_calib: dict[str, Any] | None = None
    if thresholds.get("enable_tier1_engine", True) and tier1_rows:
        if thresholds.get("tier1_use_point_clouds", False):
            tier1_point_clouds = _load_sampled_point_clouds(
                task_data,
                frames,
                set(frame_cuboids),
                max_frames=int(thresholds.get("tier1_max_cloud_frames", 20)),
                block_len=int(thresholds.get("tier1_cloud_block_len", 10)),
                preloaded=loaded_pcds,
            )
            tier1_calib = tier1_calibration.load_calibration()
        tier1 = tier1_bridge.run_tier1(
            tier1_rows,
            ego=tier1_bridge.load_ego_poses(ego_dirs),
            scale_tolerance_ratio=scale_tol,
            max_yaw_jump_deg=float(thresholds["max_yaw_jump_deg"]),
            max_tilt_deg=float(thresholds.get("max_tilt_deg", 15.0)),
            point_clouds=tier1_point_clouds,
            job_frames=range(start_frame, stop_frame + 1),
            calibration=tier1_calib,
            coord_preset=coord_conv.preset,
        )
    skip_naive = tier1.superseded_sub_keys()

    raw_violations: dict[str, dict[str, Any]] = {}

    def _add_violation(
        *,
        category: str,
        legacy_code: str,
        severity: str,
        track_id: int | None,
        shape_id: int | None,
        frame: int,
        message: str,
        sub_key: str,
        pose: list[float] | None = None,
        frames: list[int] | None = None,
        params: Mapping[str, Any] | None = None,
        extra: Mapping[str, Any] | None = None,
        ref_id_override: str | None = None,
    ):
        if sub_key in skip_naive and not (extra and extra.get("source") == "tier1"):
            return
        if legacy_code.startswith("FMT-") or legacy_code in ("EXI-MISS", "EXI-DUP", "EXI-EXTRA"):
            code = legacy_code
        elif use_simplified:
            code = category
        else:
            code = legacy_code
        ref_id = ref_id_override or (
            f"t{track_id}"
            if track_id is not None
            else (f"s{shape_id}" if shape_id is not None else f"f{frame}")
        )
        ref_key = f"auto:{code}:{ref_id}:{sub_key}"
        group_key = f"{ref_key}"
        merged_params = dict(params) if params else {}
        if code != legacy_code and legacy_code:
            merged_params.setdefault("sub_code", legacy_code)
        if group_key not in raw_violations:
            pos_16 = encode_3d_position(pose, track_id=track_id, shape_id=shape_id)
            raw_violations[group_key] = {
                "category": category,
                "code": code,
                "legacy_code": legacy_code,
                "severity": severity,
                "track_id": track_id,
                "shape_id": shape_id,
                "frame": frame,
                "frames": [frame],
                "message": message,
                "ref_key": ref_key,
                "position": pos_16,
                "params": merged_params,
                "source": "legacy",
                "proposal": None,
            }
            if extra:
                raw_violations[group_key].update(extra)
            if frames:
                fl = sorted({int(x) for x in frames})
                raw_violations[group_key]["frames"] = fl
                raw_violations[group_key]["frame"] = fl[0]
        else:
            raw_violations[group_key]["frames"].append(frame)
            if frame < raw_violations[group_key]["frame"]:
                raw_violations[group_key]["frame"] = frame
                if merged_params:
                    raw_violations[group_key]["params"] = merged_params
                if pose is not None and len(pose) >= 9:
                    raw_violations[group_key]["position"][:9] = [
                        round(float(v), 4) for v in pose[:9]
                    ]

    # Tier-1 engine findings (world-frame kinematics, heading inversion, dimension rigidity,
    # oriented duplicates, ID swaps, ...). Each carries the engine's autofix proposal, if any.
    sensor_note = (
        ""
        if tier1.engine.get("ego_covers_all_tracks")
        else " [sensor frame: no ego poses, not ego-compensated]"
    )
    for tv in tier1_bridge.invalid_cuboid_violations(tier1.skipped_tracks):
        tier1.violations.append(tv)
    for tv in tier1.violations:
        code_t = tv["legacy_code"]
        _add_violation(
            category=map_code_to_primary_category(code_t) or "E3",
            legacy_code=code_t,
            severity=tv["severity"],
            track_id=tv["track_id"],
            shape_id=None,
            frame=tv["frame"],
            frames=tv["frames"],
            message=tv["message"],
            sub_key=tv["sub_key"],
            pose=tv["pose"],
            params=tv.get("params"),
            ref_id_override=tv.get("ref_id"),
            extra={
                "source": "tier1",
                "proposal": tv["proposal"],
                "patch": tv.get("patch"),
                "rule_id": tv["rule_id"],
                "finding_type": tv["finding_type"],
                "route": tv["route"],
                "measurements": tv.get("measurements"),
                "thresholds": tv.get("thresholds"),
                "cloud_derived": bool(tv.get("cloud_derived")),
            },
        )

    # E1: Existence - Duplicates
    overlap_ratio = thresholds["overlap_radius_ratio"]
    for f, items in frame_cuboids.items():
        pose_by_id = dict(items)
        for ov_tid, (other_tid, dist_m) in compute_spatial_frame_overlap_details(
            items, overlap_ratio
        ).items():
            is_trk = ov_tid in track_poses
            pose = track_poses[ov_tid].get(f) if is_trk else pose_by_id.get(ov_tid)
            dims_str = (
                f"{pose[6]:.2f}x{pose[7]:.2f}x{pose[8]:.2f}m"
                if pose and len(pose) >= 9
                else None
            )
            _add_violation(
                category="E1",
                legacy_code="EXI-DUP",
                severity="major",
                track_id=ov_tid if is_trk else None,
                shape_id=None if is_trk else ov_tid,
                frame=f,
                message=(
                    f"Duplicate or overlapping 3D cuboid with #{other_tid} "
                    f"(center dist {dist_m:.2f}m) on frame {f}"
                ),
                sub_key="dup",
                pose=pose,
                params={
                    "overlap_with": f"#{other_tid}",
                    "center_dist_m": f"{dist_m:.2f}m",
                    "overlap_ratio_thr": f"{overlap_ratio:.2f}",
                    "dims": dims_str,
                },
            )

    # E1: Existence - Phantom Box
    if enable_min_points and pcd_cuboid_counts:
        for tid, poses in track_poses.items():
            consecutive_empty = 0
            empty_start_frame: int | None = None
            for f in sorted(poses.keys()):
                pose = poses[f]
                dist = math.hypot(pose[0], pose[1])
                if dist > pt_max_dist:
                    consecutive_empty = 0
                    empty_start_frame = None
                    continue
                cnt = pcd_cuboid_counts.get(f, {}).get(tid, -1)
                if cnt >= 0 and cnt < min_pts_in_box:
                    consecutive_empty += 1
                    if empty_start_frame is None:
                        empty_start_frame = f
                    if consecutive_empty > max_empty_hold:
                        _add_violation(
                            category="E1",
                            legacy_code="EXI-EXTRA",
                            severity="major",
                            track_id=tid,
                            shape_id=None,
                            frame=empty_start_frame,
                            message=(
                                f"Phantom cuboid: object has {cnt} < {min_pts_in_box} points "
                                f"for {consecutive_empty} frames (frames {empty_start_frame}..{f})"
                            ),
                            sub_key="phantom",
                            pose=poses.get(empty_start_frame, pose),
                            params={
                                "points_in_box": cnt,
                                "min_points": min_pts_in_box,
                                "empty_frames": consecutive_empty,
                                "max_hold_frames": max_empty_hold,
                                "range_m": f"{dist:.1f}m",
                            },
                        )
                else:
                    consecutive_empty = 0
                    empty_start_frame = None

    enable_attr_checks = bool(thresholds.get("enable_attribute_checks", True))
    req_attrs_cfg = thresholds.get("required_attributes") or {}

    # Track & Geometry Checks (E2, E3, E4, E5, E6)
    for tid, poses in track_poses.items():
        if not poses:
            continue
        info = track_meta[tid]
        label_key = info["label_key"]
        sorted_frames = sorted(poses.keys())
        first_f = sorted_frames[0]
        first_pose = poses[first_f]

        # E2: Incorrect Class
        if (
            enforce_valid_classes
            and bool(valid_class_set)
            and label_key not in valid_class_set
        ):
            _add_violation(
                category="E2",
                legacy_code="CLS-LABEL",
                severity="major",
                track_id=tid,
                shape_id=None,
                frame=first_f,
                message=f"Unknown class {info['name']!r}; expected one of {sorted(valid_class_set)}",
                sub_key="invalid_cls",
                pose=first_pose,
                params={
                    "actual_class": info["name"],
                    "dims": f"{first_pose[6]:.2f}x{first_pose[7]:.2f}x{first_pose[8]:.2f}m",
                },
            )

        class_req_attrs: list[str] = []
        if enable_attr_checks and isinstance(req_attrs_cfg, Mapping):
            raw_cls_req = req_attrs_cfg.get(label_key) or req_attrs_cfg.get("*") or []
            if isinstance(raw_cls_req, (list, tuple, set)):
                class_req_attrs = [str(a).strip().lower() for a in raw_cls_req if str(a).strip()]

        dxs = [p[6] for p in poses.values() if p[6] > 0]
        dys = [p[7] for p in poses.values() if p[7] > 0]
        dzs = [p[8] for p in poses.values() if p[8] > 0]
        med_dx = statistics.median(dxs) if dxs else 1.0
        med_dy = statistics.median(dys) if dys else 1.0
        med_dz = statistics.median(dzs) if dzs else 1.0

        bounds = bounds_map.get(label_key) if use_size_bounds else None
        aspect_bounds = aspect_priors.get(label_key)
        volume_bounds = volume_priors.get(label_key)
        height_ratio_bounds = height_ratio_priors.get(label_key)

        prev_f: int | None = None
        prev_yaw: float | None = None
        prev_pos: list[float] | None = None
        kf_set = track_keyframes.get(tid) or {first_f}

        for f in sorted_frames:
            pose = poses[f]
            x, y, z, rx, ry, rz, dx, dy, dz = pose
            is_kf = f in kf_set

            # E3: Dimension priors (evaluated at keyframes)
            if is_kf and bounds is not None:
                (min_l, max_l), (min_w, max_w), (min_h, max_h) = bounds
                length = max(dx, dy)
                width = min(dx, dy)
                viol_axes: list[str] = []
                axis_keys: list[str] = []
                viol_phrases: list[str] = []
                size_params: dict[str, Any] = {
                    "class": info["name"],
                    "L": f"{length:.2f}m",
                    "W": f"{width:.2f}m",
                    "H": f"{dz:.2f}m",
                }
                if length < min_l:
                    viol_axes.append("L(undersize)")
                    axis_keys.append("L")
                    viol_phrases.append(f"L is too low ({length:.2f}m < min {min_l:.2f}m)")
                    size_params["prior_L"] = f"{min_l:.2f}..{max_l:.2f}m"
                    size_params["target_L"] = f"{min_l:.2f}m"
                elif length > max_l:
                    viol_axes.append("L(oversize)")
                    axis_keys.append("L")
                    viol_phrases.append(f"L is too high ({length:.2f}m > max {max_l:.2f}m)")
                    size_params["prior_L"] = f"{min_l:.2f}..{max_l:.2f}m"
                    size_params["target_L"] = f"{max_l:.2f}m"
                if width < min_w:
                    viol_axes.append("W(undersize)")
                    axis_keys.append("W")
                    viol_phrases.append(f"W is too low ({width:.2f}m < min {min_w:.2f}m)")
                    size_params["prior_W"] = f"{min_w:.2f}..{max_w:.2f}m"
                    size_params["target_W"] = f"{min_w:.2f}m"
                elif width > max_w:
                    viol_axes.append("W(oversize)")
                    axis_keys.append("W")
                    viol_phrases.append(f"W is too high ({width:.2f}m > max {max_w:.2f}m)")
                    size_params["prior_W"] = f"{min_w:.2f}..{max_w:.2f}m"
                    size_params["target_W"] = f"{max_w:.2f}m"
                if dz < min_h:
                    viol_axes.append("H(undersize)")
                    axis_keys.append("H")
                    viol_phrases.append(f"H is too low ({dz:.2f}m < min {min_h:.2f}m)")
                    size_params["prior_H"] = f"{min_h:.2f}..{max_h:.2f}m"
                    size_params["target_H"] = f"{min_h:.2f}m"
                elif dz > max_h:
                    viol_axes.append("H(oversize)")
                    axis_keys.append("H")
                    viol_phrases.append(f"H is too high ({dz:.2f}m > max {max_h:.2f}m)")
                    size_params["prior_H"] = f"{min_h:.2f}..{max_h:.2f}m"
                    size_params["target_H"] = f"{max_h:.2f}m"
                if viol_axes:
                    size_params["axes"] = ",".join(axis_keys)
                    size_params["violated"] = ",".join(viol_axes)
                    _add_violation(
                        category="E3",
                        legacy_code="GEO-SIZE",
                        severity="major",
                        track_id=tid,
                        shape_id=None,
                        frame=f,
                        message=(
                            f"Box {', '.join(viol_phrases)} for {info['name']} "
                            f"(L={length:.2f}m, W={width:.2f}m, H={dz:.2f}m)"
                        ),
                        sub_key="size_bounds",
                        pose=pose,
                        params=size_params,
                    )

            # E3: Vehicle forward-axis convention (QĐ-010: forward length >= lateral width)
            fwd_len = dy if coord_conv.forward_axis == "+Y" else dx
            lat_wid = dx if coord_conv.forward_axis == "+Y" else dy
            if (
                is_kf
                and enforce_fwd_axis
                and label_key in vehicle_classes
                and fwd_len < (lat_wid - 0.05)
            ):
                _add_violation(
                    category="E3",
                    legacy_code="GEO-HDG",
                    severity="major",
                    track_id=tid,
                    shape_id=None,
                    frame=f,
                    message=(
                        f"Vehicle orientation violation: forward length ({fwd_len:.2f}m) < "
                        f"lateral width ({lat_wid:.2f}m) [QĐ-010]"
                    ),
                    sub_key="x_forward",
                    pose=pose,
                    params={
                        "class": info["name"],
                        "dx": f"{dx:.2f}m",
                        "dy": f"{dy:.2f}m",
                        "yaw_deg": f"{math.degrees(rz):.1f}deg",
                        "rule": "QD-010",
                    },
                )

            # E3: Elevation Z (suppressed in uncalibrated / unknown sensor elevation datasets)
            if allow_sensor_z_bounds and (z < min_z or z > max_z):
                z_bot = z - 0.5 * dz
                _add_violation(
                    category="E3",
                    legacy_code="GEO-GND",
                    severity="major",
                    track_id=tid,
                    shape_id=None,
                    frame=f,
                    message=f"Z elevation {z:.2f}m (bottom {z_bot:.2f}m) outside permitted [{min_z:.1f}..{max_z:.1f}m]",
                    sub_key="z_range",
                    pose=pose,
                    params={
                        "cz": f"{z:.2f}m",
                        "z_bottom": f"{z_bot:.2f}m",
                        "dz": f"{dz:.2f}m",
                        "z_bounds": f"{min_z:.1f}..{max_z:.1f}m",
                        "state": "sunk" if z < min_z else "floating",
                    },
                )

            # E3: Max distance
            range_xy = math.hypot(x, y)
            if range_xy > max_dist:
                _add_violation(
                    category="E3",
                    legacy_code="GEO-POS",
                    severity="major",
                    track_id=tid,
                    shape_id=None,
                    frame=f,
                    message=f"Cuboid distance {range_xy:.1f}m exceeds max permitted range {max_dist:.1f}m",
                    sub_key="max_dist",
                    pose=pose,
                    params={
                        "cx": f"{x:.2f}m",
                        "cy": f"{y:.2f}m",
                        "cz": f"{z:.2f}m",
                        "range_m": f"{range_xy:.1f}m",
                        "max_distance_m": f"{max_dist:.1f}m",
                    },
                )

            # E3: Pitch/roll tilt
            tilt_rad = math.hypot(rx, ry)
            if is_kf and tilt_rad > max_tilt_rad:
                max_tilt_deg_val = float(thresholds.get("max_tilt_deg", 15.0))
                _add_violation(
                    category="E3",
                    legacy_code="GEO-TILT",
                    severity="minor",
                    track_id=tid,
                    shape_id=None,
                    frame=f,
                    message=f"Excessive cuboid tilt: pitch/roll {math.degrees(tilt_rad):.1f}° exceeds {max_tilt_deg_val:.0f}°",
                    sub_key="tilt",
                    pose=pose,
                    params={
                        "roll_deg": f"{math.degrees(rx):.1f}deg",
                        "pitch_deg": f"{math.degrees(ry):.1f}deg",
                        "tilt_deg": f"{math.degrees(tilt_rad):.1f}deg",
                        "max_tilt_deg": f"{max_tilt_deg_val:.1f}deg",
                    },
                )

            # E5: Aspect Ratio (L / W)
            if is_kf and aspect_bounds is not None and min(dx, dy) > 0.05:
                ratio = max(dx, dy) / min(dx, dy)
                if ratio < aspect_bounds[0] or ratio > aspect_bounds[1]:
                    _add_violation(
                        category="E5",
                        legacy_code="GEO-FIT",
                        severity="major",
                        track_id=tid,
                        shape_id=None,
                        frame=f,
                        message=f"Aspect ratio L/W = {ratio:.2f} outside permitted {info['name']} range [{aspect_bounds[0]:.2f}..{aspect_bounds[1]:.2f}]",
                        sub_key="aspect_ratio",
                        pose=pose,
                        params={
                            "class": info["name"],
                            "aspect_lw": f"{ratio:.2f}",
                            "prior_lw": f"{aspect_bounds[0]:.2f}..{aspect_bounds[1]:.2f}",
                            "dims": f"{dx:.2f}x{dy:.2f}x{dz:.2f}m",
                        },
                    )

            # E3: Volume prior (catches boxes whose individual sides pass but whose size is absurd)
            vol = continuity_checks.cuboid_volume(dx, dy, dz)
            if is_kf and volume_bounds is not None and continuity_checks.range_violation(
                vol, volume_bounds
            ):
                _add_violation(
                    category="E3",
                    legacy_code="GEO-SIZE",
                    severity="major",
                    track_id=tid,
                    shape_id=None,
                    frame=f,
                    message=f"Cuboid volume {vol:.1f}m3 outside permitted {info['name']} range [{volume_bounds[0]:.1f}..{volume_bounds[1]:.1f}]m3",
                    sub_key="volume_prior",
                    pose=pose,
                    params={
                        "class": info["name"],
                        "vol": f"{vol:.2f}m3",
                        "prior_vol": f"{volume_bounds[0]:.1f}..{volume_bounds[1]:.1f}m3",
                        "dims": f"{dx:.2f}x{dy:.2f}x{dz:.2f}m",
                    },
                )

            # E5: Height / width ratio (flat or tower-like boxes for the class)
            hw = continuity_checks.height_over_width(dx, dy, dz)
            if is_kf and height_ratio_bounds is not None and continuity_checks.range_violation(
                hw, height_ratio_bounds
            ):
                _add_violation(
                    category="E5",
                    legacy_code="GEO-FIT",
                    severity="major",
                    track_id=tid,
                    shape_id=None,
                    frame=f,
                    message=f"Height/width ratio {hw:.2f} outside permitted {info['name']} range [{height_ratio_bounds[0]:.2f}..{height_ratio_bounds[1]:.2f}]",
                    sub_key="height_ratio",
                    pose=pose,
                    params={
                        "class": info["name"],
                        "hw_ratio": f"{hw:.2f}",
                        "prior_hw": f"{height_ratio_bounds[0]:.2f}..{height_ratio_bounds[1]:.2f}",
                        "dims": f"{dx:.2f}x{dy:.2f}x{dz:.2f}m",
                    },
                )

            # E6: Sudden dimension change within track (evaluated at keyframes)
            pct_dx = abs(dx - med_dx) / max(med_dx, 1e-3)
            pct_dy = abs(dy - med_dy) / max(med_dy, 1e-3)
            pct_dz = abs(dz - med_dz) / max(med_dz, 1e-3)
            if is_kf and (pct_dx > scale_tol or pct_dy > scale_tol or pct_dz > scale_tol):
                drifted_axes = [
                    ax
                    for ax, p_val in (("dx", pct_dx), ("dy", pct_dy), ("dz", pct_dz))
                    if p_val > scale_tol
                ]
                max_drift_pct = max(pct_dx, pct_dy, pct_dz) * 100.0
                _add_violation(
                    category="E6",
                    legacy_code="TRK-SIZE",
                    severity="major",
                    track_id=tid,
                    shape_id=None,
                    frame=f,
                    message=f"Track scale jitter: frame dimensions {dx:.2f}x{dy:.2f}x{dz:.2f}m deviate {max_drift_pct:.1f}% (>{thresholds['scale_tolerance_pct']:.0f}%) from track median {med_dx:.2f}x{med_dy:.2f}x{med_dz:.2f}m",
                    sub_key="scale_jitter",
                    pose=pose,
                    params={
                        "dims": f"{dx:.2f}x{dy:.2f}x{dz:.2f}m",
                        "median_dims": f"{med_dx:.2f}x{med_dy:.2f}x{med_dz:.2f}m",
                        "drift_pct": f"{max_drift_pct:.1f}%",
                        "tol_pct": f"{thresholds['scale_tolerance_pct']:.1f}%",
                        "axes": ",".join(drifted_axes),
                    },
                )

            # E6: Temporal step & yaw continuity (dt_frames-scaled; suppressed in uncalibrated mode)
            if allow_sensor_jumps and prev_f is not None and prev_pos is not None and (f - prev_f) <= 10:
                dt_f = max(1, f - prev_f)
                eff_max_step = max_step_m * dt_f
                step_dist = math.hypot(
                    x - prev_pos[0], y - prev_pos[1], z - prev_pos[2]
                )
                if step_dist > eff_max_step:
                    _add_violation(
                        category="E6",
                        legacy_code="TRK-JUMP",
                        severity="major",
                        track_id=tid,
                        shape_id=None,
                        frame=f,
                        message=f"Temporal position jump: track moved {step_dist:.2f}m in {dt_f} frames (exceeds {eff_max_step:.1f}m threshold){sensor_note}",
                        sub_key="step_jump",
                        pose=pose,
                        params={
                            "step_m": f"{step_dist:.2f}m",
                            "dt_frames": dt_f,
                            "max_step_m": f"{eff_max_step:.1f}m",
                        },
                    )

                if prev_yaw is not None:
                    eff_max_yaw = max_yaw_rad * min(3, dt_f)
                    yaw_diff = abs(normalize_angle(rz - prev_yaw))
                    if yaw_diff > eff_max_yaw:
                        _add_violation(
                            category="E6",
                            legacy_code="TRK-JUMP",
                            severity="major",
                            track_id=tid,
                            shape_id=None,
                            frame=f,
                            message=f"Keyframe yaw jump: heading changed {math.degrees(yaw_diff):.1f}° in {dt_f} frames (exceeds {math.degrees(eff_max_yaw):.0f}° threshold){sensor_note}",
                            sub_key="yaw_jump",
                            pose=pose,
                            params={
                                "yaw_delta_deg": f"{math.degrees(yaw_diff):.1f}deg",
                                "yaw_deg": f"{math.degrees(rz):.1f}deg",
                                "dt_frames": dt_f,
                                "max_yaw_deg": f"{math.degrees(eff_max_yaw):.1f}deg",
                            },
                        )

            prev_f = f
            prev_yaw = rz
            prev_pos = [x, y, z]

            # E4: Required Attributes Evaluation (evaluated at keyframes)
            effective_attrs = dict(track_attrs.get(tid, {}))
            effective_attrs.update(shape_attrs.get(tid, {}).get(f, {}))
            if is_kf and class_req_attrs:
                for req_attr in class_req_attrs:
                    val = effective_attrs.get(req_attr)
                    if val is None or val == "":
                        _add_violation(
                            category="E4",
                            legacy_code="CLS-ATTR",
                            severity="minor",
                            track_id=tid,
                            shape_id=None,
                            frame=f,
                            message=f"Missing required attribute {req_attr!r} on {info['name']} (frame {f})",
                            sub_key=f"missing_attr_{req_attr}",
                            pose=pose,
                            params={
                                "class": info["name"],
                                "attr": req_attr,
                                "actual": "empty",
                                "required": "non-empty",
                            },
                        )

            # E5: Declarative Rules Evaluation
            box_points = pcd_cuboid_counts.get(f, {}).get(tid, 999)

            for rule in validation_rules:
                if not rule.get("enabled", True):
                    continue
                when = rule.get("when", {})
                req = rule.get("require", {})
                rule_id = rule.get("id", "rule")
                rule_desc = rule.get("description", "Rule / Logic Violation")
                rule_code = rule.get("code", "E5")
                rule_sev = rule.get("severity", "major")

                matched = True
                if "classes" in when:
                    target_classes = [str(c).strip().lower() for c in when["classes"]]
                    if label_key not in target_classes:
                        matched = False
                if matched and "min_height" in when and dz < float(when["min_height"]):
                    matched = False
                if matched and "max_height" in when and dz > float(when["max_height"]):
                    matched = False
                if (
                    matched
                    and "min_length" in when
                    and max(dx, dy) < float(when["min_length"])
                ):
                    matched = False
                if (
                    matched
                    and "max_length" in when
                    and max(dx, dy) > float(when["max_length"])
                ):
                    matched = False
                if (
                    matched
                    and "max_points_in_box" in when
                    and box_points > int(when["max_points_in_box"])
                ):
                    matched = False
                if matched and "nearby_classes" in when:
                    nearby_target_classes = {
                        str(c).strip().lower() for c in when["nearby_classes"]
                    }
                    max_near_dist = float(when.get("nearby_max_distance_m", 1.5))
                    found_near = False
                    for other_tid, other_pose in frame_cuboids.get(f, []):
                        if other_tid == tid:
                            continue
                        other_cls = track_meta.get(other_tid, {}).get("label_key", "")
                        if (
                            other_cls in nearby_target_classes
                            and math.hypot(other_pose[0] - x, other_pose[1] - y)
                            <= max_near_dist
                        ):
                            found_near = True
                            break
                    if not found_near:
                        matched = False

                if not matched:
                    continue

                violated_reasons: list[str] = []
                if "max_height" in req and dz > float(req["max_height"]):
                    violated_reasons.append(f"H={dz:.2f}m>{float(req['max_height']):.2f}m")
                if "max_length" in req and max(dx, dy) > float(req["max_length"]):
                    violated_reasons.append(f"L={max(dx, dy):.2f}m>{float(req['max_length']):.2f}m")
                if "attribute_in" in req:
                    for attr_name, allowed_vals in req["attribute_in"].items():
                        norm_attr = str(attr_name).strip().lower()
                        norm_allowed = [str(v).strip().lower() for v in allowed_vals]
                        val = effective_attrs.get(norm_attr)
                        if val is None:
                            if req.get("strict_schema", False):
                                violated_reasons.append(f"{norm_attr}:missing")
                        elif val.lower() not in norm_allowed:
                            violated_reasons.append(
                                f"{norm_attr}:{val} not in [{','.join(norm_allowed[:4])}]"
                            )
                if "attribute_not_in" in req:
                    for attr_name, forbidden_vals in req["attribute_not_in"].items():
                        norm_attr = str(attr_name).strip().lower()
                        norm_forbidden = [
                            str(v).strip().lower() for v in forbidden_vals
                        ]
                        val = effective_attrs.get(norm_attr)
                        if val is not None and val.lower() in norm_forbidden:
                            violated_reasons.append(f"{norm_attr}:{val} forbidden")

                if violated_reasons:
                    _add_violation(
                        category=map_code_to_primary_category(rule_code) or "E5",
                        legacy_code=rule_code,
                        severity=rule_sev,
                        track_id=tid,
                        shape_id=None,
                        frame=f,
                        message=f"{rule_desc} on frame {f} ({', '.join(violated_reasons)})",
                        sub_key=rule_id,
                        pose=pose,
                        params={
                            "rule": rule_id,
                            "class": info["name"],
                            "violated": ",".join(violated_reasons),
                            "dims": f"{dx:.2f}x{dy:.2f}x{dz:.2f}m",
                        },
                    )

    # Single-frame cuboid geometry checks (size_bounds, x_forward, z_range, max_dist, tilt)
    for sid, s_name, s_lkey, sf, spose in single_shapes_meta:
        sx, sy, sz, srx, sry, srz, sdx, sdy, sdz = spose
        s_bounds = bounds_map.get(s_lkey) if use_size_bounds else None
        if s_bounds is not None:
            (min_l, max_l), (min_w, max_w), (min_h, max_h) = s_bounds
            slength = max(sdx, sdy)
            swidth = min(sdx, sdy)
            sv_axes: list[str] = []
            sa_keys: list[str] = []
            sv_phrases: list[str] = []
            s_params: dict[str, Any] = {
                "class": s_name,
                "L": f"{slength:.2f}m",
                "W": f"{swidth:.2f}m",
                "H": f"{sdz:.2f}m",
            }
            if slength < min_l:
                sv_axes.append("L(undersize)")
                sa_keys.append("L")
                sv_phrases.append(f"L is too low ({slength:.2f}m < min {min_l:.2f}m)")
                s_params["prior_L"] = f"{min_l:.2f}..{max_l:.2f}m"
                s_params["target_L"] = f"{min_l:.2f}m"
            elif slength > max_l:
                sv_axes.append("L(oversize)")
                sa_keys.append("L")
                sv_phrases.append(f"L is too high ({slength:.2f}m > max {max_l:.2f}m)")
                s_params["prior_L"] = f"{min_l:.2f}..{max_l:.2f}m"
                s_params["target_L"] = f"{max_l:.2f}m"
            if swidth < min_w:
                sv_axes.append("W(undersize)")
                sa_keys.append("W")
                sv_phrases.append(f"W is too low ({swidth:.2f}m < min {min_w:.2f}m)")
                s_params["prior_W"] = f"{min_w:.2f}..{max_w:.2f}m"
                s_params["target_W"] = f"{min_w:.2f}m"
            elif swidth > max_w:
                sv_axes.append("W(oversize)")
                sa_keys.append("W")
                sv_phrases.append(f"W is too high ({swidth:.2f}m > max {max_w:.2f}m)")
                s_params["prior_W"] = f"{min_w:.2f}..{max_w:.2f}m"
                s_params["target_W"] = f"{max_w:.2f}m"
            if sdz < min_h:
                sv_axes.append("H(undersize)")
                sa_keys.append("H")
                sv_phrases.append(f"H is too low ({sdz:.2f}m < min {min_h:.2f}m)")
                s_params["prior_H"] = f"{min_h:.2f}..{max_h:.2f}m"
                s_params["target_H"] = f"{min_h:.2f}m"
            elif sdz > max_h:
                sv_axes.append("H(oversize)")
                sa_keys.append("H")
                sv_phrases.append(f"H is too high ({sdz:.2f}m > max {max_h:.2f}m)")
                s_params["prior_H"] = f"{min_h:.2f}..{max_h:.2f}m"
                s_params["target_H"] = f"{max_h:.2f}m"
            if sv_axes:
                s_params["axes"] = ",".join(sa_keys)
                s_params["violated"] = ",".join(sv_axes)
                _add_violation(
                    category="E3",
                    legacy_code="GEO-SIZE",
                    severity="major",
                    track_id=None,
                    shape_id=sid,
                    frame=sf,
                    message=(
                        f"Box {', '.join(sv_phrases)} for {s_name} "
                        f"(L={slength:.2f}m, W={swidth:.2f}m, H={sdz:.2f}m)"
                    ),
                    sub_key="size_bounds",
                    pose=spose,
                    params=s_params,
                )
        sfwd = sdy if coord_conv.forward_axis == "+Y" else sdx
        slat = sdx if coord_conv.forward_axis == "+Y" else sdy
        if enforce_fwd_axis and s_lkey in vehicle_classes and sfwd < (slat - 0.05):
            _add_violation(
                category="E3",
                legacy_code="GEO-HDG",
                severity="major",
                track_id=None,
                shape_id=sid,
                frame=sf,
                message=f"Vehicle orientation violation: forward length ({sfwd:.2f}m) < lateral width ({slat:.2f}m) [QĐ-010]",
                sub_key="x_forward",
                pose=spose,
                params={"class": s_name, "dx": f"{sdx:.2f}m", "dy": f"{sdy:.2f}m", "yaw_deg": f"{math.degrees(srz):.1f}deg", "rule": "QD-010"},
            )
        if allow_sensor_z_bounds and (sz < min_z or sz > max_z):
            sz_bot = sz - 0.5 * sdz
            _add_violation(
                category="E3",
                legacy_code="GEO-GND",
                severity="major",
                track_id=None,
                shape_id=sid,
                frame=sf,
                message=f"Z elevation {sz:.2f}m (bottom {sz_bot:.2f}m) outside permitted [{min_z:.1f}..{max_z:.1f}m]",
                sub_key="z_range",
                pose=spose,
                params={"cz": f"{sz:.2f}m", "z_bottom": f"{sz_bot:.2f}m", "dz": f"{sdz:.2f}m", "z_bounds": f"{min_z:.1f}..{max_z:.1f}m", "state": "sunk" if sz < min_z else "floating"},
            )
        s_range_xy = math.hypot(sx, sy)
        if s_range_xy > max_dist:
            _add_violation(
                category="E3",
                legacy_code="GEO-POS",
                severity="major",
                track_id=None,
                shape_id=sid,
                frame=sf,
                message=f"Cuboid distance {s_range_xy:.1f}m exceeds max permitted range {max_dist:.1f}m",
                sub_key="max_dist",
                pose=spose,
                params={"cx": f"{sx:.2f}m", "cy": f"{sy:.2f}m", "cz": f"{sz:.2f}m", "range_m": f"{s_range_xy:.1f}m", "max_distance_m": f"{max_dist:.1f}m"},
            )
        s_tilt_rad = math.hypot(srx, sry)
        if s_tilt_rad > max_tilt_rad:
            max_tilt_deg_val = float(thresholds.get("max_tilt_deg", 15.0))
            _add_violation(
                category="E3",
                legacy_code="GEO-TILT",
                severity="minor",
                track_id=None,
                shape_id=sid,
                frame=sf,
                message=f"Excessive cuboid tilt: pitch/roll {math.degrees(s_tilt_rad):.1f}° exceeds {max_tilt_deg_val:.0f}°",
                sub_key="tilt",
                pose=spose,
                params={"roll_deg": f"{math.degrees(srx):.1f}deg", "pitch_deg": f"{math.degrees(sry):.1f}deg", "tilt_deg": f"{math.degrees(s_tilt_rad):.1f}deg", "max_tilt_deg": f"{max_tilt_deg_val:.1f}deg"},
            )

    # E6: Track continuity (same id blinking out, one object split over two ids, keyframe yaw jumps).
    # Works on keyframes, not interpolated poses, so it sees what the per-frame checks cannot.
    if enable_continuity:
        cont_findings: list[Any] = []
        for row in tier1_rows:
            shapes_row = row["shapes"]
            cont_findings += continuity_checks.find_track_interruptions(
                row["id"],
                row["label"],
                shapes_row,
                max_gap_frames=max_gap_frames,
                link_distance_m=link_dist_m,
            )
            cont_findings += continuity_checks.find_keyframe_yaw_jumps(
                row["id"],
                shapes_row,
                max_yaw_deg=float(thresholds["max_yaw_jump_deg"]),
                max_span=kf_yaw_span,
            )
        cont_findings += continuity_checks.find_track_fragments(
            tier1_rows, max_gap_frames=max_gap_frames, link_distance_m=link_dist_m
        )
        for cf in cont_findings:
            cf_params: dict[str, Any] = {}
            for mk, mv in (cf.measurements or {}).items():
                if len(cf_params) >= 5:
                    break
                if isinstance(mv, float):
                    cf_params[str(mk)] = round(mv, 2)
                elif isinstance(mv, (int, str)):
                    cf_params[str(mk)] = mv
            if cf.kind == "keyframe_yaw":
                cf_params["max_yaw_deg"] = f"{float(thresholds['max_yaw_jump_deg']):.1f}deg"
            else:
                cf_params["max_gap_frames"] = max_gap_frames
                cf_params["link_dist_m"] = f"{link_dist_m:.1f}m"
            _add_violation(
                category="E6",
                legacy_code="TRK-JUMP" if cf.kind == "keyframe_yaw" else "TRK-FRAG",
                severity=cf.severity,
                track_id=cf.track_id,
                shape_id=None,
                frame=cf.frames[0],
                frames=list(cf.frames),
                message=f"{cf.message}. Recommended: {cf.recommendation}",
                sub_key=cf.sub_key,
                pose=cf.pose,
                params=cf_params,
                ref_id_override=cf.ref_id,
                extra={
                    "recommendation": {
                        "text": cf.recommendation,
                        "frames": list(cf.frames),
                        "measurements": cf.measurements,
                    }
                },
            )

    # E1: Pre-label S0 -> S1 "Delete-to-Pass" anti-gaming detection
    s0_deletion_ran = False
    if (
        isinstance(job_id, int)
        and job_id > 0
        and bool(thresholds.get("enable_s0_deletion_check", True))
    ):
        try:
            s0_snap = snapshots.read_snapshot(int(job_id), "S0")
        except Exception:
            s0_snap = None
        s0_rows = (
            list(s0_snap.get("rows") or [])
            if isinstance(s0_snap, Mapping) and isinstance(s0_snap.get("rows"), Sequence)
            else []
        )
        if s0_rows:
            s0_deletion_ran = True
            s0_match_dist = float(thresholds.get("s0_deletion_match_distance_m", 3.0))
            for s0_viol in evaluate_s0_deleted_prelabels(
                s0_rows,
                frame_cuboids,
                start_frame=start_frame,
                stop_frame=stop_frame,
                use_simplified=use_simplified,
                match_distance_m=s0_match_dist,
            ):
                raw_violations[s0_viol["ref_key"]] = s0_viol

    violations_list = list(raw_violations.values())

    # Which checks actually ran. sync_job_auto_defects only treats a missing finding as "fixed"
    # when the check that produced it ran in this evaluation.
    legacy_ran = {"dup", "max_dist", "tilt", "scale_jitter"}
    if s0_deletion_ran:
        legacy_ran.add("s0_deleted")
    if allow_sensor_z_bounds:
        legacy_ran.add("z_range")
    if allow_sensor_jumps:
        legacy_ran |= {"step_jump", "yaw_jump"}
    if use_size_bounds:
        legacy_ran.add("size_bounds")
    if enforce_fwd_axis:
        legacy_ran.add("x_forward")
    if enforce_valid_classes and valid_class_set:
        legacy_ran.add("invalid_cls")
    if aspect_priors:
        legacy_ran.add("aspect_ratio")
    if volume_priors:
        legacy_ran.add("volume_prior")
    if height_ratio_priors:
        legacy_ran.add("height_ratio")
    if enable_continuity:
        legacy_ran |= {"track_gap", "track_fragment", "keyframe_yaw_jump"}
    if enable_min_points and pcd_cuboid_counts:
        legacy_ran.add("phantom")
    if enable_attr_checks and isinstance(req_attrs_cfg, Mapping) and req_attrs_cfg:
        for raw_list in req_attrs_cfg.values():
            if isinstance(raw_list, (list, tuple, set)):
                for attr_n in raw_list:
                    clean_a = str(attr_n).strip().lower()
                    if clean_a:
                        legacy_ran.add(f"missing_attr_{clean_a}")
    legacy_ran |= {
        str(r.get("id", "rule")) for r in validation_rules if r.get("enabled", True)
    }
    legacy_ran -= skip_naive
    evaluated_sub_keys = sorted(legacy_ran | tier1.evaluated_sub_keys())
    violations_by_cat: dict[str, int] = defaultdict(int)
    for v in violations_list:
        violations_by_cat[v["category"]] += 1

    flagged_tids = {v["track_id"] for v in violations_list if v["track_id"] is not None}
    qc_status = "REWORK" if violations_list else "PASS"

    has_ego = bool(tier1.engine.get("ego_poses"))
    ego_full = bool(tier1.engine.get("ego_covers_all_tracks"))
    has_clouds = bool(tier1.engine.get("point_clouds")) or bool(pcd_cuboid_counts)
    warnings_list = [axis_mismatch_warning] if axis_mismatch_warning else []
    capabilities = {
        "coord_preset": coord_conv.preset,
        "coord_preset_source": coord_conv.source,
        "forward_axis": coord_conv.forward_axis,
        "has_ego_poses": has_ego,
        "ego_covers_all_tracks": ego_full,
        "has_point_clouds": has_clouds,
        "tier1_clouds_active": bool(tier1.engine.get("point_clouds")),
        "world_kinematics": (
            "active" if ego_full else ("partial" if has_ego else "disabled_no_ego")
        ),
        "ground_contact": (
            "ring_calibrated"
            if (tier1.engine.get("point_clouds") and tier1_calib)
            else ("sensor_z_bounds" if allow_sensor_z_bounds else "disabled_uncalibrated")
        ),
        "heading_checks": (
            "world_velocity_and_lshape"
            if ego_full and tier1.engine.get("point_clouds")
            else (
                "world_velocity"
                if ego_full
                else ("aspect_only" if enforce_fwd_axis else "disabled_uncalibrated")
            )
        ),
        "warnings": warnings_list,
    }

    return {
        "job_id": job_id,
        "qc_status": qc_status,
        "total_tracks": len(track_meta),
        "flagged_tracks": len(flagged_tids),
        "violations_count": len(violations_list),
        "issues_by_category": {
            f"E{i}": violations_by_cat[f"E{i}"] for i in range(1, 7)
        },
        "violations": violations_list,
        "thresholds": thresholds,
        "evaluated_sub_keys": evaluated_sub_keys,
        "capabilities": capabilities,
        "engine": {
            **(tier1.engine or {}),
            "tier1_ok": tier1.ok,
            "tier1_error": tier1.error,
            "warnings": warnings_list,
            "not_evaluable": tier1.not_evaluable,
            "unmapped_finding_types": sorted(set(tier1.unmapped)),
            "superseded_legacy_checks": sorted(skip_naive),
            "cloud_frames": sorted(int(f) for f in (tier1_point_clouds or {})),
            "calibration": (
                {
                    "status": tier1_calib.get("status"),
                    "created": tier1_calib.get("created"),
                    "segment_id": (tier1_calib.get("provenance") or {}).get("segment_id"),
                    "n_tracks": (tier1_calib.get("provenance") or {}).get("n_tracks"),
                    "holdout": tier1_calib.get("holdout"),
                }
                if tier1_calib
                else None
            ),
            "not_covered": [
                "missed objects (EXI-MISS) without point clouds",
                "ground contact / floating (needs point clouds)",
                "bounding-box tightness and static yaw alignment (needs point clouds)",
                "class and attribute correctness against camera images",
            ]
            if not tier1.engine.get("point_clouds")
            else ["class and attribute correctness against camera images"],
        },
    }


def _load_sampled_point_clouds(
    task_data: Any,
    frames: list[int],
    frames_with_boxes: set[int],
    *,
    max_frames: int,
    block_len: int = tier1_calibration.DEFAULT_BLOCK_LEN,
    preloaded: Mapping[int, np.ndarray] | None = None,
) -> dict[int, np.ndarray] | None:
    """
    Loads at most `max_frames` point clouds as evenly placed blocks of `block_len` consecutive
    frames (tier1_calibration.plan_cloud_frames). Bounded on purpose: this runs inside a request.
    Consecutive blocks are required by missed-object discovery, which links clusters frame to
    frame (evenly spread single frames found 0 of 10 deleted cars). Frames without boxes are
    kept: a missed object is exactly a frame region with no box.
    """
    if task_data is None:
        return None
    try:
        raw_dir = os.path.join(str(task_data.get_data_dirname()), "raw")
        images_by_frame = {int(img.frame): str(img.path) for img in task_data.images.all()}
    except (AttributeError, OSError):
        return None
    candidates = [f for f in frames if f in images_by_frame]
    planned = tier1_calibration.plan_cloud_frames(
        candidates, frames_with_boxes, max_frames=max_frames, block_len=block_len
    )
    out: dict[int, np.ndarray] = {}
    for f in planned:
        if preloaded and f in preloaded:
            out[f] = preloaded[f]
            continue
        path = os.path.join(raw_dir, images_by_frame[f])
        if not os.path.isfile(path):
            continue
        try:
            pts = load_pcd_points(path)
        except (OSError, ValueError):
            continue
        if pts is not None and len(pts):
            out[f] = pts
    return out or None


# Legacy sub-keys renamed when Tier-1 replaced the check. Both sides are canonicalised to the
# Tier-1 name, so an issue filed by either version is recognised as the same defect.
REF_SUB_KEY_ALIASES: dict[str, str] = {
    "scale_jitter": "dimension_jitter",
    "x_forward": "qd010_axis_swap",
    "dup": "duplicate_cuboid",
    "tilt": "pitch_roll_tilt",
    "step_jump": "id_shift_teleportation",
    "yaw_jump": "angular_jerk_9dof",
}
MAX_NEW_AUTO_ISSUES_PER_RUN = 200
_SEVERITY_ORDER = {"critical": 0, "major": 1, "minor": 2}


def canonical_sub_key(sub_key: str) -> str:
    return REF_SUB_KEY_ALIASES.get(sub_key, sub_key)


def canonical_ref_key(ref_key: str) -> str:
    """`auto:{code}:{object}:{sub_key}` -> `{object}:{canonical sub_key}`.

    The code is dropped on purpose: a re-mapped taxonomy (e.g. QĐ-010 moving from GEO-HDG to
    GEO-SIZE) must not turn one defect into a new issue."""
    parts = ref_key.split(":")
    if len(parts) == 3 and parts[0] in ("auto", "preqc", "gt") and parts[1] == "s0_deleted":
        return f"{parts[2]}:s0_deleted"
    if len(parts) < 4 or parts[0] not in ("auto", "preqc", "gt"):
        return ref_key
    obj = parts[2]
    sub = ":".join(parts[3:])
    return f"{obj}:{canonical_sub_key(sub)}"


def _raw_sub_key(ref_key: str) -> str:
    parts = ref_key.split(":")
    if len(parts) == 3 and parts[0] in ("auto", "preqc", "gt") and parts[1] == "s0_deleted":
        return "s0_deleted"
    return ":".join(parts[3:]) if len(parts) >= 4 and parts[0] in ("auto", "preqc", "gt") else ref_key


def issue_canonical_ref(issue: Any, stored_ref: str) -> str:
    """Returns canonical ref for an issue, using its live bound object ID if available."""
    sub = canonical_sub_key(_raw_sub_key(stored_ref))
    if sub == "s0_deleted":
        return canonical_ref_key(stored_ref)
    tid, sid = decode_3d_binding(getattr(issue, "position", None))
    if tid is not None:
        return f"t{tid}:{sub}"
    if sid is not None:
        return f"s{sid}:{sub}"
    return canonical_ref_key(stored_ref)


_SEVERITY_RANK_UP = {"minor": 0, "major": 1, "critical": 2}
_UNRESOLVED = ("open", "unclear", "addressed")
# Engine finding types (lower-cased sub-keys) judged only on frames whose point cloud was loaded.
# Every sub-key whose finding can only come from loaded point clouds: engine cloud types plus the
# bridge's own ground-ring and missed-object checks.
CLOUD_SUB_KEYS = frozenset(t.lower() for t in tier1_bridge.CLOUD_OR_CAMERA_TYPES) | {
    tier1_bridge.MISSED_OBJECT_SUB_KEY,
    "ground_ring_floating",
    "ground_ring_penetration",
}


# Frame span of the defect, written into the first comment when the issue is filed. Issue
# positions cannot carry it (slots 12-15 must be 0 and are re-validated on every track rebind).
FRAMES_TAG_RE = re.compile(r"\[FRAMES:(\d+)-(\d+)\]")


def frames_tag(frames: Any) -> str:
    return format_frames_tag(frames)


def _existing_entry(
    item: tuple[Any, ...],
) -> tuple[Any, str, str, str | None, str | None, tuple[int, int] | None]:
    """``(issue, ref, status[, severity[, code[, span]]])`` -> 6-tuple, ``None`` for missing."""
    issue, ref, status = item[0], item[1], item[2]
    severity = item[3] if len(item) > 3 else None
    code = item[4] if len(item) > 4 else None
    span = item[5] if len(item) > 5 else None
    return issue, ref, status, severity, code, span


_WORKFLOW_MARKERS = (
    ADDRESSED_MARKER,
    REOPENED_MARKER,
    NOT_AN_ISSUE_MARKER,
    UNCLEAR_MARKER,
    "[RESOLVED]",
    "[QC-FIXED]",
)


def is_issue_disputed(issue: Any) -> bool:
    """True when an unresolved issue carries an active ``[ADDRESSED] Dispute`` comment (preserved across ``[UNCLEAR]``)."""
    if getattr(issue, "resolved", False):
        return False
    raw_comments = getattr(issue, "comments", None)
    if raw_comments is None:
        return False
    comments = list(raw_comments.all()) if hasattr(raw_comments, "all") else list(raw_comments)
    comments.sort(key=lambda c: getattr(c, "id", 0) or 0)
    disputed = False
    for c in comments:
        msg = (getattr(c, "message", "") or "").strip()
        if any(msg.startswith(m) for m in _WORKFLOW_MARKERS):
            if msg.startswith(ADDRESSED_MARKER):
                rest = msg[len(ADDRESSED_MARKER) :].strip()
                disputed = bool(re.match(r"^\[?dispute\]?(?:\b|:|$)", rest, re.IGNORECASE))
            elif msg.startswith(UNCLEAR_MARKER):
                continue
            else:
                disputed = False
    return disputed


def extract_violation_defect_type(viol: Mapping[str, Any]) -> str:
    """Returns the fine-grained defect type (e.g. `GEO-POS`, `EXI-EXTRA`) for per-type capping."""
    params = viol.get("params")
    if isinstance(params, Mapping):
        sub = str(params.get("sub_code") or "").strip().upper()
        if sub:
            return sub
    legacy = str(viol.get("legacy_code") or "").strip().upper()
    if legacy and not re.fullmatch(r"E[1-6]", legacy):
        return legacy
    return str(viol.get("code") or viol.get("category") or "UNKNOWN").strip().upper()


def extract_message_defect_type(message: str | None, fallback_code: str | None = None) -> str:
    """Extracts the fine-grained defect type (`sub_code` or primary `code`) from an issue comment."""
    msg = (message or "").strip()
    sub = str(parse_params_tag(msg).get("sub_code") or "").strip().upper()
    if sub:
        return sub
    m = ISSUE_PREFIX.match(msg)
    if m and m.group("code"):
        return str(m.group("code")).strip().upper()
    if fallback_code:
        return str(fallback_code).strip().upper()
    return "UNKNOWN"


def plan_auto_issue_sync(
    violations: list[dict[str, Any]],
    existing: list[tuple[Any, ...]],
    evaluated_sub_keys: set[str] | list[str],
    *,
    is_qc: bool,
    max_new: int = MAX_NEW_AUTO_ISSUES_PER_RUN,
    max_per_type: int | None = None,
    existing_type_counts: Mapping[str, int] | None = None,
    cloud_frames: Any = None,
    can_address: bool = True,
    pipeline_codes: set[str] | frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """
    Pure planning step of the auto-issue sync (no database).

    ``existing``: ``(issue, ref_key, status[, severity[, code]])`` for every auto-issue already
    on the job (``issue.frame`` is read when present).
    ``cloud_frames``: frames whose point cloud was loaded in this evaluation (None/empty = none).
    ``can_address``: whether this (non-QC) caller may post ``[ADDRESSED]`` at all.
    ``pipeline_codes``: taxonomy codes owned by the pipeline; annotators may never address them.

    Returns ``{"create", "escalated", "reopen", "fixed", "not_reevaluated",
    "not_addressable", "skipped_over_cap"}``.

    Rules:
      * one issue per defect (canonical ref), whichever version of the checker filed it;
      * a QC-dismissed (``not-an-issue``) defect is never re-filed;
      * a defect found again at a HIGHER severity than its unresolved issue supersedes it
        (the gate forbids editing severity: "resolve it and open a new issue instead");
        severity is never lowered automatically;
      * a missing finding counts as fixed only if its check ran in this evaluation, and for
        point-cloud checks only if the issue's frame had its cloud loaded;
      * annotator runs never address issues they are not allowed to address by hand;
      * at most ``max_new`` issues are created per run, most severe first (escalations are not
        capped: they replace an existing issue, they do not add one).
    """
    raw_evaluated = set(evaluated_sub_keys)
    loaded = {int(f) for f in (cloud_frames or [])}
    by_canon: dict[str, dict[str, Any]] = {}
    for v in violations:
        canon = canonical_ref_key(v["ref_key"])
        cur = by_canon.get(canon)
        if cur is None or _SEVERITY_RANK_UP.get(str(v.get("severity") or ""), 0) > _SEVERITY_RANK_UP.get(
            str(cur.get("severity") or ""), 0
        ):
            by_canon[canon] = v

    existing_by_canon: dict[
        str, list[tuple[Any, str, str | None, str | None, tuple[int, int] | None, str]]
    ] = defaultdict(list)
    for item in existing:
        issue, ref, status, severity, code, span = _existing_entry(item)
        existing_by_canon[issue_canonical_ref(issue, ref)].append(
            (issue, status, severity, code, span, _raw_sub_key(ref))
        )

    plan: dict[str, Any] = {
        "create": [], "escalated": [], "reopen": [], "fixed": [], "not_reevaluated": [],
        "not_addressable": [], "skipped_over_cap": 0,
    }

    to_create: list[dict[str, Any]] = []
    for canon, viol in by_canon.items():
        olds = existing_by_canon.get(canon)
        if not olds:
            to_create.append(viol)
            continue
        statuses = {st for _iss, st, _sev, _code, _span, _raw in olds}
        if "not-an-issue" in statuses or "prelabel-fp" in statuses:
            continue
        unresolved = [(iss, st, sev) for iss, st, sev, _code, _span, _raw in olds if st in _UNRESOLVED]
        if unresolved:
            known = [_SEVERITY_RANK_UP[sev] for _i, _s, sev in unresolved if sev in _SEVERITY_RANK_UP]
            new_rank = _SEVERITY_RANK_UP.get(str(viol.get("severity") or ""), -1)
            if known and new_rank > max(known):
                old_sev = max(
                    (sev for _i, _s, sev in unresolved if sev in _SEVERITY_RANK_UP),
                    key=lambda x: _SEVERITY_RANK_UP[x],
                )
                plan["escalated"].append(
                    {"old_issues": [iss for iss, _s, _v in unresolved], "violation": viol,
                     "from": old_sev, "to": viol.get("severity")}
                )
                continue
            if statuses & {"open", "unclear"}:
                continue  # already tracked at the same or higher severity
            for iss, st, _sev in unresolved:
                if st == "addressed" and not is_issue_disputed(iss):
                    plan["reopen"].append((iss, viol))
            continue
        # every earlier issue was resolved and the defect is back: file a fresh issue
        to_create.append(viol)

    to_create.sort(
        key=lambda v: (_SEVERITY_ORDER.get(str(v.get("severity") or "minor"), 3), int(v.get("frame") or 0))
    )
    if max_per_type is not None and max_per_type > 0:
        type_counts: dict[str, int] = defaultdict(int)
        if existing_type_counts is not None:
            for dt_key, dt_cnt in existing_type_counts.items():
                type_counts[str(dt_key).strip().upper()] += int(dt_cnt)
        else:
            for item in existing:
                iss, _ref, st, _sev, code_val, _span = _existing_entry(item)
                if st in _UNRESOLVED:
                    c0_msg = ""
                    comments_rel = getattr(iss, "comments", None)
                    if comments_rel is not None and hasattr(comments_rel, "all"):
                        c_list = list(comments_rel.all())
                        if c_list:
                            c0 = min(c_list, key=lambda c: getattr(c, "id", 0) or 0)
                            c0_msg = str(getattr(c0, "message", "") or "")
                    dt_key = extract_message_defect_type(c0_msg, fallback_code=code_val)
                    type_counts[dt_key] += 1

        filtered_create: list[dict[str, Any]] = []
        skipped_type_cap = 0
        for v in to_create:
            v_code = str(v.get("code") or "").strip().upper()
            v_type = extract_violation_defect_type(v)
            is_pipeline_hold = (
                v_code.startswith("FMT-")
                or v_type.startswith("FMT-")
                or v_code in pipeline_codes
                or v_type in pipeline_codes
            )
            if not is_pipeline_hold and type_counts[v_type] >= max_per_type:
                skipped_type_cap += 1
                continue
            type_counts[v_type] += 1
            filtered_create.append(v)
        plan["create"] = filtered_create[:max_new]
        plan["skipped_over_cap"] = skipped_type_cap + max(0, len(filtered_create) - max_new)
    else:
        plan["create"] = to_create[:max_new]
        plan["skipped_over_cap"] = max(0, len(to_create) - max_new)

    for canon, olds in existing_by_canon.items():
        if canon in by_canon:
            continue
        sub = canon.split(":", 1)[1] if ":" in canon else canon
        for iss, st, _sev, code, span, raw_sub in olds:
            if st not in ("open", "unclear"):
                continue
            # Only the check that filed the issue can verify the defect is gone. A renamed or
            # replacement check (legacy `dup` vs engine `duplicate_cuboid`) can differ in
            # sensitivity, so its silence is not proof. Live Job 15 showed exactly that.
            ran = raw_sub in raw_evaluated
            if ran and sub in CLOUD_SUB_KEYS:
                # Point-cloud checks only see loaded frames: the defect is verified gone only if
                # every frame it was found on was loaded. Issues filed before the span was
                # recorded fall back to their start frame.
                if span is not None:
                    ran = all(f in loaded for f in range(span[0], span[1] + 1))
                else:
                    frame = getattr(iss, "frame", None)
                    ran = frame is not None and int(frame) in loaded
            if not ran:
                plan["not_reevaluated"].append(iss)
            elif not is_qc and (not can_address or (code is not None and code in pipeline_codes)):
                plan["not_addressable"].append(iss)
            else:
                plan["fixed"].append(iss)
    return plan


def sync_job_auto_defects(
    job_id: int,
    user: Any,
    *,
    is_qc: bool,
    thresholds_override: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Idempotently syncs automated QC findings as root-cause CVAT Issues.
    Never alters annotations; respects QC-dismissed false alarms ([NOT-AN-ISSUE]);
    auto-resolves (QC) or marks [ADDRESSED] (assigned annotator) only when the check that found
    the defect ran again and no longer finds it. See ``plan_auto_issue_sync`` for the rules.
    """
    from cvat.apps.engine.models import Comment, Issue, Job

    job: Any = Job.objects.select_related("segment", "segment__task").get(id=job_id)
    eval_result = evaluate_job_qc_rules(job_id, thresholds_override=thresholds_override)
    violations = eval_result["violations"]

    existing: list[tuple[Any, ...]] = []
    existing_type_counts: dict[str, int] = defaultdict(int)
    manual_open_by_obj_code: dict[tuple[str, str], list[tuple[int, int, tuple[float, float] | None]]] = defaultdict(list)
    for iss in job.issues.prefetch_related("comments").all():
        comments = list(iss.comments.all())
        status = get_issue_resolution_status(resolved=bool(iss.resolved), comments=comments)
        first_comment = min(comments, key=lambda c: getattr(c, "id", 0) or 0, default=None)
        first_msg = (first_comment.message if first_comment else "").strip()
        prefix = ISSUE_PREFIX.match(first_msg)
        if status in _UNRESOLVED:
            dt_key = extract_message_defect_type(
                first_msg, fallback_code=prefix.group("code") if prefix else None
            )
            existing_type_counts[dt_key] += 1
        ref_val = prefix.group("ref") if prefix else None
        if prefix and ref_val and (ref_val.startswith("auto:") or ref_val.startswith("preqc:")):
            existing.append(
                (
                    iss,
                    ref_val,
                    status,
                    prefix.group("severity"),
                    prefix.group("code"),
                    parse_frames_tag(first_msg),
                )
            )
        elif status in ("open", "unclear"):
            raw_pos = getattr(iss, "position", None)
            tid, sid = decode_3d_binding(raw_pos)
            obj_tag = (
                f"t{tid}"
                if tid is not None
                else (f"s{sid}" if sid is not None else f"f{iss.frame}")
            )
            code_tag = prefix.group("code") if prefix else "UNKNOWN"
            span = parse_frames_tag(first_msg) or (int(iss.frame), int(iss.frame))
            pos_xy = (
                (float(raw_pos[0]), float(raw_pos[1]))
                if raw_pos is not None and len(raw_pos) >= 2
                else None
            )
            manual_open_by_obj_code[(obj_tag, code_tag)].append((span[0], span[1], pos_xy))

    active_violations: list[dict[str, Any]] = []
    for v in violations:
        obj_tag = (
            f"t{v['track_id']}"
            if v.get("track_id") is not None
            else (f"s{v['shape_id']}" if v.get("shape_id") is not None else f"f{v['frame']}")
        )
        code_tag = str(v.get("code") or v.get("category") or "UNKNOWN")
        v_frames = v.get("frames") or [v["frame"]]
        v_span = (min(v_frames), max(v_frames))
        is_s0_del = str(v.get("ref_key") or "").startswith("auto:s0_deleted:")
        v_pos = v.get("position")
        v_xy = (
            (float(v_pos[0]), float(v_pos[1]))
            if is_s0_del and v_pos is not None and len(v_pos) >= 2
            else None
        )
        covered_by_manual = any(
            not (v_span[1] < m_s0 or v_span[0] > m_s1)
            and (
                not is_s0_del
                or (
                    v_xy is not None
                    and m_xy is not None
                    and math.hypot(v_xy[0] - m_xy[0], v_xy[1] - m_xy[1]) <= 3.0
                )
            )
            for m_s0, m_s1, m_xy in manual_open_by_obj_code.get((obj_tag, code_tag), [])
        )
        if not covered_by_manual:
            active_violations.append(v)

    # [ADDRESSED] by hand is limited to the job's assignee during annotation (and QC); an
    # annotator-triggered run must not be a way around that, nor around pipeline-owned codes.
    can_address = bool(
        is_qc
        or (
            getattr(job, "stage", None) == "annotation"
            and getattr(job, "assignee_id", None) is not None
            and getattr(job, "assignee_id", None) == getattr(user, "id", None)
        )
    )
    taxonomy = get_configured_taxonomy(job_id=job_id) or {}
    pipeline_codes = {
        c for c, e in taxonomy.items() if getattr(e, "owner", "") in ("pipeline", "escalation")
    }

    eff_thresholds = eval_result.get("thresholds")
    if not isinstance(eff_thresholds, Mapping):
        eff_thresholds = get_job_defect_thresholds(job_id, override=thresholds_override)
    raw_max_per_type = eff_thresholds.get("max_auto_issues_per_type", DEFAULT_THRESHOLDS["max_auto_issues_per_type"])
    max_per_type = int(raw_max_per_type) if raw_max_per_type is not None else 3

    plan = plan_auto_issue_sync(
        active_violations,
        existing,
        set(eval_result.get("evaluated_sub_keys") or []),
        is_qc=is_qc,
        max_per_type=max_per_type,
        existing_type_counts=existing_type_counts,
        cloud_frames=(eval_result.get("engine") or {}).get("cloud_frames"),
        can_address=can_address,
        pipeline_codes=pipeline_codes,
    )
    # Owner of auto-filed issues: the QC user, or for annotator-triggered runs the task owner.
    # Never the annotator: an issue's author counts as QC for that issue (issue_gate._is_qc).
    issue_owner = (
        user if is_qc else (job.segment.task.owner or job.segment.task.assignee or user)
    )

    def _file(viol: dict[str, Any], suffix: str = "") -> Any:
        new_issue = Issue.objects.create(
            job=job,
            frame=viol["frame"],
            position=viol["position"],
            owner=issue_owner,
            resolved=False,
        )
        params_part = format_params_tag(viol.get("params"))
        has_track = viol.get("track_id") is not None or decode_3d_binding(viol.get("position"))[0] is not None
        sub_key = str(viol.get("ref_key") or "").split(":")[-1]
        keep_cloud_span = (not has_track) or (sub_key in CLOUD_SUB_KEYS)
        frames_part = frames_tag(viol.get('frames')) if keep_cloud_span else ""
        first_msg = (
            f"[{viol['code']}][{viol['severity']}][REF:{viol['ref_key']}] "
            f"{viol['message']}{suffix}{params_part}{frames_part}"
        )
        Comment.objects.create(
            issue=new_issue,
            owner=issue_owner,
            message=first_msg,
        )
        from cvat_ext.issue_category import ensure_issue_category_meta

        ensure_issue_category_meta(
            new_issue,
            first_message=first_msg,
            category="prelabel",
            source="auto",
            defect_code=str(viol["code"]),
            ref_key=str(viol["ref_key"]),
        )
        return new_issue

    with transaction.atomic():
        for viol in plan["create"]:
            _file(viol)
        for esc in plan["escalated"]:
            old_ids = ", ".join(f"#{getattr(i, 'id', '?')}" for i in esc["old_issues"])
            new_issue = _file(
                esc["violation"],
                f" (supersedes {old_ids}: severity escalated {esc['from']} -> {esc['to']})",
            )
            for old in esc["old_issues"]:
                old.resolved = True
                old.save(update_fields=["resolved", "updated_date"])
                Comment.objects.create(
                    issue=old,
                    owner=issue_owner,
                    message=(
                        f"[RESOLVED] Superseded by issue #{new_issue.id}: auto-check found this "
                        f"defect again at higher severity ({esc['from']} -> {esc['to']})"
                    ),
                )
        for iss, viol in plan["reopen"]:
            has_track = viol.get("track_id") is not None or decode_3d_binding(viol.get("position"))[0] is not None
            reopen_scope = "across the full track" if has_track else f"on frame {viol['frame']}"
            Comment.objects.create(
                issue=iss,
                owner=issue_owner,
                message=f"{REOPENED_MARKER} Auto-check detected that defect persists {reopen_scope}",
            )
        for iss in plan["fixed"]:
            if is_qc:
                iss.resolved = True
                iss.save(update_fields=["resolved", "updated_date"])
                Comment.objects.create(
                    issue=iss, owner=user, message="[RESOLVED] Auto-check verified defect resolved"
                )
            else:
                Comment.objects.create(
                    issue=iss, owner=user,
                    message=f"{ADDRESSED_MARKER} Auto-check passed (fix verified)",
                )

    return {
        "job_id": job_id,
        "created_count": len(plan["create"]),
        "escalated_count": len(plan["escalated"]),
        "addressed_count": 0 if is_qc else len(plan["fixed"]),
        "resolved_count": len(plan["fixed"]) if is_qc else 0,
        "reopened_count": len(plan["reopen"]),
        "not_reevaluated_count": len(plan["not_reevaluated"]),
        "not_addressable_count": len(plan["not_addressable"]),
        "skipped_over_cap": plan["skipped_over_cap"],
        "violations_count": len(violations),
        "qc_status": eval_result["qc_status"],
        "issues_by_category": eval_result["issues_by_category"],
        "capabilities": eval_result.get("capabilities"),
        "engine": {
            "tier1_ok": eval_result.get("engine", {}).get("tier1_ok"),
            "tier1_error": eval_result.get("engine", {}).get("tier1_error"),
            "warnings": eval_result.get("engine", {}).get("warnings") or [],
        },
    }


def bulk_transition_job_issues(
    job_id: int,
    user: Any,
    *,
    transition: str,
    issue_ids: list[int] | None = None,
    filter_status: str | None = None,
    authorize: Callable[[Any], None] | None = None,
) -> dict[str, Any]:
    """
    Executes bulk QC transitions (resolve, reopen, addressed, reject_fix, not_an_issue, unclear)
    atomically across selected issues of a job.

    ``authorize(issue)`` raises a DRF ``APIException`` (permission or validation error) when the
    caller may not apply ``transition`` to that issue; such issues are left unchanged and listed in
    ``skipped`` with the reason, so a bulk call is never a way around the per-issue rules.
    """
    from rest_framework.exceptions import APIException

    from cvat.apps.engine.models import Comment, Job

    valid_transitions = {
        "resolve",
        "reopen",
        "addressed",
        "reject_fix",
        "not_an_issue",
        "unclear",
    }
    if transition not in valid_transitions:
        raise ValueError(
            f"Invalid transition {transition!r}; must be one of {valid_transitions}"
        )

    job: Any = Job.objects.get(id=job_id)
    qs = job.issues.select_related("job__segment__task__project").prefetch_related("comments").all()
    if issue_ids is not None:
        qs = qs.filter(id__in=issue_ids)

    transitioned_count = 0
    skipped: list[dict[str, Any]] = []

    def _set_resolved(iss: Any, value: bool) -> None:
        if bool(iss.resolved) != value:
            iss.resolved = value
            iss.save(update_fields=["resolved", "updated_date"])

    with transaction.atomic():
        for iss in qs:
            comments = list(iss.comments.all())
            cur_status = get_issue_resolution_status(
                resolved=bool(iss.resolved), comments=comments
            )
            if filter_status and cur_status != filter_status:
                continue
            # Nothing to do: not a refusal, so not reported as skipped.
            if transition == "resolve" and iss.resolved:
                continue
            if transition in ("addressed", "unclear") and iss.resolved:
                continue

            if authorize is not None:
                try:
                    authorize(iss)
                except APIException as err:
                    skipped.append({"id": iss.id, "reason": str(err.detail)})
                    continue

            if transition == "resolve":
                if is_issue_disputed(iss):
                    Comment.objects.create(issue=iss, owner=user, message=NOT_AN_ISSUE_MARKER)
                _set_resolved(iss, True)

            elif transition == "reopen":
                if needs_reopen_marker(comments):
                    Comment.objects.create(issue=iss, owner=user, message=REOPENED_MARKER)
                _set_resolved(iss, False)

            elif transition == "addressed":
                Comment.objects.create(issue=iss, owner=user, message=ADDRESSED_MARKER)

            elif transition == "unclear":
                Comment.objects.create(issue=iss, owner=user, message=UNCLEAR_MARKER)

            elif transition == "reject_fix":
                Comment.objects.create(issue=iss, owner=user, message=REOPENED_MARKER)
                _set_resolved(iss, False)

            elif transition == "not_an_issue":
                Comment.objects.create(issue=iss, owner=user, message=NOT_AN_ISSUE_MARKER)
                _set_resolved(iss, True)

            transitioned_count += 1

    return {
        "job_id": job_id,
        "transition": transition,
        "transitioned_count": transitioned_count,
        "skipped": skipped,
    }




def rebind_detached_3d_issues_for_job(job_id: int) -> int:
    """Server-side atomic rebinding of detached 3D track/shape issues after `PUT`/`PATCH` annotations."""
    from cvat.apps.engine.models import Issue, Job, LabeledShape, LabeledTrack

    job: Any = (
        Job.objects.select_related("segment", "segment__task").filter(id=job_id).first()
    )
    if job is None or getattr(job.segment.task, "dimension", "2d") != "3d":
        return 0

    open_issues: list[Any] = list(Issue.objects.filter(job_id=job_id, resolved=False))
    if not open_issues:
        return 0

    bound_candidates: list[tuple[Any, int | None, int | None]] = []
    needed_track_ids: set[int] = set()
    needed_shape_ids: set[int] = set()
    for iss in open_issues:
        tid, sid = extract_3d_issue_binding(iss.position)
        if tid is not None:
            needed_track_ids.add(tid)
            bound_candidates.append((iss, tid, None))
        elif sid is not None:
            needed_shape_ids.add(sid)
            bound_candidates.append((iss, None, sid))

    if not bound_candidates:
        return 0

    existing_track_ids = (
        set(
            LabeledTrack.objects.filter(
                job_id=job_id, id__in=needed_track_ids
            ).values_list("id", flat=True)
        )
        if needed_track_ids
        else set()
    )
    existing_shape_ids = (
        set(
            LabeledShape.objects.filter(
                job_id=job_id, id__in=needed_shape_ids
            ).values_list("id", flat=True)
        )
        if needed_shape_ids
        else set()
    )

    detached_track_pairs = [
        (iss, tid)
        for iss, tid, _ in bound_candidates
        if tid is not None and tid not in existing_track_ids
    ]
    detached_shape_pairs = [
        (iss, sid)
        for iss, _, sid in bound_candidates
        if sid is not None and sid not in existing_shape_ids
    ]

    if not detached_track_pairs and not detached_shape_pairs:
        return 0

    rebind_radius_m = 2.5
    stop_frame = int(getattr(job.segment, "stop_frame", 0))
    rebound_count = 0

    with transaction.atomic():
        if detached_track_pairs:
            all_tracks: Any = list(
                LabeledTrack.objects.filter(job_id=job_id).prefetch_related("shapes")
            )
            frame_tracks: dict[int, list[tuple[int, list[float]]]] = defaultdict(list)
            for trk in all_tracks:
                for f, pose in interpolate_track_poses(
                    list(trk.shapes.all()), stop_frame
                ).items():
                    frame_tracks[f].append((int(trk.id), pose))

            by_old_tid: dict[int, list[Any]] = defaultdict(list)
            for iss, old_tid in detached_track_pairs:
                by_old_tid[int(old_tid)].append(iss)

            still_attached_tids = {
                int(tid)
                for _, tid, _ in bound_candidates
                if tid is not None and tid in existing_track_ids
            }

            candidate_edges: list[tuple[int, float, int, int]] = []
            for old_tid, grp_issues in by_old_tid.items():
                best_per_cand: dict[int, float] = {}
                for iss in grp_issues:
                    pos = [float(v) for v in iss.position]
                    ix, iy, iz = pos[0], pos[1], pos[2]
                    for cand_tid, pose in frame_tracks.get(int(iss.frame), []):
                        dist = math.hypot(pose[0] - ix, pose[1] - iy, pose[2] - iz)
                        if dist <= rebind_radius_m:
                            prev_d = best_per_cand.get(cand_tid)
                            if prev_d is None or dist < prev_d:
                                best_per_cand[cand_tid] = dist
                for cand_tid, dist in best_per_cand.items():
                    already_attached_penalty = 1 if cand_tid in still_attached_tids else 0
                    candidate_edges.append((already_attached_penalty, dist, old_tid, cand_tid))

            candidate_edges.sort(key=lambda item: (item[0], item[1], item[2], item[3]))
            assigned_old_tids: dict[int, int] = {}
            claimed_new_tids: set[int] = set()
            for _, _, old_tid, cand_tid in candidate_edges:
                if old_tid in assigned_old_tids or cand_tid in claimed_new_tids:
                    continue
                assigned_old_tids[old_tid] = cand_tid
                claimed_new_tids.add(cand_tid)

            for old_tid, grp_issues in by_old_tid.items():
                best_tid = assigned_old_tids.get(old_tid)
                if best_tid is None:
                    continue
                for iss in grp_issues:
                    pos = [float(v) for v in iss.position]
                    pos[TRACK_ID_SLOT] = float(best_tid + 1)
                    pos[SHAPE_ID_SLOT] = 0.0
                    iss.position = pos
                    iss.save(update_fields=["position", "updated_date"])
                    rebound_count += 1

        if detached_shape_pairs:
            target_frames = {int(iss.frame) for iss, _ in detached_shape_pairs}
            shapes_by_frame: dict[int, list[Any]] = defaultdict(list)
            for shp in LabeledShape.objects.filter(
                job_id=job_id, frame__in=target_frames
            ):
                if shp.points and len(shp.points) >= 3:
                    shapes_by_frame[int(shp.frame)].append(shp)

            by_old_sid: dict[int, list[Any]] = defaultdict(list)
            for iss, old_sid in detached_shape_pairs:
                by_old_sid[int(old_sid)].append(iss)

            still_attached_sids = {
                int(sid)
                for _, _, sid in bound_candidates
                if sid is not None and sid in existing_shape_ids
            }

            shape_edges: list[tuple[int, float, int, int]] = []
            for old_sid, grp_issues in by_old_sid.items():
                best_per_shp: dict[int, float] = {}
                for iss in grp_issues:
                    pos = [float(v) for v in iss.position]
                    ix, iy, iz = pos[0], pos[1], pos[2]
                    for shp in shapes_by_frame.get(int(iss.frame), []):
                        cand_sid = int(shp.id)
                        dist = math.hypot(
                            float(shp.points[0]) - ix,
                            float(shp.points[1]) - iy,
                            float(shp.points[2]) - iz,
                        )
                        if dist <= rebind_radius_m:
                            prev_d = best_per_shp.get(cand_sid)
                            if prev_d is None or dist < prev_d:
                                best_per_shp[cand_sid] = dist
                for cand_sid, dist in best_per_shp.items():
                    already_attached_penalty = 1 if cand_sid in still_attached_sids else 0
                    shape_edges.append((already_attached_penalty, dist, old_sid, cand_sid))

            shape_edges.sort(key=lambda item: (item[0], item[1], item[2], item[3]))
            assigned_old_sids: dict[int, int] = {}
            claimed_new_sids: set[int] = set()
            for _, _, old_sid, cand_sid in shape_edges:
                if old_sid in assigned_old_sids or cand_sid in claimed_new_sids:
                    continue
                assigned_old_sids[old_sid] = cand_sid
                claimed_new_sids.add(cand_sid)

            for old_sid, grp_issues in by_old_sid.items():
                best_sid = assigned_old_sids.get(old_sid)
                if best_sid is None:
                    continue
                for iss in grp_issues:
                    pos = [float(v) for v in iss.position]
                    pos[TRACK_ID_SLOT] = 0.0
                    pos[SHAPE_ID_SLOT] = float(best_sid + 1)
                    iss.position = pos
                    iss.save(update_fields=["position", "updated_date"])
                    rebound_count += 1

    return rebound_count


def get_job_tier1_issue_patches(job_id: int) -> dict[str, Any]:
    """Maps open CVAT Issues on a 3D job to deterministic, client-previewable Tier-1 keyframe patches."""
    from cvat.apps.engine.models import Job
    from cvat_ext import tier1_patch

    job: Any = Job.objects.select_related("segment", "segment__task").get(id=job_id)
    eval_result = evaluate_job_qc_rules(job_id)
    violations = eval_result.get("violations") or []

    by_ref: dict[str, dict[str, Any]] = {}
    by_track_code: dict[tuple[int, str], list[dict[str, Any]]] = defaultdict(list)
    by_shape_code: dict[tuple[int, str], list[dict[str, Any]]] = defaultdict(list)

    for v in violations:
        patch = v.get("patch")
        if patch is None and v.get("shape_id") is not None:
            pos = v.get("position") or []
            ref_tail = str(v.get("ref_key") or "").split(":")[-1]
            if len(pos) >= 9 and ref_tail in ("tilt", "x_forward"):
                proposal = (
                    {"action": "LEVEL_PITCH_ROLL"}
                    if ref_tail == "tilt"
                    else {"action": "SWAP_LENGTH_WIDTH_AND_TURN_90", "turn_sign": 1}
                )
                f_idx = int(v.get("frame", 0))
                patch = tier1_patch.build_patch(
                    {"shapes": [{"frame": f_idx, "points": list(pos[:9]), "outside": False}]},
                    proposal,
                    (f_idx, f_idx),
                )
        if not isinstance(patch, Mapping):
            continue
        entry = {**v, "patch": dict(patch)}
        ref_key = str(v.get("ref_key") or "")
        if ref_key:
            by_ref[ref_key] = entry
        tid = v.get("track_id")
        sid = v.get("shape_id")
        codes = {
            str(c).upper()
            for c in (v.get("code"), v.get("legacy_code"), (v.get("params") or {}).get("sub_code"))
            if c
        }
        if isinstance(tid, int):
            for c in codes:
                by_track_code[(tid, c)].append(entry)
        elif isinstance(sid, int):
            for c in codes:
                by_shape_code[(sid, c)].append(entry)

    patches_by_issue: dict[str, dict[str, Any]] = {}
    for iss in job.issues.prefetch_related("comments").filter(resolved=False).order_by("id"):
        comments = sorted(iss.comments.all(), key=lambda c: getattr(c, "id", 0) or 0)
        first_msg = (comments[0].message if comments else "").strip()
        prefix = ISSUE_PREFIX.match(first_msg)
        code = str(prefix.group("code")).upper() if prefix else ""
        ref_val = str(prefix.group("ref") or "") if prefix else ""
        bound_tid, bound_sid = decode_3d_binding(getattr(iss, "position", None))

        matched: dict[str, Any] | None = None
        if ref_val and ref_val in by_ref:
            matched = by_ref[ref_val]
        elif ref_val and ":" in ref_val:
            parts = ref_val.split(":")
            sub_key = parts[-1]
            if bound_tid is not None and code:
                matched = by_ref.get(f"auto:{code}:t{bound_tid}:{sub_key}")
            elif bound_sid is not None and code:
                matched = by_ref.get(f"auto:{code}:s{bound_sid}:{sub_key}")

        if matched is None and code:
            if bound_tid is not None:
                cands = by_track_code.get((bound_tid, code)) or []
                applicable_cands = [c for c in cands if c["patch"].get("applicable")]
                if len(applicable_cands) == 1:
                    matched = applicable_cands[0]
                elif len(cands) == 1:
                    matched = cands[0]
            elif bound_sid is not None:
                cands = by_shape_code.get((bound_sid, code)) or []
                applicable_cands = [c for c in cands if c["patch"].get("applicable")]
                if len(applicable_cands) == 1:
                    matched = applicable_cands[0]
                elif len(cands) == 1:
                    matched = cands[0]

        if matched is None:
            continue

        eff_tid = bound_tid if bound_tid is not None else matched.get("track_id")
        eff_sid = bound_sid if bound_sid is not None else matched.get("shape_id")
        patches_by_issue[str(iss.id)] = {
            "issue_id": int(iss.id),
            "track_id": int(eff_tid) if isinstance(eff_tid, int) else None,
            "shape_id": int(eff_sid) if isinstance(eff_sid, int) else None,
            "code": str(matched.get("legacy_code") or matched.get("code") or code),
            "rule_id": matched.get("rule_id"),
            "finding_type": matched.get("finding_type"),
            "patch": matched["patch"],
        }

    return {
        "job_id": int(job_id),
        "patches": patches_by_issue,
        "applicable_count": sum(
            1 for item in patches_by_issue.values() if item["patch"].get("applicable")
        ),
    }
