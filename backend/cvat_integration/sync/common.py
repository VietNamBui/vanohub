"""Shared constants, remote dataclasses, and status mapping helpers for CVAT sync."""

from __future__ import annotations

import logging
import sys
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError as PydanticValidationError

from accounts.models import User
from jobs.models import Job, JobStatus
from projects.models import Batch, DataStatus, EscalationPolicy, Project, UserNotification
from projects.notifications import notify_batch_ready_for_qc2
from quality.issues import CvatIssueSnapshot

from ..client import CvatError
from ..models import CvatAccount
from ..schemas import CvatJobPayload, CvatTaskPayload

logger = logging.getLogger(__name__)


def _sync_pkg() -> Any:
    return sys.modules[__package__ or "cvat_integration.sync"]


_SYNC_ORGS_LOCK_NS = 0x5648534F
_SYNC_ORG_LOCK_NS = 0x56485359
_DEFAULT_SYNC_TIMEOUT_SECONDS = 300.0

# Các trạng thái còn được phép nhận tiến độ một chiều từ CVAT.
# KHÔNG bao gồm QC1_PASSED / PENDING_QC2 / APPROVED / DELIVERED để không bao giờ kéo lùi sau QC1.
SYNCABLE_STATUSES: set[str] = {
    JobStatus.PENDING_ANNOTATION,
    JobStatus.ANNOTATING,
    JobStatus.REWORK,
    JobStatus.PENDING_QC1,
    JobStatus.QC1_REVIEWING,
}

PRE_QC1_CVAT_STATES: set[tuple[str, str]] = {
    ("annotation", "completed"),
    ("validation", "new"),
}

POST_QC1_CVAT_STATES: set[tuple[str, str]] = {
    ("validation", "completed"),
    ("acceptance", "new"),
    ("acceptance", "in progress"),
    ("acceptance", "completed"),
}

GATED_CVAT_STATES: set[tuple[str, str]] = PRE_QC1_CVAT_STATES | POST_QC1_CVAT_STATES

# (stage, state) của CVAT → trạng thái mặc định VanoHub (post-QC1 được Hybrid A2 xét theo batch.qc2_confirmed_at).
CVAT_STATUS_MAP: dict[tuple[str, str], str] = {
    ("annotation", "new"): JobStatus.PENDING_ANNOTATION,
    ("annotation", "in progress"): JobStatus.ANNOTATING,
    ("annotation", "rejected"): JobStatus.REWORK,
    ("annotation", "completed"): JobStatus.PENDING_QC1,
    ("validation", "new"): JobStatus.PENDING_QC1,
    ("validation", "in progress"): JobStatus.QC1_REVIEWING,
    ("validation", "rejected"): JobStatus.REWORK,
    ("validation", "completed"): JobStatus.QC1_PASSED,
    ("acceptance", "new"): JobStatus.QC1_PASSED,
    ("acceptance", "in progress"): JobStatus.QC1_PASSED,
    ("acceptance", "completed"): JobStatus.QC1_PASSED,
}

PM_ORG_ROLES: set[str] = {"owner", "maintainer"}


@dataclass
class _RemoteJobEntry:
    payload: CvatJobPayload
    object_count: int | None = None
    job_meta: Any = None
    missing: bool = False
    issue_snapshot: CvatIssueSnapshot | None = None
    issue_fetch_error: str | None = None


@dataclass
class _RemoteTaskEntry:
    raw: dict[str, Any]
    skipped_foreign: bool = False
    missing_error: str | None = None
    jobs: list[_RemoteJobEntry] = field(default_factory=list)


@dataclass
class _RemoteProjectEntry:
    raw: dict[str, Any]
    skipped_foreign: bool = False
    missing: bool = False
    tasks: list[_RemoteTaskEntry] = field(default_factory=list)


def _parse_task(raw: Any) -> CvatTaskPayload:
    try:
        return CvatTaskPayload.model_validate(raw)
    except PydanticValidationError as exc:
        logger.warning("CVAT task payload invalid: %s", exc.errors(include_url=False, include_input=False))
        raise CvatError("Dữ liệu CVAT task không hợp lệ.") from exc


def _parse_job(raw: Any) -> CvatJobPayload:
    try:
        return CvatJobPayload.model_validate(raw)
    except PydanticValidationError as exc:
        logger.warning("CVAT job payload invalid: %s", exc.errors(include_url=False, include_input=False))
        raise CvatError("Dữ liệu CVAT job không hợp lệ.") from exc


def _is_annotation_job(cvat_job: CvatJobPayload) -> bool:
    return cvat_job.type in ("", "annotation")


def _user_id(obj: Any) -> int | None:
    """ID user CVAT trong trường assignee/owner (CVAT trả object {"id", "username"} hoặc null)."""
    if isinstance(obj, dict):
        uid = obj.get("id")
        return uid if isinstance(uid, int) and not isinstance(uid, bool) else None
    return None


def _linked_users() -> dict[int, User]:
    return {a.cvat_user_id: a.user for a in CvatAccount.objects.select_related("user")}


def _map_cvat_status(stage: str, state: str, *, batch: Batch) -> str | None:
    """Ánh xạ (stage, state) CVAT sang JobStatus theo Hybrid A2 gate."""
    if (stage, state) in POST_QC1_CVAT_STATES:
        return JobStatus.PENDING_QC2 if batch.qc2_confirmed_at is not None else JobStatus.QC1_PASSED
    return CVAT_STATUS_MAP.get((stage, state))


def _maybe_notify_batch_ready_for_qc2(project: Project, batch: Batch, actor: Any = None) -> None:
    """Gửi thông báo Task sẵn sàng xác nhận QC2 nếu chưa có thông báo đang ghim cho task."""
    if batch.qc2_confirmed_at is not None:
        return
    if UserNotification.objects.filter(
        project=project,
        batch=batch,
        category=UserNotification.Category.REVIEW_NEEDED,
        is_pinned_pending=True,
    ).exists():
        return
    # Sự kiện đạt QC1 diễn ra trên CVAT, nên không loại trừ PM chạy đồng bộ khỏi danh sách nhận thông báo.
    notify_batch_ready_for_qc2(project, batch, actor=None)


def _is_workflow_frozen(job: Job) -> bool:
    """Job không được phép tự chuyển trạng thái khi bị khoá, escalated theo BLOCK, hoặc batch/dataset đóng."""
    escalated_blocked = job.is_escalated and job.project.escalation_policy == EscalationPolicy.BLOCK
    return (
        job.is_locked
        or escalated_blocked
        or job.status == JobStatus.DELIVERED
        or job.batch.status != DataStatus.ACTIVE
        or job.dataset.status != DataStatus.ACTIVE
    )


def _next_cvat_status(
    job: Job,
    stage: str,
    state: str,
    prev_stage: str,
    prev_state: str,
) -> str | None:
    """Chỉ cho phép CVAT đẩy tiến độ một chiều trong SYNCABLE_STATUSES, không ghi đè workflow VanoHub."""
    if _is_workflow_frozen(job) or job.status not in SYNCABLE_STATUSES:
        return None
    mapped = _map_cvat_status(stage, state, batch=job.batch)
    if not mapped or mapped == job.status:
        return None
    if job.status == JobStatus.PENDING_ANNOTATION:
        if mapped == JobStatus.ANNOTATING:
            return JobStatus.ANNOTATING
        if job.rework_round == 0 and job.total_rework_rounds == 0 and mapped == JobStatus.PENDING_QC1:
            return JobStatus.PENDING_QC1
        return None
    if job.status == JobStatus.ANNOTATING:
        if job.rework_round == 0 and job.total_rework_rounds == 0 and mapped == JobStatus.PENDING_QC1:
            return JobStatus.PENDING_QC1
        if (stage, state) == ("annotation", "rejected") and (prev_stage, prev_state) != ("annotation", "rejected"):
            return JobStatus.REWORK
        return None
    if job.status == JobStatus.QC1_REVIEWING:
        if (stage, state) == ("validation", "rejected") and (prev_stage, prev_state) != ("validation", "rejected"):
            return JobStatus.REWORK
        if (stage, state) in POST_QC1_CVAT_STATES and (prev_stage, prev_state) not in POST_QC1_CVAT_STATES:
            return mapped
        return None
    return None



def _mark_batch_source_missing(batch: Batch, *, now: Any, error_msg: str) -> int:
    """Đánh dấu Batch mất nguồn trên CVAT và lan truyền source_missing=True xuống các Job mở/chưa khoá."""
    if batch.status == DataStatus.DELIVERED:
        return 0
    batch.source_missing = True
    batch.last_synced_at = now
    batch.last_sync_status = Batch.SyncStatus.ERROR
    batch.last_sync_error = error_msg
    batch.save(update_fields=["source_missing", "last_synced_at", "last_sync_status", "last_sync_error"])
    if batch.status != DataStatus.ACTIVE or batch.dataset.status != DataStatus.ACTIVE:
        return 0
    child_jobs = list(
        Job.objects.select_for_update(of=("self",))
        .filter(batch=batch, cvat_job_id__isnull=False, source_missing=False, is_locked=False)
        .exclude(status=JobStatus.DELIVERED)
        .order_by("id")
    )
    if child_jobs:
        Job.objects.filter(pk__in=[j.pk for j in child_jobs]).update(source_missing=True, updated_at=now)
    return len(child_jobs)
