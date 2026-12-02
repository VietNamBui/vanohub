"""
range_image.py - Vectorized Spherical Range-Image Z-Buffer & Residual Foreground DROP Discovery.

Provides:
1. `SphericalRangeImage`: O(N) CPU spherical depth map `(elevation x azimuth)` via `np.minimum.at`.
2. `evaluate_box_visibility`: Exact physical ray occlusion vs ray-passthrough test for 9-DoF cuboids
   (distinguishes occluded valid objects from empty-air ghost boxes without neural inference).
3. `discover_unlabeled_foreground`: Range/BEV connected-components clustering (Bogoslavskyi & Stachniss,
   IROS 2016 spirit) + World-frame Hungarian multi-frame linking to catch missing 3D labels (`DROP`).
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple, Union

import numpy as np

from .cuboid9 import Cuboid9, _CORNER_SIGNS
from .rotation import transform_points
from .track import EgoPoses, Track, TrackFrame

_CORNER_SIGNS_F32 = _CORNER_SIGNS.astype(np.float32)


@dataclass(frozen=True, eq=False)
class BoxVisibility:
    """Physical ray-tracing visibility summary for a 3D cuboid against a LiDAR range image."""

    finite_rays: int
    blocked_rays: int
    on_box_rays: int
    passthrough_rays: int
    occluded_fraction: float
    passthrough_fraction: float
    lower_half_occluded: bool

    @property
    def is_heavily_occluded(self) -> bool:
        return self.finite_rays >= 3 and self.occluded_fraction >= 0.75

    @property
    def is_confirmed_passthrough(self) -> bool:
        return self.finite_rays >= 4 and self.passthrough_fraction >= 0.40 and self.occluded_fraction < 0.35


class SphericalRangeImage:
    """2D spherical depth Z-buffer `(n_elev, n_azim)` in the vehicle/LiDAR sensor frame."""

    depth: np.ndarray
    n_elev: int
    n_azim: int
    elev_min_rad: float
    elev_max_rad: float

    def __init__(
        self,
        depth: np.ndarray,
        elev_min_rad: float,
        elev_max_rad: float,
    ) -> None:
        self.depth = depth
        self.n_elev, self.n_azim = depth.shape
        self.elev_min_rad = float(elev_min_rad)
        self.elev_max_rad = float(elev_max_rad)

    @classmethod
    def from_points(
        cls,
        points: np.ndarray,
        n_elev: int = 64,
        n_azim: int = 900,
        elev_bounds_deg: Tuple[float, float] = (-25.0, 15.0),
        min_range_m: float = 0.5,
    ) -> "SphericalRangeImage":
        elev_min = math.radians(elev_bounds_deg[0])
        elev_max = math.radians(elev_bounds_deg[1])
        depth = np.full((n_elev, n_azim), np.inf, dtype=np.float32)

        pts = np.asarray(points, dtype=np.float32)
        if len(pts) == 0:
            return cls(depth=depth, elev_min_rad=elev_min, elev_max_rad=elev_max)

        xyz = pts[:, :3]
        x, y, z = xyz[:, 0], xyz[:, 1], xyz[:, 2]
        r2 = x * x + y * y
        r2 += z * z
        min_r2 = np.float32(min_range_m * min_range_m)
        if not bool(np.all(r2 >= min_r2)):
            valid = r2 >= min_r2
            if not np.any(valid):
                return cls(depth=depth, elev_min_rad=elev_min, elev_max_rad=elev_max)
            x = x[valid]
            y = y[valid]
            z = z[valid]
            r_v = np.sqrt(r2[valid])
        else:
            r_v = np.sqrt(r2)

        elev = np.arcsin(np.clip(z / r_v, np.float32(-1.0), np.float32(1.0)))
        elev_min_f32 = np.float32(elev_min)
        elev_max_f32 = np.float32(elev_max)
        in_elev = (elev >= elev_min_f32) & (elev <= elev_max_f32)
        if not bool(np.all(in_elev)):
            if not np.any(in_elev):
                return cls(depth=depth, elev_min_rad=elev_min, elev_max_rad=elev_max)
            x = x[in_elev]
            y = y[in_elev]
            elev = elev[in_elev]
            r_v = r_v[in_elev]

        azim = np.arctan2(y, x)  # (-pi, pi]

        # Row 0 = lowest elevation (near ground), Row n_elev-1 = highest elevation
        inv_elev = np.float32(n_elev / max(1e-6, elev_max - elev_min))
        r_idx = np.floor((elev - elev_min_f32) * inv_elev).astype(np.int32)
        np.clip(r_idx, 0, n_elev - 1, out=r_idx)

        inv_azim = np.float32(n_azim / (2.0 * math.pi))
        c_idx = np.floor((azim + np.float32(math.pi)) * inv_azim).astype(np.int32)
        np.clip(c_idx, 0, n_azim - 1, out=c_idx)

        np.minimum.at(depth, (r_idx, c_idx), r_v)
        return cls(depth=depth, elev_min_rad=elev_min, elev_max_rad=elev_max)


def evaluate_box_visibility(
    cuboid: Cuboid9,
    range_img: SphericalRangeImage,
    occlusion_margin_m: float = 0.30,
    passthrough_margin_m: float = 1.00,
) -> BoxVisibility:
    """Evaluates whether a cuboid's sensor rays are blocked by foreground or pass through empty air."""
    corners = cuboid.corners()
    r_corners = np.sqrt(corners[:, 0] * corners[:, 0] + corners[:, 1] * corners[:, 1] + corners[:, 2] * corners[:, 2])
    r_front = float(np.min(r_corners))
    r_back = float(np.max(r_corners))
    if r_front < 0.5:
        return BoxVisibility(0, 0, 0, 0, 0.0, 0.0, False)

    cx, cy, cz = (float(v) for v in cuboid.center)
    theta_center = math.atan2(cy, cx)
    theta_corners = np.arctan2(corners[:, 1], corners[:, 0])
    # Unwrap corner azimuths relative to center to safely straddle +/-pi seam
    d_theta = np.arctan2(np.sin(theta_corners - theta_center), np.cos(theta_corners - theta_center))
    theta_min = theta_center + float(np.min(d_theta))
    theta_max = theta_center + float(np.max(d_theta))

    phi_corners = np.arcsin(np.clip(corners[:, 2] / np.maximum(r_corners, 1e-4), -1.0, 1.0))
    phi_min = float(np.min(phi_corners))
    phi_max = float(np.max(phi_corners))

    n_elev, n_azim = range_img.n_elev, range_img.n_azim
    elev_span = max(1e-6, range_img.elev_max_rad - range_img.elev_min_rad)

    r0 = int(math.floor(((phi_min - range_img.elev_min_rad) / elev_span) * n_elev))
    r1 = int(math.ceil(((phi_max - range_img.elev_min_rad) / elev_span) * n_elev))
    r0 = max(0, min(n_elev - 1, r0))
    r1 = max(r0 + 1, min(n_elev, r1))

    c0_raw = int(math.floor(((theta_min + math.pi) / (2.0 * math.pi)) * n_azim))
    c1_raw = int(math.ceil(((theta_max + math.pi) / (2.0 * math.pi)) * n_azim))
    col_count = max(1, min(n_azim, c1_raw - c0_raw))
    if c0_raw >= 0 and (c0_raw + col_count) <= n_azim:
        patch = range_img.depth[r0:r1, c0_raw : c0_raw + col_count]
    else:
        col_indices = (np.arange(c0_raw, c0_raw + col_count, dtype=np.int32)) % n_azim
        patch = range_img.depth[r0:r1, col_indices]
    finite = np.isfinite(patch)
    n_finite = int(np.count_nonzero(finite))
    if n_finite == 0:
        return BoxVisibility(0, 0, 0, 0, 0.0, 0.0, False)

    r_occ = r_front - occlusion_margin_m
    blocked = patch < r_occ
    passthrough = finite & (patch > (r_back + passthrough_margin_m))
    on_box = (patch >= r_occ) & (patch <= (r_back + 0.50))

    n_blocked = int(np.count_nonzero(blocked))
    n_pass = int(np.count_nonzero(passthrough))
    n_on_box = int(np.count_nonzero(on_box))

    occ_frac = float(n_blocked) / float(n_finite)
    pass_frac = float(n_pass) / float(n_finite)

    half_rows = max(1, (r1 - r0) // 2)
    lower_finite = finite[:half_rows, :]
    n_low_fin = int(np.count_nonzero(lower_finite))
    if n_low_fin == 0:
        lower_occ = occ_frac >= 0.50
    else:
        low_blocked = int(np.count_nonzero(blocked[:half_rows, :]))
        lower_occ = (float(low_blocked) / float(n_low_fin)) >= 0.50

    return BoxVisibility(
        finite_rays=n_finite,
        blocked_rays=n_blocked,
        on_box_rays=n_on_box,
        passthrough_rays=n_pass,
        occluded_fraction=occ_frac,
        passthrough_fraction=pass_frac,
        lower_half_occluded=lower_occ,
    )


def evaluate_boxes_visibility_batch(
    cuboids: Sequence[Cuboid9],
    range_img: SphericalRangeImage,
    occlusion_margin_m: float = 0.30,
    passthrough_margin_m: float = 1.00,
) -> List[BoxVisibility]:
    """Batch-vectorized spherical visibility & ray-passthrough evaluation across all cuboids on a frame."""
    m = len(cuboids)
    if m == 0:
        return []

    centers_all = np.empty((m, 3), dtype=np.float32)
    dims_all = np.empty((m, 3), dtype=np.float32)
    rots_all = np.empty((m, 3, 3), dtype=np.float32)
    for i, cb in enumerate(cuboids):
        centers_all[i] = cb.center
        dims_all[i] = cb.dims
        rots_all[i] = cb.rotation

    local_c = _CORNER_SIGNS_F32[None, :, :] * (dims_all[:, None, :] * np.float32(0.5))
    corners_all = np.einsum("mkj,mij->mki", local_c, rots_all) + centers_all[:, None, :]
    centers_xy = centers_all[:, :2]

    r_corners = np.sqrt(
        corners_all[:, :, 0] * corners_all[:, :, 0]
        + corners_all[:, :, 1] * corners_all[:, :, 1]
        + corners_all[:, :, 2] * corners_all[:, :, 2]
    )
    r_fronts = np.min(r_corners, axis=1)
    r_backs = np.max(r_corners, axis=1)

    theta_centers = np.arctan2(centers_xy[:, 1], centers_xy[:, 0])[:, None]
    theta_corners = np.arctan2(corners_all[:, :, 1], corners_all[:, :, 0])
    diff_t = theta_corners - theta_centers
    d_theta = np.arctan2(np.sin(diff_t), np.cos(diff_t))
    theta_mins = theta_centers[:, 0] + np.min(d_theta, axis=1)
    theta_maxs = theta_centers[:, 0] + np.max(d_theta, axis=1)

    phi_corners = np.arcsin(np.clip(corners_all[:, :, 2] / np.maximum(r_corners, 1e-4), -1.0, 1.0))
    phi_mins = np.min(phi_corners, axis=1)
    phi_maxs = np.max(phi_corners, axis=1)

    n_elev, n_azim = range_img.n_elev, range_img.n_azim
    elev_min = range_img.elev_min_rad
    inv_elev = n_elev / max(1e-6, range_img.elev_max_rad - elev_min)
    inv_azim = n_azim / (2.0 * math.pi)
    depth = range_img.depth

    r0_arr = np.clip(np.floor((phi_mins - elev_min) * inv_elev).astype(np.int32), 0, n_elev - 1)
    r1_arr = np.clip(np.ceil((phi_maxs - elev_min) * inv_elev).astype(np.int32), 1, n_elev)
    c0_arr = np.floor((theta_mins + math.pi) * inv_azim).astype(np.int32)
    c1_arr = np.ceil((theta_maxs + math.pi) * inv_azim).astype(np.int32)

    out: List[BoxVisibility] = []
    for i in range(m):
        rf = float(r_fronts[i])
        if rf < 0.5:
            out.append(BoxVisibility(0, 0, 0, 0, 0.0, 0.0, False))
            continue
        rb = float(r_backs[i])
        r0 = int(r0_arr[i])
        r1 = max(r0 + 1, int(r1_arr[i]))
        c0 = int(c0_arr[i])
        col_count = max(1, min(n_azim, int(c1_arr[i]) - c0))
        if c0 >= 0 and (c0 + col_count) <= n_azim:
            patch = depth[r0:r1, c0 : c0 + col_count]
        else:
            col_indices = (np.arange(c0, c0 + col_count, dtype=np.int32)) % n_azim
            patch = depth[r0:r1, col_indices]

        finite = np.isfinite(patch)
        n_finite = int(np.count_nonzero(finite))
        if n_finite == 0:
            out.append(BoxVisibility(0, 0, 0, 0, 0.0, 0.0, False))
            continue

        r_occ = rf - occlusion_margin_m
        blocked = patch < r_occ
        n_blocked = int(np.count_nonzero(blocked))
        n_pass = int(np.count_nonzero(finite & (patch > (rb + passthrough_margin_m))))
        n_on_box = int(np.count_nonzero((patch >= r_occ) & (patch <= (rb + 0.50))))
        occ_frac = float(n_blocked) / float(n_finite)
        pass_frac = float(n_pass) / float(n_finite)

        half_rows = max(1, (r1 - r0) // 2)
        n_low_fin = int(np.count_nonzero(finite[:half_rows, :]))
        if n_low_fin == 0:
            lower_occ = occ_frac >= 0.50
        else:
            lower_occ = (float(np.count_nonzero(blocked[:half_rows, :])) / float(n_low_fin)) >= 0.50

        out.append(
            BoxVisibility(
                finite_rays=n_finite,
                blocked_rays=n_blocked,
                on_box_rays=n_on_box,
                passthrough_rays=n_pass,
                occluded_fraction=occ_frac,
                passthrough_fraction=pass_frac,
                lower_half_occluded=lower_occ,
            )
        )
    return out


@dataclass(frozen=True)
class ForegroundCluster:
    """Single-frame unlabeled 3D foreground cluster candidate."""

    frame: int
    centroid_sensor: np.ndarray   # (3,)
    centroid_world: np.ndarray    # (3,)
    dims_aabb: np.ndarray         # (3,) [dx, dy, dz]
    point_count: int


def _extract_frame_residual_clusters(
    frame: int,
    non_ground_points: np.ndarray,
    annotated_boxes: Sequence[Cuboid9],
    ego_pose: Optional[np.ndarray] = None,
    *,
    point_heights: Optional[np.ndarray] = None,
    max_range_m: float = 45.0,
    min_range_m: float = 1.5,
    box_dilation_m: float = 0.25,
    grid_cell_m: float = 0.50,
    min_cluster_points: int = 12,
) -> List[ForegroundCluster]:
    pts = np.asarray(non_ground_points)
    if len(pts) < min_cluster_points:
        return []
    xyz = pts[:, :3].astype(float, copy=False)
    h_arr: Optional[np.ndarray] = None
    if point_heights is not None and len(point_heights) == len(xyz):
        h_raw = np.asarray(point_heights, dtype=float)
        if np.any(np.isfinite(h_raw)):
            h_arr = h_raw
    r2_xy = xyz[:, 0] * xyz[:, 0] + xyz[:, 1] * xyz[:, 1]
    if h_arr is not None:
        in_roi = (
            (r2_xy >= min_range_m * min_range_m)
            & (r2_xy <= max_range_m * max_range_m)
            & np.isfinite(h_arr)
            & (h_arr >= 0.08)
            & (h_arr <= 4.2)
        )
    else:
        in_roi = (
            (r2_xy >= min_range_m * min_range_m)
            & (r2_xy <= max_range_m * max_range_m)
            & (xyz[:, 2] >= -2.5)
            & (xyz[:, 2] <= 3.8)
        )
    roi_idx = np.flatnonzero(in_roi)
    if len(roi_idx) < min_cluster_points:
        return []

    sub = xyz[roi_idx]
    sub_h = h_arr[roi_idx] if h_arr is not None else None
    if len(sub) > 1 and not bool(np.all(sub[1:, 0] >= sub[:-1, 0])):
        order_x = np.argsort(sub[:, 0], kind="quicksort")
        sub = sub[order_x]
        if sub_h is not None:
            sub_h = sub_h[order_x]
    sub_x = sub[:, 0]
    keep = np.ones(len(sub), dtype=bool)
    for box in annotated_boxes:
        cx, cy = float(box.center[0]), float(box.center[1])
        hd0 = float(box.dims[0]) * 0.5
        hd1 = float(box.dims[1]) * 0.5
        rad = math.hypot(hd0, hd1) + box_dilation_m + 0.1
        i0 = int(np.searchsorted(sub_x, cx - rad, side="left"))
        i1 = int(np.searchsorted(sub_x, cx + rad, side="right"))
        if i1 > i0:
            band_keep = keep[i0:i1] & (np.abs(sub[i0:i1, 1] - cy) <= rad)
            rel_cand = np.flatnonzero(band_keep)
            if len(rel_cand) > 0:
                abs_cand = i0 + rel_cand
                loc_b = (sub[abs_cand] - box.center) @ box.rotation
                hb0 = hd0 + box_dilation_m
                hb1 = hd1 + box_dilation_m
                hb2 = float(box.dims[2]) * 0.5 + box_dilation_m
                inside = (
                    (np.abs(loc_b[:, 0]) <= hb0)
                    & (np.abs(loc_b[:, 1]) <= hb1)
                    & (np.abs(loc_b[:, 2]) <= hb2)
                )
                keep[abs_cand[inside]] = False

    res = sub[keep]
    res_h = sub_h[keep] if sub_h is not None else None
    if len(res) < min_cluster_points:
        return []

    grid_half = int(math.ceil(max_range_m / grid_cell_m)) + 1
    grid_size = 2 * grid_half
    gx = np.floor(res[:, 0] / grid_cell_m).astype(np.int32) + grid_half
    gy = np.floor(res[:, 1] / grid_cell_m).astype(np.int32) + grid_half
    np.clip(gx, 0, grid_size - 1, out=gx)
    np.clip(gy, 0, grid_size - 1, out=gy)

    occ = np.zeros((grid_size, grid_size), dtype=bool)
    occ[gx, gy] = True
    try:
        from scipy.ndimage import label as ccl_label_2d
    except (ImportError, AttributeError, Exception):
        ccl_label_2d = None
    if ccl_label_2d is None:
        return []
    structure_8 = np.ones((3, 3), dtype=np.int32)
    ccl_res: Tuple[np.ndarray, int] = ccl_label_2d(occ, structure=structure_8)
    labeled_grid, n_comp = ccl_res
    if n_comp == 0:
        return []

    pt_labels = labeled_grid[gx, gy]
    counts = np.bincount(pt_labels, minlength=n_comp + 1)
    valid_cids = np.flatnonzero(counts >= min_cluster_points)
    valid_cids = valid_cids[valid_cids > 0]
    if len(valid_cids) == 0:
        return []

    # Compute per-component bounding boxes & centroids via vectorized reductions
    mins = np.full((n_comp + 1, 3), np.inf, dtype=float)
    maxs = np.full((n_comp + 1, 3), -np.inf, dtype=float)
    sums = np.zeros((n_comp + 1, 3), dtype=float)
    np.minimum.at(mins, pt_labels, res)
    np.maximum.at(maxs, pt_labels, res)
    np.add.at(sums, pt_labels, res)
    h_mins: Optional[np.ndarray] = None
    h_maxs: Optional[np.ndarray] = None
    h_sums: Optional[np.ndarray] = None
    if res_h is not None:
        h_mins = np.full(n_comp + 1, np.inf, dtype=float)
        h_maxs = np.full(n_comp + 1, -np.inf, dtype=float)
        h_sums = np.zeros(n_comp + 1, dtype=float)
        np.minimum.at(h_mins, pt_labels, res_h)
        np.maximum.at(h_maxs, pt_labels, res_h)
        np.add.at(h_sums, pt_labels, res_h)

    clusters: List[ForegroundCluster] = []
    for cid in valid_cids:
        cnt = int(counts[cid])
        dims = maxs[cid] - mins[cid].copy()
        max_xy = float(max(dims[0], dims[1]))
        min_xy = float(min(dims[0], dims[1]))
        if h_mins is not None and h_maxs is not None and h_sums is not None:
            dz = float(h_maxs[cid] - h_mins[cid])
            mean_h = float(h_sums[cid]) / float(cnt)
            # Reject sloped asphalt strips (dz < 0.30 m above local ground) and overhanging tree canopies (mean_h > 2.4 m)
            if dz < 0.30 or dz > 4.5 or mean_h > 2.4:
                continue
            dims = np.array([dims[0], dims[1], dz], dtype=float)
        else:
            dz = float(dims[2])
        # Filter physical traffic participant dimensions (reject walls > 16m, flat road patches < 0.25m)
        if max_xy > 16.0 or max_xy < 0.20 or min_xy > 4.5 or dz < 0.25 or dz > 4.5:
            continue
        c_sens = sums[cid] / float(cnt)
        if ego_pose is not None:
            c_world = transform_points(ego_pose, c_sens)
        else:
            c_world = c_sens.copy()
        clusters.append(
            ForegroundCluster(
                frame=frame,
                centroid_sensor=c_sens,
                centroid_world=c_world,
                dims_aabb=dims,
                point_count=cnt,
            )
        )
    return clusters


def discover_unlabeled_foreground(
    frames_non_ground_pts: Mapping[int, np.ndarray],
    tracks: Sequence[Track],
    ego: Optional[EgoPoses] = None,
    *,
    frames_point_heights: Optional[Mapping[int, np.ndarray]] = None,
    min_frames: int = 3,
    min_cluster_points: int = 12,
    max_range_m: float = 60.0,
    max_link_speed_mps: float = 28.0,
    pre_materialised: Optional[Mapping[Union[int, str], Mapping[int, TrackFrame]]] = None,
) -> List[Dict[str, Any]]:
    """Discovers persistent unlabeled 3D foreground objects (`DROP` candidates) across frames.

    Links residual non-ground clusters in World coordinates via Hungarian assignment and returns
    aggregated cluster tracklet descriptors for chains surviving ``>= min_frames`` frames.
    """
    sorted_frames = sorted(frames_non_ground_pts.keys())
    if len(sorted_frames) < min_frames:
        return []

    boxes_by_frame: Dict[int, List[Cuboid9]] = {f: [] for f in sorted_frames}
    for t in tracks:
        mat = (
            pre_materialised[t.track_id]
            if (pre_materialised is not None and t.track_id in pre_materialised)
            else t.materialise(frames=sorted_frames, ego=ego, use_ego=True)
        )
        for f, st in mat.items():
            if st.visible and f in boxes_by_frame:
                boxes_by_frame[f].append(st.cuboid)

    per_frame_clusters: Dict[int, List[ForegroundCluster]] = {}
    for f in sorted_frames:
        ef_f = ego.get(f) if ego is not None else None
        pose = ef_f.pose if ef_f is not None else None
        per_frame_clusters[f] = _extract_frame_residual_clusters(
            frame=f,
            non_ground_points=frames_non_ground_pts[f],
            annotated_boxes=boxes_by_frame[f],
            ego_pose=pose,
            point_heights=frames_point_heights.get(f) if frames_point_heights is not None else None,
            max_range_m=max_range_m,
            min_cluster_points=min_cluster_points,
        )

    # Link clusters into world-space tracklets across consecutive frames
    active_chains: List[List[ForegroundCluster]] = []
    finished_chains: List[List[ForegroundCluster]] = []

    for idx, f in enumerate(sorted_frames):
        curr = per_frame_clusters[f]
        if not active_chains:
            active_chains = [[c] for c in curr]
            continue
        if not curr:
            finished_chains.extend(active_chains)
            active_chains = []
            continue

        prev_f = sorted_frames[idx - 1]
        ef_curr = ego.get(f) if ego is not None else None
        ef_prev = ego.get(prev_f) if ego is not None else None
        if ef_curr is not None and ef_prev is not None:
            dt = max(0.02, abs(ef_curr.timestamp - ef_prev.timestamp))
        else:
            dt = max(0.1, abs(f - prev_f) * 0.1)
        gate_dist = max(2.2, max_link_speed_mps * dt)

        prev_pts = np.array([ch[-1].centroid_world[:2] for ch in active_chains], dtype=float)
        curr_pts = np.array([c.centroid_world[:2] for c in curr], dtype=float)
        cost = np.linalg.norm(prev_pts[:, None, :] - curr_pts[None, :, :], axis=2)

        from .stats import linear_sum_assignment
        row_ind, col_ind = linear_sum_assignment(cost)
        matched_prev: Set[int] = set()
        matched_curr: Set[int] = set()
        next_active: List[List[ForegroundCluster]] = []

        for r, c in zip(row_ind, col_ind):
            if cost[r, c] <= gate_dist and (f - active_chains[r][-1].frame) <= 2:
                chain = active_chains[r]
                chain.append(curr[c])
                next_active.append(chain)
                matched_prev.add(int(r))
                matched_curr.add(int(c))

        for r_i, ch in enumerate(active_chains):
            if r_i not in matched_prev:
                finished_chains.append(ch)
        for c_i, cl in enumerate(curr):
            if c_i not in matched_curr:
                next_active.append([cl])

        active_chains = next_active

    finished_chains.extend(active_chains)

    results: List[Dict[str, Any]] = []
    for chain_id, ch in enumerate(finished_chains, start=1):
        if len(ch) < min_frames:
            continue
        frames_span = (ch[0].frame, ch[-1].frame)
        mean_pts = float(np.mean([c.point_count for c in ch]))
        med_dims = np.median(np.array([c.dims_aabb for c in ch], dtype=float), axis=0)
        med_sensor = np.median(np.array([c.centroid_sensor for c in ch], dtype=float), axis=0)
        med_world = np.median(np.array([c.centroid_world for c in ch], dtype=float), axis=0)
        results.append(
            {
                "cluster_id": f"unlabeled_{chain_id}",
                "frame_start": frames_span[0],
                "frame_end": frames_span[1],
                "num_frames": len(ch),
                "frames": [c.frame for c in ch],
                "mean_points": round(mean_pts, 1),
                "median_dims_m": [round(float(v), 3) for v in med_dims],
                "centroid_sensor_m": [round(float(v), 3) for v in med_sensor],
                "centroid_world_m": [round(float(v), 3) for v in med_world],
                "frame_centroids_world": {
                    int(c.frame): [round(float(v), 3) for v in c.centroid_world]
                    for c in ch
                },
            }
        )
    return results
