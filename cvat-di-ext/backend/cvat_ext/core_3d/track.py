"""
track.py - Track / keyframe model with CVAT-faithful materialisation.

A CVAT cuboid *track* stores only keyframes. Every other frame is interpolated
on the fly, and those interpolated boxes are what the reviewer (and the
downstream model) actually sees. QA that only looks at keyframes misses them,
so :meth:`Track.materialise` produces a box for every frame, using the same
rules as ``cvat-core/src/annotations-objects/track.ts``:

* frame is a keyframe            -> that keyframe, exactly;
* between two keyframes          -> interpolated; ``outside`` / ``occluded`` are
  inherited from the *left* keyframe (a left keyframe with ``outside=True``
  therefore hides every frame until the next keyframe);
* after the last keyframe        -> last keyframe held unchanged (sensor frame);
* before the first keyframe      -> first keyframe held, forced ``outside=True``.

The interpolation mode of each materialised frame is recorded so findings can
say whether a box was drawn by a human or computed by CVAT.
"""

from __future__ import annotations

import bisect
import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple, Union

import numpy as np

from .cuboid9 import Cuboid9
from .interpolation import (
    interpolate_cuboid_sensor,
    interpolate_cuboid_world,
    time_alpha,
)

# Interpolation provenance of a materialised frame.
KEYFRAME = "keyframe"
INTERP_WORLD = "interpolated_world"
INTERP_SENSOR = "interpolated_sensor"
HELD_AFTER = "held_after_last"
HELD_BEFORE = "held_before_first"


# ---------------------------------------------------------------------- ego poses
@dataclass(frozen=True, init=False)
class EgoFrame:
    """Ego pose of one frame: ``world_from_vehicle`` 4x4 and timestamp in seconds."""

    pose: np.ndarray
    timestamp: float

    def __init__(self, pose: Union[np.ndarray, Sequence[Sequence[float]]], timestamp: float) -> None:
        arr = np.array(pose, dtype=float)
        if arr.shape != (4, 4):
            raise ValueError(f"ego pose must be 4x4, got {arr.shape}")
        arr.setflags(write=False)
        object.__setattr__(self, "pose", arr)
        object.__setattr__(self, "timestamp", float(timestamp))


class EgoPoses:
    """Per-frame ego poses keyed by the CVAT frame index."""

    _frames: Dict[int, EgoFrame]

    def __init__(self, frames: Mapping[int, EgoFrame]) -> None:
        self._frames: Dict[int, EgoFrame] = dict(frames)

    @classmethod
    def from_json(cls, path: Union[str, Path]) -> "EgoPoses":
        """Load the ``ego_poses.json`` sidecar (as written for the Waymo CVAT tasks)."""
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        frames: Dict[int, EgoFrame] = {}
        for item in data["frames"]:
            ts = item.get("timestamp_seconds")
            if ts is None and item.get("timestamp_micros") is not None:
                ts = float(item["timestamp_micros"]) / 1e6
            frames[int(item["cvat_frame_index"])] = EgoFrame(item["pose_transform_world"], float(ts))
        return cls(frames)

    def get(self, frame: int) -> Optional[EgoFrame]:
        return self._frames.get(frame)

    def __contains__(self, frame: int) -> bool:
        return frame in self._frames

    def __len__(self) -> int:
        return len(self._frames)

    def frames(self) -> List[int]:
        return sorted(self._frames)


# ---------------------------------------------------------------------- track model
@dataclass(frozen=True)
class KeyShape:
    """One stored shape of a track (what CVAT persists)."""

    frame: int
    cuboid: Cuboid9
    outside: bool = False
    occluded: bool = False
    attributes: Mapping[str, Any] = field(default_factory=dict)

    @property
    def visible(self) -> bool:
        return not self.outside


@dataclass(frozen=True)
class TrackFrame:
    """The state of a track at one frame after materialisation."""

    frame: int
    cuboid: Cuboid9
    outside: bool
    occluded: bool
    is_keyframe: bool
    mode: str  # KEYFRAME | INTERP_WORLD | INTERP_SENSOR | HELD_AFTER | HELD_BEFORE

    @property
    def visible(self) -> bool:
        return not self.outside


class Track:
    """A CVAT cuboid track: id, label and keyframes."""

    track_id: Union[int, str]
    label: str
    shapes: List[KeyShape]
    attributes: Dict[str, Any]
    _by_frame: Dict[int, KeyShape]
    _frames: List[int]

    def __init__(
        self,
        track_id: Union[int, str],
        label: str,
        shapes: Iterable[KeyShape],
        attributes: Optional[Mapping[str, Any]] = None,
    ) -> None:
        ordered = sorted(shapes, key=lambda s: s.frame)
        if not ordered:
            raise ValueError(f"track {track_id!r} has no shapes")
        frames = [s.frame for s in ordered]
        if len(set(frames)) != len(frames):
            raise ValueError(f"track {track_id!r} has duplicate shapes on the same frame")
        self.track_id = track_id
        self.label = label
        self.shapes: List[KeyShape] = ordered
        self.attributes: Dict[str, Any] = dict(attributes or {})
        self._frames: List[int] = frames
        self._by_frame: Dict[int, KeyShape] = {s.frame: s for s in ordered}

    # ------------------------------------------------------------------ basics
    @property
    def first_frame(self) -> int:
        return self._frames[0]

    @property
    def last_frame(self) -> int:
        return self._frames[-1]

    def keyframes(self) -> List[int]:
        return list(self._frames)

    def shape_at(self, frame: int) -> Optional[KeyShape]:
        return self._by_frame.get(frame)

    def __repr__(self) -> str:
        return f"Track(id={self.track_id!r}, label={self.label!r}, keyframes={len(self.shapes)}, span=[{self.first_frame}, {self.last_frame}])"

    # ------------------------------------------------------------------ interpolation
    def _neighbours(self, frame: int) -> Tuple[Optional[KeyShape], Optional[KeyShape]]:
        """(left, right) shapes as CVAT picks them: left = shape on/before frame, right = next after."""
        i = bisect.bisect_right(self._frames, frame)
        left = self.shapes[i - 1] if i > 0 else None
        right = self.shapes[i] if i < len(self.shapes) else None
        return left, right

    def frame_state(
        self,
        frame: int,
        ego: Optional[EgoPoses] = None,
        use_ego: bool = True,
    ) -> TrackFrame:
        """State of the track at ``frame`` following CVAT's rules (see module docstring)."""
        left, right = self._neighbours(frame)

        if left is not None and left.frame == frame:
            return TrackFrame(frame, left.cuboid, left.outside, left.occluded, True, KEYFRAME)

        if left is None and right is not None:
            return TrackFrame(frame, right.cuboid, True, right.occluded, False, HELD_BEFORE)

        if right is None:
            assert left is not None
            return TrackFrame(frame, left.cuboid, left.outside, left.occluded, False, HELD_AFTER)

        assert left is not None
        # strictly between two keyframes
        left_pts, right_pts = left.cuboid.to_cvat(), right.cuboid.to_cvat()
        pts: Optional[List[float]] = None
        mode = INTERP_SENSOR
        if use_ego and ego is not None:
            e_left, e_right, e_target = ego.get(left.frame), ego.get(right.frame), ego.get(frame)
            if e_left is not None and e_right is not None and e_target is not None:
                alpha = time_alpha(e_left.timestamp, e_right.timestamp, e_target.timestamp)
                if alpha is not None:
                    pts = interpolate_cuboid_world(
                        left_pts, right_pts, e_left.pose, e_right.pose, e_target.pose, alpha
                    )
                    if all(np.isfinite(pts)):
                        mode = INTERP_WORLD
                    else:
                        pts = None
        if pts is None:
            offset = (frame - left.frame) / (right.frame - left.frame)
            pts = interpolate_cuboid_sensor(left_pts, right_pts, offset)
        return TrackFrame(frame, Cuboid9.from_cvat(pts), left.outside, left.occluded, False, mode)

    def materialise(
        self,
        frames: Optional[Iterable[int]] = None,
        ego: Optional[EgoPoses] = None,
        use_ego: bool = True,
    ) -> Dict[int, TrackFrame]:
        """Box for every requested frame (default: first..last keyframe, inclusive)."""
        if frames is None:
            frames = range(self.first_frame, self.last_frame + 1)
        return {f: self.frame_state(f, ego=ego, use_ego=use_ego) for f in frames}

    # ------------------------------------------------------------------ structure helpers
    def keyframe_gaps(self) -> List[Tuple[int, int, int]]:
        """``(left, right, gap)`` for each pair of consecutive keyframes whose left is *not* outside.

        These are the spans CVAT interpolates over; the gap is in frames. Feeds the
        "interpolate from x frames" rule (G13).
        """
        out: List[Tuple[int, int, int]] = []
        for a, b in zip(self.shapes, self.shapes[1:]):
            if not a.outside:
                out.append((a.frame, b.frame, b.frame - a.frame))
        return out

    @staticmethod
    def visible_runs(states: Mapping[int, TrackFrame]) -> List[Tuple[int, int]]:
        """Contiguous ``(start, end)`` frame runs (inclusive) where the track is not outside."""
        runs: List[Tuple[int, int]] = []
        start: Optional[int] = None
        prev: Optional[int] = None
        for f in sorted(states):
            if states[f].visible:
                if start is None or prev is None:
                    start = prev = f
                elif f == prev + 1:
                    prev = f
                else:
                    runs.append((start, prev))
                    start = prev = f
            elif start is not None and prev is not None:
                runs.append((start, prev))
                start = prev = None
        if start is not None and prev is not None:
            runs.append((start, prev))
        return runs


# ---------------------------------------------------------------------- 4D Canonical Point Aggregation

@dataclass(frozen=True, eq=False)
class CanonicalPointCloud:
    """Multi-frame ego- & box-compensated canonical object point cloud."""

    track_id: Union[int, str]
    voxel_points: np.ndarray               # (V, 3) deduplicated canonical points in object frame
    raw_point_count: int
    voxel_count: int
    contributing_frames: Tuple[int, ...]
    wall_samples: Tuple[Tuple[str, int, bool, float], ...]  # (face, frame, is_keyframe, local_x_edge)


def accumulate_canonical_points(
    track: Track,
    materialised: Mapping[int, TrackFrame],
    non_ground_clouds: Mapping[int, np.ndarray],
    *,
    voxel_size_m: float = 0.05,
    shell_margin_m: float = 0.35,
    pre_local_by_frame: Optional[Mapping[int, np.ndarray]] = None,
    deduplicate_voxels: bool = True,
) -> CanonicalPointCloud:
    """Transforms enclosed + shell LiDAR returns across frames into the canonical object frame."""
    chunks: List[np.ndarray] = []
    frames_used: List[int] = []
    wall_samples: List[Tuple[str, int, bool, float]] = []
    raw_total = 0

    for f in sorted(materialised.keys()):
        st = materialised[f]
        if not st.visible:
            continue
        box = st.cuboid
        cx, cy, _ = (float(v) for v in box.center)
        half = box.dims * 0.5 + shell_margin_m

        if pre_local_by_frame is not None and f in pre_local_by_frame:
            local = pre_local_by_frame[f]
            if len(local) == 0:
                continue
        else:
            if f not in non_ground_clouds:
                continue
            pts = np.asarray(non_ground_clouds[f], dtype=float)
            if len(pts) == 0:
                continue
            r_bound = math.hypot(float(half[0]), float(half[1])) + 0.15
            xyz = pts[:, :3]
            near = (np.abs(xyz[:, 0] - cx) <= r_bound) & (np.abs(xyz[:, 1] - cy) <= r_bound)
            if not np.any(near):
                continue
            local = (xyz[near] - box.center) @ box.rotation

        in_shell = (
            (np.abs(local[:, 0]) <= half[0])
            & (np.abs(local[:, 1]) <= half[1])
            & (np.abs(local[:, 2]) <= half[2])
        )
        loc_keep = local[in_shell]
        if len(loc_keep) == 0:
            continue

        if deduplicate_voxels:
            chunks.append(loc_keep)
        frames_used.append(f)
        raw_total += int(len(loc_keep))

        # Record longitudinal bumper wall position when sensor clearly faces -X or +X
        if len(loc_keep) >= 8:
            dist_xy = math.hypot(cx, cy)
            if dist_xy > 1.0:
                R = box.rotation
                # Vector from box to sensor (0, 0) dotted with box +X
                dot_x = ((-cx) * float(R[0, 0]) + (-cy) * float(R[1, 0])) / dist_xy
                if dot_x < -0.25:
                    # Sensor faces -X wall (rear bumper)
                    sx = np.sort(loc_keep[:, 0])
                    p5 = float(sx[max(0, int((len(sx) - 1) * 0.05))])
                    wall_samples.append(("-X", f, st.is_keyframe, p5))
                elif dot_x > 0.25:
                    # Sensor faces +X wall (front bumper)
                    sx = np.sort(loc_keep[:, 0])
                    p95 = float(sx[min(len(sx) - 1, int(round((len(sx) - 1) * 0.95)))])
                    wall_samples.append(("+X", f, st.is_keyframe, p95))

    if raw_total == 0:
        return CanonicalPointCloud(
            track_id=track.track_id,
            voxel_points=np.zeros((0, 3), dtype=float),
            raw_point_count=0,
            voxel_count=0,
            contributing_frames=(),
            wall_samples=(),
        )

    if deduplicate_voxels:
        all_local = np.vstack(chunks)
        inv_v = 1.0 / max(1e-3, float(voxel_size_m))
        ijk = np.floor((all_local + 64.0) * inv_v).astype(np.int64)
        np.clip(ijk, 0, (1 << 20) - 1, out=ijk)
        keys = (ijk[:, 0] << 40) | (ijk[:, 1] << 20) | ijk[:, 2]
        _, uniq_idx = np.unique(keys, return_index=True)
        voxels = all_local[np.sort(uniq_idx)]
    else:
        voxels = np.zeros((0, 3), dtype=float)

    return CanonicalPointCloud(
        track_id=track.track_id,
        voxel_points=voxels,
        raw_point_count=raw_total,
        voxel_count=int(len(voxels)),
        contributing_frames=tuple(frames_used),
        wall_samples=tuple(wall_samples),
    )


def audit_canonical_track_drift(
    canonical: CanonicalPointCloud,
    drift_threshold_m: float = 0.25,
) -> Optional[Dict[str, Any]]:
    """Detects longitudinal keyframe interpolation lag (`INTERPOLATION_DRIFT`, G13) from canonical wall shifts."""
    if len(canonical.wall_samples) < 3:
        return None

    best_alert: Optional[Dict[str, Any]] = None
    for face in ("-X", "+X"):
        kf_vals = [x for fc, _, is_kf, x in canonical.wall_samples if fc == face and is_kf]
        interp_items = [(frm, x) for fc, frm, is_kf, x in canonical.wall_samples if fc == face and not is_kf]
        if len(kf_vals) < 2 or not interp_items:
            continue
        if float(np.std(kf_vals)) > 0.18:
            continue
        ref_x = float(np.median(kf_vals))
        drifts = [(frm, abs(x - ref_x), x - ref_x) for frm, x in interp_items]
        worst_frm, worst_abs, worst_signed = max(drifts, key=lambda item: item[1])
        if worst_abs > drift_threshold_m:
            drift_frames = [frm for frm, d_abs, _ in drifts if d_abs > drift_threshold_m]
            cand = {
                "face": face,
                "worst_frame": worst_frm,
                "frame_start": min(drift_frames),
                "frame_end": max(drift_frames),
                "max_drift_m": round(float(worst_abs), 3),
                "signed_drift_m": round(float(worst_signed), 3),
                "keyframe_ref_x": round(ref_x, 3),
                "num_drifted_frames": len(drift_frames),
            }
            if best_alert is None or cand["max_drift_m"] > best_alert["max_drift_m"]:
                best_alert = cand
    return best_alert

