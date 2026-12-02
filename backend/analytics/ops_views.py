"""API cho Dashboard, Chất lượng (Tổng quan · Theo người) và chi tiết nhân sự — thiết kế uxui.pdf."""

from datetime import timedelta
from typing import Protocol, cast

from django.db.models import Count, Q
from django.utils import timezone
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import Role, RoleAssignment
from accounts.permissions import Cap, ProjectScopedViewMixin
from cvat_integration.sync import sync_if_stale
from jobs.models import OPEN_STATUSES, Job, JobStatus
from jobs.serializers import JobSerializer
from jobs.submissions import credited_objects
from projects.models import Batch, DataStatus
from projects.queries import _member_row

from . import metrics, production, working_time

DONE = [JobStatus.APPROVED, JobStatus.DELIVERED]


class _BatchJobCounts(Protocol):
    """Alias `.annotate(total=..., done=..., late=...)` trên Batch trong DashboardView."""

    total: int
    done: int
    late: int


def _days(request, default=7):
    try:
        days = int(request.query_params.get("days", default))
    except ValueError:
        days = default
    return min(max(days, 1), 90)


def _filters(request):
    p = request.query_params
    return {"dataset": p.get("project") or None, "batch": p.get("task") or None, "team": p.get("team") or None}


def _team_kpi(project):
    annotators = RoleAssignment.objects.filter(project=project, role=Role.ANNOTATOR).values("user").distinct().count()
    return annotators * project.kpi_annotation_target


def _objects_between(project, start, end):
    return credited_objects(project, start, end)


class DashboardView(ProjectScopedViewMixin, APIView):
    """GET /api/projects/{id}/dashboard/ — 3 ô số liệu, "Task cần xử lý", "Job chờ QC2"."""

    required_capabilities = {"*": Cap.VIEW_DASHBOARD}

    def get(self, request, project_id):
        project = self.project
        sync_if_stale(project, request.user)
        now = timezone.now()
        today = production.start_of_today()
        yesterday = today - timedelta(days=1)
        jobs = Job.objects.filter(project=project)
        done = jobs.filter(status__in=DONE)
        overdue = jobs.filter(deadline__lt=now, status__in=OPEN_STATUSES)
        out_today = _objects_between(project, today, now + timedelta(seconds=1))
        out_yesterday = _objects_between(project, yesterday, today)
        speed_today = working_time.anno_speed(project, today, now + timedelta(seconds=1))
        speed_yesterday = working_time.anno_speed(project, yesterday, today) if speed_today else None

        tasks = []
        for batch in (
            Batch.objects.filter(project=project)
            .exclude(status=DataStatus.DELIVERED)
            .annotate(
                total=Count("jobs"),
                done=Count("jobs", filter=Q(jobs__status__in=DONE)),
                late=Count("jobs", filter=Q(jobs__deadline__lt=now, jobs__status__in=OPEN_STATUSES)),
            )
            .order_by("deadline", "name")
        ):
            counts = cast(_BatchJobCounts, batch)
            if batch.status == DataStatus.LOCKED:
                state = "paused"
            elif counts.total and counts.done == counts.total:
                state = "done"
            elif counts.late or (batch.deadline and batch.deadline < now):
                state = "overdue"
            else:
                state = "in_progress"
            tasks.append(
                {
                    "id": batch.id,
                    "name": batch.name,
                    "done": counts.done,
                    "total": counts.total,
                    "deadline": batch.deadline,
                    "state": state,
                }
            )

        from quality.models import AuditSample

        assigned = AuditSample.objects.filter(result="pending", auditor__isnull=False).values("job_id")
        queue = (
            jobs.filter(status=JobStatus.PENDING_QC2)
            .exclude(pk__in=assigned)
            .select_related("batch", "dataset", "annotator", "qc1_reviewer", "project")
            .order_by("status_changed_at", "id")
        )
        return Response(
            {
                "jobs_done": done.count(),
                "jobs_total": jobs.count(),
                "done_today": done.filter(status_changed_at__gte=today).count(),
                "overdue": overdue.count(),
                "overdue_today": overdue.filter(deadline__gte=today).count(),
                "output_today": out_today,
                "output_change": metrics.pct(out_today - out_yesterday, out_yesterday) if out_yesterday else None,
                # Tốc độ Anno hôm nay (object / giờ làm thực tế, ClickHouse của CVAT); None = chưa cấu hình ClickHouse.
                "speed_today": speed_today,
                "speed_change": (
                    metrics.pct(speed_today["per_hour"] - speed_yesterday["per_hour"], speed_yesterday["per_hour"])
                    if speed_today
                    and speed_yesterday
                    and speed_today["per_hour"] is not None
                    and speed_yesterday["per_hour"]
                    else None
                ),
                "team_kpi": _team_kpi(project),
                "kpi_person": project.kpi_annotation_target,
                "tasks": tasks,
                "qc2_queue": JobSerializer(queue[:5], many=True, context={"project": project}).data,
                "qc2_queue_count": queue.count(),
                "overdue_jobs": JobSerializer(
                    overdue.select_related("batch", "dataset", "annotator", "qc1_reviewer", "project").order_by(
                        "deadline"
                    )[:50],
                    many=True,
                    context={"project": project},
                ).data,
            }
        )


LEADERBOARD_DAYS = (1, 3, 7, 30)


def object_leaderboard(project, days):
    """Xếp hạng nhân sự theo số object làm được trong `days` ngày gần nhất (tính cả hôm nay).

    Object = cách tính sản lượng Anno (phần tăng thêm mỗi lần lưu trên CVAT, xem jobs.submissions).
    Gồm mọi Anno của organization (kể cả chưa làm object nào) + người khác có object trong khoảng.
    Bằng object thì cùng hạng (1, 1, 3…); cùng hạng xếp theo tên.
    """
    from accounts.serializers import UserBriefSerializer
    from teams.models import TeamMember

    start = production.start_of_today() - timedelta(days=days - 1)
    objects = {uid: out["anno"] for uid, out in production.output_between(project, start).items() if out["anno"]}
    assignments = RoleAssignment.objects.filter(project=project).select_related("user")
    users = {a.user_id: a.user for a in assignments if a.role == Role.ANNOTATOR or a.user_id in objects}
    teams = {
        m.user_id: {"id": m.team_id, "name": m.team.name}
        for m in TeamMember.objects.filter(team__project=project, user_id__in=users).select_related("team")
    }
    target = project.kpi_annotation_target * days
    ordered = sorted(users.values(), key=lambda u: (-objects.get(u.pk, 0), (u.get_full_name() or u.username).lower()))
    rows, rank, previous = [], 0, None
    for position, user in enumerate(ordered, start=1):
        value = objects.get(user.pk, 0)
        if value != previous:
            rank, previous = position, value
        rows.append(
            {
                "rank": rank,
                "user": UserBriefSerializer(user).data,
                "team": teams.get(user.pk),
                "objects": value,
                "percent": metrics.pct(value, target),
            }
        )
    return {"days": days, "start": start.date().isoformat(), "target": target, "rows": rows}


class ObjectLeaderboardView(ProjectScopedViewMixin, APIView):
    """GET /api/projects/{id}/dashboard/leaderboard/?days=1|3|7|30 — bảng xếp hạng nhân sự theo số object.

    Dùng ở Dashboard (bảng xếp hạng) và ở Nhân sự tổ chức / Team (sắp xếp theo object).
    """

    required_capabilities = {"*": [Cap.VIEW_DASHBOARD, Cap.MANAGE_TEAM]}

    def get(self, request, project_id):
        days = _days(request, default=1)
        if days not in LEADERBOARD_DAYS:
            days = 1
        sync_if_stale(self.project, request.user)  # Anno vừa lưu trên CVAT → hạng cập nhật ngay
        return Response(object_leaderboard(self.project, days))


class DashboardAnalysisView(ProjectScopedViewMixin, APIView):
    """GET /api/projects/{id}/dashboard/analysis/?metric=output|errors|quality&days=3|7|30 — khối "Phân tích"."""

    required_capabilities = {"*": Cap.VIEW_DASHBOARD}

    def get(self, request, project_id):
        project = self.project
        days = _days(request)
        metric = request.query_params.get("metric", "output")
        start = metrics.period_start(days)
        jobs = Job.objects.filter(project=project)
        if metric == "errors":
            rows = metrics.error_counts(project, jobs, start)
            total = sum(r["total"] for r in rows)
            for row in rows:
                row["percent"] = metrics.pct(row["total"], total)
            insight = None
            if rows:
                top = rows[0]
                insight = (
                    f"{top['category']} chiếm {round(top['percent'] or 0)}% lỗi {days} ngày qua, "
                    f"{round(metrics.pct(top['qc1'], top['total']) or 0)}% do QC1 trả về."
                )
            return Response({"metric": metric, "days": days, "rows": rows[:5], "total": total, "insight": insight})
        if metric == "quality":
            rows = [{"date": r["date"], "value": r["qc1"]} for r in metrics.daily_quality(project, jobs, days)]
            kpi = 100 - project.kpi_qc1_return_max
            values = [r["value"] for r in rows if r["value"] is not None]
            avg = round(sum(values) / len(values), 1) if values else None
            insight = (
                (
                    f"Tỉ lệ đạt trung bình {avg}%, {'cao' if avg >= kpi else 'thấp'} hơn KPI "
                    f"{abs(round(avg - kpi, 1))} điểm."
                )
                if avg is not None
                else None
            )
            return Response({"metric": metric, "days": days, "rows": rows, "kpi": kpi, "insight": insight})
        rows = [
            {
                "date": (start + timedelta(days=i)).date().isoformat(),
                "value": _objects_between(project, start + timedelta(days=i), start + timedelta(days=i + 1)),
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


class QualityOverviewView(ProjectScopedViewMixin, APIView):
    """GET /api/projects/{id}/quality/overview/?project=&task=&team=&days= — Chất lượng › Tổng quan."""

    required_capabilities = {"*": [Cap.MANAGE_AUDITS, Cap.VIEW_DASHBOARD]}

    def get(self, request, project_id):
        project = self.project
        days = _days(request)
        start = metrics.period_start(days)
        jobs = metrics.filtered_jobs(project, **_filters(request))
        summary = metrics.quality_summary(project, jobs, start, include_fpy_breakdowns=True)
        fpy_by_batch = summary.pop("by_batch", [])
        fpy_by_dataset = summary.pop("by_dataset", [])
        return Response(
            {
                "days": days,
                "summary": summary,
                "fpy_by_batch": fpy_by_batch,
                "fpy_by_dataset": fpy_by_dataset,
                "daily": metrics.daily_quality(project, jobs, days),
                "severity": metrics.severity_counts(project, jobs, start),
                "targets": {
                    "fpy": project.kpi_fpy_target,
                    "qc1_return_max": project.kpi_qc1_return_max,
                    "qc2_pass_min": project.kpi_qc2_pass_min,
                    "qc1_miss_max": project.kpi_qc1_miss_max,
                },
            }
        )


class QualityPeopleView(ProjectScopedViewMixin, APIView):
    """GET /api/projects/{id}/quality/people/?... — Chất lượng › Theo người."""

    required_capabilities = {"*": [Cap.MANAGE_AUDITS, Cap.VIEW_DASHBOARD]}

    def get(self, request, project_id):
        days = _days(request)
        start = metrics.period_start(days)
        jobs = metrics.filtered_jobs(self.project, **_filters(request))
        return Response(
            {"days": days, "rows": metrics.people_quality(self.project, jobs, start, start - timedelta(days=days))}
        )


class MemberDetailView(ProjectScopedViewMixin, APIView):
    """GET /api/projects/{id}/members/{user_id}/detail/ — ngăn chi tiết nhân sự: KPI, sản lượng 14 ngày, job đang giữ."""

    required_capabilities = {"*": Cap.MANAGE_TEAM}

    def get(self, request, project_id, user_id):
        project = self.project
        row = _member_row(project, user_id)
        key = row["kpi"]["key"]
        daily = production.daily_output(project, user_id, 14)
        start = metrics.period_start(7)
        jobs = Job.objects.filter(project=project)
        if key == "anno":
            mine = list(jobs.filter(annotator_id=user_id).values_list("pk", flat=True))
            events = metrics.status_events(project, mine, start)
            submitted = sum(1 for e in events if e[1] in metrics.ANNO_STATES and e[2] == JobStatus.PENDING_QC1)
            returned_n = sum(1 for e in events if e[2] == JobStatus.REWORK)
            stat = {"label": "Tỉ lệ trả về", "value": metrics.pct(returned_n, submitted), "unit": "%"}
        elif key == "qc2":
            # QC2: số lượt người đó chấm "Trả về" trong 7 ngày.
            from quality.models import AuditSample as Sample

            stat = {
                "label": "Đã trả về",
                "value": Sample.objects.filter(
                    audit__project=project, reviewed_by_id=user_id, result=Sample.Result.REJECT, reviewed_at__gte=start
                ).count(),
                "unit": "job",
            }
        else:
            stat = {
                "label": "Đã trả về",
                "value": sum(
                    1
                    for e in metrics.status_events(
                        project, list(jobs.filter(qc1_reviewer_id=user_id).values_list("pk", flat=True)), start
                    )
                    if e[1] in metrics.QC1_STATES and e[2] == JobStatus.REWORK
                ),
                "unit": "job",
            }
        from quality.models import AuditSample

        held = (
            jobs.filter(
                Q(
                    annotator_id=user_id,
                    status__in=[JobStatus.PENDING_ANNOTATION, JobStatus.ANNOTATING, JobStatus.REWORK],
                )
                | Q(qc1_reviewer_id=user_id, status__in=list(metrics.QC1_STATES))
                | Q(
                    status=JobStatus.PENDING_QC2,
                    pk__in=AuditSample.objects.filter(auditor_id=user_id, result="pending").values("job_id"),
                )
            )
            .select_related("batch", "dataset", "annotator", "qc1_reviewer", "project")
            .order_by("deadline")
        )
        return Response(
            {
                **row,
                "daily": [{"date": d["date"], "value": d[key]} for d in daily],
                "stat": stat,
                "held_jobs": JobSerializer(held, many=True, context={"project": project}).data,
            }
        )
