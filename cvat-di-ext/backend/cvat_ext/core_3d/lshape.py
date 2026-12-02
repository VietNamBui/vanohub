"""
lshape.py - Vectorized BEV L-Shape Fitting (Zhang et al., IEEE IV 2017) for Static 3D Cuboid QA/QC.

Reference:
    X. Zhang, W. Xu, C. Dong, and J. M. Dolan,
    "Efficient L-Shape Fitting for Vehicle Detection Using Laser Scanners",
    IEEE Intelligent Vehicles Symposium (IV), 2017.

Audits yaw alignment (`STATIC_YAW_MISALIGNMENT`) and 90-degree sideways boxes on stationary/parked
vehicles (`v = 0`) where velocity-based heading checks (`G12`) cannot fire.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Dict, Optional, Sequence, Tuple

import numpy as np

from .cuboid9 import Cuboid9


@dataclass(frozen=True)
class LShapeFit:
    """Result of 2D BEV orthogonal L-shape fitting."""

    yaw_rad: float
    length_m: float
    width_m: float
    center_xy: Tuple[float, float]
    closeness_score: float
    wall_inlier_ratio: float
    has_unambiguous_aspect: bool


def _wrap_pi(angle: float) -> float:
    return math.atan2(math.sin(angle), math.cos(angle))


def _wrap_half_pi(angle: float) -> float:
    """Wraps angle into ``(-pi/2, pi/2]`` (modulo pi, resolving 180-deg front/rear symmetry)."""
    a = _wrap_pi(angle)
    if a <= -math.pi * 0.5:
        a += math.pi
    elif a > math.pi * 0.5:
        a -= math.pi
    return a


def fit_bev_lshape_closeness(
    pts_xy: np.ndarray,
    sensor_xy: Sequence[float] = (0.0, 0.0),
    step_deg: float = 1.0,
    min_dist_m: float = 0.04,
    wall_band_m: float = 0.22,
) -> LShapeFit:
    """Fits an oriented 2D BEV rectangle to ``pts_xy`` maximizing Zhang et al. Closeness Criterion."""
    xy = np.asarray(pts_xy, dtype=float)[:, :2]
    n = len(xy)
    if n < 3:
        mu = np.mean(xy, axis=0) if n > 0 else np.zeros(2)
        return LShapeFit(0.0, 0.0, 0.0, (float(mu[0]), float(mu[1])), 0.0, 0.0, False)

    mu = np.mean(xy, axis=0)
    centered = xy - mu
    s_rel = np.array([float(sensor_xy[0]) - mu[0], float(sensor_xy[1]) - mu[1]], dtype=float)

    n_steps = max(18, int(round(90.0 / max(0.25, float(step_deg)))))
    thetas = np.linspace(0.0, math.pi * 0.5, n_steps, endpoint=False)
    cos_t = np.cos(thetas)  # (K,)
    sin_t = np.sin(thetas)  # (K,)

    # Project all points onto candidate axes: U along (cos, sin), V along (-sin, cos)
    U = centered[:, 0:1] * cos_t[None, :] + centered[:, 1:2] * sin_t[None, :]   # (N, K)
    V = -centered[:, 0:1] * sin_t[None, :] + centered[:, 1:2] * cos_t[None, :]  # (N, K)

    if n >= 30:
        i_lo = max(0, int(round((n - 1) * 0.02)))
        i_hi = min(n - 1, int(round((n - 1) * 0.98)))
        U_part = np.partition(U, (i_lo, i_hi), axis=0)
        V_part = np.partition(V, (i_lo, i_hi), axis=0)
        u_low = U_part[i_lo]
        u_high = U_part[i_hi]
        v_low = V_part[i_lo]
        v_high = V_part[i_hi]
    else:
        u_low = np.min(U, axis=0)
        u_high = np.max(U, axis=0)
        v_low = np.min(V, axis=0)
        v_high = np.max(V, axis=0)

    su = s_rel[0] * cos_t + s_rel[1] * sin_t       # (K,)
    sv = -s_rel[0] * sin_t + s_rel[1] * cos_t      # (K,)

    du = np.where(su[None, :] < 0.0, np.abs(U - u_low[None, :]), np.abs(u_high[None, :] - U))
    dv = np.where(sv[None, :] < 0.0, np.abs(V - v_low[None, :]), np.abs(v_high[None, :] - V))
    d_nearest = np.minimum(du, dv)

    scores = np.sum(1.0 / np.maximum(d_nearest, min_dist_m), axis=0)
    best_k = int(np.argmax(scores))

    theta_best = float(thetas[best_k])
    u_min_b, u_max_b = float(np.min(U[:, best_k])), float(np.max(U[:, best_k]))
    v_min_b, v_max_b = float(np.min(V[:, best_k])), float(np.max(V[:, best_k]))
    span_u = u_max_b - u_min_b
    span_v = v_max_b - v_min_b

    cu_local = 0.5 * (u_min_b + u_max_b)
    cv_local = 0.5 * (v_min_b + v_max_b)
    c_xy = (
        float(mu[0] + cu_local * math.cos(theta_best) - cv_local * math.sin(theta_best)),
        float(mu[1] + cu_local * math.sin(theta_best) + cv_local * math.cos(theta_best)),
    )

    inliers = float(np.mean(d_nearest[:, best_k] <= wall_band_m))

    # Canonicalize QĐ-010: longitudinal axis = longer observed dimension
    if span_u >= span_v:
        yaw_out = _wrap_pi(theta_best)
        length_m, width_m = span_u, span_v
    else:
        yaw_out = _wrap_pi(theta_best + math.pi * 0.5)
        length_m, width_m = span_v, span_u

    aspect_clear = (length_m >= 2.5 and width_m <= 2.5 and (length_m / max(0.2, width_m)) >= 1.35)

    return LShapeFit(
        yaw_rad=yaw_out,
        length_m=float(length_m),
        width_m=float(width_m),
        center_xy=c_xy,
        closeness_score=float(scores[best_k]),
        wall_inlier_ratio=inliers,
        has_unambiguous_aspect=bool(aspect_clear),
    )


def audit_static_lshape_yaw(
    cuboid: Cuboid9,
    non_ground_points: np.ndarray,
    *,
    sensor_origin: Sequence[float] = (0.0, 0.0, 0.0),
    min_points: int = 25,
    min_two_wall_cos: float = 0.22,
    misalignment_threshold_deg: float = 12.0,
) -> Optional[Dict[str, Any]]:
    """Audits BEV heading alignment on an individual vehicle cuboid when 2 orthogonal walls are visible.

    Returns ``None`` when fewer than 2 orthogonal walls face the sensor or point density is too low.
    Otherwise returns a dict describing any static yaw discrepancy (`STATIC_YAW_MISALIGNMENT`).
    """
    pts = np.asarray(non_ground_points, dtype=float)
    if len(pts) < min_points:
        return None

    cx, cy, cz = (float(v) for v in cuboid.center)
    dx, dy, _ = (float(v) for v in cuboid.dims)
    to_sensor = np.array(
        [float(sensor_origin[0]) - cx, float(sensor_origin[1]) - cy],
        dtype=float,
    )
    dist_xy = float(np.linalg.norm(to_sensor))
    if dist_xy < 1.5:
        return None
    ray_dir = to_sensor / dist_xy

    # Gather ground-stripped cluster in an isotropic BEV cylinder so a 90-deg sideways box
    # does not clip off the vehicle's longitudinal ends before L-shape fitting.
    dz = float(cuboid.dims[2])
    rad_iso = 0.5 * max(dx, dy) + 0.25
    dx_p = pts[:, 0] - cx
    dy_p = pts[:, 1] - cy
    near = (dx_p * dx_p + dy_p * dy_p <= rad_iso * rad_iso) & (np.abs(pts[:, 2] - cz) <= 0.5 * dz + 0.25)
    cluster = pts[near, :3]
    if len(cluster) < min_points:
        return None
    if int(np.count_nonzero(cuboid.contains(cluster, margin=0.10))) < 6:
        return None

    fit = fit_bev_lshape_closeness(cluster[:, :2], sensor_xy=sensor_origin[:2])
    if fit.wall_inlier_ratio < 0.55:
        return None

    # Verify both fitted orthogonal axes have clear viewing incidence from sensor
    u_long = np.array([math.cos(fit.yaw_rad), math.sin(fit.yaw_rad)], dtype=float)
    u_lat = np.array([-math.sin(fit.yaw_rad), math.cos(fit.yaw_rad)], dtype=float)
    if abs(float(np.dot(ray_dir, u_long))) < min_two_wall_cos or abs(float(np.dot(ray_dir, u_lat))) < min_two_wall_cos:
        return None

    box_yaw = float(cuboid.yaw)
    if fit.has_unambiguous_aspect:
        # Unambiguous longitudinal vs lateral axis -> modulo pi error in (-90 deg, +90 deg]
        delta_yaw = _wrap_half_pi(fit.yaw_rad - box_yaw)
    else:
        # Ambiguous aspect -> modulo pi/2 error in (-45 deg, +45 deg]
        delta_yaw = _wrap_half_pi(fit.yaw_rad - box_yaw)
        if delta_yaw <= -math.pi * 0.25:
            delta_yaw += math.pi * 0.5
        elif delta_yaw > math.pi * 0.25:
            delta_yaw -= math.pi * 0.5

    err_deg = abs(math.degrees(delta_yaw))
    if err_deg < misalignment_threshold_deg:
        return None

    return {
        "fitted_yaw_rad": fit.yaw_rad,
        "box_yaw_rad": box_yaw,
        "delta_yaw_rad": float(delta_yaw),
        "yaw_error_deg": round(err_deg, 2),
        "fitted_dims_xy": [round(fit.length_m, 3), round(fit.width_m, 3)],
        "wall_inlier_ratio": round(fit.wall_inlier_ratio, 3),
        "unambiguous_aspect": fit.has_unambiguous_aspect,
    }
