"""
cuboid9.py - Canonical 9-DOF cuboid used by every 3D QA/QC extension.

The existing Tier-1 engine (``geometry_3d.py``) is yaw-only (7 DOF). CVAT stores
``[cx, cy, cz, rx, ry, rz, dx, dy, dz, ...]`` with three.js 'XYZ' Euler angles.
``Cuboid9`` keeps the full rotation as a matrix (quaternion on demand) so that:

* angular differences are geodesic, never raw Euler subtraction;
* roll/pitch survive a round trip instead of being silently dropped;
* conversion to the legacy ``(center, dims, yaw)`` API is explicit, via ``yaw``.

Frame of reference: a ``Cuboid9`` is just a pose + size; the frame it lives in
(sensor/vehicle or world) is the caller's responsibility. Use :meth:`transformed`
to move it between frames.

Axis convention: ``dx`` along the box local X (heading / length), ``dy`` along
local Y (width), ``dz`` along local Z (height). ``center`` is the geometric
centre of the box (not the bottom centre).
"""

from __future__ import annotations

import math
from typing import List, Sequence, Tuple, Union

import numpy as np

from .rotation import (
    euler_xyz_to_matrix,
    geodesic_distance,
    matrix_to_euler_xyz,
    matrix_to_quaternion,
    quaternion_to_matrix,
    rot_z,
    transform_points,
)

Vector3Like = Union[np.ndarray, Sequence[float]]
Matrix3x3Like = Union[np.ndarray, Sequence[Sequence[float]]]

_ORTHO_TOL = 1e-6
MAX_7DOF_ROLL_PITCH_RAD = 1e-4

# Local corner signs. Order matches ``geometry_3d.get_cuboid_corners``:
# indices 0-3 are the top face (+z), 4-7 the bottom face (-z).
_CORNER_SIGNS = np.array(
    [
        [1, 1, 1], [1, -1, 1], [-1, -1, 1], [-1, 1, 1],
        [1, 1, -1], [1, -1, -1], [-1, -1, -1], [-1, 1, -1],
    ],
    dtype=float,
)

# Pairs of corner indices forming the 12 box edges.
BOX_EDGES = (
    (0, 1), (1, 2), (2, 3), (3, 0),   # top
    (4, 5), (5, 6), (6, 7), (7, 4),   # bottom
    (0, 4), (1, 5), (2, 6), (3, 7),   # verticals
)


class Cuboid9:
    """Immutable-by-convention oriented 3D box with a full 3x3 rotation."""

    center: np.ndarray
    rotation: np.ndarray
    dims: np.ndarray
    __slots__ = ("center", "rotation", "dims")

    def __init__(self, center: Vector3Like, rotation: Matrix3x3Like, dims: Vector3Like) -> None:
        c = np.array(center, dtype=float).reshape(-1)
        r = np.array(rotation, dtype=float)
        d = np.array(dims, dtype=float).reshape(-1)
        if c.shape != (3,):
            raise ValueError(f"center must have 3 values, got {c.shape}")
        if d.shape != (3,):
            raise ValueError(f"dims must have 3 values, got {d.shape}")
        if r.shape != (3, 3):
            raise ValueError(f"rotation must be 3x3, got {r.shape}")
        if not (np.all(np.isfinite(c)) and np.all(np.isfinite(d)) and np.all(np.isfinite(r))):
            raise ValueError("cuboid contains non-finite values")
        if np.any(d <= 0):
            raise ValueError(f"dims must be strictly positive, got {d.tolist()}")
        if (
            np.max(np.abs(r.T @ r - np.eye(3))) > _ORTHO_TOL
            or abs(float(np.linalg.det(r)) - 1.0) > _ORTHO_TOL
        ):
            raise ValueError("rotation is not a proper rotation matrix (orthonormal, det=+1)")
        for arr in (c, r, d):
            arr.setflags(write=False)
        self.center = c
        self.rotation = r
        self.dims = d

    # ------------------------------------------------------------------ factories
    @classmethod
    def from_cvat(cls, points: Vector3Like) -> "Cuboid9":
        """Build from a CVAT cuboid points array ``[cx,cy,cz,rx,ry,rz,dx,dy,dz,...]``.

        Entries after index 8 (CVAT pads the array to 16) are ignored.
        """
        if len(points) < 9:
            raise ValueError(f"CVAT cuboid needs >= 9 values, got {len(points)}")
        p = [float(v) for v in points[:9]]
        return cls(p[0:3], euler_xyz_to_matrix(p[3], p[4], p[5]), p[6:9])

    @classmethod
    def from_yaw(cls, center: Vector3Like, dims: Vector3Like, yaw: float) -> "Cuboid9":
        """Yaw-only box (roll = pitch = 0), the Waymo / canonical 7-DoF autonomous driving form."""
        return cls(center, rot_z(float(yaw)), dims)

    @classmethod
    def from_7dof(cls, points: Vector3Like) -> "Cuboid9":
        """Build a yaw-only 7-DoF cuboid from ``[cx, cy, cz, dx, dy, dz, rz]``."""
        if len(points) != 7:
            raise ValueError(f"7-DoF cuboid needs exactly 7 values [cx,cy,cz,dx,dy,dz,rz], got {len(points)}")
        p = [float(v) for v in points]
        return cls.from_yaw(p[0:3], p[3:6], p[6])

    @classmethod
    def from_euler(cls, center: Vector3Like, euler_xyz: Vector3Like, dims: Vector3Like) -> "Cuboid9":
        return cls(center, euler_xyz_to_matrix(*[float(a) for a in euler_xyz]), dims)

    @classmethod
    def from_quaternion(cls, center: Vector3Like, quat_xyzw: Vector3Like, dims: Vector3Like) -> "Cuboid9":
        q = np.array(quat_xyzw, dtype=float)
        n = np.linalg.norm(q)
        if n == 0 or not np.isfinite(n):
            raise ValueError("quaternion must be non-zero and finite")
        return cls(center, quaternion_to_matrix(q / n), dims)

    # ------------------------------------------------------------------ conversions
    def to_cvat(self) -> List[float]:
        """The 9 CVAT values ``[cx,cy,cz,rx,ry,rz,dx,dy,dz]`` (Euler 'XYZ')."""
        rx, ry, rz = matrix_to_euler_xyz(self.rotation)
        return [*self.center.tolist(), rx, ry, rz, *self.dims.tolist()]

    def to_7dof(self) -> List[float]:
        """The 7 autonomous-driving parameters ``[cx, cy, cz, dx, dy, dz, rz]`` (yaw-only)."""
        return [*self.center.tolist(), *self.dims.tolist(), self.yaw]

    @property
    def quaternion(self) -> np.ndarray:
        """Unit quaternion ``(x, y, z, w)``, sign-canonicalised to ``w >= 0``."""
        q = matrix_to_quaternion(self.rotation)
        return -q if q[3] < 0 else q

    @property
    def euler_xyz(self) -> Tuple[float, float, float]:
        return matrix_to_euler_xyz(self.rotation)

    @property
    def yaw(self) -> float:
        """Heading of the box X axis projected on the XY plane, in ``(-pi, pi]``.

        Equals ``rz`` for yaw-only boxes. For tilted boxes this is the projected
        heading, which is what a heading-vs-velocity check wants.
        """
        return float(math.atan2(self.rotation[1, 0], self.rotation[0, 0]))

    @property
    def tilt_deg(self) -> float:
        """Angle between the box up axis and +Z, i.e. the combined roll/pitch magnitude."""
        return math.degrees(math.acos(float(np.clip(self.rotation[2, 2], -1.0, 1.0))))

    def is_yaw_only(self, tol_deg: float = 1e-4) -> bool:
        return self.tilt_deg <= tol_deg

    def has_zero_roll_pitch(self, tol_rad: float = MAX_7DOF_ROLL_PITCH_RAD) -> bool:
        """True iff CVAT Euler roll ``rx`` and pitch ``ry`` are within ``tol_rad`` of zero (7-DoF flat)."""
        rx, ry, _ = self.euler_xyz
        return abs(rx) <= tol_rad and abs(ry) <= tol_rad

    @property
    def volume(self) -> float:
        return float(np.prod(self.dims))

    @property
    def bottom_center(self) -> np.ndarray:
        """Centre of the bottom face (along the box's own -Z axis)."""
        return self.center - self.rotation[:, 2] * (self.dims[2] / 2.0)

    # ------------------------------------------------------------------ geometry
    def corners(self) -> np.ndarray:
        """``(8, 3)`` corners; 0-3 top face, 4-7 bottom face (see ``BOX_EDGES``)."""
        local = _CORNER_SIGNS * (self.dims / 2.0)
        return local @ self.rotation.T + self.center

    def contains(self, points: np.ndarray, margin: float = 0.0) -> np.ndarray:
        """Boolean mask of the points inside the box (full 3D rotation).

        ``points`` is ``(N, >=3)``. ``margin`` (metres) inflates the box on all sides.
        """
        pts = np.asarray(points, dtype=float)[:, :3]
        local = (pts - self.center) @ self.rotation  # == R^T (p - c) for each row
        half = self.dims / 2.0 + margin
        return np.all(np.abs(local) <= half, axis=1)

    def transformed(self, T: np.ndarray) -> "Cuboid9":
        """The same physical box expressed after a rigid transform ``T`` (4x4)."""
        T = np.asarray(T, dtype=float)
        return Cuboid9(
            transform_points(T, self.center),
            T[:3, :3] @ self.rotation,
            self.dims,
        )

    # ------------------------------------------------------------------ comparisons
    def angular_distance(self, other: "Cuboid9") -> float:
        """Geodesic rotation difference in radians, in ``[0, pi]``."""
        return geodesic_distance(self.rotation, other.rotation)

    def angular_distance_deg(self, other: "Cuboid9") -> float:
        return math.degrees(self.angular_distance(other))

    def center_distance(self, other: "Cuboid9", planar: bool = False) -> float:
        d = other.center - self.center
        return float(np.linalg.norm(d[:2] if planar else d))

    def allclose(self, other: "Cuboid9", atol_m: float = 1e-6, atol_rad: float = 1e-6) -> bool:
        return (
            bool(np.allclose(self.center, other.center, atol=atol_m, rtol=0))
            and bool(np.allclose(self.dims, other.dims, atol=atol_m, rtol=0))
            and self.angular_distance(other) <= atol_rad
        )

    # ------------------------------------------------------------------ derived variants
    def with_yaw_only(self) -> "Cuboid9":
        """Projects cuboid onto 7-DoF yaw-only pose (``rx = 0, ry = 0, rz = yaw``)."""
        return Cuboid9.from_yaw(self.center, self.dims, self.yaw)

    def with_yaw_flipped(self) -> "Cuboid9":
        """Same box turned 180 degrees about its own up axis (a heading inversion)."""
        return Cuboid9(self.center, self.rotation @ rot_z(math.pi), self.dims)

    def with_center(self, center: Vector3Like) -> "Cuboid9":
        return Cuboid9(center, self.rotation, self.dims)

    def with_dims(self, dims: Vector3Like) -> "Cuboid9":
        return Cuboid9(self.center, self.rotation, dims)

    def with_swapped_length_width(self) -> "Cuboid9":
        """Length/width axis swap expressed as dims swapped *and* box turned 90 degrees.

        The result occupies the same physical volume but has its X axis along the
        original width. (Swapping dims alone would change the physical volume.)
        """
        return Cuboid9(self.center, self.rotation @ rot_z(math.pi / 2.0), [self.dims[1], self.dims[0], self.dims[2]])

    def with_yaw_rotated(self, delta_yaw_rad: float) -> "Cuboid9":
        """Rotates heading about the box's own up axis by ``delta_yaw_rad`` while preserving road normal / SO(3)."""
        return Cuboid9(self.center, self.rotation @ rot_z(float(delta_yaw_rad)), self.dims)

    def with_face_expanded(self, face: str, delta_m: float) -> "Cuboid9":
        """Moves ``face`` (``+X``, ``-X``, ``+Y``, ``-Y``, ``+Z``, ``-Z``) outward by ``delta_m`` keeping opposite face fixed."""
        f_clean = str(face).strip().upper()
        if len(f_clean) != 2 or f_clean[0] not in ("+", "-") or f_clean[1] not in ("X", "Y", "Z"):
            raise ValueError(f"Invalid face specifier: {face!r}")
        axis = {"X": 0, "Y": 1, "Z": 2}[f_clean[1]]
        sign = 1.0 if f_clean[0] == "+" else -1.0
        d = float(delta_m)
        new_dims = self.dims.copy()
        new_dims[axis] = max(0.05, float(new_dims[axis]) + d)
        actual_d = float(new_dims[axis] - self.dims[axis])
        new_center = self.center + sign * (0.5 * actual_d) * self.rotation[:, axis]
        return Cuboid9(new_center, self.rotation, new_dims)

    def __repr__(self) -> str:
        c = ", ".join(f"{v:.3f}" for v in self.center)
        d = ", ".join(f"{v:.3f}" for v in self.dims)
        return f"Cuboid9(center=[{c}], yaw={math.degrees(self.yaw):.2f}deg, tilt={self.tilt_deg:.2f}deg, dims=[{d}])"
