# SPDX-License-Identifier: MIT
# pyright: reportMissingImports=false, reportMissingModuleSource=false
"""Custom Pre-labelling & Automated QA tool registry, execution engine (sync + async callback),
and outbound pipeline stage-transition webhooks.

Role matrix:
  - Configure custom tools & webhooks: `dept_head` only.
  - Execute built-in & custom tools:   `l1_qc`, `l2_qc`, `dept_head`.

Persistence lives on `<DATA_ROOT>/cvat_ext_integrations.json` (serialized with `fcntl.flock`,
overrideable via `CVAT_EXT_INTEGRATIONS_FILE` or `settings.CVAT_EXT_INTEGRATIONS_FILE`, with an
in-memory fallback for DB-less unit tests).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
import concurrent.futures
from datetime import datetime, timezone
import fcntl
import hashlib
import hmac
import ipaddress
import json
import logging
import math
import os
from pathlib import Path
import re
import time
from typing import Any
import urllib.error
import urllib.parse
import urllib.request
import uuid

from django.conf import settings
from django.db import transaction
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError

from cvat_ext.defect_matrix import canonical_sub_key
from cvat_ext.issue_category import ensure_issue_category_meta
from cvat_ext.issue_domain import (
    ISSUE_PREFIX_RE,
    NOT_AN_ISSUE_MARKER,
    PRELABEL_FP_MARKER,
    REOPENED_MARKER,
    RESOLVED_MARKER,
    decode_3d_binding,
    encode_3d_position,
    format_frames_tag,
    format_params_tag,
)
from cvat_ext.issue_gate import get_configured_taxonomy, get_issue_resolution_status
from cvat_ext.qc_event_log import append_qc_event
from cvat_ext.snapshots import capture as capture_snapshot
from cvat_ext.snapshots import job_rows, read_snapshot

log = logging.getLogger(__name__)

TOOL_EXECUTOR_ROLES: tuple[str, ...] = ("l1_qc", "l2_qc", "dept_head")
INTEGRATION_MANAGER_ROLES: tuple[str, ...] = ("dept_head",)

VALID_TOOL_TYPES: tuple[str, ...] = ("qa", "prelabel", "both")
VALID_SCOPES: tuple[str, ...] = ("global", "task")

STAGE_WEBHOOK_EVENTS: tuple[str, ...] = (
    "stage.released",
    "stage.submitted",
    "stage.approved",
    "stage.rejected",
    "stage.returned",
    "stage.escalated",
    "stage.completed",
)
ALL_WEBHOOK_EVENTS: tuple[str, ...] = (*STAGE_WEBHOOK_EVENTS, "stage.*")

RESERVED_TOOL_SLUGS: frozenset[str] = frozenset(
    {
        "auto",
        "preqc",
        "preqc_external",
        "gt",
        "manual",
        "clarification",
        "system",
    }
)
_SLUG_RE = re.compile(r"^[a-z][a-z0-9_-]{1,31}$")
_FORBIDDEN_HEADER_NAMES: frozenset[str] = frozenset(
    {
        "host",
        "content-length",
        "transfer-encoding",
        "connection",
    }
)

MAX_ASYNC_RUN_HISTORY = 300
DEFAULT_CALLBACK_TTL_SEC = 3600
_SEVERITY_RANK: dict[str, int] = {"minor": 0, "major": 1, "critical": 2}

_WEBHOOK_EXECUTOR = concurrent.futures.ThreadPoolExecutor(
    max_workers=4, thread_name_prefix="cvat-ext-webhook"
)
_MEMORY_STORE: dict[str, dict[str, Any]] = {}
_FALLBACK_SIGNING_SECRET = uuid.uuid4().hex


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _empty_store() -> dict[str, Any]:
    return {
        "tools": {},
        "webhooks": {},
        "task_overrides": {},
        "async_runs": {},
    }


def _integrations_store_path() -> Path | None:
    env_override = os.environ.get("CVAT_EXT_INTEGRATIONS_FILE")
    if env_override:
        return Path(env_override)
    cfg_override = getattr(settings, "CVAT_EXT_INTEGRATIONS_FILE", None)
    if cfg_override:
        return Path(str(cfg_override))
    data_root = getattr(settings, "DATA_ROOT", None)
    if data_root:
        root_path = Path(str(data_root))
        if root_path.exists() or str(data_root) != "/home/django/data":
            return root_path / "cvat_ext_integrations.json"
    return None


def _memory_bucket_key() -> str:
    path = _integrations_store_path()
    return str(path) if path is not None else "__memory__"


def clear_integrations_cache() -> None:
    """Clears in-memory store (used by DB-less unit tests)."""
    _MEMORY_STORE.clear()


def _ensure_store_shape(raw: Any) -> dict[str, Any]:
    store = dict(raw) if isinstance(raw, Mapping) else {}
    for key in ("tools", "webhooks", "task_overrides", "async_runs"):
        if not isinstance(store.get(key), dict):
            store[key] = {}
    return store


def _read_store() -> dict[str, Any]:
    path = _integrations_store_path()
    if path is not None and path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            return _ensure_store_shape(loaded)
        except (OSError, ValueError):
            return _empty_store()
    if path is None:
        key = _memory_bucket_key()
        if key not in _MEMORY_STORE:
            _MEMORY_STORE[key] = _empty_store()
        return json.loads(json.dumps(_MEMORY_STORE[key]))
    return _empty_store()


def _atomic_update_store(mutator: Callable[[dict[str, Any]], Any]) -> Any:
    path = _integrations_store_path()
    if path is None:
        key = _memory_bucket_key()
        if key not in _MEMORY_STORE:
            _MEMORY_STORE[key] = _empty_store()
        store = _ensure_store_shape(_MEMORY_STORE[key])
        res = mutator(store)
        _MEMORY_STORE[key] = store
        return res

    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_suffix(".json.lock")
    with open(lock_path, "a+", encoding="utf-8") as lock_fh:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
        try:
            store = _empty_store()
            if path.is_file():
                try:
                    store = _ensure_store_shape(json.loads(path.read_text(encoding="utf-8")))
                except ValueError:
                    store = _empty_store()
            result = mutator(store)
            tmp_path = path.with_name(f"{path.name}.{os.getpid()}.tmp")
            tmp_path.write_text(
                json.dumps(store, indent=2, sort_keys=True),
                encoding="utf-8",
            )
            os.replace(tmp_path, path)
            return result
        finally:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)


def _validate_http_url(raw_url: Any, *, field_name: str = "url") -> str:
    url = str(raw_url or "").strip()
    if not url:
        raise ValidationError(f"{field_name} is required")
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc or not parsed.hostname:
        raise ValidationError(f"{field_name} must be a valid http:// or https:// URL")
    if not bool(getattr(settings, "CVAT_EXT_ALLOW_PRIVATE_WEBHOOK_URLS", True)):
        try:
            ip = ipaddress.ip_address(parsed.hostname)
            if ip.is_loopback or ip.is_private or ip.is_link_local:
                raise ValidationError(f"{field_name} targets a restricted private/loopback address")
        except ValueError as exc:
            if isinstance(exc, ValidationError):
                raise
            if parsed.hostname.lower() in ("localhost", "127.0.0.1", "::1"):
                raise ValidationError(f"{field_name} targets a restricted localhost address")
    return url


def _sanitize_headers(raw_headers: Any) -> dict[str, str]:
    if not raw_headers:
        return {}
    if not isinstance(raw_headers, Mapping):
        raise ValidationError("headers must be a JSON object of string header names and values")
    out: dict[str, str] = {}
    for raw_k, raw_v in raw_headers.items():
        k = str(raw_k or "").strip()
        v = str(raw_v or "").strip()
        if not k or not v:
            continue
        if any(ch in k or ch in v for ch in ("\r", "\n", "\x00")):
            raise ValidationError(f"Invalid header characters in {k!r}")
        if k.lower() in _FORBIDDEN_HEADER_NAMES:
            continue
        out[k[:80]] = v[:512]
    return out


def _normalize_task_ids(raw_ids: Any) -> list[int]:
    if raw_ids is None or raw_ids == "":
        return []
    items: Sequence[Any]
    if isinstance(raw_ids, str):
        items = [tok.strip() for tok in raw_ids.split(",") if tok.strip()]
    elif isinstance(raw_ids, Sequence):
        items = raw_ids
    else:
        raise ValidationError("task_ids must be a list of positive integers")
    parsed: set[int] = set()
    for item in items:
        if isinstance(item, bool):
            continue
        try:
            tid = int(item)
        except (TypeError, ValueError) as exc:
            raise ValidationError(f"Invalid task ID: {item!r}") from exc
        if tid > 0:
            parsed.add(tid)
    return sorted(parsed)


def _normalize_slug(raw_slug: Any, *, fallback_name: str = "") -> str:
    candidate = str(raw_slug or "").strip().lower()
    if not candidate and fallback_name:
        candidate = re.sub(r"[^a-z0-9_-]+", "_", fallback_name.strip().lower()).strip("_-")
        if candidate and not candidate[0].isalpha():
            candidate = f"t_{candidate}"
        candidate = candidate[:32]
    if not _SLUG_RE.match(candidate):
        raise ValidationError(
            "Tool slug must match ^[a-z][a-z0-9_-]{1,31}$ (lowercase letters, digits, '_' or '-')"
        )
    if candidate in RESERVED_TOOL_SLUGS:
        raise ValidationError(f"Tool slug {candidate!r} is reserved by built-in QC rules")
    return candidate


def mask_tool_public(
    tool: Mapping[str, Any],
    *,
    disabled_ids: set[str] | None = None,
) -> dict[str, Any]:
    tid = str(tool.get("id") or "")
    enabled = bool(tool.get("enabled", True))
    task_disabled = bool(disabled_ids and tid in disabled_ids)
    return {
        "id": tid,
        "name": str(tool.get("name") or ""),
        "slug": str(tool.get("slug") or ""),
        "description": str(tool.get("description") or ""),
        "tool_type": str(tool.get("tool_type") or "qa"),
        "endpoint_url": str(tool.get("endpoint_url") or ""),
        "scope": str(tool.get("scope") or "global"),
        "task_ids": list(tool.get("task_ids") or []),
        "timeout_sec": int(tool.get("timeout_sec") or 30),
        "replace_annotations": bool(tool.get("replace_annotations", False)),
        "capture_s0": bool(tool.get("capture_s0", True)),
        "enabled": enabled,
        "task_disabled": task_disabled,
        "effective_enabled": enabled and not task_disabled,
        "has_secret": bool(tool.get("secret")),
        "has_bearer_token": bool(tool.get("bearer_token")),
        "headers": dict(tool.get("headers") or {}),
        "created_by": tool.get("created_by"),
        "updated_at": tool.get("updated_at"),
        "last_run_at": tool.get("last_run_at"),
        "last_run_status": tool.get("last_run_status"),
        "last_run_summary": tool.get("last_run_summary"),
    }


def mask_webhook_public(
    webhook: Mapping[str, Any],
    *,
    disabled_ids: set[str] | None = None,
) -> dict[str, Any]:
    wid = str(webhook.get("id") or "")
    enabled = bool(webhook.get("enabled", True))
    task_disabled = bool(disabled_ids and wid in disabled_ids)
    return {
        "id": wid,
        "name": str(webhook.get("name") or ""),
        "target_url": str(webhook.get("target_url") or ""),
        "events": list(webhook.get("events") or STAGE_WEBHOOK_EVENTS),
        "scope": str(webhook.get("scope") or "global"),
        "task_ids": list(webhook.get("task_ids") or []),
        "timeout_sec": int(webhook.get("timeout_sec") or 10),
        "enabled": enabled,
        "task_disabled": task_disabled,
        "effective_enabled": enabled and not task_disabled,
        "has_secret": bool(webhook.get("secret")),
        "headers": dict(webhook.get("headers") or {}),
        "created_by": webhook.get("created_by"),
        "updated_at": webhook.get("updated_at"),
        "last_delivered_at": webhook.get("last_delivered_at"),
        "last_status_code": webhook.get("last_status_code"),
        "last_error": webhook.get("last_error"),
        "delivery_count": int(webhook.get("delivery_count") or 0),
    }


def _in_task_scope(entry: Mapping[str, Any], task_id: int | None) -> bool:
    scope = str(entry.get("scope") or "global")
    if scope == "global":
        return True
    if task_id is None:
        return True
    allowed_tasks = {int(t) for t in (entry.get("task_ids") or []) if isinstance(t, int)}
    return int(task_id) in allowed_tasks


def get_task_overrides(task_id: int | None, *, store: Mapping[str, Any] | None = None) -> dict[str, list[str]]:
    if task_id is None:
        return {"disabled_tool_ids": [], "disabled_webhook_ids": []}
    active_store = store if store is not None else _read_store()
    raw = (active_store.get("task_overrides") or {}).get(str(int(task_id))) or {}
    return {
        "disabled_tool_ids": [str(x) for x in (raw.get("disabled_tool_ids") or []) if x],
        "disabled_webhook_ids": [str(x) for x in (raw.get("disabled_webhook_ids") or []) if x],
    }


def list_integrations_payload(
    *,
    task_id: int | None = None,
    include_out_of_scope: bool = False,
) -> dict[str, Any]:
    store = _read_store()
    overrides = get_task_overrides(task_id, store=store)
    disabled_tools = set(overrides["disabled_tool_ids"])
    disabled_hooks = set(overrides["disabled_webhook_ids"])

    tools_out: list[dict[str, Any]] = []
    for raw_tool in (store.get("tools") or {}).values():
        if not isinstance(raw_tool, Mapping):
            continue
        if not include_out_of_scope and not _in_task_scope(raw_tool, task_id):
            continue
        tools_out.append(mask_tool_public(raw_tool, disabled_ids=disabled_tools))
    tools_out.sort(key=lambda t: (t["scope"] != "task", t["name"].lower(), t["id"]))

    hooks_out: list[dict[str, Any]] = []
    for raw_hook in (store.get("webhooks") or {}).values():
        if not isinstance(raw_hook, Mapping):
            continue
        if not include_out_of_scope and not _in_task_scope(raw_hook, task_id):
            continue
        hooks_out.append(mask_webhook_public(raw_hook, disabled_ids=disabled_hooks))
    hooks_out.sort(key=lambda h: (h["scope"] != "task", h["name"].lower(), h["id"]))

    return {
        "task_id": int(task_id) if task_id is not None else None,
        "tools": tools_out,
        "webhooks": hooks_out,
        "task_overrides": overrides,
        "available_events": list(STAGE_WEBHOOK_EVENTS),
    }


def upsert_custom_tool(
    payload: Mapping[str, Any],
    *,
    tool_id: str | None = None,
    actor_username: str | None = None,
) -> dict[str, Any]:
    name = str(payload.get("name") or "").strip()
    if not name or len(name) > 120:
        raise ValidationError("Tool name is required (max 120 chars)")

    tool_type = str(payload.get("tool_type") or "qa").strip().lower()
    if tool_type not in VALID_TOOL_TYPES:
        raise ValidationError(f"tool_type must be one of {VALID_TOOL_TYPES}")

    endpoint_url = _validate_http_url(payload.get("endpoint_url"), field_name="endpoint_url")
    scope = str(payload.get("scope") or "global").strip().lower()
    if scope not in VALID_SCOPES:
        raise ValidationError(f"scope must be one of {VALID_SCOPES}")

    task_ids = _normalize_task_ids(payload.get("task_ids"))
    if scope == "task" and not task_ids:
        raise ValidationError("task_ids must contain at least one task ID when scope is 'task'")
    if scope == "global":
        task_ids = []

    raw_timeout = payload.get("timeout_sec", 30)
    try:
        timeout_sec = max(1, min(120, int(raw_timeout)))
    except (TypeError, ValueError) as exc:
        raise ValidationError("timeout_sec must be an integer between 1 and 120") from exc

    headers = _sanitize_headers(payload.get("headers"))
    eff_id = str(tool_id or payload.get("id") or "").strip() or f"tool_{uuid.uuid4().hex[:12]}"
    slug = _normalize_slug(payload.get("slug"), fallback_name=name)

    def _mut(store: dict[str, Any]) -> dict[str, Any]:
        tools_map = store["tools"]
        for other_id, other in tools_map.items():
            if other_id != eff_id and isinstance(other, Mapping) and other.get("slug") == slug:
                raise ValidationError(f"Another custom tool already uses slug {slug!r}")

        existing = tools_map.get(eff_id) if isinstance(tools_map.get(eff_id), Mapping) else {}
        secret = str(existing.get("secret") or "")
        if bool(payload.get("clear_secret", False)):
            secret = ""
        elif "secret" in payload and str(payload.get("secret") or "").strip():
            secret = str(payload.get("secret")).strip()

        bearer = str(existing.get("bearer_token") or "")
        if bool(payload.get("clear_bearer_token", False)):
            bearer = ""
        elif "bearer_token" in payload and str(payload.get("bearer_token") or "").strip():
            bearer = str(payload.get("bearer_token")).strip()

        record: dict[str, Any] = {
            "id": eff_id,
            "name": name,
            "slug": slug,
            "description": str(payload.get("description") if "description" in payload else existing.get("description", "")).strip()[:400],
            "tool_type": tool_type,
            "endpoint_url": endpoint_url,
            "scope": scope,
            "task_ids": task_ids,
            "timeout_sec": timeout_sec,
            "replace_annotations": bool(payload.get("replace_annotations", existing.get("replace_annotations", False))),
            "capture_s0": bool(payload.get("capture_s0", existing.get("capture_s0", True))),
            "enabled": bool(payload.get("enabled", existing.get("enabled", True))),
            "secret": secret,
            "bearer_token": bearer,
            "headers": headers if "headers" in payload else dict(existing.get("headers") or {}),
            "created_by": existing.get("created_by") or actor_username,
            "updated_at": _now_iso(),
            "last_run_at": existing.get("last_run_at"),
            "last_run_status": existing.get("last_run_status"),
            "last_run_summary": existing.get("last_run_summary"),
        }
        tools_map[eff_id] = record
        return mask_tool_public(record)

    return _atomic_update_store(_mut)


def delete_custom_tool(tool_id: str) -> bool:
    clean_id = str(tool_id or "").strip()
    if not clean_id:
        return False

    def _mut(store: dict[str, Any]) -> bool:
        existed = clean_id in store["tools"]
        store["tools"].pop(clean_id, None)
        for ov in store["task_overrides"].values():
            if isinstance(ov, dict) and isinstance(ov.get("disabled_tool_ids"), list):
                ov["disabled_tool_ids"] = [x for x in ov["disabled_tool_ids"] if x != clean_id]
        return existed

    return bool(_atomic_update_store(_mut))


def upsert_webhook(
    payload: Mapping[str, Any],
    *,
    webhook_id: str | None = None,
    actor_username: str | None = None,
) -> dict[str, Any]:
    name = str(payload.get("name") or "").strip()
    if not name or len(name) > 120:
        raise ValidationError("Webhook name is required (max 120 chars)")

    target_url = _validate_http_url(payload.get("target_url"), field_name="target_url")
    scope = str(payload.get("scope") or "global").strip().lower()
    if scope not in VALID_SCOPES:
        raise ValidationError(f"scope must be one of {VALID_SCOPES}")

    task_ids = _normalize_task_ids(payload.get("task_ids"))
    if scope == "task" and not task_ids:
        raise ValidationError("task_ids must contain at least one task ID when scope is 'task'")
    if scope == "global":
        task_ids = []

    raw_events = payload.get("events")
    if raw_events is None:
        events = list(STAGE_WEBHOOK_EVENTS)
    elif isinstance(raw_events, Sequence) and not isinstance(raw_events, str):
        events = []
        for ev in raw_events:
            ev_s = str(ev or "").strip()
            if ev_s not in ALL_WEBHOOK_EVENTS:
                raise ValidationError(f"Unsupported webhook event {ev_s!r}; allowed: {ALL_WEBHOOK_EVENTS}")
            if ev_s not in events:
                events.append(ev_s)
        if not events:
            raise ValidationError("At least one webhook event must be selected")
    else:
        raise ValidationError("events must be a non-empty list of stage event names")

    raw_timeout = payload.get("timeout_sec", 10)
    try:
        timeout_sec = max(1, min(30, int(raw_timeout)))
    except (TypeError, ValueError) as exc:
        raise ValidationError("timeout_sec must be an integer between 1 and 30") from exc

    headers = _sanitize_headers(payload.get("headers"))
    eff_id = str(webhook_id or payload.get("id") or "").strip() or f"wh_{uuid.uuid4().hex[:12]}"

    def _mut(store: dict[str, Any]) -> dict[str, Any]:
        hooks_map = store["webhooks"]
        existing = hooks_map.get(eff_id) if isinstance(hooks_map.get(eff_id), Mapping) else {}
        secret = str(existing.get("secret") or "")
        if bool(payload.get("clear_secret", False)):
            secret = ""
        elif "secret" in payload and str(payload.get("secret") or "").strip():
            secret = str(payload.get("secret")).strip()

        record: dict[str, Any] = {
            "id": eff_id,
            "name": name,
            "target_url": target_url,
            "events": events,
            "scope": scope,
            "task_ids": task_ids,
            "timeout_sec": timeout_sec,
            "enabled": bool(payload.get("enabled", existing.get("enabled", True))),
            "secret": secret,
            "headers": headers if "headers" in payload else dict(existing.get("headers") or {}),
            "created_by": existing.get("created_by") or actor_username,
            "updated_at": _now_iso(),
            "last_delivered_at": existing.get("last_delivered_at"),
            "last_status_code": existing.get("last_status_code"),
            "last_error": existing.get("last_error"),
            "delivery_count": int(existing.get("delivery_count") or 0),
        }
        hooks_map[eff_id] = record
        return mask_webhook_public(record)

    return _atomic_update_store(_mut)


def delete_webhook(webhook_id: str) -> bool:
    clean_id = str(webhook_id or "").strip()
    if not clean_id:
        return False

    def _mut(store: dict[str, Any]) -> bool:
        existed = clean_id in store["webhooks"]
        store["webhooks"].pop(clean_id, None)
        for ov in store["task_overrides"].values():
            if isinstance(ov, dict) and isinstance(ov.get("disabled_webhook_ids"), list):
                ov["disabled_webhook_ids"] = [x for x in ov["disabled_webhook_ids"] if x != clean_id]
        return existed

    return bool(_atomic_update_store(_mut))


def save_task_integration_overrides(
    task_id: int,
    *,
    disabled_tool_ids: Sequence[str] | None = None,
    disabled_webhook_ids: Sequence[str] | None = None,
) -> dict[str, list[str]]:
    if int(task_id) <= 0:
        raise ValidationError("task_id must be a positive integer")

    def _mut(store: dict[str, Any]) -> dict[str, list[str]]:
        tkey = str(int(task_id))
        cur = store["task_overrides"].get(tkey)
        entry: dict[str, list[str]] = {
            "disabled_tool_ids": list(cur.get("disabled_tool_ids") or []) if isinstance(cur, Mapping) else [],
            "disabled_webhook_ids": list(cur.get("disabled_webhook_ids") or []) if isinstance(cur, Mapping) else [],
        }
        if disabled_tool_ids is not None:
            entry["disabled_tool_ids"] = sorted({str(x).strip() for x in disabled_tool_ids if str(x).strip()})
        if disabled_webhook_ids is not None:
            entry["disabled_webhook_ids"] = sorted({str(x).strip() for x in disabled_webhook_ids if str(x).strip()})
        store["task_overrides"][tkey] = entry
        return entry

    return _atomic_update_store(_mut)


def sign_payload_hmac(secret: str, body_bytes: bytes) -> str:
    digest = hmac.new(secret.encode("utf-8"), body_bytes, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def _server_signing_secret() -> str:
    sk = getattr(settings, "SECRET_KEY", None)
    return str(sk) if sk else _FALLBACK_SIGNING_SECRET


def make_callback_token(
    run_id: str,
    job_id: int,
    tool_id: str,
    expires_ts: int,
) -> str:
    msg = f"{run_id}:{int(job_id)}:{tool_id}:{int(expires_ts)}".encode("utf-8")
    sig = hmac.new(_server_signing_secret().encode("utf-8"), msg, hashlib.sha256).hexdigest()
    return f"{run_id}.{int(expires_ts)}.{sig}"


def verify_callback_token(token: str, *, job_id: int) -> dict[str, Any]:
    raw = str(token or "").strip()
    parts = raw.split(".")
    if len(parts) != 3:
        raise PermissionDenied("Invalid callback token format")
    run_id, exp_raw, provided_sig = parts
    try:
        exp_ts = int(exp_raw)
    except ValueError as exc:
        raise PermissionDenied("Invalid callback token expiry") from exc
    if int(time.time()) > exp_ts:
        raise PermissionDenied("Callback token has expired")

    store = _read_store()
    run_entry = (store.get("async_runs") or {}).get(run_id)
    if not isinstance(run_entry, Mapping):
        raise PermissionDenied("Unknown callback run_id")
    if int(run_entry.get("job_id") or -1) != int(job_id):
        raise PermissionDenied("Callback token job_id mismatch")
    if str(run_entry.get("status") or "") != "running":
        raise PermissionDenied("Callback token was already consumed")

    expected = make_callback_token(
        run_id,
        int(job_id),
        str(run_entry.get("tool_id") or ""),
        exp_ts,
    )
    if not hmac.compare_digest(raw, expected):
        raise PermissionDenied("Invalid callback token signature")
    return dict(run_entry)


def classify_stage_webhook_event(action: str, from_step: str, to_step: str) -> str | None:
    """Maps a pipeline transition in `JobQcStageTransitionView` to its canonical webhook event."""
    if action == "start_work" or from_step == to_step:
        return None
    if to_step == "completed" or action == "accept_final":
        return "stage.completed"
    if action == "return_to_annotator":
        return "stage.returned"
    if action == "escalate_l2":
        return "stage.escalated"
    if action in ("reject", "return_for_rework"):
        return "stage.rejected"
    if from_step == "pre_qc" and to_step == "annotator":
        return "stage.released"
    if from_step == "annotator" and to_step == "l1_qc":
        return "stage.submitted"
    return "stage.approved"


def _post_json_http(
    url: str,
    payload: Mapping[str, Any],
    *,
    timeout_sec: int,
    secret: str = "",
    bearer_token: str = "",
    extra_headers: Mapping[str, str] | None = None,
    event_name: str | None = None,
    delivery_id: str | None = None,
) -> tuple[int, bytes, int]:
    body_bytes = json.dumps(payload, separators=(",", ":"), sort_keys=False).encode("utf-8")
    req_headers: dict[str, str] = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "CVAT-DI-Ext/1.0",
    }
    if extra_headers:
        for k, v in extra_headers.items():
            if k.lower() not in _FORBIDDEN_HEADER_NAMES:
                req_headers[k] = v
    if bearer_token:
        req_headers["Authorization"] = f"Bearer {bearer_token}"
    if event_name:
        req_headers["X-CVAT-Event"] = event_name
    if delivery_id:
        req_headers["X-CVAT-Delivery"] = delivery_id
    if secret:
        req_headers["X-CVAT-Signature-256"] = sign_payload_hmac(secret, body_bytes)

    req = urllib.request.Request(url, data=body_bytes, headers=req_headers, method="POST")
    t0 = time.monotonic()
    with urllib.request.urlopen(req, timeout=max(1, int(timeout_sec))) as resp:
        resp_bytes = resp.read(10 * 1024 * 1024)
        status_code = int(getattr(resp, "status", None) or resp.getcode() or 200)
    elapsed_ms = max(0, int((time.monotonic() - t0) * 1000))
    return status_code, resp_bytes, elapsed_ms


def _record_webhook_delivery(
    webhook_id: str,
    *,
    status_code: int | None,
    error: str | None,
) -> None:
    def _mut(store: dict[str, Any]) -> None:
        hook = store["webhooks"].get(webhook_id)
        if not isinstance(hook, dict):
            return
        hook["last_delivered_at"] = _now_iso()
        hook["last_status_code"] = status_code
        hook["last_error"] = (error or "")[:300] or None
        hook["delivery_count"] = int(hook.get("delivery_count") or 0) + 1

    try:
        _atomic_update_store(_mut)
    except Exception:
        log.exception("Failed updating webhook delivery telemetry for %s", webhook_id)


def _deliver_single_webhook(
    hook: Mapping[str, Any],
    envelope: Mapping[str, Any],
    *,
    job_id: int | None = None,
) -> dict[str, Any]:
    wid = str(hook.get("id") or "")
    target_url = str(hook.get("target_url") or "")
    event_name = str(envelope.get("event") or "stage.transition")
    delivery_id = str(envelope.get("event_id") or f"evt_{uuid.uuid4().hex[:12]}")
    timeout_sec = int(hook.get("timeout_sec") or 10)
    secret = str(hook.get("secret") or "")
    headers = hook.get("headers") if isinstance(hook.get("headers"), Mapping) else None

    status_code: int | None = None
    err_msg: str | None = None
    elapsed_ms = 0
    try:
        status_code, _, elapsed_ms = _post_json_http(
            target_url,
            envelope,
            timeout_sec=timeout_sec,
            secret=secret,
            extra_headers=headers,
            event_name=event_name,
            delivery_id=delivery_id,
        )
        ok = 200 <= status_code < 300
        if not ok:
            err_msg = f"HTTP {status_code}"
    except urllib.error.HTTPError as exc:
        status_code = int(exc.code)
        ok = False
        err_msg = f"HTTP {exc.code}: {exc.reason}"
    except Exception as exc:
        ok = False
        err_msg = str(exc)

    _record_webhook_delivery(wid, status_code=status_code, error=err_msg)
    if job_id is not None:
        append_qc_event(
            int(job_id),
            event_type="webhook_dispatched",
            status="ok" if ok else "failed",
            params={
                "webhook_id": wid,
                "webhook_name": str(hook.get("name") or ""),
                "event": event_name,
                "status_code": status_code,
                "duration_ms": elapsed_ms,
                "error": err_msg or "",
            },
        )
    return {
        "ok": ok,
        "webhook_id": wid,
        "event": event_name,
        "status_code": status_code,
        "duration_ms": elapsed_ms,
        "error": err_msg,
    }


def dispatch_stage_transition_webhooks(
    *,
    job_id: int,
    task_id: int | None,
    project_id: int | None,
    stage: str,
    state: str,
    work_state: str,
    assignee_id: int | None,
    action: str,
    from_step: str,
    to_step: str,
    reason: str = "",
    actor_id: int | None = None,
    actor_username: str | None = None,
    actor_role: str | None = None,
    sync: bool | None = None,
) -> list[dict[str, Any]]:
    """Dispatches outbound webhooks matching a pipeline stage transition."""
    event_name = classify_stage_webhook_event(action, from_step, to_step)
    if not event_name:
        return []

    store = _read_store()
    disabled_hooks = set(get_task_overrides(task_id, store=store)["disabled_webhook_ids"])
    matching_hooks: list[dict[str, Any]] = []
    for raw_hook in (store.get("webhooks") or {}).values():
        if not isinstance(raw_hook, Mapping):
            continue
        wid = str(raw_hook.get("id") or "")
        if not bool(raw_hook.get("enabled", True)) or wid in disabled_hooks:
            continue
        if not _in_task_scope(raw_hook, task_id):
            continue
        subscribed = {str(e) for e in (raw_hook.get("events") or [])}
        if event_name in subscribed or "stage.*" in subscribed:
            matching_hooks.append(dict(raw_hook))

    if not matching_hooks:
        return []

    envelope: dict[str, Any] = {
        "event_id": f"evt_{uuid.uuid4().hex[:12]}",
        "event": event_name,
        "timestamp_utc": _now_iso(),
        "job": {
            "id": int(job_id),
            "task_id": int(task_id) if task_id is not None else None,
            "project_id": int(project_id) if project_id is not None else None,
            "stage": str(stage or ""),
            "state": str(state or ""),
            "work_state": str(work_state or ""),
            "assignee_id": int(assignee_id) if assignee_id is not None else None,
        },
        "transition": {
            "action": str(action),
            "from_step": str(from_step),
            "to_step": str(to_step),
            "reason": str(reason or ""),
        },
        "actor": {
            "id": int(actor_id) if actor_id is not None else None,
            "username": str(actor_username or ""),
            "role": str(actor_role or ""),
        },
    }

    run_sync = (
        bool(sync)
        if sync is not None
        else bool(getattr(settings, "CVAT_EXT_WEBHOOK_SYNC", False))
    )
    if run_sync:
        return [_deliver_single_webhook(h, envelope, job_id=job_id) for h in matching_hooks]

    for hook_copy in matching_hooks:
        _WEBHOOK_EXECUTOR.submit(_deliver_single_webhook, hook_copy, envelope, job_id=job_id)
    return [
        {
            "queued": True,
            "webhook_id": str(h.get("id") or ""),
            "event": event_name,
        }
        for h in matching_hooks
    ]


def ping_webhook(
    webhook_id: str,
    *,
    actor_username: str | None = None,
    job_id: int | None = None,
    task_id: int | None = None,
) -> dict[str, Any]:
    store = _read_store()
    hook = (store.get("webhooks") or {}).get(str(webhook_id or "").strip())
    if not isinstance(hook, Mapping):
        raise NotFound(f"Webhook {webhook_id!r} does not exist")
    envelope: dict[str, Any] = {
        "event_id": f"evt_{uuid.uuid4().hex[:12]}",
        "event": "webhook.ping",
        "timestamp_utc": _now_iso(),
        "job": {
            "id": int(job_id) if job_id is not None else None,
            "task_id": int(task_id) if task_id is not None else None,
        },
        "actor": {
            "username": str(actor_username or ""),
            "role": "dept_head",
        },
    }
    return _deliver_single_webhook(hook, envelope, job_id=job_id)


def _extract_task_label_catalog(job: Any) -> dict[str, dict[str, Any]]:
    """Maps lower-cased label names -> `{id, name, attrs: {attr_lower: spec_id}}`."""
    catalog: dict[str, dict[str, Any]] = {}
    try:
        seg = getattr(job, "segment", None)
        task = getattr(seg, "task", None) if seg is not None else None
        if task is None:
            return catalog
        labels_rel = getattr(task, "get_labels", None)
        labels = list(labels_rel()) if callable(labels_rel) else list(task.label_set.all())
        for lbl in labels:
            lid = getattr(lbl, "id", None)
            lname = str(getattr(lbl, "name", "") or "").strip()
            if not isinstance(lid, int) or not lname:
                continue
            attrs_map: dict[str, int] = {}
            attr_rel = getattr(lbl, "attributespec_set", None)
            if attr_rel is not None and hasattr(attr_rel, "all"):
                for spec in attr_rel.all():
                    sid = getattr(spec, "id", None)
                    sname = str(getattr(spec, "name", "") or "").strip()
                    if isinstance(sid, int) and sname:
                        attrs_map[sname.lower()] = sid
            catalog[lname.lower()] = {"id": lid, "name": lname, "attrs": attrs_map}
    except Exception:
        pass
    return catalog


def _normalize_attributes_list(
    raw_attrs: Any,
    attr_specs_by_name: Mapping[str, int],
) -> list[dict[str, Any]]:
    if not raw_attrs:
        return []
    out: list[dict[str, Any]] = []
    if isinstance(raw_attrs, Mapping):
        for k, v in raw_attrs.items():
            sid = attr_specs_by_name.get(str(k or "").strip().lower())
            if sid is not None and v is not None:
                out.append({"spec_id": sid, "value": str(v)})
    elif isinstance(raw_attrs, Sequence) and not isinstance(raw_attrs, str):
        for item in raw_attrs:
            if not isinstance(item, Mapping):
                continue
            if item.get("spec_id") is not None:
                out.append({"spec_id": int(item["spec_id"]), "value": str(item.get("value", ""))})
            elif item.get("name"):
                sid = attr_specs_by_name.get(str(item["name"]).strip().lower())
                if sid is not None:
                    out.append({"spec_id": sid, "value": str(item.get("value", ""))})
    return out


def _validate_9dof_points(
    raw_points: Any,
    *,
    frame: int,
    start_frame: int,
    stop_frame: int,
    target_desc: str,
) -> tuple[list[float] | None, dict[str, Any] | None]:
    if frame < start_frame or frame > stop_frame:
        return (
            None,
            {
                "code": "FMT-FRAME",
                "severity": "critical",
                "frame": max(start_frame, min(stop_frame, frame)),
                "sub_key": "frame_out_of_bounds",
                "target": target_desc,
                "message": f"Pre-label {target_desc} frame {frame} outside job segment [{start_frame}..{stop_frame}]",
            },
        )
    if not isinstance(raw_points, Sequence) or isinstance(raw_points, str) or len(raw_points) < 9:
        return (
            None,
            {
                "code": "FMT-SCHEMA",
                "severity": "critical",
                "frame": frame,
                "sub_key": "invalid_cuboid_points",
                "target": target_desc,
                "message": f"Pre-label {target_desc} at frame {frame} requires 9-DoF cuboid points",
            },
        )
    pts: list[float] = []
    for val in list(raw_points)[:9]:
        try:
            fv = float(val)
        except (TypeError, ValueError):
            fv = float("nan")
        if not math.isfinite(fv):
            return (
                None,
                {
                    "code": "FMT-SCHEMA",
                    "severity": "critical",
                    "frame": frame,
                    "sub_key": "nan_or_inf_points",
                    "target": target_desc,
                    "message": f"Pre-label {target_desc} at frame {frame} contains NaN/Inf coordinates",
                },
            )
        pts.append(fv)
    if pts[6] <= 0 or pts[7] <= 0 or pts[8] <= 0:
        return (
            None,
            {
                "code": "FMT-SCHEMA",
                "severity": "critical",
                "frame": frame,
                "sub_key": "non_positive_dimensions",
                "target": target_desc,
                "message": f"Pre-label {target_desc} at frame {frame} has non-positive cuboid dimensions",
            },
        )
    return (pts, None)


def apply_tool_prelabels(
    job: Any,
    payload: Mapping[str, Any],
    *,
    replace: bool = False,
    capture_s0: bool = True,
    actor: Any = None,
    trigger: str = "custom_tool",
) -> dict[str, Any]:
    """Validates and imports 3D cuboid `tracks` / `shapes` returned by a pre-labelling tool,
    then captures the `S0` baseline snapshot."""
    ann_block = payload.get("annotations") if isinstance(payload.get("annotations"), Mapping) else payload
    raw_tracks = ann_block.get("tracks") if isinstance(ann_block, Mapping) else None
    raw_shapes = ann_block.get("shapes") if isinstance(ann_block, Mapping) else None
    if not isinstance(raw_tracks, list) and not isinstance(raw_shapes, list):
        return {
            "imported_tracks": 0,
            "imported_shapes": 0,
            "s0_captured": False,
            "format_findings": [],
        }

    seg = getattr(job, "segment", None)
    start_frame = int(getattr(seg, "start_frame", 0) or 0)
    stop_frame = int(getattr(seg, "stop_frame", 10**9) or 10**9)
    catalog = _extract_task_label_catalog(job)
    default_label_id = next(iter(catalog.values()))["id"] if len(catalog) == 1 else None

    clean_tracks: list[dict[str, Any]] = []
    clean_shapes: list[dict[str, Any]] = []
    format_findings: list[dict[str, Any]] = []

    for idx, trk in enumerate(raw_tracks or []):
        if not isinstance(trk, Mapping):
            continue
        lbl_id = trk.get("label_id")
        attr_map: Mapping[str, int] = {}
        if lbl_id is None and trk.get("label"):
            entry = catalog.get(str(trk["label"]).strip().lower())
            if entry:
                lbl_id = entry["id"]
                attr_map = entry["attrs"]
        elif isinstance(lbl_id, int):
            for entry in catalog.values():
                if entry["id"] == lbl_id:
                    attr_map = entry["attrs"]
                    break
        if lbl_id is None:
            lbl_id = default_label_id
        if lbl_id is None:
            format_findings.append(
                {
                    "code": "FMT-SCHEMA",
                    "severity": "critical",
                    "frame": int(trk.get("frame", start_frame) or start_frame),
                    "sub_key": "unknown_label",
                    "target": f"prelabel_track_{idx}",
                    "message": f"Unknown task label {trk.get('label')!r} on pre-label track #{idx}",
                }
            )
            continue

        trk_shapes_out: list[dict[str, Any]] = []
        for sh in trk.get("shapes") or []:
            if not isinstance(sh, Mapping):
                continue
            fnum = int(sh.get("frame", start_frame) or start_frame)
            pts, f_err = _validate_9dof_points(
                sh.get("points"),
                frame=fnum,
                start_frame=start_frame,
                stop_frame=stop_frame,
                target_desc=f"track_{idx}",
            )
            if f_err is not None:
                format_findings.append(f_err)
                continue
            trk_shapes_out.append(
                {
                    "type": "cuboid",
                    "frame": fnum,
                    "points": pts,
                    "occluded": bool(sh.get("occluded", False)),
                    "outside": bool(sh.get("outside", False)),
                    "z_order": int(sh.get("z_order", 0) or 0),
                    "rotation": 0.0,
                    "attributes": _normalize_attributes_list(sh.get("attributes"), attr_map),
                }
            )
        if trk_shapes_out:
            trk_shapes_out.sort(key=lambda s: int(s["frame"]))
            clean_tracks.append(
                {
                    "frame": int(trk.get("frame", trk_shapes_out[0]["frame"])),
                    "label_id": int(lbl_id),
                    "group": int(trk.get("group", 0) or 0),
                    "source": "auto",
                    "shapes": trk_shapes_out,
                    "attributes": _normalize_attributes_list(trk.get("attributes"), attr_map),
                }
            )

    for idx, shp in enumerate(raw_shapes or []):
        if not isinstance(shp, Mapping):
            continue
        lbl_id = shp.get("label_id")
        attr_map = {}
        if lbl_id is None and shp.get("label"):
            entry = catalog.get(str(shp["label"]).strip().lower())
            if entry:
                lbl_id = entry["id"]
                attr_map = entry["attrs"]
        elif isinstance(lbl_id, int):
            for entry in catalog.values():
                if entry["id"] == lbl_id:
                    attr_map = entry["attrs"]
                    break
        if lbl_id is None:
            lbl_id = default_label_id
        fnum = int(shp.get("frame", start_frame) or start_frame)
        if lbl_id is None:
            format_findings.append(
                {
                    "code": "FMT-SCHEMA",
                    "severity": "critical",
                    "frame": fnum,
                    "sub_key": "unknown_label",
                    "target": f"prelabel_shape_{idx}",
                    "message": f"Unknown task label {shp.get('label')!r} on pre-label shape #{idx}",
                }
            )
            continue
        pts, f_err = _validate_9dof_points(
            shp.get("points"),
            frame=fnum,
            start_frame=start_frame,
            stop_frame=stop_frame,
            target_desc=f"shape_{idx}",
        )
        if f_err is not None:
            format_findings.append(f_err)
            continue
        clean_shapes.append(
            {
                "type": "cuboid",
                "frame": fnum,
                "label_id": int(lbl_id),
                "group": int(shp.get("group", 0) or 0),
                "source": "auto",
                "points": pts,
                "occluded": bool(shp.get("occluded", False)),
                "outside": bool(shp.get("outside", False)),
                "z_order": int(shp.get("z_order", 0) or 0),
                "rotation": 0.0,
                "attributes": _normalize_attributes_list(shp.get("attributes"), attr_map),
            }
        )

    if format_findings:
        return {
            "imported_tracks": 0,
            "imported_shapes": 0,
            "s0_captured": False,
            "format_findings": format_findings,
        }

    if clean_tracks or clean_shapes or replace:
        data_payload = {
            "tags": [],
            "shapes": clean_shapes,
            "tracks": clean_tracks,
        }
        _persist_job_annotations(int(job.id), data_payload, replace=replace)

    s0_captured = False
    if capture_s0 and (clean_tracks or clean_shapes) and read_snapshot(int(job.id), "S0") is None:
        snap = capture_snapshot(
            job,
            "S0",
            trigger=trigger,
            user=actor,
            overwrite=False,
        )
        s0_captured = snap is not None

    return {
        "imported_tracks": len(clean_tracks),
        "imported_shapes": len(clean_shapes),
        "s0_captured": s0_captured,
        "format_findings": [],
    }


def _persist_job_annotations(job_id: int, data_payload: dict[str, Any], *, replace: bool) -> None:
    from cvat.apps.dataset_manager import task as dm_task
    from cvat.apps.engine.serializers import LabeledDataSerializer

    action = dm_task.PatchAction.CREATE
    serializer = LabeledDataSerializer(
        data=data_payload,
        context={"annotation_action": action},
    )
    serializer.is_valid(raise_exception=True)
    if replace:
        dm_task.put_job_data(int(job_id), serializer.validated_data)
    else:
        dm_task.patch_job_data(int(job_id), serializer.validated_data, action)


def _tool_finding_canon_key(ref_key: str, prefix: str) -> str:
    parts = ref_key.split(":")
    if len(parts) >= 4 and parts[0] == prefix:
        obj = parts[2]
        sub = ":".join(parts[3:])
        return f"{obj}:{canonical_sub_key(sub)}"
    return ref_key


def sync_tool_qa_findings(
    job: Any,
    tool_slug: str,
    raw_findings: Sequence[Mapping[str, Any]] | None,
    *,
    actor_user: Any = None,
) -> dict[str, Any]:
    """Idempotently reconciles findings returned by a custom QA tool (`[REF:<tool_slug>:...]`)
    against CVAT `Issue` rows on `job` without disturbing manual or built-in `auto:` issues."""
    from cvat.apps.engine.models import Comment, Issue

    findings = list(raw_findings or [])
    seg = getattr(job, "segment", None)
    start_frame = int(getattr(seg, "start_frame", 0) or 0)
    stop_frame = int(getattr(seg, "stop_frame", 10**9) or 10**9)
    task = getattr(seg, "task", None) if seg is not None else None
    issue_owner = (
        getattr(task, "owner", None)
        or getattr(task, "assignee", None)
        or actor_user
    )

    taxonomy = get_configured_taxonomy(job_id=int(job.id)) or {}
    pipeline_hold_reasons: list[str] = []
    by_canon: dict[str, dict[str, Any]] = {}

    for item in findings:
        if not isinstance(item, Mapping):
            continue
        code = str(item.get("code") or "E5").strip().upper()
        severity = str(item.get("severity") or "major").strip().lower()
        if severity not in _SEVERITY_RANK:
            severity = "major"
        tax_entry = taxonomy.get(code)
        if tax_entry and _SEVERITY_RANK.get(tax_entry.severity, 0) > _SEVERITY_RANK.get(severity, 0):
            severity = tax_entry.severity

        raw_frame = int(item.get("frame", start_frame) or start_frame)
        frame = max(start_frame, min(stop_frame, raw_frame))
        raw_frames = item.get("frames")
        frames = (
            [max(start_frame, min(stop_frame, int(f))) for f in raw_frames]
            if isinstance(raw_frames, Sequence) and not isinstance(raw_frames, str) and raw_frames
            else [frame]
        )

        track_id = int(item["track_id"]) if item.get("track_id") is not None else None
        shape_id = int(item["shape_id"]) if item.get("shape_id") is not None else None
        target = str(
            item.get("target")
            or (f"t{track_id}" if track_id is not None else (f"s{shape_id}" if shape_id is not None else f"f{frame}"))
        )
        sub_key = re.sub(r"[^a-zA-Z0-9_.-]+", "_", str(item.get("sub_key") or "tool_check").strip())[:64] or "tool_check"
        ref_key = f"{tool_slug}:{code}:{target}:{sub_key}"

        raw_pos = item.get("position")
        if isinstance(raw_pos, Sequence) and not isinstance(raw_pos, str) and len(raw_pos) == 16:
            pos = [float(x) for x in raw_pos]
        else:
            pose_9 = (
                [float(x) for x in list(raw_pos)[:9]]
                if isinstance(raw_pos, Sequence) and not isinstance(raw_pos, str)
                else None
            )
            pos = encode_3d_position(pose_9, track_id=track_id, shape_id=shape_id)

        msg = str(item.get("message") or f"{tool_slug} finding: {code}").strip()
        params = dict(item["params"]) if isinstance(item.get("params"), Mapping) else {}
        params.setdefault("tool", tool_slug)

        if (tax_entry and tax_entry.owner == "pipeline") or code.startswith("FMT-"):
            pipeline_hold_reasons.append(f"[{code}] {msg}")

        canon = _tool_finding_canon_key(ref_key, tool_slug)
        cand = {
            "code": code,
            "severity": severity,
            "frame": frame,
            "frames": frames,
            "track_id": track_id,
            "shape_id": shape_id,
            "position": pos,
            "message": msg,
            "params": params,
            "ref_key": ref_key,
        }
        cur = by_canon.get(canon)
        if cur is None or _SEVERITY_RANK.get(severity, 0) > _SEVERITY_RANK.get(str(cur["severity"]), 0):
            by_canon[canon] = cand

    from collections import defaultdict
    from cvat_ext.defect_matrix import (
        DEFAULT_THRESHOLDS,
        extract_message_defect_type,
        extract_violation_defect_type,
        get_job_defect_thresholds,
    )

    eff_job_id = getattr(job, "id", None)
    eff_thresholds = get_job_defect_thresholds(eff_job_id if isinstance(eff_job_id, int) else None)
    raw_cap = eff_thresholds.get(
        "max_auto_issues_per_type", DEFAULT_THRESHOLDS.get("max_auto_issues_per_type", 3)
    )
    max_per_type = int(raw_cap) if raw_cap is not None else 3

    prefix_match = f"{tool_slug}:"
    existing_by_canon: dict[str, list[tuple[Any, str, str]]] = {}
    active_type_counts: dict[str, int] = defaultdict(int)
    for iss in job.issues.prefetch_related("comments").all():
        comments = list(iss.comments.all())
        c0 = min(comments, key=lambda c: getattr(c, "id", 0) or 0, default=None)
        first_msg = (c0.message if c0 else "").strip()
        m = ISSUE_PREFIX_RE.match(first_msg)
        status = get_issue_resolution_status(resolved=bool(iss.resolved), comments=comments)
        if status in ("open", "addressed", "unclear"):
            dt_key = extract_message_defect_type(
                first_msg, fallback_code=m.group("code") if m else None
            )
            active_type_counts[dt_key] += 1
        ref_val = m.group("ref") if m else None
        if not ref_val or not ref_val.startswith(prefix_match):
            continue
        # Check if dismissed as prelabel FP so we never re-open dismissed FPs automatically
        is_fp = any(
            str(getattr(c, "message", "") or "").lstrip().startswith((PRELABEL_FP_MARKER, NOT_AN_ISSUE_MARKER))
            for c in comments
        )
        eff_status = "not_an_issue" if (bool(iss.resolved) and is_fp) else status
        canon = _tool_finding_canon_key(ref_val, tool_slug)
        existing_by_canon.setdefault(canon, []).append((iss, eff_status, m.group("severity") if m else "major"))

    created_count = 0
    reopened_count = 0
    resolved_count = 0

    with transaction.atomic():
        for canon, viol in by_canon.items():
            olds = existing_by_canon.get(canon, [])
            if any(st == "not_an_issue" for _iss, st, _sev in olds):
                continue
            unresolved_olds = [(iss, st, sev) for iss, st, sev in olds if not bool(iss.resolved)]
            if unresolved_olds:
                continue
            resolved_olds = [iss for iss, _st, _sev in olds if bool(iss.resolved)]
            if resolved_olds:
                target_iss = resolved_olds[-1]
                target_iss.resolved = False
                target_iss.save(update_fields=["resolved"])
                Comment.objects.create(
                    issue=target_iss,
                    owner=issue_owner,
                    message=f"{REOPENED_MARKER} Regression detected by {tool_slug}",
                )
                reopened_count += 1
                continue

            v_code = str(viol.get("code") or "").strip().upper()
            v_type = extract_violation_defect_type(viol)
            is_pipeline_hold = v_code.startswith("FMT-") or v_type.startswith("FMT-")
            if max_per_type > 0 and not is_pipeline_hold and active_type_counts[v_type] >= max_per_type:
                continue
            active_type_counts[v_type] += 1

            new_iss = Issue.objects.create(
                job=job,
                frame=viol["frame"],
                position=viol["position"],
                owner=issue_owner,
                resolved=False,
            )
            has_track = viol["track_id"] is not None or decode_3d_binding(viol["position"])[0] is not None
            params_part = format_params_tag(viol["params"])
            frames_part = "" if has_track else format_frames_tag(viol["frames"])
            first_msg = (
                f"[{viol['code']}][{viol['severity']}][REF:{viol['ref_key']}] "
                f"{viol['message']}{params_part}{frames_part}"
            )
            Comment.objects.create(
                issue=new_iss,
                owner=issue_owner,
                message=first_msg,
            )
            ensure_issue_category_meta(
                new_iss,
                first_message=first_msg,
                category="prelabel",
                source="preqc_external",
                defect_code=viol["code"],
                ref_key=viol["ref_key"],
            )
            created_count += 1

        for canon, olds in existing_by_canon.items():
            if canon in by_canon:
                continue
            for iss, _st, _sev in olds:
                if not bool(iss.resolved):
                    iss.resolved = True
                    iss.save(update_fields=["resolved"])
                    Comment.objects.create(
                        issue=iss,
                        owner=issue_owner,
                        message=f"{RESOLVED_MARKER} Verified clean by {tool_slug}",
                    )
                    resolved_count += 1

    gate_status = (
        "PIPELINE_HOLD"
        if pipeline_hold_reasons
        else ("REWORK" if by_canon else "PASS")
    )
    return {
        "findings_count": len(by_canon),
        "created_count": created_count,
        "reopened_count": reopened_count,
        "resolved_count": resolved_count,
        "gate_status": gate_status,
        "pipeline_hold_reasons": pipeline_hold_reasons,
    }


def _record_tool_run_summary(
    tool_id: str,
    *,
    status: str,
    summary: str,
) -> None:
    def _mut(store: dict[str, Any]) -> None:
        tool = store["tools"].get(tool_id)
        if isinstance(tool, dict):
            tool["last_run_at"] = _now_iso()
            tool["last_run_status"] = status
            tool["last_run_summary"] = summary[:300]

    try:
        _atomic_update_store(_mut)
    except Exception:
        log.exception("Failed updating run summary for tool %s", tool_id)


def _apply_tool_response_payload(
    job: Any,
    tool: Mapping[str, Any],
    result_payload: Mapping[str, Any],
    *,
    actor_user: Any = None,
    actor_role: str | None = None,
) -> dict[str, Any]:
    tool_id = str(tool.get("id") or "")
    tool_slug = str(tool.get("slug") or "custom_tool")
    tool_type = str(tool.get("tool_type") or "qa")

    prelabel_summary = {
        "imported_tracks": 0,
        "imported_shapes": 0,
        "s0_captured": False,
        "format_findings": [],
    }
    if tool_type in ("prelabel", "both"):
        prelabel_summary = apply_tool_prelabels(
            job,
            result_payload,
            replace=bool(result_payload.get("replace_annotations", tool.get("replace_annotations", False))),
            capture_s0=bool(result_payload.get("capture_s0", tool.get("capture_s0", True))),
            actor=actor_user,
            trigger=f"tool:{tool_slug}",
        )

    raw_findings: list[Mapping[str, Any]] = []
    for f_item in prelabel_summary.get("format_findings") or []:
        if isinstance(f_item, Mapping):
            raw_findings.append(f_item)

    if tool_type in ("qa", "both") or raw_findings or "findings" in result_payload or "external_findings" in result_payload:
        ext_list = result_payload.get("findings")
        if ext_list is None:
            ext_list = result_payload.get("external_findings")
        if isinstance(ext_list, Sequence) and not isinstance(ext_list, str):
            for f_item in ext_list:
                if isinstance(f_item, Mapping):
                    raw_findings.append(f_item)

    qa_summary = {
        "findings_count": 0,
        "created_count": 0,
        "reopened_count": 0,
        "resolved_count": 0,
        "gate_status": "PASS",
        "pipeline_hold_reasons": [],
    }
    if tool_type in ("qa", "both") or raw_findings:
        qa_summary = sync_tool_qa_findings(
            job,
            tool_slug,
            raw_findings,
            actor_user=actor_user,
        )

    summary_txt = (
        f"tracks={prelabel_summary['imported_tracks']}, "
        f"shapes={prelabel_summary['imported_shapes']}, "
        f"+{qa_summary['created_count']} issues ({qa_summary['gate_status']})"
    )
    _record_tool_run_summary(tool_id, status="completed", summary=summary_txt)

    append_qc_event(
        int(job.id),
        event_type="custom_tool_executed",
        actor_role=actor_role,
        user_id=getattr(actor_user, "id", None),
        username=getattr(actor_user, "username", None),
        status=qa_summary["gate_status"],
        params={
            "tool_id": tool_id,
            "tool_slug": tool_slug,
            "tool_type": tool_type,
            "imported_tracks": prelabel_summary["imported_tracks"],
            "imported_shapes": prelabel_summary["imported_shapes"],
            "s0_captured": prelabel_summary["s0_captured"],
            "created_count": qa_summary["created_count"],
            "reopened_count": qa_summary["reopened_count"],
            "resolved_count": qa_summary["resolved_count"],
        },
    )

    return {
        "status": "completed",
        "job_id": int(job.id),
        "tool_id": tool_id,
        "tool_slug": tool_slug,
        "tool_type": tool_type,
        "imported_tracks": prelabel_summary["imported_tracks"],
        "imported_shapes": prelabel_summary["imported_shapes"],
        "s0_captured": prelabel_summary["s0_captured"],
        "findings": list(raw_findings),
        **qa_summary,
    }


def resolve_custom_tool(id_or_slug: str, *, store: Mapping[str, Any] | None = None) -> tuple[str, Mapping[str, Any]] | None:
    st = store if store is not None else _read_store()
    clean = str(id_or_slug or "").strip()
    if not clean:
        return None
    tools_map = st.get("tools") or {}
    if clean in tools_map and isinstance(tools_map[clean], Mapping):
        return (clean, tools_map[clean])
    clean_low = clean.lower()
    for tid, t in tools_map.items():
        if isinstance(t, Mapping) and str(t.get("slug") or "").strip().lower() == clean_low:
            return (str(tid), t)
    return None


def execute_custom_tool_for_job(
    job: Any,
    tool_id: str,
    *,
    actor_user: Any = None,
    actor_role: str | None = None,
    runtime_params: Mapping[str, Any] | None = None,
    callback_base_url: str = "",
) -> dict[str, Any]:
    """Invokes a registered custom Pre-labelling / QA tool for `job`.

    Supports both synchronous JSON responses (`200`/`201`) and asynchronous callback handoffs
    (`202` or `{"status": "accepted" | "running" | "queued"}`).
    """
    store = _read_store()
    clean_id = str(tool_id or "").strip()
    resolved_tool = resolve_custom_tool(clean_id, store=store)
    if resolved_tool is None:
        raise NotFound(f"Custom tool {clean_id!r} does not exist")
    clean_id, tool = resolved_tool

    seg = getattr(job, "segment", None)
    task = getattr(seg, "task", None) if seg is not None else None
    task_id = getattr(seg, "task_id", None) if seg is not None else None
    if not isinstance(task_id, int) and task is not None:
        task_id = getattr(task, "id", None)
    eff_task_id = int(task_id) if isinstance(task_id, int) and task_id > 0 else None

    if not _in_task_scope(tool, eff_task_id):
        raise PermissionDenied("This custom tool is not scoped to the current job's task")
    disabled_ids = set(get_task_overrides(eff_task_id, store=store)["disabled_tool_ids"])
    if not bool(tool.get("enabled", True)) or clean_id in disabled_ids:
        raise ValidationError(f"Custom tool {tool.get('name')!r} is disabled for this task")

    run_id = f"run_{uuid.uuid4().hex[:16]}"
    expires_ts = int(time.time()) + DEFAULT_CALLBACK_TTL_SEC
    cb_token = make_callback_token(run_id, int(job.id), clean_id, expires_ts)
    base_origin = str(callback_base_url or "").rstrip("/")
    callback_url = (
        f"{base_origin}/api/jobs/{int(job.id)}/tools/callback"
        if base_origin
        else f"/api/jobs/{int(job.id)}/tools/callback"
    )

    label_catalog = _extract_task_label_catalog(job)
    labels_list = [entry["name"] for entry in label_catalog.values()]
    start_frame = int(getattr(seg, "start_frame", 0) or 0)
    stop_frame = int(getattr(seg, "stop_frame", 0) or 0)
    project_id = getattr(task, "project_id", None) if task is not None else None

    request_body: dict[str, Any] = {
        "run_id": run_id,
        "tool": {
            "id": clean_id,
            "slug": str(tool.get("slug") or ""),
            "name": str(tool.get("name") or ""),
            "tool_type": str(tool.get("tool_type") or "qa"),
        },
        "job": {
            "id": int(job.id),
            "task_id": eff_task_id,
            "project_id": int(project_id) if isinstance(project_id, int) else None,
            "start_frame": start_frame,
            "stop_frame": stop_frame,
            "frame_count": max(0, stop_frame - start_frame + 1),
            "stage": str(getattr(job, "stage", "") or ""),
            "state": str(getattr(job, "state", "") or ""),
            "labels": labels_list,
        },
        "annotations": job_rows(job),
        "params": dict(runtime_params) if isinstance(runtime_params, Mapping) else {},
        "callback": {
            "url": callback_url,
            "token": cb_token,
            "expires_at_epoch": expires_ts,
            "header": "X-CVAT-Callback-Token",
        },
    }

    try:
        status_code, resp_bytes, duration_ms = _post_json_http(
            str(tool.get("endpoint_url") or ""),
            request_body,
            timeout_sec=int(tool.get("timeout_sec") or 30),
            secret=str(tool.get("secret") or ""),
            bearer_token=str(tool.get("bearer_token") or ""),
            extra_headers=tool.get("headers") if isinstance(tool.get("headers"), Mapping) else None,
            event_name=f"tool.execute.{tool.get('tool_type', 'qa')}",
            delivery_id=run_id,
        )
    except urllib.error.HTTPError as exc:
        err_detail = f"Tool endpoint returned HTTP {exc.code}: {exc.reason}"
        _record_tool_run_summary(clean_id, status="failed", summary=err_detail)
        raise ValidationError(err_detail) from exc
    except Exception as exc:
        err_detail = f"Tool endpoint request failed: {exc}"
        _record_tool_run_summary(clean_id, status="failed", summary=err_detail)
        raise ValidationError(err_detail) from exc

    parsed_resp: dict[str, Any] = {}
    if resp_bytes.strip():
        try:
            loaded = json.loads(resp_bytes.decode("utf-8"))
            if isinstance(loaded, dict):
                parsed_resp = loaded
        except ValueError as exc:
            _record_tool_run_summary(clean_id, status="failed", summary="Invalid JSON from tool")
            raise ValidationError("Custom tool endpoint returned invalid JSON") from exc

    resp_status = str(parsed_resp.get("status") or "").strip().lower()
    is_async = status_code == 202 or resp_status in ("accepted", "running", "queued", "pending")

    if is_async:
        def _register_async(st: dict[str, Any]) -> None:
            runs = st["async_runs"]
            if len(runs) >= MAX_ASYNC_RUN_HISTORY:
                oldest_keys = sorted(
                    runs.keys(),
                    key=lambda k: int((runs.get(k) or {}).get("expires_ts") or 0),
                )[: len(runs) - MAX_ASYNC_RUN_HISTORY + 1]
                for k in oldest_keys:
                    runs.pop(k, None)
            runs[run_id] = {
                "run_id": run_id,
                "job_id": int(job.id),
                "task_id": eff_task_id,
                "tool_id": clean_id,
                "tool_slug": str(tool.get("slug") or ""),
                "tool_type": str(tool.get("tool_type") or "qa"),
                "actor_user_id": getattr(actor_user, "id", None),
                "actor_username": getattr(actor_user, "username", None),
                "actor_role": actor_role,
                "status": "running",
                "created_at": _now_iso(),
                "expires_ts": expires_ts,
            }

        _atomic_update_store(_register_async)
        _record_tool_run_summary(clean_id, status="running", summary=f"Async run {run_id} queued")
        append_qc_event(
            int(job.id),
            event_type="custom_tool_queued",
            actor_role=actor_role,
            user_id=getattr(actor_user, "id", None),
            username=getattr(actor_user, "username", None),
            status="running",
            params={
                "run_id": run_id,
                "tool_id": clean_id,
                "tool_slug": str(tool.get("slug") or ""),
                "duration_ms": duration_ms,
            },
        )
        return {
            "status": "accepted",
            "run_id": run_id,
            "job_id": int(job.id),
            "tool_id": clean_id,
            "tool_slug": str(tool.get("slug") or ""),
            "callback_url": callback_url,
            "duration_ms": duration_ms,
        }

    result = _apply_tool_response_payload(
        job,
        tool,
        parsed_resp,
        actor_user=actor_user,
        actor_role=actor_role,
    )
    result["run_id"] = run_id
    result["duration_ms"] = duration_ms
    return result


def complete_async_tool_callback(
    job: Any,
    *,
    callback_token: str,
    payload: Mapping[str, Any],
) -> dict[str, Any]:
    """Verifies a run-scoped callback token and applies asynchronous pre-label / QA results."""
    run_entry = verify_callback_token(callback_token, job_id=int(job.id))
    run_id = str(run_entry["run_id"])
    tool_id = str(run_entry["tool_id"])

    store = _read_store()
    tool = (store.get("tools") or {}).get(tool_id)
    if not isinstance(tool, Mapping):
        tool = {
            "id": tool_id,
            "slug": str(run_entry.get("tool_slug") or "custom_tool"),
            "tool_type": str(run_entry.get("tool_type") or "qa"),
            "replace_annotations": False,
            "capture_s0": True,
        }

    def _consume_run(st: dict[str, Any]) -> None:
        cur = st["async_runs"].get(run_id)
        if not isinstance(cur, dict) or cur.get("status") != "running":
            raise PermissionDenied("Callback token was already consumed")
        cur["status"] = "failed" if str(payload.get("status") or "").lower() == "failed" else "completed"
        cur["completed_at"] = _now_iso()

    _atomic_update_store(_consume_run)

    if str(payload.get("status") or "").strip().lower() == "failed":
        err_msg = str(payload.get("error") or "Async tool reported failure")[:300]
        _record_tool_run_summary(tool_id, status="failed", summary=err_msg)
        append_qc_event(
            int(job.id),
            event_type="custom_tool_failed",
            actor_role=run_entry.get("actor_role"),
            user_id=run_entry.get("actor_user_id"),
            username=run_entry.get("actor_username"),
            status="failed",
            params={"run_id": run_id, "tool_id": tool_id, "error": err_msg},
        )
        return {
            "status": "failed",
            "run_id": run_id,
            "job_id": int(job.id),
            "tool_id": tool_id,
            "error": err_msg,
        }

    actor_obj = None
    actor_uid = run_entry.get("actor_user_id")
    if isinstance(actor_uid, int) and actor_uid > 0:
        try:
            from django.contrib.auth import get_user_model

            actor_obj = get_user_model().objects.filter(id=actor_uid).first()
        except Exception:
            actor_obj = None

    result = _apply_tool_response_payload(
        job,
        tool,
        payload,
        actor_user=actor_obj,
        actor_role=str(run_entry.get("actor_role") or "") or None,
    )
    result["run_id"] = run_id
    return result
