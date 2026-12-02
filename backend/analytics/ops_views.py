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
from .fpy import aggregate_fpy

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
                # FPY toàn bộ job (CL01, như Chất lượng › Tổng quan): % job đạt ngay lần QC1 đầu, mọi thời gian.
                "fpy": aggregate_fpy(project, jobs)["job_fpy"],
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
LEADERBOARD_ROLES = ("anno", "qc1", "qc2", "team")
LEADERBOARD_UNIT = {"anno": "object", "qc1": "job", "qc2": "lượt", "team": "object"}


def _ranked(items, value_of, name_of):
    """[(hạng, item)] nhiều → ít; bằng nhau thì cùng hạng (1, 1, 3…) và xếp theo tên."""
    ordered = sorted(items, key=lambda it: (-value_of(it), name_of(it).lower()))
    out, rank, previous = [], 0, None
    for position, item in enumerate(ordered, start=1):
        value = value_of(item)
        if value != previous:
            rank, previous = position, value
        out.append((rank, item))
    return out


def _user_name(user):
    return user.get_full_name() or user.username


def _anno_stats(project, start):
    """Theo Anno trong khoảng: object (cách tính KPI), job đã nộp, [đạt QC1 lần đầu, đã có kết luận QC1 đầu]."""
    from jobs.models import AnnotationSubmission

    objects = {uid: out["anno"] for uid, out in production.output_between(project, start).items() if out["anno"]}
    submitted = dict(
        AnnotationSubmission.objects.filter(job__project=project, submitted_at__gte=start)
        .values_list("annotator")
        .annotate(n=Count("id"))
    )
    first = {}
    for uid, result in (
        Job.objects.filter(project=project, first_qc1_decided_at__gte=start, annotator__isnull=False)
        .exclude(first_qc1_result="")
        .values_list("annotator", "first_qc1_result")
    ):
        entry = first.setdefault(uid, [0, 0])
        entry[0] += result == "pass"
        entry[1] += 1
    return objects, submitted, first


def leaderboard(project, days, role="anno"):
    """Bảng xếp hạng trong `days` ngày gần nhất (tính cả hôm nay), theo vai trò (ĐỀ XUẤT, chưa chốt):

    anno — object (2D + 3D, cách tính KPI) / KPI Anno; job đã nộp; % đạt QC1 lần đầu (job có kết luận QC1 đầu
           trong khoảng). Gồm mọi Anno (kể cả 0) + người khác có object trong khoảng.
    qc1  — lượt kiểm (mỗi lần cho Đạt / Trả về) / KPI QC1; số lần trả về; % trả về.
    qc2  — lượt QC2 đã chấm / KPI QC2; số lỗi đã ghi; % đạt.
    team — tổng object của thành viên / (KPI Anno × số Anno của team); job đã nộp; % đạt QC1 lần đầu.
    """
    from accounts.serializers import UserBriefSerializer
    from projects.models import ActivityLog
    from quality.models import AuditSample, ReviewError
    from teams.models import Team, TeamMember

    start = production.start_of_today() - timedelta(days=days - 1)
    assignments = list(RoleAssignment.objects.filter(project=project).select_related("user"))
    members = list(TeamMember.objects.filter(team__project=project).select_related("team"))
    team_of = {m.user_id: {"id": m.team_id, "name": m.team.name} for m in members}
    rows = []

    def person(rank, user, value, target, **extra):
        return {
            "rank": rank,
            "user": UserBriefSerializer(user).data,
            "team": team_of.get(user.pk),
            "value": value,
            "target": target,
            "percent": metrics.pct(value, target),
            **extra,
        }

    if role in ("anno", "team"):
        objects, submitted, first = _anno_stats(project, start)
        target = project.kpi_annotation_target * days
        if role == "anno":
            users = {a.user_id: a.user for a in assignments if a.role == Role.ANNOTATOR or a.user_id in objects}
            for rank, user in _ranked(users.values(), lambda u: objects.get(u.pk, 0), _user_name):
                value = objects.get(user.pk, 0)
                passed, decided = first.get(user.pk, (0, 0))
                rows.append(
                    person(
                        rank,
                        user,
                        value,
                        target,
                        objects=value,
                        submitted=submitted.get(user.pk, 0),
                        first_pass=metrics.pct(passed, decided),
                    )
                )
        else:
            annotators = {a.user_id for a in assignments if a.role == Role.ANNOTATOR}
            by_team = {}
            for m in members:
                by_team.setdefault(m.team_id, []).append(m.user_id)
            teams = list(Team.objects.filter(project=project))

            def team_value(team):
                return sum(objects.get(uid, 0) for uid in by_team.get(team.pk, []))

            for rank, team in _ranked(teams, team_value, lambda t: t.name):
                ids = by_team.get(team.pk, [])
                team_target = target * sum(1 for uid in ids if uid in annotators)
                passed = sum(first.get(uid, (0, 0))[0] for uid in ids)
                decided = sum(first.get(uid, (0, 0))[1] for uid in ids)
                value = team_value(team)
                rows.append(
                    {
                        "rank": rank,
                        "user": None,
                        "team": {"id": team.pk, "name": team.name},
                        "members": len(ids),
                        "value": value,
                        "target": team_target,
                        "percent": metrics.pct(value, team_target),
                        "submitted": sum(submitted.get(uid, 0) for uid in ids),
                        "first_pass": metrics.pct(passed, decided),
                    }
                )
    elif role == "qc1":
        checked, returned = {}, {}
        for uid, status in ActivityLog.objects.filter(
            project=project,
            action="job.status",
            created_at__gte=start,
            before__status__in=[JobStatus.PENDING_QC1, JobStatus.QC1_REVIEWING],
            after__status__in=[JobStatus.PENDING_QC2, JobStatus.REWORK],
        ).values_list("after__by", "after__status"):
            if uid:
                checked[uid] = checked.get(uid, 0) + 1
                returned[uid] = returned.get(uid, 0) + (status == JobStatus.REWORK)
        users = {a.user_id: a.user for a in assignments if a.role == Role.QC1 or a.user_id in checked}
        target = project.kpi_qc1_target * days
        for rank, user in _ranked(users.values(), lambda u: checked.get(u.pk, 0), _user_name):
            value = checked.get(user.pk, 0)
            back = returned.get(user.pk, 0)
            rows.append(person(rank, user, value, target, returned=back, return_rate=metrics.pct(back, value)))
    else:  # qc2
        reviewed, passed = {}, {}
        for uid, result in AuditSample.objects.filter(
            audit__project=project, reviewed_at__gte=start, reviewed_by__isnull=False
        ).values_list("reviewed_by", "result"):
            reviewed[uid] = reviewed.get(uid, 0) + 1
            passed[uid] = passed.get(uid, 0) + (result == AuditSample.Result.PASS)
        errors = dict(
            ReviewError.objects.filter(job__project=project, stage="qc2", created_at__gte=start)
            .values_list("reported_by")
            .annotate(n=Count("id"))
        )
        users = {a.user_id: a.user for a in assignments if a.role == Role.QC2 or a.user_id in reviewed}
        target = project.kpi_qc2_target * days
        for rank, user in _ranked(users.values(), lambda u: reviewed.get(u.pk, 0), _user_name):
            value = reviewed.get(user.pk, 0)
            rows.append(
                person(
                    rank,
                    user,
                    value,
                    target,
                    errors=errors.get(user.pk, 0),
                    pass_rate=metrics.pct(passed.get(user.pk, 0), value),
                )
            )
    per_day = {
        "anno": project.kpi_annotation_target,
        "team": project.kpi_annotation_target,
        "qc1": project.kpi_qc1_target,
        "qc2": project.kpi_qc2_target,
    }[role]
    return {
        "days": days,
        "role": role,
        "unit": LEADERBOARD_UNIT[role],
        "start": start.date().isoformat(),
        "target": per_day * days,
        "rows": rows,
    }


def object_leaderboard(project, days):
    """Bảng xếp hạng Anno theo số object (dùng ở Nhân sự tổ chức / Team để sắp xếp theo object)."""
    return leaderboard(project, days, "anno")


class ObjectLeaderboardView(ProjectScopedViewMixin, APIView):
    """GET /api/projects/{id}/dashboard/leaderboard/?days=1|3|7|30&role=anno|qc1|qc2|team — bảng xếp hạng.

    Dùng ở Dashboard (bảng xếp hạng) và ở Nhân sự tổ chức / Team (sắp xếp theo object).
    """

    required_capabilities = {"*": [Cap.VIEW_DASHBOARD, Cap.MANAGE_TEAM]}

    def get(self, request, project_id):
        days = _days(request, default=1)
        if days not in LEADERBOARD_DAYS:
            days = 1
        role = request.query_params.get("role", "anno")
        if role not in LEADERBOARD_ROLES:
            role = "anno"
        sync_if_stale(self.project, request.user)  # Anno vừa lưu trên CVAT → hạng cập nhật ngay
        return Response(leaderboard(self.project, days, role))


ANALYSIS_GROUPS = {"day": 7, "week": 8, "month": 6}


def period_buckets(group):
    """Các kỳ của biểu đồ Dashboard, cũ → mới; kỳ cuối là kỳ hiện tại (tính tới lúc xem).

    day = 7 ngày gần nhất · week = 8 tuần gần nhất (tuần bắt đầu thứ Hai) · month = 6 tháng gần nhất.
    Mỗi kỳ: {"start", "end", "label", "days"} — days = số ngày của kỳ (để nhân KPI ngày).
    """
    today = production.start_of_today()
    count = ANALYSIS_GROUPS[group]
    buckets = []
    if group == "day":
        for i in range(count - 1, -1, -1):
            start = today - timedelta(days=i)
            buckets.append(
                {"start": start, "end": start + timedelta(days=1), "label": start.strftime("%d/%m"), "days": 1}
            )
    elif group == "week":
        monday = today - timedelta(days=today.weekday())
        for i in range(count - 1, -1, -1):
            start = monday - timedelta(weeks=i)
            last = start + timedelta(days=6)
            label = f"{start:%d}–{last:%d/%m}" if start.month == last.month else f"{start:%d/%m}–{last:%d/%m}"
            buckets.append({"start": start, "end": start + timedelta(days=7), "label": label, "days": 7})
    else:
        first = today.replace(day=1)
        months = []
        for _ in range(count):
            months.append(first)
            first = (first - timedelta(days=1)).replace(day=1)
        for start in reversed(months):
            end = (start + timedelta(days=32)).replace(day=1)
            buckets.append({"start": start, "end": end, "label": f"{start:%m/%Y}", "days": (end - start).days})
    return buckets


def grouped_analysis(project, metric, group):
    """Khối "Sản lượng" trên Dashboard theo Ngày / Tuần / Tháng.

    output  = object Anno làm được mỗi kỳ (cách tính KPI) + KPI cả team của kỳ;
    quality = % đạt QC1 mỗi kỳ (đạt / (đạt + trả về));
    errors  = lỗi theo danh mục trong cả khoảng (từ đầu kỳ đầu tiên).
    """
    buckets = period_buckets(group)
    first = buckets[0]["start"]
    jobs = Job.objects.filter(project=project)
    if metric == "errors":
        rows = metrics.error_counts(project, jobs, first)
        total = sum(r["total"] for r in rows)
        for row in rows:
            row["percent"] = metrics.pct(row["total"], total)
        return {"metric": metric, "group": group, "rows": rows[:5], "total": total}
    if metric == "quality":
        passed, returned = metrics.qc1_decisions(
            metrics.status_events(project, list(jobs.values_list("pk", flat=True)), first)
        )
        rows = []
        for b in buckets:
            p = sum(1 for _, at in passed if b["start"] <= at < b["end"])
            r = sum(1 for _, at in returned if b["start"] <= at < b["end"])
            rows.append({"label": b["label"], "start": b["start"].date().isoformat(), "value": metrics.pct(p, p + r)})
        return {"metric": metric, "group": group, "rows": rows, "kpi": 100 - project.kpi_qc1_return_max}
    team_kpi = _team_kpi(project)
    rows = [
        {
            "label": b["label"],
            "start": b["start"].date().isoformat(),
            "value": _objects_between(project, b["start"], b["end"]),
            "kpi": team_kpi * b["days"],
        }
        for b in buckets
    ]
    return {"metric": "output", "group": group, "rows": rows, "total": sum(r["value"] for r in rows)}


class DashboardAnalysisView(ProjectScopedViewMixin, APIView):
    """GET /api/projects/{id}/dashboard/analysis/?metric=output|errors|quality&days=3|7|30 — khối "Phân tích".

    Có ?group=day|week|month thì trả số liệu theo kỳ (xem grouped_analysis) thay cho theo `days`.
    """

    required_capabilities = {"*": Cap.VIEW_DASHBOARD}

    def get(self, request, project_id):
        project = self.project
        metric = request.query_params.get("metric", "output")
        group = request.query_params.get("group")
        if group in ANALYSIS_GROUPS:  # Dashboard mới: Ngày / Tuần / Tháng
            return Response(grouped_analysis(project, metric, group))
        days = _days(request)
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
