"""DRF exception handler emitting safe operational logs for 5xx/unhandled and 403/429 responses."""

from __future__ import annotations

import logging
from contextlib import suppress
from http import HTTPStatus
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from rest_framework.response import Response

logger = logging.getLogger(__name__)


def mark_request_logged(request: Any, status_code: int) -> None:
    """Tag the underlying Django HttpRequest so django.request does not duplicate this log line."""
    django_request = getattr(request, "_request", request)
    if django_request is not None:
        with suppress(Exception):
            django_request._vanohub_logged_status = status_code


class SkipAlreadyLoggedApiResponseFilter(logging.Filter):
    """Drop duplicate django.request log records already logged by config.exceptions or accounts.views."""

    def filter(self, record: logging.LogRecord) -> bool:
        request = getattr(record, "request", None)
        if request is None:
            return True
        logged_status = getattr(request, "_vanohub_logged_status", None)
        record_status = getattr(record, "status_code", None)
        return not (logged_status is not None and record_status == logged_status)


def _log_api_exception(exc: Exception, context: dict[str, Any], response: Response | None) -> None:
    status_code = response.status_code if response is not None else int(HTTPStatus.INTERNAL_SERVER_ERROR)
    if status_code < int(HTTPStatus.INTERNAL_SERVER_ERROR) and status_code not in (
        int(HTTPStatus.FORBIDDEN),
        int(HTTPStatus.TOO_MANY_REQUESTS),
    ):
        return

    request = context.get("request")
    view = context.get("view")
    method = getattr(request, "method", "-")
    path = getattr(request, "path", "-")
    user = getattr(request, "user", None)
    user_id = user.pk if user is not None and getattr(user, "is_authenticated", False) else None
    view_name = getattr(view, "basename", None) or (type(view).__name__ if view is not None else "-")
    action = getattr(view, "action", None) or "-"
    exc_name = type(exc).__name__

    if status_code >= int(HTTPStatus.INTERNAL_SERVER_ERROR):
        logger.error(
            "api.exception method=%s path=%s view=%s action=%s user_id=%s status=%s exc=%s",
            method,
            path,
            view_name,
            action,
            user_id,
            status_code,
            exc_name,
            exc_info=exc,
        )
    else:
        logger.warning(
            "api.denied method=%s path=%s view=%s action=%s user_id=%s status=%s exc=%s",
            method,
            path,
            view_name,
            action,
            user_id,
            status_code,
            exc_name,
        )
    mark_request_logged(request, status_code)


def vanohub_exception_handler(exc: Exception, context: dict[str, Any]) -> Response | None:
    """Delegate to DRF's default exception handler and emit structured operational logs without altering responses."""
    from rest_framework.views import exception_handler as drf_exception_handler

    response = drf_exception_handler(exc, context)
    try:
        _log_api_exception(exc, context, response)
    except Exception:
        logger.warning("Failed to record operational API exception log", exc_info=True)
    return response
