"""Không gian làm việc Annotator theo hợp đồng uxui_anno.pdf (/projects/{id}/my/*).

Mọi dữ liệu lỗi / issue tái sử dụng bảng chuẩn `quality.JobIssue` và `quality.ReviewError` (có bảo vệ chống sửa
trộm comment CVAT OPA), không tạo bảng issue thứ hai.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta
from typing import Any

from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.datetime_utils import app_timezone, parse_int_param
from accounts.permissions import Cap, ProjectScopedViewMixin
from accounts.validation import validated_dict
from analytics.production import daily_output, kpi_line, kpi_targets, output_between, start_of_today
from quality.models import JobIssue

from ..history import last_return_for_job
from ..models import STAGE_STATUSES, Job, JobStatus
from ..serializers import AnnotatorSubmitSerializer, JobDetailSerializer, JobSerializer
from ..services import SubmitBlockedByIssuesError, start_annotation, submit_annotation
from ._common import _base_job_queryset, _parse_pk

ANNO_STATUSES = set(STAGE_STATUSES["annotation"])


def anno_bucket(job: Job) -> str:
    if job.status in ANNO_STATUSES:
        return "fix" if (job.rework_round > 0 or job.total_rework_rounds > 0) else "doing"
    return "submitted"


def _my_jobs_qs(view: ProjectScopedViewMixin) -> Any:
    return _base_job_queryset(view.project).filter(annotator=view.request.user)


class MyJobsView(ProjectScopedViewMixin, APIView):
    """GET /api/projects/{id}/my/jobs/ — Job của tôi kèm số lượng mỗi nhóm (doing / submitted / fix)."""

    required_capabilities = {"*": Cap.ANNOTATE_JOBS}

    @extend_schema(operation_id="jobs_projects_my_jobs_list", responses={200: OpenApiTypes.OBJECT})
    def get(self, request: Any, project_id: Any) -> Response:
        jobs = list(_my_jobs_qs(self).order_by("deadline", "id"))
        data = list(JobSerializer(jobs, many=True, context=self.get_serializer_context()).data)
        for row, job in zip(data, jobs, strict=False):
            row["bucket"] = anno_bucket(job)
        order = {"fix": 0, "doing": 1, "submitted": 2}
        data.sort(key=lambda r: order[r["bucket"]])
        counts = {key: sum(1 for r in data if r["bucket"] == key) for key in ("doing", "submitted", "fix")}
        return Response({"results": data, "counts": {"all": len(data), **counts}})


@extend_schema(responses={200: OpenApiTypes.OBJECT})
class MyJobDetailView(ProjectScopedViewMixin, APIView):
    """GET /api/projects/{id}/my/jobs/{pk}/ — chi tiết job của tôi kèm thông tin trả về gần nhất."""

    required_capabilities = {"*": Cap.ANNOTATE_JOBS}

    def get(self, request: Any, project_id: Any, pk: Any) -> Response:
        job_id = _parse_pk(pk, "Không tìm thấy job của bạn.")
        job = get_object_or_404(_my_jobs_qs(self), pk=job_id)
        data = dict(JobDetailSerializer(job, context=self.get_serializer_context()).data)
        data["bucket"] = anno_bucket(job)
        data["last_return"] = (
            last_return_for_job(job) if (job.rework_round > 0 or job.total_rework_rounds > 0) else None
        )
        return Response(data)


@extend_schema(request=None, responses={200: OpenApiTypes.OBJECT})
class MyJobStartView(ProjectScopedViewMixin, APIView):
    """POST /api/projects/{id}/my/jobs/{pk}/start/ — Anno bấm 'Mở CVAT'."""

    required_capabilities = {"*": Cap.ANNOTATE_JOBS}

    def post(self, request: Any, project_id: Any, pk: Any) -> Response:
        job_id = _parse_pk(pk, "Không tìm thấy job của bạn.")
        job = get_object_or_404(_my_jobs_qs(self), pk=job_id)
        if job.status in {JobStatus.PENDING_ANNOTATION, JobStatus.REWORK} and not job.is_locked:
            job = start_annotation(job_id, project=self.project, actor=request.user, note="Anno mở CVAT")
        return Response({"cvat_state": job.cvat_state or "in progress", "status": job.status})


@extend_schema(request=AnnotatorSubmitSerializer, responses={200: OpenApiTypes.OBJECT})
class MyJobSubmitView(ProjectScopedViewMixin, APIView):
    """POST /api/projects/{id}/my/jobs/{pk}/submit/ — nộp / nộp lại job sang QC1 (tôn trọng Submit Gate)."""

    required_capabilities = {"*": Cap.ANNOTATE_JOBS}

    def post(self, request: Any, project_id: Any, pk: Any) -> Response:
        job_id = _parse_pk(pk, "Không tìm thấy job của bạn.")
        job = get_object_or_404(_my_jobs_qs(self), pk=job_id)
        if job.status not in ANNO_STATUSES:
            raise ValidationError("Job đã được nộp.")
        submit_data = validated_dict(AnnotatorSubmitSerializer(data=request.data))
        if job.status in {JobStatus.PENDING_ANNOTATION, JobStatus.REWORK}:
            start_annotation(job_id, project=self.project, actor=request.user, note="Tự bắt đầu trước khi nộp")
        try:
            updated = submit_annotation(
                job_id,
                project=self.project,
                actor=request.user,
                note=submit_data["note"] or "Anno nộp trên VanoHub",
                object_count=submit_data.get("object_count"),
            )
        except SubmitBlockedByIssuesError as exc:
            return Response(
                {"detail": exc.message_text, "blocking_issue_ids": exc.blocking_issue_ids},
                status=status.HTTP_400_BAD_REQUEST,
            )
        fresh = get_object_or_404(_my_jobs_qs(self), pk=updated.pk)
        data = dict(JobDetailSerializer(fresh, context=self.get_serializer_context()).data)
        data["bucket"] = anno_bucket(fresh)
        data["last_return"] = None
        data["issue_sync_warning"] = bool(getattr(updated, "_issue_sync_warning", False))
        data["object_count_sync_warning"] = bool(getattr(updated, "_object_count_sync_warning", False))
        return Response(data)


def _week_label(day: Any) -> str:
    return f"T{day.isocalendar()[1]}"


@extend_schema(responses={200: OpenApiTypes.OBJECT})
class MyDashboardView(ProjectScopedViewMixin, APIView):
    """GET /api/projects/{id}/my/dashboard/ — Dashboard cá nhân Annotator."""

    required_capabilities = {"*": Cap.ANNOTATE_JOBS}

    def get(self, request: Any, project_id: Any) -> Response:
        project = self.project
        user = request.user
        targets = kpi_targets(project)
        today_output = output_between(project, start_of_today()).get(user.id, {})
        raw_days = request.query_params.get("days")
        days = max(7, min(parse_int_param(raw_days, "days", min_value=1) if raw_days else 14, 31))
        mine = Job.objects.filter(project=project, annotator=user)
        kind = (project.data_type or "").lower()
        unit = "cuboid" if ("cuboid" in kind or "3d" in kind or "lidar" in kind) else "object"

        return Response(
            {
                "unit": unit,
                "kpi_today": kpi_line("anno", today_output, targets),
                "daily": [{"date": row["date"], "value": row["anno"]} for row in daily_output(project, user.id, days)],
                "target": targets["anno"],
                "errors": _anno_errors(project, user),
                "fpy": _anno_fpy(project, mine),
                "on_time": _anno_on_time(mine),
                "held": _anno_held(mine),
            }
        )


def _anno_errors(project: Any, user: Any, days: int = 30) -> dict[str, Any]:
    since = start_of_today() - timedelta(days=days - 1)
    issues = list(
        JobIssue.objects.filter(
            project=project,
            job__annotator=user,
            authority_status=JobIssue.AuthorityStatus.VALID,
            source_missing=False,
            author_stage=JobIssue.AuthorStage.QC1,
            created_at__gte=since,
        )
        .exclude(status=JobIssue.Status.NOT_AN_ISSUE)
        .exclude(author=user)
        .select_related("job")
        .order_by("-created_at")
    )
    open_count = sum(1 for i in issues if i.status != JobIssue.Status.RESOLVED)
    return {
        "days": days,
        "total": len(issues),
        "open": open_count,
        "resolved": len(issues) - open_count,
        "recent": [
            {
                "id": i.cvat_issue_id,
                "job_id": i.job_id,
                "code": f"J-{i.job.cvat_job_id or i.job_id}",
                "frame": i.frame_number,
                "message": i.message,
                "resolved": i.status == JobIssue.Status.RESOLVED,
                "created_at": i.created_at,
            }
            for i in issues[:20]
        ],
    }


def _anno_fpy(project: Any, jobs: Any, weeks: int = 6) -> dict[str, Any]:
    from django.db.models import Min

    from analytics.metrics import _annotate_fpy_flags
    from analytics.quality_metrics import _QC1_LOG_DECISION_Q
    from projects.models import ActivityLog

    tz = app_timezone()
    today = timezone.localtime(timezone.now(), tz).date()
    monday = today - timedelta(days=today.weekday())
    first = monday - timedelta(weeks=weeks - 1)
    start = timezone.make_aware(datetime.combine(first, time.min), tz)
    end_exclusive = timezone.make_aware(datetime.combine(monday + timedelta(weeks=1), time.min), tz)
    job_ids = list(jobs.values_list("pk", flat=True))
    if not job_ids:
        empty_rows = [
            {"week": _week_label(first + timedelta(weeks=i)), "passed": 0, "total": 0, "first_pass": 0, "value": None}
            for i in range(weeks)
        ]
        return {
            "weeks": empty_rows,
            "value": None,
            "passed": 0,
            "total": 0,
            "first_pass": 0,
            "week": empty_rows[-1]["week"],
            "delta": None,
        }

    # Mốc kết luận QC1 đầu tiên trên toàn bộ lịch sử để mỗi job chỉ tính vào đúng 1 tuần (tránh đếm lại khi qua vòng 2+).
    first_decision_at: dict[int, datetime] = {
        int(row["job_id"]): row["first_at"]
        for row in ActivityLog.objects.filter(project=project, job_id__in=job_ids)
        .filter(_QC1_LOG_DECISION_Q)
        .values("job_id")
        .annotate(first_at=Min("created_at"))
        if row["job_id"] is not None and row["first_at"] is not None
    }

    annotated_jobs, pass_q, decided_q = _annotate_fpy_flags(jobs)
    decided_ids = set(annotated_jobs.filter(decided_q).values_list("pk", flat=True))
    passed_first_ids = set(annotated_jobs.filter(pass_q).values_list("pk", flat=True))

    missing_log_ids = decided_ids - set(first_decision_at)
    if missing_log_ids:
        for jid, qc1_at, changed_at in jobs.filter(pk__in=missing_log_ids).values_list(
            "pk", "qc1_completed_at", "status_changed_at"
        ):
            ref_at = qc1_at or changed_at
            if ref_at is not None:
                first_decision_at[int(jid)] = ref_at

    week_jobs: dict[int, list[int]] = {i: [] for i in range(weeks)}
    for jid in decided_ids:
        at = first_decision_at.get(jid)
        if at is None or at < start or at >= end_exclusive:
            continue
        day = timezone.localtime(at, tz).date()
        idx = (day - first).days // 7
        if 0 <= idx < weeks:
            week_jobs[idx].append(jid)

    rows: list[dict[str, Any]] = []
    for i in range(weeks):
        week_start = first + timedelta(weeks=i)
        decided_in_week = week_jobs[i]
        total_n = len(decided_in_week)
        ok_n = sum(1 for jid in decided_in_week if jid in passed_first_ids)
        rows.append(
            {
                "week": _week_label(week_start),
                "passed": total_n,
                "total": total_n,
                "first_pass": ok_n,
                "value": round(ok_n * 100 / total_n, 1) if total_n else None,
            }
        )
    current = rows[-1]
    previous = next((r["value"] for r in reversed(rows[:-1]) if r["value"] is not None), None)
    return {
        "weeks": rows,
        "value": current["value"],
        "passed": current["passed"],
        "total": current["total"],
        "first_pass": current["first_pass"],
        "week": current["week"],
        "delta": round(current["value"] - previous, 1) if current["value"] is not None and previous is not None else None,
    }


def _anno_on_time(jobs: Any, weeks: int = 5) -> dict[str, Any]:
    tz = app_timezone()
    today = timezone.localtime(timezone.now(), tz).date()
    monday = today - timedelta(days=today.weekday())
    first = monday - timedelta(weeks=weeks - 1)
    rows = {
        (first + timedelta(weeks=i)): {"week": _week_label(first + timedelta(weeks=i)), "on_time": 0, "late": 0}
        for i in range(weeks)
    }
    for done_at, submitted_at, deadline in jobs.filter(
        Q(annotation_completed_at__isnull=False) | Q(submitted_at__isnull=False)
    ).values_list("annotation_completed_at", "submitted_at", "deadline"):
        ref = done_at or submitted_at
        if ref is None:
            continue
        day = timezone.localtime(ref, tz).date()
        week = day - timedelta(days=day.weekday())
        if week in rows:
            rows[week]["on_time" if (deadline is None or ref <= deadline) else "late"] += 1
    data = list(rows.values())
    on_time = sum(r["on_time"] for r in data)
    total = on_time + sum(r["late"] for r in data)
    best = max(data, key=lambda r: r["on_time"]) if total else None
    return {
        "weeks": data,
        "on_time": on_time,
        "total": total,
        "value": round(on_time * 100 / total, 1) if total else None,
        "best_week": best["week"] if best and best["on_time"] else None,
    }


def _anno_held(jobs: Any) -> dict[str, Any]:
    held = list(jobs.filter(status__in=STAGE_STATUSES["annotation"], is_locked=False).order_by("deadline", "id"))
    rows = [
        {
            "id": j.pk,
            "code": f"J-{j.cvat_job_id or j.pk}",
            "bucket": anno_bucket(j),
            "deadline": j.deadline,
            "is_overdue": j.is_overdue,
            "status": j.status,
        }
        for j in held
    ]
    rows.sort(key=lambda r: r["bucket"] != "fix")
    return {
        "total": len(rows),
        "fix": sum(1 for r in rows if r["bucket"] == "fix"),
        "doing": sum(1 for r in rows if r["bucket"] == "doing"),
        "jobs": rows[:3],
    }
