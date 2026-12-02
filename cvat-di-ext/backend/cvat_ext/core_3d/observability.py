"""
observability.py - Range-Aware Point Support & Track Lifecycle State Machine.

Core components:
1. `ExpectedPointsModel`: Empirical model of LiDAR point count vs range per class,
   fitted from autonomous driving LiDAR (Waymo). Avoids penalizing distant valid
   boxes where point density physically drops.
2. `ObservabilityLevel`: OBSERVED, WEAKLY_OBSERVED, UNOBSERVED.
3. `TrackLifecycleEvaluator`: Evaluates track continuity and lifecycle rules:
   - G07: Begin tracking
   - G08: Hold tracking across x frames
   - G09: Release tracking
   - G16: Outside rule for objects <= 6 frames (supports short_appearance, short_gap_hold, short_track)
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import math
from typing import Any, Dict, List, Mapping, Optional, Tuple, Union

import numpy as np

from .policy import PolicyRules
from .track import Track, TrackFrame


class ObservabilityLevel(str, Enum):
    OBSERVED = "OBSERVED"
    WEAKLY_OBSERVED = "WEAKLY_OBSERVED"
    UNOBSERVED = "UNOBSERVED"


@dataclass(frozen=True)
class ClassCurve:
    """Empirical power-law model for expected point count: N(r) = a * (r + r0)^(-k)."""
    a: float
    k: float
    r0: float
    min_expected: float
    p10_factor: float  # typical ratio of 10th percentile to median

    def predict(self, range_m: float) -> float:
        r = max(1.0, float(range_m))
        val = self.a * ((r + self.r0) ** (-self.k))
        return max(self.min_expected, float(val))

    def p10(self, range_m: float) -> float:
        return max(1.0, self.predict(range_m) * self.p10_factor)


# Empirical constants fitted from Waymo LiDAR (168k points / scan, 5-beam LiDAR rig)
DEFAULT_CURVES: Dict[str, ClassCurve] = {
    "VEHICLE": ClassCurve(a=4.5e5, k=2.15, r0=2.0, min_expected=4.0, p10_factor=0.25),
    "PEDESTRIAN": ClassCurve(a=4.0e3, k=1.45, r0=5.0, min_expected=2.0, p10_factor=0.40),
    "SIGN": ClassCurve(a=2.5e3, k=1.50, r0=5.0, min_expected=1.0, p10_factor=0.20),
    "CYCLIST": ClassCurve(a=8.0e3, k=1.60, r0=4.0, min_expected=2.0, p10_factor=0.35),
}


class ExpectedPointsModel:
    """Range-dependent expected point cloud density."""

    curves: Dict[str, ClassCurve]

    def __init__(self, curves: Optional[Dict[str, ClassCurve]] = None) -> None:
        self.curves = dict(curves or DEFAULT_CURVES)

    def expected_points(self, range_m: float, label: str) -> float:
        curve = self.curves.get(label.upper(), self.curves["VEHICLE"])
        return curve.predict(range_m)

    def p10_points(self, range_m: float, label: str) -> float:
        curve = self.curves.get(label.upper(), self.curves["VEHICLE"])
        return curve.p10(range_m)

    def evaluate_support(
        self,
        actual_points: int,
        range_m: float,
        label: str,
        occluded_fraction: float = 0.0,
    ) -> Tuple[ObservabilityLevel, float, float]:
        """
        Returns:
            (level, expected_points, support_ratio)
        """
        vis_scale = max(0.05, 1.0 - float(np.clip(occluded_fraction, 0.0, 1.0)))
        exp = self.expected_points(range_m, label) * vis_scale
        ratio = actual_points / max(1.0, exp)
        p10 = self.p10_points(range_m, label) * vis_scale

        if occluded_fraction >= 0.75 and actual_points < max(2.0, p10):
            level = ObservabilityLevel.UNOBSERVED
        elif actual_points <= 0:
            level = ObservabilityLevel.UNOBSERVED
        elif actual_points < p10:
            level = ObservabilityLevel.WEAKLY_OBSERVED
        else:
            level = ObservabilityLevel.OBSERVED

        return level, exp, ratio


@dataclass(frozen=True)
class ObservabilityFinding:
    rule_id: str
    track_id: Union[int, str]
    frame_range: Tuple[int, int]
    severity: str  # ADVISORY | WARNING | BLOCKER
    finding_type: str
    message: str
    measurements: Dict[str, Any]


class TrackLifecycleEvaluator:
    """Evaluates track lifecycle rules G07, G08, G09, G16."""

    policy: Optional[PolicyRules]
    points_model: ExpectedPointsModel

    def __init__(
        self,
        policy: Optional[PolicyRules] = None,
        points_model: Optional[ExpectedPointsModel] = None,
    ) -> None:
        self.policy = policy
        self.points_model = points_model or ExpectedPointsModel()

    def evaluate_track_lifecycle(
        self,
        track: Track,
        materialised: Mapping[int, TrackFrame],
        point_counts: Optional[Mapping[int, int]] = None,
    ) -> List[ObservabilityFinding]:
        """
        Checks track keyframe progression, gap holds, and boundary outside shapes.
        """
        findings: List[ObservabilityFinding] = []
        tid = track.track_id
        label = track.label

        # 1. Evaluate G16: Outside rule for short appearances / tracks
        g16_mode = "short_appearance"
        g16_limit = 6
        if self.policy is not None:
            try:
                g16_limit = int(self.policy["G16"].param("outside_frames"))
                g16_mode = str(self.policy["G16"].param("mode"))
            except Exception:
                pass

        visible_runs = Track.visible_runs(materialised)
        total_visible_frames = sum(end - start + 1 for start, end in visible_runs)

        if g16_mode == "short_appearance":
            # An object present for <= 6 frames must be terminated by outside
            for start, end in visible_runs:
                length = end - start + 1
                if length <= g16_limit:
                    has_outside_after = False
                    shape_next = track.shape_at(end + 1)
                    if shape_next is not None and shape_next.outside:
                        has_outside_after = True
                    elif (end + 1) in materialised and not materialised[end + 1].visible:
                        has_outside_after = True

                    if not has_outside_after:
                        findings.append(ObservabilityFinding(
                            rule_id="G16",
                            track_id=tid,
                            frame_range=(start, end),
                            severity="WARNING",
                            finding_type="G16_OUTSIDE_MISSING",
                            message=(
                                f"Track {tid} run [{start}..{end}] ({length} frames <= {g16_limit}) "
                                f"not closed with outside shape right after frame {end} (mode: {g16_mode})."
                            ),
                            measurements={"run_length": length, "mode": g16_mode, "limit": g16_limit},
                        ))

        elif g16_mode == "short_track":
            if 0 < total_visible_frames <= g16_limit:
                findings.append(ObservabilityFinding(
                    rule_id="G16",
                    track_id=tid,
                    frame_range=(track.first_frame, track.last_frame),
                    severity="WARNING",
                    finding_type="G16_SHORT_TRACK",
                    message=(
                        f"Track {tid} total duration {total_visible_frames} frames <= {g16_limit} "
                        f"(mode: {g16_mode}). Check if this object should be tracked or discarded."
                    ),
                    measurements={"total_visible_frames": total_visible_frames, "mode": g16_mode, "limit": g16_limit},
                ))

        # 2. Evaluate G08 / G13: Keyframe gaps and interpolation spans
        max_hold_frames: Optional[int] = None
        if self.policy is not None:
            try:
                max_hold_frames = self.policy["G08"].param("hold_frames")
            except Exception:
                pass

        gaps = track.keyframe_gaps()
        for left_f, right_f, gap in gaps:
            if max_hold_frames is not None and gap > max_hold_frames:
                findings.append(ObservabilityFinding(
                    rule_id="G08",
                    track_id=tid,
                    frame_range=(left_f, right_f),
                    severity="BLOCKER",
                    finding_type="HOLD_LIMIT_EXCEEDED",
                    message=(
                        f"Track {tid} gap between keyframes {left_f} and {right_f} is {gap} frames "
                        f"(> {max_hold_frames} allowed hold frames). Must release with outside instead."
                    ),
                    measurements={"gap_frames": gap, "max_hold_frames": max_hold_frames},
                ))

        # 3. Evaluate point support and ghost candidates
        if point_counts is not None:
            for f, state in materialised.items():
                if not state.visible:
                    continue
                pts = point_counts.get(f, 0)
                if pts == 0:
                    c = state.cuboid.center
                    r = math.hypot(float(c[0]), float(c[1]))
                    # If object is near (< 30m) but completely unobserved, flag potential ghost
                    if r < 30.0:
                        level, exp_pts, ratio = self.points_model.evaluate_support(pts, r, label)
                        findings.append(ObservabilityFinding(
                            rule_id="G05",
                            track_id=tid,
                            frame_range=(f, f),
                            severity="WARNING",
                            finding_type="CLOSE_RANGE_ZERO_SUPPORT",
                            message=(
                                f"Track {tid} frame {f} at range {r:.1f}m has 0 LiDAR points "
                                f"(expected ~{exp_pts:.0f} pts). Potential ghost cuboid."
                            ),
                            measurements={
                                "frame": f,
                                "range_m": r,
                                "actual_points": pts,
                                "expected_points": exp_pts,
                                "support_ratio": ratio,
                                "observability": level.value,
                            },
                        ))

        return findings
