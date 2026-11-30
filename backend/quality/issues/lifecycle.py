"""JobIssue workflow transitions and annotator dispute linking."""

from __future__ import annotations

from django.db import transaction
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError

from accounts.models import User
from jobs.models import ACTIVE_ANNOTATOR_STATUSES, AnnotatorRequest, Job, JobStatus
from projects.models import ActivityLog, Batch, DataStatus, Project, UserNotification
from projects.notifications import notify_batch_ready_for_delivery

from ..models import JobIssue, ReviewError
from .common import (
    _ensure_editable,
    _ensure_not_escalated,
    _lock_job_and_issue,
    _project_pms,
    _request_action_url,
    _unpin_issue_notifications,
)
from .gates import _check_qc_issue_action_access


def _create_or_link_dispute_request(
    *,
    project: Project,
    job: Job,
    issue: JobIssue,
    actor: User,
    reason: str,
    source: str,
    idempotent: bool,
) -> AnnotatorRequest:
    """Create or link an AnnotatorRequest(error_dispute) for a JobIssue in canonical lock order."""
    clean_reason = reason.strip()
    errs = list(
        ReviewError.objects.select_for_update(of=("self",))
        .filter(job=job, job_issue=issue, is_voided=False)
        .order_by("id")
    )
    latest_err = errs[-1] if errs else None
    pending_reqs = list(
        AnnotatorRequest.objects.select_for_update(of=("self",))
        .filter(
            project=project,
            job=job,
            job_issue=issue,
            request_type=AnnotatorRequest.RequestType.ERROR_DISPUTE,
            status=AnnotatorRequest.Status.PENDING_PM,
        )
        .order_by("id")
    )
    if pending_reqs:
        if idempotent:
            issue.is_disputed = True
            issue.dispute_reason = clean_reason
            if issue.status in (JobIssue.Status.OPEN, JobIssue.Status.REOPENED, JobIssue.Status.ADDRESSED):
                issue.status = JobIssue.Status.UNCLEAR
            return pending_reqs[0]
        raise ValidationError("Đã có yêu cầu phản hồi đang chờ PM xử lý cho issue này.")

    issue.is_disputed = True
    issue.dispute_reason = clean_reason
    if issue.status in (JobIssue.Status.OPEN, JobIssue.Status.REOPENED, JobIssue.Status.ADDRESSED):
        issue.status = JobIssue.Status.UNCLEAR

    pms = _project_pms(project)
    handler = pms[0] if pms else None
    title = f"Phản hồi issue #{issue.cvat_issue_id} · {job.name}"[:255]
    req = AnnotatorRequest.objects.create(
        project=project,
        job=job,
        review_error=latest_err,
        job_issue=issue,
        request_type=AnnotatorRequest.RequestType.ERROR_DISPUTE,
        status=AnnotatorRequest.Status.PENDING_PM,
        title=title,
        reason=clean_reason,
        progress_note="PM đang đối chiếu issue được phản hồi.",
        created_by=actor,
        handler=handler,
        handler_role="PM",
    )
    ActivityLog.record(
        project=project,
        actor=actor,
        action="issue.dispute",
        target=job,
        job=job,
        after={
            "job_issue_id": issue.pk,
            "cvat_issue_id": issue.cvat_issue_id,
            "request_id": req.pk,
            "source": source,
        },
        note=clean_reason,
    )
    if actor.notify_request_updates:
        handler_name = handler.get_full_name() or handler.username if handler else "PM"
        UserNotification.objects.create(
            recipient=actor,
            project=project,
            job=job,
            category=UserNotification.Category.DISPUTE,
            title=f"PM đã nhận phản hồi lỗi #{issue.cvat_issue_id}",
            body=f"{handler_name} đang xem yêu cầu '{req.title}' trên {job.name}.",
            action_url=_request_action_url(project.pk),
            is_pinned_pending=True,
        )
    reporter_name = actor.get_full_name() or actor.username
    frame_txt = f" (frame {issue.frame_number})" if issue.frame_number is not None else ""
    code_txt = f" [{issue.defect_code}]" if issue.defect_code else ""
    pm_dispute_body = f"{reporter_name} phản hồi issue #{issue.cvat_issue_id}{code_txt}{frame_txt}: {clean_reason}"
    for pm in pms:
        if pm.pk != actor.pk and pm.notify_request_updates:
            UserNotification.objects.create(
                recipient=pm,
                project=project,
                job=job,
                category=UserNotification.Category.DISPUTE,
                title=f"Phản hồi issue #{issue.cvat_issue_id} · {job.name}",
                body=pm_dispute_body,
                action_url=_request_action_url(project.pk),
                is_pinned_pending=True,
            )
    return req


def address_job_issue(project: Project, issue_id: int, *, actor: User, note: str = "") -> JobIssue:
    with transaction.atomic():
        job, issue = _lock_job_and_issue(project, issue_id)
        if job.annotator_id != actor.pk:
            raise PermissionDenied("Bạn chỉ có thể đánh dấu đã sửa issue trên job được giao cho mình.")
        _ensure_editable(job)
        _ensure_not_escalated(job)
        if job.status not in ACTIVE_ANNOTATOR_STATUSES:
            raise ValidationError("Chỉ đánh dấu đã sửa khi job đang ở giai đoạn Annotator.")
        if issue.authority_status != JobIssue.AuthorityStatus.VALID:
            raise ValidationError("Issue này không hợp lệ.")
        if issue.is_clarification and issue.ruled_at is None:
            raise ValidationError("Không thể tự xác nhận sửa issue làm rõ (CLS-UNK/CLS-UNCL) trước khi PM phán quyết.")
        if issue.status not in (JobIssue.Status.OPEN, JobIssue.Status.REOPENED):
            raise ValidationError(f"Không thể đánh dấu đã sửa issue đang ở trạng thái {issue.get_status_display()}.")

        prev_status = issue.status
        issue.status = JobIssue.Status.ADDRESSED
        issue.save(update_fields=["status", "updated_at"])
        ActivityLog.record(
            project=project,
            actor=actor,
            action="issue.address",
            target=job,
            job=job,
            before={"status": prev_status},
            after={
                "job_issue_id": issue.pk,
                "cvat_issue_id": issue.cvat_issue_id,
                "status": issue.status,
            },
            note=note,
        )
        return issue


def dispute_job_issue(
    project: Project,
    issue_id: int,
    *,
    actor: User,
    reason: str,
) -> tuple[JobIssue, AnnotatorRequest]:
    with transaction.atomic():
        job, issue = _lock_job_and_issue(project, issue_id)
        if job.annotator_id != actor.pk:
            raise PermissionDenied("Bạn chỉ có thể phản hồi issue trên job được giao cho mình.")
        if job.status in (JobStatus.APPROVED, JobStatus.DELIVERED):
            raise ValidationError("Không thể gửi phản hồi trên job đã duyệt hoặc đã bàn giao.")
        if job.is_locked or job.batch.status != DataStatus.ACTIVE or job.dataset.status != DataStatus.ACTIVE:
            raise ValidationError("Job, Task hoặc Project đang bị khoá.")
        if issue.authority_status != JobIssue.AuthorityStatus.VALID:
            raise ValidationError("Issue này không hợp lệ.")
        if issue.status not in (JobIssue.Status.OPEN, JobIssue.Status.REOPENED, JobIssue.Status.ADDRESSED):
            raise ValidationError(f"Không thể phản hồi issue đang ở trạng thái {issue.get_status_display()}.")

        req = _create_or_link_dispute_request(
            project=project,
            job=job,
            issue=issue,
            actor=actor,
            reason=reason,
            source="api",
            idempotent=False,
        )
        issue.save(update_fields=["is_disputed", "dispute_reason", "status", "updated_at"])
        return issue, req


def resolve_job_issue(
    project: Project,
    issue_id: int,
    *,
    actor: User,
    note: str = "",
    can_manage_jobs: bool = False,
    can_audit: bool = False,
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
        _ensure_editable(job)
        if not can_manage_jobs:
            _ensure_not_escalated(job)
        _check_qc_issue_action_access(
            job,
            project,
            actor,
            issue=issue,
            can_manage_jobs=can_manage_jobs,
            can_audit=can_audit,
        )
        if issue.authority_status != JobIssue.AuthorityStatus.VALID:
            raise ValidationError("Issue này không hợp lệ.")
        if issue.status == JobIssue.Status.NOT_AN_ISSUE:
            raise ValidationError("Issue đã được PM chốt không phải lỗi (not_an_issue).")
        if issue.status == JobIssue.Status.RESOLVED:
            raise ValidationError("Issue đã được xác nhận đã xử lý (resolved).")
        if issue.is_disputed or issue.status == JobIssue.Status.UNCLEAR:
            raise ValidationError("Issue đang tranh chấp hoặc chờ PM phán quyết (UNCLEAR) — cần PM xử lý qua màn hình phán quyết.")

        prev_status = issue.status
        issue.status = JobIssue.Status.RESOLVED
        issue.last_applied_lifecycle_comment_id = max(
            issue.last_applied_lifecycle_comment_id, issue.cvat_last_comment_id
        )
        issue.save(update_fields=["status", "last_applied_lifecycle_comment_id", "updated_at"])
        _unpin_issue_notifications(project, job, issue)
        ActivityLog.record(
            project=project,
            actor=actor,
            action="issue.resolve",
            target=job,
            job=job,
            before={"status": prev_status},
            after={
                "job_issue_id": issue.pk,
                "cvat_issue_id": issue.cvat_issue_id,
                "status": issue.status,
            },
            note=note,
        )
        if job.status == JobStatus.APPROVED:
            notify_batch_ready_for_delivery(project, job.batch, actor=actor)
        return issue


def reopen_job_issue(
    project: Project,
    issue_id: int,
    *,
    actor: User,
    note: str = "",
    can_manage_jobs: bool = False,
    can_audit: bool = False,
) -> JobIssue:
    with transaction.atomic():
        job, issue = _lock_job_and_issue(project, issue_id)
        _ensure_editable(job)
        if not can_manage_jobs:
            _ensure_not_escalated(job)
        _check_qc_issue_action_access(
            job,
            project,
            actor,
            issue=issue,
            can_manage_jobs=can_manage_jobs,
            can_audit=can_audit,
        )
        if issue.authority_status != JobIssue.AuthorityStatus.VALID:
            raise ValidationError("Issue này không hợp lệ.")
        if issue.status == JobIssue.Status.NOT_AN_ISSUE:
            raise ValidationError("Issue đã được PM chốt không phải lỗi (not_an_issue).")
        if issue.status == JobIssue.Status.REOPENED:
            raise ValidationError("Issue đã đang ở trạng thái mở lại (reopened).")
        if issue.is_disputed or issue.status == JobIssue.Status.UNCLEAR:
            raise ValidationError("Issue đang tranh chấp hoặc chờ PM phán quyết (UNCLEAR), không thể mở lại.")

        prev_status = issue.status
        issue.status = JobIssue.Status.REOPENED
        issue.reopened_after_comment_id = max(issue.reopened_after_comment_id, issue.cvat_last_comment_id)
        issue.last_applied_lifecycle_comment_id = max(
            issue.last_applied_lifecycle_comment_id, issue.cvat_last_comment_id
        )
        issue.save(
            update_fields=[
                "status",
                "reopened_after_comment_id",
                "last_applied_lifecycle_comment_id",
                "updated_at",
            ]
        )
        ActivityLog.record(
            project=project,
            actor=actor,
            action="issue.reopen",
            target=job,
            job=job,
            before={"status": prev_status},
            after={
                "job_issue_id": issue.pk,
                "cvat_issue_id": issue.cvat_issue_id,
                "status": issue.status,
                "reopened_after_comment_id": issue.reopened_after_comment_id,
            },
            note=note,
        )
        return issue
