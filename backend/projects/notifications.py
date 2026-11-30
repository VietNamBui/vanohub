"""Helper tạo thông báo trong app (UserNotification) cho các sự kiện vận hành cốt lõi:
1. Được giao / giao lại / thu hồi việc (assigned)
2. Bị trả sửa (rework)
3. Cần duyệt / hoàn tất audit / sẵn sàng bàn giao (review_needed)
4. Escalated vượt giới hạn rework (escalated)
5. Thay đổi deadline & ảnh hưởng tiến độ (deadline)
"""

from collections import Counter
from datetime import datetime, timedelta
from typing import Any

from django.db.models import Count, Q

from accounts.datetime_utils import format_local_datetime
from accounts.models import Role, RoleAssignment, User
from jobs.models import OPEN_STATUSES, Job, JobStatus, ReworkScope
from teams.models import TeamMember

from .models import DataStatus, UserNotification

BLOCKING_QC2_STATUSES = [
    JobStatus.PENDING_ANNOTATION,
    JobStatus.ANNOTATING,
    JobStatus.REWORK,
    JobStatus.PENDING_QC1,
    JobStatus.QC1_REVIEWING,
]

_REWORK_SCOPE_LABELS: dict[str, str] = {
    ReworkScope.FULL: "Làm lại toàn bộ",
    ReworkScope.PARTIAL: "Sửa một phần",
}


def project_users_with_roles(project: Any, *roles: Any) -> list[User]:
    user_ids = (
        RoleAssignment.objects.filter(project=project, role__in=[str(r) for r in roles])
        .values_list("user_id", flat=True)
        .distinct()
    )
    return list(User.objects.filter(pk__in=user_ids, is_active=True))


def _action_url_for_role(project_id: int, job_id: int, role_label: str) -> str:
    if role_label == "Annotator":
        return f"/projects/{project_id}/annotator/jobs/{job_id}"
    if role_label == "QC1":
        return f"/projects/{project_id}/qc1/work"
    return f"/projects/{project_id}/qc2/work"


def summarize_review_errors(
    job: Any,
    *,
    stage: str | None = None,
    rework_round: int | None = None,
    limit: int = 3,
) -> str:
    """Tóm tắt ngắn các danh mục lỗi chưa bị hủy của job (tối đa `limit` nhóm) để đưa vào thông báo."""
    from quality.models import ReviewError

    qs = ReviewError.objects.filter(job=job, is_voided=False).select_related("category")
    if stage is not None:
        qs = qs.filter(stage=stage)
    if rework_round is not None:
        qs = qs.filter(rework_round=rework_round)
    names = list(qs.values_list("category__name", flat=True)[:200])
    if not names:
        return ""
    counts = Counter(n or "Khác" for n in names)
    top = counts.most_common(limit)
    summary = ", ".join(f"{name} ({cnt})" if cnt > 1 else name for name, cnt in top)
    if len(counts) > limit:
        summary = f"{summary}, …"
    return summary


def notify_assigned(
    project: Any,
    job: Any,
    recipient: Any,
    *,
    role_label: str,
    actor: Any = None,
    reason: str = "",
) -> UserNotification | None:
    if not recipient or not getattr(recipient, "is_active", True) or (actor and recipient.pk == actor.pk):
        return None
    action_url = _action_url_for_role(project.id, job.id, role_label)
    parts = [f"Task {job.batch.name}."]
    if job.deadline:
        parts.append(f"Hạn {format_local_datetime(job.deadline)}.")
    clean_reason = (reason or "").strip()
    if clean_reason:
        parts.append(f"Lý do: {clean_reason}")
    return UserNotification.objects.create(
        recipient=recipient,
        project=project,
        batch=job.batch,
        job=job,
        category=UserNotification.Category.ASSIGNED,
        title=f"Bạn được giao {job.name} ({role_label})"[:200],
        body=" ".join(parts),
        action_url=action_url,
    )


def notify_unassigned(
    project: Any,
    job: Any,
    recipient: Any,
    *,
    role_label: str,
    reason: str = "",
    actor: Any = None,
) -> UserNotification | None:
    """Gỡ ghim thông báo tồn đọng và báo cho người cũ khi job bị thu hồi hoặc giao lại."""
    if not recipient:
        return None
    UserNotification.objects.filter(
        recipient=recipient,
        project=project,
        job=job,
        category__in=[
            UserNotification.Category.ASSIGNED,
            UserNotification.Category.REWORK,
            UserNotification.Category.REVIEW_NEEDED,
        ],
        is_pinned_pending=True,
    ).update(is_pinned_pending=False)
    if not getattr(recipient, "is_active", True) or (actor and recipient.pk == actor.pk):
        return None
    clean_reason = (reason or "").strip()
    parts = [f"Task {job.batch.name}."]
    if clean_reason:
        parts.append(f"Lý do: {clean_reason}")
    else:
        parts.append("Công việc đã được thu hồi hoặc giao lại cho người khác.")
    return UserNotification.objects.create(
        recipient=recipient,
        project=project,
        batch=job.batch,
        job=job,
        category=UserNotification.Category.ASSIGNED,
        title=f"Thu hồi {job.name} ({role_label})"[:200],
        body=" ".join(parts),
        action_url=_action_url_for_role(project.id, job.id, role_label),
    )


def notify_qc2_audit_assigned(
    project: Any,
    audit: Any,
    jobs: list[Any],
    auditor: Any,
    *,
    actor: Any = None,
) -> UserNotification | None:
    """Thông báo 1 mục tổng hợp cho QC2 khi được giao một đợt audit mới (tránh spam theo số job)."""
    if not auditor or not getattr(auditor, "is_active", True) or not jobs:
        return None
    if actor and auditor.pk == actor.pk:
        return None
    codes = [f"J-{j.cvat_job_id or j.pk}" for j in jobs]
    preview = ", ".join(codes[:4]) + (f" (+{len(codes) - 4})" if len(codes) > 4 else "")
    deadlines = [j.deadline for j in jobs if j.deadline is not None]
    nearest_deadline = min(deadlines) if deadlines else audit.batch.deadline
    deadline_txt = f" Hạn {format_local_datetime(nearest_deadline)}." if nearest_deadline else ""
    return UserNotification.objects.create(
        recipient=auditor,
        project=project,
        batch=audit.batch,
        job=jobs[0] if len(jobs) == 1 else None,
        category=UserNotification.Category.ASSIGNED,
        title=f"Bạn được giao audit QC2 · {audit.batch.name} ({len(jobs)} job)"[:200],
        body=f"Danh sách job: {preview} (mẫu {audit.sampling_rate}%).{deadline_txt}",
        action_url=f"/projects/{project.id}/qc2/audits/{audit.id}",
    )


def notify_review_needed(
    project: Any,
    recipients: Any,
    *,
    title: str,
    body: str,
    action_url: str,
    job: Any = None,
    batch: Any = None,
    actor: Any = None,
    dedupe_pinned: bool = False,
) -> list[UserNotification]:
    seen: set[int] = set()
    candidates: list[User] = []
    for recipient in recipients:
        if not recipient or recipient.pk in seen:
            continue
        if actor and recipient.pk == actor.pk:
            continue
        seen.add(recipient.pk)
        candidates.append(recipient)
    if not candidates:
        return []
    if dedupe_pinned:
        existing_filter: dict[str, Any] = {
            "project": project,
            "category": UserNotification.Category.REVIEW_NEEDED,
            "is_pinned_pending": True,
            "action_url": action_url,
            "recipient_id__in": [u.pk for u in candidates],
        }
        if job is not None:
            existing_filter["job"] = job
        elif batch is not None:
            existing_filter["batch"] = batch
            existing_filter["job__isnull"] = True
        existing_ids = set(UserNotification.objects.filter(**existing_filter).values_list("recipient_id", flat=True))
        candidates = [u for u in candidates if u.pk not in existing_ids]
    created: list[UserNotification] = []
    for recipient in candidates:
        created.append(
            UserNotification.objects.create(
                recipient=recipient,
                project=project,
                batch=batch,
                job=job,
                category=UserNotification.Category.REVIEW_NEEDED,
                title=title[:200],
                body=body,
                action_url=action_url,
                is_pinned_pending=True,
            )
        )
    return created


def qc1_review_targets(project: Any, job: Any) -> list[User]:
    """Xác định người nhận thông báo cần kiểm QC1: ưu tiên người được giao, sau đó QC1 cùng team, cuối cùng toàn org."""
    if job.qc1_reviewer_id and getattr(job.qc1_reviewer, "is_active", True):
        return [job.qc1_reviewer]
    if job.batch.team_id:
        team_qc1_ids = list(
            TeamMember.objects.filter(
                team_id=job.batch.team_id,
                user__is_active=True,
                user__role_assignments__project=project,
                user__role_assignments__role=Role.QC1,
            )
            .values_list("user_id", flat=True)
            .distinct()
        )
        if team_qc1_ids:
            return list(User.objects.filter(pk__in=team_qc1_ids, is_active=True))
    return project_users_with_roles(project, Role.QC1)


def notify_qc1_assignment_needed(
    project: Any,
    job: Any,
    *,
    actor: Any = None,
    exclude_ids: set[int] | None = None,
) -> list[UserNotification]:
    """Báo PM khi job đã nộp sang Chờ QC1 nhưng chưa được phân công người kiểm QC1."""
    blocked = exclude_ids or set()
    pms = [pm for pm in project_users_with_roles(project, Role.PROJECT_MANAGER) if pm.pk not in blocked]
    if not pms:
        return []
    submitter = (actor.get_full_name() or actor.username) if actor else "Annotator"
    return notify_review_needed(
        project,
        pms,
        title=f"{job.name} cần phân công QC1",
        body=f"{submitter} vừa nộp bài (vòng {job.rework_round}) trên {job.batch.name} nhưng chưa có người kiểm QC1.",
        action_url=f"/projects/{project.id}/jobs",
        job=job,
        batch=job.batch,
        actor=actor,
        dedupe_pinned=True,
    )


def notify_job_submitted_for_qc1(
    project: Any,
    job: Any,
    *,
    actor: Any = None,
    source_note: str = "",
) -> list[UserNotification]:
    """Thông báo cho QC1 (được giao hoặc pool) và báo PM cần phân công nếu job chưa có người QC1."""
    review_targets = qc1_review_targets(project, job)
    submitter = (actor.get_full_name() or actor.username) if actor else "Annotator"
    suffix = f" ({source_note})" if source_note else ""
    created = notify_review_needed(
        project,
        review_targets,
        title=f"{job.name} chờ kiểm tra QC1",
        body=f"{submitter} vừa nộp bài (vòng {job.rework_round}){suffix}.",
        action_url=f"/projects/{project.id}/qc1/work",
        job=job,
        batch=job.batch,
        actor=actor,
        dedupe_pinned=True,
    )
    if job.qc1_reviewer_id is None:
        created.extend(
            notify_qc1_assignment_needed(
                project,
                job,
                actor=actor,
                exclude_ids={u.pk for u in review_targets},
            )
        )
    return created


def unpin_qc1_assignment_needed(project: Any, job: Any) -> int:
    """Gỡ ghim thông báo 'cần phân công QC1' của PM khi job đã được gán người kiểm QC1."""
    return UserNotification.objects.filter(
        project=project,
        job=job,
        category=UserNotification.Category.REVIEW_NEEDED,
        action_url=f"/projects/{project.id}/jobs",
        is_pinned_pending=True,
    ).update(is_pinned_pending=False)


def notify_rework(
    project: Any,
    job: Any,
    *,
    error_count: int = 0,
    stage_label: str = "QC1",
    reason: str = "",
    error_summary: str = "",
    rework_scope: str = "",
    scope_note: str = "",
    actor: Any = None,
    include_qc1: bool = False,
) -> None:
    deadline_txt = f" Hạn sửa {format_local_datetime(job.deadline)}." if job.deadline else ""
    parts = [f"{stage_label} ghi {error_count} lỗi." if error_count else f"{stage_label} trả sửa."]
    clean_errors = (error_summary or "").strip()
    if clean_errors:
        parts.append(f"Lỗi: {clean_errors}.")
    scope_label = _REWORK_SCOPE_LABELS.get(rework_scope, "")
    if scope_label:
        parts.append(f"Mức độ sửa: {scope_label}.")
    clean_scope_note = (scope_note or "").strip()
    if clean_scope_note:
        parts.append(f"{clean_scope_note}.")
    clean_reason = (reason or "").strip()
    if clean_reason:
        parts.append(f"Lý do: {clean_reason}")
    detail = " ".join(parts)

    if job.annotator and job.annotator.notify_rework and (not actor or job.annotator_id != actor.pk):
        UserNotification.objects.create(
            recipient=job.annotator,
            project=project,
            batch=job.batch,
            job=job,
            category=UserNotification.Category.REWORK,
            title=f"{job.name} bị trả sửa (vòng {job.rework_round})"[:200],
            body=f"{detail}{deadline_txt}",
            action_url=f"/projects/{project.id}/annotator/jobs/{job.id}",
            is_pinned_pending=True,
        )
    if (
        include_qc1
        and job.qc1_reviewer
        and job.qc1_reviewer_id != job.annotator_id
        and (not actor or job.qc1_reviewer_id != actor.pk)
    ):
        UserNotification.objects.create(
            recipient=job.qc1_reviewer,
            project=project,
            batch=job.batch,
            job=job,
            category=UserNotification.Category.REWORK,
            title=f"{job.name} bị {stage_label} trả về Rework"[:200],
            body=detail,
            action_url=f"/projects/{project.id}/qc1/work",
        )


def notify_escalated(project: Any, job: Any, *, actor: Any = None) -> list[UserNotification]:
    """Thông báo cho PM của organization khi job vượt giới hạn số vòng rework."""
    pms = project_users_with_roles(project, Role.PROJECT_MANAGER)
    url = f"/projects/{project.id}/jobs?escalated=1"
    error_summary = summarize_review_errors(job)
    action_txt = (
        "Job đã bị khóa chờ PM xem xét gỡ escalation."
        if project.escalation_policy == "block"
        else "Chế độ cảnh báo (vẫn cho sửa) — PM cần theo dõi và xử lý."
    )
    parts = [f"Task {job.batch.name} (vòng {job.rework_round}/{project.max_rework_rounds})."]
    if error_summary:
        parts.append(f"Lỗi liên quan: {error_summary}.")
    parts.append(action_txt)
    body = " ".join(parts)

    created: list[UserNotification] = []
    for recipient in pms:
        if actor and recipient.pk == actor.pk:
            continue
        created.append(
            UserNotification.objects.create(
                recipient=recipient,
                project=project,
                batch=job.batch,
                job=job,
                category=UserNotification.Category.ESCALATED,
                title=f"Escalated: {job.name} vượt giới hạn rework ({job.rework_round}/{project.max_rework_rounds})"[:200],
                body=body,
                action_url=url,
                is_pinned_pending=True,
            )
        )
    return created


def notify_pm_rework_unassigned(
    project: Any,
    job: Any,
    *,
    previous_username: str = "",
) -> list[UserNotification]:
    """Thông báo các PM đang hoạt động khi job về Rework nhưng annotator trước đó đã ngừng hoạt động."""
    pms = project_users_with_roles(project, Role.PROJECT_MANAGER)
    who = f" ({previous_username})" if previous_username else ""
    created: list[UserNotification] = []
    for recipient in pms:
        created.append(
            UserNotification.objects.create(
                recipient=recipient,
                project=project,
                batch=job.batch,
                job=job,
                category=UserNotification.Category.ASSIGNED,
                title=f"{job.name} cần phân công lại Annotator"[:200],
                body=f"Annotator trước đó{who} không còn hoạt động — job về Rework đã trả về hàng chờ.",
                action_url=f"/projects/{project.id}/jobs",
                is_pinned_pending=True,
            )
        )
    return created


def notify_batch_ready_for_qc2(project: Any, batch: Any, *, actor: Any = None) -> list[UserNotification]:
    """Nếu 100% job trong task đã qua QC1 và có job chờ xác nhận, gửi thông báo cần duyệt cho PM."""
    if batch.qc2_confirmed_at is not None:
        return []
    if batch.status != DataStatus.ACTIVE or batch.dataset.status != DataStatus.ACTIVE:
        return []
    jobs_qs = batch.jobs.all()
    if not jobs_qs.exists():
        return []
    if jobs_qs.filter(is_locked=True).exists():
        return []
    if jobs_qs.filter(status__in=BLOCKING_QC2_STATUSES).exists():
        return []
    passed_count = jobs_qs.filter(status=JobStatus.QC1_PASSED).count()
    if passed_count == 0:
        return []
    if getattr(project, "issue_gate_enabled", False):
        from quality.issues import acceptance_blocking_issues_for_jobs

        if acceptance_blocking_issues_for_jobs(project, list(jobs_qs)):
            return []

    pms = project_users_with_roles(project, Role.PROJECT_MANAGER)
    if not pms:
        return []
    return notify_review_needed(
        project,
        pms,
        title=f"Task {batch.name} sẵn sàng xác nhận chuyển QC2",
        body=f"{passed_count} job đã đạt QC1 (100% task) — cần PM xác nhận chuyển lên QC2.",
        action_url=f"/projects/{project.id}/batches",
        batch=batch,
        actor=actor,
        dedupe_pinned=True,
    )


def notify_batch_audit_completed(
    project: Any,
    batch: Any,
    audit: Any,
    *,
    audit_closed: bool = False,
    actor: Any = None,
) -> list[UserNotification]:
    """Thông báo PM khi QC2 hoàn tất audit batch (đợt audit đóng hoặc toàn bộ job của task đã qua bước QC2)."""
    from quality.models import AuditSample
    from quality.qc2 import conclusion

    summary = conclusion(audit, project.audit_fail_error_rate)
    if summary["judged"] == 0:
        return []
    if not audit_closed:
        if AuditSample.objects.filter(audit__batch=batch, result=AuditSample.Result.PENDING).exists():
            return []
        if batch.jobs.filter(
            status__in=[*BLOCKING_QC2_STATUSES, JobStatus.QC1_PASSED, JobStatus.PENDING_QC2]
        ).exists():
            return []

    pms = project_users_with_roles(project, Role.PROJECT_MANAGER)
    if not pms:
        return []
    failed = summary["verdict"] == "fail"
    verdict_txt = "Không đạt" if failed else "Đạt"
    rate_txt = f" ({summary['error_rate']}%)" if summary["error_rate"] is not None else ""
    return notify_review_needed(
        project,
        pms,
        title=f"QC2 hoàn tất audit {batch.name} · {verdict_txt}",
        body=(
            f"Đã chấm {summary['judged']} mẫu, {summary['rejected']} không đạt{rate_txt} "
            f"(ngưỡng {project.audit_fail_error_rate}%) — đủ dữ liệu để PM xem xét task."
        ),
        action_url=f"/projects/{project.id}/quality/audits/{audit.id}",
        batch=batch,
        actor=actor,
        dedupe_pinned=True,
    )


def notify_batch_ready_for_delivery(project: Any, batch: Any, *, actor: Any = None) -> list[UserNotification]:
    """Thông báo PM phụ trách bàn giao khi task thỏa đầy đủ cổng bàn giao (kể cả CL12 và issue gate)."""
    from analytics.kpi import evaluate_single_batch_cl12
    from quality.issues import acceptance_blocking_issues_for_jobs
    from quality.models import AuditSample

    if batch.status != DataStatus.ACTIVE or batch.dataset.status != DataStatus.ACTIVE:
        return []
    jobs = list(batch.jobs.all())
    if not jobs:
        return []
    if any(j.status != JobStatus.APPROVED or j.is_locked for j in jobs):
        return []
    if AuditSample.objects.filter(audit__batch=batch, result=AuditSample.Result.PENDING).exists():
        return []
    if acceptance_blocking_issues_for_jobs(project, jobs):
        return []
    if evaluate_single_batch_cl12(project, batch.pk)["status"] == "fail":
        return []

    pms = project_users_with_roles(project, Role.PROJECT_MANAGER)
    if not pms:
        return []
    return notify_review_needed(
        project,
        pms,
        title=f"Task {batch.name} sẵn sàng bàn giao",
        body=f"{len(jobs)}/{len(jobs)} job đã duyệt QC2 và đạt cổng chất lượng — sẵn sàng thực hiện bước bàn giao.",
        action_url=f"/projects/{project.id}/delivery",
        batch=batch,
        actor=actor,
        dedupe_pinned=True,
    )


def _format_deadline_value(value: datetime | None) -> str:
    return format_local_datetime(value) if value is not None else "Chưa đặt"


def notify_deadline_changed(
    project: Any,
    *,
    old_deadline: datetime | None,
    new_deadline: datetime | None,
    reason: str = "",
    actor: Any = None,
    job: Any = None,
    batch: Any = None,
    affected_jobs: list[Any] | None = None,
) -> list[UserNotification]:
    """Thông báo người phụ trách hiện tại và PM (trừ actor) khi deadline job hoặc task thay đổi."""
    if old_deadline == new_deadline:
        return []
    from quality.models import AuditSample

    old_txt = _format_deadline_value(old_deadline)
    new_txt = _format_deadline_value(new_deadline)
    clean_reason = (reason or "").strip()
    reason_suffix = f" Lý do: {clean_reason}" if clean_reason else ""

    pms = project_users_with_roles(project, Role.PROJECT_MANAGER)
    created: list[UserNotification] = []

    if job is not None:
        role_by_user: dict[int, tuple[User, str]] = {}
        if job.annotator and job.annotator.is_active:
            role_by_user[job.annotator_id] = (job.annotator, "Annotator")
        if job.qc1_reviewer and job.qc1_reviewer.is_active:
            role_by_user.setdefault(job.qc1_reviewer_id, (job.qc1_reviewer, "QC1"))
        for sample in AuditSample.objects.filter(
            job=job, result=AuditSample.Result.PENDING, auditor__isnull=False
        ).select_related("auditor"):
            if sample.auditor and sample.auditor.is_active and sample.auditor_id is not None:
                role_by_user.setdefault(sample.auditor_id, (sample.auditor, "QC2"))
        for pm in pms:
            role_by_user.setdefault(pm.pk, (pm, "PM"))

        for uid, (recipient, role_label) in role_by_user.items():
            if (actor and uid == actor.pk) or not recipient.notify_deadline:
                continue
            action_url = (
                f"/projects/{project.id}/jobs"
                if role_label == "PM"
                else _action_url_for_role(project.id, job.id, role_label)
            )
            created.append(
                UserNotification.objects.create(
                    recipient=recipient,
                    project=project,
                    batch=job.batch,
                    job=job,
                    category=UserNotification.Category.DEADLINE,
                    title=f"Deadline {job.name} thay đổi"[:200],
                    body=f"Hạn cũ: {old_txt} → Hạn mới: {new_txt}.{reason_suffix}",
                    action_url=action_url,
                    is_pinned_pending=False,
                )
            )
        return created

    if batch is None:
        return []

    jobs_list = list(affected_jobs or [])
    jobs_by_user: dict[int, tuple[User, str, list[Any]]] = {}
    for item in jobs_list:
        if item.annotator and item.annotator.is_active:
            jobs_by_user.setdefault(item.annotator_id, (item.annotator, "Annotator", []))[2].append(item)
        if item.qc1_reviewer and item.qc1_reviewer.is_active:
            entry = jobs_by_user.setdefault(item.qc1_reviewer_id, (item.qc1_reviewer, "QC1", []))
            if item not in entry[2]:
                entry[2].append(item)
    if jobs_list:
        for sample in AuditSample.objects.filter(
            job_id__in=[j.pk for j in jobs_list],
            result=AuditSample.Result.PENDING,
            auditor__isnull=False,
        ).select_related("auditor", "job"):
            if sample.auditor and sample.auditor.is_active and sample.auditor_id is not None:
                entry = jobs_by_user.setdefault(sample.auditor_id, (sample.auditor, "QC2", []))
                if sample.job not in entry[2]:
                    entry[2].append(sample.job)
    for pm in pms:
        jobs_by_user.setdefault(pm.pk, (pm, "PM", jobs_list))

    for uid, (recipient, role_label, user_jobs) in jobs_by_user.items():
        if (actor and uid == actor.pk) or not recipient.notify_deadline:
            continue
        scope_txt = f" ({len(user_jobs)} job bị ảnh hưởng)" if user_jobs else ""
        if role_label == "PM":
            action_url = f"/projects/{project.id}/batches"
        elif role_label == "Annotator":
            action_url = f"/projects/{project.id}/anno/jobs"
        elif role_label == "QC1":
            action_url = f"/projects/{project.id}/qc1/work"
        else:
            action_url = f"/projects/{project.id}/qc2/work"
        created.append(
            UserNotification.objects.create(
                recipient=recipient,
                project=project,
                batch=batch,
                job=user_jobs[0] if len(user_jobs) == 1 else None,
                category=UserNotification.Category.DEADLINE,
                title=f"Deadline task {batch.name} thay đổi"[:200],
                body=f"Hạn cũ: {old_txt} → Hạn mới: {new_txt}{scope_txt}.{reason_suffix}",
                action_url=action_url,
                is_pinned_pending=False,
            )
        )
    return created


def batch_deadline_impact_map(project: Any, jobs: list[Any], now: datetime) -> dict[int, str]:
    """Tính chuỗi mô tả mức độ ảnh hưởng hạn theo từng batch (1 truy vấn gom nhóm, không N+1)."""
    batch_ids = sorted({j.batch_id for j in jobs if getattr(j, "batch_id", None)})
    if not batch_ids:
        return {}
    cutoff = now + timedelta(hours=24)
    stats = {
        row["batch_id"]: (int(row["overdue"] or 0), int(row["due_soon"] or 0))
        for row in Job.objects.filter(
            project=project,
            batch_id__in=batch_ids,
            status__in=OPEN_STATUSES,
            deadline__isnull=False,
            deadline__lte=cutoff,
        )
        .values("batch_id")
        .annotate(
            overdue=Count("id", filter=Q(deadline__lt=now)),
            due_soon=Count("id", filter=Q(deadline__gte=now)),
        )
    }
    batches_by_id = {j.batch_id: j.batch for j in jobs if getattr(j, "batch_id", None)}
    project_deadline = getattr(project, "deadline", None)
    project_at_risk = project_deadline is not None and project_deadline <= cutoff

    impacts: dict[int, str] = {}
    for bid, batch in batches_by_id.items():
        overdue_cnt, soon_cnt = stats.get(bid, (0, 0))
        tags: list[str] = []
        if overdue_cnt > 0:
            tags.append(f"task {batch.name} có {overdue_cnt} job quá hạn")
        elif soon_cnt > 1:
            tags.append(f"task {batch.name} có {soon_cnt} job sắp hạn")
        batch_dl = getattr(batch, "deadline", None)
        if batch_dl is not None and batch_dl < now:
            tags.append("quá hạn task")
        elif batch_dl is not None and batch_dl <= cutoff:
            tags.append("sát hạn task")
        if project_at_risk:
            tags.append("ảnh hưởng hạn dự án")
        if tags:
            impacts[bid] = "Ảnh hưởng: " + ", ".join(tags) + "."
    return impacts


def user_team_ids(project: Any, user: Any) -> list[int]:
    return list(TeamMember.objects.filter(user=user, team__project=project).values_list("team_id", flat=True))
