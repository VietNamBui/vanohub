"""Shared lock helpers, authorization guards, and notifications for JobIssue."""

from __future__ import annotations

from collections.abc import Iterable

from rest_framework.exceptions import NotFound, ValidationError

from accounts.models import Role, RoleAssignment, User, expand_roles
from jobs.models import Job, JobStatus
from projects.models import DataStatus, EscalationPolicy, Project, UserNotification

from ..models import JobIssue

_ISSUE_IMPORT_LOCK_NS = 0x56484A49  # "VHJI"
_BLOCKING_SEVERITIES = ("critical", "major")


def _lock_job(project: Project, job_id: int) -> Job:
    job = (
        Job.objects.select_for_update(of=("self",))
        .select_related("batch", "dataset", "batch__team", "project", "annotator", "qc1_reviewer")
        .filter(pk=job_id, project=project)
        .first()
    )
    if job is None:
        raise NotFound("Không tìm thấy job trong organization.")
    return job


def _ensure_editable(job: Job) -> None:
    if job.is_locked:
        raise ValidationError(f"Job {job} đang bị khoá.")
    if job.batch.status != DataStatus.ACTIVE:
        raise ValidationError(f"Task của job {job} đã khoá hoặc đã bàn giao.")
    if job.dataset.status != DataStatus.ACTIVE:
        raise ValidationError(f"Project của job {job} đã khoá.")
    if job.status == JobStatus.DELIVERED:
        raise ValidationError(f"Job {job} đã bàn giao.")


def _ensure_not_escalated(job: Job) -> None:
    if job.is_escalated and job.project.escalation_policy == EscalationPolicy.BLOCK:
        raise ValidationError("Job đang ở trạng thái Escalated, chờ PM xử lý.")


def _ensure_not_delivered(job: Job) -> None:
    if (
        job.status == JobStatus.DELIVERED
        or job.batch.status == DataStatus.DELIVERED
        or job.dataset.status == DataStatus.DELIVERED
    ):
        raise ValidationError("Không thể thao tác khi job hoặc task đã bàn giao (BG03).")


def _project_pms(project: Project) -> list[User]:
    assignments = (
        RoleAssignment.objects.filter(project=project, role=Role.PROJECT_MANAGER, user__is_active=True)
        .select_related("user")
        .order_by("user_id")
    )
    seen: set[int] = set()
    out: list[User] = []
    for a in assignments:
        if a.user_id not in seen:
            seen.add(a.user_id)
            out.append(a.user)
    return out


def _preload_project_roles(project: Project, user_ids: Iterable[int]) -> dict[int, set[Role]]:
    ids = sorted({uid for uid in user_ids if uid})
    if not ids:
        return {}
    raw: dict[int, set[str]] = {uid: set() for uid in ids}
    for uid, role in RoleAssignment.objects.filter(project=project, user_id__in=ids).values_list("user_id", "role"):
        raw[uid].add(role)
    return {uid: {Role(r) for r in expand_roles(rset)} for uid, rset in raw.items()}


def _user_roles(
    project: Project,
    user: User,
    *,
    roles_by_user: dict[int, set[Role]] | None = None,
) -> set[Role]:
    if roles_by_user is not None and user.pk in roles_by_user:
        roles = set(roles_by_user[user.pk])
    else:
        roles = set(user.get_project_roles(project))
    if getattr(user, "is_superuser", False):
        roles |= {Role(r) for r in expand_roles([Role.PROJECT_MANAGER])}
    return roles


def _issue_action_url(project_id: int, issue_id: int) -> str:
    return f"/projects/{project_id}/jobs?issue={issue_id}"


def _request_action_url(project_id: int) -> str:
    return f"/projects/{project_id}/annotator/requests"


def _pin_pm_issue_notification(project: Project, job: Job, issue: JobIssue, *, title: str, body: str) -> None:
    action_url = _issue_action_url(project.pk, issue.pk)
    for pm in _project_pms(project):
        already = UserNotification.objects.filter(
            recipient=pm,
            project=project,
            job=job,
            category=UserNotification.Category.DISPUTE,
            action_url=action_url,
            is_pinned_pending=True,
        ).exists()
        if not already:
            UserNotification.objects.create(
                recipient=pm,
                project=project,
                job=job,
                category=UserNotification.Category.DISPUTE,
                title=title[:200],
                body=body,
                action_url=action_url,
                is_pinned_pending=True,
            )


def _unpin_issue_notifications(project: Project, job: Job, issue: JobIssue) -> None:
    UserNotification.objects.filter(
        project=project,
        job=job,
        category=UserNotification.Category.DISPUTE,
        action_url=_issue_action_url(project.pk, issue.pk),
        is_pinned_pending=True,
    ).update(is_pinned_pending=False)


def _unpin_request_notifications(project: Project, job: Job, created_by_ids: set[int]) -> None:
    pm_ids = {pm.pk for pm in _project_pms(project)}
    unpin_recipients = pm_ids | created_by_ids
    if not unpin_recipients:
        return
    UserNotification.objects.filter(
        recipient_id__in=unpin_recipients,
        project=project,
        job=job,
        category=UserNotification.Category.DISPUTE,
        action_url=_request_action_url(project.pk),
        is_pinned_pending=True,
    ).update(is_pinned_pending=False)


def _notify_ruling_parties(
    project: Project,
    job: Job,
    issue: JobIssue,
    *,
    actor: User,
    title: str,
    body: str,
) -> None:
    action_url = _issue_action_url(project.pk, issue.pk)
    if (
        job.annotator is not None
        and job.annotator.is_active
        and job.annotator_id != actor.pk
        and job.annotator.notify_request_updates
    ):
        UserNotification.objects.create(
            recipient=job.annotator,
            project=project,
            job=job,
            category=UserNotification.Category.DISPUTE,
            title=title[:200],
            body=body,
            action_url=action_url,
        )
    if (
        job.qc1_reviewer is not None
        and job.qc1_reviewer.is_active
        and job.qc1_reviewer_id != actor.pk
        and job.qc1_reviewer_id != job.annotator_id
    ):
        UserNotification.objects.create(
            recipient=job.qc1_reviewer,
            project=project,
            job=job,
            category=UserNotification.Category.DISPUTE,
            title=title[:200],
            body=body,
            action_url=action_url,
        )


def _lock_job_and_issue(project: Project, issue_id: int) -> tuple[Job, JobIssue]:
    job_id = JobIssue.objects.filter(pk=issue_id, project=project).values_list("job_id", flat=True).first()
    if job_id is None:
        raise NotFound("Không tìm thấy issue trong organization.")
    job = _lock_job(project, job_id)
    issue = (
        JobIssue.objects.select_for_update(of=("self",))
        .select_related("author", "ruled_by")
        .filter(pk=issue_id, project=project, job=job)
        .first()
    )
    if issue is None:
        raise NotFound("Không tìm thấy issue trong organization.")
    return job, issue
