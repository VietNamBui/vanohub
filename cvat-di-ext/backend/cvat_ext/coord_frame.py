# SPDX-License-Identifier: MIT
"""
Explicit coordinate-frame & cuboid dimension-axis preset resolution for 3D LiDAR QC.

Never guesses or flips axes silently from untrusted annotator boxes. Defaults to CVAT's native
right-handed ``flu_kitti`` convention (``+X`` forward, ``+Y`` left, ``+Z`` up; ``dx=L, dy=W, dz=H``),
with explicit support for ``wlu_nuscenes`` (``dx=W, dy=L, dz=H``) and ``uncalibrated`` conservative
fallback (suppresses sensor-height Z gates, uncompensated sensor-frame jump checks, and forward-axis
swap checks when ego-pose and sensor calibration are absent).
"""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any, Mapping, Sequence

VALID_COORD_PRESETS = ("flu_kitti", "wlu_nuscenes", "uncalibrated")


@dataclass(frozen=True)
class CoordConvention:
    preset: str = "flu_kitti"
    forward_idx: int = 0
    lateral_idx: int = 1
    up_idx: int = 2
    enforce_forward_axis: bool = True
    enforce_sensor_z_bounds: bool = True
    allow_sensor_frame_jumps: bool = True
    provenance: str = "default_flu"

    @property
    def forward_axis(self) -> str | None:
        if not self.enforce_forward_axis or self.preset == "uncalibrated":
            return None
        return "+Y" if self.forward_idx == 1 else "+X"

    @property
    def allow_sensor_z_bounds(self) -> bool:
        return bool(self.enforce_sensor_z_bounds)

    @property
    def source(self) -> str:
        return self.provenance

    def extract_lwh(self, dx: float, dy: float, dz: float) -> tuple[float, float, float]:
        dims = (float(dx), float(dy), float(dz))
        if self.preset == "uncalibrated":
            return max(dims[0], dims[1]), min(dims[0], dims[1]), dims[2]
        return dims[self.forward_idx], dims[self.lateral_idx], dims[self.up_idx]

    def violates_forward_axis(self, dx: float, dy: float, margin: float = 0.05) -> bool:
        if not self.enforce_forward_axis:
            return False
        dims = (float(dx), float(dy))
        return dims[self.forward_idx] < (dims[self.lateral_idx] - margin)

    def to_dict(self) -> dict[str, Any]:
        return {
            "preset": self.preset,
            "forward_idx": self.forward_idx,
            "lateral_idx": self.lateral_idx,
            "up_idx": self.up_idx,
            "enforce_forward_axis": self.enforce_forward_axis,
            "enforce_sensor_z_bounds": self.enforce_sensor_z_bounds,
            "allow_sensor_frame_jumps": self.allow_sensor_frame_jumps,
            "provenance": self.provenance,
        }


def build_convention(
    preset: str,
    *,
    provenance: str = "explicit_threshold",
    enforce_forward_override: bool | None = None,
    enforce_z_override: bool | None = None,
) -> CoordConvention:
    norm = str(preset or "flu_kitti").strip().lower()
    if norm not in VALID_COORD_PRESETS:
        norm = "flu_kitti"
    if norm == "wlu_nuscenes":
        return CoordConvention(
            preset="wlu_nuscenes",
            forward_idx=1,
            lateral_idx=0,
            up_idx=2,
            enforce_forward_axis=True if enforce_forward_override is None else bool(enforce_forward_override),
            enforce_sensor_z_bounds=True if enforce_z_override is None else bool(enforce_z_override),
            allow_sensor_frame_jumps=True,
            provenance=provenance,
        )
    if norm == "uncalibrated":
        return CoordConvention(
            preset="uncalibrated",
            forward_idx=0,
            lateral_idx=1,
            up_idx=2,
            enforce_forward_axis=False,
            enforce_sensor_z_bounds=False,
            allow_sensor_frame_jumps=False,
            provenance=provenance,
        )
    return CoordConvention(
        preset="flu_kitti",
        forward_idx=0,
        lateral_idx=1,
        up_idx=2,
        enforce_forward_axis=True if enforce_forward_override is None else bool(enforce_forward_override),
        enforce_sensor_z_bounds=True if enforce_z_override is None else bool(enforce_z_override),
        allow_sensor_frame_jumps=True,
        provenance=provenance,
    )


def _detect_manifest_preset(search_dirs: Sequence[str | Path]) -> str | None:
    """Checks explicit dataset metadata sidecars for known coordinate / box-order conventions."""
    for raw_dir in search_dirs:
        d = Path(raw_dir)
        if not d.is_dir():
            continue
        for fname in ("coord_frame.json", "dataset_meta.json", "sensor_calibration.json"):
            cand = d / fname
            if cand.is_file():
                try:
                    meta = json.loads(cand.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                if not isinstance(meta, Mapping):
                    continue
                raw_p = str(meta.get("coord_preset") or meta.get("box_convention") or "").strip().lower()
                if raw_p in VALID_COORD_PRESETS:
                    return raw_p
                if raw_p in ("nuscenes", "wlh", "w_l_h"):
                    return "wlu_nuscenes"
                if raw_p in ("kitti", "waymo", "flu", "lwh"):
                    return "flu_kitti"
                if raw_p in ("rsu", "roadside", "unknown", "world_uncalibrated"):
                    return "uncalibrated"
        if (d / "sample_annotation.json").is_file() and (d / "calibrated_sensor.json").is_file():
            return "wlu_nuscenes"
    return None


def resolve_coord_convention(
    thresholds: Mapping[str, Any] | None = None,
    search_dirs: Sequence[str | Path] = (),
) -> CoordConvention:
    thr = thresholds or {}
    explicit_preset = str(thr.get("coord_preset") or "").strip().lower()
    enforce_fwd = thr.get("enforce_vehicle_x_forward")
    enforce_z = thr.get("enforce_sensor_z_bounds")

    if explicit_preset in VALID_COORD_PRESETS and explicit_preset != "flu_kitti":
        return build_convention(
            explicit_preset,
            provenance="explicit_threshold",
            enforce_forward_override=bool(enforce_fwd) if enforce_fwd is not None else None,
            enforce_z_override=bool(enforce_z) if enforce_z is not None else None,
        )

    manifest_preset = _detect_manifest_preset(search_dirs)
    if manifest_preset is not None:
        return build_convention(
            manifest_preset,
            provenance="dataset_manifest",
            enforce_forward_override=bool(enforce_fwd) if enforce_fwd is not None else None,
            enforce_z_override=bool(enforce_z) if enforce_z is not None else None,
        )

    return build_convention(
        explicit_preset or "flu_kitti",
        provenance="explicit_threshold" if explicit_preset else "default_flu",
        enforce_forward_override=bool(enforce_fwd) if enforce_fwd is not None else None,
        enforce_z_override=bool(enforce_z) if enforce_z is not None else None,
    )


def detect_vehicle_axis_mismatch_warning(
    vehicles_or_rows: Sequence[Any],
    convention: CoordConvention,
    *,
    min_samples: int = 8,
    mismatch_ratio_threshold: float = 0.70,
) -> dict[str, Any] | None:
    """Emits a single job-level warning when most vehicles disagree with the active axis preset."""
    if not convention.enforce_forward_axis:
        return None
    veh_tokens = ("vehicle", "car", "truck", "bus")
    dims_xy: list[tuple[float, float]] = []
    for item in vehicles_or_rows:
        if isinstance(item, Mapping):
            lbl = str(item.get("label") or "").strip().lower()
            if not any(tok in lbl for tok in veh_tokens):
                continue
            vis = [
                sh for sh in (item.get("shapes") or [])
                if not sh.get("outside") and len(sh.get("points") or []) >= 9
            ]
            if vis:
                pts = vis[0]["points"]
                dims_xy.append((float(pts[6]), float(pts[7])))
        elif isinstance(item, (tuple, list)) and len(item) >= 2:
            dims_xy.append((float(item[0]), float(item[1])))
    if len(dims_xy) < min_samples:
        return None
    n_viol = sum(1 for dx, dy in dims_xy if convention.violates_forward_axis(dx, dy))
    frac = n_viol / float(len(dims_xy))
    if frac < mismatch_ratio_threshold:
        return None
    alt = "wlu_nuscenes (W, L, H)" if convention.preset == "flu_kitti" else "flu_kitti (L, W, H)"
    return {
        "code": "AXIS_CONVENTION_SUSPECT",
        "violating_vehicles": n_viol,
        "total_vehicles": len(dims_xy),
        "ratio": round(frac, 3),
        "message": (
            f"{round(frac * 100):.0f}% of vehicles ({n_viol}/{len(dims_xy)}) have "
            f"forward length < lateral width under '{convention.preset}'. "
            f"Confirm whether dataset uses {alt} or vehicles were drawn 90° sideways."
        ),
    }
