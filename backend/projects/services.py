"""Dịch vụ dùng chung cấp Organization (danh sách nhân sự kèm KPI/tải công việc, giải phóng job, cảnh báo)."""

from __future__ import annotations

from collections import defaultdict
from datetime import timedelta
from typing import Any

from django.db.models import Count, Q
from django.utils import timezone
from rest_framework.exceptions import NotFound

from accounts.models import RoleAssignment, User, expand_roles
from accounts.serializers import UserBriefSerializer
from analytics import production
from jobs.models import OPEN_STATUSES, Job, JobStatus
from quality.models import Audit, AuditSample
from quality.qc2 import conclusion
from teams.models import TeamMember

from .models import Batch, DataStatus, Delivery, Project, UserNotification

POSITION_LABEL = {"anno": "Annotator", "qc1": "QC1", "qc2": "QC2"}


def member_rows(
    project: Project,
    role: str | None = None,
    user_ids: list[int] | None = None,
    *,
    include_password_flag: bool = True,
) -> list[dict[str, Any]]:
    """Dữ liệu bảng 'Nhân sự tổ chức' (tương thích đồng thời với hợp đồng Member cũ và OrgMember mới)."""
    roles: dict[int, set[str]] = defaultdict(set)
    users: dict[int, User] = {}
    assignments = RoleAssignment.objects.filter(project=project).select_related("user__cvat_account")
    if user_ids is not None:
        assignments = assignments.filter(user_id__in=user_ids)
    for assignment in assignments:
        roles[assignment.user_id].add(assignment.role)
        users[assignment.user_id] = assignment.user

    teams = {
        m.user_id: {"id": m.team_id, "name": m.team.name}
        for m in TeamMember.objects.filter(team__project=project).select_related("team")
    }
    held = production.held_jobs(project)
    today = production.output_between(project, production.start_of_today())
    targets = production.kpi_targets(project)
    now = timezone.now()

    data: list[dict[str, Any]] = []
    for uid, user in sorted(users.items(), key=lambda kv: (kv[1].get_full_name() or kv[1].username).lower()):
        direct = roles[uid]
        user_held = held.get(uid, {"anno": 0, "qc1": 0, "qc2": 0, "total": 0})
        output = today.get(uid, {"anno": 0, "qc1": 0, "qc2": 0})
        position = production.primary_position(direct)
        account = getattr(user, "cvat_account", None)
        data.append(
            {
                "user": UserBriefSerializer(user).data,
                "email": user.email,
                "roles": sorted(expand_roles(direct)),
                "direct_roles": sorted(direct),
                "team": teams.get(uid),
                "status": production.member_status(user, user_held["total"], project, now),
                "last_seen_at": user.last_seen_at,
                "held": user_held,
                "active_jobs": user_held["total"],
                "today": output,
                "kpi": production.kpi_line(position, output, targets),
                "cvat_linked": account is not None,
                "cvat_username": account.cvat_username if account is not None else None,
                "has_initial_password": bool(user.initial_password_encrypted) if include_password_flag else False,
            }
        )
    if role:
        data = [m for m in data if role in m["roles"]]
    return data


def member_row(project: Project, user_id: int, *, include_password_flag: bool = True) -> dict[str, Any]:
    rows = member_rows(project, user_ids=[user_id], include_password_flag=include_password_flag)
    if not rows:
        raise NotFound("Người này không thuộc organization.")
    return rows[0]


def release_member_jobs(project: Project, user: User) -> list[int]:
    """Khoá theo thứ tự chuẩn AuditSample → Job và gỡ user khỏi các job/sample chưa hoàn tất."""
    sample_rows = list(
        AuditSample.objects.select_for_update(of=("self",))
        .filter(audit__project=project, auditor=user, result=AuditSample.Result.PENDING)
        .order_by("id")
        .values_list("id", "job_id")
    )
    job_ids_to_lock = sorted(
        set(
            Job.objects.filter(project=project)
            .exclude(status__in=[JobStatus.APPROVED, JobStatus.DELIVERED])
            .filter(Q(annotator=user) | Q(qc1_reviewer=user))
            .values_list("id", flat=True)
        )
        | {jid for _, jid in sample_rows}
    )
    if job_ids_to_lock:
        list(
            Job.objects.select_for_update(of=("self",))
            .filter(pk__in=job_ids_to_lock, project=project)
            .order_by("id")
            .values_list("id", flat=True)
        )
    anno_jobs = Job.objects.filter(
        project=project,
        annotator=user,
        status__in=[JobStatus.PENDING_ANNOTATION, JobStatus.ANNOTATING, JobStatus.REWORK],
    )
    qc1_jobs = Job.objects.filter(
        project=project,
        qc1_reviewer=user,
        status__in=[JobStatus.PENDING_QC1, JobStatus.QC1_REVIEWING],
    )
    changed = set(anno_jobs.values_list("id", flat=True))
    changed |= set(qc1_jobs.values_list("id", flat=True))
    now = timezone.now()
    anno_jobs.filter(status=JobStatus.ANNOTATING).update(
        status=JobStatus.PENDING_ANNOTATION,
        status_changed_at=now,
        annotator=None,
        assigned_at=None,
    )
    anno_jobs.exclude(status=JobStatus.ANNOTATING).update(annotator=None, assigned_at=None)
    qc1_jobs.filter(status=JobStatus.QC1_REVIEWING).update(
        status=JobStatus.PENDING_QC1,
        status_changed_at=now,
        qc1_reviewer=None,
    )
    qc1_jobs.exclude(status=JobStatus.QC1_REVIEWING).update(qc1_reviewer=None)
    if sample_rows:
        sample_ids = [sid for sid, _ in sample_rows]
        changed |= {jid for _, jid in sample_rows}
        AuditSample.objects.filter(pk__in=sample_ids).update(auditor=None)
    return sorted(changed)


def build_project_alerts(project: Project, *, for_pm: bool = True) -> list[dict[str, Any]]:
    """Tổng hợp danh sách thông báo vận hành theo thời gian thực (tôn trọng notification_prefs)."""
    from analytics.kpi import evaluate_batch_delivery_cl12
    from quality.issues import acceptance_blocking_batch_ids

    from .notifications import batch_deadline_impact_map
    from .serializers import notification_prefs

    prefs = notification_prefs(project)
    enabled = {k for k, v in prefs.items() if v.get("app", True)}
    now = timezone.now()
    soon_cutoff = now + timedelta(hours=24)
    items: list[dict[str, Any]] = []

    jobs = Job.objects.filter(project=project).select_related("batch", "annotator", "qc1_reviewer")
    overdue_jobs = (
        list(jobs.filter(deadline__lt=now, status__in=OPEN_STATUSES).order_by("deadline")[:15])
        if "overdue" in enabled
        else []
    )
    due_soon_jobs = (
        list(
            jobs.filter(deadline__gte=now, deadline__lte=soon_cutoff, status__in=OPEN_STATUSES).order_by("deadline")[
                :10
            ]
        )
        if "due_soon" in enabled
        else []
    )
    impacts = batch_deadline_impact_map(project, [*overdue_jobs, *due_soon_jobs], now)

    for job in overdue_jobs:
        code = f"J-{job.cvat_job_id or job.pk}"
        impact = impacts.get(job.batch_id, "")
        subtitle = f"{job.batch.name} · {job.get_status_display()}"
        if impact:
            subtitle = f"{subtitle} · {impact}"
        items.append(
            {
                "key": f"overdue:{job.pk}",
                "kind": "overdue",
                "title": f"{code} quá hạn",
                "subtitle": subtitle,
                "at": job.deadline or job.updated_at,
                "link": {"type": "job", "id": job.pk, "task": job.batch_id},
            }
        )

    for job in due_soon_jobs:
        code = f"J-{job.cvat_job_id or job.pk}"
        impact = impacts.get(job.batch_id, "")
        subtitle = f"{job.batch.name} · {impact}" if impact else job.batch.name
        items.append(
            {
                "key": f"due_soon:{job.pk}:{job.deadline.date() if job.deadline else ''}",
                "kind": "due_soon",
                "title": f"{code} sắp đến hạn",
                "subtitle": subtitle,
                "at": job.updated_at,
                "link": {"type": "job", "id": job.pk, "task": job.batch_id},
            }
        )

    if "rework" in enabled:
        for job in jobs.filter(rework_round__gte=project.max_rework_rounds, status__in=OPEN_STATUSES).order_by(
            "-updated_at"
        )[:10]:
            code = f"J-{job.cvat_job_id or job.pk}"
            items.append(
                {
                    "key": f"rework:{job.pk}:{job.rework_round}",
                    "kind": "rework",
                    "title": f"{code} trả về vòng {job.rework_round}",
                    "subtitle": job.batch.name,
                    "at": job.status_changed_at or job.updated_at,
                    "link": {"type": "job", "id": job.pk, "task": job.batch_id},
                }
            )

    if not for_pm:
        items.sort(key=lambda item: item["at"], reverse=True)
        return items[:40]

    if "ready" in enabled:
        pending_sample_batch_ids = set(
            AuditSample.objects.filter(
                audit__project=project,
                result=AuditSample.Result.PENDING,
            ).values_list("audit__batch_id", flat=True)
        )
        issue_blocked_batch_ids = acceptance_blocking_batch_ids(project) if project.issue_gate_enabled else set()
        ready_candidates: list[tuple[Batch, int]] = []
        for batch in (
            Batch.objects.filter(project=project, status=DataStatus.ACTIVE, dataset__status=DataStatus.ACTIVE)
            .annotate(
                total=Count("jobs"),
                approved=Count("jobs", filter=Q(jobs__status=JobStatus.APPROVED)),
                locked=Count("jobs", filter=Q(jobs__is_locked=True)),
            )
            .filter(total__gt=0)
        ):
            total_jobs = int(getattr(batch, "total", 0) or 0)
            approved_jobs = int(getattr(batch, "approved", 0) or 0)
            locked_jobs = int(getattr(batch, "locked", 0) or 0)
            if (
                total_jobs == approved_jobs
                and locked_jobs == 0
                and batch.pk not in pending_sample_batch_ids
                and batch.pk not in issue_blocked_batch_ids
            ):
                ready_candidates.append((batch, total_jobs))
        cl12_by_batch = (
            evaluate_batch_delivery_cl12(project, [b.pk for b, _ in ready_candidates]) if ready_candidates else {}
        )
        for batch, total_jobs in ready_candidates:
            if cl12_by_batch.get(batch.pk, {}).get("status") != "fail":
                items.append(
                    {
                        "key": f"ready:{batch.pk}",
                        "kind": "ready",
                        "title": f"{batch.name} sẵn sàng Deliver",
                        "subtitle": f"{total_jobs} job đã duyệt và đạt cổng bàn giao",
                        "at": batch.last_synced_at or batch.created_at,
                        "link": {"type": "deliver", "id": batch.pk},
                    }
                )

    for audit in (
        Audit.objects.filter(
            project=project,
            status=Audit.Status.COMPLETED,
            completed_at__gte=now - timedelta(days=7),
        )
        .select_related("batch")
        .order_by("-completed_at")[:10]
    ):
        verdict = conclusion(audit, project.audit_fail_error_rate)["verdict"]
        failed = verdict == "fail"
        kind = "audit_fail" if failed else "audit"
        if kind in enabled and audit.completed_at:
            items.append(
                {
                    "key": f"{kind}:{audit.pk}",
                    "kind": kind,
                    "title": f"Audit {audit.batch.name} không đạt" if failed else f"Audit {audit.batch.name} hoàn tất",
                    "subtitle": "Vượt ngưỡng tỉ lệ lỗi mẫu" if failed else "Đã đóng audit",
                    "at": audit.completed_at,
                    "link": {"type": "audit", "id": audit.pk},
                }
            )

    rows = member_rows(project, include_password_flag=False)
    if "cvat_unlinked" in enabled:
        unlinked = [r for r in rows if not r["cvat_linked"]]
        if unlinked:
            names = ", ".join(r["user"]["full_name"] for r in unlinked[:3]) + ("…" if len(unlinked) > 3 else "")
            items.append(
                {
                    "key": f"cvat_unlinked:{len(unlinked)}:{now.date()}",
                    "kind": "cvat_unlinked",
                    "title": f"{len(unlinked)} thành viên chưa liên kết CVAT",
                    "subtitle": names,
                    "at": now,
                    "link": {"type": "cvat"},
                }
            )

    if "overload" in enabled:
        for row in rows:
            if row["status"] == "overloaded":
                name = row["user"]["full_name"]
                pos_key = row["kpi"]["key"]
                items.append(
                    {
                        "key": f"overload:{row['user']['id']}:{now.date()}",
                        "kind": "overload",
                        "title": f"{name} đang quá tải",
                        "subtitle": f"{POSITION_LABEL.get(pos_key, pos_key)} · Đang giữ {row['held']['total']} job",
                        "at": now,
                        "link": {"type": "member", "id": row["user"]["id"]},
                    }
                )

    if "new_task" in enabled:
        for batch in Batch.objects.filter(project=project, created_at__gte=now - timedelta(days=3)).annotate(
            assigned=Count("jobs", filter=Q(jobs__annotator__isnull=False))
        ):
            if int(getattr(batch, "assigned", 0) or 0) == 0:
                items.append(
                    {
                        "key": f"new_task:{batch.pk}",
                        "kind": "new_task",
                        "title": f"{batch.name} vừa tạo",
                        "subtitle": "Chờ phân công Job",
                        "at": batch.created_at,
                        "link": {"type": "task", "id": batch.pk},
                    }
                )

    items.sort(key=lambda item: item["at"], reverse=True)
    return items[:40]


def finalize_delivered_batch(
    project: Project,
    batch: Batch,
    *,
    actor: Any,
    now: Any,
    create_missing_delivery: bool = False,
    delivery_note: str = "",
) -> None:
    """Chốt Task sau bàn giao: tạo Delivery nếu thiếu, đóng Audit đang mở, gỡ ghim thông báo chờ duyệt."""
    if create_missing_delivery and not Delivery.objects.filter(batch=batch, reopened_at__isnull=True).exists():
        Delivery.objects.create(
            project=project,
            batch=batch,
            delivered_by=actor,
            note=delivery_note,
        )
    batch.status = DataStatus.DELIVERED
    batch.save(update_fields=["status"])
    batch.audits.filter(status=Audit.Status.IN_PROGRESS).update(
        status=Audit.Status.COMPLETED,
        completed_at=now,
    )
    UserNotification.objects.filter(
        project=project,
        category=UserNotification.Category.REVIEW_NEEDED,
        is_pinned_pending=True,
    ).filter(
        Q(batch=batch)
        | Q(job__batch=batch)
        | Q(
            job__isnull=True,
            batch__isnull=True,
            title__in=[
                f"Task {batch.name} đã được xác nhận chuyển QC2",
                f"Task {batch.name} sẵn sàng xác nhận chuyển QC2",
                f"Batch {batch.name} sẵn sàng xác nhận chuyển QC2",
            ],
        )
    ).update(is_pinned_pending=False)
