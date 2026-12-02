"""
continuity_checks.py - Pure-Python (no Django, no numpy) track-continuity and cuboid-prior checks.

Everything here works on plain CVAT shape dicts ``{"frame", "points", "outside"}`` so it can be
unit-tested without a CVAT install. ``defect_matrix`` turns the returned findings into violations.

Checks
------
* ``find_track_interruptions``  one track id that drops out for a few frames and comes back
  (outside keyframe at ``y``, visible again at ``y + n``).
* ``find_track_fragments``      one physical object split across two ids (track A stops at ``y``,
  a same-class track B starts at ``y + n`` where A would have been).
* ``find_keyframe_yaw_jumps``   heading delta between two *keyframes* that are a few frames apart.
  Per-frame checks cannot see this: CVAT interpolates the yaw evenly across the span, so a 60 deg
  turn between keyframes 5 frames apart is only 12 deg per frame.
* ``range_violation`` / ``volume`` / ``height_ratio`` helpers for extra vehicle size priors.

Frame semantics: an ``outside`` shape at frame ``o`` means the object is NOT present from ``o``
until the next non-outside shape at frame ``r``. The missing frames are ``o .. r-1`` (``n = r - o``).
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

# Class families that may legitimately be the same physical object under two labels.
_VEHICLE_FAMILY = frozenset({"vehicle", "car", "truck", "bus"})


def _family(label: str) -> str:
    key = str(label or "").strip().lower()
    return "vehicle" if key in _VEHICLE_FAMILY else key


def _normalize_angle(a: float) -> float:
    return (a + math.pi) % (2 * math.pi) - math.pi


def _f(s: Mapping[str, Any]) -> int:
    return int(s["frame"])


def _visible(s: Mapping[str, Any]) -> bool:
    return not bool(s.get("outside", False)) and len(s.get("points") or []) >= 9


@dataclass
class ContinuityFinding:
    kind: str  # "interruption" | "fragment" | "keyframe_yaw"
    track_id: int
    frames: tuple[int, int]
    message: str
    recommendation: str
    severity: str = "major"
    other_track_id: int | None = None
    pose: list[float] | None = None
    measurements: dict[str, Any] = field(default_factory=dict)

    @property
    def ref_id(self) -> str:
        if self.other_track_id is not None:
            return f"t{self.track_id}-t{self.other_track_id}"
        return f"t{self.track_id}-f{self.frames[0]}"

    @property
    def sub_key(self) -> str:
        return {
            "interruption": "track_gap",
            "fragment": "track_fragment",
            "keyframe_yaw": "keyframe_yaw_jump",
        }[self.kind]


def _center(pts: Sequence[float]) -> tuple[float, float, float]:
    return float(pts[0]), float(pts[1]), float(pts[2])


def _velocity_per_frame(
    vis: Sequence[Mapping[str, Any]], upto: int
) -> tuple[float, float, float]:
    """Centre velocity (units/frame) from the last two visible keyframes at or before ``upto``."""
    prev = [s for s in vis if _f(s) <= upto]
    if len(prev) < 2:
        return 0.0, 0.0, 0.0
    a, b = prev[-2], prev[-1]
    span = max(1, _f(b) - _f(a))
    ca, cb = _center(a["points"]), _center(b["points"])
    return tuple((cb[i] - ca[i]) / span for i in range(3))  # type: ignore[return-value]


def _dist(a: Sequence[float], b: Sequence[float]) -> float:
    return math.sqrt(sum((float(x) - float(y)) ** 2 for x, y in zip(a, b)))


def _visible_runs(shapes: Sequence[Mapping[str, Any]]) -> list[tuple[int, int]]:
    """``[(last_visible_shape_frame, first_outside_frame)]`` pairs, i.e. every place the track stops."""
    ordered = sorted(shapes, key=_f)
    out: list[tuple[int, int]] = []
    for prev, cur in zip(ordered, ordered[1:]):
        if _visible(prev) and bool(cur.get("outside", False)):
            out.append((_f(prev), _f(cur)))
    return out


def find_track_interruptions(
    track_id: int,
    label: str,
    shapes: Sequence[Mapping[str, Any]],
    *,
    max_gap_frames: int,
    link_distance_m: float,
) -> list[ContinuityFinding]:
    """Same id disappears for ``1..max_gap_frames`` frames and reappears.

    The reappearance is compared with where the object should be (constant relative velocity from
    the last two keyframes). Close -> almost certainly one uninterrupted object (major). Far ->
    could be a genuine occlusion/re-entry, reported as minor for a human to confirm.
    """
    ordered = sorted(shapes, key=_f)
    vis = [s for s in ordered if _visible(s)]
    findings: list[ContinuityFinding] = []
    for i, cur in enumerate(ordered):
        if not bool(cur.get("outside", False)) or i == 0 or not _visible(ordered[i - 1]):
            continue
        nxt = next((s for s in ordered[i + 1 :] if _visible(s)), None)
        if nxt is None:
            continue
        o, r = _f(cur), _f(nxt)
        # an outside shape followed directly by another outside shape before the reappearance is
        # one interruption; measure from the first outside frame.
        n = r - o
        if not 1 <= n <= max_gap_frames:
            continue
        last = ordered[i - 1]
        last_f = _f(last)
        vel = _velocity_per_frame(vis, last_f)
        steps = r - last_f
        pred = [c + v * steps for c, v in zip(_center(last["points"]), vel)]
        miss = _dist(pred, _center(nxt["points"]))
        allowed = link_distance_m
        consistent = miss <= allowed
        missing = f"{o}..{r - 1}" if n > 1 else f"{o}"
        findings.append(
            ContinuityFinding(
                kind="interruption",
                track_id=track_id,
                frames=(o, r),
                severity="major" if consistent else "minor",
                pose=[float(v) for v in nxt["points"][:9]],
                message=(
                    f"Track interrupted: {label or 'object'} is marked outside for {n} frame(s) "
                    f"(frame {missing}) and reappears at frame {r}, {miss:.2f}m from its "
                    f"predicted position (limit {allowed:.1f}m)"
                ),
                recommendation=(
                    f"Frames {o}-{r}: remove the outside keyframe at frame {o} so the track stays "
                    f"visible and interpolates through frames {o}..{r - 1}"
                    if consistent
                    else f"Frames {o}-{r}: confirm this is a real occlusion/re-entry; if it is the "
                    f"same object, keep the track visible through frames {o}..{r - 1}"
                ),
                measurements={
                    "gap_frames": n,
                    "predicted_miss_m": round(miss, 3),
                    "consistent": consistent,
                },
            )
        )
    return findings


def find_track_fragments(
    tracks: Sequence[Mapping[str, Any]],
    *,
    max_gap_frames: int,
    link_distance_m: float,
    max_dim_diff_ratio: float = 0.35,
) -> list[ContinuityFinding]:
    """Track A stops at ``y``; a same-family track B starts within ``max_gap_frames`` where A
    would have been -> probably one object split over two ids (G15: do not fix with CVAT Merge).

    ``tracks``: ``{"id", "label", "shapes"}``. Each A is paired with at most one B (the closest)
    and each B with at most one A.
    """
    ends: list[dict[str, Any]] = []
    starts: list[dict[str, Any]] = []
    for t in tracks:
        ordered = sorted(t.get("shapes") or [], key=_f)
        vis = [s for s in ordered if _visible(s)]
        if not vis:
            continue
        fam = _family(t.get("label", ""))
        for last_f, out_f in _visible_runs(ordered):
            last = next(s for s in ordered if _f(s) == last_f)
            ends.append(
                {
                    "id": t["id"],
                    "fam": fam,
                    "label": t.get("label", ""),
                    "stop": out_f,  # first frame the object is gone
                    "last": last,
                    "vel": _velocity_per_frame(vis, last_f),
                    "last_f": last_f,
                }
            )
        first = ordered[0]
        if _visible(first):
            starts.append({"id": t["id"], "fam": fam, "start": _f(first), "shape": first})

    cands: list[tuple[float, dict[str, Any], dict[str, Any]]] = []
    for a in ends:
        for b in starts:
            if a["id"] == b["id"] or a["fam"] != b["fam"]:
                continue
            n = b["start"] - a["stop"]
            if not 0 <= n <= max_gap_frames:
                continue
            steps = b["start"] - a["last_f"]
            pred = [c + v * steps for c, v in zip(_center(a["last"]["points"]), a["vel"])]
            miss = _dist(pred, _center(b["shape"]["points"]))
            if miss > link_distance_m:
                continue
            da, db = a["last"]["points"][6:9], b["shape"]["points"][6:9]
            if any(
                abs(float(x) - float(y)) / max(float(x), 1e-3) > max_dim_diff_ratio
                for x, y in zip(da, db)
            ):
                continue
            cands.append((miss, a, b))

    findings: list[ContinuityFinding] = []
    used_a: set[tuple[Any, int]] = set()
    used_b: set[Any] = set()
    for miss, a, b in sorted(cands, key=lambda c: c[0]):
        ka = (a["id"], a["stop"])
        if ka in used_a or b["id"] in used_b:
            continue
        used_a.add(ka)
        used_b.add(b["id"])
        n = b["start"] - a["stop"]
        findings.append(
            ContinuityFinding(
                kind="fragment",
                track_id=a["id"],
                other_track_id=b["id"],
                frames=(a["last_f"], b["start"]),
                pose=[float(v) for v in b["shape"]["points"][:9]],
                message=(
                    f"Fragmented track: track {a['id']} stops after frame {a['stop'] - 1} and "
                    f"track {b['id']} ({_family(a['label'])}) starts at frame {b['start']} "
                    f"({n} frame gap), {miss:.2f}m from where {a['id']} would be: likely one "
                    f"object split across two ids"
                ),
                recommendation=(
                    f"Frames {a['last_f']}-{b['start']}: continue track {a['id']} through frame "
                    f"{b['start']} using track {b['id']}'s keyframes, then remove track {b['id']} "
                    f"(do not use CVAT Merge, see G15)"
                ),
                measurements={"gap_frames": n, "predicted_miss_m": round(miss, 3)},
            )
        )
    return findings


def find_keyframe_yaw_jumps(
    track_id: int,
    shapes: Sequence[Mapping[str, Any]],
    *,
    max_yaw_deg: float,
    min_span: int = 2,
    max_span: int = 5,
) -> list[ContinuityFinding]:
    """Heading delta between consecutive visible keyframes ``min_span..max_span`` frames apart.

    Span 1 is already covered by the per-frame yaw check (interpolation adds nothing there), and
    keyframes further apart than ``max_span`` are expected to carry real turns.
    """
    ordered = sorted(shapes, key=_f)
    findings: list[ContinuityFinding] = []
    for a, b in zip(ordered, ordered[1:]):
        if not (_visible(a) and _visible(b)):
            continue
        span = _f(b) - _f(a)
        if not min_span <= span <= max_span:
            continue
        delta = math.degrees(abs(_normalize_angle(float(b["points"][5]) - float(a["points"][5]))))
        if delta <= max_yaw_deg:
            continue
        flip = delta >= 150.0
        findings.append(
            ContinuityFinding(
                kind="keyframe_yaw",
                track_id=track_id,
                frames=(_f(a), _f(b)),
                pose=[float(v) for v in b["points"][:9]],
                measurements={"yaw_delta_deg": round(delta, 2), "span_frames": span},
                message=(
                    f"Keyframe yaw jump: heading changes {delta:.1f}deg between keyframes "
                    f"{_f(a)} and {_f(b)} ({span} frames apart, limit {max_yaw_deg:.0f}deg)"
                    + (" - looks like a front/back flip" if flip else "")
                ),
                recommendation=(
                    f"Frames {_f(a)}-{_f(b)}: "
                    + (
                        "check the heading arrow (front/back flipped?) on one of the two keyframes"
                        if flip
                        else "add a keyframe in between or correct the yaw on the outlier keyframe"
                    )
                ),
            )
        )
    return findings


# ----------------------------------------------------------------------------- size priors
def cuboid_volume(dx: float, dy: float, dz: float) -> float:
    return abs(dx) * abs(dy) * abs(dz)


def height_over_width(dx: float, dy: float, dz: float) -> float | None:
    width = min(abs(dx), abs(dy))
    return abs(dz) / width if width > 0.05 else None


def range_violation(value: float | None, bounds: Sequence[float] | None) -> bool:
    """True when ``value`` is known and outside ``[bounds[0], bounds[1]]``."""
    if value is None or not bounds or len(bounds) < 2:
        return False
    return value < float(bounds[0]) or value > float(bounds[1])
