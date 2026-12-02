"""
rotation.py - Rotation / rigid-transform helpers for the 9-DOF cuboid model.

Everything here is a direct NumPy port of the maths in
``cvat/cvat-core/src/annotations-objects/ego-pose.ts`` so that a box materialised
in Python is the same box the CVAT UI shows (cross-checked in
``tests/test_interpolation.py`` against fixtures generated from the TypeScript).

Conventions
-----------
* Euler angles: three.js ``'XYZ'`` order, i.e. ``R = Rx(rx) @ Ry(ry) @ Rz(rz)``.
  With ``rx = ry = 0`` this is a plain yaw rotation ``Rz(rz)``.
* Quaternions are ``(x, y, z, w)`` (same order as cvat-core / three.js).
* Rigid transforms are 4x4 row-major matrices, ``T = [[R, t], [0, 1]]``.
"""

from __future__ import annotations

import math
from typing import Sequence, Tuple, Union

import numpy as np

TWO_PI = 2.0 * math.pi


def wrap_angle(angle: float) -> float:
    """Wrap to ``[-pi, pi)``. Same result as the TS ``wrapAngle``."""
    return ((angle + math.pi) % TWO_PI) - math.pi


def euler_xyz_to_matrix(rx: float, ry: float, rz: float) -> np.ndarray:
    """3x3 rotation for three.js 'XYZ' Euler angles: ``Rx(rx) @ Ry(ry) @ Rz(rz)``."""
    a, b = math.cos(rx), math.sin(rx)
    c, d = math.cos(ry), math.sin(ry)
    e, f = math.cos(rz), math.sin(rz)
    ae, af, be, bf = a * e, a * f, b * e, b * f
    return np.array(
        [
            [c * e, -c * f, d],
            [af + be * d, ae - bf * d, -b * c],
            [bf - ae * d, be + af * d, a * c],
        ],
        dtype=float,
    )


def matrix_to_euler_xyz(m: np.ndarray) -> Tuple[float, float, float]:
    """Inverse of :func:`euler_xyz_to_matrix` (same decomposition as three.js)."""
    m = np.asarray(m, dtype=float)
    m13 = min(1.0, max(-1.0, float(m[0, 2])))
    ry = math.asin(m13)
    if abs(m13) < 0.9999999:
        return (math.atan2(-m[1, 2], m[2, 2]), ry, math.atan2(-m[0, 1], m[0, 0]))
    return (math.atan2(m[2, 1], m[1, 1]), ry, 0.0)


def matrix_to_quaternion(m: np.ndarray) -> np.ndarray:
    """Rotation matrix -> unit quaternion ``(x, y, z, w)`` (port of ``matrix3ToQuaternion``)."""
    m = np.asarray(m, dtype=float)
    m00, m01, m02 = m[0]
    m10, m11, m12 = m[1]
    m20, m21, m22 = m[2]
    trace = m00 + m11 + m22
    if trace > 0:
        s = math.sqrt(trace + 1.0) * 2.0
        q_vals = [(m21 - m12) / s, (m02 - m20) / s, (m10 - m01) / s, 0.25 * s]
    elif m00 > m11 and m00 > m22:
        s = math.sqrt(1.0 + m00 - m11 - m22) * 2.0
        q_vals = [0.25 * s, (m01 + m10) / s, (m02 + m20) / s, (m21 - m12) / s]
    elif m11 > m22:
        s = math.sqrt(1.0 + m11 - m00 - m22) * 2.0
        q_vals = [(m01 + m10) / s, 0.25 * s, (m12 + m21) / s, (m02 - m20) / s]
    else:
        s = math.sqrt(1.0 + m22 - m00 - m11) * 2.0
        q_vals = [(m02 + m20) / s, (m12 + m21) / s, 0.25 * s, (m10 - m01) / s]
    q = np.array(q_vals, dtype=float)
    return q / np.linalg.norm(q)


def quaternion_to_matrix(q: Union[np.ndarray, Sequence[float]]) -> np.ndarray:
    """Unit quaternion ``(x, y, z, w)`` -> 3x3 rotation matrix."""
    x, y, z, w = (float(v) for v in q)
    return np.array(
        [
            [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
            [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
            [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
        ],
        dtype=float,
    )


def slerp(qa: Union[np.ndarray, Sequence[float]], qb: Union[np.ndarray, Sequence[float]], t: float) -> np.ndarray:
    """Spherical interpolation along the shorter arc (port of the TS ``slerp``)."""
    a = np.asarray(qa, dtype=float)
    b = np.asarray(qb, dtype=float)
    dot = float(np.dot(a, b))
    if dot < 0:
        b = -b
        dot = -dot
    if dot > 0.9995:
        q = a + t * (b - a)
        return q / np.linalg.norm(q)
    theta = math.acos(min(1.0, dot))
    sin_theta = math.sin(theta)
    wa = math.sin((1 - t) * theta) / sin_theta
    wb = math.sin(t * theta) / sin_theta
    return wa * a + wb * b


def invert_rigid(T: np.ndarray) -> np.ndarray:
    """Inverse of a rigid transform: ``[R^T | -R^T t]``."""
    T = np.asarray(T, dtype=float)
    R, t = T[:3, :3], T[:3, 3]
    out = np.eye(4)
    out[:3, :3] = R.T
    out[:3, 3] = -R.T @ t
    return out


def transform_points(T: np.ndarray, points: Union[np.ndarray, Sequence[float], Sequence[Sequence[float]]]) -> np.ndarray:
    """Apply a 4x4 rigid transform to ``(N, 3)`` (or ``(3,)``) points."""
    T = np.asarray(T, dtype=float)
    pts = np.asarray(points, dtype=float)
    return pts @ T[:3, :3].T + T[:3, 3]


def rotation_angle(R: np.ndarray) -> float:
    """Rotation angle (radians, in ``[0, pi]``) of a 3x3 rotation matrix.

    ``atan2(sin, cos)`` form: stays accurate near 0 and near pi, unlike ``acos(trace)``.
    """
    R = np.asarray(R, dtype=float)
    s = 0.5 * np.array([R[2, 1] - R[1, 2], R[0, 2] - R[2, 0], R[1, 0] - R[0, 1]])
    c = 0.5 * (np.trace(R) - 1.0)
    return float(math.atan2(np.linalg.norm(s), c))


def geodesic_distance(Ra: np.ndarray, Rb: np.ndarray) -> float:
    """Geodesic angle (radians) between two rotations, via the relative rotation.

    Never subtract raw Euler angles: that breaks at the +-pi wrap and when
    roll/pitch/yaw interact. This is the metric every 9-DOF rotation check uses.
    """
    return rotation_angle(np.asarray(Ra, dtype=float).T @ np.asarray(Rb, dtype=float))


def geodesic_distances_batch(Ra: np.ndarray, Rb: np.ndarray) -> np.ndarray:
    """Vectorized SO(3) geodesic angles (radians, shape ``(N,)``) for ``(N, 3, 3)`` rotation pairs."""
    R_rel = np.einsum("nij,nik->njk", Ra, Rb)
    sx = R_rel[:, 2, 1] - R_rel[:, 1, 2]
    sy = R_rel[:, 0, 2] - R_rel[:, 2, 0]
    sz = R_rel[:, 1, 0] - R_rel[:, 0, 1]
    s_norm = 0.5 * np.sqrt(sx * sx + sy * sy + sz * sz)
    c_val = 0.5 * (R_rel[:, 0, 0] + R_rel[:, 1, 1] + R_rel[:, 2, 2] - 1.0)
    return np.arctan2(s_norm, c_val)


def rot_z(angle: float) -> np.ndarray:
    """3x3 rotation about +Z."""
    c, s = math.cos(angle), math.sin(angle)
    return np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]], dtype=float)
