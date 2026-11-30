"""Phân bổ thông minh (Smart Assignment) cho Annotator & QC1.

- Tôn trọng giới hạn WIP theo vai trò: QC1 mặc định bằng 1/2 Annotator và luôn nhỏ hơn Annotator (khi WIP Annotator ≥ 2).
- Tôn trọng định mức TeamMember.capacity (với QC1 tối đa bằng 1/2 capacity thành viên).
- Tuân thủ phạm vi team của Task (Batch), luật bốn mắt đa giai đoạn và thứ tự ưu tiên DB06.
- Cân bằng tải theo: tỷ lệ sử dụng WIP → tổng object-frame đang giữ → tổng job đang giữ → đã liên kết CVAT → user_id.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from django.db import transaction
from django.db.models import Case, Count, F, IntegerField, Sum, When
from django.db.models.functions import Coalesce
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from accounts.datetime_utils import app_timezone, format_local_datetime
from accounts.models import Role, RoleAssignment, User
from accounts.serializers import UserBriefSerializer
from cvat_integration.assignee import schedule_assignee_push
from cvat_integration.models import CvatAccount
from projects.models import (
    VALID_ACTIVITY_ACTIONS,
    ActivityLog,
    DataStatus,
    EscalationPolicy,
    Project,
    UserNotification,
)
from quality.qc2 import get_stage_history_bulk
from teams.models import TeamMember

from .models import ACTIVE_ANNOTATOR_STATUSES, Job, JobStatus

ACTIVE_QC1_STATUSES: list[str] = [JobStatus.PENDING_QC1, JobStatus.QC1_REVIEWING]
_MAX_DT = datetime.max.replace(tzinfo=UTC)


@dataclass
class _CandidateState:
    user: User
    team_id: int | None
    ann_cap: int
    qc1_cap: int
    ann_load: int
    qc1_load: int
    ann_frames: int
    qc1_frames: int
    cvat_linked: bool

    def load_for(self, stage: str) -> int:
        return self.ann_load if stage == "annotation" else self.qc1_load

    def cap_for(self, stage: str) -> int:
        return self.ann_cap if stage == "annotation" else self.qc1_cap

    def frames_for(self, stage: str) -> int:
        return self.ann_frames if stage == "annotation" else self.qc1_frames

    def total_load(self) -> int:
        return self.ann_load + self.qc1_load

    def score_for(self, stage: str) -> tuple[float, int, int, int, int]:
        cap = max(1, self.cap_for(stage))
        return (
            self.load_for(stage) / cap,
            self.frames_for(stage),
            self.total_load(),
            0 if self.cvat_linked else 1,
            self.user.pk,
        )

    def record_assignment(self, stage: str, job_frames: int) -> None:
        if stage == "annotation":
            self.ann_load += 1
            self.ann_frames += job_frames
        else:
            self.qc1_load += 1
            self.qc1_frames += job_frames


def compute_member_caps(project: Project, member_capacity: int | None) -> tuple[int, int]:
    """Tính cặp giới hạn WIP hiệu lực (ann_cap, qc1_cap), bảo đảm qc1_cap < ann_cap khi ann_cap ≥ 2."""
    proj_ann = max(1, int(project.annotator_wip_limit))
    proj_qc1 = project.effective_qc1_wip_limit
    if member_capacity is None:
        return proj_ann, proj_qc1
    mem_cap = max(1, int(member_capacity))
    ann_cap = min(proj_ann, mem_cap)
    qc1_cap = min(proj_qc1, max(1, mem_cap // 2))
    if ann_cap >= 2 and qc1_cap >= ann_cap:
        qc1_cap = ann_cap - 1
    return ann_cap, qc1_cap


def _db06_sort_key(job: Job, now: datetime) -> tuple[int, int, datetime, int]:
    deadline = job.deadline
    if deadline is not None and deadline < now:
        bucket = 0
    elif deadline is not None and deadline <= now + timedelta(hours=24):
        bucket = 1
    elif job.status == JobStatus.REWORK or job.rework_round > 0:
        bucket = 2
    else:
        bucket = 3
    return (bucket, 0 if deadline is not None else 1, deadline or _MAX_DT, job.pk)


def _job_frame_weight(job: Job) -> int:
    return int(job.target_object_count or job.object_count or job.frame_count or 0)


def _eligible_jobs_queryset(
    project: Project,
    *,
    stage: str,
    job_ids: Sequence[int] | None,
    batch_id: int | None,
    dataset_id: int | None,
) -> Any:
    qs = Job.objects.select_related("batch", "dataset", "project", "annotator", "qc1_reviewer").filter(
        project=project,
        is_locked=False,
        batch__status=DataStatus.ACTIVE,
        dataset__status=DataStatus.ACTIVE,
    )
    if project.escalation_policy == EscalationPolicy.BLOCK:
        qs = qs.filter(is_escalated=False)
    if stage == "annotation":
        qs = qs.filter(status=JobStatus.PENDING_ANNOTATION, annotator__isnull=True)
    else:
        qs = qs.filter(status=JobStatus.PENDING_QC1, qc1_reviewer__isnull=True)
    if job_ids is not None:
        qs = qs.filter(pk__in=list(job_ids))
    if batch_id is not None:
        qs = qs.filter(batch_id=batch_id)
    if dataset_id is not None:
        qs = qs.filter(dataset_id=dataset_id)
    return qs


def _resolve_candidate_ids(
    project: Project,
    *,
    target_role: str,
    candidate_user_ids: Sequence[int] | None,
) -> list[int]:
    role_uids = set(
        RoleAssignment.objects.filter(
            project=project,
            role=target_role,
            user__is_active=True,
            user__is_staff=False,
        ).values_list("user_id", flat=True)
    )
    if candidate_user_ids is None:
        return sorted(role_uids)
    requested = sorted({uid for uid in candidate_user_ids if isinstance(uid, int) and not isinstance(uid, bool)})
    invalid = [uid for uid in requested if uid not in role_uids]
    if invalid:
        role_label = Role(target_role).label
        raise ValidationError(
            {"candidate_user_ids": f"Danh sách ứng viên chứa tài khoản không có vai trò {role_label} hợp lệ."}
        )
    return requested


def _load_candidate_states(
    project: Project,
    *,
    target_role: str,
    candidate_ids: list[int],
    lock_users: bool,
) -> dict[int, _CandidateState]:
    if not candidate_ids:
        return {}
    user_qs = User.objects.filter(pk__in=candidate_ids, is_active=True, is_staff=False).order_by("id")
    if lock_users:
        user_qs = user_qs.select_for_update()
    users = {u.pk: u for u in user_qs}
    if not users:
        return {}

    valid_ids = sorted(
        RoleAssignment.objects.filter(project=project, role=target_role, user_id__in=users)
        .values_list("user_id", flat=True)
        .distinct()
    )
    if not valid_ids:
        return {}

    memberships = {
        uid: (tid, cap)
        for uid, tid, cap in TeamMember.objects.filter(team__project=project, user_id__in=valid_ids).values_list(
            "user_id", "team_id", "capacity"
        )
    }
    linked_ids = set(CvatAccount.objects.filter(user_id__in=valid_ids).values_list("user_id", flat=True))

    weight_expr = Case(
        When(target_object_count__gt=0, then=F("target_object_count")),
        When(object_count__gt=0, then=F("object_count")),
        default=F("frame_count"),
        output_field=IntegerField(),
    )
    ann_agg = {
        r["annotator_id"]: (int(r["jobs"] or 0), int(r["frames"] or 0))
        for r in Job.objects.filter(
            project=project,
            annotator_id__in=valid_ids,
            status__in=ACTIVE_ANNOTATOR_STATUSES,
        )
        .values("annotator_id")
        .annotate(jobs=Count("id"), frames=Coalesce(Sum(weight_expr), 0))
    }
    qc1_agg = {
        r["qc1_reviewer_id"]: (int(r["jobs"] or 0), int(r["frames"] or 0))
        for r in Job.objects.filter(
            project=project,
            qc1_reviewer_id__in=valid_ids,
            status__in=ACTIVE_QC1_STATUSES,
        )
        .values("qc1_reviewer_id")
        .annotate(jobs=Count("id"), frames=Coalesce(Sum(weight_expr), 0))
    }

    states: dict[int, _CandidateState] = {}
    for uid in valid_ids:
        team_id, member_cap = memberships.get(uid, (None, None))
        ann_cap, qc1_cap = compute_member_caps(project, member_cap)
        ann_load, ann_frames = ann_agg.get(uid, (0, 0))
        qc1_load, qc1_frames = qc1_agg.get(uid, (0, 0))
        states[uid] = _CandidateState(
            user=users[uid],
            team_id=team_id,
            ann_cap=ann_cap,
            qc1_cap=qc1_cap,
            ann_load=ann_load,
            qc1_load=qc1_load,
            ann_frames=ann_frames,
            qc1_frames=qc1_frames,
            cvat_linked=uid in linked_ids,
        )
    return states


def _filter_eligible_candidates(
    job: Job,
    *,
    stage: str,
    states_by_team: dict[int | None, list[_CandidateState]],
    history: tuple[set[int], set[int], set[int]],
    respect_wip_limit: bool,
    require_cvat_linked: bool = False,
) -> tuple[list[_CandidateState], str]:
    ann_ids, qc1_ids, qc2_ids = history
    blocked = (qc1_ids | qc2_ids) if stage == "annotation" else (ann_ids | qc2_ids)
    team_pool = states_by_team.get(job.batch.team_id, [])
    if not team_pool:
        return [], "no_eligible_team_member"

    four_eyes_pool = [st for st in team_pool if st.user.pk not in blocked]
    if not four_eyes_pool:
        return [], "four_eyes_conflict"

    if require_cvat_linked and job.cvat_job_id is not None:
        linked_pool = [st for st in four_eyes_pool if st.cvat_linked]
        if not linked_pool:
            return [], "unlinked_cvat"
    else:
        linked_pool = four_eyes_pool

    if not respect_wip_limit:
        return linked_pool, ""

    headroom_pool = [st for st in linked_pool if st.load_for(stage) < st.cap_for(stage)]
    if not headroom_pool:
        return [], "all_candidates_at_wip_limit"
    return headroom_pool, ""


def _persist_assignments_bulk(
    *,
    project: Project,
    pending_writes: list[tuple[Job, _CandidateState]],
    stage: str,
    actor: Any,
    note: str,
) -> list[int]:
    if not pending_writes:
        return []
    action_value = "job.assign"
    if action_value not in VALID_ACTIVITY_ACTIONS:
        raise ValueError(f"Unregistered ActivityLog action: {action_value!r}")

    field = "annotator" if stage == "annotation" else "qc1_reviewer"
    role_label = "Annotator" if stage == "annotation" else "QC1"
    log_note = note or "Phân bổ thông minh"
    clean_reason = log_note.strip()
    resolved_actor = actor if actor and actor.is_authenticated else None
    now = timezone.now()

    changed_jobs: list[Job] = []
    changed_ids: list[int] = []
    activity_logs: list[ActivityLog] = []
    notifications: list[UserNotification] = []

    with timezone.override(app_timezone()):
        for job, chosen in pending_writes:
            setattr(job, field, chosen.user)
            job.updated_at = now
            changed_jobs.append(job)
            changed_ids.append(job.pk)
            activity_logs.append(
                ActivityLog(
                    project=project,
                    actor=resolved_actor,
                    action=action_value,
                    target_type=job.__class__.__name__.lower(),
                    target_id=job.pk,
                    target_label=str(job)[:255],
                    job=job,
                    before={field: None},
                    after={field: chosen.user.pk, "event": "job.auto_assign", "stage": stage},
                    note=log_note,
                )
            )
            recipient = chosen.user
            if not recipient or not getattr(recipient, "is_active", True) or (actor and recipient.pk == actor.pk):
                continue
            action_url = (
                f"/projects/{project.id}/annotator/jobs/{job.id}"
                if stage == "annotation"
                else f"/projects/{project.id}/qc1/work"
            )
            parts = [f"Task {job.batch.name}."]
            if job.deadline:
                parts.append(f"Hạn {format_local_datetime(job.deadline)}.")
            if clean_reason:
                parts.append(f"Lý do: {clean_reason}")
            notifications.append(
                UserNotification(
                    recipient=recipient,
                    project=project,
                    batch=None,
                    job=job,
                    category=UserNotification.Category.ASSIGNED,
                    title=f"Bạn được giao {job.name} ({role_label})"[:200],
                    body=" ".join(parts),
                    action_url=action_url,
                )
            )

    Job.objects.bulk_update(changed_jobs, [field, "updated_at"], batch_size=500)
    ActivityLog.objects.bulk_create(activity_logs, batch_size=500)
    if notifications:
        UserNotification.objects.bulk_create(notifications, batch_size=500)
    if stage != "annotation":
        UserNotification.objects.filter(
            project=project,
            job_id__in=changed_ids,
            category=UserNotification.Category.REVIEW_NEEDED,
            action_url=f"/projects/{project.id}/jobs",
            is_pinned_pending=True,
        ).update(is_pinned_pending=False)
    return changed_ids


def _run_assignment_loop(
    project: Project,
    *,
    jobs: list[Job],
    stage: str,
    states: dict[int, _CandidateState],
    respect_wip_limit: bool,
    require_cvat_linked: bool,
    dry_run: bool,
    actor: Any,
    note: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[int]]:
    history_by_job = get_stage_history_bulk(jobs)
    all_candidates = list(states.values())
    states_by_team: dict[int | None, list[_CandidateState]] = {None: all_candidates}
    for st in all_candidates:
        if st.team_id is not None:
            states_by_team.setdefault(st.team_id, []).append(st)

    assignments: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    pending_writes: list[tuple[Job, _CandidateState]] = []

    for job in jobs:
        eligible, skip_reason = _filter_eligible_candidates(
            job,
            stage=stage,
            states_by_team=states_by_team,
            history=history_by_job[job.pk],
            respect_wip_limit=respect_wip_limit,
            require_cvat_linked=require_cvat_linked,
        )
        if not eligible:
            skipped.append({"job_id": job.pk, "job_name": job.name, "reason": skip_reason})
            continue
        chosen = min(eligible, key=lambda st: st.score_for(stage))
        before_load = chosen.load_for(stage)
        cap = chosen.cap_for(stage)
        chosen.record_assignment(stage, _job_frame_weight(job))
        if not dry_run:
            pending_writes.append((job, chosen))
        assignments.append({
            "job_id": job.pk,
            "job_name": job.name,
            "user": UserBriefSerializer(chosen.user).data,
            "before_load": before_load,
            "after_load": before_load + 1,
            "capacity": cap,
            "cvat_linked": chosen.cvat_linked,
        })

    changed_ids = (
        _persist_assignments_bulk(
            project=project,
            pending_writes=pending_writes,
            stage=stage,
            actor=actor,
            note=note,
        )
        if not dry_run and pending_writes
        else []
    )
    return assignments, skipped, changed_ids


def smart_auto_assign(
    project: Project,
    *,
    stage: str,
    actor: Any = None,
    job_ids: Iterable[int] | None = None,
    batch_id: int | None = None,
    dataset_id: int | None = None,
    candidate_user_ids: Sequence[int] | None = None,
    respect_wip_limit: bool = True,
    require_cvat_linked: bool = False,
    dry_run: bool = False,
    note: str = "",
    push_cvat: bool = True,
    already_locked_jobs: list[Job] | None = None,
) -> dict[str, Any]:
    """Phân bổ thông minh các job chưa có người phụ trách theo WIP/capacity, team, 4-eyes và DB06."""
    if stage not in ("annotation", "qc1"):
        raise ValidationError({"stage": "Giai đoạn phân bổ phải là 'annotation' hoặc 'qc1'."})

    target_role = Role.ANNOTATOR if stage == "annotation" else Role.QC1
    explicit_ids = list(job_ids) if job_ids is not None else None
    candidate_ids = _resolve_candidate_ids(
        project,
        target_role=target_role,
        candidate_user_ids=candidate_user_ids,
    )

    def _execute() -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[int]]:
        if already_locked_jobs is not None:
            locked_jobs = list(already_locked_jobs)
        else:
            qs = _eligible_jobs_queryset(
                project,
                stage=stage,
                job_ids=explicit_ids,
                batch_id=batch_id,
                dataset_id=dataset_id,
            ).order_by("id")
            if not dry_run:
                qs = qs.select_for_update(of=("self",))
            locked_jobs = list(qs)

        now = timezone.now()
        ordered_jobs = sorted(locked_jobs, key=lambda j: _db06_sort_key(j, now))
        if not ordered_jobs:
            return [], [], []

        states = _load_candidate_states(
            project,
            target_role=target_role,
            candidate_ids=candidate_ids,
            lock_users=not dry_run,
        )
        assignments, skipped, changed_ids = _run_assignment_loop(
            project,
            jobs=ordered_jobs,
            stage=stage,
            states=states,
            respect_wip_limit=respect_wip_limit,
            require_cvat_linked=require_cvat_linked,
            dry_run=dry_run,
            actor=actor,
            note=note,
        )
        if not dry_run and push_cvat and changed_ids:
            schedule_assignee_push(changed_ids)
        return assignments, skipped, changed_ids

    if dry_run or already_locked_jobs is not None:
        assignments, skipped, _ = _execute()
    else:
        with transaction.atomic():
            assignments, skipped, _ = _execute()

    return {
        "dry_run": dry_run,
        "stage": stage,
        "annotator_wip_limit": project.annotator_wip_limit,
        "effective_qc1_wip_limit": project.effective_qc1_wip_limit,
        "assigned_count": len(assignments),
        "skipped_count": len(skipped),
        "assignments": assignments,
        "skipped": skipped,
    }
