"""
interpolation.py - Keyframe interpolation that mirrors CVAT's own behaviour.

Two paths, as in ``cvat-core/src/annotations-objects/cuboid-track.ts``:

1. **World-frame** (when ego poses + timestamps exist for the left keyframe, the
   right keyframe and the target frame): lift both boxes to the world frame,
   lerp the centre / slerp the rotation with a *time-based* alpha, then express
   the result in the target frame's sensor frame.
2. **Sensor-frame fallback** (any ego pose missing, or timestamps out of order):
   component-wise lerp of the 9 values, Euler angles along the shortest arc,
   index-based alpha.

The functions work on CVAT point arrays (``[cx,cy,cz,rx,ry,rz,dx,dy,dz,...]``)
so they can be diffed one-to-one against the TypeScript implementation.
"""

from __future__ import annotations

import math
from typing import List, Optional, Sequence

import numpy as np

from .rotation import (
    euler_xyz_to_matrix,
    invert_rigid,
    matrix_to_euler_xyz,
    matrix_to_quaternion,
    quaternion_to_matrix,
    slerp,
    transform_points,
)

_ALPHA_EPS = 1e-6


def time_alpha(t_left: float, t_right: float, t_target: float) -> Optional[float]:
    """Time-based interpolation factor, or ``None`` if the timestamps are not ordered.

    Port of ``getTimeAlpha``. ``None`` makes CVAT fall back to sensor-frame interpolation.
    """
    if not (t_right > t_left):
        return None
    alpha = (t_target - t_left) / (t_right - t_left)
    if alpha < -_ALPHA_EPS or alpha > 1 + _ALPHA_EPS:
        return None
    return min(1.0, max(0.0, alpha))


def _is_yaw_only(points: Sequence[float]) -> bool:
    return abs(points[3]) < 1e-9 and abs(points[4]) < 1e-9


def interpolate_cuboid_world(
    left: Sequence[float],
    right: Sequence[float],
    left_pose: np.ndarray,
    right_pose: np.ndarray,
    target_pose: np.ndarray,
    alpha: float,
) -> List[float]:
    """World-frame interpolation; result is in the sensor frame of the target frame.

    Port of ``interpolateCuboidInWorld``. ``*_pose`` are ``world_from_vehicle`` 4x4.
    Dimensions (and any extra entries) are interpolated linearly, as CVAT does.
    """
    left_pose = np.asarray(left_pose, dtype=float)
    right_pose = np.asarray(right_pose, dtype=float)
    target_pose = np.asarray(target_pose, dtype=float)

    rot_a = left_pose[:3, :3] @ euler_xyz_to_matrix(left[3], left[4], left[5])
    rot_b = right_pose[:3, :3] @ euler_xyz_to_matrix(right[3], right[4], right[5])
    cen_a = transform_points(left_pose, np.asarray(left[:3], dtype=float))
    cen_b = transform_points(right_pose, np.asarray(right[:3], dtype=float))

    center_world = cen_a + (cen_b - cen_a) * alpha
    rot_world = quaternion_to_matrix(
        slerp(matrix_to_quaternion(rot_a), matrix_to_quaternion(rot_b), alpha)
    )

    to_target = invert_rigid(target_pose)
    center = transform_points(to_target, center_world)
    rot_target = to_target[:3, :3] @ rot_world
    rx, ry, rz = matrix_to_euler_xyz(rot_target)

    result = [float(v) + (float(right[i]) - float(v)) * alpha for i, v in enumerate(left)]
    result[0:3] = center.tolist()
    result[3:6] = [rx, ry, rz]

    # Yaw-only boxes stay yaw-only, otherwise ego pitch/roll differences between
    # frames leak in as a small spurious tilt (same rule as the TS).
    if _is_yaw_only(left) and _is_yaw_only(right):
        result[3:6] = [0.0, 0.0, math.atan2(rot_target[1, 0], rot_target[0, 0])]
    return result


def find_angle_diff(right_angle: float, left_angle: float) -> float:
    """Signed shortest-arc difference in degrees (faithful port, incl. JS ``%`` semantics)."""
    diff = right_angle - left_angle
    diff = math.fmod(diff + 180.0, 360.0) - 180.0
    if abs(diff) >= 180.0:
        sign = 1.0 if diff > 0 else (-1.0 if diff < 0 else 0.0)
        diff = 360.0 - abs(diff) * sign * -1.0
    return diff


def interpolate_cuboid_sensor(left: Sequence[float], right: Sequence[float], offset: float) -> List[float]:
    """Sensor-frame fallback: lerp of all values, Euler angles along the shortest arc."""
    result = [float(v) + (float(right[i]) - float(v)) * offset for i, v in enumerate(left)]

    angles = [a + 2 * math.pi if a < 0 else a for a in (*left[3:6], *right[3:6])]
    degrees = [a * (180.0 / math.pi) for a in angles]
    for i in range(3):
        before, after = degrees[i], degrees[i + 3]
        angle = (before + find_angle_diff(after, before) * offset) * (math.pi / 180.0)
        if angle > math.pi:
            angle -= 2 * math.pi
        result[3 + i] = angle
    return result
