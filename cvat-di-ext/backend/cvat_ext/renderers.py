# SPDX-License-Identifier: MIT
# pyright: reportMissingImports=false, reportMissingModuleSource=false

from __future__ import annotations

from collections.abc import Mapping
from functools import lru_cache
from typing import TYPE_CHECKING, Any, cast

from cvat_ext.defect_matrix import rebind_detached_3d_issues_for_job
from cvat_ext.issue_gate import record_recent_qc_client_events, summarize_issue_metadata
from cvat_ext.middleware import MIDDLEWARE_ACTIVE_ATTR

if TYPE_CHECKING:
    models: Any
    Prefetch: Any

    class _BaseRendererStub:
        def render(
            self,
            data: Any,
            accepted_media_type: str | None = None,
            renderer_context: Mapping[str, Any] | None = None,
        ) -> Any: ...

    CVATAPIRenderer = _BaseRendererStub
    JSONRenderer = _BaseRendererStub
    BrowsableAPIRenderer = _BaseRendererStub
else:
    from django.db.models import Prefetch
    from rest_framework.renderers import BrowsableAPIRenderer, JSONRenderer

    from cvat.apps.engine import models
    from cvat.apps.engine.renderers import CVATAPIRenderer


@lru_cache(maxsize=1)
def _hooked_viewsets() -> tuple[type[Any], type[Any], type[Any]]:
    from cvat.apps.engine.views import IssueViewSet, JobViewSet
    from cvat.apps.events.views import EventsViewSet

    return (
        cast(type[Any], IssueViewSet),
        cast(type[Any], JobViewSet),
        cast(type[Any], EventsViewSet),
    )


def _enrich_or_record(data: Any, renderer_context: Mapping[str, Any] | None) -> Any:
    if not renderer_context:
        return data

    response: Any = renderer_context.get("response")
    if response is not None and int(getattr(response, "status_code", 200)) >= 400:
        return data

    view: Any = renderer_context.get("view")
    request: Any = renderer_context.get("request")
    if view is None:
        return data

    issue_viewset_cls, job_viewset_cls, events_viewset_cls = _hooked_viewsets()
    middleware_handled = bool(getattr(request, MIDDLEWARE_ACTIVE_ATTR, False))

    # Fallback when called outside middleware in unit tests; in live requests
    # IssueGatePostActionMiddleware executes these post-response side effects.
    if (
        not middleware_handled
        and isinstance(view, job_viewset_cls)
        and getattr(view, "action", None) == "annotations"
        and request is not None
        and getattr(request, "method", "") in ("PUT", "PATCH")
    ):
        job_obj: Any = getattr(view, "_object", None)
        view_kwargs = cast(Mapping[str, Any], getattr(view, "kwargs", {}) or {})
        job_id: Any = getattr(job_obj, "id", None) or view_kwargs.get("pk")
        if job_id is not None and str(job_id).isdigit():
            rebind_detached_3d_issues_for_job(int(job_id))
        return data

    if not isinstance(data, dict):
        return data

    payload = cast(dict[str, Any], data)

    if not middleware_handled and isinstance(view, events_viewset_cls) and request is not None:
        if getattr(settings, "QC_SAMPLING_GATE_POLICY", "off") != "off":
            raw_events: Any = payload.get("events")
            if isinstance(raw_events, list) and raw_events:
                typed_events: list[dict[str, Any]] = [
                    cast(dict[str, Any], ev)
                    for ev in cast(list[Any], raw_events)
                    if isinstance(ev, dict)
                ]
                if typed_events:
                    user_obj: Any = getattr(request, "user", None)
                    raw_uid: Any = getattr(user_obj, "id", None)
                    user_id: int | None = int(raw_uid) if isinstance(raw_uid, int) else None
                    record_recent_qc_client_events(
                        user_id=user_id,
                        events=typed_events,
                    )
        return payload

    if not isinstance(view, issue_viewset_cls):
        return payload

    items: list[dict[str, Any]] = []
    raw_results: Any = payload.get("results")
    if isinstance(raw_results, list):
        for raw_item in cast(list[Any], raw_results):
            if isinstance(raw_item, dict):
                typed_item = cast(dict[str, Any], raw_item)
                if isinstance(typed_item.get("id"), int):
                    items.append(typed_item)
    elif isinstance(payload.get("id"), int) and "position" in payload:
        items = [payload]

    if not items:
        return payload

    issue_ids: list[int] = [int(it["id"]) for it in items]
    comments_prefetch: Any = Prefetch(
        "comments",
        queryset=models.Comment.objects.only("id", "issue_id", "message").order_by("id"),
    )
    queried_issues: list[Any] = list(
        models.Issue.objects.filter(id__in=issue_ids)
        .select_related("qc_category_meta__dismissed_by")
        .only(
            "id",
            "resolved",
            "position",
            "qc_category_meta__id",
            "qc_category_meta__category",
            "qc_category_meta__source",
            "qc_category_meta__defect_code",
            "qc_category_meta__ref_key",
            "qc_category_meta__is_dismissed_fp",
            "qc_category_meta__dismiss_reason",
            "qc_category_meta__dismissed_at",
            "qc_category_meta__dismissed_by__id",
            "qc_category_meta__dismissed_by__username",
        )
        .prefetch_related(comments_prefetch)
    )
    issues_by_id: dict[int, Any] = {
        int(getattr(iss, "id")): iss for iss in queried_issues
    }
    for item in items:
        iss: Any = issues_by_id.get(int(item["id"]))
        if iss is not None:
            meta = summarize_issue_metadata(iss)
            item["resolution_status"] = meta["resolution_status"]
            item["defect_code"] = meta["defect_code"]
            item["primary_category"] = meta["primary_category"]
            item["severity"] = meta["severity"]
            item["bound_track_id"] = meta["bound_track_id"]
            item["bound_shape_id"] = meta["bound_shape_id"]
            item["params"] = meta["params"]
            item["frames_span"] = meta["frames_span"]
            item["issue_category"] = meta["issue_category"]
            item["issue_source"] = meta["issue_source"]
            item["is_dismissed_fp"] = meta["is_dismissed_fp"]
            item["dismissed_by"] = meta["dismissed_by"]
            item["dismiss_reason"] = meta["dismiss_reason"]
            item["dismissed_at"] = meta["dismissed_at"]

    return payload


class IssueGateCVATRenderer(CVATAPIRenderer):
    def render(
        self,
        data: Any,
        accepted_media_type: str | None = None,
        renderer_context: Mapping[str, Any] | None = None,
    ) -> Any:
        enriched = _enrich_or_record(data, renderer_context)
        return super().render(enriched, accepted_media_type, renderer_context)


class IssueGateJSONRenderer(JSONRenderer):
    def render(
        self,
        data: Any,
        accepted_media_type: str | None = None,
        renderer_context: Mapping[str, Any] | None = None,
    ) -> Any:
        enriched = _enrich_or_record(data, renderer_context)
        return super().render(enriched, accepted_media_type, renderer_context)


class IssueGateBrowsableRenderer(BrowsableAPIRenderer):
    def render(
        self,
        data: Any,
        accepted_media_type: str | None = None,
        renderer_context: Mapping[str, Any] | None = None,
    ) -> Any:
        enriched = _enrich_or_record(data, renderer_context)
        return super().render(enriched, accepted_media_type, renderer_context)
