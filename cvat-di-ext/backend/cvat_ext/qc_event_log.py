# SPDX-License-Identifier: MIT
"""
Append-only structured JSONL defect & geometry event logger for 3D LiDAR QA/QC.

Files live on the data volume (no DB migration, survive container rebuilds):
  <DATA_ROOT>/cvat_ext/logs/job_<id>/qc_events.jsonl

Each line is a self-contained JSON object carrying:
  timestamp_utc, event_type, job_id, task_id, project_id, stage, actor_role,
  user_id, username, issue_id, defect_code, frame_number, frames_span,
  track_id, shape_id, label_class, metric_delta.
"""

from __future__ import annotations

import collections
import fcntl
import json
import logging
import math
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def log_root() -> Path:
    env = os.environ.get("CVAT_EXT_LOG_ROOT")
    if env:
        return Path(env)
    snap_env = os.environ.get("CVAT_EXT_SNAPSHOT_ROOT")
    if snap_env:
        return Path(snap_env).parent / "logs"
    from django.conf import settings

    return Path(getattr(settings, "DATA_ROOT", "/home/django/data")) / "cvat_ext" / "logs"


def _job_log_file(job_id: int) -> Path:
    return log_root() / f"job_{int(job_id)}" / "qc_events.jsonl"


def append_qc_event(
    job_id: int,
    event_type: str | dict[str, Any] = "qc_event",
    *,
    project_id: int | None = None,
    task_id: int | None = None,
    stage: str | None = None,
    actor_role: str | None = None,
    user_id: int | None = None,
    username: str | None = None,
    actor: str | None = None,
    issue_id: int | None = None,
    defect_code: str | None = None,
    code: str | None = None,
    severity: str | None = None,
    frame_number: int | None = None,
    frame: int | None = None,
    frames_span: list[int] | None = None,
    frames: list[int] | None = None,
    track_id: int | None = None,
    shape_id: int | None = None,
    label_class: str | None = None,
    params: dict[str, Any] | None = None,
    status: str | None = None,
    metric_delta: dict[str, Any] | None = None,
    extra: dict[str, Any] | None = None,
    **kwargs: Any,
) -> dict[str, Any] | None:
    """Appends one structured JSONL event for `job_id`. Never raises into caller."""
    try:
        p = _job_log_file(job_id)
        p.parent.mkdir(parents=True, exist_ok=True)
        payload_dict: dict[str, Any] = {}
        if isinstance(event_type, dict):
            payload_dict = dict(event_type)
            eff_event_type = str(payload_dict.get("event_type") or "qc_event")
        else:
            eff_event_type = str(event_type)

        eff_username = username or actor or payload_dict.get("username") or payload_dict.get("actor")
        eff_user_id = user_id if user_id is not None else payload_dict.get("user_id")
        eff_task_id = task_id if task_id is not None else payload_dict.get("task_id")
        eff_project_id = project_id if project_id is not None else payload_dict.get("project_id")
        eff_stage = stage if stage is not None else payload_dict.get("stage")
        eff_code = defect_code or code or payload_dict.get("defect_code") or payload_dict.get("code")
        eff_frame = (
            frame_number
            if frame_number is not None
            else (frame if frame is not None else payload_dict.get("frame", payload_dict.get("frame_number")))
        )
        eff_frames = frames_span or frames or payload_dict.get("frames_span") or payload_dict.get("frames")
        eff_issue_id = issue_id if issue_id is not None else payload_dict.get("issue_id")
        eff_track_id = track_id if track_id is not None else payload_dict.get("track_id")
        eff_shape_id = shape_id if shape_id is not None else payload_dict.get("shape_id")
        eff_actor_role = actor_role or payload_dict.get("actor_role")
        eff_label = label_class or payload_dict.get("label_class") or payload_dict.get("label")
        eff_delta = metric_delta or payload_dict.get("metric_delta")

        if eff_task_id is None or eff_project_id is None or eff_stage is None:
            try:
                from cvat.apps.engine.models import Job

                job_row = (
                    Job.objects.select_related("segment__task")
                    .only("stage", "segment__task_id", "segment__task__project_id")
                    .filter(id=int(job_id))
                    .first()
                )
                if job_row is not None:
                    raw_stage = getattr(job_row, "stage", None)
                    if eff_stage is None and isinstance(raw_stage, str) and raw_stage:
                        eff_stage = raw_stage
                    seg = getattr(job_row, "segment", None)
                    if seg is not None:
                        raw_tid = getattr(seg, "task_id", None)
                        if (
                            eff_task_id is None
                            and isinstance(raw_tid, int)
                            and not isinstance(raw_tid, bool)
                        ):
                            eff_task_id = raw_tid
                        task_obj = getattr(seg, "task", None)
                        if task_obj is not None:
                            raw_pid = getattr(task_obj, "project_id", None)
                            if (
                                eff_project_id is None
                                and isinstance(raw_pid, int)
                                and not isinstance(raw_pid, bool)
                            ):
                                eff_project_id = raw_pid
            except Exception:
                pass

        entry: dict[str, Any] = {
            "timestamp_utc": now_iso(),
            "event_type": eff_event_type,
            "job_id": int(job_id),
            "task_id": int(eff_task_id) if eff_task_id is not None else None,
            "project_id": int(eff_project_id) if eff_project_id is not None else None,
            "stage": str(eff_stage) if eff_stage is not None else None,
            "actor_role": str(eff_actor_role) if eff_actor_role is not None else None,
            "user_id": int(eff_user_id) if eff_user_id is not None else None,
            "username": str(eff_username) if eff_username is not None else None,
            "issue_id": int(eff_issue_id) if eff_issue_id is not None else None,
            "defect_code": str(eff_code) if eff_code is not None else None,
            "severity": str(severity or payload_dict.get("severity")) if (severity or payload_dict.get("severity")) else None,
            "status": str(status or payload_dict.get("status")) if (status or payload_dict.get("status")) else None,
            "frame_number": int(eff_frame) if eff_frame is not None else None,
            "frames_span": [int(f) for f in eff_frames] if eff_frames else None,
            "track_id": int(eff_track_id) if eff_track_id is not None else None,
            "shape_id": int(eff_shape_id) if eff_shape_id is not None else None,
            "label_class": str(eff_label) if eff_label is not None else None,
            "params": dict(params) if isinstance(params, dict) else None,
            "metric_delta": dict(eff_delta) if isinstance(eff_delta, dict) else None,
        }
        merged_extra: dict[str, Any] = {}
        if isinstance(extra, dict):
            merged_extra.update(extra)
        if kwargs:
            merged_extra.update(kwargs)
        if merged_extra:
            entry["extra"] = merged_extra
        line = json.dumps(entry, separators=(",", ":"), sort_keys=False, allow_nan=False) + "\n"
        with open(p, "a", encoding="utf-8") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            try:
                fh.write(line)
                fh.flush()
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        _forward_to_analytics(entry)
        return entry
    except Exception:
        log.exception("Failed to append QC event for job %s", job_id)
        return None


ANALYTICS_SCOPE_PREFIX = "qc:"


def analytics_enabled() -> bool:
    raw = os.environ.get("CVAT_EXT_QC_ANALYTICS", "true").strip().lower()
    return raw not in ("0", "false", "no", "off")


def _entry_timestamp(entry: dict[str, Any]) -> float:
    """Epoch seconds of the entry's own `timestamp_utc` (so backfill keeps original times)."""
    try:
        parsed = datetime.fromisoformat(str(entry.get("timestamp_utc")))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.timestamp()
    except (TypeError, ValueError):
        return datetime.now(timezone.utc).timestamp()


def build_analytics_event(entry: dict[str, Any]) -> dict[str, Any]:
    """Maps one JSONL QC entry onto CVAT's ClickHouse `events` columns.

    scope    -> "qc:<event_type>"
    obj_name -> defect code, obj_id -> issue id, obj_val -> actor role
    duration -> dwell time in ms (inspection telemetry only)
    payload  -> the full QC entry as JSON (stage, severity, frames, metric_delta, ...)
    """
    event: dict[str, Any] = {
        "scope": f"{ANALYTICS_SCOPE_PREFIX}{entry.get('event_type') or 'qc_event'}",
        "source": "server",
        "timestamp": str(_entry_timestamp(entry)),
        "job_id": entry.get("job_id"),
        "task_id": entry.get("task_id"),
        "project_id": entry.get("project_id"),
        "user_id": entry.get("user_id"),
        "user_name": entry.get("username"),
        "obj_name": entry.get("defect_code"),
        "obj_id": entry.get("issue_id"),
        "obj_val": entry.get("actor_role"),
    }
    params = entry.get("params")
    dwell = params.get("dwell_ms") if isinstance(params, dict) else None
    if (
        isinstance(dwell, (int, float))
        and not isinstance(dwell, bool)
        and math.isfinite(float(dwell))
        and dwell >= 0
    ):
        event["duration"] = min(int(dwell), 2**32 - 1)
    event = {k: v for k, v in event.items() if v is not None}
    event["payload"] = json.dumps(entry, separators=(",", ":"), default=str)
    return event


def _forward_to_analytics(entry: dict[str, Any]) -> None:
    """Ships the QC event to Vector -> ClickHouse (Grafana, /api/events). Never raises."""
    if not analytics_enabled():
        return
    try:
        from cvat.apps.engine.log import vlogger

        vlogger.info(json.dumps(build_analytics_event(entry), separators=(",", ":")))
    except Exception:
        log.debug("QC analytics forwarding failed for job %s", entry.get("job_id"), exc_info=True)


def read_qc_events(job_id: int, *, limit: int = 500) -> list[dict[str, Any]]:
    """Reads up to the last `limit` structured JSONL events for `job_id`."""
    p = _job_log_file(job_id)
    if not p.is_file():
        return []
    out: list[dict[str, Any]] = []
    try:
        with open(p, "r", encoding="utf-8") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_SH)
            try:
                non_empty = (line.strip() for line in fh if line.strip())
                tail_lines = (
                    collections.deque(non_empty, maxlen=limit)
                    if limit > 0
                    else list(non_empty)
                )
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        for raw in tail_lines:
            try:
                obj = json.loads(raw)
                if isinstance(obj, dict):
                    out.append(obj)
            except ValueError:
                continue
    except OSError:
        return []
    return out
