# SPDX-License-Identifier: MIT
"""
Local ground estimate around a cuboid footprint ("oriented ring"), used instead of the engine's
per-zone ground plane for ground-contact checks.

Why: on clean Waymo ground truth the engine's zone plane put human-labelled boxes between -0.45 m
and +3.2 m from "ground" (p5..p95) even within 15 m, so no threshold on it is meaningful. The ring
estimate - a low percentile of LiDAR returns in a band 0.2-1.5 m outside the oriented footprint,
ignoring returns above the box top - kept clean boxes within about +/-0.25 m (p1..p99) at <15 m.

Limits (measured, not assumed): it produces an estimate for only ~half of boxes (needs enough ring
returns), and beyond ~15 m its *negative* tail is long (raised kerbs/sidewalks beside lower road),
so penetration is only judged where calibration says it is reliable.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

import numpy as np

RING_INNER_M = 0.2
RING_OUTER_M = 1.5
GROUND_PERCENTILE = 10.0
MIN_RING_POINTS = 25

RANGE_BANDS: tuple[tuple[float, float], ...] = ((0.0, 15.0), (15.0, 30.0), (30.0, 50.0), (50.0, 1e9))


def band_of(range_m: float) -> str:
    for lo, hi in RANGE_BANDS:
        if lo <= range_m < hi:
            return f"{int(lo)}-{int(hi) if hi < 1e8 else 'inf'}"
    return "unknown"


MAX_ROAD_SLOPE_TAN = math.tan(math.radians(12.0))


def _estimate_ring_ground_z(rx: np.ndarray, ry: np.ndarray, zs: np.ndarray) -> float:
    """Estimates local road elevation directly under box center ``(0, 0)``, compensating
    for longitudinal/lateral road grade when opposite sides of the footprint ring are observed."""
    if len(zs) < MIN_RING_POINTS:
        return float(np.percentile(zs, GROUND_PERCENTILE))

    # Bin ring returns into 8 azimuthal sectors; take low percentile per sector to reject
    # bumper bleed, wheels, and foliage before testing for planar road slope.
    angles = np.arctan2(ry, rx)
    bins = np.clip(((angles + math.pi) / (2.0 * math.pi) * 8.0).astype(int), 0, 7)
    sec_rx: list[float] = []
    sec_ry: list[float] = []
    sec_z: list[float] = []
    for b_idx in range(8):
        m = bins == b_idx
        if int(np.count_nonzero(m)) >= 3:
            sec_rx.append(float(np.median(rx[m])))
            sec_ry.append(float(np.median(ry[m])))
            sec_z.append(float(np.percentile(zs[m], 15.0)))

    slope_x = 0.0
    slope_y = 0.0
    if len(sec_z) >= 4:
        sx = np.asarray(sec_rx, dtype=float)
        sy = np.asarray(sec_ry, dtype=float)
        sz = np.asarray(sec_z, dtype=float)
        span_x = (float(np.min(sx)) < -0.5) and (float(np.max(sx)) > 0.5)
        span_y = (float(np.min(sy)) < -0.5) and (float(np.max(sy)) > 0.5)
        if span_x or span_y:
            cols: list[np.ndarray] = []
            if span_x:
                cols.append(sx)
            if span_y:
                cols.append(sy)
            cols.append(np.ones_like(sz))
            A = np.column_stack(cols)
            w = np.ones_like(sz)
            sol = np.zeros(A.shape[1], dtype=float)
            for _ in range(3):
                Aw = A * w[:, None]
                bw = sz * w
                sol, _, _, _ = np.linalg.lstsq(Aw, bw, rcond=None)
                res = np.abs(sz - (A @ sol))
                w = np.where(res <= 0.10, 1.0, 0.10 / np.maximum(res, 1e-4))
            idx_c = 0
            gx = float(sol[idx_c]) if span_x else 0.0
            if span_x:
                idx_c += 1
            gy = float(sol[idx_c]) if span_y else 0.0

            # Verify antisymmetry across center so a one-sided raised sidewalk/curb
            # does not masquerade as a continuous road slope.
            z_med = float(np.median(sz))
            if span_x:
                pos_x = sz[sx > 0.4] - z_med
                neg_x = sz[sx < -0.4] - z_med
                if len(pos_x) == 0 or len(neg_x) == 0 or (float(np.median(pos_x)) * float(np.median(neg_x)) > 0.0025):
                    gx = 0.0
            if span_y:
                pos_y = sz[sy > 0.4] - z_med
                neg_y = sz[sy < -0.4] - z_med
                if len(pos_y) == 0 or len(neg_y) == 0 or (float(np.median(pos_y)) * float(np.median(neg_y)) > 0.0025):
                    gy = 0.0

            g_norm = math.hypot(gx, gy)
            if g_norm > MAX_ROAD_SLOPE_TAN:
                scale = MAX_ROAD_SLOPE_TAN / g_norm
                gx *= scale
                gy *= scale
            slope_x, slope_y = gx, gy

    z_comp = zs - (slope_x * rx + slope_y * ry)
    return float(np.percentile(z_comp, GROUND_PERCENTILE))


def ring_ground_and_clearance(
    points: np.ndarray,
    center: Sequence[float],
    dims: Sequence[float],
    yaw: float,
) -> tuple[float, float] | None:
    """Returns ``(clearance_m, ground_z_at_center)`` or ``None`` when ring has too few returns."""
    if points is None or len(points) == 0:
        return None
    cx, cy, cz = float(center[0]), float(center[1]), float(center[2])
    dx, dy, dz = float(dims[0]), float(dims[1]), float(dims[2])
    reach = math.hypot(dx, dy) * 0.5 + RING_OUTER_M
    xs = points[:, 0]
    ys = points[:, 1]
    near = (np.abs(xs - cx) <= reach) & (np.abs(ys - cy) <= reach)
    if not np.any(near):
        return None
    p = points[near]
    rx = p[:, 0] - cx
    ry = p[:, 1] - cy
    c, s = math.cos(yaw), math.sin(yaw)
    lx = rx * c + ry * s
    ly = -rx * s + ry * c
    ox = np.maximum(np.abs(lx) - dx * 0.5, 0.0)
    oy = np.maximum(np.abs(ly) - dy * 0.5, 0.0)
    dist = np.hypot(ox, oy)
    band = (dist > RING_INNER_M) & (dist < RING_OUTER_M) & (p[:, 2] < cz + dz * 0.5)
    zs = p[band, 2]
    if len(zs) < MIN_RING_POINTS:
        return None
    ground = _estimate_ring_ground_z(rx[band], ry[band], zs)
    return ((cz - dz * 0.5) - ground, ground)


def ring_clearance(
    points: np.ndarray,
    center: Sequence[float],
    dims: Sequence[float],
    yaw: float,
) -> float | None:
    """Box bottom minus local ground (m); positive = floating, negative = penetrating.
    ``None`` when the ring holds too few returns to estimate the ground."""
    res = ring_ground_and_clearance(points, center, dims, yaw)
    return res[0] if res is not None else None


def track_ground_clearance(
    frames: dict[int, tuple[Sequence[float], Sequence[float], float]],
    clouds: dict[int, np.ndarray],
    *,
    min_frames: int = 2,
) -> dict[str, Any] | None:
    """Median ring clearance of a track over the frames that have a cloud and an estimate.
    ``frames``: {frame: (center, dims, yaw)} for visible frames. The median tolerates a few
    frames with a bad ring; a labelling error that persists across the track does not wash out."""
    vals: list[float] = []
    grounds: list[float] = []
    ranges: list[float] = []
    used: list[int] = []
    for f, (center, dims, yaw) in sorted(frames.items()):
        pts = clouds.get(f)
        if pts is None:
            continue
        res = ring_ground_and_clearance(pts, center, dims, yaw)
        if res is None:
            continue
        v, g_z = res
        vals.append(v)
        grounds.append(g_z)
        ranges.append(math.hypot(float(center[0]), float(center[1])))
        used.append(f)
    if len(vals) < min_frames:
        return None
    return {
        "clearance_m": float(np.median(vals)),
        "range_m": float(np.median(ranges)),
        "frames": used,
        "n_frames": len(used),
        "per_frame_clearance": {int(f): round(float(v), 4) for f, v in zip(used, vals)},
        "first_ground_z": round(float(grounds[0]), 4),
    }
