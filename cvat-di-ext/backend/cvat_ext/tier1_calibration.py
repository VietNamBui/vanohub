# SPDX-License-Identifier: MIT
"""
Calibration of the Tier-1 point-cloud checks against labelled ground truth.

Principle: a check may only fire on a box that is worse than professional labelling noise. We
run the engine on ground truth (assumed clean), look at how far each check's measurement goes on
those clean tracks, and set the threshold so that at most a small budget of clean tracks would be
flagged. A check whose calibrated threshold is physically useless (above its cap) is disabled
rather than shipped noisy. Validation uses tracks held out from calibration plus injected defects.

Runtime side (used by the bridge): ``load_calibration``, ``plan_cloud_frames``,
``finding_metric``, ``passes_filter``, ``drop_candidate_passes``.

Calibration side (host CLI, no Django):
    python3 -I -m cvat_ext.tier1_calibration --waymo-extract DIR --out FILE
"""

from __future__ import annotations

import argparse
import copy
import datetime as _dt
import hashlib
import json
import math
import os
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np

from cvat_ext.ground_ring import band_of

CALIBRATION_FILENAME = "tier1_calibration.json"
_BUNDLED = Path(__file__).resolve().parent / "core_3d" / "configs" / CALIBRATION_FILENAME

DEFAULT_BLOCK_LEN = 10
DEFAULT_MAX_FRAMES = 20


# --------------------------------------------------------------------------- metrics
def _max_trunc_delta(m: Mapping[str, Any]) -> float:
    faces = m.get("truncated_faces") or []
    return max((float(f.get("delta_m", 0.0)) for f in faces if isinstance(f, Mapping)), default=0.0)


# finding_type -> (metric(measurements), cap). Bigger metric = worse. A calibrated threshold above
# `cap` means the check cannot separate errors from labelling noise: it is disabled.
CLOUD_METRICS: dict[str, tuple[Callable[[Mapping[str, Any]], float], float | None]] = {
    "TRUNCATED_CUBOID": (_max_trunc_delta, 0.6),
    "LOOSE_CUBOID": (lambda m: float(m.get("max_observable_slack_m", 0.0)), 1.0),
    "BOTTOM_TRUNCATED": (lambda m: float(m.get("under_box_drop_m", 0.0)), 0.6),
    "EMPTY_LOWER_COLUMN": (lambda m: float(m.get("upper_half_points", 0.0)), None),
    "STATIC_YAW_MISALIGNMENT": (lambda m: float(m.get("yaw_error_deg", 0.0)), 25.0),
    "CLOSE_RANGE_ZERO_SUPPORT": (lambda m: float(m.get("expected_points", 0.0)), None),
    "GHOST_BOX_CANDIDATE": (lambda m: float(m.get("expected_points", 0.0)), None),
    "GHOST_BOX_CONFIRMED_PASSTHROUGH": (lambda m: float(m.get("expected_points", 0.0)), None),
    "INTERPOLATION_DRIFT": (lambda m: float(m.get("max_drift_m", 0.0)), 1.0),
}
# Engine ground checks use a zone plane measured to be unreliable; replaced by ground_ring.
ENGINE_GROUND_TYPES = frozenset({"GROUND_PENETRATION", "FLOATING_OBJECT"})
CLOUD_DERIVED_TYPES = frozenset(CLOUD_METRICS) | ENGINE_GROUND_TYPES | {
    "UNLABELED_FOREGROUND_CLUSTER",
}

_LEGACY_CAR_DROP_GATE: dict[str, Any] = {
    "max_range_m": 40.0,
    "height_m": [1.0, 2.0],
    "length_m": [1.5, 6.5],
    "min_width_m": 1.0,
    "min_frames": 3,
    "max_center_z_m": 2.5,
}

# Multi-class physical profiles for missed-object (DROP) foreground cluster candidates:
#  * VRU (Pedestrian / Cyclist / Motorcycle)
#  * Light / Standard Vehicle (Car / SUV / Van / Pickup)
#  * Heavy Vehicle / Oversized Machinery (Bus / Truck / Construction) with ground-contact cap
DROP_CLASS_PROFILES: tuple[dict[str, Any], ...] = (
    {
        "name": "vru",
        "length_m": [0.35, 3.0],
        "width_m": [0.30, 1.5],
        "height_m": [0.85, 2.3],
        "max_center_z_m": 2.0,
    },
    {
        "name": "light_vehicle",
        "length_m": [1.5, 6.8],
        "width_m": [1.0, 2.8],
        "height_m": [1.0, 2.6],
        "max_center_z_m": 2.5,
    },
    {
        "name": "heavy_vehicle",
        "length_m": [3.5, 20.0],
        "width_m": [1.6, 4.5],
        "height_m": [2.0, 4.6],
        "max_center_z_m": 3.2,
        "max_bottom_z_m": 1.2,
    },
)

DEFAULT_DROP_GATE: dict[str, Any] = {
    "max_range_m": 40.0,
    "height_m": [0.85, 4.6],
    "length_m": [0.35, 20.0],
    "min_width_m": 0.30,
    "max_width_m": 4.5,
    "min_frames": 3,
    "max_center_z_m": 3.2,
    "profiles": [copy.deepcopy(p) for p in DROP_CLASS_PROFILES],
}


def finding_metric(finding_type: str, measurements: Mapping[str, Any]) -> float | None:
    spec = CLOUD_METRICS.get(finding_type)
    if spec is None:
        return None
    try:
        return float(spec[0](measurements or {}))
    except (TypeError, ValueError):
        return None


def passes_filter(finding_type: str, measurements: Mapping[str, Any], calib: Mapping[str, Any]) -> bool:
    """True if a calibrated cloud finding should be kept."""
    flt = (calib.get("filters") or {}).get(finding_type)
    if flt is None:
        return True
    if flt.get("disabled"):
        return False
    metric = finding_metric(finding_type, measurements)
    if metric is None:
        return True
    return metric > float(flt.get("min_metric", 0.0))


def _drop_profile_matches(
    L: float,
    W: float,
    H: float,
    cz: float,
    prof: Mapping[str, Any],
    *,
    enforce_profile_z: bool = True,
) -> bool:
    l_lo, l_hi = prof["length_m"]
    w_lo, w_hi = prof["width_m"]
    h_lo, h_hi = prof["height_m"]
    if not (float(l_lo) <= L <= float(l_hi)):
        return False
    if not (float(w_lo) <= W <= float(w_hi)):
        return False
    if not (float(h_lo) <= H <= float(h_hi)):
        return False
    if enforce_profile_z and "max_center_z_m" in prof and cz > float(prof["max_center_z_m"]):
        return False
    if "max_bottom_z_m" in prof and (cz - H / 2.0) > float(prof["max_bottom_z_m"]):
        return False
    return True


def drop_candidate_passes(measurements: Mapping[str, Any], gate: Mapping[str, Any] | None = None) -> bool:
    raw_gate = dict(gate) if isinstance(gate, Mapping) else {}
    cs = measurements.get("centroid_sensor_m") or [0.0, 0.0, 0.0]
    dims = measurements.get("median_dims_m") or [0.0, 0.0, 0.0]
    frames = measurements.get("frames") or []
    try:
        d0, d1, H = float(dims[0]), float(dims[1]), float(dims[2])
        cx, cy, cz = float(cs[0]), float(cs[1]), float(cs[2])
        if not all(math.isfinite(v) for v in (d0, d1, H, cx, cy, cz)):
            return False
        L, W = max(d0, d1), min(d0, d1)
        rng = math.hypot(cx, cy)

        max_range_m = float(raw_gate.get("max_range_m", DEFAULT_DROP_GATE["max_range_m"]))
        min_frames = int(raw_gate.get("min_frames", DEFAULT_DROP_GATE["min_frames"]))
        has_custom_box = (
            "profiles" not in raw_gate
            and "height_m" in raw_gate
            and "length_m" in raw_gate
            and ("min_width_m" in raw_gate or "width_m" in raw_gate)
        )
        default_z = 2.5 if has_custom_box else float(DEFAULT_DROP_GATE["max_center_z_m"])
        max_center_z_m = float(raw_gate.get("max_center_z_m", default_z))

        if rng > max_range_m or len(frames) < min_frames or cz > max_center_z_m:
            return False

        if "height_m" in raw_gate and not (float(raw_gate["height_m"][0]) <= H <= float(raw_gate["height_m"][1])):
            return False
        if "length_m" in raw_gate and not (float(raw_gate["length_m"][0]) <= L <= float(raw_gate["length_m"][1])):
            return False
        if "min_width_m" in raw_gate and W < float(raw_gate["min_width_m"]):
            return False
        if "max_width_m" in raw_gate and W > float(raw_gate["max_width_m"]):
            return False
        if "width_m" in raw_gate and not (float(raw_gate["width_m"][0]) <= W <= float(raw_gate["width_m"][1])):
            return False
        if "max_bottom_z_m" in raw_gate and (cz - H / 2.0) > float(raw_gate["max_bottom_z_m"]):
            return False

        if has_custom_box:
            return True

        profiles = raw_gate.get("profiles")
        if not isinstance(profiles, Sequence) or not profiles:
            profiles = DEFAULT_DROP_GATE["profiles"]
        enforce_prof_z = "profiles" in raw_gate or "max_center_z_m" not in raw_gate
        return any(
            _drop_profile_matches(L, W, H, cz, p, enforce_profile_z=enforce_prof_z)
            for p in profiles
        )
    except (TypeError, ValueError, IndexError, KeyError):
        return False


def plan_cloud_frames(
    frames: Sequence[int],
    frames_with_boxes: set[int] | None = None,
    *,
    max_frames: int = DEFAULT_MAX_FRAMES,
    block_len: int = DEFAULT_BLOCK_LEN,
) -> list[int]:
    """Which frames to load: evenly placed blocks of consecutive frames.

    Consecutive frames are required by missed-object discovery (it links clusters frame to frame):
    with 20 evenly *spread* frames it found 0/10 deleted cars; with 2 blocks of 10 it found 5-7/10.
    """
    fr = sorted(int(f) for f in frames)
    if not fr:
        return []
    if len(fr) <= max_frames:
        return fr
    block_len = max(1, min(block_len, max_frames))
    n_blocks = max(1, max_frames // block_len)
    starts = np.linspace(0, len(fr) - block_len, n_blocks).round().astype(int)
    out: list[int] = []
    for s in sorted(set(starts.tolist())):
        out.extend(fr[s : s + block_len])
    # frames_with_boxes is intentionally not used to filter: missed-object discovery needs
    # frames without boxes, and the plan must be identical on every run for stable refs.
    return sorted(set(out))


def load_calibration(path: str | Path | None = None) -> dict[str, Any] | None:
    p = Path(path) if path else Path(os.environ.get("CVAT_TIER1_CALIBRATION_PATH") or _BUNDLED)
    if not p.is_file():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not (isinstance(data, dict) and data.get("version") == 1):
        return None
    mo = data.get("missed_objects")
    if isinstance(mo, dict) and mo.get("gate") == _LEGACY_CAR_DROP_GATE:
        mo["gate"] = copy.deepcopy(DEFAULT_DROP_GATE)
    return data


def ground_thresholds(calib: Mapping[str, Any] | None, range_m: float) -> dict[str, float | None]:
    """{'floating_m': x|None, 'penetration_m': y|None} for the range band; None = not judged."""
    if not calib:
        return {"floating_m": None, "penetration_m": None}
    band = (calib.get("ground_ring") or {}).get("bands", {}).get(band_of(range_m)) or {}
    return {"floating_m": band.get("floating_m"), "penetration_m": band.get("penetration_m")}


# ------------------------------------------------------------------------ calibration
def _threshold_at_budget(values: Sequence[float], n_tracks: int, budget_frac: float) -> float:
    """Smallest threshold t such that at most budget_frac * n_tracks values exceed t."""
    allowed = int(math.floor(budget_frac * n_tracks))
    vals = sorted((float(v) for v in values), reverse=True)
    if len(vals) <= allowed:
        return 0.0
    return vals[allowed]


def split_tracks(track_ids: Sequence[Any], *, seed: str = "tier1") -> tuple[set[Any], set[Any]]:
    """Deterministic half split by hashed id (calibration, holdout)."""
    cal, hold = set(), set()
    for tid in track_ids:
        h = int(hashlib.sha256(f"{seed}:{tid}".encode()).hexdigest(), 16)
        (cal if h % 2 == 0 else hold).add(tid)
    return cal, hold


def calibrate(
    rows: Sequence[Mapping[str, Any]],
    clouds: Mapping[int, np.ndarray],
    ego: Any,
    job_frames: range,
    *,
    budget_frac: float = 0.01,
    ground_caps: Mapping[str, float] | None = None,
    min_band_tracks: int = 10,
    provenance: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    from cvat_ext import tier1_bridge  # local: bridge imports this module

    caps = {"floating_m": 0.5, "penetration_m": 0.5, "floor_m": 0.25, **(ground_caps or {})}
    ids = [r["id"] for r in rows]
    cal_ids, hold_ids = split_tracks(ids)

    raw = tier1_bridge.run_tier1(
        rows, ego=ego, point_clouds=dict(clouds), job_frames=job_frames, calibration=None,
        raw_cloud_findings=True,
    )
    if not raw.ok:
        raise RuntimeError(f"engine failed during calibration: {raw.error}")

    # per-type, per-calibration-track worst metric
    worst: dict[str, dict[Any, float]] = defaultdict(dict)
    for v in raw.cloud_findings:
        tid = v["track_id"]
        if tid not in cal_ids:
            continue
        m = finding_metric(v["finding_type"], v["measurements"])
        if m is None:
            continue
        worst[v["finding_type"]][tid] = max(m, worst[v["finding_type"]].get(tid, -math.inf))

    n_cal = len(cal_ids)
    filters: dict[str, Any] = {}
    for ftype, (_fn, cap) in CLOUD_METRICS.items():
        vals = list(worst.get(ftype, {}).values())
        thr = _threshold_at_budget(vals, n_cal, budget_frac)
        entry: dict[str, Any] = {
            "min_metric": round(thr, 4),
            "clean_tracks_flagged_before": len(vals),
        }
        if cap is not None and thr > cap:
            entry = {
                "disabled": True,
                "reason": f"calibrated threshold {thr:.2f} exceeds physical cap {cap}; "
                "cannot separate errors from labelling noise on this data",
                "clean_tracks_flagged_before": len(vals),
            }
        filters[ftype] = entry

    # ground ring: per range band, from clean calibration track medians
    by_band: dict[str, list[float]] = defaultdict(list)
    for tid, g in raw.ground_ring.items():
        if tid in cal_ids:
            by_band[band_of(g["range_m"])].append(g["clearance_m"])
    bands: dict[str, Any] = {}
    for band, vals in sorted(by_band.items()):
        pos = [v for v in vals if v > 0]
        neg = [-v for v in vals if v < 0]
        n = len(vals)
        if n < min_band_tracks:
            bands[band] = {
                "floating_m": None, "penetration_m": None, "n_tracks": n,
                "reason": f"only {n} calibration tracks with a ring estimate",
            }
            continue
        fl = max(caps["floor_m"], _threshold_at_budget(pos, n, budget_frac))
        pe = max(caps["floor_m"], _threshold_at_budget(neg, n, budget_frac))
        entry = {
            "floating_m": round(fl, 3) if fl <= caps["floating_m"] else None,
            "penetration_m": round(pe, 3) if pe <= caps["penetration_m"] else None,
            "n_tracks": n,
            "clean_p50_m": round(float(np.median(vals)), 3),
        }
        if entry["floating_m"] is None:
            entry["floating_reason"] = f"calibrated {fl:.2f} m > cap {caps['floating_m']} m"
        if entry["penetration_m"] is None:
            entry["penetration_reason"] = f"calibrated {pe:.2f} m > cap {caps['penetration_m']} m"
        bands[band] = entry

    calib: dict[str, Any] = {
        "version": 1,
        "status": "provisional",
        "created": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
        "provenance": {
            **(provenance or {}),
            "n_tracks": len(ids),
            "n_calibration_tracks": n_cal,
            "n_holdout_tracks": len(hold_ids),
            "budget_frac_per_check": budget_frac,
            "cloud_frames": sorted(int(f) for f in clouds),
            "assumption": "ground truth labels are treated as defect-free",
        },
        "cloud_frames": {"max_frames": len(clouds), "block_len": DEFAULT_BLOCK_LEN},
        "filters": filters,
        "ground_ring": {"bands": bands},
        "missed_objects": {"gate": copy.deepcopy(DEFAULT_DROP_GATE)},
    }
    calib["holdout"] = evaluate_holdout(rows, clouds, ego, job_frames, calib, hold_ids)
    return calib


# ----------------------------------------------------------------------- validation
def _inject(rows: Sequence[Mapping[str, Any]], targets: set[Any], fn: Callable[[list], None]) -> list[dict]:
    out = copy.deepcopy(list(rows))
    for r in out:
        if r["id"] in targets:
            for s in r["shapes"]:
                fn(s["points"])
    return out


def evaluate_holdout(
    rows: Sequence[Mapping[str, Any]],
    clouds: Mapping[int, np.ndarray],
    ego: Any,
    job_frames: range,
    calib: Mapping[str, Any],
    hold_ids: set[Any],
    *,
    n_inject: int = 10,
) -> dict[str, Any]:
    from cvat_ext import tier1_bridge

    def cloud_flagged(res: Any) -> dict[Any, set[str]]:
        out: dict[Any, set[str]] = defaultdict(set)
        for v in res.violations:
            if v.get("cloud_derived") and v["track_id"] is not None:
                out[v["track_id"]].add(v["finding_type"])
        return out

    base = tier1_bridge.run_tier1(rows, ego=ego, point_clouds=dict(clouds), job_frames=job_frames,
                                  calibration=calib)
    base_flags = cloud_flagged(base)
    fp_tracks = sorted(t for t in base_flags if t in hold_ids)
    report: dict[str, Any] = {
        "clean_holdout_tracks": len(hold_ids),
        "clean_holdout_tracks_flagged": len(fp_tracks),
        "clean_holdout_flag_types": sorted({ft for t in fp_tracks for ft in base_flags[t]}),
        "injected": {},
    }

    # candidates: held-out vehicle tracks that have a ground-ring estimate (so ground checks can run)
    veh = sorted(
        r["id"] for r in rows
        if r["id"] in hold_ids and "vehicle" in str(r["label"]).lower() and r["id"] in base.ground_ring
    )
    rng = np.random.default_rng(7)
    picks = list(rng.permutation(veh)[:n_inject]) if veh else []
    picks = [p.item() if hasattr(p, "item") else p for p in picks]

    def _float(m: float) -> Callable[[list], None]:
        def f(pts: list) -> None:
            pts[2] += m
        return f

    def _grow(pct: float) -> Callable[[list], None]:
        def f(pts: list) -> None:
            pts[6] *= 1 + pct
            pts[7] *= 1 + pct
        return f

    def _yaw(deg: float) -> Callable[[list], None]:
        def f(pts: list) -> None:
            pts[5] += math.radians(deg)
        return f

    cases = {
        "float_+0.4m": (_float(0.4), {"GROUND_RING_FLOATING"}),
        "sink_-0.4m": (_float(-0.4), {"GROUND_RING_PENETRATION"}),
        "grow_LW_+25%": (_grow(0.25), {"LOOSE_CUBOID"}),
        "yaw_+12deg": (_yaw(12.0), {"STATIC_YAW_MISALIGNMENT"}),
    }
    # Missed objects: delete held-out, well-observed vehicle tracks and count EXI-MISS candidates
    # within 3 m (world frame) of where a deleted car was during the candidate's frames.
    def _miss(res: Any) -> list[dict]:
        return [v for v in res.violations if v.get("legacy_code") == "EXI-MISS"]

    report["clean_missed_object_candidates"] = len(_miss(base))
    rows_by_id = {r["id"]: r for r in rows}
    if ego is not None and picks:
        kept = [r for r in rows if r["id"] not in set(picks)]
        res = tier1_bridge.run_tier1(kept, ego=ego, point_clouds=dict(clouds),
                                     job_frames=job_frames, calibration=calib)
        found: set[Any] = set()
        cands = _miss(res)
        on_deleted = 0
        for v in cands:
            cw = np.array(v.get("centroid_world_m") or [0, 0, 0], dtype=float)
            hit = False
            for tid in picks:
                for s in rows_by_id[tid]["shapes"]:
                    f = int(s["frame"])
                    if s.get("outside") or not (v["frames"][0] <= f <= v["frames"][-1]):
                        continue
                    ef = ego.get(f)
                    if ef is None:
                        continue
                    gw = ef.pose[:3, :3] @ np.array(s["points"][:3], dtype=float) + ef.pose[:3, 3]
                    if math.hypot(gw[0] - cw[0], gw[1] - cw[1]) < 3.0:
                        found.add(tid)
                        hit = True
                        break
            on_deleted += hit
        report["injected"]["delete_vehicle_tracks"] = {
            "n": len(picks),
            "found": len(found),
            "candidates": len(cands),
            "candidates_on_deleted": on_deleted,
            "note": "deleted tracks are not filtered for point density or cloud-frame visibility",
        }

    for name, (fn, want) in cases.items():
        res = tier1_bridge.run_tier1(
            _inject(rows, set(picks), fn), ego=ego, point_clouds=dict(clouds),
            job_frames=job_frames, calibration=calib,
        )
        flags = cloud_flagged(res)
        exp = [t for t in picks if flags.get(t, set()) & want]
        anyn = [t for t in picks if flags.get(t, set()) - base_flags.get(t, set())]
        report["injected"][name] = {
            "n": len(picks), "caught_expected": len(exp), "caught_any_new": len(anyn),
        }
    return report


# ------------------------------------------------------------------------------- CLI
def load_waymo_extract(root: str | Path) -> tuple[list[dict], dict[int, str], Any, int]:
    """Rows/cloud paths/ego from the Waymo extract used for the CVAT sample tasks."""
    import glob

    from cvat_ext.tier1_bridge import load_ego_poses

    root = Path(root)
    by_id: dict[str, dict[int, list[float]]] = defaultdict(dict)
    labels: dict[str, str] = {}
    n_frames = 0
    for f in sorted(glob.glob(str(root / "annotations" / "*.json"))):
        d = json.loads(Path(f).read_text())
        fi = int(d["cvat_frame_index"])
        n_frames = max(n_frames, fi + 1)
        for b in d["boxes_3d"]:
            by_id[b["id"]][fi] = [*b["center"], 0.0, 0.0, b["heading"], *b["size"]]
            labels[b["id"]] = b["type"].lower()
    rows: list[dict] = []
    for oid, fr in by_id.items():
        fs = sorted(fr)
        shapes = []
        for k, f in enumerate(fs):
            shapes.append({"frame": f, "points": list(fr[f]), "outside": False, "occluded": False})
            nxt = fs[k + 1] if k + 1 < len(fs) else None
            if (nxt is None or nxt != f + 1) and f + 1 < n_frames:
                shapes.append({"frame": f + 1, "points": list(fr[f]), "outside": True, "occluded": False})
        rows.append({"id": oid, "label": labels[oid], "shapes": shapes})
    cloud_paths = {
        f: str(root / "cvat_3d_multicam" / f"sample_{f + 1:03d}" / f"sample_{f + 1:03d}.pcd")
        for f in range(n_frames)
    }
    return rows, cloud_paths, load_ego_poses([root]), n_frames


def main(argv: Sequence[str] | None = None) -> int:
    from cvat_ext.pcd_io import load_pcd_points

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--waymo-extract", required=True)
    ap.add_argument("--out", default=str(_BUNDLED))
    ap.add_argument("--budget", type=float, default=0.01)
    ap.add_argument("--max-frames", type=int, default=DEFAULT_MAX_FRAMES)
    ap.add_argument("--block-len", type=int, default=DEFAULT_BLOCK_LEN)
    a = ap.parse_args(argv)

    rows, paths, ego, n = load_waymo_extract(a.waymo_extract)
    frames = plan_cloud_frames(range(n), max_frames=a.max_frames, block_len=a.block_len)
    clouds = {f: load_pcd_points(paths[f]) for f in frames}
    seg = None
    try:
        seg = json.loads((Path(a.waymo_extract) / "ego_poses.json").read_text()).get("segment_id")
    except (OSError, ValueError):
        pass
    calib = calibrate(
        rows, clouds, ego, range(n), budget_frac=a.budget,
        provenance={"dataset": "waymo_extract", "segment_id": seg, "n_frames": n,
                    "warning": "single segment; thresholds are provisional"},
    )
    calib["cloud_frames"] = {"max_frames": a.max_frames, "block_len": a.block_len}
    Path(a.out).write_text(json.dumps(calib, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"filters": calib["filters"], "ground_ring": calib["ground_ring"],
                      "holdout": calib["holdout"]}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
