"""API cho Dashboard PM, Chất lượng (Tổng quan · Theo người) và ngăn chi tiết nhân sự."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from django.db.models import Count, Prefetch, Q
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.datetime_utils import format_rfc3339_utc, parse_int_param
from accounts.models import Role, RoleAssignment
from accounts.permissions import Cap, ProjectScopedViewMixin
from jobs.models import OPEN_STATUSES, Job, JobStatus
from jobs.serializers import JobSerializer
from jobs.submissions import credited_daily_for_project, credited_objects
from projects.models import Batch, DataStatus, Project
from projects.services import member_row
from quality.models import Audit, AuditSample

from .. import kpi, production, quality_metrics

DONE_STATUSES = [JobStatus.APPROVED, JobStatus.DELIVERED]


def _days(request: Any, default: int = 7) -> int:
    raw = request.query_params.get("days")
    if not raw:
        return default
    try:
        days = int(raw)
    except ValueError:
        days = default
    return min(max(days, 1), 90)


def _filters(request: Any) -> dict[str, Any]:
    p = request.query_params
    return {
        "dataset": p.get("project") or None,
        "batch": p.get("task") or None,
        "team": p.get("team") or None,
    }


def _team_kpi(project: Project) -> int:
    annotators = (
        RoleAssignment.objects.filter(project=project, role=Role.ANNOTATOR, user__is_active=True)
        .values("user")
        .distinct()
        .count()
    )
    return annotators * int(project.kpi_annotation_target or 0)


def _job_queryset_for_cards(qs: Any) -> Any:
    return qs.select_related("batch", "dataset", "annotator", "qc1_reviewer", "project").prefetch_related(
        Prefetch(
            "audit_samples",
            queryset=AuditSample.objects.filter(
                audit__status=Audit.Status.IN_PROGRESS,
                result=AuditSample.Result.PENDING,
            )
            .select_related("auditor")
            .order_by("-id"),
            to_attr="open_samples",
        )
    )


@extend_schema(responses={200: OpenApiTypes.OBJECT})
class DashboardView(ProjectScopedViewMixin, APIView):
    """GET /api/projects/{id}/dashboard/ — 3 ô số liệu, 'Task cần xử lý', 'Job chờ QC2'."""

    required_capabilities = {"*": Cap.VIEW_DASHBOARD}

    def get(self, request: Any, project_id: Any) -> Response:
        project = self.project
        now = timezone.now()
        today = production.start_of_today()
        yesterday = today - timedelta(days=1)

        jobs = Job.objects.filter(project=project)
        done = jobs.filter(status__in=DONE_STATUSES)
        overdue = jobs.filter(deadline__lt=now, status__in=OPEN_STATUSES)
        elapsed_today = max(now - today, timedelta(0))
        yesterday_pace_end = min(yesterday + elapsed_today, today)
        out_today = credited_objects(project, today, now + timedelta(seconds=1))
        out_yesterday = credited_objects(project, yesterday, yesterday_pace_end)

        tasks: list[dict[str, Any]] = []
        for batch in (
            Batch.objects.filter(project=project)
            .exclude(status=DataStatus.DELIVERED)
            .annotate(
                total=Count("jobs"),
                done=Count("jobs", filter=Q(jobs__status__in=DONE_STATUSES)),
                late=Count("jobs", filter=Q(jobs__deadline__lt=now, jobs__status__in=OPEN_STATUSES)),
            )
            .order_by("deadline", "name")
        ):
            total_jobs = int(getattr(batch, "total", 0) or 0)
            done_jobs = int(getattr(batch, "done", 0) or 0)
            late_jobs = int(getattr(batch, "late", 0) or 0)
            if batch.status == DataStatus.LOCKED:
                state = "paused"
            elif total_jobs and done_jobs == total_jobs:
                state = "done"
            elif late_jobs or (batch.deadline and batch.deadline < now):
                state = "overdue"
            else:
                state = "in_progress"
            tasks.append({
                "id": batch.id,
                "name": batch.name,
                "done": done_jobs,
                "total": total_jobs,
                "deadline": format_rfc3339_utc(batch.deadline),
                "state": state,
            })

        assigned_job_ids = AuditSample.objects.filter(
            audit__project=project,
            result=AuditSample.Result.PENDING,
            auditor__isnull=False,
        ).values("job_id")
        queue = (
            _job_queryset_for_cards(jobs.filter(status=JobStatus.PENDING_QC2).exclude(pk__in=assigned_job_ids))
            .order_by("status_changed_at", "id")
        )
        overdue_cards = _job_queryset_for_cards(overdue).order_by("deadline", "id")[:50]
        jobs_done_count = done.count()
        jobs_total_count = jobs.count()
        week_since = now - timedelta(days=7)
        return Response({
            "jobs_done": jobs_done_count,
            "jobs_total": jobs_total_count,
            "done_today": done.filter(status_changed_at__gte=today).count(),
            "overdue": overdue.count(),
            "overdue_today": overdue.filter(deadline__gte=today).count(),
            "output_today": out_today,
            "output_change": quality_metrics.pct(out_today - out_yesterday, out_yesterday) if out_yesterday else None,
            "team_kpi": _team_kpi(project),
            "kpi_person": project.kpi_annotation_target,
            "tasks": tasks,
            "qc2_queue": JobSerializer(queue[:5], many=True, context={"request": request, "project": project}).data,
            "qc2_queue_count": queue.count(),
            "overdue_jobs": JobSerializer(
                overdue_cards,
                many=True,
                context={"request": request, "project": project},
            ).data,
            "alerts": kpi.project_operational_alerts(
                project, now, total_jobs=jobs_total_count, done_jobs=jobs_done_count
            ),
            "quality_strip": kpi.build_quality_strip(
                project, jobs, now=now, since=week_since, until=now, include_ops_kpis=True
            ),
        })


@extend_schema(responses={200: OpenApiTypes.OBJECT})
class DashboardAnalysisView(ProjectScopedViewMixin, APIView):
    """GET /api/projects/{id}/dashboard/analysis/?metric=output|errors|quality&days=3|7|30."""

    required_capabilities = {"*": Cap.VIEW_DASHBOARD}

    def get(self, request: Any, project_id: Any) -> Response:
        project = self.project
        days = _days(request)
        metric = request.query_params.get("metric", "output")
        start = quality_metrics.period_start(days)
        jobs = Job.objects.filter(project=project)

        if metric == "errors":
            rows = quality_metrics.error_counts(project, jobs, start)
            total = sum(r["total"] for r in rows)
            for row in rows:
                row["percent"] = quality_metrics.pct(row["total"], total)
            insight = None
            if rows:
                top = rows[0]
                insight = (
                    f"{top['category']} chiếm {round(top['percent'] or 0)}% lỗi {days} ngày qua, "
                    f"{round(quality_metrics.pct(top['qc1'], top['total']) or 0)}% do QC1 trả về."
                )
            return Response({"metric": metric, "days": days, "rows": rows[:5], "total": total, "insight": insight})

        if metric == "quality":
            end = start + timedelta(days=days)
            job_ids = list(jobs.values_list("pk", flat=True))
            events = quality_metrics.status_events(project, job_ids, start, end)
            passed, returned = quality_metrics.qc1_decisions(events)
            rows = [
                {"date": r["date"], "value": r["qc1"]}
                for r in quality_metrics.daily_quality(project, jobs, days, job_ids=job_ids, events=events, start=start)
            ]
            kpi = 100 - project.kpi_qc1_return_max
            total_passed = len(passed)
            total_returned = len(returned)
            avg = quality_metrics.pct(total_passed, total_passed + total_returned)
            insight = (
                f"Tỉ lệ đạt trung bình {avg}%, {'cao' if avg >= kpi else 'thấp'} hơn KPI "
                f"{abs(round(avg - kpi, 1))} điểm."
                if avg is not None
                else None
            )
            return Response({"metric": metric, "days": days, "rows": rows, "kpi": kpi, "insight": insight})

        end = start + timedelta(days=days)
        by_day = credited_daily_for_project(project, start, end)
        rows = [
            {
                "date": (day := (start + timedelta(days=i)).date()).isoformat(),
                "value": by_day.get(day, 0),
            }
            for i in range(days)
        ]
        kpi = _team_kpi(project)
        total = sum(r["value"] for r in rows)
        insight = None
        if total:
            best = max(rows, key=lambda r: r["value"])
            insight = (
                f"Sản lượng {days} ngày qua đạt {total:,} object, trung bình {round(total / days):,}/ngày, "
                f"đỉnh {best['value']:,} ({best['date'][8:]}/{best['date'][5:7]})."
            ).replace(",", ".")
        return Response({"metric": "output", "days": days, "rows": rows, "kpi": kpi, "insight": insight})


@extend_schema(responses={200: OpenApiTypes.OBJECT})
class QualityOverviewView(ProjectScopedViewMixin, APIView):
    """GET /api/projects/{id}/quality/overview/?project=&task=&team=&days= — Chất lượng › Tổng quan."""

    required_capabilities = {"*": [Cap.MANAGE_AUDITS, Cap.VIEW_DASHBOARD]}

    def get(self, request: Any, project_id: Any) -> Response:
        project = self.project
        days = _days(request)
        now = timezone.now()
        start = quality_metrics.period_start(days)
        jobs = quality_metrics.filtered_jobs(project, **_filters(request))
        job_ids = list(jobs.values_list("pk", flat=True))
        events = quality_metrics.status_events(project, job_ids, start)
        return Response({
            "days": days,
            "summary": quality_metrics.quality_summary(project, jobs, start, job_ids=job_ids, events=events),
            "daily": quality_metrics.daily_quality(project, jobs, days, job_ids=job_ids, events=events, start=start),
            "severity": quality_metrics.severity_counts(project, jobs, start, job_ids=job_ids),
            "targets": {
                "fpy": project.kpi_fpy_target,
                "qc1_return_max": project.kpi_qc1_return_max,
                "qc2_pass_min": project.kpi_qc2_pass_min,
                "qc1_miss_max": project.kpi_qc1_miss_max,
            },
            "quality_strip": kpi.build_quality_strip(
                project, jobs, now=now, since=start, until=now, job_ids=job_ids
            ),
        })


@extend_schema(responses={200: OpenApiTypes.OBJECT})
class QualityPeopleView(ProjectScopedViewMixin, APIView):
    """GET /api/projects/{id}/quality/people/?project=&task=&team=&days= — Chất lượng › Theo người."""

    required_capabilities = {"*": [Cap.MANAGE_AUDITS, Cap.VIEW_DASHBOARD]}

    def get(self, request: Any, project_id: Any) -> Response:
        days = _days(request)
        start = quality_metrics.period_start(days)
        jobs = quality_metrics.filtered_jobs(self.project, **_filters(request))
        return Response({
            "days": days,
            "rows": quality_metrics.people_quality(self.project, jobs, start, start - timedelta(days=days)),
        })


@extend_schema(responses={200: OpenApiTypes.OBJECT})
class MemberDetailView(ProjectScopedViewMixin, APIView):
    """GET /api/projects/{id}/members/{user_id}/detail/ — ngăn chi tiết nhân sự: KPI, sản lượng 14 ngày, job đang giữ."""

    required_capabilities = {"*": Cap.MANAGE_TEAM}

    def get(self, request: Any, project_id: Any, user_id: Any) -> Response:
        try:
            uid = parse_int_param(user_id, "user_id")
        except ValidationError as exc:
            raise NotFound("Không tìm thấy nhân sự trong dự án.") from exc

        project = self.project
        row = member_row(project, uid)
        if row is None:
            raise NotFound("Không tìm thấy nhân sự trong dự án.")
        key = str(row["kpi"]["key"])
        daily = production.daily_output(project, uid, 14)
        start = quality_metrics.period_start(7)
        jobs = Job.objects.filter(project=project)

        if key == "anno":
            mine = list(jobs.filter(annotator_id=uid).values_list("pk", flat=True))
            events = quality_metrics.status_events(project, mine, start)
            submitted = sum(1 for e in events if e[3] == JobStatus.PENDING_QC1)
            returned_n = sum(1 for e in events if e[3] == JobStatus.REWORK or e[1] in ("qc1.reject", "qc2.reject"))
            stat: dict[str, Any] = {
                "label": "Tỉ lệ trả về",
                "value": quality_metrics.pct(returned_n, submitted),
                "unit": "%",
            }
        elif key == "qc2":
            stat = {
                "label": "Đã trả về",
                "value": AuditSample.objects.filter(
                    audit__project=project,
                    reviewed_by_id=uid,
                    result=AuditSample.Result.REJECT,
                    reviewed_at__gte=start,
                ).count(),
                "unit": "job",
            }
        else:
            qc1_jobs = list(jobs.filter(qc1_reviewer_id=uid).values_list("pk", flat=True))
            events = quality_metrics.status_events(project, qc1_jobs, start)
            returned_qc1 = sum(
                1
                for e in events
                if e[1] == "qc1.reject"
                or (e[1] == "job.status" and e[2] in quality_metrics.QC1_STATES and e[3] == JobStatus.REWORK)
            )
            stat = {"label": "Đã trả về", "value": returned_qc1, "unit": "job"}

        held = _job_queryset_for_cards(
            jobs.filter(
                is_locked=False,
            ).filter(
                Q(
                    annotator_id=uid,
                    status__in=[JobStatus.PENDING_ANNOTATION, JobStatus.ANNOTATING, JobStatus.REWORK],
                )
                | Q(qc1_reviewer_id=uid, status__in=list(quality_metrics.QC1_STATES))
                | Q(
                    status=JobStatus.PENDING_QC2,
                    pk__in=AuditSample.objects.filter(
                        audit__project=project,
                        auditor_id=uid,
                        result=AuditSample.Result.PENDING,
                    ).values("job_id"),
                )
            )
        ).order_by("deadline", "id")

        return Response({
            **row,
            "daily": [{"date": d["date"], "value": d[key]} for d in daily],
            "stat": stat,
            "held_jobs": JobSerializer(held, many=True, context={"request": request, "project": project}).data,
        })
