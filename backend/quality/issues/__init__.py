"""JobIssue lifecycle, CVAT issue ingestion, tamper defenses, Two-Gate checks, and PM adjudication."""

from __future__ import annotations

from .errors import materialize_reject_errors
from .fetch import CvatIssueSnapshot, fetch_cvat_issue_snapshot
from .gates import (
    acceptance_blocking_batch_ids,
    acceptance_blocking_issues,
    acceptance_blocking_issues_for_jobs,
    is_authorized_qc_actor,
    submit_blocking_issues,
)
from .ingest import import_job_issues, upsert_job_issues
from .lifecycle import (
    address_job_issue,
    dispute_job_issue,
    reopen_job_issue,
    resolve_job_issue,
)
from .ruling import pm_rule_job_issue, resolve_annotator_request_atomic

__all__ = [
    "CvatIssueSnapshot",
    "acceptance_blocking_batch_ids",
    "acceptance_blocking_issues",
    "acceptance_blocking_issues_for_jobs",
    "address_job_issue",
    "dispute_job_issue",
    "fetch_cvat_issue_snapshot",
    "import_job_issues",
    "is_authorized_qc_actor",
    "materialize_reject_errors",
    "pm_rule_job_issue",
    "reopen_job_issue",
    "resolve_annotator_request_atomic",
    "resolve_job_issue",
    "submit_blocking_issues",
    "upsert_job_issues",
]
