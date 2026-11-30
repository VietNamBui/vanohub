"""Đối soát người phụ trách từ CVAT → VanoHub (Alt 1) an toàn chống ghi đè chéo và bảo toàn 4-eyes."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from django.utils import timezone

from accounts.datetime_utils import app_timezone
from accounts.models import Role, RoleAssignment, User
from jobs.models import STAGE_STATUSES, Job, JobStatus
from projects.models import ActivityLog, Project
from projects.notifications import notify_assigned, unpin_qc1_assignment_needed
from quality.qc2 import get_stage_history
from teams.models import TeamMember

from ..models import CvatAssigneeOutbox
from ..schemas import CvatJobPayload
from .common import SYNCABLE_STATUSES, _is_workflow_frozen


@dataclass
class AssigneeSyncContext:
    """Ngữ cảnh dùng chung cho 1 lượt đồng bộ CVAT nhằm tránh N+1 query."""

    role_users: dict[str, set[int]]
    team_members: dict[int, set[int]]
    outbox_active_job_ids: set[int]
    preserved_unlinked_job_ids: set[int] = field(default_factory=set)
    adopted_count: int = 0
    conflicts: list[dict[str, Any]] = field(default_factory=list)


def build_assignee_sync_context(project: Project) -> AssigneeSyncContext:
    role_users: dict[str, set[int]] = {Role.ANNOTATOR: set(), Role.QC1: set()}
    for role, uid in RoleAssignment.objects.filter(
        project=project,
        role__in=[Role.ANNOTATOR, Role.QC1],
        user__is_active=True,
        user__is_staff=False,
    ).values_list("role", "user_id"):
        role_users[role].add(uid)

    team_members: dict[int, set[int]] = defaultdict(set)
    for team_id, uid in TeamMember.objects.filter(team__project=project).values_list("team_id", "user_id"):
        team_members[team_id].add(uid)

    outbox_active_job_ids = set(
        CvatAssigneeOutbox.objects.filter(
            project=project,
            status__in=[CvatAssigneeOutbox.Status.PENDING, CvatAssigneeOutbox.Status.PROCESSING],
        ).values_list("job_id", flat=True)
    )
    return AssigneeSyncContext(
        role_users=role_users,
        team_members=team_members,
        outbox_active_job_ids=outbox_active_job_ids,
    )


def _target_slot_for_status(status: str) -> tuple[str, str] | None:
    if status in STAGE_STATUSES["annotation"]:
        return "annotator", Role.ANNOTATOR
    if status in (JobStatus.PENDING_QC1, JobStatus.QC1_REVIEWING):
        return "qc1_reviewer", Role.QC1
    return None


def _passes_adoption_checks(
    job: Job,
    candidate: User,
    *,
    slot: str,
    target_role: str,
    ctx: AssigneeSyncContext,
) -> str | None:
    if not candidate.is_active or candidate.is_staff or candidate.pk not in ctx.role_users.get(target_role, set()):
        return "missing_role_or_inactive"
    team_id = job.batch.team_id
    if team_id is not None and candidate.pk not in ctx.team_members.get(team_id, set()):
        return "wrong_team"
    ann_ids, qc1_ids, qc2_ids = get_stage_history(job)
    if slot == "annotator" and candidate.pk in (qc1_ids | qc2_ids):
        return "four_eyes_conflict"
    if slot == "qc1_reviewer" and candidate.pk in (ann_ids | qc2_ids):
        return "four_eyes_conflict"
    return None


def reconcile_inbound_assignee(
    job: Job,
    cvat_job: CvatJobPayload,
    *,
    linked: dict[int, User],
    ctx: AssigneeSyncContext,
) -> bool:
    """Nhận assignee từ CVAT vào vị trí còn trống (fill-empty-only) với chống echo và bảo toàn unlinked."""
    if _is_workflow_frozen(job) or job.status not in SYNCABLE_STATUSES or job.pk in ctx.outbox_active_job_ids:
        return False

    slot_info = _target_slot_for_status(job.status)
    if slot_info is None:
        return False
    slot, target_role = slot_info
    remote_ts = cvat_job.assignee_updated_date
    current_user = getattr(job, slot)

    if current_user is not None:
        if remote_ts is not None and job.cvat_assignee_updated_at != remote_ts and cvat_job.assignee is not None:
            linked_user = linked.get(cvat_job.assignee.id)
            if linked_user is not None and linked_user.pk == current_user.pk:
                job.cvat_assignee_updated_at = remote_ts
                job.save(update_fields=["cvat_assignee_updated_at", "updated_at"])
        return False

    if cvat_job.assignee is None:
        if remote_ts is not None and job.cvat_assignee_updated_at != remote_ts:
            job.cvat_assignee_updated_at = remote_ts
            job.save(update_fields=["cvat_assignee_updated_at", "updated_at"])
        return False

    if (
        remote_ts is not None
        and job.cvat_assignee_updated_at is not None
        and remote_ts <= job.cvat_assignee_updated_at
    ):
        return False

    candidate = linked.get(cvat_job.assignee.id)
    if candidate is None:
        ctx.preserved_unlinked_job_ids.add(job.pk)
        ctx.conflicts.append({
            "job_id": job.pk,
            "cvat_job_id": cvat_job.id,
            "cvat_user_id": cvat_job.assignee.id,
            "reason": "unlinked_cvat_user",
        })
        return False

    conflict_reason = _passes_adoption_checks(job, candidate, slot=slot, target_role=target_role, ctx=ctx)
    if conflict_reason is not None:
        ctx.conflicts.append({
            "job_id": job.pk,
            "cvat_job_id": cvat_job.id,
            "user_id": candidate.pk,
            "reason": conflict_reason,
        })
        return False

    setattr(job, slot, candidate)
    update_fields = [slot, "updated_at"]
    if remote_ts is not None and job.cvat_assignee_updated_at != remote_ts:
        job.cvat_assignee_updated_at = remote_ts
        update_fields.append("cvat_assignee_updated_at")
    job.save(update_fields=update_fields)

    ActivityLog.record(
        project=job.project,
        actor=None,
        action="job.assign",
        target=job,
        job=job,
        before={slot: None},
        after={slot: candidate.pk, "event": "cvat.assignee_sync", "cvat_user_id": cvat_job.assignee.id},
        note="Đồng bộ người phụ trách từ CVAT",
    )
    with timezone.override(app_timezone()):
        notify_assigned(
            job.project,
            job,
            candidate,
            role_label=("Annotator" if slot == "annotator" else "QC1"),
            actor=None,
            reason="Đồng bộ người phụ trách từ CVAT",
        )
        if slot == "qc1_reviewer":
            unpin_qc1_assignment_needed(job.project, job)
    ctx.adopted_count += 1
    return True
