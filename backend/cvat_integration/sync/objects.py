"""Object count reconciliation and CVAT issue prefetch helpers."""

from __future__ import annotations

import inspect
import time
from typing import Any

from django.db import transaction
from django.utils import timezone

from analytics.metrics import _count_unique_error_targets
from jobs.models import (
    ACTIVE_ANNOTATOR_STATUSES,
    DailyOutputRecord,
    Job,
    JobStatus,
    ObjectCountLog,
    ReworkScope,
    record_daily_output,
)
from jobs.submissions import log_object_count
from projects.models import Batch, DataStatus, Project
from quality.issues import CvatIssueSnapshot, fetch_cvat_issue_snapshot
from quality.models import AuditSample

from ..client import CvatClient, CvatError, CvatNotFoundError
from ..schemas import CvatJobPayload
from .common import GATED_CVAT_STATES, SYNCABLE_STATUSES, _is_workflow_frozen, _next_cvat_status, logger


def _uses_batched_annotation_context(client: Any) -> bool:
    return (
        isinstance(client, CvatClient)
        and type(client).count_job_objects is CvatClient.count_job_objects
        and "count_job_objects" not in vars(client)
    )


def _count_job_objects_safe(
    client: Any,
    cvat_job: CvatJobPayload,
    *,
    prefetched_contexts: dict[int, tuple[Any, Any]] | None = None,
) -> int:
    if _uses_batched_annotation_context(client):
        if prefetched_contexts is not None and cvat_job.id in prefetched_contexts:
            payload, meta = prefetched_contexts[cvat_job.id]
        else:
            payload, meta = client.fetch_job_annotation_context(cvat_job.id)
            if prefetched_contexts is not None:
                prefetched_contexts[cvat_job.id] = (payload, meta)
        count = client.count_objects_from_context(
            payload,
            meta,
            start_frame=cvat_job.start_frame,
            stop_frame=cvat_job.stop_frame,
        )
    elif isinstance(client, CvatClient):
        count = client.count_job_objects(
            cvat_job.id,
            start_frame=cvat_job.start_frame,
            stop_frame=cvat_job.stop_frame,
        )
    else:
        count = client.count_job_objects(cvat_job.id)
    if not isinstance(count, int) or isinstance(count, bool) or count < 0:
        raise CvatError(f"Số object trả về từ CVAT không hợp lệ: {count!r}")
    return count


def _supports_included_frames(client: Any) -> bool:
    if isinstance(client, CvatClient):
        return True
    fn = getattr(client, "count_job_objects", None)
    if not callable(fn):
        return False
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    return any(
        name == "included_frames" or param.kind == inspect.Parameter.VAR_KEYWORD
        for name, param in sig.parameters.items()
    )


_FROZEN_SAMPLE_BACKFILL_EXCLUDED_JOB_STATUSES: tuple[str, ...] = (
    JobStatus.PENDING_ANNOTATION,
    JobStatus.ANNOTATING,
    JobStatus.REWORK,
    JobStatus.PENDING_QC1,
    JobStatus.QC1_REVIEWING,
)


def _sync_checked_sample_counts(
    client: Any,
    cvat_jobs_by_id: dict[int, CvatJobPayload],
    *,
    project: Project,
    batch: Batch | None = None,
    prefetched_contexts: dict[int, tuple[Any, Any]] | None = None,
) -> None:
    """Điền checked_object_count cho AuditSample có job CVAT và sample.frames ngoài atomic block.

    Không bao giờ ghi bù ngược lại cho mẫu đã REJECT hoặc job đã quay về annotation / rework / QC1,
    tránh dùng số cuboid hiện tại sau rework để ghi đè mẫu số lịch sử của lượt QC2 cũ.
    """
    if not _supports_included_frames(client) or not cvat_jobs_by_id:
        return
    sample_qs = (
        AuditSample.objects.filter(
            audit__project=project,
            job__cvat_job_id__in=list(cvat_jobs_by_id),
            checked_object_count__isnull=True,
        )
        .exclude(result=AuditSample.Result.REJECT)
        .exclude(job__status__in=_FROZEN_SAMPLE_BACKFILL_EXCLUDED_JOB_STATUSES)
        .select_related("job")
    )
    if batch is not None:
        sample_qs = sample_qs.filter(audit__batch=batch)
    candidates = list(sample_qs.only("id", "frames", "job__cvat_job_id").order_by("id"))
    if not candidates:
        return

    counted: dict[int, tuple[list[int], int]] = {}
    if _uses_batched_annotation_context(client):
        grouped: dict[int, list[tuple[AuditSample, list[int], list[int]]]] = {}
        for sample in candidates:
            raw_frames = sample.frames if isinstance(sample.frames, list) else []
            frames = sorted({f for f in raw_frames if isinstance(f, int) and not isinstance(f, bool)})
            if not frames:
                continue
            cjid = sample.job.cvat_job_id
            if cjid is None or cjid not in cvat_jobs_by_id:
                continue
            grouped.setdefault(cjid, []).append((sample, list(raw_frames), frames))
        for cjid, entries in grouped.items():
            cvat_job = cvat_jobs_by_id[cjid]
            if prefetched_contexts is not None and cjid in prefetched_contexts:
                payload, meta = prefetched_contexts[cjid]
            else:
                try:
                    payload, meta = client.fetch_job_annotation_context(cvat_job.id)
                except CvatNotFoundError:
                    continue
                if prefetched_contexts is not None:
                    prefetched_contexts[cjid] = (payload, meta)
            for sample, raw_copy, frames in entries:
                cnt = client.count_objects_from_context(
                    payload,
                    meta,
                    start_frame=cvat_job.start_frame,
                    stop_frame=cvat_job.stop_frame,
                    included_frames=frames,
                )
                if isinstance(cnt, int) and not isinstance(cnt, bool) and cnt >= 0:
                    counted[sample.pk] = (raw_copy, cnt)
    else:
        for sample in candidates:
            raw_frames = sample.frames if isinstance(sample.frames, list) else []
            frames = sorted({f for f in raw_frames if isinstance(f, int) and not isinstance(f, bool)})
            if not frames:
                continue
            cjid = sample.job.cvat_job_id
            if cjid is None or cjid not in cvat_jobs_by_id:
                continue
            cvat_job = cvat_jobs_by_id[cjid]
            try:
                if isinstance(client, CvatClient):
                    cnt = client.count_job_objects(
                        cvat_job.id,
                        start_frame=cvat_job.start_frame,
                        stop_frame=cvat_job.stop_frame,
                        included_frames=frames,
                    )
                else:
                    cnt = client.count_job_objects(cvat_job.id, included_frames=frames)
            except CvatNotFoundError:
                continue
            if isinstance(cnt, int) and not isinstance(cnt, bool) and cnt >= 0:
                counted[sample.pk] = (list(raw_frames), cnt)

    if not counted:
        return
    with transaction.atomic():
        locked_samples = (
            AuditSample.objects.select_for_update(of=("self",))
            .select_related("job")
            .filter(pk__in=sorted(counted), checked_object_count__isnull=True)
            .exclude(result=AuditSample.Result.REJECT)
            .exclude(job__status__in=_FROZEN_SAMPLE_BACKFILL_EXCLUDED_JOB_STATUSES)
            .order_by("id")
        )
        to_update: list[AuditSample] = []
        for s in locked_samples:
            orig_frames, cnt = counted[s.pk]
            if s.frames == orig_frames:
                s.checked_object_count = cnt
                to_update.append(s)
        if to_update:
            AuditSample.objects.bulk_update(to_update, ["checked_object_count"])


def _is_unstarted_prelabel_job(job: Job, *, advancing_to_active_work: bool) -> bool:
    """True when an untouched PENDING_ANNOTATION job is not advancing into active work in this sync."""
    if advancing_to_active_work:
        return False
    return (
        job.status == JobStatus.PENDING_ANNOTATION
        and job.started_at is None
        and job.submitted_at is None
        and job.total_rework_rounds == 0
        and job.round_credited_objects == 0
        and job.last_counted_objects == 0
        and job.object_count == 0
        and not job.object_logs.exists()
        and not job.daily_outputs.exists()
    )


def _apply_object_count(
    job: Job,
    new_count: int | None,
    *,
    credit_output: bool = True,
    advancing_to_active_work: bool = False,
) -> bool:
    """Cập nhật object_count và ghi phần chênh lệch dương vào sổ DailyOutputRecord (CVAT_SYNC).

    - Không bao giờ sửa object_count hoặc cộng sản lượng ngoài SYNCABLE_STATUSES trừ khi:
      (a) khởi tạo baseline ban đầu (QC1_PASSED/PENDING_QC2 với object_count==0), hoặc
      (b) đồng bộ bù sau lỗi đếm lúc nộp (`job.count_sync_pending=True`, chưa DELIVERED).
    - Khi `credit_output=False` (lúc mới import), job chưa bắt đầu (`PENDING_ANNOTATION` chưa có work),
      hoặc chưa có `annotator`, chỉ ghi mốc `BASELINE`/`last_counted_objects` để không cộng oan pre-label AI.
    """
    if (
        new_count is None
        or job.is_locked
        or job.status == JobStatus.DELIVERED
        or job.batch.status != DataStatus.ACTIVE
        or job.dataset.status != DataStatus.ACTIVE
    ):
        return False
    allow_initial_baseline = (
        job.status in (JobStatus.QC1_PASSED, JobStatus.PENDING_QC2)
        and job.last_counted_objects == 0
        and job.object_count == 0
        and new_count > 0
    )
    allow_pending_reconcile = bool(job.count_sync_pending) and job.status != JobStatus.DELIVERED
    if job.status not in SYNCABLE_STATUSES and not allow_initial_baseline and not allow_pending_reconcile:
        return False
    unstarted_prelabel = _is_unstarted_prelabel_job(job, advancing_to_active_work=advancing_to_active_work)
    changed = False
    if new_count != job.object_count:
        job.object_count = new_count
        changed = True
    was_sync_pending = bool(job.count_sync_pending)
    if job.count_sync_pending:
        job.count_sync_pending = False
        changed = True
    annotator_creditable = was_sync_pending or (
        not unstarted_prelabel and job.status in (*ACTIVE_ANNOTATOR_STATUSES, JobStatus.PENDING_QC1)
    )
    if not credit_output or not job.annotator_id or not annotator_creditable:
        log_object_count(job, new_count, timezone.now(), kind=ObjectCountLog.Kind.BASELINE, annotator_id=None)
        if new_count > job.last_counted_objects:
            job.last_counted_objects = new_count
            changed = True
        return changed
    log_kind = (
        ObjectCountLog.Kind.SUBMIT
        if job.status == JobStatus.PENDING_QC1 or was_sync_pending
        else ObjectCountLog.Kind.WORK
    )
    log_at = (
        job.submitted_at
        if log_kind == ObjectCountLog.Kind.SUBMIT and job.submitted_at is not None
        else (job.cvat_updated_at or timezone.now())
    )
    log_object_count(job, new_count, log_at, kind=log_kind)
    is_rework = job.total_rework_rounds > 0 or job.rework_round > 0
    if was_sync_pending:
        if is_rework:
            if job.rework_scope == ReworkScope.FULL:
                credited = max(0, new_count - job.round_credited_objects)
            else:
                active_round = max(job.total_rework_rounds, job.rework_round) - 1
                active_errs = (
                    list(job.review_errors.filter(rework_round=active_round, is_voided=False).order_by("id"))
                    if active_round >= 0
                    else []
                )
                existing_targets, missing_targets = _count_unique_error_targets(active_errs)
                total_added = job.round_credited_objects + max(0, new_count - job.last_counted_objects)
                target_round_work = existing_targets + max(missing_targets, total_added)
                credited = max(0, target_round_work - job.round_credited_objects)
        else:
            credited = max(0, new_count - job.last_counted_objects)
    else:
        credited = max(0, new_count - job.last_counted_objects)
    if credited > 0:
        credit_at = (
            timezone.now()
            if job.status in ACTIVE_ANNOTATOR_STATUSES
            else (job.submitted_at or timezone.now())
        )
        record_daily_output(
            job=job,
            user=job.annotator,
            object_count=credited,
            is_rework=is_rework,
            rework_round=max(job.total_rework_rounds, job.rework_round),
            source=DailyOutputRecord.Source.CVAT_SYNC,
            at=credit_at,
        )
        job.round_credited_objects += credited
        changed = True
    if new_count > job.last_counted_objects:
        job.last_counted_objects = new_count
        changed = True
    return changed


def _should_prefetch_issues(cvat_job: CvatJobPayload, existing_job: Job | None) -> bool:
    """True when syncing cvat_job may advance a job under issue gating or the job is actively in REWORK."""
    if (
        existing_job is not None
        and not _is_workflow_frozen(existing_job)
        and existing_job.status == JobStatus.REWORK
    ):
        return True
    if (cvat_job.stage, cvat_job.state) not in GATED_CVAT_STATES:
        return False
    if existing_job is None:
        return True
    if _is_workflow_frozen(existing_job) or existing_job.status not in SYNCABLE_STATUSES:
        return False
    next_status = _next_cvat_status(
        existing_job,
        cvat_job.stage,
        cvat_job.state,
        existing_job.cvat_stage,
        existing_job.cvat_state,
    )
    return next_status in {JobStatus.PENDING_QC1, JobStatus.QC1_PASSED, JobStatus.PENDING_QC2}


def _prefetch_job_issues(
    cvat_job: CvatJobPayload,
    client: Any,
    *,
    started: float | None = None,
    sync_deadline: float = 0.0,
) -> tuple[CvatIssueSnapshot | None, str | None]:
    """Prefetch CVAT issues outside DB transactions; per-job CvatError fails closed on that job only."""
    max_duration = 15.0
    if sync_deadline > 0 and started is not None:
        remaining = sync_deadline - (time.monotonic() - started)
        if remaining <= 0:
            raise CvatError("Quá thời gian đồng bộ dữ liệu từ CVAT — thử lại sau hoặc tắt đếm object.")
        max_duration = min(max_duration, remaining)
    try:
        snapshot = fetch_cvat_issue_snapshot(
            cvat_job.id,
            client,
            timeout=5.0,
            max_duration_seconds=max_duration,
        )
        return snapshot, None
    except CvatError as exc:
        logger.warning("CVAT issue fetch failed during sync for cvat_job_id=%s: %s", cvat_job.id, exc)
        return None, str(exc)

