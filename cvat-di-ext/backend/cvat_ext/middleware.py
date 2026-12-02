# SPDX-License-Identifier: MIT
# pyright: reportMissingImports=false, reportMissingModuleSource=false

from __future__ import annotations

import json
from collections.abc import Callable
from functools import lru_cache
from typing import Any, cast

from django.http.request import RawPostDataException

from cvat_ext.defect_matrix import rebind_detached_3d_issues_for_job
from cvat_ext.issue_gate import (
    ISSUE_PREFIX,
    extract_3d_issue_binding,
    record_recent_qc_client_events,
)
from cvat_ext.qc_event_log import append_qc_event

MIDDLEWARE_ACTIVE_ATTR = "_cvat_ext_middleware_active"
_PRECACHE_JSON_POST_PATHS = frozenset({"/api/issues", "/api/events"})


def _safe_read_request_body(request: Any) -> bytes | None:
    try:
        raw = getattr(request, "body", b"")
    except (RawPostDataException, AttributeError, ValueError):
        return None
    return bytes(raw) if isinstance(raw, (bytes, bytearray)) else None


def _parse_json_object(raw_body: bytes | None) -> dict[str, Any] | None:
    if not raw_body:
        return None
    try:
        parsed = json.loads(raw_body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, AttributeError):
        return None
    return parsed if isinstance(parsed, dict) else None


@lru_cache(maxsize=1)
def _post_action_viewsets() -> tuple[type[Any], type[Any], type[Any]]:
    from cvat.apps.engine.views import IssueViewSet, JobViewSet
    from cvat.apps.events.views import EventsViewSet

    return (
        cast(type[Any], JobViewSet),
        cast(type[Any], EventsViewSet),
        cast(type[Any], IssueViewSet),
    )


class IssueGatePostActionMiddleware:
    """Executes post-request side effects (3D issue track/shape rebinding after PUT/PATCH
    annotations, and QC client frame-dwell telemetry recording after POST events) outside
    of DRF response renderers.
    """

    def __init__(self, get_response: Callable[[Any], Any]) -> None:
        self.get_response = get_response

    def __call__(self, request: Any) -> Any:
        setattr(request, MIDDLEWARE_ACTIVE_ATTR, True)
        method = str(getattr(request, "method", "")).upper()
        cached_body: bytes | None = None
        if method == "POST":
            path = str(getattr(request, "path", "")).rstrip("/")
            if path in _PRECACHE_JSON_POST_PATHS:
                cached_body = _safe_read_request_body(request)

        response = self.get_response(request)
        status_code = int(getattr(response, "status_code", 200))
        if status_code >= 400:
            return response

        match = getattr(request, "resolver_match", None)
        func = getattr(match, "func", None) if match is not None else None
        view_cls = getattr(func, "cls", None) if func is not None else None
        actions = getattr(func, "actions", None) if func is not None else None
        action = actions.get(method.lower()) if isinstance(actions, dict) else None

        if view_cls is None:
            return response

        vsets = _post_action_viewsets()
        job_viewset_cls = vsets[0]
        events_viewset_cls = vsets[1]
        issue_viewset_cls = vsets[2] if len(vsets) > 2 else None

        if (
            issue_viewset_cls is not None
            and isinstance(view_cls, type)
            and issubclass(view_cls, issue_viewset_cls)
            and action == "create"
            and method == "POST"
        ):
            data = getattr(response, "data", None)
            if isinstance(data, dict) and isinstance(data.get("job"), int):
                job_id_int = int(data["job"])
                user_obj = getattr(request, "user", None)
                raw_uid = getattr(user_obj, "id", None)
                uid_val = int(raw_uid) if isinstance(raw_uid, int) and not isinstance(raw_uid, bool) else None
                uname_val = getattr(user_obj, "username", None)
                pos = data.get("position")
                track_id, shape_id = extract_3d_issue_binding(pos if isinstance(pos, list) else None)
                code: str | None = data.get("defect_code") if isinstance(data.get("defect_code"), str) else None
                severity: str | None = data.get("severity") if isinstance(data.get("severity"), str) else None
                if not code:
                    raw_msg = ""
                    req_body = _parse_json_object(
                        cached_body if cached_body is not None else _safe_read_request_body(request)
                    )
                    if req_body is not None:
                        raw_msg = str(req_body.get("message") or "").strip()
                    if not raw_msg:
                        comments = data.get("comments")
                        if isinstance(comments, list) and comments and isinstance(comments[0], dict):
                            raw_msg = str(comments[0].get("message") or "").strip()
                    if raw_msg and (m := ISSUE_PREFIX.match(raw_msg)):
                        code = m.group("code")
                        severity = m.group("severity")

                actor_role: str | None = None
                job_stage: str | None = None
                task_id_val: int | None = None
                project_id_val: int | None = None
                try:
                    from cvat.apps.engine import models as engine_models
                    from cvat_ext import issue_gate

                    job_obj = (
                        engine_models.Job.objects.select_related("segment__task__project")
                        .filter(id=job_id_int)
                        .first()
                    )
                    if job_obj is not None:
                        if isinstance(getattr(job_obj, "stage", None), str):
                            job_stage = str(job_obj.stage)
                        seg = getattr(job_obj, "segment", None)
                        if seg is not None:
                            if isinstance(getattr(seg, "task_id", None), int) and not isinstance(seg.task_id, bool):
                                task_id_val = int(seg.task_id)
                            t_obj = getattr(seg, "task", None)
                            if (
                                t_obj is not None
                                and isinstance(getattr(t_obj, "project_id", None), int)
                                and not isinstance(t_obj.project_id, bool)
                            ):
                                project_id_val = int(t_obj.project_id)
                        resolve_fn = getattr(issue_gate, "resolve_user_qc_role", None)
                        if callable(resolve_fn):
                            actor_role = str(resolve_fn(request, job_obj))
                except Exception:
                    pass

                append_qc_event(
                    job_id_int,
                    event_type="issue_created",
                    project_id=project_id_val,
                    task_id=task_id_val,
                    stage=job_stage,
                    actor_role=actor_role,
                    user_id=uid_val,
                    username=uname_val,
                    issue_id=int(data["id"]) if isinstance(data.get("id"), int) else None,
                    track_id=track_id,
                    shape_id=shape_id,
                    frame=int(data["frame"]) if isinstance(data.get("frame"), int) else None,
                    code=code,
                    severity=severity,
                    status="open",
                )

        elif (
            isinstance(view_cls, type)
            and issubclass(view_cls, job_viewset_cls)
            and action == "annotations"
            and method in ("PUT", "PATCH")
        ):
            kwargs = getattr(match, "kwargs", {}) or {}
            job_id = kwargs.get("pk")
            if job_id is not None and str(job_id).isdigit():
                rebind_detached_3d_issues_for_job(int(job_id))

        elif (
            isinstance(view_cls, type)
            and issubclass(view_cls, events_viewset_cls)
            and method == "POST"
        ):
            from django.conf import settings as dj_settings

            if getattr(dj_settings, "QC_SAMPLING_GATE_POLICY", "off") != "off":
                data = getattr(response, "data", None)
                if not isinstance(data, dict):
                    data = _parse_json_object(
                        cached_body if cached_body is not None else _safe_read_request_body(request)
                    )
                raw_events = data.get("events") if isinstance(data, dict) else None
                if isinstance(raw_events, list) and raw_events:
                    typed_events = [ev for ev in raw_events if isinstance(ev, dict)]
                    if typed_events:
                        user_obj = getattr(request, "user", None)
                        raw_uid = getattr(user_obj, "id", None)
                        user_id = int(raw_uid) if isinstance(raw_uid, int) else None
                        record_recent_qc_client_events(user_id=user_id, events=typed_events)

        return response
