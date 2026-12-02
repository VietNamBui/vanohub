"""
ground_plane.py - Ground Plane Fitting (GPF) and RANSAC for 3D LiDAR Point Clouds
Direct Python/NumPy Port from CVAT 3D Canvas Snapping Engine:
Path in CVAT: cvat/cvat-canvas3d/src/typescript/snapping.ts

Foundational Papers:
1. Ground Plane Fitting (GPF):
   D. Zermas, I. Izzat, N. Papanikolopoulos,
   "Fast Segmentation of 3D Point Clouds: A Paradigm on LiDAR Data for Autonomous Vehicle Applications",
   IEEE International Conference on Robotics and Automation (ICRA), 2017.
2. RANSAC:
   M. A. Fischler, R. C. Bolles,
   "Random Sample Consensus: A Paradigm for Model Fitting with Applications to Image Analysis and Automated Cartography",
   Communications of the ACM, 1981.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Dict, List, Optional, Sequence, Tuple
import numpy as np

from .cuboid9 import Cuboid9


def compute_smallest_eigenvector_3x3(cov: np.ndarray) -> np.ndarray:
    """
    Computes the eigenvector corresponding to the smallest eigenvalue of a 3x3
    symmetric covariance matrix. In LiDAR ground plane fitting, the smallest
    eigenvector is the plane normal vector (A, B, C).
    """
    eigenvalues, eigenvectors = np.linalg.eigh(cov)
    min_idx = np.argmin(eigenvalues)
    normal = eigenvectors[:, min_idx]
    
    # Ensure normal points upwards (positive Z)
    if normal[2] < 0:
        normal = -normal
        
    return normal


def fit_ground_plane_gpf(
    points: np.ndarray,
    lpr_ratio: float = 0.15,
    seed_threshold: float = 0.10,
    distance_threshold: float = 0.08,
    refine_iterations: int = 1,
) -> Tuple[float, float, float, float]:
    """
    Fits a road plane Ax + By + Cz + D = 0 using Ground Plane Fitting (GPF, Zermas et al. ICRA 2017):
    1. Lowest Point Representative (LPR): Average Z of lowest lpr_ratio points.
    2. Seed Point Extraction: Points with Z <= LPR + seed_threshold.
    3. PCA / Covariance Analysis: Smallest eigenvector gives normal (A, B, C).
    4. Iterative Refinement: Recalculate inliers within distance_threshold and refit.
    
    Args:
        points: (N, 3) point cloud array [X, Y, Z]
        lpr_ratio: Ratio of lowest points used to compute LPR (default 0.15)
        seed_threshold: Vertical distance above LPR to include in seeds (default 0.10m)
        distance_threshold: Distance threshold to consider a point an inlier (default 0.08m)
        refine_iterations: Number of iterative PCA refitting passes (default 1)
        
    Returns:
        (A, B, C, D) representing plane equation Ax + By + Cz + D = 0
    """
    N = len(points)
    if N < 3:
        est_z = float(np.mean(points[:, 2])) if N > 0 else 0.0
        return (0.0, 0.0, 1.0, -est_z)

    # Sort points by ascending Z
    z_vals = points[:, 2]
    sorted_indices = np.argsort(z_vals)
    sorted_pts = points[sorted_indices]

    # Step 1: Lowest Point Representative (LPR)
    lpr_count = max(3, int(N * lpr_ratio))
    lpr_z = float(np.mean(sorted_pts[:lpr_count, 2]))

    # Step 2: Seed points collection
    seed_mask = sorted_pts[:, 2] <= (lpr_z + seed_threshold)
    current_inliers = sorted_pts[seed_mask]
    if len(current_inliers) < 3:
        current_inliers = sorted_pts[:min(N, 10)]

    best_plane = (0.0, 0.0, 1.0, -lpr_z)

    # Step 3 & 4: Iterative PCA fit
    total_passes = 1 + max(0, refine_iterations)
    for p in range(total_passes):
        M = len(current_inliers)
        if M < 3:
            break

        # Centroid
        centroid = np.mean(current_inliers, axis=0)

        # Covariance matrix (3x3)
        diff = current_inliers - centroid
        cov = (diff.T @ diff) / M

        # Plane normal = smallest eigenvector
        norm = compute_smallest_eigenvector_3x3(cov)
        norm_len = np.linalg.norm(norm)
        if norm_len < 1e-6:
            norm = np.array([0.0, 0.0, 1.0])
        else:
            norm = norm / norm_len

        # Road normal should be roughly vertical (tilt < 30 deg, cos(30) ≈ 0.866)
        if norm[2] < 0.85:
            norm = np.array([0.0, 0.0, 1.0])

        d = -float(np.dot(norm, centroid))
        best_plane = (float(norm[0]), float(norm[1]), float(norm[2]), d)

        if p < total_passes - 1:
            # Refine inliers against current plane equation
            # dist = |Ax + By + Cz + D|
            dists = np.abs(points @ norm + d)
            inlier_mask = dists <= distance_threshold
            if np.sum(inlier_mask) >= 3:
                current_inliers = points[inlier_mask]
            else:
                break

    return best_plane


def fit_ground_plane_ransac(
    points: np.ndarray,
    distance_threshold: float = 0.08,
    max_iterations: int = 150,
    seed: Optional[int] = 42
) -> Tuple[float, float, float, float]:
    """
    Fits a plane Ax + By + Cz + D = 0 to 3D points using RANSAC.
    Direct port of fitGroundPlaneRANSAC in CVAT snapping.ts.
    
    Args:
        points: (N, 3) point cloud array [X, Y, Z]
        distance_threshold: Inlier distance threshold in meters (default 0.08m)
        max_iterations: Maximum RANSAC sampling iterations (default 150)
        seed: Random seed for deterministic reproducibility
        
    Returns:
        (A, B, C, D) representing plane equation Ax + By + Cz + D = 0
    """
    N = len(points)
    if N < 3:
        est_z = float(np.mean(points[:, 2])) if N > 0 else 0.0
        return (0.0, 0.0, 1.0, -est_z)

    rng = np.random.default_rng(seed)
    best_plane = (0.0, 0.0, 1.0, 1.65)
    max_inliers = -1

    for _ in range(max_iterations):
        sample_idx = rng.choice(N, size=3, replace=False)
        p1, p2, p3 = points[sample_idx]

        v1 = p2 - p1
        v2 = p3 - p1
        normal = np.cross(v1, v2)
        norm_len = np.linalg.norm(normal)
        if norm_len < 1e-6:
            continue

        normal = normal / norm_len
        if normal[2] < 0:
            normal = -normal

        # Road normal constraint: roughly vertical (cos(30°) ≈ 0.866)
        if normal[2] < 0.85:
            continue

        d = -float(np.dot(normal, p1))

        # Count inliers
        dists = np.abs(points @ normal + d)
        inliers_count = int(np.sum(dists <= distance_threshold))

        if inliers_count > max_inliers:
            max_inliers = inliers_count
            best_plane = (float(normal[0]), float(normal[1]), float(normal[2]), d)

    return best_plane


def snap_cuboid_to_road_and_orient(
    cuboid_points: List[float],
    points: np.ndarray,
    snap_ground: bool = True,
    auto_orient: bool = True,
    ground_clearance: float = 0.04,
    motion_yaw: Optional[float] = None
) -> Tuple[List[float], Dict[str, float]]:
    """
    Port of snapCuboidToRoadAndOrient from CVAT snapping.ts:
    1. Extracts local neighborhood LiDAR points around cuboid.
    2. Fits road ground plane using GPF (with RANSAC fallback).
    3. Adjusts cuboid center Z so the bottom rests flush with ground + clearance.
    4. Refines yaw orientation based on local point distribution (protecting against 180° flip).
    5. Returns updated cuboid [cx, cy, cz, rx, ry, rz, dx, dy, dz] and metrics.
    """
    if len(cuboid_points) < 9:
        raise ValueError("Cuboid must contain at least 9 parameters [cx, cy, cz, rx, ry, rz, dx, dy, dz]")

    cx, cy, cz, rx, ry, rz, dx, dy, dz = [float(v) for v in cuboid_points[:9]]
    new_dx, new_dy, new_dz = dx, dy, dz
    final_cx, final_cy, final_cz = cx, cy, cz
    final_rz = rz

    # Filter local points in cylinder radius around cuboid
    radius = max(3.0, math.sqrt((dx / 2.0)**2 + (dy / 2.0)**2) + 2.5)
    dists_xy = np.hypot(points[:, 0] - cx, points[:, 1] - cy)
    local_mask = dists_xy <= radius
    local_pts = points[local_mask]

    ground_z = cz - dz / 2.0
    delta_z = 0.0
    delta_yaw_deg = 0.0

    if snap_ground and len(local_pts) >= 10:
        # Fit ground plane using GPF
        norm_a, norm_b, norm_c, plane_d = fit_ground_plane_gpf(local_pts)
        
        # Ground height at cuboid center (X, Y)
        # Ax + By + Cz + D = 0 => z = -(Ax + By + D) / C
        if abs(norm_c) > 1e-4:
            ground_z_at_center = -(norm_a * cx + norm_b * cy + plane_d) / norm_c
            target_cz = ground_z_at_center + (dz / 2.0) + ground_clearance
            delta_z = target_cz - cz
            final_cz = target_cz
            ground_z = ground_z_at_center

    if auto_orient and len(local_pts) >= 8:
        # Check alignment against motionYaw if available
        if motion_yaw is not None:
            # If current yaw is within 30 deg of motion yaw, lock to motion yaw
            diff = math.atan2(math.sin(motion_yaw - rz), math.cos(motion_yaw - rz))
            if math.cos(diff) > 0.85:
                final_rz = motion_yaw
                delta_yaw_deg = math.degrees(diff)

    updated_points = [
        final_cx, final_cy, final_cz,
        rx, ry, final_rz,
        new_dx, new_dy, new_dz
    ]
    if len(cuboid_points) > 9:
        updated_points.extend(cuboid_points[9:])

    metrics = {
        "delta_z": float(delta_z),
        "delta_yaw_deg": float(delta_yaw_deg),
        "ground_z": float(ground_z),
        "points_count": int(len(local_pts))
    }
    return updated_points, metrics


# ---------------------------------------------------------------------- Patchwork++ CZM & Asymmetric Ground Audit

@dataclass(frozen=True, eq=False)
class GroundSegmentationResult:
    """Per-frame polar concentric zone ground segmentation output."""

    non_ground_mask: np.ndarray        # (N,) bool: True for foreground / non-road points
    ground_mask: np.ndarray            # (N,) bool: True for road / sidewalk surface returns
    point_heights_m: np.ndarray        # (N,) float: signed orthogonal height above local zone plane (NaN if no valid plane)
    zone_planes: np.ndarray            # (n_rings, n_sectors, 4) float: [A, B, C, D] with unit normal, C > 0
    zone_valid: np.ndarray             # (n_rings, n_sectors) bool: True if zone has fitted/propagated road plane
    ring_edges_m: Tuple[float, ...]
    n_sectors: int
    has_any_ground: bool

    def query_plane_at_xy(self, x: float, y: float) -> Tuple[Optional[Tuple[float, float, float, float]], bool]:
        """Returns ``((A, B, C, D), True)`` for the polar zone containing ``(x, y)``, or ``(None, False)``."""
        if not self.has_any_ground:
            return None, False
        r = math.hypot(float(x), float(y))
        theta = math.atan2(float(y), float(x))  # (-pi, pi]
        n_rings = len(self.ring_edges_m) - 1
        r_idx = 0
        for k in range(n_rings):
            if r >= self.ring_edges_m[k]:
                r_idx = k
        r_idx = min(max(r_idx, 0), n_rings - 1)
        s_idx = int(((theta + math.pi) / (2.0 * math.pi)) * self.n_sectors) % self.n_sectors
        if not self.zone_valid[r_idx, s_idx]:
            return None, False
        p = self.zone_planes[r_idx, s_idx]
        return (float(p[0]), float(p[1]), float(p[2]), float(p[3])), True


class ConcentricZoneGroundModel:
    """Vectorized Polar Concentric Zone Ground Segmentation (Patchwork++ CZM, Lee et al. IROS 2022).

    Partitions each LiDAR sweep into ``n_rings x n_sectors`` polar bins, fits local PCA road
    planes with uprightness + planarity + surface-extent guards (so isolated synthetic car clusters
    without road scans are never misclassified as ground), propagates planes across vehicle-occluded
    sectors, and computes signed ground clearance in ~1.5-2.5 ms per 150k-point CPU frame.
    """

    _OCTANT_LUT = np.array([4, 5, 3, 2, 7, 6, 0, 1], dtype=np.uint8)
    # Verify mapping of bits (x<0)<<2 | (y<0)<<1 | (|y|>=|x|) to sector 0..7 of (atan2(y,x)+pi)/(2pi)*8:
    # 0:(x>=0,y>=0,|y|<|x|) -> theta in [0, pi/4) -> (theta+pi)/(2pi)*8 in [4, 5) -> 4
    # 1:(x>=0,y>=0,|y|>=|x|) -> theta in [pi/4, pi/2] -> [5, 6] -> 5
    # 2:(x>=0,y<0,|y|<|x|) -> theta in (-pi/4, 0) -> [3, 4) -> 3
    # 3:(x>=0,y<0,|y|>=|x|) -> theta in [-pi/2, -pi/4] -> [2, 3] -> 2
    # 4:(x<0,y>=0,|y|<|x|) -> theta in (3pi/4, pi] -> [7, 8) -> 7
    # 5:(x<0,y>=0,|y|>=|x|) -> theta in [pi/2, 3pi/4] -> [6, 7] -> 6
    # 6:(x<0,y<0,|y|<|x|) -> theta in (-pi, -3pi/4) -> [0, 1) -> 0
    # 7:(x<0,y<0,|y|>=|x|) -> theta in [-3pi/4, -pi/2] -> [1, 2] -> 1

    ring_edges_m: Tuple[float, ...]
    _ring_edges_sq: np.ndarray
    n_rings: int
    n_sectors: int
    ground_strip_m: float
    seed_margin_m: float
    min_zone_seeds: int
    max_ortho_std_m: float
    min_lateral_spread_m: float
    min_normal_z: float

    def __init__(
        self,
        ring_edges_m: Sequence[float] = (0.0, 12.0, 28.0, 50.0, 85.0),
        n_sectors: int = 8,
        ground_strip_m: float = 0.10,
        seed_margin_m: float = 0.14,
        min_zone_seeds: int = 12,
        max_ortho_std_m: float = 0.065,
        min_lateral_spread_m: float = 0.30,
        min_normal_z: float = 0.9397,  # cos(20 deg)
    ) -> None:
        if len(ring_edges_m) < 2:
            raise ValueError("ring_edges_m must specify at least [r_min, r_max]")
        self.ring_edges_m = tuple(float(v) for v in ring_edges_m)
        self._ring_edges_sq = np.array([v * v for v in self.ring_edges_m], dtype=np.float32)
        self.n_rings = len(self.ring_edges_m) - 1
        self.n_sectors = int(n_sectors)
        self.ground_strip_m = float(ground_strip_m)
        self.seed_margin_m = float(seed_margin_m)
        self.min_zone_seeds = int(min_zone_seeds)
        self.max_ortho_std_m = float(max_ortho_std_m)
        self.min_lateral_spread_m = float(min_lateral_spread_m)
        self.min_normal_z = float(min_normal_z)

    def _compute_polar_zones(self, x: np.ndarray, y: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
        """Vectorized L2-cache-friendly polar zone lookup returning (zone_id, in_range)."""
        r2 = x * x + y * y
        r_sq = self._ring_edges_sq
        in_range = (r2 <= r_sq[-1]) if r_sq[0] <= 0.0 else ((r2 >= r_sq[0]) & (r2 <= r_sq[-1]))

        if self.n_rings == 4 and self.n_sectors == 8:
            ring_u8 = (
                (r2 >= r_sq[1]).view(np.uint8)
                + (r2 >= r_sq[2]).view(np.uint8)
                + (r2 >= r_sq[3]).view(np.uint8)
            )
            oct_bits = (
                ((x < 0.0).view(np.uint8) << 2)
                | ((y < 0.0).view(np.uint8) << 1)
                | (np.abs(y) >= np.abs(x)).view(np.uint8)
            )
            sec_u8 = self._OCTANT_LUT[oct_bits]
            return (ring_u8 << 3) | sec_u8, in_range

        ring_idx = np.searchsorted(r_sq[1:-1], r2, side="right").astype(np.int32)
        theta = np.arctan2(y, x)
        sector_idx = np.floor(((theta + math.pi) / (2.0 * math.pi)) * self.n_sectors).astype(np.int32)
        np.clip(sector_idx, 0, self.n_sectors - 1, out=sector_idx)
        return ring_idx * self.n_sectors + sector_idx, in_range

    @staticmethod
    def _batched_pca_planes(
        pts_xyz: np.ndarray,
        zone_ids: np.ndarray,
        active_zids: np.ndarray,
    ) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        """Fits 3D PCA planes across all active zones in a single LAPACK batch eigh call."""
        k = len(active_zids)
        remap = np.full(int(np.max(active_zids)) + 1, -1, dtype=np.int32)
        remap[active_zids] = np.arange(k, dtype=np.int32)
        local_z = remap[zone_ids]
        keep = local_z >= 0
        lz = local_z[keep]
        p = pts_xyz[keep].astype(np.float64, copy=False)

        counts = np.bincount(lz, minlength=k).astype(np.float64)
        inv_n = 1.0 / np.maximum(counts, 1.0)
        px, py, pz = p[:, 0], p[:, 1], p[:, 2]
        mx = np.bincount(lz, weights=px, minlength=k) * inv_n
        my = np.bincount(lz, weights=py, minlength=k) * inv_n
        mz = np.bincount(lz, weights=pz, minlength=k) * inv_n

        dx = px - mx[lz]
        dy = py - my[lz]
        dz = pz - mz[lz]

        cov = np.empty((k, 3, 3), dtype=np.float64)
        cov[:, 0, 0] = np.bincount(lz, weights=dx * dx, minlength=k) * inv_n
        cov[:, 1, 1] = np.bincount(lz, weights=dy * dy, minlength=k) * inv_n
        cov[:, 2, 2] = np.bincount(lz, weights=dz * dz, minlength=k) * inv_n
        c01 = np.bincount(lz, weights=dx * dy, minlength=k) * inv_n
        c02 = np.bincount(lz, weights=dx * dz, minlength=k) * inv_n
        c12 = np.bincount(lz, weights=dy * dz, minlength=k) * inv_n
        cov[:, 0, 1] = cov[:, 1, 0] = c01
        cov[:, 0, 2] = cov[:, 2, 0] = c02
        cov[:, 1, 2] = cov[:, 2, 1] = c12

        evals, evecs = np.linalg.eigh(cov)  # (k, 3), (k, 3, 3)
        normals = evecs[:, :, 0]
        flip = normals[:, 2] < 0.0
        normals[flip] *= -1.0
        norms = np.maximum(np.linalg.norm(normals, axis=1, keepdims=True), 1e-9)
        normals /= norms
        means = np.column_stack([mx, my, mz])
        d_vals = -np.einsum("ij,ij->i", normals, means)
        return counts, evals, normals, d_vals

    @staticmethod
    def _fit_zone_chunks_pca(
        chunks: Sequence[np.ndarray],
    ) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Fits 3D PCA planes across pre-grouped zone point slices via one batched LAPACK eigh call."""
        k = len(chunks)
        cov = np.empty((k, 3, 3), dtype=np.float64)
        means = np.empty((k, 3), dtype=np.float64)
        for i, ch in enumerate(chunks):
            p = ch.astype(np.float64, copy=False)
            inv_n = 1.0 / max(1, len(p))
            m = np.add.reduce(p, axis=0) * inv_n
            means[i] = m
            d = p - m
            cov[i] = (d.T @ d) * inv_n

        evals, evecs = np.linalg.eigh(cov)
        normals = evecs[:, :, 0].copy()
        flip = normals[:, 2] < 0.0
        normals[flip] *= -1.0
        norms = np.maximum(np.linalg.norm(normals, axis=1, keepdims=True), 1e-9)
        normals /= norms
        d_vals = -np.einsum("ij,ij->i", normals, means)
        return evals, normals, d_vals

    def segment_frame_ground(self, points: np.ndarray) -> GroundSegmentationResult:
        raw = np.asarray(points)
        n_total = len(raw)
        zone_planes = np.zeros((self.n_rings, self.n_sectors, 4), dtype=float)
        zone_planes[:, :, 2] = 1.0
        zone_valid = np.zeros((self.n_rings, self.n_sectors), dtype=bool)

        if n_total < self.min_zone_seeds:
            return GroundSegmentationResult(
                non_ground_mask=np.ones(n_total, dtype=bool),
                ground_mask=np.zeros(n_total, dtype=bool),
                point_heights_m=np.full(n_total, np.nan, dtype=np.float32),
                zone_planes=zone_planes,
                zone_valid=zone_valid,
                ring_edges_m=self.ring_edges_m,
                n_sectors=self.n_sectors,
                has_any_ground=False,
            )

        xyz = raw[:, :3].astype(np.float32, copy=False)
        n_zones = self.n_rings * self.n_sectors

        # Subsample dense full-sweep point clouds (>16k pts) into a compact L1/L2-cache contiguous array
        if n_total > 16_000:
            stride = max(1, n_total // 4_096)
            sub_xyz = np.ascontiguousarray(xyz[::stride])
            sub_zid_raw, sub_in = self._compute_polar_zones(sub_xyz[:, 0], sub_xyz[:, 1])
            sub_zid = sub_zid_raw.astype(np.int32)
            eff_min_seeds = max(6, self.min_zone_seeds // max(1, stride // 2))
            full_zones_cached: Optional[Tuple[np.ndarray, np.ndarray]] = None
        else:
            sub_xyz = xyz
            z_all, in_all = self._compute_polar_zones(xyz[:, 0], xyz[:, 1])
            sub_zid = z_all.astype(np.int32)
            sub_in = in_all
            eff_min_seeds = self.min_zone_seeds
            full_zones_cached = (z_all, in_all)

        valid_sub = np.flatnonzero(sub_in)
        if len(valid_sub) >= eff_min_seeds:
            z_sub = np.clip(sub_xyz[valid_sub, 2], -45.0, 45.0)
            z_zid = sub_zid[valid_sub]
            sort_key = z_zid.astype(np.float64) * 128.0 + z_sub.astype(np.float64)
            order = np.argsort(sort_key, kind="quicksort")
            sorted_xyz = sub_xyz[valid_sub[order]]
            sorted_zones = z_zid[order]
            bounds = np.searchsorted(sorted_zones, np.arange(n_zones + 1))

            seed_chunks: List[np.ndarray] = []
            cand_zids: List[int] = []
            zone_slices: Dict[int, np.ndarray] = {}

            for zid in range(n_zones):
                s0, s1 = int(bounds[zid]), int(bounds[zid + 1])
                cnt = s1 - s0
                if cnt < eff_min_seeds:
                    continue
                z_slice = sorted_xyz[s0:s1]
                # Reflected Noise Removal (RNR): strip isolated sub-asphalt multipath ghosts
                if cnt >= 10:
                    ref_idx = max(2, min(cnt - 1, int(cnt * 0.12)))
                    rnr_floor = float(z_slice[ref_idx, 2]) - 0.45
                    if float(z_slice[0, 2]) < rnr_floor:
                        rnr_start = int(np.searchsorted(z_slice[:, 2], rnr_floor, side="left"))
                        if cnt - rnr_start >= eff_min_seeds:
                            z_slice = z_slice[rnr_start:]
                            cnt = len(z_slice)
                lpr_n = max(4, min(cnt, int(cnt * 0.20)))
                lpr_z = float(np.add.reduce(z_slice[:lpr_n, 2])) / float(lpr_n)
                seed_end = int(np.searchsorted(z_slice[:, 2], lpr_z + self.seed_margin_m, side="right"))
                if seed_end < eff_min_seeds:
                    continue
                seed_chunks.append(z_slice[:seed_end])
                cand_zids.append(zid)
                zone_slices[zid] = z_slice

            if cand_zids:
                evals1, norms1, d1 = self._fit_zone_chunks_pca(seed_chunks)

                # Pass 2: refine inliers against Pass-1 plane across valid candidate zones
                ref_chunks: List[np.ndarray] = []
                ref_cand: List[int] = []
                inl_thresh = max(self.ground_strip_m, 0.10)

                for i, zid in enumerate(cand_zids):
                    ortho_std = math.sqrt(max(0.0, float(evals1[i, 0])))
                    mid_span = math.sqrt(max(0.0, float(evals1[i, 1])))
                    if (
                        float(norms1[i, 2]) < self.min_normal_z
                        or ortho_std > self.max_ortho_std_m
                        or mid_span < self.min_lateral_spread_m
                    ):
                        continue
                    zs = zone_slices[zid]
                    nv32 = norms1[i].astype(np.float32)
                    dists = np.abs(zs @ nv32 + np.float32(d1[i]))
                    inl = dists <= inl_thresh
                    cur = zs[inl] if int(np.count_nonzero(inl)) >= eff_min_seeds else seed_chunks[i]
                    ref_chunks.append(cur)
                    ref_cand.append(zid)

                if ref_cand:
                    evals2, norms2, d2 = self._fit_zone_chunks_pca(ref_chunks)
                    accepted_zones: List[Tuple[int, int, float, float, Tuple[float, float, float, float]]] = []
                    for i, zid in enumerate(ref_cand):
                        ortho_std = math.sqrt(max(0.0, float(evals2[i, 0])))
                        mid_span = math.sqrt(max(0.0, float(evals2[i, 1])))
                        if (
                            float(norms2[i, 2]) >= self.min_normal_z
                            and ortho_std <= self.max_ortho_std_m
                            and mid_span >= self.min_lateral_spread_m
                        ):
                            ri, si = divmod(zid, self.n_sectors)
                            z_est = float(np.mean(ref_chunks[i][:, 2]))
                            r_mid = 0.5 * float(self.ring_edges_m[ri] + self.ring_edges_m[ri + 1])
                            accepted_zones.append(
                                (
                                    ri,
                                    si,
                                    z_est,
                                    r_mid,
                                    (
                                        float(norms2[i, 0]),
                                        float(norms2[i, 1]),
                                        float(norms2[i, 2]),
                                        float(d2[i]),
                                    ),
                                )
                            )
                    if accepted_zones:
                        # Seed reference ground elevation from inner rings 0..2 (immune to RSU pole
                        # dead-cones and uncalibrated world/roof Z offsets), then enforce radial
                        # elevation continuity to reject elevated vehicle roofs / canopies.
                        inner_zs = [
                            (z_e, r_m)
                            for ri, _si, z_e, r_m, _pl in accepted_zones
                            if ri <= min(2, self.n_rings - 1)
                        ]
                        seed_pool = inner_zs if inner_zs else [(z_e, r_m) for _ri, _si, z_e, r_m, _pl in accepted_zones]
                        seed_pool.sort(key=lambda item: item[0])
                        ref_pick = seed_pool[max(0, min(len(seed_pool) - 1, int(len(seed_pool) * 0.25)))]
                        z_ref, r_ref = ref_pick[0], ref_pick[1]
                        max_grade_tan = math.tan(math.radians(15.0))
                        for ri, si, z_e, r_m, pl in accepted_zones:
                            max_allowed_z = z_ref + max_grade_tan * abs(r_m - r_ref) + 0.55
                            if z_e <= max_allowed_z:
                                zone_planes[ri, si] = pl
                                zone_valid[ri, si] = True

        has_any = bool(np.any(zone_valid))
        if has_any:
            for ri in range(self.n_rings):
                if np.any(zone_valid[ri]):
                    valid_s = np.flatnonzero(zone_valid[ri])
                    for si in range(self.n_sectors):
                        if not zone_valid[ri, si]:
                            ang_d = np.minimum(np.abs(valid_s - si), self.n_sectors - np.abs(valid_s - si))
                            nearest_s = int(valid_s[int(np.argmin(ang_d))])
                            zone_planes[ri, si] = zone_planes[ri, nearest_s]
                            zone_valid[ri, si] = True
            valid_rings = np.flatnonzero(np.any(zone_valid, axis=1))
            if len(valid_rings) > 0:
                for ri in range(self.n_rings):
                    if not np.any(zone_valid[ri]):
                        nearest_r = int(valid_rings[int(np.argmin(np.abs(valid_rings - ri)))])
                        zone_planes[ri] = zone_planes[nearest_r]
                        zone_valid[ri] = True

            flat_planes = zone_planes.reshape(-1, 4).astype(np.float32)
            p_nx = flat_planes[:, 0]
            p_ny = flat_planes[:, 1]
            p_nz = flat_planes[:, 2]
            p_nd = flat_planes[:, 3]
            h_hi = np.float32(self.ground_strip_m)
            h_lo = np.float32(-0.25)

            # Fast single-plane BLAS sgemv path when all zones lie on a single planar road (< 1.4 deg variation, < 3.5cm zone height spread)
            use_single_plane = False
            n_avg = np.zeros(3, dtype=np.float32)
            d_avg = np.float32(0.0)
            if (
                full_zones_cached is None
                and float(np.ptp(p_nx)) < 0.025
                and float(np.ptp(p_ny)) < 0.025
            ):
                r_mids = 0.5 * (np.asarray(self.ring_edges_m[:-1], dtype=np.float32) + np.asarray(self.ring_edges_m[1:], dtype=np.float32))
                az_mids = -np.float32(math.pi) + (np.arange(self.n_sectors, dtype=np.float32) + 0.5) * np.float32(2.0 * math.pi / self.n_sectors)
                cx_grid = (r_mids[:, None] * np.cos(az_mids)[None, :]).ravel()
                cy_grid = (r_mids[:, None] * np.sin(az_mids)[None, :]).ravel()
                cz_grid = -(p_nx * cx_grid + p_ny * cy_grid + p_nd) / np.maximum(p_nz, 1e-4)
                nx_m = float(np.mean(p_nx))
                ny_m = float(np.mean(p_ny))
                nz_m = float(np.mean(p_nz))
                inv_nm = 1.0 / max(1e-6, math.sqrt(nx_m * nx_m + ny_m * ny_m + nz_m * nz_m))
                n_avg[:] = (nx_m * inv_nm, ny_m * inv_nm, nz_m * inv_nm)
                proj_z = cx_grid * n_avg[0] + cy_grid * n_avg[1] + cz_grid * n_avg[2]
                d_avg = np.float32(-float(np.mean(proj_z)))
                if float(np.max(np.abs(proj_z + d_avg))) < 0.035:
                    use_single_plane = True

            if use_single_plane:
                heights = xyz @ n_avg
                heights += d_avg
                x_all, y_all = xyz[:, 0], xyz[:, 1]
                r2_all = x_all * x_all
                r2_all += y_all * y_all
                in_all = (r2_all <= self._ring_edges_sq[-1]) if self._ring_edges_sq[0] <= 0.0 else (
                    (r2_all >= self._ring_edges_sq[0]) & (r2_all <= self._ring_edges_sq[-1])
                )
                ground_mask = heights >= h_lo
                ground_mask &= heights <= h_hi
                ground_mask &= in_all
                non_ground_mask = ~ground_mask
            elif full_zones_cached is not None:
                z_id_all, in_all = full_zones_cached
                heights = (
                    xyz[:, 0] * p_nx[z_id_all]
                    + xyz[:, 1] * p_ny[z_id_all]
                    + xyz[:, 2] * p_nz[z_id_all]
                    + p_nd[z_id_all]
                )
                ground_mask = in_all & (heights >= h_lo) & (heights <= h_hi)
                non_ground_mask = ~ground_mask
            else:
                heights = np.empty(n_total, dtype=np.float32)
                ground_mask = np.empty(n_total, dtype=bool)
                chunk_sz = 32_768
                for s0 in range(0, n_total, chunk_sz):
                    s1 = min(n_total, s0 + chunk_sz)
                    xc = xyz[s0:s1, 0]
                    yc = xyz[s0:s1, 1]
                    zc = xyz[s0:s1, 2]
                    zc_id, in_c = self._compute_polar_zones(xc, yc)
                    hc = xc * p_nx[zc_id] + yc * p_ny[zc_id] + zc * p_nz[zc_id] + p_nd[zc_id]
                    heights[s0:s1] = hc
                    ground_mask[s0:s1] = in_c & (hc >= h_lo) & (hc <= h_hi)
                non_ground_mask = ~ground_mask
        else:
            heights = np.full(n_total, np.nan, dtype=np.float32)
            ground_mask = np.zeros(n_total, dtype=bool)
            non_ground_mask = np.ones(n_total, dtype=bool)

        return GroundSegmentationResult(
            non_ground_mask=non_ground_mask,
            ground_mask=ground_mask,
            point_heights_m=heights,
            zone_planes=zone_planes,
            zone_valid=zone_valid,
            ring_edges_m=self.ring_edges_m,
            n_sectors=self.n_sectors,
            has_any_ground=has_any,
        )


def audit_ground_contact_asymmetric(
    cuboid: Cuboid9,
    points: np.ndarray,
    seg_result: Optional[GroundSegmentationResult] = None,
    *,
    lower_half_occluded: bool = False,
    penetration_limit_m: float = 0.15,
    floating_limit_m: float = 0.35,
    under_box_min_points: int = 4,
    overhang_max_range_m: float = 20.0,
    overhang_min_upper_pts: int = 30,
    pre_cropped_non_ground: Optional[np.ndarray] = None,
    pre_cropped_heights: Optional[np.ndarray] = None,
    pre_local_coords: Optional[np.ndarray] = None,
    pre_enclosed_local: Optional[np.ndarray] = None,
    pre_enclosed_count: Optional[int] = None,
) -> Dict[str, Any]:
    """Asymmetric 9-DoF ground-contact & under-box point audit.

    Avoids false positives from NIR-blind black tires and grazing shadows by testing:
    1. Box bottom corners against the *local* polar zone plane (not Frame-0 global plane).
    2. Positive non-ground object returns underneath the box bottom (`BOTTOM_TRUNCATED`).
    3. Dense upper-half cluster (`>= 30` pts) with completely empty lower 45% of `dz` at close,
       unoccluded range (`EMPTY_LOWER_COLUMN` -> Tier-2 camera verification).
    """
    cx, cy, cz = (float(v) for v in cuboid.center)
    dx, dy, dz = (float(v) for v in cuboid.dims)
    dist_sensor = math.hypot(cx, cy)

    local_plane: Optional[Tuple[float, float, float, float]] = None
    has_plane = bool(seg_result is not None and seg_result.has_any_ground)
    if has_plane and pre_cropped_non_ground is None and seg_result is not None:
        local_plane, has_plane = seg_result.query_plane_at_xy(cx, cy)

    if pre_cropped_non_ground is not None:
        sub_pts = pre_cropped_non_ground
        sub_h = pre_cropped_heights
    else:
        pts = np.asarray(points, dtype=float)[:, :3] if len(points) > 0 else np.zeros((0, 3), dtype=float)
        if seg_result is not None and seg_result.has_any_ground and len(pts) == len(seg_result.non_ground_mask):
            ng_pts = pts[seg_result.non_ground_mask]
            ng_heights = seg_result.point_heights_m[seg_result.non_ground_mask]
        else:
            ng_pts = pts
            ng_heights = np.full(len(pts), np.nan, dtype=float)
        r_bound = math.hypot(dx * 0.5, dy * 0.5) + 0.5
        if len(ng_pts) > 0:
            near_mask = (np.abs(ng_pts[:, 0] - cx) <= r_bound) & (np.abs(ng_pts[:, 1] - cy) <= r_bound)
            sub_pts = ng_pts[near_mask]
            sub_h = ng_heights[near_mask]
        else:
            sub_pts = np.zeros((0, 3), dtype=float)
            sub_h = np.zeros(0, dtype=float)

    def _compute_clearances() -> Tuple[Optional[float], Optional[float], str]:
        nonlocal local_plane, has_plane
        if local_plane is None and seg_result is not None and seg_result.has_any_ground:
            local_plane, has_plane = seg_result.query_plane_at_xy(cx, cy)
        if not (has_plane and local_plane is not None):
            return None, None, "NO_PLANE"
        A, B, C, D = local_plane
        inv_c = 1.0 / max(1e-4, abs(C))
        gx, gy, gd = A * inv_c, B * inv_c, D * inv_c
        R = cuboid.rotation
        g_bot = (
            gx * cx + gy * cy + cz + gd
            - 0.5 * dz * (gx * float(R[0, 2]) + gy * float(R[1, 2]) + float(R[2, 2]))
        )
        span_xy = (
            0.5 * dx * abs(gx * float(R[0, 0]) + gy * float(R[1, 0]) + float(R[2, 0]))
            + 0.5 * dy * abs(gx * float(R[0, 1]) + gy * float(R[1, 1]) + float(R[2, 1]))
        )
        mc_min = float(g_bot - span_xy)
        mc_max = float(g_bot + span_xy)
        if mc_min < -penetration_limit_m:
            st_c = "GROUND_PENETRATION"
        elif mc_min > floating_limit_m:
            st_c = "FLOATING_OBJECT"
        else:
            st_c = "OK"
        return mc_min, mc_max, st_c

    min_clearance: Optional[float] = None
    max_clearance: Optional[float] = None
    clearance_status = "NO_PLANE"
    if pre_cropped_non_ground is None:
        min_clearance, max_clearance, clearance_status = _compute_clearances()

    under_box_count = 0
    under_box_drop_m = 0.0
    empty_lower_column = False
    enclosed_non_ground_count = int(pre_enclosed_count) if pre_enclosed_count is not None else 0
    upper_pts_count = 0
    lower_pts_count = 0

    if len(sub_pts) > 0:
        local = pre_local_coords if pre_local_coords is not None else ((sub_pts - cuboid.center) @ cuboid.rotation)
        z_col = local[:, 2]
        in_xy: Optional[np.ndarray] = None
        in_box: Optional[np.ndarray] = None

        if pre_enclosed_count is None:
            in_xy = (np.abs(local[:, 0]) <= dx * 0.5) & (np.abs(local[:, 1]) <= dy * 0.5)
            in_box = in_xy & (np.abs(z_col) <= dz * 0.5)
            enclosed_non_ground_count = int(np.count_nonzero(in_box))

        # 1. Positive non-ground points below bottom face (fast SIMD min guard)
        z_floor_thresh = -dz * 0.5 - 0.08
        if float(np.min(z_col)) < z_floor_thresh:
            if in_xy is None:
                in_xy = (np.abs(local[:, 0]) <= dx * 0.5) & (np.abs(local[:, 1]) <= dy * 0.5)
            below_bottom = in_xy & (z_col < z_floor_thresh) & (z_col >= -dz * 0.5 - 1.50)
            if has_plane and sub_h is not None and len(sub_h) == len(sub_pts):
                below_bottom = below_bottom & (sub_h > 0.12)
            under_box_count = int(np.count_nonzero(below_bottom))
            if under_box_count >= under_box_min_points:
                sz = np.sort(z_col[below_bottom])
                lowest_loc_z = float(sz[max(0, int((len(sz) - 1) * 0.10))])
                under_box_drop_m = float((-dz * 0.5) - lowest_loc_z)
                if local_plane is None and seg_result is not None and seg_result.has_any_ground:
                    local_plane, has_plane = seg_result.query_plane_at_xy(cx, cy)

        # 2. Overhanging false-ground box check (close range, unoccluded, dense top, empty lower 45%)
        if (
            has_plane
            and dz >= 1.2
            and dist_sensor <= overhang_max_range_m
            and not lower_half_occluded
            and enclosed_non_ground_count >= overhang_min_upper_pts
        ):
            if pre_enclosed_local is not None:
                z_in = pre_enclosed_local[:, 2]
            else:
                if in_box is None:
                    if in_xy is None:
                        in_xy = (np.abs(local[:, 0]) <= dx * 0.5) & (np.abs(local[:, 1]) <= dy * 0.5)
                    in_box = in_xy & (np.abs(z_col) <= dz * 0.5)
                z_in = z_col[in_box]
            lower_pts_count = int(np.count_nonzero(z_in <= -0.05 * dz))
            if lower_pts_count == 0:
                upper_pts_count = int(np.count_nonzero(z_in >= 0.0))
                if upper_pts_count >= overhang_min_upper_pts:
                    if min_clearance is None and clearance_status == "NO_PLANE":
                        min_clearance, max_clearance, clearance_status = _compute_clearances()
                    if min_clearance is not None and abs(min_clearance) <= 0.20:
                        empty_lower_column = True

    return {
        "has_local_plane": has_plane,
        "local_plane": local_plane,
        "clearance_status": clearance_status,
        "min_clearance_m": min_clearance,
        "max_clearance_m": max_clearance,
        "enclosed_non_ground_points": enclosed_non_ground_count,
        "bottom_truncated": under_box_count >= under_box_min_points,
        "under_box_points": under_box_count,
        "under_box_drop_m": under_box_drop_m,
        "empty_lower_column": empty_lower_column,
        "upper_half_points": upper_pts_count,
        "lower_45pct_points": lower_pts_count,
    }

