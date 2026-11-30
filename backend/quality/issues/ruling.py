"""PM issue ruling and atomic annotator request resolution."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError

from accounts.models import User
from jobs.models import AnnotatorRequest, Job, JobStatus
from projects.models import ActivityLog, Batch, Project, UserNotification
from projects.notifications import notify_batch_ready_for_delivery

from ..models import JobIssue, ReviewError
from ..qc2 import get_stage_history
from .common import (
    _ensure_not_delivered,
    _lock_job,
    _lock_job_and_issue,
    _notify_ruling_parties,
    _request_action_url,
    _unpin_issue_notifications,
    _unpin_request_notifications,
)


def _finalize_linked_requests(
    *,
    project: Project,
    job: Job,
    pending_reqs: list[AnnotatorRequest],
    actor: User,
    new_status: str,
    progress_note: str,
    resolution_note: str,
    voided_error_ids: list[int],
    now: datetime,
) -> None:
    if not pending_reqs:
        return
    for req in pending_reqs:
        before_status = req.status
        req.status = new_status
        if progress_note:
            req.progress_note = progress_note
        if resolution_note:
            req.resolution_note = resolution_note
        req.handler = actor
        req.handler_role = "PM"
        req.resolved_at = now
        req.save(
            update_fields=[
                "status",
                "progress_note",
                "resolution_note",
                "handler",
                "handler_role",
                "resolved_at",
                "updated_at",
            ]
        )
        if req.created_by.notify_request_updates:
            if req.request_type == AnnotatorRequest.RequestType.DATA_ISSUE:
                outcome_prefix = (
                    "PM đã xử lý dữ liệu bị chặn"
                    if new_status == AnnotatorRequest.Status.RESOLVED
                    else "PM đã từ chối báo cáo dữ liệu"
                )
                note_txt = req.resolution_note or req.progress_note or req.title
                notif_title = f"{outcome_prefix} · {job.name}"[:200]
                notif_body = f"Task {job.batch.name}: {note_txt}"
            else:
                notif_title = f"{req.get_status_display()} · {job.name}"[:200]
                notif_body = req.resolution_note or req.title
            UserNotification.objects.create(
                recipient=req.created_by,
                project=project,
                job=job,
                category=UserNotification.Category.DISPUTE,
                title=notif_title,
                body=notif_body,
                action_url=_request_action_url(project.pk),
            )
        ActivityLog.record(
            project=project,
            actor=actor,
            action="annotator.request_resolve",
            target=job,
            job=job,
            before={"request_id": req.pk, "status": before_status},
            after={
                "request_id": req.pk,
                "status": new_status,
                "voided_error_id": voided_error_ids[0] if voided_error_ids else None,
                "voided_error_ids": voided_error_ids,
            },
            note=req.resolution_note or req.progress_note,
        )
    _unpin_request_notifications(project, job, {req.created_by_id for req in pending_reqs})


def _apply_pm_issue_ruling_locked(
    *,
    project: Project,
    job: Job,
    issue: JobIssue,
    actor: User,
    decision: str,
    ruling_label: str,
    ruling_attributes: dict[str, Any],
    ruling_note: str,
    dispute_outcome: str | None,
    pending_reqs: list[AnnotatorRequest],
    errors: list[ReviewError],
) -> JobIssue:
    _ensure_not_delivered(job)
    if issue.authority_status != JobIssue.AuthorityStatus.VALID:
        raise ValidationError("Issue này không hợp lệ.")
    if decision == "ruling" and issue.status not in (
        JobIssue.Status.UNCLEAR,
        JobIssue.Status.OPEN,
        JobIssue.Status.REOPENED,
    ):
        raise ValidationError(f"Không thể đặt phán quyết nhãn cho issue ở trạng thái {issue.get_status_display()}.")
    if decision == "resolved" and issue.status == JobIssue.Status.NOT_AN_ISSUE:
        raise ValidationError("Issue đã được phán quyết không phải lỗi (not_an_issue).")
    if decision == "not_an_issue" and issue.status == JobIssue.Status.RESOLVED:
        raise ValidationError("Issue đã được xác nhận đã xử lý (resolved), không thể chuyển thành không phải lỗi.")
    if (
        decision == "resolved"
        and issue.status == JobIssue.Status.RESOLVED
        and not issue.tampered
        and not issue.is_disputed
        and not pending_reqs
    ):
        raise ValidationError("Issue đã được xác nhận đã xử lý (resolved).")
    if (
        decision == "not_an_issue"
        and issue.status == JobIssue.Status.NOT_AN_ISSUE
        and not issue.tampered
        and not issue.is_disputed
        and not pending_reqs
    ):
        raise ValidationError("Issue đã được phán quyết không phải lỗi (not_an_issue).")
    ann_ids, qc1_ids, qc2_ids = get_stage_history(job)
    if actor.pk in ann_ids and (
        decision in ("not_an_issue", "resolved")
        or issue.is_disputed
        or bool(pending_reqs)
        or issue.is_clarification
        or issue.status == JobIssue.Status.UNCLEAR
    ):
        raise PermissionDenied("Luật bốn mắt: không thể tự phán quyết / xóa lỗi trên job do chính mình annotate.")
    if actor.pk in qc1_ids and (
        job.status in (JobStatus.PENDING_QC2, JobStatus.APPROVED)
        or issue.author_stage == JobIssue.AuthorStage.QC2
    ):
        raise PermissionDenied("Luật bốn mắt: QC1 của job không thể phán quyết issue ở giai đoạn QC2/Đã duyệt.")
    if actor.pk in (qc1_ids | qc2_ids) and (
        (
            decision == "resolved"
            and (issue.is_disputed or bool(pending_reqs) or issue.status == JobIssue.Status.UNCLEAR)
        )
        or (
            decision == "ruling"
            and (dispute_outcome == "rejected" or issue.is_disputed or bool(pending_reqs))
        )
    ):
        raise PermissionDenied("Luật bốn mắt: không thể tự bác bỏ phản hồi lỗi trên job mình đã kiểm tra.")

    now = timezone.now()
    prev_status = issue.status
    was_tampered = issue.tampered
    cleared_tamper_reason = issue.tamper_reason if was_tampered else ""
    issue.ruled_by = actor
    issue.ruled_at = now
    issue.ruling_note = ruling_note
    issue.tampered = False

    voided_error_ids: list[int] = []
    if decision == "ruling":
        issue.ruling_label = ruling_label
        issue.ruling_attributes = ruling_attributes
        issue.status = JobIssue.Status.OPEN
        issue.reopened_after_comment_id = max(issue.reopened_after_comment_id, issue.cvat_last_comment_id)
        if dispute_outcome == "rejected" or issue.is_disputed or pending_reqs:
            issue.is_disputed = False
            _finalize_linked_requests(
                project=project,
                job=job,
                pending_reqs=pending_reqs,
                actor=actor,
                new_status=AnnotatorRequest.Status.REJECTED,
                progress_note="",
                resolution_note=ruling_note or "PM đã phán quyết và bác bỏ phản hồi lỗi.",
                voided_error_ids=[],
                now=now,
            )
    elif decision == "not_an_issue":
        issue.status = JobIssue.Status.NOT_AN_ISSUE
        issue.is_disputed = False
        issue.last_applied_lifecycle_comment_id = max(
            issue.last_applied_lifecycle_comment_id, issue.cvat_last_comment_id
        )
        for err in errors:
            if not err.is_voided:
                err.is_voided = True
                err.save(update_fields=["is_voided"])
            voided_error_ids.append(err.pk)
        _finalize_linked_requests(
            project=project,
            job=job,
            pending_reqs=pending_reqs,
            actor=actor,
            new_status=AnnotatorRequest.Status.RESOLVED,
            progress_note="",
            resolution_note=ruling_note or "PM phán quyết issue không phải lỗi (not_an_issue).",
            voided_error_ids=voided_error_ids,
            now=now,
        )
    else:  # decision == "resolved"
        issue.status = JobIssue.Status.RESOLVED
        issue.is_disputed = False
        issue.last_applied_lifecycle_comment_id = max(
            issue.last_applied_lifecycle_comment_id, issue.cvat_last_comment_id
        )
        if pending_reqs:
            _finalize_linked_requests(
                project=project,
                job=job,
                pending_reqs=pending_reqs,
                actor=actor,
                new_status=AnnotatorRequest.Status.REJECTED,
                progress_note="",
                resolution_note=ruling_note or "PM xác nhận issue đã xử lý.",
                voided_error_ids=[],
                now=now,
            )

    issue.save()
    _unpin_issue_notifications(project, job, issue)
    ActivityLog.record(
        project=project,
        actor=actor,
        action="issue.ruling",
        target=job,
        job=job,
        before={"status": prev_status},
        after={
            "job_issue_id": issue.pk,
            "cvat_issue_id": issue.cvat_issue_id,
            "decision": decision,
            "status": issue.status,
            "ruling_label": issue.ruling_label,
            "voided_error_ids": voided_error_ids,
            **({"cleared_tamper_reason": cleared_tamper_reason} if cleared_tamper_reason else {}),
        },
        note=ruling_note,
    )
    if decision == "ruling" or not pending_reqs:
        label_info = f" -> {issue.ruling_label}" if (decision == "ruling" and issue.ruling_label) else ""
        _notify_ruling_parties(
            project,
            job,
            issue,
            actor=actor,
            title=f"PM đã phán quyết issue #{issue.cvat_issue_id}{label_info}",
            body=ruling_note or f"{job.name}: {issue.get_status_display()}",
        )
    if decision in ("not_an_issue", "resolved") and job.status == JobStatus.APPROVED:
        notify_batch_ready_for_delivery(project, job.batch, actor=actor)
    return issue


def pm_rule_job_issue(
    project: Project,
    issue_id: int,
    *,
    actor: User,
    decision: str,
    ruling_label: str = "",
    ruling_attributes: dict[str, Any] | None = None,
    ruling_note: str = "",
    dispute_outcome: str | None = None,
) -> JobIssue:
    with transaction.atomic():
        batch_id = (
            JobIssue.objects.filter(pk=issue_id, project=project)
            .values_list("job__batch_id", flat=True)
            .first()
        )
        if batch_id is None:
            raise NotFound("Không tìm thấy issue trong organization.")
        Batch.objects.select_for_update(of=("self",)).filter(pk=batch_id, project=project).first()
        job, issue = _lock_job_and_issue(project, issue_id)
        if job.batch_id != batch_id:
            raise ValidationError("Job vừa được chuyển task, vui lòng thử lại.")
        errors = list(
            ReviewError.objects.select_for_update(of=("self",))
            .filter(job=job, job_issue=issue)
            .order_by("id")
        )
        pending_reqs = list(
            AnnotatorRequest.objects.select_for_update(of=("self",))
            .filter(
                project=project,
                job=job,
                request_type=AnnotatorRequest.RequestType.ERROR_DISPUTE,
                status=AnnotatorRequest.Status.PENDING_PM,
            )
            .filter(Q(job_issue=issue) | Q(review_error__job_issue=issue))
            .order_by("id")
        )
        return _apply_pm_issue_ruling_locked(
            project=project,
            job=job,
            issue=issue,
            actor=actor,
            decision=decision,
            ruling_label=ruling_label,
            ruling_attributes=ruling_attributes or {},
            ruling_note=ruling_note,
            dispute_outcome=dispute_outcome,
            pending_reqs=pending_reqs,
            errors=errors,
        )


def resolve_annotator_request_atomic(
    project: Project,
    req_id: int,
    *,
    actor: User,
    new_status: str,
    progress_note: str = "",
    resolution_note: str = "",
) -> AnnotatorRequest:
    """Resolve an AnnotatorRequest under canonical lock order (Batch -> Job -> JobIssue -> ReviewError -> AnnotatorRequest)."""
    refs = (
        AnnotatorRequest.objects.filter(pk=req_id, project=project)
        .values("job_id", "job__batch_id", "job_issue_id", "review_error_id", "review_error__job_issue_id")
        .first()
    )
    if refs is None:
        raise NotFound("Không tìm thấy yêu cầu trong organization.")

    with transaction.atomic():
        batch_id = refs["job__batch_id"]
        Batch.objects.select_for_update(of=("self",)).filter(pk=batch_id, project=project).first()
        job = _lock_job(project, refs["job_id"])
        if job.batch_id != batch_id:
            raise ValidationError("Job vừa được chuyển task, vui lòng thử lại.")
        issue_id = refs["job_issue_id"] or refs["review_error__job_issue_id"]
        issue: JobIssue | None = None
        if issue_id is not None:
            issue = (
                JobIssue.objects.select_for_update(of=("self",))
                .select_related("author", "ruled_by")
                .filter(pk=issue_id, project=project, job=job)
                .first()
            )

        errors: list[ReviewError] = []
        if refs["review_error_id"] is not None or issue is not None:
            error_parts: list[Q] = []
            if refs["review_error_id"] is not None:
                error_parts.append(Q(pk=refs["review_error_id"]))
            if issue is not None:
                error_parts.append(Q(job=job, job_issue=issue))
            combined_error_q = error_parts[0]
            for part in error_parts[1:]:
                combined_error_q = combined_error_q | part
            errors = list(ReviewError.objects.select_for_update(of=("self",)).filter(combined_error_q).order_by("id"))

        req_q = Q(pk=req_id)
        if issue is not None:
            req_q = req_q | (
                Q(
                    project=project,
                    job=job,
                    request_type=AnnotatorRequest.RequestType.ERROR_DISPUTE,
                    status=AnnotatorRequest.Status.PENDING_PM,
                )
                & (Q(job_issue=issue) | Q(review_error__job_issue=issue))
            )
        locked_reqs = list(
            AnnotatorRequest.objects.select_for_update(of=("self",))
            .select_related("created_by")
            .filter(req_q, project=project)
            .order_by("id")
        )
        req = next((r for r in locked_reqs if r.pk == req_id), None)
        if req is None:
            raise NotFound("Không tìm thấy yêu cầu trong organization.")
        if req.status != AnnotatorRequest.Status.PENDING_PM:
            raise ValidationError("Yêu cầu này đã được xử lý, không thể cập nhật lại.")

        if req.request_type == AnnotatorRequest.RequestType.ERROR_DISPUTE:
            _ensure_not_delivered(job)
            ann_ids, qc1_ids, qc2_ids = get_stage_history(job)
            if new_status == AnnotatorRequest.Status.RESOLVED and actor.pk in ann_ids:
                raise PermissionDenied(
                    "Luật bốn mắt: không thể tự chấp nhận phản hồi để gỡ lỗi trên job do chính mình annotate."
                )
            if new_status == AnnotatorRequest.Status.REJECTED and actor.pk in (qc1_ids | qc2_ids):
                raise PermissionDenied(
                    "Luật bốn mắt: không thể tự bác bỏ phản hồi lỗi trên job do chính mình đã kiểm tra."
                )
            if (
                new_status == AnnotatorRequest.Status.REJECTED
                and actor.pk in qc1_ids
                and (
                    job.status in (JobStatus.PENDING_QC2, JobStatus.APPROVED)
                    or (issue is not None and issue.author_stage == JobIssue.AuthorStage.QC2)
                )
            ):
                raise PermissionDenied("Luật bốn mắt: QC1 của job không thể phán quyết issue ở giai đoạn QC2/Đã duyệt.")

        if req.request_type == AnnotatorRequest.RequestType.ERROR_DISPUTE and issue is not None:
            pending_reqs = [
                r
                for r in locked_reqs
                if r.request_type == AnnotatorRequest.RequestType.ERROR_DISPUTE
                and r.status == AnnotatorRequest.Status.PENDING_PM
            ]
            if new_status == AnnotatorRequest.Status.RESOLVED:
                _apply_pm_issue_ruling_locked(
                    project=project,
                    job=job,
                    issue=issue,
                    actor=actor,
                    decision="not_an_issue",
                    ruling_label="",
                    ruling_attributes={},
                    ruling_note=resolution_note or progress_note or "Resolved via AnnotatorRequest",
                    dispute_outcome=None,
                    pending_reqs=pending_reqs,
                    errors=errors,
                )
                return req

            now = timezone.now()
            _finalize_linked_requests(
                project=project,
                job=job,
                pending_reqs=[req],
                actor=actor,
                new_status=AnnotatorRequest.Status.REJECTED,
                progress_note=progress_note,
                resolution_note=resolution_note,
                voided_error_ids=[],
                now=now,
            )
            other_pending = any(
                r.pk != req.pk
                and r.request_type == AnnotatorRequest.RequestType.ERROR_DISPUTE
                and r.status == AnnotatorRequest.Status.PENDING_PM
                for r in locked_reqs
            )
            if not other_pending:
                issue.is_disputed = False
                update_fields = ["is_disputed", "updated_at"]
                if issue.status == JobIssue.Status.UNCLEAR:
                    issue.status = JobIssue.Status.REOPENED
                    issue.reopened_after_comment_id = max(
                        issue.reopened_after_comment_id,
                        issue.cvat_last_comment_id,
                    )
                    update_fields.extend(["status", "reopened_after_comment_id"])
                issue.save(update_fields=update_fields)
                _unpin_issue_notifications(project, job, issue)
            return req

        # Legacy request without linked JobIssue (preserves existing behavior with canonical lock order).
        now = timezone.now()
        voided_error_id: int | None = None
        if (
            req.request_type == AnnotatorRequest.RequestType.ERROR_DISPUTE
            and new_status == AnnotatorRequest.Status.RESOLVED
            and req.review_error_id
        ):
            err = next((e for e in errors if e.pk == req.review_error_id), None)
            if err is not None:
                if not err.is_voided:
                    err.is_voided = True
                    err.save(update_fields=["is_voided"])
                voided_error_id = err.pk

        _finalize_linked_requests(
            project=project,
            job=job,
            pending_reqs=[req],
            actor=actor,
            new_status=new_status,
            progress_note=progress_note,
            resolution_note=resolution_note,
            voided_error_ids=[voided_error_id] if voided_error_id is not None else [],
            now=now,
        )
        return req
