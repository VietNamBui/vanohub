"""Two-Gate queries and actor authority checks for JobIssue."""

from __future__ import annotations

from django.db.models import Q
from rest_framework.exceptions import PermissionDenied

from accounts.models import Role, User
from jobs.models import Job, JobStatus
from projects.models import EscalationPolicy, Project
from teams.models import TeamMember

from ..models import AuditSample, JobIssue
from ..qc2 import get_stage_history
from .common import _BLOCKING_SEVERITIES, _user_roles


def is_authorized_qc_actor(
    job: Job,
    project: Project,
    user: User | None,
    stage_history: tuple[set[int], set[int], set[int]] | None = None,
    *,
    roles_by_user: dict[int, set[Role]] | None = None,
) -> bool:
    if user is None or not user.is_active:
        return False
    ann_ids, qc1_ids, qc2_ids = stage_history if stage_history is not None else get_stage_history(job)
    roles = _user_roles(project, user, roles_by_user=roles_by_user)
    if Role.QC2 in roles and user.pk not in (ann_ids | qc1_ids):
        return True
    return bool(Role.QC1 in roles and user.pk not in (ann_ids | qc2_ids))


def _evaluate_issue_authority(
    job: Job,
    project: Project,
    owner_cvat_id: int | None,
    *,
    is_clarification: bool,
    cvat_user_map: dict[int, User],
    stage_history: tuple[set[int], set[int], set[int]],
    roles_by_user: dict[int, set[Role]] | None = None,
) -> tuple[User | None, str, str]:
    if owner_cvat_id is None or owner_cvat_id not in cvat_user_map:
        return None, JobIssue.AuthorStage.NONE, JobIssue.AuthorityStatus.REJECTED_AUTHOR
    user = cvat_user_map[owner_cvat_id]
    if not user.is_active:
        return user, JobIssue.AuthorStage.NONE, JobIssue.AuthorityStatus.REJECTED_AUTHOR

    ann_ids, qc1_ids, qc2_ids = stage_history
    roles = _user_roles(project, user, roles_by_user=roles_by_user)
    if (
        is_clarification
        and Role.ANNOTATOR in roles
        and user.pk == job.annotator_id
        and not (job.is_escalated and project.escalation_policy == EscalationPolicy.BLOCK)
        and job.status not in (JobStatus.PENDING_QC2, JobStatus.APPROVED, JobStatus.DELIVERED)
    ):
        return user, JobIssue.AuthorStage.ANNOTATOR, JobIssue.AuthorityStatus.VALID
    if (
        Role.QC2 in roles
        and user.pk not in (ann_ids | qc1_ids)
        and (
            Role.PROJECT_MANAGER in roles
            or job.status in (JobStatus.PENDING_QC2, JobStatus.APPROVED)
            or AuditSample.objects.filter(job=job, auditor=user).exists()
        )
    ):
        return user, JobIssue.AuthorStage.QC2, JobIssue.AuthorityStatus.VALID
    if (
        Role.QC1 in roles
        and user.pk not in (ann_ids | qc2_ids)
        and job.status not in (JobStatus.PENDING_QC2, JobStatus.APPROVED, JobStatus.DELIVERED)
        and job.qc1_reviewer_id in (None, user.pk)
        and (
            job.qc1_reviewer_id == user.pk
            or not job.batch.team_id
            or TeamMember.objects.filter(user=user, team_id=job.batch.team_id).exists()
        )
    ):
        return user, JobIssue.AuthorStage.QC1, JobIssue.AuthorityStatus.VALID
    return user, JobIssue.AuthorStage.NONE, JobIssue.AuthorityStatus.REJECTED_AUTHOR


def submit_blocking_issues(job: Job) -> list[JobIssue]:
    """Submit Gate: blocks open/reopened major/critical/ruled issues; allows unclear holds."""
    if not job.project.issue_gate_enabled:
        return []
    return list(
        JobIssue.objects.filter(
            job=job,
            authority_status=JobIssue.AuthorityStatus.VALID,
            source_missing=False,
            status__in=[JobIssue.Status.OPEN, JobIssue.Status.REOPENED],
        )
        .filter(Q(severity__in=_BLOCKING_SEVERITIES) | Q(ruled_at__isnull=False))
        .order_by("id")
    )


def _acceptance_blocking_q() -> Q:
    return (
        Q(tampered=True)
        | (Q(source_missing=True) & ~Q(status__in=[JobIssue.Status.RESOLVED, JobIssue.Status.NOT_AN_ISSUE]))
        | Q(status=JobIssue.Status.UNCLEAR)
        | (
            Q(status__in=[JobIssue.Status.OPEN, JobIssue.Status.REOPENED, JobIssue.Status.ADDRESSED])
            & (Q(severity__in=_BLOCKING_SEVERITIES) | Q(ruled_at__isnull=False))
        )
    )


def acceptance_blocking_issues(job: Job) -> list[JobIssue]:
    """Acceptance Gate: blocks unclear holds, tampered/missing issues, and unverified blockers."""
    if not job.project.issue_gate_enabled:
        return []
    return list(
        JobIssue.objects.filter(
            job=job,
            authority_status=JobIssue.AuthorityStatus.VALID,
        )
        .filter(_acceptance_blocking_q())
        .order_by("id")
    )


def acceptance_blocking_issues_for_jobs(project: Project, jobs: list[Job]) -> list[JobIssue]:
    if not project.issue_gate_enabled or not jobs:
        return []
    return list(
        JobIssue.objects.filter(
            project=project,
            job_id__in=[j.pk for j in jobs],
            authority_status=JobIssue.AuthorityStatus.VALID,
        )
        .filter(_acceptance_blocking_q())
        .order_by("id")
    )


def acceptance_blocking_batch_ids(project: Project) -> set[int]:
    if not project.issue_gate_enabled:
        return set()
    return set(
        JobIssue.objects.filter(
            project=project,
            authority_status=JobIssue.AuthorityStatus.VALID,
        )
        .filter(_acceptance_blocking_q())
        .values_list("job__batch_id", flat=True)
        .distinct()
    )


def _check_qc_issue_action_access(
    job: Job,
    project: Project,
    actor: User,
    *,
    issue: JobIssue,
    can_manage_jobs: bool,
    can_audit: bool,
    stage_history: tuple[set[int], set[int], set[int]] | None = None,
    roles_by_user: dict[int, set[Role]] | None = None,
) -> None:
    history = stage_history if stage_history is not None else get_stage_history(job)
    ann_ids, qc1_ids, qc2_ids = history
    if not is_authorized_qc_actor(job, project, actor, history, roles_by_user=roles_by_user):
        raise PermissionDenied("Luật bốn mắt / phân quyền: bạn không được xử lý issue trên job này.")
    roles = _user_roles(project, actor, roles_by_user=roles_by_user)
    can_act_qc2 = can_audit and actor.pk not in (ann_ids | qc1_ids)
    # Dual PM+QC1 who is conflicted on QC2 must still obey the PENDING_QC2 / APPROVED stage boundary.
    if not can_act_qc2 and job.status in (JobStatus.PENDING_QC2, JobStatus.APPROVED):
        raise PermissionDenied("Job đang ở giai đoạn QC2/Đã duyệt — QC1 không thể thay đổi issue.")
    if can_manage_jobs:
        return
    if can_act_qc2:
        has_assigned_qc2 = AuditSample.objects.filter(
            job=job,
            auditor=actor,
            result=AuditSample.Result.PENDING,
        ).exists()
        if has_assigned_qc2 or issue.author_id == actor.pk:
            return
        if not (Role.QC1 in roles and actor.pk not in (ann_ids | qc2_ids)):
            raise PermissionDenied("Bạn không được phân công QC2 cho job này hoặc không phải người tạo issue.")

    # QC1-only actor (or dual QC1+QC2 acting in QC1 capacity)
    if job.status in (JobStatus.PENDING_QC2, JobStatus.APPROVED):
        raise PermissionDenied("Job đang ở giai đoạn QC2/Đã duyệt — QC1 không thể thay đổi issue.")
    if job.qc1_reviewer_id and job.qc1_reviewer_id != actor.pk:
        raise PermissionDenied("Job này đã được giao cho người QC1 khác.")
    if not job.qc1_reviewer_id and job.batch.team_id:
        t_ids = list(TeamMember.objects.filter(user=actor, team__project=project).values_list("team_id", flat=True))
        if job.batch.team_id not in t_ids:
            raise PermissionDenied("Job thuộc batch của team khác — bạn không thể thao tác.")


def _can_actor_apply_qc_comment(
    job: Job,
    project: Project,
    actor: User | None,
    *,
    issue: JobIssue,
    stage_history: tuple[set[int], set[int], set[int]],
    is_resolve: bool,
    roles_by_user: dict[int, set[Role]] | None = None,
) -> bool:
    if actor is None or not actor.is_active:
        return False
    roles = _user_roles(project, actor, roles_by_user=roles_by_user)
    can_manage_jobs = Role.PROJECT_MANAGER in roles
    can_audit = Role.QC2 in roles
    if is_resolve and issue.is_clarification and issue.ruled_at is None and not can_manage_jobs:
        return False
    if not can_manage_jobs and job.is_escalated and project.escalation_policy == EscalationPolicy.BLOCK:
        return False
    try:
        _check_qc_issue_action_access(
            job,
            project,
            actor,
            issue=issue,
            can_manage_jobs=can_manage_jobs,
            can_audit=can_audit,
            stage_history=stage_history,
            roles_by_user=roles_by_user,
        )
    except PermissionDenied:
        return False
    return True
