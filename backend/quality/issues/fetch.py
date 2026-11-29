"""Snapshot fetching of CVAT issues and comments outside DB transactions."""

from __future__ import annotations

import inspect
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from django.utils import timezone

from cvat_integration.client import CvatError, _validate_model
from cvat_integration.schemas import CvatCommentPayload, CvatIssuePayload


@dataclass(frozen=True)
class CvatIssueSnapshot:
    fetched_at: datetime
    issues: list[CvatIssuePayload]
    comments: list[CvatCommentPayload]


def _call_issue_fetcher(
    fn: Any,
    cvat_job_id: int,
    *,
    timeout: float | None,
    max_duration_seconds: float | None,
) -> Any:
    kwargs: dict[str, Any] = {}
    if timeout is not None or max_duration_seconds is not None:
        try:
            sig = inspect.signature(fn)
            has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
            if timeout is not None and (has_var_kw or "timeout" in sig.parameters):
                kwargs["timeout"] = timeout
            if max_duration_seconds is not None and (has_var_kw or "max_duration_seconds" in sig.parameters):
                kwargs["max_duration_seconds"] = max_duration_seconds
        except (TypeError, ValueError):
            pass
    return fn(cvat_job_id, **kwargs)


def fetch_cvat_issue_snapshot(
    cvat_job_id: int,
    client: Any,
    *,
    timeout: float | None = None,
    max_duration_seconds: float | None = None,
) -> CvatIssueSnapshot:
    """Fetch and strictly validate CVAT issues + comments outside any DB transaction."""
    fetched_at = timezone.now()
    raw_issues = _call_issue_fetcher(
        client.list_job_issues,
        cvat_job_id,
        timeout=timeout,
        max_duration_seconds=max_duration_seconds,
    )
    if not isinstance(raw_issues, list):
        raise CvatError(f"CVAT trả danh sách issue không hợp lệ cho job {cvat_job_id}.")

    deduped_issues: dict[int, CvatIssuePayload] = {}
    for raw in raw_issues:
        parsed = _validate_model(CvatIssuePayload, raw, f"issues(job={cvat_job_id})")
        if parsed.job != cvat_job_id:
            raise CvatError(f"CVAT trả issue #{parsed.id} thuộc job {parsed.job}, không khớp job {cvat_job_id}.")
        deduped_issues[parsed.id] = parsed
    issues = [deduped_issues[k] for k in sorted(deduped_issues)]

    comments: list[CvatCommentPayload] = []
    if issues:
        raw_comments = _call_issue_fetcher(
            client.list_job_comments,
            cvat_job_id,
            timeout=timeout,
            max_duration_seconds=max_duration_seconds,
        )
        if not isinstance(raw_comments, list):
            raise CvatError(f"CVAT trả danh sách comment không hợp lệ cho job {cvat_job_id}.")
        deduped_comments: dict[int, CvatCommentPayload] = {}
        for raw in raw_comments:
            parsed_comment = _validate_model(CvatCommentPayload, raw, f"comments(job={cvat_job_id})")
            deduped_comments[parsed_comment.id] = parsed_comment
        comments = [deduped_comments[k] for k in sorted(deduped_comments)]

    return CvatIssueSnapshot(fetched_at=fetched_at, issues=issues, comments=comments)
