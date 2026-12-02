# SPDX-License-Identifier: MIT
# pyright: reportMissingImports=false, reportMissingModuleSource=false
"""
ClickHouse-backed activity analytics for the in-app QC dashboard.

Reads CVAT's stock `events` table (the one Vector fills and Grafana / `/api/events` read):
  * stock events, e.g. `send:working_time` (duration in ms)
  * QC events forwarded by `qc_event_log` under the `qc:<event_type>` scope

Also provides a one-off backfill of historical `qc_events.jsonl` rows.
"""

from __future__ import annotations

import collections
import json
import logging
from collections.abc import Iterable
from datetime import datetime, timedelta, timezone
from typing import Any

from cvat_ext.qc_event_log import ANALYTICS_SCOPE_PREFIX, build_analytics_event, log_root

log = logging.getLogger(__name__)

GRAFANA_HOME_URL = "/analytics"
GRAFANA_ALL_EVENTS_URL = "/analytics/d/EIGSTDAVz/all-events"
MAX_WINDOW_DAYS = 90
DEFAULT_WINDOW_DAYS = 7

_SCOPE_FILTER = "(task_id IN {tasks:Array(UInt64)} OR job_id IN {jobs:Array(UInt64)})"
_BASE_WHERE = f"timestamp >= {{since:DateTime64(3)}} AND {_SCOPE_FILTER}"
_QC_LIKE = f"{ANALYTICS_SCOPE_PREFIX}%"


def _client() -> Any:
    import clickhouse_connect
    from django.conf import settings

    conf = settings.CLICKHOUSE["events"]
    return clickhouse_connect.get_client(
        host=conf["HOST"],
        database=conf["NAME"],
        port=conf["PORT"],
        username=conf["USER"],
        password=conf["PASSWORD"],
    )


def _strip_scope(scope: Any) -> str:
    text = str(scope or "")
    return text[len(ANALYTICS_SCOPE_PREFIX) :] if text.startswith(ANALYTICS_SCOPE_PREFIX) else text


def _iso(val: Any) -> str | None:
    if isinstance(val, datetime):
        if val.tzinfo is None:
            val = val.replace(tzinfo=timezone.utc)
        return val.isoformat()
    return str(val) if val is not None else None


def empty_activity(window_days: int, *, reason: str | None = None) -> dict[str, Any]:
    return {
        "available": reason is None,
        "reason": reason,
        "window_days": window_days,
        "totals": {
            "qc_events": 0,
            "stock_events": 0,
            "working_time_ms": 0,
            "active_users": 0,
            "submissions": 0,
            "rework_returns": 0,
        },
        "qc_events_by_type": [],
        "timeline": [],
        "users": [],
        "tasks": [],
        "defect_codes": [],
        "grafana": {"home_url": GRAFANA_HOME_URL, "all_events_url": GRAFANA_ALL_EVENTS_URL},
    }


def fetch_activity(
    task_ids: Iterable[int],
    job_ids: Iterable[int] = (),
    *,
    days: int = DEFAULT_WINDOW_DAYS,
    client: Any | None = None,
) -> dict[str, Any]:
    """Aggregates ClickHouse events for the given task/job scope over the last `days` days.

    Never raises: when ClickHouse is unreachable the payload has `available: False`.
    """
    days = max(1, min(MAX_WINDOW_DAYS, int(days)))
    tasks = sorted({int(t) for t in task_ids})
    jobs = sorted({int(j) for j in job_ids})
    out = empty_activity(days)
    if not tasks and not jobs:
        return out

    params: dict[str, Any] = {
        "tasks": tasks,
        "jobs": jobs,
        "since": datetime.now(timezone.utc) - timedelta(days=days),
        "qc": _QC_LIKE,
    }
    own_client = client is None
    try:
        ch = _client() if own_client else client
    except Exception as exc:
        log.warning("QC analytics: ClickHouse is unavailable: %s", exc)
        return empty_activity(days, reason="ClickHouse is unavailable")

    try:
        row = ch.query(
            f"""
            SELECT
                countIf(scope LIKE {{qc:String}}),
                countIf(scope NOT LIKE {{qc:String}}),
                sumIf(duration, scope = 'send:working_time'),
                uniqExactIf(user_id, user_id IS NOT NULL),
                countIf(scope = 'qc:job_submitted'),
                countIf(scope = 'qc:job_returned_for_rework')
            FROM events WHERE {_BASE_WHERE}
            """,
            parameters=params,
        ).result_rows[0]
        out["totals"] = {
            "qc_events": int(row[0] or 0),
            "stock_events": int(row[1] or 0),
            "working_time_ms": int(row[2] or 0),
            "active_users": int(row[3] or 0),
            "submissions": int(row[4] or 0),
            "rework_returns": int(row[5] or 0),
        }

        out["qc_events_by_type"] = [
            {"event_type": _strip_scope(r[0]), "count": int(r[1])}
            for r in ch.query(
                f"""
                SELECT scope, count() AS c FROM events
                WHERE {_BASE_WHERE} AND scope LIKE {{qc:String}}
                GROUP BY scope ORDER BY c DESC LIMIT 30
                """,
                parameters=params,
            ).result_rows
        ]

        out["timeline"] = [
            {
                "date": str(r[0]),
                "qc_events": int(r[1] or 0),
                "working_time_ms": int(r[2] or 0),
            }
            for r in ch.query(
                f"""
                SELECT toDate(timestamp) AS d,
                       countIf(scope LIKE {{qc:String}}),
                       sumIf(duration, scope = 'send:working_time')
                FROM events WHERE {_BASE_WHERE}
                GROUP BY d ORDER BY d ASC
                """,
                parameters=params,
            ).result_rows
        ]

        out["users"] = [
            {
                "user_id": int(r[0]),
                "username": r[1] or None,
                "qc_role": r[2] or None,
                "working_time_ms": int(r[3] or 0),
                "qc_events": int(r[4] or 0),
                "issues_raised": int(r[5] or 0),
                "last_activity": _iso(r[6]),
            }
            for r in ch.query(
                f"""
                SELECT user_id,
                       anyIf(user_name, user_name IS NOT NULL),
                       anyLastIf(obj_val, scope LIKE {{qc:String}} AND obj_val IS NOT NULL),
                       sumIf(duration, scope = 'send:working_time') AS wt,
                       countIf(scope LIKE {{qc:String}}) AS qc,
                       countIf(scope IN ('qc:issue_created', 'qc:preqc_ingest')),
                       max(timestamp)
                FROM events WHERE {_BASE_WHERE} AND user_id IS NOT NULL
                GROUP BY user_id ORDER BY wt DESC, qc DESC LIMIT 50
                """,
                parameters=params,
            ).result_rows
        ]

        out["tasks"] = [
            {
                "task_id": int(r[0]),
                "working_time_ms": int(r[1] or 0),
                "qc_events": int(r[2] or 0),
                "submissions": int(r[3] or 0),
                "rework_returns": int(r[4] or 0),
                "active_users": int(r[5] or 0),
            }
            for r in ch.query(
                f"""
                SELECT task_id,
                       sumIf(duration, scope = 'send:working_time') AS wt,
                       countIf(scope LIKE {{qc:String}}) AS qc,
                       countIf(scope = 'qc:job_submitted'),
                       countIf(scope = 'qc:job_returned_for_rework'),
                       uniqExactIf(user_id, user_id IS NOT NULL)
                FROM events WHERE {_BASE_WHERE} AND task_id IS NOT NULL
                GROUP BY task_id ORDER BY wt DESC, qc DESC LIMIT 100
                """,
                parameters=params,
            ).result_rows
        ]

        out["defect_codes"] = [
            {"code": str(r[0]), "count": int(r[1])}
            for r in ch.query(
                f"""
                SELECT obj_name, count() AS c FROM events
                WHERE {_BASE_WHERE} AND scope LIKE {{qc:String}}
                  AND obj_name IS NOT NULL AND obj_name != ''
                GROUP BY obj_name ORDER BY c DESC LIMIT 15
                """,
                parameters=params,
            ).result_rows
        ]
    except Exception as exc:
        log.warning("QC analytics: ClickHouse query failed: %s", exc)
        return empty_activity(days, reason="ClickHouse query failed")
    finally:
        if own_client:
            try:
                ch.close()
            except Exception:
                pass
    return out


_INSERT_COLUMNS = (
    "scope",
    "source",
    "timestamp",
    "job_id",
    "task_id",
    "project_id",
    "user_id",
    "user_name",
    "obj_name",
    "obj_id",
    "obj_val",
    "duration",
    "payload",
)


def _event_row(event: dict[str, Any]) -> list[Any]:
    from datetime import timedelta

    raw_ts = float(event["timestamp"])
    ts = datetime.fromtimestamp(raw_ts, tz=timezone.utc)
    ms_rem = ts.microsecond % 1000
    base_us = ts.microsecond - ms_rem
    if ms_rem >= 500:
        ts = ts.replace(microsecond=base_us) + timedelta(milliseconds=1)
    else:
        ts = ts.replace(microsecond=base_us)
    row = [event.get(col) for col in _INSERT_COLUMNS]
    row[_INSERT_COLUMNS.index("timestamp")] = ts
    dur = int(event.get("duration") or 0)
    row[_INSERT_COLUMNS.index("duration")] = max(0, min(dur, 2**32 - 1))
    return row


def backfill_jsonl(*, dry_run: bool = False, client: Any | None = None) -> dict[str, int]:
    """Copies historical `qc_events.jsonl` rows into ClickHouse. Idempotent: rows whose
    (job, scope, millisecond timestamp) already exist are skipped, one for one."""
    stats = {"jobs": 0, "read": 0, "inserted": 0, "skipped": 0}
    root = log_root()
    if not root.is_dir():
        return stats
    ch = client if client is not None else _client()
    try:
        for job_dir in sorted(root.glob("job_*")):
            log_file = job_dir / "qc_events.jsonl"
            if not log_file.is_file() or not job_dir.name[4:].isdigit():
                continue
            job_id = int(job_dir.name[4:])
            stats["jobs"] += 1
            existing = collections.Counter(
                (str(r[0]), _iso(r[1]))
                for r in ch.query(
                    "SELECT scope, timestamp FROM events "
                    "WHERE job_id = {job:UInt64} AND scope LIKE {qc:String}",
                    parameters={"job": job_id, "qc": _QC_LIKE},
                ).result_rows
            )
            rows: list[list[Any]] = []
            with open(log_file, "r", encoding="utf-8") as fh:
                for raw in fh:
                    raw = raw.strip()
                    if not raw:
                        continue
                    try:
                        entry = json.loads(raw)
                    except ValueError:
                        continue
                    if not isinstance(entry, dict):
                        continue
                    stats["read"] += 1
                    entry.setdefault("job_id", job_id)
                    row = _event_row(build_analytics_event(entry))
                    key = (str(row[0]), _iso(row[2]))
                    if existing[key] > 0:
                        existing[key] -= 1
                        stats["skipped"] += 1
                        continue
                    rows.append(row)
            if rows and not dry_run:
                ch.insert("events", rows, column_names=list(_INSERT_COLUMNS))
            stats["inserted"] += len(rows)
    finally:
        if client is None:
            try:
                ch.close()
            except Exception:
                pass
    return stats
