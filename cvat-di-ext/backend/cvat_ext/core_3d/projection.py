"""
projection.py - Waymo multi-camera projection of 3D cuboids / LiDAR points.

This is the geometric bridge between Tier-1 (3D) and Tier-2 (image evidence): it
decides *where* in *which* camera a labelled box lives. It does not look at pixels.

Waymo camera convention (NOT OpenCV)
------------------------------------
* ``extrinsic`` in ``calibrations.json`` is ``vehicle_from_camera`` (4x4): it maps
  camera-frame points into the vehicle frame (the camera sits ~1.5 m ahead of the
  vehicle origin for FRONT, so its translation is positive in x).
* Camera frame: **x forward, y left, z up**. Depth is the camera-frame ``x``.
* Normalised coordinates: ``x_n = -y / x``, ``y_n = -z / x``.
* Pixels: ``u = f_u * x_d + c_u``, ``v = f_v * y_d + c_v`` where ``(x_d, y_d)`` is
  ``(x_n, y_n)`` after Brown-Conrady distortion ``(k1, k2, k3, p1, p2)``.

Known approximations (documented, not hidden)
---------------------------------------------
* Rolling shutter is ignored: the image rows are not exposed at the LiDAR
  timestamp, so a fast-moving box can be a few pixels off.
* The projected bbox of a cuboid is the bbox of its (near-plane clipped) corners.
  With distortion enabled, edges are not straight, so this is slightly optimistic
  at the image border. Cuboid vs camera-label IoU is therefore never 1.0.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple, Union

import numpy as np

from .cuboid9 import BOX_EDGES, Cuboid9
from .rotation import invert_rigid, transform_points
from .stats import linear_sum_assignment as _linear_sum_assignment

BBox = Tuple[float, float, float, float]  # (u_min, v_min, u_max, v_max)

DEFAULT_NEAR_M = 0.5


# ---------------------------------------------------------------------- 2D helpers
def bbox_area(b: Optional[BBox]) -> float:
    if b is None:
        return 0.0
    return max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])


def bbox_iou(a: BBox, b: BBox) -> float:
    iw = min(a[2], b[2]) - max(a[0], b[0])
    ih = min(a[3], b[3]) - max(a[1], b[1])
    if iw <= 0 or ih <= 0:
        return 0.0
    inter = iw * ih
    union = bbox_area(a) + bbox_area(b) - inter
    return inter / union if union > 0 else 0.0


def xywh_center_to_xyxy(box: Sequence[float]) -> BBox:
    """Waymo camera labels are ``[center_x, center_y, width, height]``."""
    cx, cy, w, h = (float(v) for v in box)
    return (cx - w / 2.0, cy - h / 2.0, cx + w / 2.0, cy + h / 2.0)


def padded_crop_rect(
    bbox: BBox,
    image_wh: Tuple[int, int],
    padding: float = 0.15,
    min_size_px: int = 32,
) -> Tuple[int, int, int, int]:
    """Integer crop rectangle ``(x0, y0, x1, y1)`` around ``bbox`` with relative padding.

    Padding is a fraction of the box size per side; the result is clipped to the
    image and never smaller than ``min_size_px`` (so far-away boxes still yield a
    usable crop).
    """
    w_img, h_img = image_wh
    cx, cy = (bbox[0] + bbox[2]) / 2.0, (bbox[1] + bbox[3]) / 2.0
    w = max(bbox[2] - bbox[0], 1.0) * (1.0 + 2.0 * padding)
    h = max(bbox[3] - bbox[1], 1.0) * (1.0 + 2.0 * padding)
    w, h = max(w, min_size_px), max(h, min_size_px)
    x0, y0 = int(math.floor(max(0.0, cx - w / 2.0))), int(math.floor(max(0.0, cy - h / 2.0)))
    x1, y1 = int(math.ceil(min(float(w_img), cx + w / 2.0))), int(math.ceil(min(float(h_img), cy + h / 2.0)))
    return x0, y0, max(x1, x0 + 1), max(y1, y0 + 1)


# ---------------------------------------------------------------------- camera model
@dataclass(frozen=True, eq=False)
class CameraModel:
    """Pinhole + Brown-Conrady camera with a Waymo-style ``vehicle_from_camera`` pose."""

    name: str
    width: int
    height: int
    f_u: float
    f_v: float
    c_u: float
    c_v: float
    vehicle_from_camera: np.ndarray
    k1: float = 0.0
    k2: float = 0.0
    k3: float = 0.0
    p1: float = 0.0
    p2: float = 0.0
    camera_from_vehicle: np.ndarray = field(init=False, repr=False)

    def __post_init__(self) -> None:
        T = np.array(self.vehicle_from_camera, dtype=float).reshape(4, 4)
        T.setflags(write=False)
        inv = invert_rigid(T)
        inv.setflags(write=False)
        object.__setattr__(self, "vehicle_from_camera", T)
        object.__setattr__(self, "camera_from_vehicle", inv)

    @classmethod
    def from_calibration(cls, name: str, calib: Mapping[str, Any]) -> "CameraModel":
        """Build from one entry of ``calibrations.json['camera']``."""
        i = calib["intrinsic"]
        return cls(
            name=name,
            width=int(calib["width"]),
            height=int(calib["height"]),
            f_u=float(i["f_u"]),
            f_v=float(i["f_v"]),
            c_u=float(i["c_u"]),
            c_v=float(i["c_v"]),
            k1=float(i.get("k1", 0.0)),
            k2=float(i.get("k2", 0.0)),
            k3=float(i.get("k3", 0.0)),
            p1=float(i.get("p1", 0.0)),
            p2=float(i.get("p2", 0.0)),
            vehicle_from_camera=np.array(calib["extrinsic"], dtype=float).reshape(4, 4),
        )

    @property
    def azimuth_rad(self) -> float:
        """Heading of the optical axis in the vehicle frame (left of the car is positive)."""
        R = self.vehicle_from_camera[:3, :3]
        return float(math.atan2(R[1, 0], R[0, 0]))

    # -------------------------------------------------------------- transforms
    def to_camera(self, points_vehicle: np.ndarray) -> np.ndarray:
        """Vehicle-frame ``(N, 3)`` -> camera-frame ``(N, 3)`` (x fwd, y left, z up)."""
        return transform_points(self.camera_from_vehicle, np.asarray(points_vehicle, dtype=float)[..., :3])

    def project_camera_points(self, pts_cam: np.ndarray, distort: bool = True) -> np.ndarray:
        """Camera-frame points -> pixel ``(N, 2)``. Rows with ``x <= 0`` become NaN."""
        pts = np.atleast_2d(np.asarray(pts_cam, dtype=float))
        uv = np.full((pts.shape[0], 2), np.nan)
        ok = pts[:, 0] > 1e-9
        if not np.any(ok):
            return uv
        x, y, z = pts[ok, 0], pts[ok, 1], pts[ok, 2]
        xn, yn = -y / x, -z / x
        if distort:
            r2 = xn * xn + yn * yn
            radial = 1.0 + self.k1 * r2 + self.k2 * r2 * r2 + self.k3 * r2 * r2 * r2
            xd = xn * radial + 2.0 * self.p1 * xn * yn + self.p2 * (r2 + 2.0 * xn * xn)
            yd = yn * radial + self.p1 * (r2 + 2.0 * yn * yn) + 2.0 * self.p2 * xn * yn
        else:
            xd, yd = xn, yn
        uv[ok, 0] = self.f_u * xd + self.c_u
        uv[ok, 1] = self.f_v * yd + self.c_v
        return uv

    def project_points(
        self, points_vehicle: np.ndarray, distort: bool = True, near_m: float = DEFAULT_NEAR_M
    ) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Project vehicle-frame points. Returns ``(uv, depth, valid)``.

        ``valid`` is True for points in front of the near plane *and* inside the image.
        """
        cam = self.to_camera(points_vehicle)
        uv = self.project_camera_points(cam, distort=distort)
        depth = cam[:, 0]
        inside = (
            (uv[:, 0] >= 0) & (uv[:, 0] < self.width) & (uv[:, 1] >= 0) & (uv[:, 1] < self.height)
        )
        return uv, depth, (depth >= near_m) & inside  # NaN uv compares False, so rows behind the camera drop out

    # -------------------------------------------------------------- cuboids
    def project_cuboid(
        self, cuboid_vehicle: Cuboid9, distort: bool = True, near_m: float = DEFAULT_NEAR_M
    ) -> "CuboidProjection":
        """Project a vehicle-frame cuboid, clipping its edges at the near plane."""
        corners_cam = self.to_camera(cuboid_vehicle.corners())
        depth = corners_cam[:, 0]
        front = depth >= near_m

        geometry: List[np.ndarray] = [corners_cam[front]]
        for i, j in BOX_EDGES:
            if front[i] != front[j]:
                a, b = corners_cam[i], corners_cam[j]
                t = (near_m - a[0]) / (b[0] - a[0])
                geometry.append((a + t * (b - a))[None, :])
        geom = np.vstack(geometry)

        corners_uv = self.project_camera_points(corners_cam, distort=distort)
        corners_uv[~front] = np.nan

        centre_depth = float(self.to_camera(cuboid_vehicle.center[None, :])[0, 0])
        if geom.shape[0] == 0:
            return CuboidProjection(
                camera=self.name, corners_uv=corners_uv, corners_depth=depth, corners_in_front=front,
                bbox=None, bbox_in_image=None, inside_fraction=0.0, corners_in_image=0,
                centre_depth_m=centre_depth, image_wh=(self.width, self.height),
            )

        uv = self.project_camera_points(geom, distort=distort)
        bbox = (float(uv[:, 0].min()), float(uv[:, 1].min()), float(uv[:, 0].max()), float(uv[:, 1].max()))
        clipped = (
            max(0.0, bbox[0]), max(0.0, bbox[1]), min(float(self.width), bbox[2]), min(float(self.height), bbox[3])
        )
        clipped_ok = clipped[2] > clipped[0] and clipped[3] > clipped[1]
        full_area = bbox_area(bbox)
        frac = bbox_area(clipped) / full_area if (clipped_ok and full_area > 0) else 0.0

        in_img = (
            front
            & (np.nan_to_num(corners_uv[:, 0], nan=-1) >= 0)
            & (np.nan_to_num(corners_uv[:, 0], nan=-1) < self.width)
            & (np.nan_to_num(corners_uv[:, 1], nan=-1) >= 0)
            & (np.nan_to_num(corners_uv[:, 1], nan=-1) < self.height)
        )
        return CuboidProjection(
            camera=self.name, corners_uv=corners_uv, corners_depth=depth, corners_in_front=front,
            bbox=bbox, bbox_in_image=clipped if clipped_ok else None, inside_fraction=float(frac),
            corners_in_image=int(in_img.sum()), centre_depth_m=centre_depth, image_wh=(self.width, self.height),
        )


@dataclass(frozen=True, eq=False)
class CuboidProjection:
    """Result of projecting one cuboid into one camera."""

    camera: str
    corners_uv: np.ndarray          # (8, 2), NaN for corners behind the near plane
    corners_depth: np.ndarray       # (8,) camera-frame x
    corners_in_front: np.ndarray    # (8,) bool
    bbox: Optional[BBox]            # of near-clipped geometry, NOT clipped to the image
    bbox_in_image: Optional[BBox]   # same, clipped to the image; None if no overlap
    inside_fraction: float          # area(bbox ∩ image) / area(bbox), 0 if nothing in front
    corners_in_image: int           # corners in front of the near plane and inside the image
    centre_depth_m: float           # depth of the box centre (negative = behind the camera)
    image_wh: Tuple[int, int]

    @property
    def visible(self) -> bool:
        """Any part of the box lands in the image, in front of the camera."""
        return self.bbox_in_image is not None and self.inside_fraction > 0.0

    @property
    def fully_inside(self) -> bool:
        return self.corners_in_image == 8


# ---------------------------------------------------------------------- multi-camera rig
@dataclass(frozen=True)
class ViewSelection:
    """Which camera(s) to cut evidence from for one box.

    ``mode``:
      * ``single``  - one camera holds the box (``truncated`` tells if it is cut by the image edge)
      * ``stitch``  - the box straddles two adjacent cameras; crops are placed side by side,
                      ordered left -> right as seen from the vehicle
      * ``none``    - the box is in no camera (outside every field of view)
    """

    mode: str
    cameras: Tuple[str, ...]
    projections: Tuple[CuboidProjection, ...]
    truncated: bool = False


class CameraRig:
    """A set of calibrated cameras around the vehicle."""

    cameras: Dict[str, CameraModel]

    def __init__(self, cameras: Mapping[str, CameraModel]) -> None:
        if not cameras:
            raise ValueError("a rig needs at least one camera")
        self.cameras = dict(cameras)

    @classmethod
    def from_calibration_json(cls, path: Union[str, Path]) -> "CameraRig":
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return cls({name: CameraModel.from_calibration(name, c) for name, c in data["camera"].items()})

    def names(self) -> List[str]:
        return list(self.cameras)

    def project_cuboid(
        self, cuboid_vehicle: Cuboid9, distort: bool = True, near_m: float = DEFAULT_NEAR_M
    ) -> Dict[str, CuboidProjection]:
        return {n: c.project_cuboid(cuboid_vehicle, distort=distort, near_m=near_m) for n, c in self.cameras.items()}

    def rank(
        self, cuboid_vehicle: Cuboid9, distort: bool = True, near_m: float = DEFAULT_NEAR_M
    ) -> List[CuboidProjection]:
        """Visible projections, best first: most of the box inside the image, then the larger 2D area."""
        projs = [p for p in self.project_cuboid(cuboid_vehicle, distort, near_m).values() if p.visible]
        projs.sort(
            key=lambda p: (round(p.inside_fraction, 6), bbox_area(p.bbox_in_image)),
            reverse=True,
        )
        return projs

    def select_views(
        self,
        cuboid_vehicle: Cuboid9,
        single_threshold: float = 0.8,
        min_part: float = 0.1,
        distort: bool = True,
        near_m: float = DEFAULT_NEAR_M,
    ) -> ViewSelection:
        """Pick the evidence camera(s).

        * best camera holds >= ``single_threshold`` of the box -> ``single``;
        * otherwise, if a second camera holds >= ``min_part`` of the box -> ``stitch`` of the two;
        * otherwise ``single`` flagged ``truncated``; no camera at all -> ``none``.

        Thresholds are plan defaults, not policy: tune them on labelled crops (Phase 4).
        """
        ranked = self.rank(cuboid_vehicle, distort=distort, near_m=near_m)
        if not ranked:
            return ViewSelection("none", (), ())
        best = ranked[0]
        if best.inside_fraction >= single_threshold:
            return ViewSelection("single", (best.camera,), (best,), truncated=False)
        for second in ranked[1:]:
            if second.inside_fraction >= min_part:
                pair = sorted(
                    (best, second),
                    key=lambda p: self.cameras[p.camera].azimuth_rad,
                    reverse=True,  # left of the car first
                )
                return ViewSelection("stitch", tuple(p.camera for p in pair), tuple(pair), truncated=False)
        return ViewSelection("single", (best.camera,), (best,), truncated=True)


# ---------------------------------------------------------------------- Cross-Modal 2D-3D Frustum Consistency

def audit_frustum_2d_3d_consistency(
    cuboids_on_frame: Sequence[Tuple[Union[int, str], str, Cuboid9]],
    camera_rig: CameraRig,
    boxes_2d_by_camera: Mapping[str, Sequence[Union[BBox, Dict[str, Any]]]],
    *,
    occluded_fractions: Optional[Mapping[Union[int, str], float]] = None,
    max_range_m: float = 35.0,
    min_inside_fraction: float = 0.85,
    min_box_px: float = 40.0,
    min_match_iou: float = 0.05,
    min_2d_drop_score: float = 0.75,
    distort: bool = True,
    near_m: float = DEFAULT_NEAR_M,
) -> List[Dict[str, Any]]:
    """Audits geometric consistency between 3D cuboids and 2D optical boxes via Hungarian matching.

    Respects Waymo camera convention (`+X` forward depth, near-plane clipped at ``near_m >= 0.5 m``).
    Returns anomaly dicts (`FRUSTUM_MISMATCH_GHOST` or `FRUSTUM_CANDIDATE_DROP`) prior to Tier-2 VLM.
    """
    anomalies: List[Dict[str, Any]] = []
    occ_map = dict(occluded_fractions or {})

    # Track best camera projection and best matched 2D IoU per 3D track
    best_3d_eval: Dict[Union[int, str], Dict[str, Any]] = {}

    for cam_name in camera_rig.names():
        cam = camera_rig.cameras[cam_name]
        raw_2d = boxes_2d_by_camera.get(cam_name, ())
        parsed_2d: List[Tuple[BBox, float, str]] = []
        for item in raw_2d:
            if isinstance(item, dict):
                bb_raw = item.get("bbox", (0.0, 0.0, 0.0, 0.0))
                bb = (float(bb_raw[0]), float(bb_raw[1]), float(bb_raw[2]), float(bb_raw[3]))
                sc = float(item.get("score", 1.0))
                lbl = str(item.get("label", "OBJECT"))
            else:
                bb = (float(item[0]), float(item[1]), float(item[2]), float(item[3]))
                sc = 1.0
                lbl = "OBJECT"
            parsed_2d.append((bb, sc, lbl))

        vis_3d: List[Tuple[Union[int, str], str, Cuboid9, CuboidProjection]] = []
        for tid, label_3d, box_3d in cuboids_on_frame:
            proj = cam.project_cuboid(box_3d, distort=distort, near_m=near_m)
            if proj.visible and proj.bbox_in_image is not None:
                vis_3d.append((tid, label_3d, box_3d, proj))

        n3 = len(vis_3d)
        n2 = len(parsed_2d)
        iou_mat = np.zeros((n3, n2), dtype=float)
        for i in range(n3):
            b3 = vis_3d[i][3].bbox_in_image
            assert b3 is not None
            for j in range(n2):
                iou_mat[i, j] = bbox_iou(b3, parsed_2d[j][0])

        matched_3d_iou = np.zeros(n3, dtype=float)
        matched_2d_max = np.max(iou_mat, axis=0) if (n3 > 0 and n2 > 0) else np.zeros(n2, dtype=float)

        if n3 > 0 and n2 > 0:
            r_ind: np.ndarray
            c_ind: np.ndarray
            r_ind, c_ind = _linear_sum_assignment(1.0 - iou_mat)
            for r, c in zip(r_ind, c_ind):
                matched_3d_iou[r] = max(float(iou_mat[r, c]), float(np.max(iou_mat[r])))

        for i, (tid, label_3d, _, proj) in enumerate(vis_3d):
            bb_img = proj.bbox_in_image
            assert bb_img is not None
            w_px = bb_img[2] - bb_img[0]
            h_px = bb_img[3] - bb_img[1]
            qualifies = (
                proj.inside_fraction >= min_inside_fraction
                and near_m <= proj.centre_depth_m <= max_range_m
                and w_px >= min_box_px
                and h_px >= min_box_px
                and float(occ_map.get(tid, 0.0)) < 0.30
            )
            if not qualifies:
                continue
            prev = best_3d_eval.get(tid)
            iou_val = float(matched_3d_iou[i])
            if prev is None or iou_val > prev["matched_iou"]:
                best_3d_eval[tid] = {
                    "type": "FRUSTUM_MISMATCH_GHOST",
                    "track_id": tid,
                    "label": label_3d,
                    "camera": cam_name,
                    "projected_bbox": [round(v, 1) for v in bb_img],
                    "centre_depth_m": round(proj.centre_depth_m, 2),
                    "inside_fraction": round(proj.inside_fraction, 3),
                    "matched_iou": round(iou_val, 3),
                }

        # Check unmatched high-confidence 2D detections as candidate 3D DROPs in camera frustum
        for j, (bb2, sc2, lbl2) in enumerate(parsed_2d):
            w2 = bb2[2] - bb2[0]
            h2 = bb2[3] - bb2[1]
            if sc2 >= min_2d_drop_score and w2 >= min_box_px and h2 >= min_box_px:
                if float(matched_2d_max[j]) < min_match_iou:
                    anomalies.append(
                        {
                            "type": "FRUSTUM_CANDIDATE_DROP",
                            "camera": cam_name,
                            "label": lbl2,
                            "score_2d": round(sc2, 3),
                            "bbox_2d": [round(v, 1) for v in bb2],
                            "max_3d_iou": round(float(matched_2d_max[j]), 3),
                        }
                    )

    for tid, ev in best_3d_eval.items():
        if ev["matched_iou"] < min_match_iou:
            anomalies.append(ev)

    return anomalies

