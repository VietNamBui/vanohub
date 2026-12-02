"""
error_taxonomy.py - 3D Error Taxonomy (v0.1.0), Float64 Threshold Engine,
Missing Format/Track/Tilt Detectors, and S/K/Z/H/O/D Matrix Exporter.

Implements:
1. Typed IEEE-754 float64 (double) loader for ``configs/3d_error_taxonomy.json``
   with strict ``NOT_EVALUABLE`` semantics when ``params`` are ``null``.
2. ``[CODE][severity] message`` formatter, regex parser, and defect counter
   compatible with CVAT ``/api/issues`` comments.
3. Bidirectional mapping between :class:`Checker9DOF` findings, the 20 taxonomy
   codes (``EXI-*``, ``CLS-*``, ``GEO-*``, ``TRK-*``, ``FMT-*``), dynamic
   ``critical`` escalation rules, and ``S/K/Z/H/O/D`` matrix codes.
4. Detectors for ``GEO-TILT``, ``CLS-ATTR``, ``TRK-CLS``, ``TRK-FRAG`` (respecting
   G09/G15 no-merge rules), ``GEO-GND`` box-only peer-plane fallback, and Datumaro
   3D pipeline validators ``FMT-SCHEMA``, ``FMT-FRAME``, ``FMT-ROT``.
5. ``S/K/Z/H/O/D`` Track x Frame color-coded ``.xlsx`` exporter (zero external
   dependencies via standard OOXML ``zipfile``).
"""

from __future__ import annotations

import os
import json
import math
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple, Union
from xml.sax.saxutils import escape as xml_escape

import numpy as np
import yaml

from .checker_9dof import Finding9DOF, FindingComponent, FindingRoute
from .cuboid9 import Cuboid9
from .geometry_3d import points_in_cuboid
from .rotation import euler_xyz_to_matrix, geodesic_distance, matrix_to_euler_xyz
from .track import EgoPoses, KeyShape, Track, TrackFrame

_BASE_DIR = Path(__file__).resolve().parent
_BUNDLED_CONFIGS_DIR = _BASE_DIR / "configs"
_HOST_CONFIGS_DIR = _BASE_DIR.parents[1] / "configs"
_CONTAINER_CONFIGS_DIR = Path("/opt/cvat/configs")
_ENV_CONFIGS_DIR = Path(os.environ["CVAT_ISSUE_GATE_TAXONOMY_DIR"]) if os.environ.get("CVAT_ISSUE_GATE_TAXONOMY_DIR") else None
_CONFIGS_DIR = next(
    (
        d
        for d in (_ENV_CONFIGS_DIR, _BUNDLED_CONFIGS_DIR, _CONTAINER_CONFIGS_DIR, _HOST_CONFIGS_DIR)
        if d is not None and (d / "3d_error_taxonomy.json").is_file()
    ),
    _BUNDLED_CONFIGS_DIR,
)
DEFAULT_TAXONOMY_PATH = _CONFIGS_DIR / "3d_error_taxonomy.json"
DEFAULT_JENKINS_PROFILE_PATH = _CONFIGS_DIR / "jenkins_pre_qa_profile.yaml"

VALID_SEVERITIES = ("critical", "major", "minor")
VALID_CATEGORIES = ("EXI", "CLS", "GEO", "TRK", "FMT")
MATRIX_CODE_ORDER = ("S", "K", "Z", "H", "O", "D")

DEFAULT_LEGEND_CODES = (
    "Ký hiệu: S = Scale không đồng bộ | K = Kích thước ngoài ngưỡng | "
    "Z = Z ngoài ngưỡng | H = Đổi hướng đột ngột | O = Chồng lấn | D = Quá xa"
)
DEFAULT_LEGEND_COLORS = (
    "Màu ô: xanh nhạt = track có mặt, không issue | vàng = 1 loại issue | "
    "cam = từ 2 loại issue trở lên | trống = track không có ở frame đó"
)

# Parameters that represent discrete counts or string lists rather than float64 doubles.
_INT_PARAM_NAMES = frozenset({"min_cluster_points", "min_points_in_box", "max_gap_frames"})
_LIST_PARAM_NAMES = frozenset({"required_attributes"})
_NESTED_RANGE_PARAM_NAMES = frozenset({"class_size_ranges"})


class TaxonomyError(ValueError):
    """Malformed taxonomy specification or invalid threshold type."""


class TaxonomyParameterMissing(TaxonomyError):
    """Raised when querying a taxonomy threshold parameter whose value is ``null``."""

    def __init__(self, code: str, names: Iterable[str]) -> None:
        self.code = code
        self.names = tuple(names)
        super().__init__(f"{code}: not evaluable (parameter missing: {', '.join(self.names)})")


def coerce_float64(value: Any, name: str = "threshold") -> float:
    """Strictly validates and converts a numeric threshold to IEEE-754 64-bit float (double)."""
    if isinstance(value, bool) or not isinstance(value, (int, float, np.integer, np.floating)):
        raise TaxonomyError(f"Parameter {name!r} must be float64/double, got {type(value).__name__}: {value!r}")
    val_f64 = float(np.float64(value))
    if not math.isfinite(val_f64):
        raise TaxonomyError(f"Parameter {name!r} must be finite float64, got {value!r}")
    return val_f64


def coerce_int_param(value: Any, name: str = "count") -> int:
    """Strictly validates discrete count thresholds as integer."""
    if isinstance(value, bool) or not isinstance(value, (int, np.integer)):
        raise TaxonomyError(f"Parameter {name!r} must be int, got {type(value).__name__}: {value!r}")
    return int(value)


def _coerce_param_value(name: str, value: Any) -> Any:
    if value is None:
        return None
    if name in _INT_PARAM_NAMES:
        return coerce_int_param(value, name)
    if name in _LIST_PARAM_NAMES:
        if not isinstance(value, (list, tuple)):
            raise TaxonomyError(f"Parameter {name!r} must be a list of strings, got {type(value).__name__}")
        return [str(x) for x in value]
    if name in _NESTED_RANGE_PARAM_NAMES:
        if not isinstance(value, Mapping):
            raise TaxonomyError(f"Parameter {name!r} must be a mapping of class -> axis -> [min, max]")
        out: Dict[str, Dict[str, Tuple[float, float]]] = {}
        for cls_name, axes in value.items():
            if not isinstance(axes, Mapping):
                raise TaxonomyError(f"{name}[{cls_name!r}] must be a mapping of axis bounds")
            cls_bounds: Dict[str, Tuple[float, float]] = {}
            for axis, pair in axes.items():
                if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                    raise TaxonomyError(f"{name}[{cls_name!r}][{axis!r}] must be [min_f64, max_f64]")
                lo = coerce_float64(pair[0], f"{name}.{cls_name}.{axis}[0]")
                hi = coerce_float64(pair[1], f"{name}.{cls_name}.{axis}[1]")
                if lo > hi:
                    raise TaxonomyError(f"{name}[{cls_name!r}][{axis!r}] min ({lo}) > max ({hi})")
                cls_bounds[str(axis)] = (lo, hi)
            out[str(cls_name).upper()] = cls_bounds
        return out
    return coerce_float64(value, name)


@dataclass(frozen=True)
class TaxonomyEvaluability:
    code: str
    evaluable: bool
    missing: Tuple[str, ...]
    status: str

    @property
    def reason(self) -> str:
        if self.evaluable:
            return "evaluable"
        return f"not evaluable (parameter missing: {', '.join(self.missing)})"


@dataclass(frozen=True)
class TaxonomyErrorType:
    code: str
    name: str
    category: str
    owner: str
    description: str
    default_severity: str
    escalate_to_critical_if: Optional[str]
    detection: Tuple[str, ...]
    mentor_check: Optional[str]
    params: Optional[Mapping[str, Any]]
    status: str = "draft"

    def missing_parameters(self, required: Optional[Iterable[str]] = None) -> Tuple[str, ...]:
        if self.params is None:
            return ()
        keys = list(required) if required is not None else list(self.params.keys())
        missing: List[str] = []
        for k in keys:
            if k not in self.params:
                raise TaxonomyError(f"{self.code}: unknown parameter {k!r}")
            if self.params[k] is None:
                missing.append(k)
        return tuple(missing)

    def evaluability(self, required: Optional[Iterable[str]] = None) -> TaxonomyEvaluability:
        missing = self.missing_parameters(required)
        return TaxonomyEvaluability(self.code, len(missing) == 0, missing, self.status)

    def param(self, name: str) -> Any:
        if self.params is None or name not in self.params:
            raise TaxonomyError(f"{self.code}: unknown parameter {name!r}")
        val = self.params[name]
        if val is None:
            raise TaxonomyParameterMissing(self.code, [name])
        return val

    def param_float64(self, name: str) -> float:
        return coerce_float64(self.param(name), f"{self.code}.{name}")


class ErrorTaxonomy:
    """Parsed 3D error taxonomy catalogue with optional calibrated float64 overrides."""

    def __init__(
        self,
        name: str,
        version: str,
        status: str,
        comment_regex: str,
        error_types: Mapping[str, TaxonomyErrorType],
        gate_policy: Optional[Mapping[str, Any]] = None,
        matrix_style: Optional[Mapping[str, Any]] = None,
    ) -> None:
        self.name = name
        self.version = version
        self.status = status
        self.comment_regex = comment_regex
        self._compiled_regex = re.compile(comment_regex)
        self._types: Dict[str, TaxonomyErrorType] = dict(error_types)
        self.gate_policy: Dict[str, Any] = dict(gate_policy or {})
        self.matrix_style: Dict[str, Any] = dict(matrix_style or {})

    @classmethod
    def load(
        cls,
        path: Union[str, Path, None] = None,
        profile_path: Union[str, Path, None] = None,
        overrides: Optional[Mapping[str, Mapping[str, Any]]] = None,
    ) -> "ErrorTaxonomy":
        tax_path = Path(path) if path is not None else DEFAULT_TAXONOMY_PATH
        raw = json.loads(tax_path.read_text(encoding="utf-8"))

        prof_params: Dict[str, Dict[str, Any]] = {}
        gate_policy: Dict[str, Any] = {}
        matrix_style: Dict[str, Any] = {}
        eff_status = str(raw.get("status", "draft"))

        if profile_path is not None:
            pp = Path(profile_path)
            prof_raw = yaml.safe_load(pp.read_text(encoding="utf-8")) or {}
            prof_params = dict(prof_raw.get("taxonomy_params") or {})
            gate_policy = dict(prof_raw.get("gate_policy") or {})
            matrix_style = dict(prof_raw.get("matrix_style") or {})
            eff_status = str(prof_raw.get("status", eff_status))

        if overrides:
            for code_k, p_dict in overrides.items():
                merged = dict(prof_params.get(code_k, {}))
                merged.update(p_dict)
                prof_params[code_k] = merged

        return cls.from_dict(
            raw,
            param_overrides=prof_params,
            gate_policy=gate_policy,
            matrix_style=matrix_style,
            effective_status=eff_status,
        )

    @classmethod
    def from_dict(
        cls,
        raw: Mapping[str, Any],
        *,
        param_overrides: Optional[Mapping[str, Mapping[str, Any]]] = None,
        gate_policy: Optional[Mapping[str, Any]] = None,
        matrix_style: Optional[Mapping[str, Any]] = None,
        effective_status: Optional[str] = None,
    ) -> "ErrorTaxonomy":
        status = effective_status or str(raw.get("status", "draft"))
        prefix_cfg = raw.get("comment_prefix") or {}
        regex_str = str(
            prefix_cfg.get(
                "regex_python",
                r"^\[(?P<code>[A-Z]{3}-[A-Z]{2,8})\]\[(?P<severity>critical|major|minor)\]\s*(?P<message>.*)$",
            )
        )

        overrides = param_overrides or {}
        parsed_types: Dict[str, TaxonomyErrorType] = {}

        for item in raw.get("error_types") or []:
            code = str(item["code"])
            cat = str(item["category"])
            sev = str(item["default_severity"])
            if cat not in VALID_CATEGORIES:
                raise TaxonomyError(f"{code}: unknown category {cat!r}")
            if sev not in VALID_SEVERITIES:
                raise TaxonomyError(f"{code}: invalid default_severity {sev!r}")

            raw_params = item.get("params")
            ov_for_code = overrides.get(code)
            if raw_params is None and not ov_for_code:
                typed_params: Optional[Dict[str, Any]] = None
            else:
                merged_raw: Dict[str, Any] = dict(raw_params or {})
                if ov_for_code:
                    merged_raw.update(ov_for_code)
                typed_params = {k: _coerce_param_value(k, v) for k, v in merged_raw.items()}

            parsed_types[code] = TaxonomyErrorType(
                code=code,
                name=str(item["name"]),
                category=cat,
                owner=str(item.get("owner", "annotator")),
                description=str(item.get("description", "")),
                default_severity=sev,
                escalate_to_critical_if=item.get("escalate_to_critical_if"),
                detection=tuple(item.get("detection") or ()),
                mentor_check=item.get("mentor_check"),
                params=typed_params,
                status=status,
            )

        return cls(
            name=str(raw.get("name", "3d_error_taxonomy")),
            version=str(raw.get("version", "0.1.0")),
            status=status,
            comment_regex=regex_str,
            error_types=parsed_types,
            gate_policy=gate_policy,
            matrix_style=matrix_style,
        )

    def __getitem__(self, code: str) -> TaxonomyErrorType:
        if code not in self._types:
            raise TaxonomyError(f"Unknown taxonomy code {code!r}")
        return self._types[code]

    def __contains__(self, code: object) -> bool:
        return code in self._types

    @property
    def codes(self) -> Tuple[str, ...]:
        return tuple(self._types.keys())

    def format_comment(self, code: str, severity: str, message: str) -> str:
        if code not in self._types:
            raise TaxonomyError(f"Unknown taxonomy code {code!r}")
        sev = severity.strip().lower()
        if sev not in VALID_SEVERITIES:
            raise TaxonomyError(f"Invalid severity {severity!r}; expected one of {VALID_SEVERITIES}")
        clean_msg = " ".join(str(message).strip().splitlines())
        return f"[{code}][{sev}] {clean_msg}"

    def parse_comment(self, comment: str) -> Optional[Dict[str, str]]:
        m = self._compiled_regex.match(str(comment).strip())
        if not m:
            return None
        return {
            "code": m.group("code"),
            "severity": m.group("severity"),
            "message": m.group("message"),
        }

    def count_issues(self, comments: Iterable[str]) -> Dict[str, Any]:
        by_code: Dict[str, int] = {}
        by_severity: Dict[str, int] = {s: 0 for s in VALID_SEVERITIES}
        unparsed = 0
        for c in comments:
            parsed = self.parse_comment(c)
            if parsed is None:
                unparsed += 1
                continue
            code = parsed["code"]
            sev = parsed["severity"]
            by_code[code] = by_code.get(code, 0) + 1
            by_severity[sev] = by_severity.get(sev, 0) + 1
        return {
            "by_code": by_code,
            "by_severity": by_severity,
            "total_parsed": sum(by_code.values()),
            "unparsed_comments": unparsed,
        }


# ==============================================================================
# Mapping Between Checker9DOF Findings, 3D Error Taxonomy & S/K/Z/H/O/D Matrix
# ==============================================================================

FINDING_TO_TAXONOMY_CODE: Dict[str, str] = {
    # EXI: Existence
    "UNLABELED_FOREGROUND_CLUSTER": "EXI-MISS",
    "FRUSTUM_CANDIDATE_DROP": "EXI-MISS",
    "GHOST_BOX_CANDIDATE": "EXI-EXTRA",
    "GHOST_BOX_CONFIRMED_PASSTHROUGH": "EXI-EXTRA",
    "CLOSE_RANGE_ZERO_SUPPORT": "EXI-EXTRA",
    "FRUSTUM_MISMATCH_GHOST": "EXI-EXTRA",
    "EMPTY_LOWER_COLUMN": "EXI-EXTRA",
    "DUPLICATE_CUBOID": "EXI-DUP",
    "SOLID_BODY_COLLISION": "EXI-DUP",
    # CLS: Classification & Attributes
    "INVALID_TAXONOMY": "CLS-LABEL",
    "MISSING_REQUIRED_ATTRIBUTE": "CLS-ATTR",
    # GEO: Single-frame Cuboid Geometry
    "OUT_OF_BOUNDS_SPATIAL": "GEO-POS",
    "KEYFRAME_JITTER": "GEO-POS",
    "INTERPOLATION_DRIFT": "GEO-POS",
    "CLASS_SIZE_ANOMALY": "GEO-SIZE",
    "INVALID_DIMENSIONS": "GEO-SIZE",
    "QD010_AXIS_SWAP": "GEO-SIZE",
    "STATIC_YAW_MISALIGNMENT": "GEO-YAW",
    "NON_HOLONOMIC_SLIP": "GEO-YAW",
    "YAW_INVERSION_180": "GEO-HDG",
    "PITCH_ROLL_TILT": "GEO-TILT",
    "NON_ZERO_ROLL_PITCH_7DOF": "GEO-TILT",
    "GROUND_PENETRATION": "GEO-GND",
    "FLOATING_OBJECT": "GEO-GND",
    "LOOSE_CUBOID": "GEO-FIT",
    "TRUNCATED_CUBOID": "GEO-FIT",
    "BOTTOM_TRUNCATED": "GEO-FIT",
    # TRK: Temporal Track Consistency
    "ID_SWAP": "TRK-IDSW",
    "FRAGMENTED_TRACK": "TRK-FRAG",
    "ID_SHIFT_TELEPORTATION": "TRK-JUMP",
    "ANGULAR_JERK_9DOF": "TRK-JUMP",
    "DIMENSION_JITTER": "TRK-SIZE",
    "G16_OUTSIDE_MISSING": "TRK-JUMP",
    "G16_SHORT_TRACK": "TRK-JUMP",
    "HOLD_LIMIT_EXCEEDED": "TRK-JUMP",
    "TRACK_CLASS_CHANGE": "TRK-CLS",
    # FMT: Pipeline / Export Format
    "CORRUPTED_COORDINATES": "FMT-SCHEMA",
    "CORRUPTED_CUBOID": "FMT-SCHEMA",
    "EXPORT_UNREADABLE": "FMT-SCHEMA",
    "COORDINATE_FRAME_MISMATCH": "FMT-FRAME",
    "ROTATION_CONVENTION_MISMATCH": "FMT-ROT",
}

FINDING_TO_MATRIX_SYMBOL: Dict[str, str] = {
    "DIMENSION_JITTER": "S",
    "CLASS_SIZE_ANOMALY": "K",
    "INVALID_DIMENSIONS": "K",
    "QD010_AXIS_SWAP": "K",
    "GROUND_PENETRATION": "Z",
    "FLOATING_OBJECT": "Z",
    "YAW_INVERSION_180": "H",
    "ANGULAR_JERK_9DOF": "H",
    "NON_ZERO_ROLL_PITCH_7DOF": "H",
    "DUPLICATE_CUBOID": "O",
    "SOLID_BODY_COLLISION": "O",
    "OUT_OF_BOUNDS_SPATIAL": "D",
}


def map_finding_to_taxonomy(
    finding: Finding9DOF,
    taxonomy: ErrorTaxonomy,
    *,
    track_visible_len: Optional[int] = None,
    track_last_frame: Optional[int] = None,
) -> Dict[str, Any]:
    """Maps a :class:`Finding9DOF` to its taxonomy code, escalated severity, matrix symbol, and CVAT comment."""
    code = FINDING_TO_TAXONOMY_CODE.get(finding.finding_type)
    if code is None:
        # Never file an unknown finding under a default code: it would be counted as the wrong error
        raise TaxonomyError(
            f"Finding type {finding.finding_type!r} has no taxonomy code; "
            "add it to FINDING_TO_TAXONOMY_CODE"
        )
    spec = taxonomy[code]
    severity = spec.default_severity
    meas = finding.measurements or {}

    # Apply taxonomy-defined `escalate_to_critical_if` conditions
    if code == "EXI-MISS":
        # Close range (< 25m) or in ego path (0 < x <= 35m and |y| <= 2.0m)
        cx, cy = meas.get("centroid_xy") or (None, None)
        range_m = meas.get("range_m")
        if range_m is not None and float(range_m) <= 20.0:
            severity = "critical"
        elif cx is not None and cy is not None:
            if (0.0 <= float(cx) <= 35.0 and abs(float(cy)) <= 2.0) or math.hypot(float(cx), float(cy)) <= 20.0:
                severity = "critical"
    elif code == "CLS-LABEL":
        severity = "critical"
    elif code == "GEO-HDG":
        num_inv = int(meas.get("num_inverted_frames", 0) or 0)
        if track_visible_len is not None and track_visible_len >= 2 and num_inv >= (track_visible_len - 1):
            severity = "critical"
    elif code == "TRK-IDSW":
        if track_last_frame is not None and int(finding.frames[1]) >= int(track_last_frame):
            severity = "critical"
    elif finding.finding_type == "QD010_AXIS_SWAP" or finding.finding_type == "INVALID_DIMENSIONS":
        severity = "critical"

    f0, f1 = int(finding.frames[0]), int(finding.frames[1])
    span_str = f"frame {f0}" if f0 == f1 else f"frames {f0}-{f1}"
    short_msg = f"{finding.message} ({span_str})"
    comment = taxonomy.format_comment(code, severity, short_msg)

    return {
        "code": code,
        "category": spec.category,
        "owner": spec.owner,
        "severity": severity,
        "matrix_symbol": FINDING_TO_MATRIX_SYMBOL.get(finding.finding_type),
        "comment": comment,
        "finding_type": finding.finding_type,
        "track_id": finding.track_id,
        "frame_start": f0,
        "frame_end": f1,
        "proposal": finding.proposal,
        "evaluation_status": finding.evaluation_status,
    }


# ==============================================================================
# Missing Detectors: GEO-TILT, Box-Only GEO-GND, CLS-ATTR, TRK-FRAG, TRK-CLS, FMT-*
# ==============================================================================

def fit_peer_cuboid_ground_plane(
    boxes_on_frame: Sequence[Tuple[Union[int, str], str, Cuboid9]],
    *,
    min_peers: int = 4,
    outlier_residual_m: float = 0.25,
) -> Optional[Tuple[float, float, float, float]]:
    """
    Fits a local ground plane ``nx*x + ny*y + nz*z + d = 0`` (with ``nz > 0``) in float64
    through bottom-face centers of peer ground-level cuboids when LiDAR is unavailable
    (implements ``GEO-GND`` box-only detection).
    """
    pts: List[List[float]] = []
    for _, label, box in boxes_on_frame:
        up_lbl = str(label).upper()
        if "SIGN" in up_lbl or "LIGHT" in up_lbl:
            continue
        c = np.asarray(box.center, dtype=np.float64)
        d = np.asarray(box.dims, dtype=np.float64)
        bottom_z = float(c[2] - 0.5 * d[2] * box.rotation[2, 2])
        pts.append([float(c[0]), float(c[1]), bottom_z])

    if len(pts) < min_peers:
        return None

    arr = np.asarray(pts, dtype=np.float64)
    n_pts = len(arr)

    # Seed plane via exact 3-point RANSAC over peer triplets (immune to up to 40% floating/sunken outliers)
    best_inliers = arr[:, 2] <= np.inf
    best_count = 0
    best_med_err = float("inf")
    max_slope_nz = math.cos(math.radians(20.0))

    # Include horizontal median-z hypothesis first (handles collinear highway traffic cleanly)
    z_med0 = float(np.median(arr[:, 2]))
    res_flat = np.abs(arr[:, 2] - z_med0)
    in_flat = res_flat <= outlier_residual_m
    best_inliers = in_flat
    best_count = int(np.count_nonzero(in_flat))
    best_med_err = float(np.median(res_flat))

    idx_limit = min(n_pts, 14)
    for i in range(idx_limit):
        for j in range(i + 1, idx_limit):
            for k in range(j + 1, idx_limit):
                v1 = arr[j] - arr[i]
                v2 = arr[k] - arr[i]
                n_vec = np.cross(v1, v2)
                n_len = float(np.linalg.norm(n_vec))
                if n_len < 1e-3:
                    continue
                n_unit = n_vec / n_len
                if n_unit[2] < 0.0:
                    n_unit = -n_unit
                if float(n_unit[2]) < max_slope_nz:
                    continue
                d_cand = -float(np.dot(n_unit, arr[i]))
                dists = np.abs(arr @ n_unit + d_cand)
                inl = dists <= outlier_residual_m
                cnt = int(np.count_nonzero(inl))
                med_e = float(np.median(dists[inl])) if cnt > 0 else float("inf")
                if cnt > best_count or (cnt == best_count and med_e < best_med_err):
                    best_count = cnt
                    best_med_err = med_e
                    best_inliers = inl

    sub = arr[best_inliers]
    if len(sub) < min_peers:
        return None

    if np.linalg.matrix_rank(sub[:, :2] - np.mean(sub[:, :2], axis=0), tol=0.5) < 2:
        z_med = float(np.median(sub[:, 2]))
        return (0.0, 0.0, 1.0, -z_med)

    design = np.column_stack([sub[:, 0], sub[:, 1], np.ones(len(sub), dtype=np.float64)])
    coeffs, _, _, _ = np.linalg.lstsq(design, sub[:, 2], rcond=None)
    a, b, c0 = (float(coeffs[0]), float(coeffs[1]), float(coeffs[2]))
    norm = math.sqrt(a * a + b * b + 1.0)
    nx, ny, nz, d_plane = (-a / norm, -b / norm, 1.0 / norm, -c0 / norm)
    if nz < max_slope_nz:
        return None
    return (nx, ny, nz, d_plane)


def check_track_tilt(
    track: Track,
    max_tilt_rad: float,
    *,
    ego: Optional[EgoPoses] = None,
    ground_planes: Optional[Mapping[int, Tuple[float, float, float, float]]] = None,
) -> List[Finding9DOF]:
    """
    Detects ``GEO-TILT`` (excessive pitch/roll tilt on objects that should rest level on the road)
    using float64 SO(3) geodesic angle between cuboid local +Z and ground/level normal.
    """
    limit_rad = coerce_float64(max_tilt_rad, "max_tilt_rad")
    if "SIGN" in track.label.upper() or "LIGHT" in track.label.upper():
        return []

    mat = track.materialise(ego=ego, use_ego=True)
    tilted_frames: List[int] = []
    worst_tilt_rad = 0.0
    worst_frame = -1

    for f in sorted(mat.keys()):
        st = mat[f]
        if not st.visible:
            continue
        z_axis = np.asarray(st.cuboid.rotation[:, 2], dtype=np.float64)
        plane = ground_planes.get(f) if ground_planes is not None else None
        if plane is not None:
            ref_n = np.asarray(plane[:3], dtype=np.float64)
            n_norm = float(np.linalg.norm(ref_n))
            ref_n = ref_n / n_norm if n_norm > 1e-9 else np.array([0.0, 0.0, 1.0], dtype=np.float64)
            if ref_n[2] < 0.0:
                ref_n = -ref_n
        else:
            ref_n = np.array([0.0, 0.0, 1.0], dtype=np.float64)

        cos_ang = float(np.clip(np.dot(z_axis, ref_n), -1.0, 1.0))
        tilt_rad = float(math.acos(cos_ang))
        if tilt_rad > limit_rad:
            tilted_frames.append(f)
            if tilt_rad > worst_tilt_rad:
                worst_tilt_rad = tilt_rad
                worst_frame = f

    if not tilted_frames:
        return []

    return [
        Finding9DOF(
            finding_id=f"{track.track_id}_tilt_{tilted_frames[0]}_{tilted_frames[-1]}",
            track_id=track.track_id,
            component=FindingComponent.ORIENTATION,
            rule_id="G04",
            finding_type="PITCH_ROLL_TILT",
            severity="WARNING",
            frames=(tilted_frames[0], tilted_frames[-1]),
            message=(
                f"Track {track.track_id} pitch/roll tilts {math.degrees(worst_tilt_rad):.1f}° "
                f"({worst_tilt_rad:.3f} rad > {limit_rad:.3f} rad limit) on frame {worst_frame}."
            ),
            measurements={
                "max_tilt_rad": round(worst_tilt_rad, 5),
                "max_tilt_deg": round(math.degrees(worst_tilt_rad), 2),
                "worst_frame": worst_frame,
                "num_tilted_frames": len(tilted_frames),
            },
            thresholds={"max_tilt_rad": limit_rad},
            route=FindingRoute.PROPOSAL,
            proposal={"action": "LEVEL_PITCH_ROLL"},
            intervals=((tilted_frames[0], tilted_frames[-1]),),
        )
    ]


def check_required_attributes(
    track: Track,
    required_attributes: Sequence[str],
) -> List[Finding9DOF]:
    """Detects ``CLS-ATTR`` (missing or blank required attributes on track keyframes)."""
    if not required_attributes:
        return []
    findings: List[Finding9DOF] = []
    for ks in track.shapes:
        if ks.outside:
            continue
        attrs = ks.attributes or {}
        missing = [req for req in required_attributes if attrs.get(req) in (None, "")]
        if missing:
            findings.append(
                Finding9DOF(
                    finding_id=f"{track.track_id}_attr_{ks.frame}",
                    track_id=track.track_id,
                    component=FindingComponent.TAXONOMY,
                    rule_id="G02",
                    finding_type="MISSING_REQUIRED_ATTRIBUTE",
                    severity="WARNING",
                    frames=(ks.frame, ks.frame),
                    message=f"Track {track.track_id} frame {ks.frame} missing required attributes: {', '.join(missing)}.",
                    measurements={"missing_attributes": missing},
                    thresholds={"required_attributes": list(required_attributes)},
                    route=FindingRoute.REVIEWER,
                    intervals=((ks.frame, ks.frame),),
                )
            )
    return findings


def check_fragmented_tracks(
    tracks: Sequence[Track],
    *,
    max_gap_frames: int,
    max_link_distance_m: float,
    ego: Optional[EgoPoses] = None,
    hold_frames_limit: Optional[int] = None,
) -> List[Finding9DOF]:
    """
    Detects ``TRK-FRAG`` (accidental split of one continuous visible object across two track IDs).

    Strictly respects P-004 rules G09 & G15 (``merge_allowed: false``):
    - Only evaluates gaps ``<= min(max_gap_frames, hold_frames_limit - 1)`` so legitimate new-ID
      reappearances after long occlusion are NEVER flagged as fragmentation.
    - Never proposes silent track merging; routes directly to human review.
    """
    gap_cap = coerce_int_param(max_gap_frames, "max_gap_frames")
    if hold_frames_limit is not None:
        gap_cap = min(gap_cap, max(0, int(hold_frames_limit) - 1))
    dist_cap = coerce_float64(max_link_distance_m, "max_link_distance_m")
    if gap_cap <= 0:
        return []

    endpoints: List[Tuple[Track, int, int, np.ndarray, np.ndarray, np.ndarray]] = []
    for t in tracks:
        vis = [ks for ks in t.shapes if not ks.outside]
        if not vis:
            continue
        vis_sorted = sorted(vis, key=lambda s: s.frame)
        f_start, f_end = vis_sorted[0].frame, vis_sorted[-1].frame
        c_start = np.asarray(vis_sorted[0].cuboid.center, dtype=np.float64)
        c_end = np.asarray(vis_sorted[-1].cuboid.center, dtype=np.float64)
        if ego is not None and f_start in ego and f_end in ego:
            ef_s = ego.get(f_start)
            ef_e = ego.get(f_end)
            if ef_s is not None and ef_e is not None:
                p_s = ef_s.pose
                p_e = ef_e.pose
                c_start = p_s[:3, :3] @ c_start + p_s[:3, 3]
                c_end = p_e[:3, :3] @ c_end + p_e[:3, 3]
        med_dims = np.median(np.array([s.cuboid.dims for s in vis_sorted], dtype=np.float64), axis=0)
        endpoints.append((t, f_start, f_end, c_start, c_end, med_dims))

    findings: List[Finding9DOF] = []
    for i, (ta, _, end_a, _, pos_end_a, dims_a) in enumerate(endpoints):
        for j, (tb, start_b, _, pos_start_b, _, dims_b) in enumerate(endpoints):
            if i == j or ta.label.upper() != tb.label.upper():
                continue
            gap = start_b - end_a
            if not (1 <= gap <= gap_cap):
                continue
            dist = float(np.linalg.norm(pos_start_b - pos_end_a))
            if dist > dist_cap:
                continue
            rel_dim_diff = float(np.max(np.abs(dims_a - dims_b) / np.maximum(0.1, dims_a)))
            if rel_dim_diff > 0.25:
                continue
            findings.append(
                Finding9DOF(
                    finding_id=f"frag_{ta.track_id}_{tb.track_id}_{end_a}_{start_b}",
                    track_id=ta.track_id,
                    component=FindingComponent.IDENTITY,
                    rule_id="G08",
                    finding_type="FRAGMENTED_TRACK",
                    severity="WARNING",
                    frames=(end_a, start_b),
                    message=(
                        f"Track {ta.track_id} ends at frame {end_a} and same-class Track {tb.track_id} "
                        f"starts {gap} frame(s) later within {dist:.2f}m (verify unoccluded continuity vs G09/G15)."
                    ),
                    measurements={
                        "First_track_id": ta.track_id,
                        "second_track_id": tb.track_id,
                        "gap_frames": gap,
                        "link_distance_m": round(dist, 3),
                    },
                    thresholds={"max_gap_frames": gap_cap, "max_link_distance_m": dist_cap},
                    route=FindingRoute.REVIEWER,
                    intervals=((end_a, start_b),),
                    related_track_ids=(ta.track_id, tb.track_id),
                )
            )
    return findings



# Re-export Datumaro validator & S/K/Z/H/O/D matrix helpers for backward compatibility
from .datumaro_validator import (  # noqa: E402, F401
    _col_letter,
    build_skzhod_matrix,
    export_skzhod_xlsx,
    validate_datumaro_3d_export,
)
