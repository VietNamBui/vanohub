# pyright: reportMissingImports=false, reportUnknownVariableType=false, reportUnknownMemberType=false, reportUnknownParameterType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false
"""
checker_9dof.py - Tier-1 9-DOF Deterministic QA/QC Checker.

Evaluates 3D tracks against geometric invariants, ego-motion consistency,
and policy rules (G01-G16):
1. Orientation (9-DOF):
   - Full 3D rotation geodesic angular continuity (no raw Euler subtraction)
   - 180° Heading Inversion against world velocity vector
   - Slope / road-normal misalignment vs ground plane
2. Position:
   - Road penetration & floating cuboids (vs RANSAC ground plane)
   - Teleportation & excessive velocity in world coordinates
   - Stationary object stability under ego-motion
3. Dimension:
   - Rigidity across frames (low jitter)
   - QĐ-010 X-Forward vehicle convention (dx >= dy)
4. Observability & Lifecycle:
   - Point support vs range-dependent expected curve
   - G08 (hold limit), G16 (short appearance outside)
5. Track-level aggregation:
   - Consolidates frame-level errors into single root-cause findings to avoid alert fatigue.
   - Generates advisory autofix proposals (never applied silently).
"""

from __future__ import annotations

import math
import uuid
from dataclasses import asdict, dataclass
from enum import Enum
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple, Union

import numpy as np

from .cuboid9 import Cuboid9, MAX_7DOF_ROLL_PITCH_RAD
from .geometry_3d import (
    audit_visible_face_tightness,
    check_multi_track_id_switches,
)
from .ground_plane import (
    ConcentricZoneGroundModel,
    GroundSegmentationResult,
    audit_ground_contact_asymmetric,
)
from .kinematics_rts import rts_smooth_track_world
from .lshape import audit_static_lshape_yaw
from .observability import ExpectedPointsModel, TrackLifecycleEvaluator
from .policy import PolicyRules
from .projection import CameraRig, audit_frustum_2d_3d_consistency
from .range_image import (
    BoxVisibility,
    SphericalRangeImage,
    discover_unlabeled_foreground,
    evaluate_boxes_visibility_batch,
)
from .rotation import euler_xyz_to_matrix, geodesic_distances_batch
from .track import (
    EgoPoses,
    Track,
    TrackFrame,
    accumulate_canonical_points,
    audit_canonical_track_drift,
)


class FindingComponent(str, Enum):
    POSITION = "position"
    DIMENSION = "dimension"
    ORIENTATION = "orientation"
    IDENTITY = "identity"
    OBSERVABILITY = "observability"
    SCHEMA = "schema"
    TAXONOMY = "taxonomy"


class FindingRoute(str, Enum):
    CLEAR = "clear"
    PROPOSAL = "proposal"
    AMBIGUOUS_TIER2 = "tier2_referee"
    REVIEWER = "reviewer"


def _contiguous_intervals(frames: Sequence[int]) -> Tuple[Tuple[int, int], ...]:
    if not frames:
        return ()
    ordered = sorted(set(int(f) for f in frames))
    spans: List[Tuple[int, int]] = []
    s = p = ordered[0]
    for f in ordered[1:]:
        if f == p + 1:
            p = f
        else:
            spans.append((s, p))
            s = p = f
    spans.append((s, p))
    return tuple(spans)


@dataclass(frozen=True)
class Finding9DOF:
    finding_id: str
    track_id: Optional[Union[int, str]]
    component: FindingComponent
    rule_id: str
    finding_type: str
    severity: str  # ADVISORY | WARNING | BLOCKER
    frames: Tuple[int, int]
    message: str
    measurements: Dict[str, Any]
    thresholds: Dict[str, Any]
    route: FindingRoute
    proposal: Optional[Dict[str, Any]] = None
    evaluation_status: str = "EVALUATED"  # EVALUATED | PROVISIONAL_EVIDENCE | NOT_EVALUABLE
    intervals: Tuple[Tuple[int, int], ...] = ()
    candidate_id: Optional[str] = None
    related_track_ids: Tuple[Union[int, str], ...] = ()

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["component"] = self.component.value
        d["route"] = self.route.value
        return d


CLASS_DIMENSION_PRIORS: Dict[str, Dict[str, Tuple[float, float]]] = {
    "VEHICLE": {"dx": (2.5, 7.5), "dy": (1.4, 2.8), "dz": (1.0, 2.8)},
    "CAR": {"dx": (2.5, 6.0), "dy": (1.4, 2.5), "dz": (1.0, 2.2)},
    "TRUCK": {"dx": (4.5, 18.0), "dy": (1.8, 3.2), "dz": (1.8, 4.5)},
    "BUS": {"dx": (6.0, 15.0), "dy": (2.0, 3.2), "dz": (2.2, 4.2)},
    "PEDESTRIAN": {"dx": (0.3, 1.2), "dy": (0.3, 1.2), "dz": (1.0, 2.2)},
    "CYCLIST": {"dx": (1.2, 2.5), "dy": (0.4, 1.2), "dz": (1.0, 2.0)},
    "BICYCLE": {"dx": (1.0, 2.2), "dy": (0.3, 1.0), "dz": (0.8, 1.6)},
    "MOTORCYCLE": {"dx": (1.2, 2.6), "dy": (0.5, 1.2), "dz": (0.8, 1.8)},
    "SIGN": {"dx": (0.1, 2.5), "dy": (0.1, 2.5), "dz": (0.5, 3.5)},
}

VALID_TAXONOMY = {
    "VEHICLE", "CAR", "TRUCK", "BUS", "PEDESTRIAN", "CYCLIST", "BICYCLE", "MOTORCYCLE",
    "SIGN", "TRAFFIC_SIGN", "TRAFFIC_LIGHT", "ANIMAL", "OBSTACLE"
}


class Checker9DOF:
    """Tier-1 Deterministic 9-DOF QA/QC Engine."""

    policy: Optional[PolicyRules]
    points_model: ExpectedPointsModel
    ground_model: ConcentricZoneGroundModel
    lifecycle_evaluator: TrackLifecycleEvaluator
    max_speed_mps: float
    max_dim_jitter_ratio: float
    max_angular_jerk_deg: float
    max_slope_tilt_deg: float
    ground_penetration_m: float
    floating_threshold_m: float
    require_ego_for_kinematics: bool
    enforce_7dof_yaw_only: bool
    max_7dof_roll_pitch_rad: float

    def __init__(
        self,
        policy: Optional[PolicyRules] = None,
        points_model: Optional[ExpectedPointsModel] = None,
        ground_model: Optional[ConcentricZoneGroundModel] = None,
        max_speed_mps: float = 40.0,
        max_dim_jitter_ratio: float = 0.08,
        max_angular_jerk_deg: float = 45.0,
        max_slope_tilt_deg: float = 15.0,
        ground_penetration_m: float = 0.15,
        floating_threshold_m: float = 0.35,
        require_ego_for_kinematics: Optional[bool] = None,
        enforce_7dof_yaw_only: bool = False,
        max_7dof_roll_pitch_rad: float = MAX_7DOF_ROLL_PITCH_RAD,
    ) -> None:
        self.policy = policy
        self.points_model = points_model or ExpectedPointsModel()
        self.ground_model = ground_model or ConcentricZoneGroundModel()
        self.lifecycle_evaluator = TrackLifecycleEvaluator(policy=policy, points_model=self.points_model)

        self.max_speed_mps = max_speed_mps
        self.max_dim_jitter_ratio = max_dim_jitter_ratio
        self.max_angular_jerk_deg = max_angular_jerk_deg
        self.max_slope_tilt_deg = max_slope_tilt_deg
        self.ground_penetration_m = ground_penetration_m
        self.floating_threshold_m = floating_threshold_m
        # Enforce strict ego-pose requirement when policy is bound or explicitly enabled (PIPELINE.md §3.2 P4)
        self.require_ego_for_kinematics = (
            bool(policy is not None) if require_ego_for_kinematics is None else bool(require_ego_for_kinematics)
        )
        self.enforce_7dof_yaw_only = bool(enforce_7dof_yaw_only)
        self.max_7dof_roll_pitch_rad = float(max_7dof_roll_pitch_rad)

    def _apply_policy_evaluability(self, finding: Finding9DOF) -> Finding9DOF:
        """Annotates finding with PolicyRules evaluability so draft/null rules never claim approved violations."""
        if self.policy is None or finding.evaluation_status == "NOT_EVALUABLE":
            return finding
        try:
            ev = self.policy.evaluability(finding.rule_id)
            can_assert = self.policy.can_assert_violation(finding.rule_id)
        except Exception:
            return finding

        if can_assert:
            return finding

        meas = dict(finding.measurements)
        meas["policy_assertable"] = False
        meas["policy_status"] = ev.status
        if ev.missing:
            meas["missing_policy_parameters"] = list(ev.missing)

        new_sev = finding.severity
        # Rules with null parameters cannot assert hard BLOCKER policy verdicts
        if ev.missing and new_sev == "BLOCKER":
            new_sev = "WARNING"

        return Finding9DOF(
            finding_id=finding.finding_id,
            track_id=finding.track_id,
            component=finding.component,
            rule_id=finding.rule_id,
            finding_type=finding.finding_type,
            severity=new_sev,
            frames=finding.frames,
            message=finding.message,
            measurements=meas,
            thresholds=finding.thresholds,
            route=finding.route,
            proposal=finding.proposal,
            evaluation_status="PROVISIONAL_EVIDENCE",
            intervals=finding.intervals,
            candidate_id=finding.candidate_id,
            related_track_ids=finding.related_track_ids,
        )

    def _finalize_findings(self, findings: List[Finding9DOF]) -> List[Finding9DOF]:
        if self.policy is None:
            return findings
        return [self._apply_policy_evaluability(f) for f in findings]

    def check_cuboid_schema(
        self,
        cuboid: Union[Cuboid9, Sequence[float], Dict[str, Any]],
        track_id: Union[int, str],
        frame: int,
        label: str,
        *,
        enforce_7dof: Optional[bool] = None,
        max_roll_pitch_rad: Optional[float] = None,
    ) -> List[Finding9DOF]:
        """
        Validates individual cuboid coordinate integrity, non-negative dimensions,
        spatial perception bounds, 7-DoF yaw-only constraint, and class taxonomy (G01, G04, G05).
        Accepts Cuboid9 object, 7-DoF array [cx,cy,cz,dx,dy,dz,rz], >=9-element CVAT array, or dict.
        """
        findings: List[Finding9DOF] = []
        enforce = self.enforce_7dof_yaw_only if enforce_7dof is None else bool(enforce_7dof)
        tol_rp = self.max_7dof_roll_pitch_rad if max_roll_pitch_rad is None else float(max_roll_pitch_rad)

        if isinstance(cuboid, Cuboid9):
            center = cuboid.center
            dims = cuboid.dims
            rx, ry, rz = cuboid.euler_xyz
        elif isinstance(cuboid, (list, tuple, np.ndarray)):
            raw = np.array(cuboid, dtype=float).flatten()
            if len(raw) == 7:
                # Canonical 7-DoF autonomous driving layout: [cx, cy, cz, dx, dy, dz, rz]
                center = raw[0:3]
                dims = raw[3:6]
                rx, ry, rz = 0.0, 0.0, float(raw[6])
            elif len(raw) >= 9:
                # CVAT 16-float storage layout: [cx, cy, cz, rx, ry, rz, dx, dy, dz, 0, ...]
                center = raw[0:3]
                rx, ry, rz = float(raw[3]), float(raw[4]), float(raw[5])
                dims = raw[6:9]
            else:
                findings.append(Finding9DOF(
                    finding_id=f"{track_id}_corrupt_{frame}",
                    track_id=track_id,
                    component=FindingComponent.SCHEMA,
                    rule_id="G04",
                    finding_type="CORRUPTED_COORDINATES",
                    severity="BLOCKER",
                    frames=(frame, frame),
                    message=(
                        f"Track {track_id} on frame {frame} has invalid array length "
                        f"(expected 7-DoF [cx,cy,cz,dx,dy,dz,rz] or >= 9 CVAT values, got {len(raw)})."
                    ),
                    measurements={"raw_length": len(raw)},
                    thresholds={},
                    route=FindingRoute.REVIEWER,
                ))
                return findings
        elif isinstance(cuboid, dict):
            center = np.array(cuboid.get("center", [0, 0, 0]), dtype=float)
            dims = np.array(cuboid.get("dims", [0, 0, 0]), dtype=float)
            rx_val = cuboid.get("rx") if cuboid.get("rx") is not None else cuboid.get("roll", 0.0)
            ry_val = cuboid.get("ry") if cuboid.get("ry") is not None else cuboid.get("pitch", 0.0)
            rz_val = cuboid.get("rz") if cuboid.get("rz") is not None else cuboid.get("yaw", 0.0)
            rx = float(rx_val if rx_val is not None else 0.0)
            ry = float(ry_val if ry_val is not None else 0.0)
            rz = float(rz_val if rz_val is not None else 0.0)
        else:
            raise TypeError(f"Unsupported cuboid type: {type(cuboid)}")

        # 1. NaN / Inf corruption (including rx, ry, rz slots)
        if not isinstance(cuboid, Cuboid9):
            arr = np.concatenate([center, dims, [rx, ry, rz]])
            if np.any(np.isnan(arr)) or np.any(np.isinf(arr)):
                findings.append(Finding9DOF(
                    finding_id=f"{track_id}_corrupt_{frame}",
                    track_id=track_id,
                    component=FindingComponent.SCHEMA,
                    rule_id="G04",
                    finding_type="CORRUPTED_COORDINATES",
                    severity="BLOCKER",
                    frames=(frame, frame),
                    message=f"Track {track_id} on frame {frame} contains NaN or Inf floating point values.",
                    measurements={
                        "center": [float(x) if math.isfinite(float(x)) else None for x in center],
                        "dims": [float(x) if math.isfinite(float(x)) else None for x in dims],
                        "euler_xyz": [
                            float(x) if math.isfinite(float(x)) else None for x in (rx, ry, rz)
                        ],
                    },
                    thresholds={},
                    route=FindingRoute.REVIEWER,
                ))
                return findings

        # 2. Positive dimensions
        if float(dims[0]) <= 0.001 or float(dims[1]) <= 0.001 or float(dims[2]) <= 0.001:
            findings.append(Finding9DOF(
                finding_id=f"{track_id}_nonpos_dim_{frame}",
                track_id=track_id,
                component=FindingComponent.SCHEMA,
                rule_id="G04",
                finding_type="INVALID_DIMENSIONS",
                severity="BLOCKER",
                frames=(frame, frame),
                message=f"Track {track_id} on frame {frame} has non-positive dimension: dims={dims.tolist()}.",
                measurements={"dims": dims.tolist()},
                thresholds={"min_dimension_m": 0.001},
                route=FindingRoute.REVIEWER,
            ))

        # 3. Spatial bounds check
        cx, cy, cz = center
        if abs(cx) > 150.0 or abs(cy) > 150.0 or abs(cz) > 40.0:
            findings.append(Finding9DOF(
                finding_id=f"{track_id}_oob_{frame}",
                track_id=track_id,
                component=FindingComponent.POSITION,
                rule_id="G05",
                finding_type="OUT_OF_BOUNDS_SPATIAL",
                severity="BLOCKER",
                frames=(frame, frame),
                message=f"Track {track_id} on frame {frame} at [{cx:.1f}, {cy:.1f}, {cz:.1f}] exceeds perception bounds (|x,y|<=150m, |z|<=40m).",
                measurements={"center": [float(cx), float(cy), float(cz)]},
                thresholds={"max_xy_m": 150.0, "max_z_m": 40.0},
                route=FindingRoute.REVIEWER,
            ))

        # 4. 7-DoF Yaw-Only Constraint: autonomous driving cuboids must not pitch/roll (rx=0, ry=0)
        if enforce and (abs(rx) > tol_rp or abs(ry) > tol_rp):
            if isinstance(cuboid, Cuboid9):
                rz_after = float(cuboid.yaw)
            else:
                R_cur = euler_xyz_to_matrix(rx, ry, rz)
                rz_after = float(math.atan2(R_cur[1, 0], R_cur[0, 0]))
            findings.append(Finding9DOF(
                finding_id=f"{track_id}_non_7dof_tilt_{frame}",
                track_id=track_id,
                component=FindingComponent.ORIENTATION,
                rule_id="G04",
                finding_type="NON_ZERO_ROLL_PITCH_7DOF",
                severity="BLOCKER",
                frames=(frame, frame),
                message=(
                    f"Track {track_id} on frame {frame} violates 7-DoF yaw-only constraint: "
                    f"non-zero roll/pitch rx={rx:.5f} rad, ry={ry:.5f} rad (limit <= {tol_rp:.4g} rad). "
                    f"Cuboids must only yaw around +Z."
                ),
                measurements={
                    "rx_rad": round(float(rx), 6),
                    "ry_rad": round(float(ry), 6),
                    "rz_rad": round(float(rz), 6),
                    "rx_deg": round(math.degrees(float(rx)), 4),
                    "ry_deg": round(math.degrees(float(ry)), 4),
                },
                thresholds={"max_roll_pitch_rad": float(tol_rp)},
                route=FindingRoute.PROPOSAL,
                proposal={
                    "action": "LEVEL_PITCH_ROLL",
                    "before_euler_xyz": [round(float(rx), 6), round(float(ry), 6), round(float(rz), 6)],
                    "after_euler_xyz": [0.0, 0.0, round(float(rz_after), 6)],
                    "after_7dof": [
                        round(float(cx), 4),
                        round(float(cy), 4),
                        round(float(cz), 4),
                        round(float(dims[0]), 4),
                        round(float(dims[1]), 4),
                        round(float(dims[2]), 4),
                        round(float(rz_after), 6),
                    ],
                },
                intervals=((frame, frame),),
            ))

        # 5. Taxonomy check
        clean_label = str(label).upper().strip()
        if clean_label not in VALID_TAXONOMY and not any(v in clean_label for v in ("VEHICLE", "CAR", "TRUCK", "BUS", "PEDESTRIAN", "CYCLIST")):
            findings.append(Finding9DOF(
                finding_id=f"{track_id}_taxonomy_{frame}",
                track_id=track_id,
                component=FindingComponent.TAXONOMY,
                rule_id="G01",
                finding_type="INVALID_TAXONOMY",
                severity="WARNING",
                frames=(frame, frame),
                message=f"Track {track_id} has unapproved class '{label}' not in project taxonomy.",
                measurements={"label": label},
                thresholds={"valid_classes": sorted(list(VALID_TAXONOMY))},
                route=FindingRoute.REVIEWER,
            ))

        return findings

    def check_class_dimension_prior(
        self,
        cuboid: Cuboid9,
        label: str,
        track_id: Union[int, str],
        frame: int,
    ) -> List[Finding9DOF]:
        """
        Validates dimensions against physical priors for standard classes.
        """
        findings: List[Finding9DOF] = []
        clean_label = str(label).upper().strip()
        prior: Optional[Dict[str, Tuple[float, float]]] = None
        for k, v in CLASS_DIMENSION_PRIORS.items():
            if k in clean_label:
                prior = v
                break
        if not prior:
            return findings

        dx, dy, dz = cuboid.dims
        min_dx, max_dx = prior["dx"]
        min_dy, max_dy = prior["dy"]
        min_dz, max_dz = prior["dz"]

        is_anomaly = (
            dx < min_dx or dx > max_dx or
            dy < min_dy or dy > max_dy or
            dz < min_dz or dz > max_dz
        )
        if is_anomaly:
            findings.append(Finding9DOF(
                finding_id=f"{track_id}_class_size_{frame}",
                track_id=track_id,
                component=FindingComponent.DIMENSION,
                rule_id="G04",
                finding_type="CLASS_SIZE_ANOMALY",
                severity="WARNING",
                frames=(frame, frame),
                message=(
                    f"Track {track_id} ({label}) dims [{dx:.2f}, {dy:.2f}, {dz:.2f}]m deviate from "
                    f"typical {clean_label} prior (dx/L:[{min_dx}-{max_dx}], dy/W:[{min_dy}-{max_dy}], dz/H:[{min_dz}-{max_dz}])."
                ),
                measurements={"dims": [float(dx), float(dy), float(dz)], "class": clean_label},
                thresholds={"priors": prior},
                route=FindingRoute.REVIEWER,
            ))
        return findings

    def check_track(
        self,
        track: Track,
        ego: Optional[EgoPoses] = None,
        ground_plane: Optional[Tuple[float, float, float, float]] = None,
        point_counts: Optional[Mapping[int, int]] = None,
        *,
        ground_planes_by_frame: Optional[Mapping[int, Tuple[float, float, float, float]]] = None,
        ground_segs_by_frame: Optional[Mapping[int, GroundSegmentationResult]] = None,
        pre_materialised: Optional[Dict[int, TrackFrame]] = None,
    ) -> List[Finding9DOF]:
        """
        Runs comprehensive 9-DOF Tier-1 checks on a single Track.
        """
        findings: List[Finding9DOF] = []
        tid = track.track_id
        label = str(track.label).upper()
        is_vehicle = any(v in label for v in ("VEHICLE", "CAR", "TRUCK", "BUS"))
        is_articulated = any(v in label for v in ("PEDESTRIAN", "ANIMAL"))

        # 0. Raw Keyframe Schema Validation (G01 / G04 / 7-DoF yaw-only)
        non_7dof_findings: List[Finding9DOF] = []
        for ks in track.shapes:
            if ks.visible and not ks.outside:
                schema_findings = self.check_cuboid_schema(ks.cuboid, tid, ks.frame, label)
                if schema_findings:
                    for sf in schema_findings:
                        if sf.finding_type == "NON_ZERO_ROLL_PITCH_7DOF":
                            non_7dof_findings.append(sf)
                        else:
                            findings.append(sf)
                    if any(f.finding_type in ("CORRUPTED_COORDINATES", "INVALID_DIMENSIONS") for f in schema_findings):
                        return self._finalize_findings(findings)

        if non_7dof_findings:
            rp_frames = [sf.frames[0] for sf in non_7dof_findings]
            rp_spans = _contiguous_intervals(rp_frames)
            worst_sf = max(
                non_7dof_findings,
                key=lambda sf: max(
                    abs(float(sf.measurements.get("rx_rad", 0.0))),
                    abs(float(sf.measurements.get("ry_rad", 0.0))),
                ),
            )
            findings.append(Finding9DOF(
                finding_id=f"{tid}_non_7dof_tilt_{rp_spans[0][0]}_{rp_spans[-1][1]}",
                track_id=tid,
                component=FindingComponent.ORIENTATION,
                rule_id="G04",
                finding_type="NON_ZERO_ROLL_PITCH_7DOF",
                severity="BLOCKER",
                frames=(rp_spans[0][0], rp_spans[-1][1]),
                message=(
                    f"Track {tid} violates 7-DoF yaw-only constraint on {len(rp_frames)} keyframe(s) "
                    f"(worst frame {worst_sf.frames[0]}: rx={worst_sf.measurements.get('rx_rad', 0.0):.5f} rad, "
                    f"ry={worst_sf.measurements.get('ry_rad', 0.0):.5f} rad). Cuboids must only yaw around +Z."
                ),
                measurements={
                    **worst_sf.measurements,
                    "worst_frame": worst_sf.frames[0],
                    "num_tilted_keyframes": len(rp_frames),
                },
                thresholds=worst_sf.thresholds,
                route=FindingRoute.PROPOSAL,
                proposal=worst_sf.proposal,
                intervals=rp_spans,
            ))

        # 1. Materialise track frames (including interpolated frames)
        materialised = pre_materialised if pre_materialised is not None else track.materialise(ego=ego, use_ego=True)
        sorted_frames = sorted(f for f, s in materialised.items() if s.visible)
        if not sorted_frames:
            return self._finalize_findings(findings)

        # 2. Dimension Rigidity Check (G11) — allow posture variation for articulated pedestrians/animals
        dims_list = np.array([materialised[f].cuboid.dims for f in sorted_frames], dtype=float)
        if (
            len(dims_list) <= 1
            or (
                float(np.ptp(dims_list[:, 0])) <= 1e-9
                and float(np.ptp(dims_list[:, 1])) <= 1e-9
                and float(np.ptp(dims_list[:, 2])) <= 1e-9
            )
        ):
            median_dims = dims_list[0]
            dev = np.zeros_like(dims_list)
            max_dev = 0.0
        else:
            median_dims = np.median(dims_list, axis=0)
            dev = np.abs(dims_list - median_dims) / np.maximum(median_dims, 1e-4)
            max_dev = float(np.max(dev))
        jitter_limit = max(0.22, self.max_dim_jitter_ratio * 2.5) if is_articulated else self.max_dim_jitter_ratio

        if max_dev > jitter_limit:
            bad_frames = [
                sorted_frames[idx]
                for idx in range(len(sorted_frames))
                if float(np.max(dev[idx])) > jitter_limit
            ]
            spans = _contiguous_intervals(bad_frames or sorted_frames)
            findings.append(Finding9DOF(
                finding_id=f"{tid}_dim_jitter_{uuid.uuid4().hex[:6]}",
                track_id=tid,
                component=FindingComponent.DIMENSION,
                rule_id="G11",
                finding_type="DIMENSION_JITTER",
                severity="WARNING" if max_dev < 0.20 else "BLOCKER",
                frames=(spans[0][0], spans[-1][1]),
                message=(
                    f"Track {tid} dimensions fluctuate by {max_dev * 100:.1f}% across frames "
                    f"(> {jitter_limit * 100:.1f}% threshold). Rigid bodies must have fixed dims."
                ),
                measurements={"max_deviation_ratio": max_dev, "median_dims": median_dims.tolist()},
                thresholds={"max_dim_jitter_ratio": jitter_limit},
                route=FindingRoute.PROPOSAL,
                proposal={"action": "LOCK_MEDIAN_DIMS", "new_dims": median_dims.tolist()},
                intervals=spans,
            ))

        # 3. QĐ-010 Local Forward Axis Check (G04 / G11: dx >= dy for vehicles)
        if is_vehicle and (median_dims[0] < median_dims[1] * 0.95):
            turn_sign = 1
            if ego is not None and len(sorted_frames) >= 2:
                ef0 = ego.get(sorted_frames[0])
                ef1 = ego.get(sorted_frames[-1])
                if ef0 is not None and ef1 is not None:
                    p0 = ef0.pose[:2, :3] @ materialised[sorted_frames[0]].cuboid.center + ef0.pose[:2, 3]
                    p1 = ef1.pose[:2, :3] @ materialised[sorted_frames[-1]].cuboid.center + ef1.pose[:2, 3]
                    dt_all = max(0.1, abs(float(ef1.timestamp - ef0.timestamp)))
                    disp_xy = p1 - p0
                    disp_norm = float(math.hypot(float(disp_xy[0]), float(disp_xy[1])))
                    if disp_norm / dt_all >= 1.0:
                        r0_w = ef0.pose[:3, :3] @ materialised[sorted_frames[0]].cuboid.rotation
                        # Turning +90 deg maps old -Y to new +X? Wait: R @ rot_z(+pi/2) has col 0 = R[:, 1] (+Y)!
                        dot_plus90 = float(r0_w[0, 1] * disp_xy[0] + r0_w[1, 1] * disp_xy[1])
                        if dot_plus90 < -0.15 * disp_norm:
                            turn_sign = -1
            spans = _contiguous_intervals(sorted_frames)
            findings.append(Finding9DOF(
                finding_id=f"{tid}_axis_violation_{uuid.uuid4().hex[:6]}",
                track_id=tid,
                component=FindingComponent.DIMENSION,
                rule_id="G04",
                finding_type="QD010_AXIS_SWAP",
                severity="BLOCKER",
                frames=(sorted_frames[0], sorted_frames[-1]),
                message=(
                    f"Track {tid} forward length dx={median_dims[0]:.2f}m < width dy={median_dims[1]:.2f}m. "
                    f"Violates QĐ-010 forward X-axis convention."
                ),
                measurements={"median_dims": median_dims.tolist(), "turn_sign": turn_sign},
                thresholds={"min_dx_dy_ratio": 0.95},
                route=FindingRoute.PROPOSAL,
                proposal={"action": "SWAP_LENGTH_WIDTH_AND_TURN_90", "turn_sign": turn_sign},
                intervals=spans,
            ))

        # 3b. Class Dimension Prior Check
        rep_box = (
            materialised[sorted_frames[0]].cuboid
            if max_dev <= 1e-6
            else Cuboid9.from_yaw([0.0, 0.0, 0.0], median_dims, 0.0)
        )
        prior_findings = self.check_class_dimension_prior(rep_box, label, tid, sorted_frames[0])
        if prior_findings:
            findings.extend(prior_findings)
        elif max_dev > 1e-6:
            for f in sorted_frames:
                findings.extend(self.check_class_dimension_prior(materialised[f].cuboid, label, tid, f))

        # 4. Kinematics, World Velocity, Heading Inversion & Angular Continuity
        has_full_ego = ego is not None and all(f in ego for f in sorted_frames)
        if len(sorted_frames) >= 2 and self.require_ego_for_kinematics and not has_full_ego:
            findings.append(Finding9DOF(
                finding_id=f"{tid}_kinematics_not_evaluable_{sorted_frames[0]}",
                track_id=tid,
                component=FindingComponent.POSITION,
                rule_id="G11",
                finding_type="WORLD_KINEMATICS_NOT_EVALUABLE",
                severity="ADVISORY",
                frames=(sorted_frames[0], sorted_frames[-1]),
                message=(
                    f"Track {tid} world-frame kinematics cannot be evaluated: missing ego_pose/timestamp "
                    f"for one or more frames (never substitute sensor coordinates)."
                ),
                measurements={"missing": ["ego_pose", "timestamp"]},
                thresholds={},
                route=FindingRoute.REVIEWER,
                evaluation_status="NOT_EVALUABLE",
            ))
        else:
            n_vis = len(sorted_frames)
            c_world_arr = np.empty((n_vis, 3), dtype=float)
            R_world_arr = np.empty((n_vis, 3, 3), dtype=float)
            ts_arr = np.empty(n_vis, dtype=float)
            is_kf_arr = np.empty(n_vis, dtype=bool)
            for idx_f, frm in enumerate(sorted_frames):
                st_f = materialised[frm]
                bx = st_f.cuboid
                is_kf_arr[idx_f] = st_f.is_keyframe
                ef = ego.get(frm) if ego is not None else None
                if ef is not None:
                    R_e = ef.pose[:3, :3]
                    c_world_arr[idx_f] = R_e @ bx.center + ef.pose[:3, 3]
                    R_world_arr[idx_f] = R_e @ bx.rotation
                    ts_arr[idx_f] = float(ef.timestamp)
                else:
                    c_world_arr[idx_f] = bx.center
                    R_world_arr[idx_f] = bx.rotation
                    ts_arr[idx_f] = float(frm) * 0.1

            rts_diag = None
            if n_vis >= 5:
                yaw_w_arr = np.arctan2(R_world_arr[:, 1, 0], R_world_arr[:, 0, 0])
                rts_diag = rts_smooth_track_world(
                    materialised,
                    ego=ego,
                    is_vehicle=is_vehicle,
                    pre_frames=sorted_frames,
                    pre_pos_world=c_world_arr[:, :2],
                    pre_yaw_world=yaw_w_arr,
                    pre_ts=ts_arr,
                    pre_is_kf=is_kf_arr,
                )

            ang_dists_deg = (
                np.degrees(geodesic_distances_batch(R_world_arr[:-1], R_world_arr[1:]))
                if n_vis >= 2
                else np.empty(0, dtype=float)
            )
            inversion_frames_set: set[int] = set()
            inverted_step_count = 0
            moving_step_count = 0
            max_inv_speed = 0.0
            for i in range(n_vis - 1):
                f1, f2 = sorted_frames[i], sorted_frames[i + 1]
                c1_w = c_world_arr[i]
                c2_w = c_world_arr[i + 1]
                R1_w = R_world_arr[i]
                R2_w = R_world_arr[i + 1]
                ang_dist_deg = float(ang_dists_deg[i])
                dt = max(0.01, abs(float(ts_arr[i + 1] - ts_arr[i])))

                dx_w = float(c2_w[0] - c1_w[0])
                dy_w = float(c2_w[1] - c1_w[1])
                dist = math.hypot(dx_w, dy_w)
                speed = dist / dt

                # A. Teleportation
                if speed > self.max_speed_mps:
                    findings.append(Finding9DOF(
                        finding_id=f"{tid}_teleport_{f1}_{f2}",
                        track_id=tid,
                        component=FindingComponent.POSITION,
                        rule_id="G11",
                        finding_type="ID_SHIFT_TELEPORTATION",
                        severity="BLOCKER",
                        frames=(f1, f2),
                        message=(
                            f"Track {tid} teleported {dist:.2f}m at {speed:.1f} m/s "
                            f"(> {self.max_speed_mps} m/s) between frames {f1} and {f2}."
                        ),
                        measurements={"speed_mps": speed, "displacement_m": dist, "dt_seconds": dt},
                        thresholds={"max_speed_mps": self.max_speed_mps},
                        route=FindingRoute.REVIEWER,
                        intervals=((f1, f2),),
                    ))
                    continue

                # B. Heading Inversion 180° (Moving vehicle drawn backwards, gated by RTS smoothed velocity)
                rts_speed_ok = True
                if rts_diag is not None:
                    vx_rts = float(rts_diag.smoothed_vel_world[i, 0])
                    vy_rts = float(rts_diag.smoothed_vel_world[i, 1])
                    rts_speed = math.hypot(vx_rts, vy_rts)
                    rts_speed_ok = rts_speed >= 1.0
                if is_vehicle and speed >= 1.0 and rts_speed_ok:
                    moving_step_count += 1
                    fwd_xy_norm = max(1e-6, math.hypot(float(R1_w[0, 0]), float(R1_w[1, 0])))
                    dot = (float(R1_w[0, 0]) * dx_w + float(R1_w[1, 0]) * dy_w) / (fwd_xy_norm * dist)
                    if dot < -0.5:
                        inverted_step_count += 1
                        max_inv_speed = max(max_inv_speed, speed)
                        inversion_frames_set.add(f1)
                        fwd2_norm = max(1e-6, math.hypot(float(R2_w[0, 0]), float(R2_w[1, 0])))
                        dot2 = (float(R2_w[0, 0]) * dx_w + float(R2_w[1, 0]) * dy_w) / (fwd2_norm * dist)
                        if dot2 < -0.5:
                            inversion_frames_set.add(f2)

                # C. 9-DOF Geodesic Angular Jerk (in World frame when ego available)
                if ang_dist_deg > self.max_angular_jerk_deg:
                    findings.append(Finding9DOF(
                        finding_id=f"{tid}_jerk_{f1}_{f2}",
                        track_id=tid,
                        component=FindingComponent.ORIENTATION,
                        rule_id="G11",
                        finding_type="ANGULAR_JERK_9DOF",
                        severity="WARNING",
                        frames=(f1, f2),
                        message=(
                            f"Track {tid} abrupt 9-DOF rotation jerk of {ang_dist_deg:.1f}° "
                            f"(> {self.max_angular_jerk_deg}° limit) between frames {f1} and {f2}."
                        ),
                        measurements={"angular_distance_deg": ang_dist_deg},
                        thresholds={"max_angular_jerk_deg": self.max_angular_jerk_deg},
                        route=FindingRoute.REVIEWER,
                        intervals=((f1, f2),),
                    ))

            # Consolidate Heading Inversion runs with exact contiguous intervals
            if inversion_frames_set:
                inversion_runs = sorted(inversion_frames_set)
                inv_intervals = _contiguous_intervals(inversion_runs)
                is_track_wide_inv = (
                    moving_step_count >= 1
                    and (inverted_step_count / max(1, moving_step_count)) >= 0.80
                    and len(inversion_runs) >= int(0.80 * n_vis)
                )
                inv_severity = (
                    "WARNING"
                    if (inverted_step_count == 1 and max_inv_speed < 2.2)
                    else "BLOCKER"
                )
                inv_proposal: Dict[str, Any] = {"action": "INVERT_HEADING_180"}
                if is_track_wide_inv:
                    inv_proposal["track_wide"] = True
                findings.append(Finding9DOF(
                    finding_id=f"{tid}_yaw_inversion_{inversion_runs[0]}_{inversion_runs[-1]}",
                    track_id=tid,
                    component=FindingComponent.ORIENTATION,
                    rule_id="G12",
                    finding_type="YAW_INVERSION_180",
                    severity=inv_severity,
                    frames=(inv_intervals[0][0], inv_intervals[-1][1]),
                    message=(
                        f"Track {tid} moving backwards relative to velocity across {len(inversion_runs)} "
                        f"frames ({inversion_runs[0]}..{inversion_runs[-1]}). Heading flipped 180°."
                    ),
                    measurements={
                        "num_inverted_frames": len(inversion_runs),
                        "frames": inversion_runs,
                        "max_inverted_speed_mps": round(max_inv_speed, 2),
                    },
                    thresholds={"heading_dot_vel_min": -0.5},
                    route=FindingRoute.PROPOSAL,
                    proposal=inv_proposal,
                    intervals=inv_intervals,
                ))

            # D. RTS World Trajectory Smoother: Single-Keyframe Jitter & Non-Holonomic Crabbing
            if rts_diag is not None:
                for out in rts_diag.jitter_outliers:
                    jf = int(out["frame"])
                    findings.append(Finding9DOF(
                        finding_id=f"{tid}_kf_jitter_{jf}",
                        track_id=tid,
                        component=FindingComponent.POSITION,
                        rule_id="G11",
                        finding_type="KEYFRAME_JITTER",
                        severity="WARNING",
                        frames=(jf, jf),
                        message=(
                            f"Track {tid} frame {jf} deviates {out['residual_m']:.2f}m from smoothed "
                            f"RTS world trajectory (median residual {out['median_track_residual_m']:.2f}m)."
                        ),
                        measurements=dict(out),
                        thresholds={"jitter_threshold_m": 0.28},
                        route=FindingRoute.REVIEWER,
                        intervals=((jf, jf),),
                    ))
                if rts_diag.crabbing_alert is not None:
                    ca = rts_diag.crabbing_alert
                    findings.append(Finding9DOF(
                        finding_id=f"{tid}_crabbing_{ca['frame_start']}_{ca['frame_end']}",
                        track_id=tid,
                        component=FindingComponent.ORIENTATION,
                        rule_id="G12",
                        finding_type="NON_HOLONOMIC_SLIP",
                        severity="WARNING",
                        frames=(ca["frame_start"], ca["frame_end"]),
                        message=(
                            f"Track {tid} exhibits non-holonomic lateral crabbing (mean slip {ca['mean_slip_deg']:.1f}°, "
                            f"lateral speed {ca['max_lateral_speed_mps']:.2f} m/s) across {ca['num_crab_frames']} frames."
                        ),
                        measurements=dict(ca),
                        thresholds={"max_slip_angle_deg": 20.0, "min_lateral_speed_mps": 0.85},
                        route=FindingRoute.REVIEWER,
                        intervals=((ca["frame_start"], ca["frame_end"]),),
                    ))

        # 5. Ground Plane: Per-Zone Local Plane / Per-Frame Plane Penetration & Floating
        for f in sorted_frames:
            s = materialised[f]
            box = s.cuboid
            resolved_plane: Optional[Tuple[float, float, float, float]] = None
            if ground_segs_by_frame is not None and f in ground_segs_by_frame:
                p_loc, ok_loc = ground_segs_by_frame[f].query_plane_at_xy(float(box.center[0]), float(box.center[1]))
                if ok_loc:
                    resolved_plane = p_loc
            if resolved_plane is None and ground_planes_by_frame is not None and f in ground_planes_by_frame:
                resolved_plane = ground_planes_by_frame[f]
            if resolved_plane is None:
                resolved_plane = ground_plane
            if resolved_plane is None:
                continue

            A, B, C, D = resolved_plane
            inv_c = 1.0 / max(1e-4, abs(C))
            gx, gy, gd = A * inv_c, B * inv_c, D * inv_c
            R_b = box.rotation
            c_b = box.center
            d_b = box.dims
            min_clearance = float(
                gx * float(c_b[0]) + gy * float(c_b[1]) + float(c_b[2]) + gd
                - 0.5 * float(d_b[2]) * (gx * float(R_b[0, 2]) + gy * float(R_b[1, 2]) + float(R_b[2, 2]))
                - 0.5 * float(d_b[0]) * abs(gx * float(R_b[0, 0]) + gy * float(R_b[1, 0]) + float(R_b[2, 0]))
                - 0.5 * float(d_b[1]) * abs(gx * float(R_b[0, 1]) + gy * float(R_b[1, 1]) + float(R_b[2, 1]))
            )

            if min_clearance < -self.ground_penetration_m:
                findings.append(Finding9DOF(
                    finding_id=f"{tid}_penetration_{f}",
                    track_id=tid,
                    component=FindingComponent.POSITION,
                    rule_id="G04",
                    finding_type="GROUND_PENETRATION",
                    severity="WARNING",
                    frames=(f, f),
                    message=(
                        f"Track {tid} frame {f} penetrates {abs(min_clearance) * 100:.1f}cm into the local road plane "
                        f"(threshold: {self.ground_penetration_m * 100:.1f}cm)."
                    ),
                    measurements={"clearance_m": min_clearance, "local_plane": list(resolved_plane)},
                    thresholds={"penetration_limit_m": -self.ground_penetration_m},
                    route=FindingRoute.PROPOSAL,
                    proposal={"action": "SNAP_TO_GROUND", "offset_z": -min_clearance, "plane": list(resolved_plane)},
                    intervals=((f, f),),
                ))
                break

            elif min_clearance > self.floating_threshold_m and "SIGN" not in label and "LIGHT" not in label:
                findings.append(Finding9DOF(
                    finding_id=f"{tid}_floating_{f}",
                    track_id=tid,
                    component=FindingComponent.POSITION,
                    rule_id="G04",
                    finding_type="FLOATING_OBJECT",
                    severity="WARNING",
                    frames=(f, f),
                    message=(
                        f"Track {tid} frame {f} floats {min_clearance * 100:.1f}cm above local road plane "
                        f"(threshold: {self.floating_threshold_m * 100:.1f}cm)."
                    ),
                    measurements={"clearance_m": min_clearance, "local_plane": list(resolved_plane)},
                    thresholds={"floating_limit_m": self.floating_threshold_m},
                    route=FindingRoute.PROPOSAL,
                    proposal={"action": "SNAP_TO_GROUND", "offset_z": -min_clearance, "plane": list(resolved_plane)},
                    intervals=((f, f),),
                ))
                break

        # 5b. Pitch/Roll Tilt Check (GEO-TILT: local +Z vs road normal or level [0, 0, 1])
        if not non_7dof_findings and "SIGN" not in label and "LIGHT" not in label and self.max_slope_tilt_deg > 0.0:
            max_tilt_rad = math.radians(float(self.max_slope_tilt_deg))
            tilted_frames: List[int] = []
            worst_tilt_rad = 0.0
            worst_tilt_frame = -1
            for f in sorted_frames:
                box = materialised[f].cuboid
                p_tilt: Optional[Tuple[float, float, float, float]] = None
                if ground_segs_by_frame is not None and f in ground_segs_by_frame:
                    p_loc, ok_loc = ground_segs_by_frame[f].query_plane_at_xy(float(box.center[0]), float(box.center[1]))
                    if ok_loc:
                        p_tilt = p_loc
                if p_tilt is None and ground_planes_by_frame is not None and f in ground_planes_by_frame:
                    p_tilt = ground_planes_by_frame[f]
                if p_tilt is None:
                    p_tilt = ground_plane

                z_ax = box.rotation[:, 2]
                if p_tilt is not None:
                    nx_p, ny_p, nz_p = float(p_tilt[0]), float(p_tilt[1]), float(p_tilt[2])
                    n_len = max(1e-9, math.sqrt(nx_p * nx_p + ny_p * ny_p + nz_p * nz_p))
                    if nz_p < 0.0:
                        nx_p, ny_p, nz_p = -nx_p, -ny_p, -nz_p
                    dot_z = (float(z_ax[0]) * nx_p + float(z_ax[1]) * ny_p + float(z_ax[2]) * nz_p) / n_len
                else:
                    dot_z = float(z_ax[2])

                tilt_rad = math.acos(max(-1.0, min(1.0, dot_z)))
                if tilt_rad > max_tilt_rad:
                    tilted_frames.append(f)
                    if tilt_rad > worst_tilt_rad:
                        worst_tilt_rad = tilt_rad
                        worst_tilt_frame = f

            if tilted_frames:
                tilt_spans = _contiguous_intervals(tilted_frames)
                findings.append(Finding9DOF(
                    finding_id=f"{tid}_tilt_{tilted_frames[0]}_{tilted_frames[-1]}",
                    track_id=tid,
                    component=FindingComponent.ORIENTATION,
                    rule_id="G04",
                    finding_type="PITCH_ROLL_TILT",
                    severity="WARNING",
                    frames=(tilt_spans[0][0], tilt_spans[-1][1]),
                    message=(
                        f"Track {tid} pitch/roll tilts {math.degrees(worst_tilt_rad):.1f}° "
                        f"(> {self.max_slope_tilt_deg:.1f}° limit) on frame {worst_tilt_frame}."
                    ),
                    measurements={
                        "max_tilt_rad": round(worst_tilt_rad, 5),
                        "max_tilt_deg": round(math.degrees(worst_tilt_rad), 2),
                        "worst_frame": worst_tilt_frame,
                        "num_tilted_frames": len(tilted_frames),
                    },
                    thresholds={"max_tilt_rad": round(max_tilt_rad, 6), "max_slope_tilt_deg": float(self.max_slope_tilt_deg)},
                    route=FindingRoute.PROPOSAL,
                    proposal={"action": "LEVEL_PITCH_ROLL"},
                    intervals=tilt_spans,
                ))

        # 6. Observability & Track Lifecycle (G05, G08, G16)
        lifecycle_findings = self.lifecycle_evaluator.evaluate_track_lifecycle(
            track=track,
            materialised=materialised,
            point_counts=point_counts,
        )
        for lf in lifecycle_findings:
            comp = FindingComponent.OBSERVABILITY
            route = FindingRoute.PROPOSAL if "OUTSIDE" in lf.finding_type else FindingRoute.AMBIGUOUS_TIER2
            findings.append(Finding9DOF(
                finding_id=f"{tid}_{lf.finding_type}_{lf.frame_range[0]}",
                track_id=tid,
                component=comp,
                rule_id=lf.rule_id,
                finding_type=lf.finding_type,
                severity=lf.severity,
                frames=lf.frame_range,
                message=lf.message,
                measurements=lf.measurements,
                thresholds={},
                route=route,
                proposal={"action": "CLOSE_WITH_OUTSIDE"} if "OUTSIDE" in lf.finding_type else None,
                intervals=(lf.frame_range,),
            ))

        return self._finalize_findings(findings)

    def check_point_support(
        self,
        cuboid: Cuboid9,
        points_vehicle: Optional[np.ndarray],
        track_id: Union[int, str],
        frame: int,
        label: str = "VEHICLE",
        *,
        ground_seg: Optional[GroundSegmentationResult] = None,
        visibility: Optional[BoxVisibility] = None,
        is_stationary: bool = True,
        non_ground_pts: Optional[np.ndarray] = None,
        non_ground_heights: Optional[np.ndarray] = None,
        run_lshape: bool = True,
        pre_cropped_ng: Optional[np.ndarray] = None,
        pre_local_coords: Optional[np.ndarray] = None,
        pre_enclosed_local: Optional[np.ndarray] = None,
        pre_cropped_heights: Optional[np.ndarray] = None,
        pre_actual_pts: Optional[int] = None,
        lshape_pts: Optional[np.ndarray] = None,
    ) -> List[Finding9DOF]:
        """
        Evaluates 9-DOF ground-stripped enclosed LiDAR points, ray passthrough/occlusion,
        asymmetric ground contact, viewpoint-aware wall tightness, and static BEV L-shape alignment.
        """
        findings: List[Finding9DOF] = []
        if points_vehicle is None and non_ground_pts is None and pre_cropped_ng is None:
            return findings

        cx, cy, cz = (float(v) for v in cuboid.center)
        dist_sensor = math.sqrt(cx * cx + cy * cy + cz * cz)
        occ_frac = float(visibility.occluded_fraction) if visibility is not None else 0.0

        local_h: Optional[np.ndarray] = None
        local_in: Optional[np.ndarray] = pre_enclosed_local
        if pre_cropped_ng is not None and pre_local_coords is not None and pre_actual_pts is not None:
            local_ng = pre_cropped_ng
            local_coords = pre_local_coords
            local_h = pre_cropped_heights
            actual_pts = pre_actual_pts
        else:
            ng_h_all: Optional[np.ndarray] = non_ground_heights
            if non_ground_pts is not None:
                ng_pts = non_ground_pts
            else:
                pts_raw = np.asarray(points_vehicle)
                if ground_seg is not None and ground_seg.has_any_ground and len(pts_raw) == len(ground_seg.non_ground_mask):
                    ng_pts = np.asarray(pts_raw[ground_seg.non_ground_mask], dtype=float)
                    ng_h_all = ground_seg.point_heights_m[ground_seg.non_ground_mask]
                elif len(pts_raw) >= 30:
                    auto_seg = self.ground_model.segment_frame_ground(pts_raw)
                    if auto_seg.has_any_ground:
                        ground_seg = auto_seg
                        ng_pts = np.asarray(pts_raw[auto_seg.non_ground_mask], dtype=float)
                        ng_h_all = auto_seg.point_heights_m[auto_seg.non_ground_mask]
                    else:
                        ng_pts = np.asarray(pts_raw, dtype=float)
                else:
                    ng_pts = np.asarray(pts_raw, dtype=float)

            rad_shell = math.hypot(float(cuboid.dims[0]) * 0.5, float(cuboid.dims[1]) * 0.5) + 0.55
            if len(ng_pts) > 0:
                xyz_ng = ng_pts[:, :3]
                near = (np.abs(xyz_ng[:, 0] - cx) <= rad_shell) & (np.abs(xyz_ng[:, 1] - cy) <= rad_shell)
                local_ng = np.asarray(xyz_ng[near], dtype=float)
                local_h = np.asarray(ng_h_all[near], dtype=float) if (ng_h_all is not None and len(ng_h_all) == len(xyz_ng)) else None
                if len(local_ng) > 0:
                    local_coords = (local_ng - cuboid.center) @ cuboid.rotation
                    half_d = cuboid.dims * 0.5
                    in_b = (
                        (np.abs(local_coords[:, 0]) <= half_d[0])
                        & (np.abs(local_coords[:, 1]) <= half_d[1])
                        & (np.abs(local_coords[:, 2]) <= half_d[2])
                    )
                    local_in = local_coords[in_b]
                    actual_pts = int(len(local_in))
                else:
                    local_coords = np.zeros((0, 3), dtype=float)
                    local_in = local_coords
                    actual_pts = 0
            else:
                local_ng = np.zeros((0, 3), dtype=float)
                local_coords = np.zeros((0, 3), dtype=float)
                local_in = local_coords
                local_h = None
                actual_pts = 0

        # 1. Ghost box vs Occlusion check (within 35m, 0 non-ground points)
        if actual_pts == 0 and dist_sensor < 35.0:
            if visibility is not None and visibility.is_heavily_occluded:
                return self._finalize_findings(findings)

            _, expected_pts, _ = self.points_model.evaluate_support(
                actual_points=0, range_m=dist_sensor, label=label, occluded_fraction=occ_frac
            )
            if visibility is not None and visibility.is_confirmed_passthrough:
                ftype = "GHOST_BOX_CONFIRMED_PASSTHROUGH"
                msg = (
                    f"Track {track_id} on frame {frame} has 0 non-ground points at {dist_sensor:.1f}m while "
                    f"{visibility.passthrough_fraction * 100:.0f}% of LiDAR rays pass straight through to background."
                )
            else:
                ftype = "GHOST_BOX_CANDIDATE"
                msg = (
                    f"Track {track_id} on frame {frame} has 0 non-ground LiDAR points inside at range {dist_sensor:.1f}m "
                    f"(expected ~{expected_pts:.0f} pts). Likely ghost box or phantom."
                )

            findings.append(Finding9DOF(
                finding_id=f"{track_id}_ghost_{frame}",
                track_id=track_id,
                component=FindingComponent.OBSERVABILITY,
                rule_id="G05",
                finding_type=ftype,
                severity="WARNING",
                frames=(frame, frame),
                message=msg,
                measurements={
                    "actual_points": actual_pts,
                    "expected_points": round(expected_pts, 1),
                    "range_m": round(dist_sensor, 2),
                    "occlusion_ratio": round(occ_frac, 3),
                    "passthrough_fraction": round(float(visibility.passthrough_fraction), 3) if visibility else 0.0,
                },
                thresholds={"min_points": 1},
                route=FindingRoute.AMBIGUOUS_TIER2,
                intervals=((frame, frame),),
            ))
            return self._finalize_findings(findings)

        # 2. Asymmetric Ground Contact Audit (under-box truncated points & overhanging false-ground boxes)
        if ground_seg is not None and ground_seg.has_any_ground and len(local_ng) > 0:
            low_occ = bool(visibility.lower_half_occluded) if visibility is not None else False
            gc = audit_ground_contact_asymmetric(
                cuboid,
                local_ng,
                ground_seg,
                lower_half_occluded=low_occ,
                pre_cropped_non_ground=local_ng,
                pre_cropped_heights=local_h,
                pre_local_coords=local_coords,
                pre_enclosed_local=local_in,
                pre_enclosed_count=actual_pts,
            )
            if gc["bottom_truncated"]:
                findings.append(Finding9DOF(
                    finding_id=f"{track_id}_bottom_trunc_{frame}",
                    track_id=track_id,
                    component=FindingComponent.DIMENSION,
                    rule_id="G04",
                    finding_type="BOTTOM_TRUNCATED",
                    severity="WARNING",
                    frames=(frame, frame),
                    message=(
                        f"Track {track_id} on frame {frame} excludes {gc['under_box_points']} non-ground object points "
                        f"extending {gc['under_box_drop_m']:.2f}m below its bottom face."
                    ),
                    measurements=gc,
                    thresholds={"min_under_box_points": 4},
                    route=FindingRoute.PROPOSAL,
                    proposal={
                        "action": "EXPAND_FACE_MARGIN",
                        "face": "-z",
                        "delta_m": round(float(gc["under_box_drop_m"]), 3),
                    },
                    intervals=((frame, frame),),
                ))
            elif gc["empty_lower_column"] and "SIGN" not in label.upper():
                findings.append(Finding9DOF(
                    finding_id=f"{track_id}_empty_lower_{frame}",
                    track_id=track_id,
                    component=FindingComponent.OBSERVABILITY,
                    rule_id="G05",
                    finding_type="EMPTY_LOWER_COLUMN",
                    severity="WARNING",
                    frames=(frame, frame),
                    message=(
                        f"Track {track_id} on frame {frame} has {gc['upper_half_points']} points in upper half "
                        f"but 0 points in lower 45% of dz at {dist_sensor:.1f}m (possible overhanging object)."
                    ),
                    measurements=gc,
                    thresholds={"min_upper_pts": 30},
                    route=FindingRoute.AMBIGUOUS_TIER2,
                    intervals=((frame, frame),),
                ))

        # 3. Viewpoint-Aware Visible-Face Tightness & Boundary Shell Spill
        if actual_pts >= 6:
            vf = audit_visible_face_tightness(
                cuboid,
                local_ng,
                occluded_fraction=occ_frac,
                pre_local_coords=local_coords,
                pre_enclosed_local=local_in,
            )
            if vf["is_loose"]:
                findings.append(Finding9DOF(
                    finding_id=f"{track_id}_loose_{frame}",
                    track_id=track_id,
                    component=FindingComponent.DIMENSION,
                    rule_id="G05",
                    finding_type="LOOSE_CUBOID",
                    severity="WARNING",
                    frames=(frame, frame),
                    message=(
                        f"Track {track_id} on frame {frame} has excessive interior slack "
                        f"(max observable wall slack {vf['max_observable_slack_m']:.2f}m)."
                    ),
                    measurements=vf,
                    thresholds={"max_wall_slack_m": 0.45},
                    route=FindingRoute.REVIEWER,
                    intervals=((frame, frame),),
                ))
            if vf["is_truncated"]:
                worst_tf = max(vf["truncated_faces"], key=lambda item: item["delta_m"])
                findings.append(Finding9DOF(
                    finding_id=f"{track_id}_trunc_{frame}",
                    track_id=track_id,
                    component=FindingComponent.DIMENSION,
                    rule_id="G04",
                    finding_type="TRUNCATED_CUBOID",
                    severity="WARNING",
                    frames=(frame, frame),
                    message=(
                        f"Track {track_id} on frame {frame} clips {worst_tf['spill_points']} connected object points "
                        f"spilling {worst_tf['delta_m']:.2f}m outside {worst_tf['face']} face."
                    ),
                    measurements=vf,
                    thresholds={"shell_margin_m": 0.35},
                    route=FindingRoute.PROPOSAL,
                    proposal={
                        "action": "EXPAND_FACE_MARGIN",
                        "face": worst_tf["face"],
                        "delta_m": worst_tf["delta_m"],
                    },
                    intervals=((frame, frame),),
                ))

        # 4. Static BEV L-Shape Yaw Audit on Stationary Vehicles
        is_vehicle = any(v in label.upper() for v in ("VEHICLE", "CAR", "TRUCK", "BUS"))
        pts_for_lshape = lshape_pts if (lshape_pts is not None and len(lshape_pts) > len(local_ng)) else local_ng
        if run_lshape and is_vehicle and is_stationary and len(pts_for_lshape) >= 25 and actual_pts >= 4 and occ_frac < 0.40:
            lshape_err = audit_static_lshape_yaw(cuboid, pts_for_lshape)
            if lshape_err is not None:
                findings.append(Finding9DOF(
                    finding_id=f"{track_id}_lshape_yaw_{frame}",
                    track_id=track_id,
                    component=FindingComponent.ORIENTATION,
                    rule_id="G04",
                    finding_type="STATIC_YAW_MISALIGNMENT",
                    severity="WARNING",
                    frames=(frame, frame),
                    message=(
                        f"Track {track_id} on frame {frame} BEV box yaw deviates by {lshape_err['yaw_error_deg']:.1f}° "
                        f"from orthogonal L-shape wall fit."
                    ),
                    measurements=lshape_err,
                    thresholds={"misalignment_threshold_deg": 12.0},
                    route=FindingRoute.PROPOSAL,
                    proposal={
                        "action": "ALIGN_YAW_LSHAPE",
                        "delta_yaw_rad": round(float(lshape_err["delta_yaw_rad"]), 5),
                        "fitted_yaw_rad": round(float(lshape_err["fitted_yaw_rad"]), 5),
                    },
                    intervals=((frame, frame),),
                ))

        return self._finalize_findings(findings)

    def check_frame_duplicates(
        self,
        tracks_on_frame: Sequence[Tuple[Union[int, str], str, Cuboid9]],
        frame: int,
        bev_iou_threshold: float = 0.40,
    ) -> List[Finding9DOF]:
        """
        Checks for duplicate cuboids (`DUPLICATE_CUBOID`) and physical inter-vehicle overlap
        (`SOLID_BODY_COLLISION`) using exact oriented polygon BEV IoU + Z-interval overlap.
        """
        from .triage_3d import bev_iou_oriented

        findings: List[Finding9DOF] = []
        n = len(tracks_on_frame)
        if n < 2:
            return findings
        veh_tokens = ("VEHICLE", "CAR", "TRUCK", "BUS")

        centers_xy = np.empty((n, 2), dtype=float)
        radii = np.empty(n, dtype=float)
        for idx, (_, _, bx) in enumerate(tracks_on_frame):
            centers_xy[idx, 0] = bx.center[0]
            centers_xy[idx, 1] = bx.center[1]
            radii[idx] = math.hypot(float(bx.dims[0]) * 0.5, float(bx.dims[1]) * 0.5)

        diff_xy = centers_xy[:, None, :] - centers_xy[None, :, :]
        dist_mat = np.hypot(diff_xy[:, :, 0], diff_xy[:, :, 1])
        cand_mask = np.triu(dist_mat <= (radii[:, None] + radii[None, :] + 0.05), k=1)
        ii, jj = np.where(cand_mask)

        for i_raw, j_raw in zip(ii, jj):
            i = int(i_raw)
            j = int(j_raw)
            tid1, label1, box1 = tracks_on_frame[i]
            tid2, label2, box2 = tracks_on_frame[j]
            c1 = box1.center
            c2 = box2.center
            dist_center = float(dist_mat[i, j])
            z1_min, z1_max = float(c1[2] - box1.dims[2] * 0.5), float(c1[2] + box1.dims[2] * 0.5)
            z2_min, z2_max = float(c2[2] - box2.dims[2] * 0.5), float(c2[2] + box2.dims[2] * 0.5)
            z_inter = max(0.0, min(z1_max, z2_max) - max(z1_min, z2_min))
            min_dz = max(1e-4, min(float(box1.dims[2]), float(box2.dims[2])))
            z_overlap_ratio = z_inter / min_dz
            if z_overlap_ratio <= 0.35:
                continue

            iou_bev = float(bev_iou_oriented(box1, box2))

            if iou_bev > bev_iou_threshold or dist_center < 0.30:
                findings.append(Finding9DOF(
                    finding_id=f"dup_{tid1}_{tid2}_{frame}",
                    track_id=tid1,
                    component=FindingComponent.IDENTITY,
                    rule_id="G15",
                    finding_type="DUPLICATE_CUBOID",
                    severity="BLOCKER",
                    frames=(frame, frame),
                    message=(
                        f"Duplicate / heavily overlapping cuboid between Track {tid1} ({label1}) and "
                        f"Track {tid2} ({label2}) on frame {frame} (oriented BEV IoU {iou_bev:.2f}, dist {dist_center:.2f}m)."
                    ),
                    measurements={
                        "other_track_id": tid2,
                        "bev_iou": round(iou_bev, 4),
                        "z_overlap_ratio": round(z_overlap_ratio, 3),
                        "dist_center_m": round(dist_center, 3),
                    },
                    thresholds={"bev_iou_max": bev_iou_threshold},
                    route=FindingRoute.REVIEWER,
                    intervals=((frame, frame),),
                    related_track_ids=(tid1, tid2),
                ))
            elif (
                0.08 < iou_bev <= bev_iou_threshold
                and z_overlap_ratio > 0.50
                and any(v in str(label1).upper() for v in veh_tokens)
                and any(v in str(label2).upper() for v in veh_tokens)
            ):
                findings.append(Finding9DOF(
                    finding_id=f"collision_{tid1}_{tid2}_{frame}",
                    track_id=tid1,
                    component=FindingComponent.POSITION,
                    rule_id="G04",
                    finding_type="SOLID_BODY_COLLISION",
                    severity="WARNING",
                    frames=(frame, frame),
                    message=(
                        f"Physical 3D solid-body overlap between Track {tid1} ({label1}) and "
                        f"Track {tid2} ({label2}) on frame {frame} (oriented BEV IoU {iou_bev:.2f})."
                    ),
                    measurements={
                        "other_track_id": tid2,
                        "bev_iou": round(iou_bev, 4),
                        "z_overlap_ratio": round(z_overlap_ratio, 3),
                    },
                    thresholds={"collision_bev_iou_min": 0.08},
                    route=FindingRoute.REVIEWER,
                    intervals=((frame, frame),),
                    related_track_ids=(tid1, tid2),
                ))

        return self._finalize_findings(findings)

    def check_multi_track_swaps(
        self,
        tracks: Sequence[Track],
        ego: Optional[EgoPoses] = None,
        proximity_threshold_m: float = 3.0,
        *,
        pre_materialised: Optional[Mapping[Union[int, str], Mapping[int, TrackFrame]]] = None,
    ) -> List[Finding9DOF]:
        """
        Detects identity switches / trajectory swaps across multiple tracks in world coordinates.
        """
        if self.require_ego_for_kinematics and ego is None:
            return []

        findings: List[Finding9DOF] = []
        track_dict: Dict[str, List[Dict[str, Any]]] = {}
        for t in tracks:
            mat = (
                pre_materialised[t.track_id]
                if (pre_materialised is not None and t.track_id in pre_materialised)
                else t.materialise(ego=ego, use_ego=True)
            )
            boxes: List[Dict[str, Any]] = []
            for f, shape in mat.items():
                if shape.visible:
                    c = shape.cuboid.center
                    b_dict: Dict[str, Any] = {
                        "frame": f,
                        "center": [float(c[0]), float(c[1]), float(c[2])],
                        "id": t.track_id,
                        "label": t.label,
                    }
                    ef_f = ego.get(f) if ego is not None else None
                    if ef_f is not None:
                        pose = ef_f.pose
                        R_e = pose[:3, :3]
                        t_e = pose[:3, 3]
                        b_dict["center_world"] = [
                            float(R_e[0, 0] * c[0] + R_e[0, 1] * c[1] + R_e[0, 2] * c[2] + t_e[0]),
                            float(R_e[1, 0] * c[0] + R_e[1, 1] * c[1] + R_e[1, 2] * c[2] + t_e[1]),
                            float(R_e[2, 0] * c[0] + R_e[2, 1] * c[1] + R_e[2, 2] * c[2] + t_e[2]),
                        ]
                    boxes.append(b_dict)
            if boxes:
                track_dict[str(t.track_id)] = boxes

        alerts = check_multi_track_id_switches(track_dict, proximity_threshold_m=proximity_threshold_m)
        for a in alerts:
            f0, f1 = int(a["frame_start"]), int(a["frame_end"])
            findings.append(Finding9DOF(
                finding_id=f"id_swap_{a['track_ids'][0]}_{a['track_ids'][1]}_{f0}",
                track_id=a["track_ids"][0],
                component=FindingComponent.IDENTITY,
                rule_id="G11",
                finding_type="ID_SWAP",
                severity="BLOCKER",
                frames=(f0, f1),
                message=a["message"],
                measurements={"other_track_id": a["track_ids"][1], "proximity_m": a["proximity_m"]},
                thresholds={"proximity_threshold_m": proximity_threshold_m},
                route=FindingRoute.REVIEWER,
                intervals=((f0, f1),),
                related_track_ids=(a["track_ids"][0], a["track_ids"][1]),
            ))
        return self._finalize_findings(findings)

    @staticmethod
    def _consolidate_frame_findings(frame_findings: Sequence[Finding9DOF]) -> List[Finding9DOF]:
        """Aggregates frame-level point-support findings by `(track_id, finding_type)` into interval findings."""
        if not frame_findings:
            return []
        grouped: Dict[Tuple[Any, str], List[Finding9DOF]] = {}
        for f in frame_findings:
            key = (f.track_id, f.finding_type)
            grouped.setdefault(key, []).append(f)

        out: List[Finding9DOF] = []
        for (_, _), items in grouped.items():
            if len(items) == 1:
                out.append(items[0])
                continue
            items_sorted = sorted(items, key=lambda x: x.frames[0])
            all_frms = [it.frames[0] for it in items_sorted]
            spans = _contiguous_intervals(all_frms)
            rep = items_sorted[0]
            out.append(Finding9DOF(
                finding_id=f"{rep.finding_id}_agg_{spans[-1][1]}",
                track_id=rep.track_id,
                component=rep.component,
                rule_id=rep.rule_id,
                finding_type=rep.finding_type,
                severity=rep.severity,
                frames=(spans[0][0], spans[-1][1]),
                message=f"{rep.message} (aggregated across {len(items_sorted)} frames).",
                measurements={**rep.measurements, "num_affected_frames": len(items_sorted)},
                thresholds=rep.thresholds,
                route=rep.route,
                proposal=rep.proposal,
                evaluation_status=rep.evaluation_status,
                intervals=spans,
                candidate_id=rep.candidate_id,
                related_track_ids=rep.related_track_ids,
            ))
        return out

    def check_sequence(
        self,
        tracks: Sequence[Track],
        ego: Optional[EgoPoses] = None,
        ground_planes: Optional[Mapping[int, Tuple[float, float, float, float]]] = None,
        point_clouds: Optional[Mapping[int, np.ndarray]] = None,
        point_counts: Optional[Mapping[Union[int, str], Mapping[int, int]]] = None,
        *,
        camera_rig: Optional[CameraRig] = None,
        camera_boxes_2d: Optional[Mapping[int, Mapping[str, Sequence[Any]]]] = None,
    ) -> List[Finding9DOF]:
        """
        Full 3D LiDAR & Multi-Camera Sequence Auditor.
        Combines Patchwork++ polar ground segmentation, spherical Z-buffer occlusion/passthrough,
        residual foreground `DROP` discovery, 4D canonical voxel drift, RTS smoothing,
        oriented BEV duplicate/collision detection, and 2D-3D camera frustum consistency.
        """
        all_findings: List[Finding9DOF] = []

        # Precompute per-frame Patchwork++ CZM ground segmentation & Spherical Range Image Z-buffer
        ground_segs: Dict[int, GroundSegmentationResult] = {}
        non_ground_clouds: Dict[int, np.ndarray] = {}
        non_ground_heights: Dict[int, np.ndarray] = {}
        non_ground_x: Dict[int, np.ndarray] = {}
        range_images: Dict[int, SphericalRangeImage] = {}

        if point_clouds:
            for f, raw_pts in point_clouds.items():
                pts_arr = np.asarray(raw_pts)
                seg = self.ground_model.segment_frame_ground(pts_arr)
                ground_segs[f] = seg
                if seg.has_any_ground:
                    ng_f32 = pts_arr[seg.non_ground_mask, :3]
                    h_f32 = seg.point_heights_m[seg.non_ground_mask]
                    if len(ng_f32) > 1:
                        ord_x = np.argsort(ng_f32[:, 0], kind="quicksort")
                        ng_f64 = np.asarray(ng_f32[ord_x], dtype=float)
                        h_f64 = np.asarray(h_f32[ord_x], dtype=float)
                    else:
                        ng_f64 = np.asarray(ng_f32, dtype=float)
                        h_f64 = np.asarray(h_f32, dtype=float)
                    non_ground_clouds[f] = ng_f64
                    non_ground_heights[f] = h_f64
                    non_ground_x[f] = ng_f64[:, 0] if len(ng_f64) > 0 else np.zeros(0, dtype=float)
                    if len(pts_arr) > 20_000:
                        g_stride = max(1, len(pts_arr) // 8_000)
                        zbuf_pts = np.vstack([ng_f32, pts_arr[::g_stride, :3]])
                    else:
                        zbuf_pts = pts_arr
                    range_images[f] = SphericalRangeImage.from_points(zbuf_pts)
                else:
                    ng_raw = np.asarray(pts_arr[:, :3], dtype=float) if len(pts_arr) > 0 else np.zeros((0, 3), dtype=float)
                    if len(ng_raw) > 1:
                        ord_x = np.argsort(ng_raw[:, 0], kind="quicksort")
                        ng_raw = ng_raw[ord_x]
                    non_ground_clouds[f] = ng_raw
                    non_ground_x[f] = ng_raw[:, 0] if len(ng_raw) > 0 else np.zeros(0, dtype=float)
                    range_images[f] = SphericalRangeImage.from_points(pts_arr)

        # Materialise tracks once and pre-crop/project local object points once per (track, frame)
        materialised_by_tid: Dict[Union[int, str], Dict[int, TrackFrame]] = {}
        stationary_by_tid: Dict[Union[int, str], bool] = {}
        computed_point_counts: Dict[Union[int, str], Dict[int, int]] = {}
        cropped_cache: Dict[
            Tuple[Union[int, str], int],
            Tuple[np.ndarray, np.ndarray, np.ndarray, Optional[np.ndarray], int],
        ] = {}
        local_by_tid_frame: Dict[Union[int, str], Dict[int, np.ndarray]] = {}

        for t in tracks:
            mat = t.materialise(ego=ego, use_ego=True)
            materialised_by_tid[t.track_id] = mat
            vis_f = sorted(f for f, st in mat.items() if st.visible)
            is_stat = True
            if len(vis_f) >= 2:
                f_a, f_b = vis_f[0], vis_f[-1]
                ef_a = ego.get(f_a) if ego is not None else None
                ef_b = ego.get(f_b) if ego is not None else None
                if ef_a is not None and ef_b is not None:
                    pa = ef_a.pose
                    pb = ef_b.pose
                    ca = pa[:2, :3] @ mat[f_a].cuboid.center + pa[:2, 3]
                    cb = pb[:2, :3] @ mat[f_b].cuboid.center + pb[:2, 3]
                    dt_tot = max(0.1, abs(ef_b.timestamp - ef_a.timestamp))
                else:
                    ca = mat[f_a].cuboid.center[:2]
                    cb = mat[f_b].cuboid.center[:2]
                    dt_tot = max(0.1, abs(f_b - f_a) * 0.1)
                if math.hypot(float(cb[0] - ca[0]), float(cb[1] - ca[1])) / dt_tot >= 1.0:
                    is_stat = False
            stationary_by_tid[t.track_id] = is_stat

            loc_map_t: Dict[int, np.ndarray] = {}
            pc_t: Dict[int, int] = {}
            if non_ground_clouds:
                for f in vis_f:
                    if f in non_ground_clouds:
                        ng = non_ground_clouds[f]
                        bx = mat[f].cuboid
                        if len(ng) == 0:
                            empty3 = np.zeros((0, 3), dtype=float)
                            cropped_cache[(t.track_id, f)] = (empty3, empty3, empty3, None, 0)
                            loc_map_t[f] = empty3
                            pc_t[f] = 0
                        else:
                            cx, cy = float(bx.center[0]), float(bx.center[1])
                            rad_s = math.hypot(float(bx.dims[0]) * 0.5 + 0.35, float(bx.dims[1]) * 0.5 + 0.35) + 0.20
                            xs = non_ground_x[f]
                            i0 = int(np.searchsorted(xs, cx - rad_s, side="left"))
                            i1 = int(np.searchsorted(xs, cx + rad_s, side="right"))
                            if i1 <= i0:
                                empty3 = np.zeros((0, 3), dtype=float)
                                cropped_cache[(t.track_id, f)] = (empty3, empty3, empty3, None, 0)
                                loc_map_t[f] = empty3
                                pc_t[f] = 0
                            else:
                                band = ng[i0:i1]
                                ym = np.abs(band[:, 1] - cy) <= rad_s
                                sub_ng = band[ym]
                                h_f = non_ground_heights.get(f)
                                sub_h = h_f[i0:i1][ym] if h_f is not None else None
                                if len(sub_ng) == 0:
                                    empty3 = np.zeros((0, 3), dtype=float)
                                    cropped_cache[(t.track_id, f)] = (empty3, empty3, empty3, None, 0)
                                    loc_map_t[f] = empty3
                                    pc_t[f] = 0
                                else:
                                    loc_c = (sub_ng - bx.center) @ bx.rotation
                                    hd = bx.dims * 0.5
                                    in_b = (
                                        (np.abs(loc_c[:, 0]) <= hd[0])
                                        & (np.abs(loc_c[:, 1]) <= hd[1])
                                        & (np.abs(loc_c[:, 2]) <= hd[2])
                                    )
                                    loc_in_c = loc_c[in_b]
                                    cnt = int(len(loc_in_c))
                                    cropped_cache[(t.track_id, f)] = (sub_ng, loc_c, loc_in_c, sub_h, cnt)
                                    loc_map_t[f] = loc_c
                                    pc_t[f] = cnt
            local_by_tid_frame[t.track_id] = loc_map_t
            if point_counts and t.track_id in point_counts:
                computed_point_counts[t.track_id] = dict(point_counts[t.track_id])
            elif pc_t:
                computed_point_counts[t.track_id] = pc_t

        # 1. Single Track Invariants, RTS Kinematics, Local Ground & 4D Canonical Drift
        rigid_tokens = ("VEHICLE", "CAR", "TRUCK", "BUS", "SIGN")
        for t in tracks:
            mat_t = materialised_by_tid[t.track_id]
            pc = computed_point_counts.get(t.track_id)
            track_findings = self.check_track(
                t,
                ego=ego,
                point_counts=pc,
                ground_planes_by_frame=ground_planes,
                ground_segs_by_frame=ground_segs if ground_segs else None,
                pre_materialised=mat_t,
            )
            all_findings.extend(track_findings)

            if (
                non_ground_clouds
                and len(non_ground_clouds) >= 3
                and any(tok in t.label.upper() for tok in rigid_tokens)
                and any(st.visible and not st.is_keyframe for st in mat_t.values())
            ):
                canon = accumulate_canonical_points(
                    t,
                    mat_t,
                    non_ground_clouds,
                    pre_local_by_frame=local_by_tid_frame.get(t.track_id),
                    deduplicate_voxels=False,
                )
                drift = audit_canonical_track_drift(canon)
                if drift is not None:
                    all_findings.extend(self._finalize_findings([
                        Finding9DOF(
                            finding_id=f"{t.track_id}_interp_drift_{drift['worst_frame']}",
                            track_id=t.track_id,
                            component=FindingComponent.POSITION,
                            rule_id="G13",
                            finding_type="INTERPOLATION_DRIFT",
                            severity="WARNING",
                            frames=(drift["frame_start"], drift["frame_end"]),
                            message=(
                                f"Track {t.track_id} interpolated cuboids lag/lead {drift['face']} bumper points "
                                f"by up to {drift['max_drift_m']:.2f}m (frame {drift['worst_frame']}). Insert keyframe."
                            ),
                            measurements=drift,
                            thresholds={"drift_threshold_m": 0.25},
                            route=FindingRoute.REVIEWER,
                            intervals=((drift["frame_start"], drift["frame_end"]),),
                        )
                    ]))

        # 2. Multi-track Crossing & ID Swaps
        swap_findings = self.check_multi_track_swaps(tracks, ego=ego, pre_materialised=materialised_by_tid)
        all_findings.extend(swap_findings)

        # Pick representative densest frame per stationary track for BEV L-shape fitting
        best_lshape_frame_by_tid: Dict[Union[int, str], int] = {}
        accum_lshape_pts_by_tid: Dict[Union[int, str], np.ndarray] = {}
        for t in tracks:
            if stationary_by_tid.get(t.track_id, True):
                pc_map = computed_point_counts.get(t.track_id)
                if pc_map:
                    best_f = max(pc_map.keys(), key=lambda k: pc_map[k])
                    best_lshape_frame_by_tid[t.track_id] = best_f
                    best_crop = cropped_cache.get((t.track_id, best_f))
                    if best_crop is not None and len(best_crop[0]) < 25:
                        loc_map = local_by_tid_frame.get(t.track_id) or {}
                        chunks = [arr for arr in loc_map.values() if len(arr) > 0]
                        if len(chunks) >= 2:
                            cat_loc = np.vstack(chunks)
                            if len(cat_loc) >= 25:
                                bx_ref = materialised_by_tid[t.track_id][best_f].cuboid
                                accum_lshape_pts_by_tid[t.track_id] = cat_loc @ bx_ref.rotation.T + bx_ref.center

        # 3. Frame-Level Oriented Duplicates, Visibility-Gated Point Support & 2D-3D Frustum Audit
        frames_map: Dict[int, List[Tuple[Union[int, str], str, Cuboid9]]] = {}
        for t in tracks:
            mat = materialised_by_tid[t.track_id]
            for f, shape in mat.items():
                if shape.visible:
                    frames_map.setdefault(f, []).append((t.track_id, t.label, shape.cuboid))

        support_raw_findings: List[Finding9DOF] = []
        all_eval_frames = sorted(set(frames_map.keys()) | (set(point_clouds.keys()) if point_clouds else set()))

        for f in all_eval_frames:
            shapes_on_f = frames_map.get(f, [])
            if shapes_on_f:
                dup_findings = self.check_frame_duplicates(shapes_on_f, frame=f)
                all_findings.extend(dup_findings)

            occ_by_tid: Dict[Union[int, str], float] = {}
            if point_clouds and f in point_clouds:
                r_img = range_images[f]
                g_seg = ground_segs[f]
                ng_f = non_ground_clouds[f]
                ng_h_f = non_ground_heights.get(f)
                vis_list = evaluate_boxes_visibility_batch([bx for _, _, bx in shapes_on_f], r_img)
                for (tid, lbl, box), vis in zip(shapes_on_f, vis_list):
                    occ_by_tid[tid] = vis.occluded_fraction
                    do_lshape = (best_lshape_frame_by_tid.get(tid, f) == f)
                    accum_ls = accum_lshape_pts_by_tid.get(tid) if do_lshape else None
                    cached_crop = cropped_cache.get((tid, f))
                    if cached_crop is not None:
                        c_ng, c_loc, c_loc_in, c_h, c_cnt = cached_crop
                        sf = self.check_point_support(
                            box,
                            None,
                            track_id=tid,
                            frame=f,
                            label=lbl,
                            ground_seg=g_seg,
                            visibility=vis,
                            is_stationary=stationary_by_tid.get(tid, True),
                            run_lshape=do_lshape,
                            pre_cropped_ng=c_ng,
                            pre_local_coords=c_loc,
                            pre_enclosed_local=c_loc_in,
                            pre_cropped_heights=c_h,
                            pre_actual_pts=c_cnt,
                            lshape_pts=accum_ls,
                        )
                    else:
                        sf = self.check_point_support(
                            box,
                            None,
                            track_id=tid,
                            frame=f,
                            label=lbl,
                            ground_seg=g_seg,
                            visibility=vis,
                            is_stationary=stationary_by_tid.get(tid, True),
                            non_ground_pts=ng_f,
                            non_ground_heights=ng_h_f,
                            run_lshape=do_lshape,
                            lshape_pts=accum_ls,
                        )
                    support_raw_findings.extend(sf)

            if camera_rig is not None and camera_boxes_2d is not None and f in camera_boxes_2d:
                frustum_anoms = audit_frustum_2d_3d_consistency(
                    shapes_on_f,
                    camera_rig,
                    camera_boxes_2d[f],
                    occluded_fractions=occ_by_tid,
                )
                for fa in frustum_anoms:
                    if fa["type"] == "FRUSTUM_MISMATCH_GHOST":
                        all_findings.extend(self._finalize_findings([
                            Finding9DOF(
                                finding_id=f"{fa['track_id']}_frustum_ghost_{f}",
                                track_id=fa["track_id"],
                                component=FindingComponent.OBSERVABILITY,
                                rule_id="G05",
                                finding_type="FRUSTUM_MISMATCH_GHOST",
                                severity="WARNING",
                                frames=(f, f),
                                message=(
                                    f"Track {fa['track_id']} projects cleanly into {fa['camera']} at {fa['centre_depth_m']}m "
                                    f"with 0 matching 2D detection (IoU={fa['matched_iou']:.2f})."
                                ),
                                measurements=fa,
                                thresholds={"min_match_iou": 0.05},
                                route=FindingRoute.AMBIGUOUS_TIER2,
                                intervals=((f, f),),
                            )
                        ]))
                    elif fa["type"] == "FRUSTUM_CANDIDATE_DROP":
                        cand_id = f"frustum_drop_{fa['camera']}_{f}"
                        all_findings.extend(self._finalize_findings([
                            Finding9DOF(
                                finding_id=cand_id,
                                track_id=None,
                                component=FindingComponent.OBSERVABILITY,
                                rule_id="G05",
                                finding_type="FRUSTUM_CANDIDATE_DROP",
                                severity="WARNING",
                                frames=(f, f),
                                message=(
                                    f"Unmatched 2D {fa['label']} (score {fa['score_2d']:.2f}) in {fa['camera']} "
                                    f"on frame {f} has no corresponding 3D cuboid."
                                ),
                                measurements=fa,
                                thresholds={"min_2d_drop_score": 0.75},
                                route=FindingRoute.AMBIGUOUS_TIER2,
                                intervals=((f, f),),
                                candidate_id=cand_id,
                            )
                        ]))

        all_findings.extend(self._consolidate_frame_findings(support_raw_findings))

        # 4. Residual Unlabeled Foreground Discovery (`DROP` Catcher)
        if non_ground_clouds and len(non_ground_clouds) >= 3:
            drop_clusters = discover_unlabeled_foreground(
                non_ground_clouds,
                tracks,
                ego=ego,
                pre_materialised=materialised_by_tid,
                frames_point_heights=non_ground_heights if non_ground_heights else None,
            )
            drop_route = FindingRoute.AMBIGUOUS_TIER2 if camera_rig is not None else FindingRoute.REVIEWER
            for dc in drop_clusters:
                spans = _contiguous_intervals(dc["frames"])
                all_findings.extend(self._finalize_findings([
                    Finding9DOF(
                        finding_id=f"drop_{dc['cluster_id']}_{dc['frame_start']}_{dc['frame_end']}",
                        track_id=None,
                        component=FindingComponent.OBSERVABILITY,
                        rule_id="G05",
                        finding_type="UNLABELED_FOREGROUND_CLUSTER",
                        severity="WARNING",
                        frames=(dc["frame_start"], dc["frame_end"]),
                        message=(
                            f"Persistent unlabeled 3D foreground cluster ({dc['cluster_id']}, ~{dc['mean_points']:.0f} pts/frame, "
                            f"dims {dc['median_dims_m']}m) across {dc['num_frames']} frames ({dc['frame_start']}..{dc['frame_end']})."
                        ),
                        measurements=dc,
                        thresholds={"min_frames": 3, "min_cluster_points": 12},
                        route=drop_route,
                        intervals=spans,
                        candidate_id=dc["cluster_id"],
                    )
                ]))

        return all_findings
