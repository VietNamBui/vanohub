"""Số liệu sản lượng và trạng thái hoạt động theo người dùng chung cho Nhân sự, Team, Giao job / Giao QC2."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any

from django.db.models import Count
from django.db.models.functions import TruncDate
from django.utils import timezone

from accounts.datetime_utils import app_timezone
from jobs.models import STAGE_STATUSES, Job, JobStatus
from jobs.submissions import credited_by_user, credited_daily_for_user
from projects.models import ActivityLog, Project
from quality.models import AuditSample

from .metrics import QC1_DECISION_Q

OFFLINE_AFTER = timedelta(hours=24)
PRIMARY_ORDER = ("qc2", "qc1", "anno")
ROLE_KEY = {"annotator": "anno", "qc1": "qc1", "qc2": "qc2"}


def start_of_today() -> datetime:
    now = timezone.localtime(timezone.now(), app_timezone())
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


def held_jobs(project: Project) -> dict[int, dict[str, int]]:
    """{user_id: {"anno": n, "qc1": n, "qc2": n, "total": n}}."""
    held: dict[int, dict[str, int]] = {}

    def add(rows: Any, key: str) -> None:
        for user_id, n in rows:
            if user_id:
                entry = held.setdefault(int(user_id), {"anno": 0, "qc1": 0, "qc2": 0, "total": 0})
                count = int(n or 0)
                entry[key] += count
                entry["total"] += count

    jobs = Job.objects.filter(project=project, is_locked=False)
    add(jobs.filter(status__in=STAGE_STATUSES["annotation"]).values_list("annotator_id").annotate(n=Count("id")), "anno")
    add(
        jobs.filter(status__in=[JobStatus.PENDING_QC1, JobStatus.QC1_REVIEWING])
        .values_list("qc1_reviewer_id")
        .annotate(n=Count("id")),
        "qc1",
    )
    add(
        AuditSample.objects.filter(
            audit__project=project,
            result=AuditSample.Result.PENDING,
            job__status=JobStatus.PENDING_QC2,
        )
        .values_list("auditor_id")
        .annotate(n=Count("id")),
        "qc2",
    )
    return held


def output_between(project: Project, start: datetime, end: datetime | None = None) -> dict[int, dict[str, int]]:
    """{user_id: {"anno": object, "qc1": job, "qc2": job}} trong khoảng [start, end)."""
    end = end or (timezone.now() + timedelta(seconds=1))
    out: dict[int, dict[str, int]] = {}

    def put(user_id: int | None, key: str, value: int | None) -> None:
        if user_id:
            out.setdefault(int(user_id), {"anno": 0, "qc1": 0, "qc2": 0})[key] += int(value or 0)

    for user_id, total in credited_by_user(project, start, end).items():
        put(user_id, "anno", total)

    qc1_log_rows = list(
        ActivityLog.objects.filter(
            project=project,
            actor_id__isnull=False,
            created_at__gte=start,
            created_at__lt=end,
        )
        .filter(QC1_DECISION_Q)
        .values_list("actor_id")
        .annotate(n=Count("id"))
    )
    if qc1_log_rows or ActivityLog.objects.filter(project=project).filter(QC1_DECISION_Q).exists():
        for user_id, n in qc1_log_rows:
            put(user_id, "qc1", n)
    else:
        for user_id, n in (
            Job.objects.filter(project=project, qc1_completed_at__gte=start, qc1_completed_at__lt=end)
            .values_list("qc1_reviewer_id")
            .annotate(n=Count("id"))
        ):
            put(user_id, "qc1", n)

    for user_id, n in (
        AuditSample.objects.filter(audit__project=project, reviewed_at__gte=start, reviewed_at__lt=end)
        .values_list("reviewed_by_id")
        .annotate(n=Count("id"))
    ):
        put(user_id, "qc2", n)
    return out


def daily_output(project: Project, user_id: int, days: int) -> list[dict[str, Any]]:
    """Sản lượng từng ngày của một người trong `days` ngày gần nhất (3 truy vấn nhóm theo ngày)."""
    tz = app_timezone()
    today = start_of_today()
    first_start = today - timedelta(days=days - 1)
    window_end = today + timedelta(days=1)

    anno_by_day = credited_daily_for_user(project, user_id, first_start, window_end)
    qc1_by_day = {
        day: int(n or 0)
        for day, n in (
            ActivityLog.objects.filter(
                project=project,
                actor_id=user_id,
                created_at__gte=first_start,
                created_at__lt=window_end,
            )
            .filter(QC1_DECISION_Q)
            .annotate(day=TruncDate("created_at", tzinfo=tz))
            .values_list("day")
            .annotate(n=Count("id"))
        )
        if day is not None
    }
    if not qc1_by_day and not ActivityLog.objects.filter(project=project).filter(QC1_DECISION_Q).exists():
        qc1_by_day = {
            day: int(n or 0)
            for day, n in (
                Job.objects.filter(
                    project=project,
                    qc1_reviewer_id=user_id,
                    qc1_completed_at__gte=first_start,
                    qc1_completed_at__lt=window_end,
                )
                .annotate(day=TruncDate("qc1_completed_at", tzinfo=tz))
                .values_list("day")
                .annotate(n=Count("id"))
            )
            if day is not None
        }
    qc2_by_day = {
        day: int(n or 0)
        for day, n in (
            AuditSample.objects.filter(
                audit__project=project,
                reviewed_by_id=user_id,
                reviewed_at__gte=first_start,
                reviewed_at__lt=window_end,
            )
            .annotate(day=TruncDate("reviewed_at", tzinfo=tz))
            .values_list("day")
            .annotate(n=Count("id"))
        )
        if day is not None
    }

    result: list[dict[str, Any]] = []
    for offset in range(days - 1, -1, -1):
        day = (today - timedelta(days=offset)).date()
        result.append(
            {
                "date": day.isoformat(),
                "anno": anno_by_day.get(day, 0),
                "qc1": qc1_by_day.get(day, 0),
                "qc2": qc2_by_day.get(day, 0),
            }
        )
    return result


def kpi_targets(project: Project) -> dict[str, int | None]:
    return {
        "anno": int(project.kpi_annotation_target) if project.kpi_annotation_target is not None else None,
        "qc1": int(project.kpi_qc1_target) if project.kpi_qc1_target is not None else None,
        "qc2": int(project.kpi_qc2_target) if project.kpi_qc2_target is not None else None,
    }


def primary_position(direct_roles: set[str] | list[str]) -> str:
    keys = {ROLE_KEY[r] for r in direct_roles if r in ROLE_KEY}
    for key in PRIMARY_ORDER:
        if key in keys:
            return key
    return "anno"


def member_status(user: Any, held_total: int, project: Project, now: datetime | None = None) -> str:
    now = now or timezone.now()
    if user.last_seen_at is None or now - user.last_seen_at > OFFLINE_AFTER:
        return "offline"
    threshold = int(getattr(project, "overload_job_threshold", 5) or 5)
    if held_total >= threshold:
        return "overloaded"
    return "onboard"


def kpi_line(key: str, output: Mapping[str, int], targets: Mapping[str, int | None]) -> dict[str, Any]:
    value = int(output.get(key, 0) or 0)
    raw_target = targets.get(key)
    target = int(raw_target) if raw_target is not None and int(raw_target) > 0 else None
    return {
        "key": key,
        "value": value,
        "target": target,
        "unit": "object" if key == "anno" else "job",
        "percent": round(value * 100 / target) if target is not None else None,
    }
