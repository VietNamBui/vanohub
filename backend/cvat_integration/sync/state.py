"""Job state transitions, four-eyes protection, and single-job CVAT sync reconciliation."""

from __future__ import annotations

import logging
from typing import Any

from django.db import IntegrityError, transaction
from django.utils import timezone

from accounts.datetime_utils import app_timezone, format_rfc3339_utc
from accounts.models import Role, User
from jobs.models import AnnotationSubmission, FirstQc1Result, Job, JobStatus
from jobs.submissions import cvat_time, record_qc_baseline, record_submission
from projects.models import ActivityLog, Batch, Dataset, DataStatus, Project
from projects.notifications import (
    notify_assigned,
    notify_escalated,
    notify_job_submitted_for_qc1,
    notify_rework,
)
from quality.issues import (
    CvatIssueSnapshot,
    acceptance_blocking_issues,
    submit_blocking_issues,
    upsert_job_issues,
)
from quality.qc2 import ensure_qc2_sample, get_stage_history

from ..schemas import CvatJobMetaPayload, CvatJobPayload
from .common import (
    GATED_CVAT_STATES,
    POST_QC1_CVAT_STATES,
    _is_workflow_frozen,
    _map_cvat_status,
    _next_cvat_status,
)
from .objects import _apply_object_count

logger = logging.getLogger(__name__)


def _collect_cvat_metadata_updates(
    job: Job,
    cvat_job: CvatJobPayload,
    *,
    object_count: int | None,
    job_meta: CvatJobMetaPayload | None = None,
    advancing_to_active_work: bool = False,
) -> list[str]:
    """Mutate scalar CVAT metadata fields on job in-memory and return the modified field list."""
    stage, state = cvat_job.stage, cvat_job.state
    assignee_id = cvat_job.assignee.id if cvat_job.assignee else None
    frame_count = cvat_job.resolved_frame_count
    start_frame = cvat_job.start_frame or 0
    stop_frame = job_meta.resolve_stop_frame(cvat_job.stop_frame) if job_meta is not None else cvat_job.stop_frame

    update_fields: list[str] = []
    if job.cvat_stage != stage:
        job.cvat_stage = stage
        update_fields.append("cvat_stage")
    if job.cvat_state != state:
        job.cvat_state = state
        update_fields.append("cvat_state")
    if job.cvat_assignee_id != assignee_id:
        job.cvat_assignee_id = assignee_id
        update_fields.append("cvat_assignee_id")
    if job.frame_count != frame_count:
        job.frame_count = frame_count
        update_fields.append("frame_count")
    if job.cvat_start_frame != start_frame:
        job.cvat_start_frame = start_frame
        update_fields.append("cvat_start_frame")
    if stop_frame is not None and job.cvat_stop_frame != stop_frame:
        job.cvat_stop_frame = stop_frame
        update_fields.append("cvat_stop_frame")
    if job_meta is not None:
        frame_step = max(1, int(job_meta.frame_step or 1))
        deleted_frames = sorted(set(job_meta.deleted_frames))
        included_frames = (
            sorted(set(job_meta.included_frames)) if job_meta.included_frames is not None else None
        )
        if job.cvat_frame_step != frame_step:
            job.cvat_frame_step = frame_step
            update_fields.append("cvat_frame_step")
        if job.cvat_deleted_frames != deleted_frames:
            job.cvat_deleted_frames = deleted_frames
            update_fields.append("cvat_deleted_frames")
        if job.cvat_included_frames != included_frames:
            job.cvat_included_frames = included_frames
            update_fields.append("cvat_included_frames")
    if job.source_missing:
        job.source_missing = False
        update_fields.append("source_missing")
    if cvat_job.updated_date:
        parsed_updated = cvat_time(cvat_job.model_dump())
        if job.cvat_updated_at != parsed_updated:
            job.cvat_updated_at = parsed_updated
            update_fields.append("cvat_updated_at")
    if _apply_object_count(job, object_count, advancing_to_active_work=advancing_to_active_work):
        update_fields.extend(["object_count", "last_counted_objects", "round_credited_objects", "count_sync_pending"])
    return update_fields


def _resolve_qc1_log_actor(
    job: Job,
    new_status: str,
    assignee_id: int | None,
    linked: dict[int, User] | None,
    update_fields: list[str],
    after_payload: dict[str, Any],
) -> tuple[User | None, bool]:
    """Resolve independent QC1 reviewer for QC1_REVIEWING transitions; returns `(reviewer, blocked)`."""
    ann_ids, _, qc2_ids = get_stage_history(job)
    conflicted_ids = ann_ids | qc2_ids
    assignee_user = (linked or {}).get(assignee_id) if assignee_id else None

    valid_assignee_reviewer = (
        assignee_user
        if (
            assignee_user is not None
            and assignee_user.is_active
            and assignee_user.pk not in conflicted_ids
            and Role.QC1 in assignee_user.get_project_roles(job.project)
        )
        else None
    )
    valid_existing_qc1 = (
        job.qc1_reviewer
        if (
            job.qc1_reviewer is not None
            and job.qc1_reviewer.is_active
            and job.qc1_reviewer_id not in conflicted_ids
            and Role.QC1 in job.qc1_reviewer.get_project_roles(job.project)
        )
        else None
    )
    reviewer = valid_assignee_reviewer or valid_existing_qc1
    if new_status in (JobStatus.QC1_PASSED, JobStatus.PENDING_QC2) and reviewer is None:
        logger.warning(
            "CVAT sync blocked approval of job %s (cvat_job_id=%s) to %s: "
            "no verified independent QC1 reviewer (remote assignee_id=%s).",
            job.pk,
            job.cvat_job_id,
            new_status,
            assignee_id,
        )
        return None, True

    after_payload["event"] = "qc1.reject" if new_status == JobStatus.REWORK else "qc1.pass"
    if reviewer is not None and job.qc1_reviewer_id is None:
        job.qc1_reviewer = reviewer
        update_fields.append("qc1_reviewer")
    return reviewer, False


def _apply_status_side_effects(
    job: Job,
    *,
    before: str,
    new_status: str,
    stage: str,
    assignee_id: int | None,
    linked: dict[int, User] | None,
    update_fields: list[str],
) -> tuple[User | None, dict[str, Any], bool, bool]:
    """Apply status-specific counters/timestamps and four-eyes actor resolution.

    Returns `(log_actor, after_payload, newly_escalated, blocked)`.
    """
    newly_escalated = False
    after_payload: dict[str, Any] = {"status": new_status}
    # Tránh nhiễm luật 4-eyes: KHÔNG BAO GIỜ gán PM bấm đồng bộ làm actor cho job.status.
    log_actor: User | None = None

    if before == JobStatus.QC1_REVIEWING and new_status in (
        JobStatus.REWORK,
        JobStatus.QC1_PASSED,
        JobStatus.PENDING_QC2,
    ):
        log_actor, blocked = _resolve_qc1_log_actor(
            job, new_status, assignee_id, linked, update_fields, after_payload
        )
        if blocked:
            return None, after_payload, False, True

    now = timezone.now()
    if new_status == JobStatus.REWORK:
        was_first_qc1 = not job.first_qc1_result and job.total_rework_rounds == 0 and job.rework_round == 0
        job.rework_round += 1
        job.total_rework_rounds = max(job.total_rework_rounds + 1, job.rework_round)
        job.round_credited_objects = 0
        job.last_counted_objects = max(job.last_counted_objects, job.object_count)
        update_fields.extend(["rework_round", "total_rework_rounds", "round_credited_objects", "last_counted_objects"])
        if was_first_qc1 and stage == "validation":
            job.first_qc1_result = FirstQc1Result.REJECT
            update_fields.append("first_qc1_result")
        if job.rework_round > job.project.max_rework_rounds and not job.is_escalated:
            job.is_escalated = True
            newly_escalated = True
            update_fields.append("is_escalated")
        record_qc_baseline(job, job.object_count, now)
        after_payload["rework_round"] = job.rework_round
        after_payload["escalated"] = job.is_escalated
    elif new_status in (JobStatus.QC1_PASSED, JobStatus.PENDING_QC2):
        job.qc1_completed_at = now
        update_fields.append("qc1_completed_at")
        if not job.first_qc1_result and job.total_rework_rounds == 0 and job.rework_round == 0:
            job.first_qc1_result = FirstQc1Result.PASS
            update_fields.append("first_qc1_result")
        record_qc_baseline(job, job.object_count, now)
    elif new_status == JobStatus.PENDING_QC1:
        job.submitted_at = now
        job.annotation_completed_at = now
        update_fields.extend(["submitted_at", "annotation_completed_at"])
        log_actor = job.annotator
        record_submission(job, now, job.object_count, AnnotationSubmission.Source.CVAT)
        is_rw = job.total_rework_rounds > 0 or job.rework_round > 0
        after_payload["event"] = "annotator.resubmit" if is_rw else "annotator.submit"
        after_payload["rework_round"] = job.rework_round
        after_payload["object_count"] = job.object_count
        after_payload["deadline"] = format_rfc3339_utc(job.deadline)
    elif new_status == JobStatus.ANNOTATING:
        log_actor = job.annotator

    job.status_changed_at = now
    update_fields.append("status_changed_at")
    return log_actor, after_payload, newly_escalated, False


def _apply_cvat_state(
    job: Job,
    cvat_job: CvatJobPayload,
    actor: Any,
    *,
    object_count: int | None = None,
    job_meta: CvatJobMetaPayload | None = None,
    linked: dict[int, User] | None = None,
    issue_snapshot: CvatIssueSnapshot | None = None,
    issue_fetch_error: str | None = None,
) -> bool:
    """Cập nhật một Job từ dữ liệu CVAT (tự save, ghi ActivityLog an toàn 4-eyes và notify escalation)."""
    if (
        job.is_locked
        or job.status == JobStatus.DELIVERED
        or job.batch.status != DataStatus.ACTIVE
        or job.dataset.status != DataStatus.ACTIVE
    ):
        return False

    if job.project.issue_gate_enabled and issue_snapshot is not None:
        upsert_job_issues(job.pk, job.project, issue_snapshot, locked_job=job)

    stage, state = cvat_job.stage, cvat_job.state
    assignee_id = cvat_job.assignee.id if cvat_job.assignee else None
    prev_stage, prev_state = job.cvat_stage, job.cvat_state

    new_status = _next_cvat_status(job, stage, state, prev_stage, prev_state)
    update_fields = _collect_cvat_metadata_updates(
        job,
        cvat_job,
        object_count=object_count,
        job_meta=job_meta,
        advancing_to_active_work=new_status in (JobStatus.ANNOTATING, JobStatus.PENDING_QC1),
    )
    hold_post_qc1 = False
    if job.project.issue_gate_enabled and new_status is not None:
        if (
            new_status == JobStatus.PENDING_QC1
            and (issue_fetch_error is not None or issue_snapshot is None or submit_blocking_issues(job))
        ):
            new_status = None
        elif (
            new_status in (JobStatus.QC1_PASSED, JobStatus.PENDING_QC2)
            and (issue_fetch_error is not None or issue_snapshot is None or acceptance_blocking_issues(job))
        ):
            new_status = None
            hold_post_qc1 = True

    if hold_post_qc1:
        job.cvat_stage = prev_stage
        job.cvat_state = prev_state
        update_fields = [f for f in update_fields if f not in ("cvat_stage", "cvat_state")]

    if new_status is None:
        if update_fields:
            update_fields.append("updated_at")
            job.save(update_fields=list(dict.fromkeys(update_fields)))
            return True
        return False

    before = job.status
    log_actor, after_payload, newly_escalated, blocked = _apply_status_side_effects(
        job,
        before=before,
        new_status=new_status,
        stage=stage,
        assignee_id=assignee_id,
        linked=linked,
        update_fields=update_fields,
    )
    if blocked:
        job.cvat_stage = prev_stage
        job.cvat_state = prev_state
        update_fields = [f for f in update_fields if f not in ("cvat_stage", "cvat_state")]
        if update_fields:
            update_fields.append("updated_at")
            job.save(update_fields=list(dict.fromkeys(update_fields)))
            return True
        return False

    if actor is not None and getattr(actor, "is_authenticated", False):
        after_payload["synced_by"] = actor.pk

    job.status = new_status
    update_fields.extend(["status", "updated_at"])
    job.save(update_fields=list(dict.fromkeys(update_fields)))
    ActivityLog.record(
        project=job.project,
        actor=log_actor,
        action="job.status",
        target=job,
        job=job,
        before={"status": before},
        after=after_payload,
        note="Đồng bộ từ CVAT",
    )
    if before != JobStatus.PENDING_QC1 and new_status == JobStatus.PENDING_QC1:
        notify_job_submitted_for_qc1(job.project, job, actor=log_actor, source_note="đồng bộ CVAT")
    if before != JobStatus.REWORK and new_status == JobStatus.REWORK:
        with timezone.override(app_timezone()):
            notify_rework(
                job.project,
                job,
                stage_label="CVAT",
                reason="Đồng bộ trạng thái trả sửa từ CVAT",
                actor=log_actor,
            )
    if newly_escalated:
        notify_escalated(job.project, job, actor=actor)
    return True


def _new_job(
    project: Project,
    dataset: Dataset,
    batch: Batch,
    cvat_job: CvatJobPayload,
    linked: dict[int, User],
    annotator_ids: set[int],
    *,
    job_meta: CvatJobMetaPayload | None = None,
) -> Job:
    assignee_id = cvat_job.assignee.id if cvat_job.assignee else None
    candidate = linked.get(assignee_id) if assignee_id is not None else None
    annotator = candidate if candidate and candidate.pk in annotator_ids and cvat_job.stage == "annotation" else None
    target_status = _map_cvat_status(cvat_job.stage, cvat_job.state, batch=batch) or JobStatus.PENDING_ANNOTATION
    initial_status = target_status
    initial_stage = cvat_job.stage
    initial_state = cvat_job.state
    if (cvat_job.stage, cvat_job.state) in POST_QC1_CVAT_STATES and target_status in (
        JobStatus.QC1_PASSED,
        JobStatus.PENDING_QC2,
    ):
        # Always stage brand-new post-QC1 jobs at QC1_REVIEWING until _finalize_new_synced_job
        # verifies an independent active Role.QC1 reviewer (and acceptance issues if enabled).
        initial_status = JobStatus.QC1_REVIEWING
        initial_stage = "validation"
        initial_state = "in progress"
    elif (
        project.issue_gate_enabled
        and (cvat_job.stage, cvat_job.state) in GATED_CVAT_STATES
        and target_status == JobStatus.PENDING_QC1
    ):
        initial_status = JobStatus.ANNOTATING

    initial_rework = 1 if initial_status == JobStatus.REWORK else 0
    if initial_status in (JobStatus.QC1_PASSED, JobStatus.PENDING_QC2):
        initial_first_qc1 = FirstQc1Result.PASS
    elif initial_status == JobStatus.REWORK and cvat_job.stage == "validation":
        initial_first_qc1 = FirstQc1Result.REJECT
    else:
        initial_first_qc1 = ""
    stop_frame = job_meta.resolve_stop_frame(cvat_job.stop_frame) if job_meta is not None else cvat_job.stop_frame
    frame_step = max(1, int(job_meta.frame_step or 1)) if job_meta is not None else 1
    deleted_frames = sorted(set(job_meta.deleted_frames)) if job_meta is not None else []
    included_frames = (
        sorted(set(job_meta.included_frames))
        if (job_meta is not None and job_meta.included_frames is not None)
        else None
    )
    return Job(
        project=project,
        dataset=dataset,
        batch=batch,
        name=f"{batch.name} · job {cvat_job.id}"[:200],
        cvat_job_id=cvat_job.id,
        cvat_task_id=batch.cvat_task_id,
        cvat_start_frame=cvat_job.start_frame or 0,
        cvat_stop_frame=stop_frame,
        cvat_frame_step=frame_step,
        cvat_deleted_frames=deleted_frames,
        cvat_included_frames=included_frames,
        annotator=annotator,
        deadline=batch.deadline,
        cvat_stage=initial_stage,
        cvat_state=initial_state,
        cvat_assignee_id=assignee_id,
        cvat_assignee_updated_at=cvat_job.assignee_updated_date if annotator is not None else None,
        frame_count=cvat_job.resolved_frame_count,
        object_count=0,
        status=initial_status,
        rework_round=initial_rework,
        total_rework_rounds=initial_rework,
        first_qc1_result=initial_first_qc1,
    )


def _promote_new_post_qc1_job(
    job: Job,
    *,
    target_status: str,
    cvat_job: CvatJobPayload,
    linked: dict[int, User] | None,
) -> None:
    """Promote a newly imported post-QC1 job only if an independent active Role.QC1 reviewer is verified."""
    assignee_id = cvat_job.assignee.id if cvat_job.assignee else None
    promo_fields: list[str] = ["status", "first_qc1_result", "cvat_stage", "cvat_state", "updated_at"]
    _, blocked = _resolve_qc1_log_actor(job, target_status, assignee_id, linked, promo_fields, {})
    if not blocked:
        job.status = target_status
        if job.total_rework_rounds == 0 and job.rework_round == 0:
            job.first_qc1_result = FirstQc1Result.PASS
        job.cvat_stage = cvat_job.stage
        job.cvat_state = cvat_job.state
        job.save(update_fields=list(dict.fromkeys(promo_fields)))


def _finalize_new_synced_job(
    job: Job,
    *,
    project: Project,
    batch: Batch,
    cvat_job: CvatJobPayload,
    actor: Any,
    note: str,
    linked: dict[int, User] | None = None,
    object_count: int | None = None,
    issue_snapshot: CvatIssueSnapshot | None = None,
    issue_fetch_error: str | None = None,
) -> None:
    """Ingest prefetched CVAT issues & baseline object count on a newly created Job, promote if gate clears, and log."""
    if _apply_object_count(job, object_count, credit_output=False):
        job.save(
            update_fields=[
                "object_count",
                "last_counted_objects",
                "round_credited_objects",
                "count_sync_pending",
                "updated_at",
            ]
        )
    target_status = _map_cvat_status(cvat_job.stage, cvat_job.state, batch=batch)
    is_post_qc1 = (cvat_job.stage, cvat_job.state) in POST_QC1_CVAT_STATES and target_status in (
        JobStatus.QC1_PASSED,
        JobStatus.PENDING_QC2,
    )
    if project.issue_gate_enabled and (cvat_job.stage, cvat_job.state) in GATED_CVAT_STATES:
        if issue_snapshot is not None:
            upsert_job_issues(job.pk, project, issue_snapshot, locked_job=job)
        if issue_fetch_error is None and issue_snapshot is not None and target_status is not None:
            if target_status == JobStatus.PENDING_QC1 and not submit_blocking_issues(job):
                job.status = JobStatus.PENDING_QC1
                job.submitted_at = timezone.now()
                job.save(update_fields=["status", "submitted_at", "updated_at"])
            elif is_post_qc1 and not acceptance_blocking_issues(job):
                _promote_new_post_qc1_job(job, target_status=target_status, cvat_job=cvat_job, linked=linked)
    elif is_post_qc1 and target_status is not None:
        _promote_new_post_qc1_job(job, target_status=target_status, cvat_job=cvat_job, linked=linked)

    ActivityLog.record(
        project=project,
        actor=actor,
        action="job.import",
        target=job,
        job=job,
        after={
            "status": job.status,
            "annotator": job.annotator_id,
            "cvat_stage": cvat_job.stage,
            "cvat_state": cvat_job.state,
        },
        note=note,
    )


def _ensure_qc2_sample_and_notify(
    project: Project,
    job: Job,
    *,
    prev_status: str | None,
    actor: Any,
) -> None:
    """Tạo lượt QC2 nếu job đang PENDING_QC2 và thông báo auditor vừa được phân khi mới vào PENDING_QC2."""
    if _is_workflow_frozen(job) or job.status != JobStatus.PENDING_QC2:
        return
    sample = ensure_qc2_sample(job)
    if prev_status != JobStatus.PENDING_QC2 and sample is not None and sample.auditor is not None:
        with timezone.override(app_timezone()):
            notify_assigned(project, job, sample.auditor, role_label="QC2", actor=actor)


def _sync_single_remote_job(
    *,
    project: Project,
    dataset: Dataset,
    batch: Batch,
    cvat_job: CvatJobPayload,
    existing_job: Job | None,
    linked: dict[int, User],
    annotator_ids: set[int],
    state_actor: Any,
    create_log_actor: Any,
    create_note: str,
    custom_job_name: str | None = None,
    object_count: int | None = None,
    job_meta: CvatJobMetaPayload | None = None,
    issue_snapshot: CvatIssueSnapshot | None = None,
    issue_fetch_error: str | None = None,
    skip_create_if_frozen: bool = False,
    ensure_qc2_even_if_foreign: bool = False,
    scope_retry_to_project: bool = False,
    assignee_ctx: Any = None,
) -> tuple[bool, bool, bool]:
    """Create or update a single Job inside an atomic sync loop.

    Returns `(created, updated, entered_qc1_passed)`.
    """
    if existing_job is None:
        if skip_create_if_frozen:
            return False, False, False
        job = _new_job(project, dataset, batch, cvat_job, linked, annotator_ids, job_meta=job_meta)
        if custom_job_name is not None:
            job.name = custom_job_name
        created_here = False
        try:
            with transaction.atomic():
                job.save()
                created_here = True
        except IntegrityError:
            qs = Job.objects.select_for_update(of=("self",)).select_related(
                "project", "batch", "dataset", "annotator", "qc1_reviewer"
            )
            filters: dict[str, Any] = {"cvat_job_id": cvat_job.id}
            if scope_retry_to_project:
                filters["project"] = project
            job = qs.filter(**filters).first()
        if job is None:
            return False, False, False
        if created_here:
            _finalize_new_synced_job(
                job,
                project=project,
                batch=batch,
                cvat_job=cvat_job,
                actor=create_log_actor,
                note=create_note,
                linked=linked,
                object_count=object_count,
                issue_snapshot=issue_snapshot,
                issue_fetch_error=issue_fetch_error,
            )
            _ensure_qc2_sample_and_notify(project, job, prev_status=None, actor=state_actor)
            if assignee_ctx is not None:
                from .assignment import reconcile_inbound_assignee

                reconcile_inbound_assignee(job, cvat_job, linked=linked, ctx=assignee_ctx)
            return True, False, job.status == JobStatus.QC1_PASSED
        if job.batch_id != batch.id:
            if ensure_qc2_even_if_foreign:
                _ensure_qc2_sample_and_notify(project, job, prev_status=job.status, actor=state_actor)
            return False, False, False
    elif existing_job.batch_id != batch.id:
        if ensure_qc2_even_if_foreign:
            _ensure_qc2_sample_and_notify(project, existing_job, prev_status=existing_job.status, actor=state_actor)
        return False, False, False
    else:
        job = existing_job

    prev_status = job.status
    was_updated = _apply_cvat_state(
        job,
        cvat_job,
        state_actor,
        object_count=object_count,
        job_meta=job_meta,
        linked=linked,
        issue_snapshot=issue_snapshot,
        issue_fetch_error=issue_fetch_error,
    )
    if assignee_ctx is not None:
        from .assignment import reconcile_inbound_assignee

        if reconcile_inbound_assignee(job, cvat_job, linked=linked, ctx=assignee_ctx):
            was_updated = True
    _ensure_qc2_sample_and_notify(project, job, prev_status=prev_status, actor=state_actor)
    entered_qc1 = was_updated and prev_status != JobStatus.QC1_PASSED and job.status == JobStatus.QC1_PASSED
    return False, was_updated, entered_qc1
