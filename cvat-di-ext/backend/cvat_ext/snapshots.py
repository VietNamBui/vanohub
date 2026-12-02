# SPDX-License-Identifier: MIT
"""
Job annotation snapshots along the lifecycle (P-004 S0 -> S1 -> S2 -> S3), stored as files.

  S0  pre-labels: captured just before the first annotation write to a job that already has
      annotations (pre-labels come pre-packaged, so that is the last moment the database still
      holds them untouched). Uploading pre-labels into an empty job does not trigger it.
      Write-once: never overwritten automatically.
  S1  annotator submission: captured on initial annotator submission to L1 QC (preserved across
      rework rounds in the 5-tier pipeline so S1 -> S2 measures L1 review impact).
  S2  post-L1 QC: captured when L1 QC certifies the job to L2 QC (preserved
      across L2 rework rounds so S2 -> S3 measures L1 -> L2 escape rate).
  S3  post-L2 QC: captured when L2 QC / Dept Head completes final acceptance (latest wins).

Files live on the data volume (survive image rebuilds):
  <DATA_ROOT>/cvat_ext/snapshots/job_<id>/<stage>.json
Content: geometry, label, and attributes of every cuboid track (keyframes) and standalone cuboid shape.

Capture never raises into the request that triggered it: failures are logged.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

STAGES = ("S0", "S1", "S2", "S3")
# Auxiliary snapshot outside the S0..S3 lineage (not listed, not used by outcome metrics):
#   S1_LATEST  the annotator's MOST RECENT submission, overwritten on every submit. S1 is kept
#              from the first submission, so S1 -> S2 mixes later annotator rework with L1 edits;
#              S1_LATEST -> S2 isolates what L1 itself changed (shown to L2 / Dept Head).
LATEST_SUBMISSION_STAGE = "S1_LATEST"
AUX_STAGES = (LATEST_SUBMISSION_STAGE,)
JOB_STAGE_ACTOR_ATTR = "_cvat_ext_job_stage_actor"
JOB_STAGE_ACTOR_ROLE_ATTR = "_cvat_ext_job_stage_actor_role"
JOB_TRANSITION_ACTION_ATTR = "_cvat_ext_transition_action"
JOB_PIPELINE_STEP_TRANSITION_ATTR = "_cvat_ext_pipeline_step_transition"


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def to_iso(dt: Any) -> str:
    if dt is None:
        return ""
    if getattr(dt, "tzinfo", None) is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat(timespec="microseconds")


def snapshot_root() -> Path:
    env = os.environ.get("CVAT_EXT_SNAPSHOT_ROOT")
    if env:
        return Path(env)
    from django.conf import settings

    return Path(getattr(settings, "DATA_ROOT", "/home/django/data")) / "cvat_ext" / "snapshots"


def _job_dir(job_id: int) -> Path:
    return snapshot_root() / f"job_{int(job_id)}"


def rows_digest(rows: list[dict[str, Any]]) -> str:
    canon = json.dumps(rows, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()


def read_snapshot(job_id: int, stage: str) -> dict[str, Any] | None:
    p = _job_dir(job_id) / f"{stage}.json"
    if not p.is_file():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        log.warning("snapshot %s unreadable", p)
        return None
    if not isinstance(data, dict):
        log.warning("snapshot %s is not a JSON object; ignoring it", p)
        return None
    if data.get("sha256") != rows_digest(data.get("rows") or []):
        log.warning("snapshot %s failed its integrity check; ignoring it", p)
        return None
    return data


def delete_snapshot(job_id: int, stage: str) -> bool:
    if stage not in STAGES and stage not in AUX_STAGES:
        return False
    p = _job_dir(job_id) / f"{stage}.json"
    try:
        if p.is_file():
            p.unlink()
            return True
    except OSError:
        log.warning("failed deleting stale snapshot %s", p, exc_info=True)
    return False


def list_snapshots(job_id: int) -> dict[str, dict[str, Any]]:
    out = {}
    for st in STAGES:
        snap = read_snapshot(job_id, st)
        if snap is not None:
            out[st] = snap
    return out


def write_snapshot(
    job_id: int, stage: str, rows: list[dict[str, Any]], meta: dict[str, Any], *, overwrite: bool
) -> dict[str, Any] | None:
    if stage not in STAGES and stage not in AUX_STAGES:
        raise ValueError(f"unknown stage {stage!r}")
    d = _job_dir(job_id)
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"{stage}.json"
    if p.exists() and not overwrite:
        return None
    payload = {
        "job_id": int(job_id),
        "stage": stage,
        "captured_at": now_iso(),
        **meta,
        "n_tracks": sum(1 for r in rows if r.get("kind") == "track"),
        "n_shapes": sum(1 for r in rows if r.get("kind") == "shape"),
        "sha256": rows_digest(rows),
        "rows": rows,
    }
    fd, tmp = tempfile.mkstemp(dir=d, prefix=f".{stage}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, separators=(",", ":"))
        if not overwrite:
            # write-once: link fails if another request created it meanwhile
            try:
                os.link(tmp, p)
            except FileExistsError:
                return None
        else:
            os.replace(tmp, p)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return payload


def _extract_attr_map(obj: Any) -> dict[str, str]:
    attrs_rel = getattr(obj, "attributes", None)
    if attrs_rel is None or not hasattr(attrs_rel, "all"):
        return {}
    out: dict[str, str] = {}
    for a in attrs_rel.all():
        spec = getattr(a, "spec", None)
        name = getattr(spec, "name", None) if spec is not None else None
        if name:
            out[str(name).strip().lower()] = str(getattr(a, "value", "")).strip()
    return dict(sorted(out.items()))


def job_rows(job: Any) -> list[dict[str, Any]]:
    """Cuboid tracks and standalone cuboid shapes of a job, in the bridge's row format."""
    from cvat.apps.engine.models import LabeledShape, LabeledTrack, ShapeType

    rows: list[dict[str, Any]] = []
    for trk in (
        LabeledTrack.objects.filter(job=job)
        .select_related("label")
        .prefetch_related("shapes", "attributes__spec", "shapes__attributes__spec")
        .order_by("id")
    ):
        shapes: list[dict[str, Any]] = []
        for s in sorted(trk.shapes.all(), key=lambda x: int(x.frame)):
            if getattr(s, "type", ShapeType.CUBOID) != ShapeType.CUBOID:
                continue
            pts_raw = list(s.points or ())
            if len(pts_raw) < 9 and not bool(s.outside):
                continue
            pts_norm = [
                (float(v) if math.isfinite(float(v)) else 0.0)
                for v in (pts_raw[:9] if len(pts_raw) >= 9 else (pts_raw + [0.0] * (9 - len(pts_raw))))
            ]
            sh_row: dict[str, Any] = {
                "frame": int(s.frame),
                "points": pts_norm,
                "outside": bool(s.outside),
                "occluded": bool(s.occluded),
            }
            s_attrs = _extract_attr_dict_if_any(s)
            if s_attrs:
                sh_row["attributes"] = s_attrs
            shapes.append(sh_row)
        if shapes:
            trk_row: dict[str, Any] = {
                "kind": "track",
                "id": int(trk.id),
                "label": trk.label.name if trk.label else "unknown",
                "shapes": shapes,
            }
            t_attrs = _extract_attr_dict_if_any(trk)
            if t_attrs:
                trk_row["attributes"] = t_attrs
            rows.append(trk_row)
    for shp in (
        LabeledShape.objects.filter(job=job, type=ShapeType.CUBOID)
        .select_related("label")
        .prefetch_related("attributes__spec")
        .order_by("id")
    ):
        if len(shp.points) < 9 or bool(getattr(shp, "outside", False)):
            continue
        shp_row: dict[str, Any] = {
            "kind": "shape",
            "id": f"s{int(shp.id)}",
            "label": shp.label.name if shp.label else "unknown",
            "shapes": [
                {
                    "frame": int(shp.frame),
                    "points": [
                        (float(v) if math.isfinite(float(v)) else 0.0)
                        for v in list(shp.points)[:9]
                    ],
                    "outside": False,
                    "occluded": bool(shp.occluded),
                }
            ],
        }
        shp_attrs = _extract_attr_dict_if_any(shp)
        if shp_attrs:
            shp_row["attributes"] = shp_attrs
        rows.append(shp_row)
    return rows


def _extract_attr_dict_if_any(obj: Any) -> dict[str, str]:
    return _extract_attr_map(obj)


def capture(job: Any, stage: str, *, trigger: str, user: Any = None, overwrite: bool) -> dict[str, Any] | None:
    rows = job_rows(job)
    return write_snapshot(
        int(job.id),
        stage,
        rows,
        {
            "trigger": trigger,
            "user": getattr(user, "username", None),
            "job_stage": str(getattr(job, "stage", "")),
            "job_state": str(getattr(job, "state", "")),
        },
        overwrite=overwrite,
    )


def ensure_s0_before_write(job_id: int, user: Any = None, *, allow_in_pre_qc: bool = False) -> bool:
    """Called before an annotation write (or on Pre-QC -> Annotator release).
    Captures S0 once if the job already has cuboids, skipping multi-chunk uploads while in `pre_qc`.
    """
    try:
        if (_job_dir(job_id) / "S0.json").exists():
            return False
        from cvat.apps.engine.models import Job, LabeledShape, LabeledTrack

        job = Job.objects.filter(id=int(job_id)).first()
        if job is None:
            return False
        if not allow_in_pre_qc:
            try:
                from cvat_ext.job_roster import get_job_pipeline_step

                if get_job_pipeline_step(job) == "pre_qc":
                    return False  # multi-chunk prelabel import still in progress during pre_qc
            except Exception:
                pass
        if not (LabeledTrack.objects.filter(job=job).exists() or LabeledShape.objects.filter(job=job).exists()):
            return False  # pre-labels are being loaded into an empty job; wait for the next write
        trig = "pre_qc_release" if allow_in_pre_qc else "before_first_edit"
        return capture(job, "S0", trigger=trig, user=user, overwrite=False) is not None
    except Exception:  # never break the user's save
        log.exception("S0 snapshot capture failed for job %s", job_id)
        return False


def capture_safely(job: Any, stage: str, *, trigger: str, user: Any = None) -> None:
    try:
        capture(job, stage, trigger=trigger, user=user, overwrite=True)
    except Exception:
        log.exception("%s snapshot capture failed for job %s", stage, getattr(job, "id", "?"))
