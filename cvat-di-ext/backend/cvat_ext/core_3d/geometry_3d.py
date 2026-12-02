"""
geometry_3d.py - 3D Analytic Geometry Core for Autonomous Driving LiDAR QA/QC
Pure NumPy implementation:
- Point-in-Oriented-Bounding-Box (OBB) query
- Ground clearance and penetration against road plane
- Rotated 3D IoU (BEV polygon intersection * vertical overlap)
- Kinematics & Velocity-to-Heading alignment check (Yaw Inversion)
- Empty volume and box tightness ratio
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union
import numpy as np

from .cuboid9 import Cuboid9


def get_cuboid_corners(
    center: Union[List[float], np.ndarray],
    dims: Union[List[float], np.ndarray],
    yaw: float
) -> np.ndarray:
    """
    Computes the 8 corner vertices of an Oriented 3D Bounding Box in LiDAR coordinates.
    
    Args:
        center: [x, y, z] center of the box
        dims: [dx, dy, dz] length, width, height (QĐ-010: dx along length/heading)
        yaw: rotation angle in radians around Z axis
        
    Returns:
        (8, 3) array of 3D corner coordinates
    """
    dx, dy, dz = dims
    cx, cy, cz = center

    # 8 local corner coordinates
    x_corners = np.array([ dx,  dx, -dx, -dx,  dx,  dx, -dx, -dx]) / 2.0
    y_corners = np.array([ dy, -dy, -dy,  dy,  dy, -dy, -dy,  dy]) / 2.0
    z_corners = np.array([ dz,  dz,  dz,  dz, -dz, -dz, -dz, -dz]) / 2.0

    # 2D Rotation matrix around Z
    cos_y = math.cos(yaw)
    sin_y = math.sin(yaw)
    R = np.array([
        [cos_y, -sin_y, 0.0],
        [sin_y,  cos_y, 0.0],
        [  0.0,    0.0, 1.0]
    ])

    corners_local = np.vstack([x_corners, y_corners, z_corners]) # (3, 8)
    corners_world = (R @ corners_local).T + np.array([cx, cy, cz]) # (8, 3)

    return corners_world


def points_in_cuboid(
    points: np.ndarray,
    center: Union[List[float], np.ndarray],
    dims: Union[List[float], np.ndarray],
    yaw: float
) -> Tuple[np.ndarray, np.ndarray]:
    """
    Vectorized filter returning boolean mask and array of LiDAR points located inside an OBB.
    Uses inverse rotation into the local coordinate system:
        P_local = R_z(-yaw) * (P - Center)
    
    Args:
        points: (N, 3) or (N, 4) point cloud array
        center: [x, y, z]
        dims: [dx, dy, dz]
        yaw: angle in radians
        
    Returns:
        (mask, points_inside) where mask is boolean (N,) and points_inside is (K, 3)
    """
    pts_xyz = points[:, :3]
    cx, cy, cz = center
    dx, dy, dz = dims

    # Translation to box center
    trans_pts = pts_xyz - np.array([cx, cy, cz])

    # Rotate by -yaw around Z
    cos_y = math.cos(-yaw)
    sin_y = math.sin(-yaw)

    # Vectorized rotation:
    local_x = trans_pts[:, 0] * cos_y - trans_pts[:, 1] * sin_y
    local_y = trans_pts[:, 0] * sin_y + trans_pts[:, 1] * cos_y
    local_z = trans_pts[:, 2]

    mask = (
        (np.abs(local_x) <= dx / 2.0) &
        (np.abs(local_y) <= dy / 2.0) &
        (np.abs(local_z) <= dz / 2.0)
    )

    return mask, pts_xyz[mask]


def check_ground_penetration(
    center: Union[List[float], np.ndarray],
    dims: Union[List[float], np.ndarray],
    yaw: float,
    ground_plane: Tuple[float, float, float, float],
    threshold_penetration_m: float = 0.15,
    threshold_floating_m: float = 0.35
) -> Dict[str, Union[bool, float, str]]:
    """
    Checks if a 3D cuboid penetrates into the road surface or floats unrealistically.
    Plane: Ax + By + Cz + D = 0, normal (A, B, C) points upwards.
    Signed vertical distance: d_v = (A*x + B*y + C*z + D) / C.
    """
    A, B, C, D = ground_plane
    if abs(C) < 1e-4:
        C = 1.0

    corners = get_cuboid_corners(center, dims, yaw)
    bottom_corners = corners[4:8] # 4 bottom corners

    # Vertical distance from bottom corners to plane
    # If point is on plane: z_plane = -(A*x + B*y + D) / C
    # Clearance = z_actual - z_plane
    z_planes = -(A * bottom_corners[:, 0] + B * bottom_corners[:, 1] + D) / C
    clearances = bottom_corners[:, 2] - z_planes
    min_clearance = float(np.min(clearances))

    is_penetrating = min_clearance < -threshold_penetration_m
    is_floating = min_clearance > threshold_floating_m

    status = "OK"
    if is_penetrating:
        status = "GROUND_PENETRATION"
    elif is_floating:
        status = "FLOATING"

    return {
        "status": status,
        "is_penetrating": is_penetrating,
        "is_floating": is_floating,
        "min_clearance_m": min_clearance,
    }


def transform_box_to_world(
    box: Dict[str, Any],
    ego_pose: Union[np.ndarray, List[List[float]], Dict[str, Any]]
) -> Dict[str, Any]:
    """
    Transforms an Oriented 3D Bounding Box from sensor/ego frame into world coordinates.

    Args:
        box: Dict containing at least:
             'center': [x, y, z] in sensor/ego coordinates
             'dims': [dx, dy, dz]
             'yaw': float in radians
        ego_pose: 4x4 matrix [[R, t], [0, 1]] (np.ndarray or list of lists)
                  or Dict containing 'pose_transform_world' (Waymo/nuScenes convention).

    Returns:
        Copy of box with additional/updated fields:
        - 'center_world': [x, y, z] in world coordinates
        - 'yaw_world': float yaw in world coordinates (radians in [-pi, pi])
        - 'dims': [dx, dy, dz] (invariant under rigid transformation)
    """
    if isinstance(ego_pose, dict):
        mat = np.array(ego_pose.get("pose_transform_world", ego_pose.get("transform", np.eye(4))), dtype=float)
    else:
        mat = np.array(ego_pose, dtype=float)

    if mat.shape != (4, 4):
        raise ValueError(f"ego_pose transformation matrix must be (4, 4), got {mat.shape}")

    R = mat[:3, :3]
    t = mat[:3, 3]

    center_ego = np.array(box["center"], dtype=float)
    center_world = (R @ center_ego + t).tolist()

    yaw_ego = float(box["yaw"])
    heading_ego = np.array([math.cos(yaw_ego), math.sin(yaw_ego), 0.0])
    heading_world = R @ heading_ego
    yaw_world = float(math.atan2(heading_world[1], heading_world[0]))

    new_box = dict(box)
    new_box["center_world"] = center_world
    new_box["yaw_world"] = yaw_world
    return new_box


def check_temporal_heading(
    box1: Dict[str, Any],
    box2: Dict[str, Any],
    dt_seconds: float = 0.1,
    min_speed_mps: float = 1.0,
    use_world_coords: bool = True
) -> Dict[str, Union[bool, float, str]]:
    """
    Checks alignment between the vehicle's heading vector and motion velocity vector.
    Catches 180° Yaw Inversion (vehicle drawn driving backwards).

    Supports both ego-frame and world-coordinates (with ego-motion compensation).
    If 'center_world' and 'yaw_world' are present, or if 'ego_pose' is supplied,
    world coordinates are automatically used to prevent false positives on stationary objects.
    
    Args:
        box1: {'center': [x, y, z], 'yaw': float} at time t
        box2: {'center': [x, y, z], 'yaw': float} at time t + dt
    """
    b1 = dict(box1)
    b2 = dict(box2)
    if use_world_coords:
        if "center_world" not in b1 and "ego_pose" in b1 and b1["ego_pose"] is not None:
            b1 = transform_box_to_world(b1, b1["ego_pose"])
        if "center_world" not in b2 and "ego_pose" in b2 and b2["ego_pose"] is not None:
            b2 = transform_box_to_world(b2, b2["ego_pose"])

    if use_world_coords and ("center_world" in b1 or "center_world" in b2):
        c1 = b1.get("center_world")
        if c1 is None:
            c1 = b1.get("center", [0.0, 0.0])
        c2 = b2.get("center_world")
        if c2 is None:
            c2 = b2.get("center", [0.0, 0.0])
        p1 = np.array([float(c1[0]), float(c1[1])], dtype=np.float64)
        p2 = np.array([float(c2[0]), float(c2[1])], dtype=np.float64)
        yaw_val = b1.get("yaw_world") if b1.get("yaw_world") is not None else b1.get("yaw", 0.0)
        yaw = float(yaw_val if yaw_val is not None else 0.0)
        frame_type = "world"
    else:
        c1 = b1.get("center", [0.0, 0.0])
        c2 = b2.get("center", [0.0, 0.0])
        p1 = np.array([float(c1[0]), float(c1[1])], dtype=np.float64)
        p2 = np.array([float(c2[0]), float(c2[1])], dtype=np.float64)
        yaw_val = b1.get("yaw", 0.0)
        yaw = float(yaw_val if yaw_val is not None else 0.0)
        frame_type = "ego"

    disp = p2 - p1
    speed = float(np.linalg.norm(disp)) / max(dt_seconds, 1e-6)

    if speed < min_speed_mps:
        return {
            "is_inverted": False,
            "speed_mps": speed,
            "heading_dot_vel": 1.0,
            "status": "STATIONARY",
            "frame_type": frame_type
        }

    v_dir = disp / np.linalg.norm(disp)
    h_dir = np.array([math.cos(yaw), math.sin(yaw)])

    dot_product = float(np.dot(h_dir, v_dir))
    is_inverted = dot_product < -0.5 # Lệch > 120 độ

    return {
        "is_inverted": is_inverted,
        "speed_mps": speed,
        "heading_dot_vel": dot_product,
        "angle_diff_deg": math.degrees(math.acos(np.clip(dot_product, -1.0, 1.0))),
        "status": "YAW_INVERSION" if is_inverted else "OK",
        "frame_type": frame_type
    }


def check_track_world_consistency(
    track_frames: List[Dict[str, Any]],
    dt_default_seconds: float = 0.1,
    max_speed_mps: float = 40.0,
    max_dim_jitter_ratio: float = 0.08,
    max_angular_jerk_deg: float = 40.0,
    check_qd010_axis: bool = True
) -> Dict[str, Any]:
    """
    Performs comprehensive 3D Track QC in World Coordinates:
    1. Dimension (dx, dy, dz) Rigidity & Jitter against world coordinates
    2. QĐ-010 local axis convention (dx > dy for vehicles)
    3. Track ID Shift & Sudden Teleportation (excessive world velocity)
    4. Box Yaw alignment vs World Motion Vector (catches 180° yaw flips, exempts stationary cars)
    5. Angular Jerk (abrupt heading jumps across frames)

    Args:
        track_frames: List of box annotations belonging to the same track across frames.
        dt_default_seconds: Default frame time interval if timestamps are absent.
        max_speed_mps: Speed limit threshold (m/s). Speeds above this indicate ID shift/teleportation.
        max_dim_jitter_ratio: Max allowed relative variation in dx, dy, dz before flagging jitter.
        max_angular_jerk_deg: Max allowed heading jump between consecutive frames on same track.
        check_qd010_axis: Whether to verify dx > dy for vehicles.

    Returns:
        Dict summarizing track quality:
        - 'is_valid': bool (True if no blocker issues found)
        - 'defects': List[Dict] with details of each detected defect
        - 'summary': Dict with counts of each defect type
        - 'metrics': Dict of computed statistics (median_dims, max_speed_mps, max_angular_jerk_deg, etc.)
    """
    if not track_frames:
        return {
            "is_valid": True,
            "defects": [],
            "summary": {"total_defects": 0},
            "metrics": {},
        }

    # Transform all frames to world coordinates if ego_pose is available
    processed_frames: List[Dict[str, Any]] = []
    for item in track_frames:
        f = dict(item)
        if "center_world" not in f and "ego_pose" in f and f["ego_pose"] is not None:
            f = transform_box_to_world(f, f["ego_pose"])
        processed_frames.append(f)

    # Sort frames chronologically
    def _sort_key(f: Dict[str, Any]) -> float:
        if "timestamp" in f and f["timestamp"] is not None:
            return float(f["timestamp"])
        if "frame" in f and f["frame"] is not None:
            return float(f["frame"])
        return 0.0

    track_sorted = sorted(processed_frames, key=_sort_key)
    defects: List[Dict[str, Any]] = []
    tid = track_sorted[0].get("id") or track_sorted[0].get("track_id")

    # 1. Dimension (dx, dy, dz) Rigidity Check
    dims = np.array([f["dims"] for f in track_sorted], dtype=float)
    median_dims = np.median(dims, axis=0)
    dev = np.abs(dims - median_dims) / np.maximum(median_dims, 1e-4)
    max_dev_per_dim = np.max(dev, axis=0)
    overall_max_dev = float(np.max(max_dev_per_dim))

    if overall_max_dev > max_dim_jitter_ratio:
        defects.append({
            "type": "DIMENSION_JITTER",
            "severity": "WARNING" if overall_max_dev < 0.20 else "BLOCKER",
            "track_id": tid,
            "max_relative_deviation": overall_max_dev,
            "deviation_per_dim": {
                "dx": float(max_dev_per_dim[0]),
                "dy": float(max_dev_per_dim[1]),
                "dz": float(max_dev_per_dim[2]),
            },
            "median_dims": median_dims.tolist(),
            "message": (
                f"Track {tid} dimensions fluctuate by {overall_max_dev * 100:.1f}% across frames "
                f"(> {max_dim_jitter_ratio * 100:.1f}% threshold). Vehicles must maintain rigid dimensions."
            ),
        })

    # 2. QĐ-010 Local Axis Convention (dx > dy along forward vehicle axis)
    label = str(track_sorted[0].get("label", track_sorted[0].get("type", "VEHICLE"))).upper()
    is_vehicle = any(v in label for v in ("VEHICLE", "CAR", "TRUCK", "BUS"))
    if check_qd010_axis and is_vehicle:
        if median_dims[0] < median_dims[1] * 0.95:
            defects.append({
                "type": "QD010_AXIS_VIOLATION",
                "severity": "BLOCKER",
                "track_id": tid,
                "dims": median_dims.tolist(),
                "message": (
                    f"Track {tid} length dx={median_dims[0]:.2f}m < width dy={median_dims[1]:.2f}m. "
                    f"QĐ-010 requires X-Forward (dx > dy) along vehicle body."
                ),
            })

    # 3. Pairwise World Kinematics: ID Shift / Speed Jump, Yaw vs Velocity, Angular Jerk
    max_speed_observed = 0.0
    max_jerk_observed = 0.0

    for i in range(len(track_sorted) - 1):
        b1 = track_sorted[i]
        b2 = track_sorted[i + 1]

        # Compute dt
        t1 = b1.get("timestamp")
        t2 = b2.get("timestamp")
        if t1 is not None and t2 is not None:
            dt = abs(float(t2) - float(t1))
            if dt > 1000.0:  # Microseconds format
                dt /= 1e6
        elif "frame" in b1 and "frame" in b2:
            dt = abs(int(b2["frame"]) - int(b1["frame"])) * dt_default_seconds
        else:
            dt = dt_default_seconds
        dt = max(dt, 1e-4)

        # World coordinates (fallback to local if world not provided)
        c1 = b1.get("center_world") if b1.get("center_world") is not None else b1.get("center")
        c2 = b2.get("center_world") if b2.get("center_world") is not None else b2.get("center")
        p1 = np.array(c1, dtype=float)[:3]
        p2 = np.array(c2, dtype=float)[:3]
        disp_xy = p2[:2] - p1[:2]
        dist_xy = float(np.linalg.norm(disp_xy))
        speed_mps = dist_xy / dt
        max_speed_observed = max(max_speed_observed, speed_mps)

        f1_idx = b1.get("frame", i)
        f2_idx = b2.get("frame", i + 1)

        # A. ID Shift / Sudden Teleportation
        if speed_mps > max_speed_mps:
            defects.append({
                "type": "ID_SHIFT_TELEPORTATION",
                "severity": "BLOCKER",
                "track_id": tid,
                "frame_start": f1_idx,
                "frame_end": f2_idx,
                "speed_mps": speed_mps,
                "displacement_m": dist_xy,
                "dt_seconds": dt,
                "message": (
                    f"Track {tid} jumps {dist_xy:.2f}m at {speed_mps:.1f} m/s (> {max_speed_mps} m/s limit) "
                    f"between frames {f1_idx} and {f2_idx}. Indicates ID switch or broken track."
                ),
            })
            continue  # Teleported frame renders heading comparison invalid

        # B. World Yaw vs Velocity Vector (when vehicle is moving)
        yaw1_val = b1.get("yaw_world") if b1.get("yaw_world") is not None else b1.get("yaw", 0.0)
        yaw1 = float(yaw1_val if yaw1_val is not None else 0.0)
        if speed_mps >= 1.0 and is_vehicle:
            v_dir = disp_xy / dist_xy
            h_dir = np.array([math.cos(yaw1), math.sin(yaw1)])
            dot = float(np.dot(h_dir, v_dir))
            angle_diff = math.degrees(math.acos(np.clip(dot, -1.0, 1.0)))

            if dot < -0.5:  # > 120 degrees inverted
                defects.append({
                    "type": "YAW_INVERSION",
                    "severity": "BLOCKER",
                    "track_id": tid,
                    "frame": f1_idx,
                    "speed_mps": speed_mps,
                    "heading_dot_vel": dot,
                    "angle_diff_deg": angle_diff,
                    "message": (
                        f"Track {tid} at frame {f1_idx} has reversed heading (dot={dot:.2f}, "
                        f"angle={angle_diff:.1f}°). Vehicle drawn driving backwards in world coordinates."
                    ),
                })
            elif dot < 0.707:  # > 45 degrees misaligned
                defects.append({
                    "type": "YAW_MISALIGNMENT",
                    "severity": "WARNING",
                    "track_id": tid,
                    "frame": f1_idx,
                    "speed_mps": speed_mps,
                    "heading_dot_vel": dot,
                    "angle_diff_deg": angle_diff,
                    "message": (
                        f"Track {tid} at frame {f1_idx} yaw misaligned with world velocity by "
                        f"{angle_diff:.1f}° (> 45° allowed)."
                    ),
                })

        # C. Angular Jerk (sudden heading flip between frames)
        yaw2_val = b2.get("yaw_world") if b2.get("yaw_world") is not None else b2.get("yaw", 0.0)
        yaw2 = float(yaw2_val if yaw2_val is not None else 0.0)
        diff_rad = abs(yaw2 - yaw1)
        while diff_rad > math.pi:
            diff_rad = abs(diff_rad - 2 * math.pi)
        jerk_deg = math.degrees(diff_rad)
        max_jerk_observed = max(max_jerk_observed, jerk_deg)

        if jerk_deg > max_angular_jerk_deg and is_vehicle:
            defects.append({
                "type": "ANGULAR_JERK",
                "severity": "WARNING",
                "track_id": tid,
                "frame_start": f1_idx,
                "frame_end": f2_idx,
                "angular_jump_deg": jerk_deg,
                "message": (
                    f"Track {tid} abrupt heading jerk ({jerk_deg:.1f}° > {max_angular_jerk_deg}°) "
                    f"between frames {f1_idx} and {f2_idx}."
                ),
            })

    defect_counts: Dict[str, int] = {}
    for d in defects:
        defect_counts[d["type"]] = defect_counts.get(d["type"], 0) + 1

    has_blocker = any(d.get("severity") == "BLOCKER" for d in defects)

    return {
        "track_id": tid,
        "is_valid": not has_blocker,
        "defects": defects,
        "summary": {
            "total_defects": len(defects),
            "by_type": defect_counts,
            "has_blockers": has_blocker,
        },
        "metrics": {
            "median_dims": median_dims.tolist(),
            "max_dim_deviation_ratio": overall_max_dev,
            "max_speed_observed_mps": max_speed_observed,
            "max_jerk_observed_deg": max_jerk_observed,
            "total_frames_checked": len(track_sorted),
        },
    }


def _fast_percentile_1d(arr: np.ndarray, q: float) -> float:
    """Fast 1D linear-interpolated percentile avoiding np.percentile dispatch overhead."""
    n = len(arr)
    if n == 0:
        return 0.0
    if n == 1:
        return float(arr[0])
    s = np.sort(arr)
    pos = (n - 1) * (q * 0.01)
    lo = int(pos)
    hi = min(n - 1, lo + 1)
    frac = pos - lo
    return float(s[lo] + frac * (s[hi] - s[lo]))


def check_multi_track_id_switches(
    tracks: Dict[str, List[Dict[str, Any]]],
    proximity_threshold_m: float = 3.0,
    dt_default_seconds: float = 0.1
) -> List[Dict[str, Any]]:
    """
    Detects identity switches / swaps across multiple tracks in world coordinates.
    Flags when two nearby tracks cross and trade positions or trajectories.
    """
    alerts: List[Dict[str, Any]] = []
    frame_track_map: Dict[int, Dict[str, Dict[str, Any]]] = {}
    for tid, boxes in tracks.items():
        for b in boxes:
            f = b.get("frame")
            if f is not None:
                if f not in frame_track_map:
                    frame_track_map[f] = {}
                if "center_world" not in b and "ego_pose" in b and b["ego_pose"] is not None:
                    b = transform_box_to_world(dict(b), b["ego_pose"])
                frame_track_map[f][tid] = b

    prox_sq = proximity_threshold_m * proximity_threshold_m
    sorted_frames = sorted(frame_track_map.keys())
    for f_idx in range(len(sorted_frames) - 1):
        f1 = sorted_frames[f_idx]
        f2 = sorted_frames[f_idx + 1]
        active1 = frame_track_map[f1]
        active2 = frame_track_map[f2]

        common_tids = [tid for tid in active1 if tid in active2]
        m = len(common_tids)
        if m < 2:
            continue

        pts1 = np.empty((m, 2), dtype=float)
        for idx, tid in enumerate(common_tids):
            b1 = active1[tid]
            cw = b1.get("center_world")
            c = cw if cw is not None else b1["center"]
            pts1[idx, 0] = c[0]
            pts1[idx, 1] = c[1]

        diff = pts1[:, None, :] - pts1[None, :, :]
        dist_sq = diff[:, :, 0] * diff[:, :, 0] + diff[:, :, 1] * diff[:, :, 1]
        ii, jj = np.where(np.triu(dist_sq <= prox_sq, k=1))
        if len(ii) == 0:
            continue

        for i_raw, j_raw in zip(ii, jj):
            i = int(i_raw)
            j = int(j_raw)
            tid_a = common_tids[i]
            tid_b = common_tids[j]
            p_a1 = pts1[i]
            p_b1 = pts1[j]
            dist_initial = math.sqrt(float(dist_sq[i, j]))

            b_a2 = active2[tid_a]
            b_b2 = active2[tid_b]
            ca2 = b_a2.get("center_world")
            if ca2 is None:
                ca2 = b_a2.get("center", [0.0, 0.0])
            cb2 = b_b2.get("center_world")
            if cb2 is None:
                cb2 = b_b2.get("center", [0.0, 0.0])
            p_a2 = np.array([float(ca2[0]), float(ca2[1])], dtype=np.float64)
            p_b2 = np.array([float(cb2[0]), float(cb2[1])], dtype=np.float64)

            dist_a2_to_b1 = math.hypot(float(p_a2[0] - p_b1[0]), float(p_a2[1] - p_b1[1]))
            dist_a2_to_a1 = math.hypot(float(p_a2[0] - p_a1[0]), float(p_a2[1] - p_a1[1]))
            dist_b2_to_a1 = math.hypot(float(p_b2[0] - p_a1[0]), float(p_b2[1] - p_a1[1]))
            dist_b2_to_b1 = math.hypot(float(p_b2[0] - p_b1[0]), float(p_b2[1] - p_b1[1]))

            if (dist_a2_to_b1 < dist_a2_to_a1) and (dist_b2_to_a1 < dist_b2_to_b1):
                alerts.append({
                    "type": "ID_SWAP",
                    "severity": "BLOCKER",
                    "track_ids": [tid_a, tid_b],
                    "frame_start": f1,
                    "frame_end": f2,
                    "proximity_m": dist_initial,
                    "message": (
                        f"Identity swap detected between Track {tid_a} and Track {tid_b} "
                        f"between frames {f1} and {f2} (proximity {dist_initial:.2f}m)."
                    ),
                })

    return alerts


def calculate_tightness_and_empty_volume(
    points: np.ndarray,
    center: Union[List[float], np.ndarray],
    dims: Union[List[float], np.ndarray],
    yaw: float,
    oversized_ratio_threshold: float = 1.35
) -> Dict[str, Any]:
    """
    Calculates the tightness of a cuboid around its enclosed LiDAR points.
    Flags OVERSIZED if the annotated volume exceeds the tight bounding box of
    points by oversized_ratio_threshold.
    """
    mask, inside_pts = points_in_cuboid(points, center, dims, yaw)
    num_pts = len(inside_pts)
    box_vol = float(dims[0] * dims[1] * dims[2])

    if num_pts < 10:
        return {
            "num_points": num_pts,
            "box_volume": box_vol,
            "points_volume": 0.0,
            "volume_ratio": 999.0,
            "is_oversized": True if box_vol > 5.0 else False,
            "status": "SPARSE_OR_EMPTY"
        }

    # Project points to local box frame
    cx, cy, cz = center
    cos_y = math.cos(-yaw)
    sin_y = math.sin(-yaw)
    trans = inside_pts - np.array([cx, cy, cz])
    loc_x = trans[:, 0] * cos_y - trans[:, 1] * sin_y
    loc_y = trans[:, 0] * sin_y + trans[:, 1] * cos_y
    loc_z = trans[:, 2]

    spread_x = float(np.ptp(loc_x))
    spread_y = float(np.ptp(loc_y))
    spread_z = float(np.ptp(loc_z))
    points_vol = max(1e-3, spread_x * spread_y * spread_z)

    vol_ratio = box_vol / points_vol
    is_oversized = vol_ratio >= oversized_ratio_threshold

    return {
        "num_points": num_pts,
        "box_volume": box_vol,
        "points_volume": points_vol,
        "volume_ratio": vol_ratio,
        "is_oversized": is_oversized,
        "status": "OVERSIZED" if is_oversized else "TIGHT"
    }


def audit_visible_face_tightness(
    cuboid: Cuboid9,
    non_ground_points: np.ndarray,
    *,
    sensor_origin: Sequence[float] = (0.0, 0.0, 0.0),
    occluded_fraction: float = 0.0,
    min_points_for_slack: int = 15,
    shell_margin_m: float = 0.35,
    min_shell_spill_points: int = 5,
    sin_incidence_min: float = 0.2079,  # sin(12 deg)
    pre_local_coords: Optional[np.ndarray] = None,
    pre_enclosed_local: Optional[np.ndarray] = None,
) -> Dict[str, Any]:
    """Viewpoint-aware 9-DoF cuboid tightness & boundary-shell truncation audit.

    Fixes single-bumper false positives by evaluating interior slack *only* on walls facing
    the LiDAR sensor (`v_to_sensor · n_face > sin(12°)`), while checking all 5 non-ground
    faces (`+X, -X, +Y, -Y, +Z`) for connected exterior point spillage (`TRUNCATED_CUBOID`).
    """
    cx, cy, cz = (float(v) for v in cuboid.center)
    dx, dy, dz = (float(v) for v in cuboid.dims)
    half = np.array([dx * 0.5, dy * 0.5, dz * 0.5], dtype=float)

    if pre_local_coords is not None:
        local = pre_local_coords
    else:
        pts = np.asarray(non_ground_points, dtype=float)
        xyz = pts[:, :3] if len(pts) > 0 else np.zeros((0, 3), dtype=float)
        r_bound = math.hypot(half[0] + shell_margin_m, half[1] + shell_margin_m) + 0.15
        if len(xyz) > 0:
            near = (np.abs(xyz[:, 0] - cx) <= r_bound) & (np.abs(xyz[:, 1] - cy) <= r_bound)
            sub = xyz[near]
        else:
            sub = np.zeros((0, 3), dtype=float)
        local = ((sub - cuboid.center) @ cuboid.rotation) if len(sub) > 0 else np.zeros((0, 3), dtype=float)

    if len(local) == 0:
        return {
            "num_points": 0,
            "observable_faces": [],
            "face_slacks_m": {},
            "max_observable_slack_m": 0.0,
            "is_loose": False,
            "is_truncated": False,
            "truncated_faces": [],
        }

    if pre_enclosed_local is not None:
        loc_in = pre_enclosed_local
    else:
        in_mask = (
            (np.abs(local[:, 0]) <= half[0])
            & (np.abs(local[:, 1]) <= half[1])
            & (np.abs(local[:, 2]) <= half[2])
        )
        loc_in = local[in_mask]
    n_in = int(len(loc_in))

    # Unit vector from box center toward sensor
    tx = float(sensor_origin[0]) - cx
    ty = float(sensor_origin[1]) - cy
    tz = float(sensor_origin[2]) - cz
    dist = max(1e-6, math.sqrt(tx * tx + ty * ty + tz * tz))
    vx, vy, vz = tx / dist, ty / dist, tz / dist

    # Outward normals of BEV faces in sensor frame: +X, -X, +Y, -Y
    R = cuboid.rotation
    dot_x = vx * float(R[0, 0]) + vy * float(R[1, 0]) + vz * float(R[2, 0])
    dot_y = vx * float(R[0, 1]) + vy * float(R[1, 1]) + vz * float(R[2, 1])
    face_specs = (
        ("+X", 0, +1.0, dot_x),
        ("-X", 0, -1.0, -dot_x),
        ("+Y", 1, +1.0, dot_y),
        ("-Y", 1, -1.0, -dot_y),
    )

    observable_faces: List[str] = []
    face_slacks_m: Dict[str, float] = {}
    is_loose = False
    max_obs_slack = 0.0

    need_slack_sort = (n_in >= min_points_for_slack) and (occluded_fraction < 0.50)
    need_shell_sort = (n_in >= 6) and ((len(local) - n_in) >= min_shell_spill_points)
    sorted_xy: Optional[Tuple[np.ndarray, np.ndarray]] = None
    if need_slack_sort or need_shell_sort:
        sorted_xy = (
            np.sort(loc_in[:, 0]),
            np.sort(loc_in[:, 1]),
        )

    def _pct_sorted(s_col: np.ndarray, q: float) -> float:
        m = len(s_col)
        pos = (m - 1) * (q * 0.01)
        lo = int(pos)
        hi = min(m - 1, lo + 1)
        return float(s_col[lo] + (pos - lo) * (s_col[hi] - s_col[lo]))

    for fname, axis_i, sign_f, cos_inc in face_specs:
        if cos_inc > sin_incidence_min:
            observable_faces.append(fname)
            if sorted_xy is not None and n_in >= min_points_for_slack and occluded_fraction < 0.50:
                s_col = sorted_xy[axis_i]
                p95 = _pct_sorted(s_col, 95.0) if sign_f > 0 else -_pct_sorted(s_col, 5.0)
                slack = max(0.0, float(half[axis_i] - p95))
                face_slacks_m[fname] = round(slack, 3)
                if slack > max_obs_slack:
                    max_obs_slack = slack
                if slack > max(0.45, 0.25 * float(half[axis_i])):
                    is_loose = True

    # Cross-axis width/length check when sensor views nearly head-on/broadside
    if sorted_xy is not None and n_in >= min_points_for_slack and occluded_fraction < 0.50 and not is_loose:
        for axis_i, align in ((0, abs(dot_x)), (1, abs(dot_y))):
            if align < 0.35:
                s_col = sorted_xy[axis_i]
                spread = _pct_sorted(s_col, 98.0) - _pct_sorted(s_col, 2.0)
                if spread < 0.45 * float(cuboid.dims[axis_i]):
                    is_loose = True

    # Exterior shell truncation check across +X, -X, +Y, -Y, +Z (skip -Z ground face, handled in WP1)
    truncated_faces: List[Dict[str, Any]] = []
    if sorted_xy is not None and n_in >= 6 and (len(local) - n_in) >= min_shell_spill_points:
        abs_loc = np.abs(local)
        in_x = abs_loc[:, 0] <= half[0]
        in_y = abs_loc[:, 1] <= half[1]
        in_z = abs_loc[:, 2] <= half[2]
        sorted_z: Optional[np.ndarray] = None
        shell_specs = (
            ("+X", 0, +1.0, in_y & in_z),
            ("-X", 0, -1.0, in_y & in_z),
            ("+Y", 1, +1.0, in_x & in_z),
            ("-Y", 1, -1.0, in_x & in_z),
            ("+Z", 2, +1.0, in_x & in_y),
        )
        for fname, axis_i, sign_f, in_other in shell_specs:
            signed_all = sign_f * local[:, axis_i]
            excess = signed_all - half[axis_i]
            spill_mask = in_other & (excess > 0.03) & (excess <= shell_margin_m)
            n_spill = int(np.count_nonzero(spill_mask))
            if n_spill >= min_shell_spill_points:
                if axis_i < 2:
                    s_col = sorted_xy[axis_i]
                else:
                    if sorted_z is None:
                        sorted_z = np.sort(loc_in[:, 2])
                    s_col = sorted_z
                p95_in = _pct_sorted(s_col, 95.0) if sign_f > 0 else -_pct_sorted(s_col, 5.0)
                if p95_in >= (half[axis_i] - 0.25):
                    delta_m = _fast_percentile_1d(excess[spill_mask], 95.0) + 0.02
                    truncated_faces.append(
                        {
                            "face": fname,
                            "axis": axis_i,
                            "sign": sign_f,
                            "spill_points": n_spill,
                            "delta_m": round(delta_m, 3),
                        }
                    )

    return {
        "num_points": n_in,
        "observable_faces": observable_faces,
        "face_slacks_m": face_slacks_m,
        "max_observable_slack_m": round(max_obs_slack, 3),
        "is_loose": is_loose,
        "is_truncated": len(truncated_faces) > 0,
        "truncated_faces": truncated_faces,
    }

