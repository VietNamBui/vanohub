# SPDX-License-Identifier: MIT
"""
Turns a Tier-1 autofix *proposal* into a concrete, previewable patch of CVAT keyframes.

A patch is data, not an action: nothing here (or on the server) writes to an annotation.
The UI previews it and, only when the reviewer confirms, applies it through the normal
client-side annotation API so CVAT's undo/redo history and track IDs stay intact.

Each ``set_points`` op carries ``before`` so the client can refuse a stale patch.
All rotation math uses ``core_3d`` (same Euler convention as cvat-core), never the UI.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

import numpy as np

from cvat_ext.core_3d.cuboid9 import Cuboid9
from cvat_ext.core_3d.rotation import rot_z

SUPPORTED_ACTIONS = frozenset(
    {
        "LOCK_MEDIAN_DIMS",
        "INVERT_HEADING_180",
        "SWAP_LENGTH_WIDTH_AND_TURN_90",
        "SNAP_TO_GROUND",
        "LEVEL_PITCH_ROLL",
        "ZERO_ROLL_PITCH",
        "CLOSE_WITH_OUTSIDE",
        "ALIGN_YAW_LSHAPE",
        "EXPAND_FACE_MARGIN",
    }
)
# Track-wide actions touch every visible keyframe; the rest only keyframes in the finding span.
_TRACK_WIDE = frozenset({"LOCK_MEDIAN_DIMS", "SWAP_LENGTH_WIDTH_AND_TURN_90"})
_FACE_AXES = {"+x": (0, 1.0), "-x": (0, -1.0), "+y": (1, 1.0), "-y": (1, -1.0), "+z": (2, 1.0), "-z": (2, -1.0)}


def _round9(vals: Sequence[float]) -> list[float]:
    return [round(float(v), 6) for v in vals]


def _visible_keyframes(row: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    return sorted(
        (
            s
            for s in (row.get("shapes") or [])
            if not s.get("outside") and len(s.get("points") or []) >= 9
        ),
        key=lambda s: int(s["frame"]),
    )


def build_patch(
    row: Mapping[str, Any],
    proposal: Mapping[str, Any] | None,
    frames: tuple[int, int],
) -> dict[str, Any] | None:
    """``None`` when there is no proposal. Otherwise ``{"action", "applicable", "ops", "notes"}``."""
    if not proposal:
        return None
    action = str(proposal.get("action") or "")
    patch: dict[str, Any] = {"action": action, "applicable": False, "ops": [], "notes": []}
    if action not in SUPPORTED_ACTIONS:
        patch["notes"].append(
            f"{action or 'proposal'} needs manual correction: no automatic patch is generated for it."
        )
        return patch

    f0, f1 = int(frames[0]), int(frames[1])
    visible = _visible_keyframes(row)

    if action == "CLOSE_WITH_OUTSIDE":
        shape_frames = {int(s["frame"]) for s in (row.get("shapes") or [])}
        target = f1 + 1
        if target in shape_frames:
            patch["notes"].append(f"Frame {target} already has a keyframe; nothing to add.")
            return patch
        last = [s for s in visible if int(s["frame"]) <= f1]
        if not last:
            patch["notes"].append("No visible keyframe before the run end to copy from.")
            return patch
        patch["ops"].append(
            {
                "op": "add_outside",
                "frame": target,
                "points": _round9(last[-1]["points"][:9]),
            }
        )
        patch["applicable"] = True
        return patch

    is_track_wide = action in _TRACK_WIDE or bool(proposal.get("track_wide"))
    targets = (
        visible if is_track_wide else [s for s in visible if f0 <= int(s["frame"]) <= f1]
    )
    if not targets:
        patch["notes"].append(
            f"The defect spans interpolated frames {f0}-{f1} with no keyframe inside it; "
            "fix it by adjusting the surrounding keyframes manually."
        )
        return patch

    for s in targets:
        s_frame = int(s["frame"])
        before = [float(v) for v in s["points"][:9]]
        try:
            box = Cuboid9.from_cvat(before)
        except ValueError:
            patch["notes"].append(f"Keyframe {s_frame} is malformed and was left untouched.")
            continue
        after_box = _apply(box, action, proposal, patch["notes"], frame=s_frame)
        if after_box is None:
            continue
        after = _round9(after_box.to_cvat())
        if np.allclose(after, _round9(before), atol=1e-6):
            continue
        patch["ops"].append(
            {
                "op": "set_points",
                "frame": s_frame,
                "before": _round9(before),
                "after": after,
            }
        )

    patch["applicable"] = bool(patch["ops"])
    if action == "SWAP_LENGTH_WIDTH_AND_TURN_90":
        sign_lbl = "-90°" if int(proposal.get("turn_sign") or 1) < 0 else "+90°"
        patch["notes"].append(
            f"Turns the box {sign_lbl} about its vertical axis; confirm forward heading visually."
        )
    elif action == "ALIGN_YAW_LSHAPE":
        patch["notes"].append(
            "Aligns BEV yaw to the orthogonal L-shape wall fit (modulo 180°); confirm front/rear direction."
        )
    return patch


def _resolve_frame_dz(proposal: Mapping[str, Any], frame: int | None) -> float | None:
    frame_offsets = proposal.get("frame_offsets_z")
    if isinstance(frame_offsets, Mapping) and frame is not None and len(frame_offsets) > 0:
        direct = frame_offsets.get(str(frame), frame_offsets.get(frame))
        if direct is not None and math.isfinite(float(direct)):
            return float(direct)
        parsed: list[tuple[int, float]] = []
        for k, v in frame_offsets.items():
            try:
                fv = float(v)
                if math.isfinite(fv):
                    parsed.append((int(k), fv))
            except (TypeError, ValueError):
                continue
        if parsed:
            nearest = min(parsed, key=lambda item: abs(item[0] - frame))
            return nearest[1]
    dz = proposal.get("offset_z")
    if dz is None or not math.isfinite(float(dz)):
        return None
    return float(dz)


def _apply(
    box: Cuboid9,
    action: str,
    proposal: Mapping[str, Any],
    notes: list[str],
    *,
    frame: int | None = None,
) -> Cuboid9 | None:
    c, r, d = box.center.copy(), box.rotation.copy(), box.dims.copy()
    if action == "LOCK_MEDIAN_DIMS":
        nd = proposal.get("new_dims")
        if not nd or len(nd) != 3 or not all(math.isfinite(float(v)) and float(v) > 0 for v in nd):
            notes.append("Proposal carries invalid dimensions; skipped.")
            return None
        return Cuboid9(c, r, [float(v) for v in nd])
    if action == "INVERT_HEADING_180":
        return Cuboid9(c, r @ rot_z(math.pi), d)
    if action == "SWAP_LENGTH_WIDTH_AND_TURN_90":
        turn_sign = -1.0 if int(proposal.get("turn_sign") or 1) < 0 else 1.0
        return Cuboid9(c, r @ rot_z(turn_sign * math.pi / 2.0), [d[1], d[0], d[2]])
    if action == "SNAP_TO_GROUND":
        dz = _resolve_frame_dz(proposal, frame)
        if dz is None:
            notes.append("Proposal carries no valid z offset; skipped.")
            return None
        c[2] += dz
        return Cuboid9(c, r, d)
    if action in ("LEVEL_PITCH_ROLL", "ZERO_ROLL_PITCH"):
        return Cuboid9(c, rot_z(box.yaw), d)
    if action == "ALIGN_YAW_LSHAPE":
        dyaw = proposal.get("delta_yaw_rad")
        if dyaw is None or not math.isfinite(float(dyaw)):
            notes.append("Proposal carries no valid delta_yaw_rad; skipped.")
            return None
        return Cuboid9(c, r @ rot_z(float(dyaw)), d)
    if action == "EXPAND_FACE_MARGIN":
        face = str(proposal.get("face") or "").strip().lower()
        delta_raw = proposal.get("delta_m")
        if face not in _FACE_AXES or delta_raw is None or not math.isfinite(float(delta_raw)):
            notes.append("Proposal carries invalid face or delta_m; skipped.")
            return None
        delta_m = float(delta_raw)
        axis_idx, face_sign = _FACE_AXES[face]
        new_dim = float(d[axis_idx]) + delta_m
        if new_dim <= 0.05:
            notes.append("Face adjustment would collapse dimension; skipped.")
            return None
        d[axis_idx] = new_dim
        c = c + r[:, axis_idx] * (face_sign * 0.5 * delta_m)
        return Cuboid9(c, r, d)
    return None
