# SPDX-License-Identifier: MIT
"""
Bridge between CVAT track rows and the Tier-1 deterministic 3D engine (``cvat_ext.core_3d``).

This module is deliberately Django-free: it takes plain dicts and returns plain dicts, so it
can be unit-tested on the host without touching the live CVAT stack.

What it does
------------
* builds ``core_3d`` ``Track`` objects from CVAT track rows (keyframes only; interpolated
  frames are materialised by ``core_3d`` using CVAT's own rules);
* loads the optional ``ego_poses.json`` sidecar so kinematics run in the world frame;
* runs ``Checker9DOF.check_sequence`` and converts each ``Finding9DOF`` into the violation
  format used by ``defect_matrix.evaluate_job_qc_rules``;
* carries the engine's autofix *proposals* through unchanged. Nothing here ever modifies an
  annotation: proposals are data for a reviewer to preview and apply.

Honest limits
-------------
* Without raw point clouds the engine cannot judge ground contact, visibility, bounding-box
  tightness, L-shape yaw or missed objects. Those need ``point_clouds`` (opt-in, capped).
* Without ``ego_poses.json`` world-frame kinematics are NOT EVALUABLE; the engine refuses to
  substitute sensor-frame numbers, and this module reports that instead of guessing.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from cvat_ext.core_3d.checker_9dof import Checker9DOF, Finding9DOF
from cvat_ext.core_3d.cuboid9 import Cuboid9
from cvat_ext.core_3d.error_taxonomy import (
    DEFAULT_JENKINS_PROFILE_PATH,
    DEFAULT_TAXONOMY_PATH,
    FINDING_TO_TAXONOMY_CODE,
    ErrorTaxonomy,
    TaxonomyError,
    map_finding_to_taxonomy,
)
from cvat_ext.core_3d.track import EgoPoses, KeyShape, Track
from cvat_ext.tier1_patch import build_patch
from cvat_ext import tier1_calibration as calib_mod
from cvat_ext.ground_ring import track_ground_clearance

log = logging.getLogger(__name__)

# Finding types the bridge does not turn into issues.
#  * NOT_EVALUABLE markers are reported separately, never filed as defects.
#  * These three overlap checks that are driven by *job-level, QC-editable* thresholds in
#    defect_matrix (class size priors, max range, valid-class list); filing both would
#    duplicate every issue with a different ref_key.
SUPPRESSED_FINDING_TYPES = frozenset(
    {
        "WORLD_KINEMATICS_NOT_EVALUABLE",
        "CLASS_SIZE_ANOMALY",
        "OUT_OF_BOUNDS_SPATIAL",
        "INVALID_TAXONOMY",
    }
)

# Naive defect_matrix sub_keys that Tier-1 replaces when it ran successfully.
# "dup" is deliberately NOT here: on live data the engine's oriented duplicate check missed a
# pedestrian pair 0.40 m apart (3D IoU 0.37) that the legacy check flags, so both run.
SUPERSEDED_BY_TIER1 = {
    "tilt": "PITCH_ROLL_TILT",
    "scale_jitter": "DIMENSION_JITTER",
    "x_forward": "QD010_AXIS_SWAP",
}
# Only superseded when the world frame was evaluable (ego poses cover the track).
SUPERSEDED_WHEN_EGO = {
    "step_jump": "ID_SHIFT_TELEPORTATION",
    "yaw_jump": "ANGULAR_JERK_9DOF",
}


# Engine finding types that can only be produced when ego poses cover the track.
EGO_DEPENDENT_TYPES = frozenset(
    {
        "ID_SHIFT_TELEPORTATION",
        "ANGULAR_JERK_9DOF",
        "YAW_INVERSION_180",
        "KEYFRAME_JITTER",
        "NON_HOLONOMIC_SLIP",
        "ID_SWAP",
    }
)
# Engine finding types that need raw point clouds (or camera data, which is never supplied).
CLOUD_OR_CAMERA_TYPES = frozenset(
    {
        "GROUND_PENETRATION",
        "FLOATING_OBJECT",
        "BOTTOM_TRUNCATED",
        "EMPTY_LOWER_COLUMN",
        "LOOSE_CUBOID",
        "TRUNCATED_CUBOID",
        "STATIC_YAW_MISALIGNMENT",
        "GHOST_BOX_CANDIDATE",
        "GHOST_BOX_CONFIRMED_PASSTHROUGH",
        "CLOSE_RANGE_ZERO_SUPPORT",
        "INTERPOLATION_DRIFT",
        "UNLABELED_FOREGROUND_CLUSTER",
        "FRUSTUM_MISMATCH_GHOST",
        "FRUSTUM_CANDIDATE_DROP",
    }
)
_CAMERA_TYPES = frozenset({"FRUSTUM_MISMATCH_GHOST", "FRUSTUM_CANDIDATE_DROP"})


MISSED_OBJECT_SUB_KEY = "exi_miss"
UNCALIBRATED_SUFFIX = " [uncalibrated]"
_DROP_GRID_M = 2.0


@dataclass
class Tier1Result:
    ok: bool = False
    violations: list[dict[str, Any]] = field(default_factory=list)
    not_evaluable: list[dict[str, Any]] = field(default_factory=list)
    unmapped: list[str] = field(default_factory=list)
    skipped_tracks: list[dict[str, Any]] = field(default_factory=list)
    engine: dict[str, Any] = field(default_factory=dict)
    error: str | None = None
    # Raw cloud-derived engine findings (before calibration filtering), for calibration.
    cloud_findings: list[dict[str, Any]] = field(default_factory=list)
    # {track_id: track_ground_clearance(...)} for tracks with a ring ground estimate.
    ground_ring: dict[Any, dict[str, Any]] = field(default_factory=dict)
    # Cloud finding types disabled by calibration (their check is treated as not run).
    disabled_cloud_types: set[str] = field(default_factory=set)

    def evaluated_sub_keys(self) -> set[str]:
        """Sub-keys of every Tier-1 check that actually ran in this evaluation.

        An auto-issue whose finding is absent may only be treated as fixed if its check ran;
        otherwise absence means "not re-evaluated", not "fixed"."""
        if not self.ok:
            return set()
        out: set[str] = {"invalid_cuboid"}
        for ftype in FINDING_TO_TAXONOMY_CODE:
            if ftype in _CAMERA_TYPES:
                continue
            if ftype in EGO_DEPENDENT_TYPES and not self.engine.get("ego_covers_all_tracks"):
                continue
            if ftype in CLOUD_OR_CAMERA_TYPES and not self.engine.get("point_clouds"):
                continue
            if ftype in calib_mod.ENGINE_GROUND_TYPES and self.engine.get("point_clouds"):
                continue  # dropped in favour of the ring ground check
            if ftype in self.disabled_cloud_types:
                continue
            if ftype == "UNLABELED_FOREGROUND_CLUSTER":
                continue  # filed under the exi_miss sub-key below
            if ftype == "QD010_AXIS_SWAP" and self.engine.get("coord_preset") == "uncalibrated":
                continue
            out.add(ftype.lower())
        if self.engine.get("point_clouds"):
            if self.engine.get("drop_discovery"):
                out.add(MISSED_OBJECT_SUB_KEY)
            if self.engine.get("ground_ring_floating_bands"):
                out.add("ground_ring_floating")
            if self.engine.get("ground_ring_penetration_bands"):
                out.add("ground_ring_penetration")
        return out

    def superseded_sub_keys(self) -> set[str]:
        """Naive sub_keys that may be skipped because Tier-1 covered them."""
        if not self.ok:
            return set()
        out = set(SUPERSEDED_BY_TIER1)
        if self.engine.get("ego_covers_all_tracks"):
            out |= set(SUPERSEDED_WHEN_EGO)
        if self.engine.get("point_clouds"):
            out |= {"z_range"}
        return out


# ---------------------------------------------------------------------------- loading
def load_ego_poses(search_dirs: Sequence[str | Path]) -> EgoPoses | None:
    """First readable ``ego_poses.json`` in ``search_dirs``; ``None`` when absent/unreadable."""
    for d in search_dirs:
        p = Path(d) / "ego_poses.json"
        if p.is_file():
            try:
                ego = EgoPoses.from_json(p)
                if len(ego):
                    return ego
            except (OSError, ValueError, KeyError, TypeError) as exc:
                log.warning("ego_poses.json at %s is unreadable: %s", p, exc)
    return None


def load_taxonomy() -> ErrorTaxonomy | None:
    try:
        return ErrorTaxonomy.load(DEFAULT_TAXONOMY_PATH, DEFAULT_JENKINS_PROFILE_PATH)
    except Exception as exc:  # taxonomy files are shipped; a failure must not break QC
        log.warning("3D error taxonomy failed to load: %s", exc)
        return None


# ------------------------------------------------------------------------ track build
def build_tracks(
    rows: Sequence[Mapping[str, Any]],
    *,
    coord_preset: str = "flu_kitti",
) -> tuple[list[Track], list[dict[str, Any]]]:
    """
    ``rows``: ``{"id", "label", "attributes", "shapes": [{"frame", "points", "outside", "occluded"}]}``.

    A track with a malformed cuboid is skipped and reported (never silently dropped, never
    "repaired"), because a corrupt box is itself a finding.
    When ``coord_preset == 'wlu_nuscenes'`` (+X Right=W, +Y Forward=L, +Z Up=H), cuboids are
    rotated into canonical FLU (+X Forward=L, +Y Left=W, +Z Up=H) without moving any 3D vertex.
    """
    from cvat_ext.core_3d.rotation import rot_z

    is_wlu = str(coord_preset or "").strip().lower() == "wlu_nuscenes"
    rz_pos90 = rot_z(math.pi * 0.5) if is_wlu else None
    tracks: list[Track] = []
    skipped: list[dict[str, Any]] = []
    for row in rows:
        tid = row["id"]
        shapes: list[KeyShape] = []
        bad: dict[str, Any] | None = None
        for sh in row.get("shapes") or []:
            try:
                cub = Cuboid9.from_cvat(list(sh["points"]))
                if is_wlu and rz_pos90 is not None:
                    cub = Cuboid9(
                        cub.center,
                        cub.rotation @ rz_pos90,
                        [float(cub.dims[1]), float(cub.dims[0]), float(cub.dims[2])],
                    )
                shapes.append(
                    KeyShape(
                        frame=int(sh["frame"]),
                        cuboid=cub,
                        outside=bool(sh.get("outside", False)),
                        occluded=bool(sh.get("occluded", False)),
                        attributes=dict(sh.get("attributes") or {}),
                    )
                )
            except (ValueError, TypeError, KeyError) as exc:
                bad = {
                    "track_id": tid,
                    "frame": int(sh.get("frame", -1)) if isinstance(sh, Mapping) else -1,
                    "reason": str(exc),
                    "points": list(sh.get("points") or [])[:9] if isinstance(sh, Mapping) else [],
                }
                break
        if bad is not None:
            skipped.append(bad)
            continue
        if not shapes:
            continue
        try:
            tracks.append(
                Track(tid, str(row.get("label") or "unknown"), shapes, row.get("attributes"))
            )
        except ValueError as exc:  # duplicate frame, etc.
            skipped.append({"track_id": tid, "frame": -1, "reason": str(exc), "points": []})
    return tracks, skipped


def _ego_covers(track: Track, ego: EgoPoses | None, job_frames: range | None) -> bool:
    if ego is None:
        return False
    frames = track.keyframes()
    lo, hi = frames[0], frames[-1]
    if job_frames is not None:
        hi = max(hi, job_frames.stop - 1)
    return all(f in ego for f in range(lo, hi + 1))


# ------------------------------------------------------------------------- conversion
def _pose_at(track: Track, frame: int) -> list[float]:
    try:
        return [float(v) for v in track.frame_state(frame).cuboid.to_cvat()]
    except Exception:
        return [float(v) for v in track.shapes[0].cuboid.to_cvat()]


def _sub_key(finding: Finding9DOF) -> str:
    return finding.finding_type.lower()


_SEVERITY_RANK = {"minor": 0, "major": 1, "critical": 2}
_ENGINE_SEVERITY = {"ADVISORY": "minor", "WARNING": "minor", "BLOCKER": "major"}
# Severity the replaced legacy check used. Replacing a check must never make the gate weaker:
# legacy filed these as `major` (blocking), while the taxonomy defaults some to `minor`.
_LEGACY_SEVERITY_FLOOR = {
    "DIMENSION_JITTER": "major",
    "QD010_AXIS_SWAP": "major",
    "DUPLICATE_CUBOID": "major",
    "ID_SHIFT_TELEPORTATION": "major",
    "ANGULAR_JERK_9DOF": "major",
    "PITCH_ROLL_TILT": "minor",
}


def resolve_severity(taxonomy_severity: str, finding: Finding9DOF) -> str:
    """Highest of: taxonomy default (with its escalations), the engine's own verdict, and the
    severity of the legacy check this finding replaces."""
    candidates = [
        taxonomy_severity,
        _ENGINE_SEVERITY.get(str(finding.severity).upper(), "minor"),
        _LEGACY_SEVERITY_FLOOR.get(finding.finding_type, "minor"),
    ]
    return max(candidates, key=lambda s: _SEVERITY_RANK.get(s, 0))


def _format_bridge_param_val(val: Any) -> str | None:
    if val is None or isinstance(val, bool):
        return str(val).lower() if isinstance(val, bool) else None
    if isinstance(val, int):
        return str(val)
    if isinstance(val, float):
        if not math.isfinite(val):
            return str(val)
        return f"{val:.3f}".rstrip("0").rstrip(".") or "0"
    if isinstance(val, str):
        s = val.strip()
        return s[:64] if s else None
    if isinstance(val, (list, tuple)):
        if len(val) == 3 and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in val):
            return f"{float(val[0]):.2f}x{float(val[1]):.2f}x{float(val[2]):.2f}"
        if len(val) == 2 and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in val):
            return f"{float(val[0]):.2f}..{float(val[1]):.2f}"
        parts = [_format_bridge_param_val(x) for x in val[:4]]
        joined = ",".join(p for p in parts if p)
        return joined[:64] if joined else None
    return None


def _adapt_proposal_for_preset(
    proposal: Mapping[str, Any] | None, coord_preset: str
) -> dict[str, Any] | None:
    if not proposal:
        return None
    out = dict(proposal)
    if str(coord_preset or "").strip().lower() == "wlu_nuscenes":
        act = out.get("action")
        if act == "LOCK_MEDIAN_DIMS" and isinstance(out.get("new_dims"), (list, tuple)) and len(out["new_dims"]) == 3:
            nd = out["new_dims"]
            out["new_dims"] = [float(nd[1]), float(nd[0]), float(nd[2])]
        elif act == "EXPAND_FACE_MARGIN" and isinstance(out.get("face"), str):
            # Canonical +x = native +y, -x = -y, +y = -x, -y = +x, +/-z unchanged
            wlu_face_map = {"+x": "+y", "-x": "-y", "+y": "-x", "-y": "+x", "+z": "+z", "-z": "-z"}
            out["face"] = wlu_face_map.get(out["face"].lower(), out["face"])
    return out


def _pose_from_row_or_track(
    row: Mapping[str, Any] | None, track: Track | None, frame: int, coord_preset: str
) -> list[float] | None:
    if track is None:
        return None
    if str(coord_preset or "").strip().lower() == "wlu_nuscenes" and row is not None:
        for sh in row.get("shapes") or []:
            if int(sh.get("frame", -1)) == frame and len(sh.get("points") or []) >= 9:
                return [float(v) for v in sh["points"][:9]]
        # Convert canonical FLU pose back to native WLU
        from cvat_ext.core_3d.rotation import rot_z

        try:
            cub = track.frame_state(frame).cuboid
        except Exception:
            cub = track.shapes[0].cuboid
        nat = Cuboid9(
            cub.center,
            cub.rotation @ rot_z(-math.pi * 0.5),
            [float(cub.dims[1]), float(cub.dims[0]), float(cub.dims[2])],
        )
        return [float(v) for v in nat.to_cvat()]
    return _pose_at(track, frame)


def _build_finding_params(
    finding: Finding9DOF,
    track: Track | None,
    *,
    proposal: Mapping[str, Any] | None = None,
) -> dict[str, str]:
    params: dict[str, str] = {}
    if track is not None and track.label:
        params["class"] = str(track.label)
    if finding.rule_id:
        params["rule"] = str(finding.rule_id)
    if track is not None:
        kfs = [ks.frame for ks in track.shapes if not ks.outside]
        f0 = int(finding.frames[0])
        if kfs and f0 not in kfs:
            params["nearest_kf"] = str(min(kfs, key=lambda k: abs(k - f0)))
    prop = proposal if proposal is not None else finding.proposal
    if isinstance(prop, Mapping) and prop.get("action"):
        act = str(prop["action"])
        params["patch_action"] = act
        if act == "LOCK_MEDIAN_DIMS" and isinstance(prop.get("new_dims"), (list, tuple)) and len(prop["new_dims"]) == 3:
            nd = prop["new_dims"]
            params["target_d0"] = f"{float(nd[0]):.2f}"
            params["target_d1"] = f"{float(nd[1]):.2f}"
            params["target_d2"] = f"{float(nd[2]):.2f}"
        elif act == "SWAP_LENGTH_WIDTH_AND_TURN_90":
            params["turn_sign"] = str(int(prop.get("turn_sign") or 1))
        elif act == "ALIGN_YAW_LSHAPE" and prop.get("delta_yaw_rad") is not None:
            params["delta_yaw_deg"] = f"{math.degrees(float(prop['delta_yaw_rad'])):+.1f}"
            if prop.get("fitted_yaw_rad") is not None:
                params["target_yaw_deg"] = f"{math.degrees(float(prop['fitted_yaw_rad'])):.1f}"
        elif act == "EXPAND_FACE_MARGIN":
            if prop.get("face"):
                params["face"] = str(prop["face"])
            if prop.get("delta_m") is not None:
                params["delta_m"] = f"{float(prop['delta_m']):.2f}"
        if prop.get("track_wide"):
            params["track_wide"] = "true"
    for k, v in (finding.measurements or {}).items():
        if len(params) >= 12:
            break
        fv = _format_bridge_param_val(v)
        if fv is not None:
            params[str(k)] = fv
    for k, v in (finding.thresholds or {}).items():
        if len(params) >= 14:
            break
        fv = _format_bridge_param_val(v)
        if fv is not None:
            key_name = str(k) if str(k).startswith(("max_", "min_", "tol", "limit")) else f"thr_{k}"
            params[key_name] = fv
    return params


def finding_to_violation(
    finding: Finding9DOF,
    track: Track | None,
    taxonomy: ErrorTaxonomy,
    *,
    track_visible_len: int | None = None,
    row: Mapping[str, Any] | None = None,
    coord_preset: str = "flu_kitti",
) -> dict[str, Any]:
    mapped = map_finding_to_taxonomy(
        finding,
        taxonomy,
        track_visible_len=track_visible_len,
        track_last_frame=track.last_frame if track is not None else None,
    )
    f0, f1 = int(finding.frames[0]), int(finding.frames[1])
    pose = _pose_from_row_or_track(row, track, f0, coord_preset)
    proposal = _adapt_proposal_for_preset(finding.proposal, coord_preset)
    return {
        "legacy_code": mapped["code"],
        "severity": resolve_severity(mapped["severity"], finding),
        "track_id": finding.track_id if isinstance(finding.track_id, int) else None,
        "frame": f0,
        "frames": list(range(f0, f1 + 1)),
        "message": finding.message,
        "sub_key": _sub_key(finding),
        "pose": pose,
        "proposal": proposal,
        "patch": build_patch(row, proposal, (f0, f1)) if row is not None else None,
        "rule_id": finding.rule_id,
        "finding_type": finding.finding_type,
        "evaluation_status": finding.evaluation_status,
        "route": finding.route.value,
        "intervals": [list(iv) for iv in finding.intervals],
        "measurements": dict(finding.measurements or {}),
        "thresholds": dict(finding.thresholds or {}),
        "params": _build_finding_params(finding, track, proposal=proposal),
        "source": "tier1",
    }


# ----------------------------------------------------------------------------- runner
def run_tier1(
    rows: Sequence[Mapping[str, Any]],
    *,
    ego: EgoPoses | None = None,
    taxonomy: ErrorTaxonomy | None = None,
    scale_tolerance_ratio: float = 0.10,
    max_yaw_jump_deg: float = 45.0,
    max_tilt_deg: float = 15.0,
    point_clouds: Mapping[int, np.ndarray] | None = None,
    point_counts: Mapping[Any, Mapping[int, int]] | None = None,
    job_frames: range | None = None,
    calibration: Mapping[str, Any] | None = None,
    raw_cloud_findings: bool = False,
    coord_preset: str = "flu_kitti",
) -> Tier1Result:
    """
    Runs the Tier-1 engine. Never raises: any failure yields ``ok=False`` so the caller can
    fall back to the legacy checks and say so.
    """
    res = Tier1Result()
    try:
        tax = taxonomy or load_taxonomy()
        if tax is None:
            res.error = "taxonomy unavailable"
            return res
        preset_norm = str(coord_preset or "flu_kitti").strip().lower()
        tracks, res.skipped_tracks = build_tracks(rows, coord_preset=preset_norm)
        by_id = {t.track_id: t for t in tracks}
        rows_by_id = {r["id"]: r for r in rows}

        # job thresholds are authoritative; no policy is bound (policy_rules.yaml is a draft).
        # require_ego_for_kinematics=True so we never evaluate velocity on sensor coordinates.
        checker = Checker9DOF(
            policy=None,
            max_dim_jitter_ratio=float(scale_tolerance_ratio),
            max_angular_jerk_deg=float(max_yaw_jump_deg),
            max_slope_tilt_deg=float(max_tilt_deg),
            require_ego_for_kinematics=True,
        )
        findings = checker.check_sequence(
            tracks,
            ego=ego,
            point_clouds=dict(point_clouds) if point_clouds else None,
            point_counts=point_counts,
        )

        ego_all = bool(tracks) and all(_ego_covers(t, ego, job_frames) for t in tracks)
        res.engine = {
            "name": "core_3d.Checker9DOF",
            "coord_preset": preset_norm,
            "ego_poses": ego is not None,
            "ego_covers_all_tracks": ego_all,
            "point_clouds": bool(point_clouds),
            "policy": "not bound; job thresholds authoritative (policy_rules.yaml is draft)",
            "tracks_checked": len(tracks),
            "tracks_skipped": len(res.skipped_tracks),
            # missed-object discovery links clusters across frames; needs >= 3 cloud frames
            "drop_discovery": bool(point_clouds) and len(point_clouds) >= 3,
            "calibration_status": (calibration or {}).get("status"),
            # range bands where the ring ground check can fire (empty = check does not run)
            "ground_ring_floating_bands": sorted(
                b for b, e in ((calibration or {}).get("ground_ring") or {}).get("bands", {}).items()
                if isinstance(e, Mapping) and e.get("floating_m") is not None
            ) if point_clouds else [],
            "ground_ring_penetration_bands": sorted(
                b for b, e in ((calibration or {}).get("ground_ring") or {}).get("bands", {}).items()
                if isinstance(e, Mapping) and e.get("penetration_m") is not None
            ) if point_clouds else [],
        }
        if calibration:
            res.disabled_cloud_types = {
                t for t, flt in (calibration.get("filters") or {}).items()
                if isinstance(flt, Mapping) and flt.get("disabled")
            }
        drop_gate = ((calibration or {}).get("missed_objects") or {}).get("gate")

        seen: set[tuple[Any, str, int, int]] = set()
        for f in findings:
            if f.evaluation_status == "NOT_EVALUABLE":
                res.not_evaluable.append(
                    {
                        "track_id": f.track_id,
                        "finding_type": f.finding_type,
                        "rule_id": f.rule_id,
                        "message": f.message,
                        "frames": list(f.frames),
                    }
                )
                continue
            if f.finding_type in SUPPRESSED_FINDING_TYPES:
                continue
            if preset_norm == "uncalibrated" and f.finding_type == "QD010_AXIS_SWAP":
                continue
            track = by_id.get(f.track_id) if f.track_id is not None else None
            # G16: a track that simply runs to the end of the job window is not evidence
            # that the object vanished; do not demand an `outside` keyframe there.
            if (
                f.finding_type in ("G16_OUTSIDE_MISSING", "G16_SHORT_TRACK")
                and track is not None
                and job_frames is not None
                and track.last_frame >= job_frames.stop - 1
            ):
                continue
            # The engine treats a frame without a point count as 0 points. With sampled clouds
            # that turns every unsampled frame into a fake "zero support" ghost; drop those.
            if (
                f.finding_type == "CLOSE_RANGE_ZERO_SUPPORT"
                and point_clouds
                and not all(fr in point_clouds for fr in range(int(f.frames[0]), int(f.frames[1]) + 1))
            ):
                continue
            key = (f.track_id, f.finding_type, int(f.frames[0]), int(f.frames[1]))
            if key in seen:
                continue
            seen.add(key)
            is_cloud = f.finding_type in CLOUD_OR_CAMERA_TYPES
            if is_cloud:
                res.cloud_findings.append(
                    {
                        "track_id": f.track_id,
                        "finding_type": f.finding_type,
                        "measurements": dict(f.measurements or {}),
                        "frames": [int(f.frames[0]), int(f.frames[1])],
                    }
                )
                if f.finding_type in calib_mod.ENGINE_GROUND_TYPES:
                    continue  # engine zone plane measured unreliable; see ground_ring
                if f.finding_type == "UNLABELED_FOREGROUND_CLUSTER":
                    mv = missed_object_violation(f, drop_gate, calibrated=bool(calibration))
                    if mv is not None:
                        res.violations.append(mv)
                    continue
                if calibration and not calib_mod.passes_filter(
                    f.finding_type, f.measurements or {}, calibration
                ):
                    continue
            try:
                vis_len = None
                if track is not None:
                    vis_len = sum(
                        1
                        for fr in range(track.first_frame, track.last_frame + 1)
                        if track.frame_state(fr).visible
                    )
                v = finding_to_violation(
                    f,
                    track,
                    tax,
                    track_visible_len=vis_len,
                    row=rows_by_id.get(f.track_id),
                    coord_preset=preset_norm,
                )
                v["cloud_derived"] = is_cloud
                if is_cloud and not calibration:
                    v["severity"] = "minor"
                    v["message"] += UNCALIBRATED_SUFFIX
                res.violations.append(v)
            except TaxonomyError:
                res.unmapped.append(f.finding_type)

        if point_clouds:
            for t in tracks:
                g = _track_ring(t, point_clouds)
                if g is None:
                    continue
                res.ground_ring[t.track_id] = g
                if calibration:
                    gv = ground_ring_violation(
                        t, g, calibration, rows_by_id.get(t.track_id), coord_preset=preset_norm
                    )
                    if gv is not None:
                        res.violations.append(gv)
        res.ok = True
    except Exception as exc:  # engine must never take QC down
        log.exception("Tier-1 engine failed")
        res.ok = False
        res.error = f"{type(exc).__name__}: {exc}"
    return res


def _track_ring(track: Track, clouds: Mapping[int, np.ndarray]) -> dict[str, Any] | None:
    frames: dict[int, tuple[Any, Any, float]] = {}
    for f in clouds:
        if f < track.first_frame:
            continue
        st = track.frame_state(int(f))
        if not st.visible:
            continue
        box = st.cuboid
        frames[int(f)] = (box.center.tolist(), box.dims.tolist(), float(box.yaw))
    return track_ground_clearance(frames, dict(clouds))


def ground_ring_violation(
    track: Track,
    g: Mapping[str, Any],
    calibration: Mapping[str, Any],
    row: Mapping[str, Any] | None,
    *,
    coord_preset: str = "flu_kitti",
) -> dict[str, Any] | None:
    """GEO-GND finding from the track's median ring clearance, only in calibrated range bands."""
    thr = calib_mod.ground_thresholds(calibration, float(g["range_m"]))
    clr = float(g["clearance_m"])
    if thr["floating_m"] is not None and clr > float(thr["floating_m"]):
        ftype, word, lim = "GROUND_RING_FLOATING", "floats", float(thr["floating_m"])
    elif thr["penetration_m"] is not None and clr < -float(thr["penetration_m"]):
        ftype, word, lim = "GROUND_RING_PENETRATION", "sinks", float(thr["penetration_m"])
    else:
        return None
    span = (track.first_frame, track.last_frame)
    per_frame_clr = g.get("per_frame_clearance") or {}
    frame_offsets_z = {str(k): round(-float(v), 4) for k, v in per_frame_clr.items()}
    proposal: dict[str, Any] = {"action": "SNAP_TO_GROUND", "offset_z": round(-clr, 4)}
    if frame_offsets_z:
        proposal["frame_offsets_z"] = frame_offsets_z
    frames = [int(f) for f in g["frames"]]
    params: dict[str, str] = {
        "class": str(track.label),
        "patch_action": "SNAP_TO_GROUND",
        "clearance_m": f"{clr:+.2f}m",
        "limit_m": f"{lim:.2f}m",
        "range_m": f"{float(g['range_m']):.1f}m",
        "state": "floating" if clr > 0 else "sunk",
        "rule": "G04",
    }
    if g.get("first_ground_z") is not None:
        gz = float(g["first_ground_z"])
        params["ground_z"] = f"{gz:.2f}"
        params["target_z_bot"] = f"{gz:.3f}"
    kfs = [ks.frame for ks in track.shapes if not ks.outside]
    if kfs and frames[0] not in kfs:
        params["nearest_kf"] = str(min(kfs, key=lambda k: abs(k - frames[0])))
    return {
        "legacy_code": "GEO-GND",
        "severity": "major",
        "track_id": track.track_id if isinstance(track.track_id, int) else None,
        "frame": frames[0],
        "frames": frames,
        "message": (
            f"Track {track.track_id} {word} {abs(clr):.2f} m relative to the local ground "
            f"(median over {len(frames)} frames at ~{float(g['range_m']):.0f} m; calibrated limit {lim:.2f} m)"
        ),
        "sub_key": ftype.lower(),
        "pose": _pose_from_row_or_track(row, track, frames[0], coord_preset),
        "proposal": proposal,
        "patch": build_patch(row, proposal, span) if row is not None else None,
        "rule_id": "G04",
        "finding_type": ftype,
        "evaluation_status": "EVALUATED",
        "route": "proposal",
        "intervals": [list(span)],
        "params": params,
        "source": "tier1",
        "cloud_derived": True,
    }


def missed_object_violation(
    finding: Finding9DOF,
    gate: Mapping[str, Any] | None,
    *,
    calibrated: bool,
) -> dict[str, Any] | None:
    """Gated unlabeled-foreground cluster -> EXI-MISS *candidate* (minor, non-blocking).

    Measured on Waymo ground truth: ~5-7 of 10 deleted cars found, ~1 false alarm per
    20-frame plan, so it must never block submission on its own."""
    m = finding.measurements or {}
    if not calib_mod.drop_candidate_passes(m, gate):
        return None
    cs = [float(v) for v in (m.get("centroid_sensor_m") or [0.0, 0.0, 0.0])][:3]
    cw = [float(v) for v in (m.get("centroid_world_m") or cs)][:3]
    dims = [float(v) for v in (m.get("median_dims_m") or [1.0, 1.0, 1.0])][:3]
    gx = int(math.floor(cw[0] / _DROP_GRID_M))
    gy = int(math.floor(cw[1] / _DROP_GRID_M))
    f0, f1 = int(finding.frames[0]), int(finding.frames[1])
    msg = (
        f"Possible missed object: unlabeled car-sized cluster (~{float(m.get('mean_points', 0)):.0f} pts, "
        f"{dims[0]:.1f}x{dims[1]:.1f}x{dims[2]:.1f} m, ~{math.hypot(cs[0], cs[1]):.0f} m) on frames {f0}-{f1}. "
        "Candidate only: verify in the point cloud"
    )
    if not calibrated:
        msg += UNCALIBRATED_SUFFIX
    return {
        "legacy_code": "EXI-MISS",
        "severity": "minor",
        "track_id": None,
        "ref_id": f"w{gx}_{gy}",
        "frame": f0,
        "frames": list(range(f0, f1 + 1)),
        "message": msg,
        "sub_key": MISSED_OBJECT_SUB_KEY,
        "pose": [*cs, 0.0, 0.0, 0.0, *dims],
        "proposal": None,
        "patch": None,
        "rule_id": "G05",
        "finding_type": "UNLABELED_FOREGROUND_CLUSTER",
        "evaluation_status": "EVALUATED",
        "route": finding.route.value,
        "intervals": [[f0, f1]],
        "params": {
            "cluster_pts": f"{float(m.get('mean_points', 0)):.0f}",
            "est_dims": f"{dims[0]:.1f}x{dims[1]:.1f}x{dims[2]:.1f}m",
            "range_m": f"{math.hypot(cs[0], cs[1]):.1f}m",
            "pos": f"{cs[0]:.1f},{cs[1]:.1f},{cs[2]:.1f}m",
            "rule": "G05",
        },
        "source": "tier1",
        "cloud_derived": True,
        "centroid_world_m": cw,
    }


def invalid_cuboid_violations(skipped: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Malformed cuboids (non-finite, non-positive dims, short arrays) are a GEO-SIZE defect."""
    out: list[dict[str, Any]] = []
    for s in skipped:
        tid = s.get("track_id")
        pose = [float(v) for v in (s.get("points") or []) if _finite(v)]
        out.append(
            {
                "legacy_code": "GEO-SIZE",
                "severity": "critical",
                "track_id": tid if isinstance(tid, int) else None,
                "frame": max(int(s.get("frame", 0)), 0),
                "frames": [max(int(s.get("frame", 0)), 0)],
                "message": f"Malformed cuboid: {s.get('reason')}",
                "sub_key": "invalid_cuboid",
                "pose": pose if len(pose) >= 9 else None,
                "proposal": None,
                "patch": None,
                "rule_id": "G01",
                "finding_type": "INVALID_DIMENSIONS",
                "evaluation_status": "EVALUATED",
                "route": "reviewer",
                "intervals": [],
                "params": {
                    "reason": str(s.get("reason") or "malformed")[:64],
                    "rule": "G01",
                },
                "source": "tier1",
            }
        )
    return out


def _finite(v: Any) -> bool:
    try:
        return math.isfinite(float(v))
    except (TypeError, ValueError):
        return False
