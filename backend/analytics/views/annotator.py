"""Dashboard & KPI. Tổng hợp dữ liệu từ projects, jobs, quality, teams.

QUY ƯỚC:
- CL02, CL05, CL11 trả về giá trị thực khi đã đồng bộ `AuditSample.checked_object_count` (chỉ fallback `value=None`, `status="pending_definition"` trước khi đồng bộ); NS04, DB02/DB03 chưa chốt định nghĩa nên trả về `value=None` kèm `status="pending_definition"`.
- Múi giờ nghiệp vụ cắt ngày cố định theo Asia/Ho_Chi_Minh (settings.APP_TIME_ZONE).
"""

from bisect import bisect_right
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Any

from django.db.models import (
    Case,
    Count,
    F,
    IntegerField,
    Max,
    Prefetch,
    Q,
    Sum,
    When,
)
from django.db.models.functions import Coalesce, Greatest
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.datetime_utils import (
    format_rfc3339_utc,
    local_date,
)
from accounts.models import Role, RoleAssignment
from accounts.permissions import Cap, ProjectScopedViewMixin
from jobs.models import (
    ACTIVE_ANNOTATOR_STATUSES,
    AnnotatorRequest,
    DailyOutputRecord,
    Job,
    JobStatus,
    ReworkScope,
)
from jobs.serializers import AnnotatorRequestSerializer, JobSerializer, ReviewErrorBriefSerializer
from jobs.services import order_by_db06_priority
from projects.models import ActivityLog, Batch
from quality.models import Audit, AuditSample, ReviewError
from teams.models import TeamMember

from ..kpi import annotator_rework_cycle
from ..metrics import (
    DONE,
    _count_unique_error_targets,
    _daily_output_breakdown,
    _extract_log_deadline,
    _fpy_stats,
    _kpi_progress,
    _local_day_start,
    _merged_hours,
    _metric,
    _pct,
    _period_window,
    _reworked_q,
    _severity_breakdown,
)


def _annotator_rework_focus(project: Any, active_base: Any, now: datetime) -> dict[str, Any] | None:
    """Select priority rework focus item and pending target count for annotator dashboard."""
    rework_job = (
        order_by_db06_priority(active_base.filter(status=JobStatus.REWORK).select_related("batch"), now=now).first()
        or order_by_db06_priority(active_base.filter(rework_round__gt=0).select_related("batch"), now=now).first()
    )
    if rework_job is None:
        return None
    active_round = max(rework_job.total_rework_rounds, rework_job.rework_round) - 1
    err_all = (
        list(
            rework_job.review_errors.filter(is_voided=False, rework_round=active_round)
            .select_related("category", "reported_by")
            .order_by("-created_at")
        )
        if active_round >= 0
        else []
    )
    if rework_job.rework_scope == ReworkScope.FULL:
        pending_frames = rework_job.object_count or rework_job.target_object_count
    else:
        ex_cnt, ms_cnt = _count_unique_error_targets(err_all)
        pending_frames = ex_cnt + ms_cnt
    return {
        "job_id": rework_job.id,
        "job_name": rework_job.name,
        "batch_name": rework_job.batch.name,
        "deadline": format_rfc3339_utc(rework_job.deadline),
        "rework_round": rework_job.rework_round,
        "max_rework_rounds": project.max_rework_rounds,
        "rework_scope": rework_job.rework_scope,
        "rework_scope_label": rework_job.get_rework_scope_display(),
        "error_count": len(err_all),
        "pending_object_frames": pending_frames,
        "errors": ReviewErrorBriefSerializer(err_all[:5], many=True).data,
    }


def _annotator_daily_results(out: dict[str, Any], today: date, daily_target: int) -> list[dict[str, Any]]:
    daily_results = []
    for offset in range(6, -1, -1):
        d = today - timedelta(days=offset)
        fp = out["fp_total"].get(d, 0)
        rw = out["rw_total"].get(d, 0)
        sub_d = out["submitted_total"].get(d, 0)
        sync_d = out["cvat_sync_total"].get(d, 0)
        total_d = fp + rw
        daily_results.append({
            "date": d.isoformat(),
            "label": d.strftime("%d/%m"),
            "first_pass_objects": fp,
            "rework_objects": rw,
            "submitted_objects": sub_d,
            "unsubmitted_cvat_objects": sync_d,
            "total_objects": total_d,
            "target_objects": daily_target,
            "is_off_day": total_d == 0 and d.weekday() == 6,
        })
    return daily_results


def _annotator_on_time_stats(
    project: Any,
    user: Any,
    jobs: Any,
    active_overdue_count: int,
    now: datetime,
) -> tuple[int, int]:
    """Compute DH06 on-time submission count & total (preferring ActivityLog deadline snapshot)."""
    sub_events = list(
        ActivityLog.objects.filter(
            project=project,
            actor=user,
            action="job.status",
            after__status=JobStatus.PENDING_QC1,
        )
        .select_related("job")
        .only("job_id", "created_at", "after", "job__deadline")
    )
    dated_events: list[tuple[datetime, datetime]] = []
    logged_job_ids: set[int] = set()
    for ev in sub_events:
        if ev.job_id is not None:
            logged_job_ids.add(ev.job_id)
        dl = _extract_log_deadline(ev)
        if dl is not None:
            dated_events.append((ev.created_at, dl))
    if dated_events:
        on_time = sum(1 for created_at, dl in dated_events if created_at <= dl)
        # Chỉ cộng thêm các job đang làm đã quá hạn CHƯA có sự kiện nộp (tránh đếm trùng job nộp muộn bị trả rework).
        unlogged_active_overdue = (
            jobs.filter(status__in=ACTIVE_ANNOTATOR_STATUSES, deadline__lt=now)
            .exclude(pk__in=logged_job_ids)
            .count()
            if active_overdue_count > 0
            else 0
        )
        evaluated = len(dated_events) + unlogged_active_overdue
        # Bổ sung các job cũ / import sẵn có submitted_at nhưng chưa có dòng ActivityLog PENDING_QC1.
        legacy_sub = jobs.filter(deadline__isnull=False, submitted_at__isnull=False).exclude(
            pk__in=logged_job_ids
        ).exclude(status__in=ACTIVE_ANNOTATOR_STATUSES)
        legacy_agg = legacy_sub.aggregate(
            evaluated=Count("id"),
            on_time=Count("id", filter=Q(submitted_at__lte=F("deadline"))),
        )
        return on_time + int(legacy_agg["on_time"] or 0), evaluated + int(legacy_agg["evaluated"] or 0)

    active_overdue_q = Q(status__in=ACTIVE_ANNOTATOR_STATUSES, deadline__lt=now)
    on_time_agg = jobs.filter(deadline__isnull=False).aggregate(
        evaluated=Count("id", filter=Q(submitted_at__isnull=False) | active_overdue_q),
        on_time=Count(
            "id",
            filter=Q(submitted_at__isnull=False, submitted_at__lte=F("deadline")) & ~active_overdue_q,
        ),
    )
    return on_time_agg["on_time"], on_time_agg["evaluated"]


@extend_schema(responses={200: OpenApiTypes.OBJECT})
class AnnotatorDashboardView(ProjectScopedViewMixin, APIView):
    """GET /api/projects/{id}/annotator/dashboard/?period=day|week|month — dashboard cá nhân của Annotator."""

    required_capabilities = {"*": Cap.ANNOTATE_JOBS}

    def get(self, request: Any, project_id: Any) -> Response:
        project = self.project
        user = request.user
        now = timezone.now()
        today = local_date(now)
        since, until, _, _ = _period_window(request, now=now)

        jobs = Job.objects.filter(project=project, annotator=user)
        totals = jobs.aggregate(
            total=Count("id"),
            pending_annotation=Count("id", filter=Q(status=JobStatus.PENDING_ANNOTATION)),
            annotating=Count("id", filter=Q(status=JobStatus.ANNOTATING)),
            rework=Count("id", filter=Q(status=JobStatus.REWORK)),
            waiting_review=Count(
                "id",
                filter=Q(
                    status__in=[
                        JobStatus.PENDING_QC1,
                        JobStatus.QC1_REVIEWING,
                        JobStatus.QC1_PASSED,
                        JobStatus.PENDING_QC2,
                    ]
                ),
            ),
            done=Count("id", filter=Q(status__in=DONE)),
            objects_done=Sum("object_count", filter=Q(status__in=DONE)),
            reworked=Count("id", filter=_reworked_q()),
            sum_rounds=Sum(Greatest("total_rework_rounds", "rework_round")),
            overdue=Count("id", filter=Q(deadline__lt=now, status__in=ACTIVE_ANNOTATOR_STATUSES)),
            due_soon_only=Count(
                "id",
                filter=Q(
                    deadline__gte=now,
                    deadline__lte=now + timedelta(hours=24),
                    status__in=ACTIVE_ANNOTATOR_STATUSES,
                ),
            ),
            escalated=Count("id", filter=Q(is_escalated=True)),
        )
        fpy = _fpy_stats(jobs)

        submitted_in_period = ActivityLog.objects.filter(
            project=project,
            actor=user,
            action="job.status",
            after__status=JobStatus.PENDING_QC1,
            created_at__gte=since,
            created_at__lte=until,
        ).count()

        my_errors = ReviewError.objects.filter(job__project=project, job__annotator=user, is_voided=False)
        top_errors = list(my_errors.values("category__name").annotate(n=Count("id")).order_by("-n")[:10])
        errors_by_severity = _severity_breakdown(my_errors)

        due_soon = (
            jobs.filter(
                status__in=ACTIVE_ANNOTATOR_STATUSES,
                deadline__lte=now + timedelta(hours=24),
            )
            .select_related("batch")
            .order_by("deadline", "id")[:10]
        )

        membership = (
            TeamMember.objects.filter(user=user, team__project=project)
            .select_related("team")
            .first()
        )
        team_name = membership.team.name if membership else None
        last_sync = project.cvat_synced_at
        if last_sync is None:
            last_sync = (
                Batch.objects.filter(project=project, last_synced_at__isnull=False)
                .order_by("-last_synced_at")
                .values_list("last_synced_at", flat=True)
                .first()
            )

        # TD01: tính trên toàn bộ job đang giữ (không cắt [:10])
        active_base = jobs.filter(status__in=ACTIVE_ANNOTATOR_STATUSES)
        active_agg = active_base.aggregate(
            active_jobs_count=Count("id"),
            active_object_frames=Coalesce(
                Sum(
                    Case(
                        When(target_object_count__gt=0, then=F("target_object_count")),
                        default=F("object_count"),
                        output_field=IntegerField(),
                    )
                ),
                0,
            ),
            max_rework_round_active=Coalesce(Max("rework_round", filter=Q(status=JobStatus.REWORK)), 0),
        )
        active_qs = order_by_db06_priority(
            active_base.select_related("batch", "dataset", "annotator", "qc1_reviewer", "project")
            .annotate(
                _active_rework_error_count=Count(
                    "review_errors",
                    filter=Q(
                        status__in=[JobStatus.REWORK, JobStatus.ANNOTATING],
                        review_errors__is_voided=False,
                        review_errors__rework_round=Greatest(F("total_rework_rounds"), F("rework_round")) - 1,
                    )
                    & (Q(rework_round__gt=0) | Q(total_rework_rounds__gt=0)),
                    distinct=True,
                )
            )
            .prefetch_related(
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
            ),
            now=now,
        )
        active_jobs = list(active_qs[:10])

        # RW04: tổng lỗi chưa hủy thuộc đúng vòng hiện tại (rework_round == active_round) trên job đang REWORK.
        # Không dùng Max("rework_round") để tránh hồi sinh lỗi vòng cũ khi toàn bộ lỗi vòng mới bị void.
        pending_rework_errors = (
            ReviewError.objects.filter(
                job__project=project,
                job__annotator=user,
                job__status=JobStatus.REWORK,
                is_voided=False,
            )
            .filter(Q(job__rework_round__gt=0) | Q(job__total_rework_rounds__gt=0))
            .filter(rework_round=Greatest(F("job__total_rework_rounds"), F("job__rework_round")) - 1)
            .count()
        )

        # Kết quả 7 ngày gần nhất theo giờ Việt Nam từ DailyOutputRecord (tách rõ SUBMIT vs CVAT_SYNC)
        start_day = today - timedelta(days=6)
        out = _daily_output_breakdown(project, user, start_day, today)
        daily_target = project.kpi_annotation_target or 0
        on_time_count, submitted_total = _annotator_on_time_stats(
            project, user, jobs, totals["overdue"] or 0, now
        )

        # Sản lượng hôm nay (không fallback sang tích luỹ toàn thời gian)
        today_first_pass = out["fp_total"].get(today, 0)
        today_rework = out["rw_total"].get(today, 0)
        today_submitted = out["submitted_total"].get(today, 0)
        today_unsubmitted = out["cvat_sync_total"].get(today, 0)
        actual_objects = today_first_pass + today_rework
        kpi_prog = _kpi_progress(actual_objects, project.kpi_annotation_target)

        req_qs = AnnotatorRequest.objects.filter(project=project, created_by=user).select_related(
            "job__batch", "review_error__category", "job_issue", "created_by", "handler"
        )
        return Response({
            "counts": {
                "total": totals["total"],
                "pending_annotation": totals["pending_annotation"],
                "annotating": totals["annotating"],
                "rework": totals["rework"],
                "waiting_review": totals["waiting_review"],
                "done": totals["done"],
                "overdue": totals["overdue"],
                "due_soon": totals["due_soon_only"],
                "escalated": totals["escalated"],
            },
            "objects_done": totals["objects_done"] or 0,
            "submitted_in_period": _metric(
                submitted_in_period,
                formula="Số lần bạn nộp bài sang Chờ QC1 trong kỳ",
            ),
            "rework_rate": _metric(
                _pct(totals["reworked"], totals["total"]),
                formula="Job từng bị trả rework (total_rework_rounds > 0) ÷ tổng job được giao (RW02)",
            ),
            "avg_rework_rounds": _metric(
                round((totals["sum_rounds"] or 0) / totals["total"], 2) if totals["total"] else None,
                formula="Tổng lượt trả sửa ÷ tổng job được giao (RW03)",
            ),
            "first_pass_yield": _metric(
                fpy["value"],
                formula="Job qua QC1 ngay lần đầu ÷ tổng job đã có kết quả QC1 lần đầu (CL01)",
                passed=fpy["passed"],
                total=fpy["total"],
            ),
            "kpi_target": project.kpi_annotation_target,
            "errors_by_category": [{"category": r["category__name"], "count": r["n"]} for r in top_errors],
            "errors_by_severity": errors_by_severity,
            "due_soon": [
                {
                    "id": j.id,
                    "name": j.name,
                    "batch_name": j.batch.name,
                    "status": j.status,
                    "deadline": format_rfc3339_utc(j.deadline),
                    "is_overdue": bool(j.deadline is not None and j.deadline < now),
                }
                for j in due_soon
            ],
            "meta": {
                "team_name": team_name,
                "project_name": project.name,
                "last_cvat_sync_at": format_rfc3339_utc(last_sync),
                "wip_limit": project.annotator_wip_limit,
                "active_jobs_count": active_agg["active_jobs_count"],
                "active_object_frames": active_agg["active_object_frames"],
            },
            "kpi_summary": {
                "actual_objects": actual_objects,
                "today_first_pass": today_first_pass,
                "today_rework": today_rework,
                "today_submitted_objects": today_submitted,
                "today_unsubmitted_cvat_objects": today_unsubmitted,
                "target_objects": kpi_prog["target"],
                "achievement_pct": kpi_prog["achievement_pct"],
                "shortfall": kpi_prog["shortfall"],
                "surplus": kpi_prog["surplus"],
                "rework_jobs_count": totals["rework"],
                "pending_rework_errors": pending_rework_errors,
                "max_rework_round_active": active_agg["max_rework_round_active"],
                "max_rework_rounds": project.max_rework_rounds,
                "due_soon_count": totals["due_soon_only"],
                "overdue_count": totals["overdue"],
                "fpy_pct": fpy["value"],
                "fpy_passed": fpy["passed"],
                "fpy_total": fpy["total"],
                "on_time_pct": _pct(on_time_count, submitted_total),
                "on_time_count": on_time_count,
                "submitted_total": submitted_total,
            },
            "next_jobs": JobSerializer(active_jobs, many=True).data,
            "rework_focus": _annotator_rework_focus(project, active_base, now),
            "daily_results": _annotator_daily_results(out, today, daily_target),
            "recent_requests": {
                "pending_count": req_qs.filter(status=AnnotatorRequest.Status.PENDING_PM).count(),
                "items": AnnotatorRequestSerializer(req_qs[:5], many=True).data,
            },
        })


def _resolve_analytics_window(range_key: str, today: date) -> tuple[str, int, date]:
    if range_key not in ("7d", "30d", "week"):
        range_key = "7d"
    if range_key == "30d":
        return range_key, 30, today - timedelta(days=29)
    if range_key == "week":
        start_date = today - timedelta(days=today.weekday())
        return range_key, (today - start_date).days + 1, start_date
    return range_key, 7, today - timedelta(days=6)


def _collect_session_intervals(
    project: Any,
    user: Any,
    start_dt: datetime,
    start_date: date,
    today: date,
    now: datetime,
    *,
    submit_logs: list[ActivityLog] | None = None,
) -> tuple[
    dict[date, list[tuple[datetime, datetime]]],
    dict[date, list[tuple[datetime, datetime]]],
    dict[date, dict[tuple[date, int], float]],
    dict[date, dict[tuple[date, int], float]],
    dict[date, float],
    dict[date, float],
]:
    """Collect clamped per-day session intervals, cross-day shares, and pre-submit CVAT_SYNC attribution (NS01, NS03)."""
    logs = (
        list(
            ActivityLog.objects.filter(
                project=project,
                actor=user,
                action="job.status",
                after__status=JobStatus.PENDING_QC1,
                created_at__gte=start_dt,
                created_at__lte=now,
            )
            .select_related("job")
            .order_by("created_at", "id")
        )
        if submit_logs is None
        else submit_logs
    )
    job_ids = {log.job_id for log in logs if log.job_id}
    start_times_by_job: dict[int, list[datetime]] = {}
    if job_ids:
        for start_log in (
            ActivityLog.objects.filter(
                project=project,
                job_id__in=job_ids,
                created_at__lte=now,
            )
            .filter(
                Q(actor=user, action="job.status", after__status=JobStatus.ANNOTATING)
                | Q(action="job.import", after__status=JobStatus.ANNOTATING, after__annotator=user.id)
            )
            .order_by("created_at", "id")
            .only("job_id", "created_at")
        ):
            if start_log.job_id is not None:
                start_times_by_job.setdefault(start_log.job_id, []).append(start_log.created_at)

    day_fp_intervals: dict[date, list[tuple[datetime, datetime]]] = defaultdict(list)
    day_rw_intervals: dict[date, list[tuple[datetime, datetime]]] = defaultdict(list)
    # Tổng thời lượng phiên theo (submit_day, job_id) để phân bổ tỷ lệ khi phiên vắt qua nửa đêm.
    fp_job_day_secs: dict[tuple[date, int], dict[date, float]] = defaultdict(lambda: defaultdict(float))
    rw_job_day_secs: dict[tuple[date, int], dict[date, float]] = defaultdict(lambda: defaultdict(float))
    multiday_sessions: list[tuple[bool, date, date, int, dict[date, float]]] = []

    for log in logs:
        after = log.after or {}
        is_rw = after.get("event") == "annotator.resubmit" or (after.get("rework_round") or 0) > 0

        session_start = None
        starts = start_times_by_job.get(log.job_id) if log.job_id else None
        if starts:
            idx = bisect_right(starts, log.created_at) - 1
            if idx >= 0:
                session_start = starts[idx]
        if (
            session_start is None
            and not is_rw
            and log.job
            and log.job.started_at
            and log.job.annotator_id == user.id
        ):
            session_start = log.job.started_at

        if session_start and log.created_at > session_start:
            clamped_end = max(
                session_start + timedelta(minutes=15),
                min(log.created_at, session_start + timedelta(hours=10)),
            )
            session_day = local_date(session_start)
            submit_day = local_date(log.created_at)
            # Phiên bắt đầu và nộp trong cùng 1 ngày (<15 phút sát nửa đêm): giữ đủ 15 phút trong ngày đó.
            if submit_day == session_day:
                next_midnight = _local_day_start(submit_day + timedelta(days=1))
                if clamped_end > next_midnight:
                    effective_end = next_midnight
                    effective_start = max(_local_day_start(submit_day), effective_end - timedelta(minutes=15))
                else:
                    effective_start = session_start
                    effective_end = clamped_end
            else:
                effective_start = session_start
                effective_end = clamped_end

            session_per_day_secs: dict[date, float] = defaultdict(float)
            cur = effective_start
            while cur < effective_end:
                cur_day = local_date(cur)
                next_midnight = _local_day_start(cur_day + timedelta(days=1))
                seg_end = min(effective_end, next_midnight)
                seg_secs = (seg_end - cur).total_seconds()
                if seg_secs > 0:
                    session_per_day_secs[cur_day] += seg_secs
                    if log.job_id is not None:
                        target_map = rw_job_day_secs if is_rw else fp_job_day_secs
                        target_map[(submit_day, log.job_id)][cur_day] += seg_secs
                    if start_date <= cur_day <= today:
                        interval = (cur, seg_end)
                        if is_rw:
                            day_rw_intervals[cur_day].append(interval)
                        else:
                            day_fp_intervals[cur_day].append(interval)
                cur = seg_end

            if log.job_id is not None and submit_day > session_day and session_per_day_secs:
                multiday_sessions.append((is_rw, session_day, submit_day, log.job_id, dict(session_per_day_secs)))

    # Gán thêm sản lượng CVAT_SYNC trước ngày nộp trong [session_day .. submit_day) cho phiên nhiều ngày,
    # tránh cộng trùng nếu cùng (is_rework, work_date, job_id) đã thuộc ngày nộp hoặc phiên khác.
    claimed_sync_keys: set[tuple[bool, date, int]] = set()
    for s_day, jid in fp_job_day_secs:
        claimed_sync_keys.add((False, s_day, jid))
    for s_day, jid in rw_job_day_secs:
        claimed_sync_keys.add((True, s_day, jid))

    extra_fp_by_day: dict[date, float] = defaultdict(float)
    extra_rw_by_day: dict[date, float] = defaultdict(float)
    if multiday_sessions:
        multiday_job_ids = {jid for _, _, _, jid, _ in multiday_sessions}
        min_session_day = min(s_day for _, s_day, _, _, _ in multiday_sessions)
        max_submit_day = max(sub_day for _, _, sub_day, _, _ in multiday_sessions)
        cvat_sync_rows: dict[tuple[bool, date, int], int] = {}
        for row in (
            DailyOutputRecord.objects.filter(
                project=project,
                user=user,
                user__is_active=True,
                source=DailyOutputRecord.Source.CVAT_SYNC,
                job_id__in=multiday_job_ids,
                work_date__gte=min_session_day,
                work_date__lt=max_submit_day,
            )
            .values("is_rework", "work_date", "job_id")
            .annotate(total=Sum("object_count"))
        ):
            cvat_sync_rows[(bool(row["is_rework"]), row["work_date"], int(row["job_id"]))] = int(row["total"] or 0)

        for is_rw, s_day, sub_day, jid, per_day_secs in multiday_sessions:
            total_s = sum(per_day_secs.values())
            if total_s <= 0:
                continue
            sync_total = 0
            cur_d = s_day
            while cur_d < sub_day:
                key = (is_rw, cur_d, jid)
                if key not in claimed_sync_keys:
                    claimed_sync_keys.add(key)
                    sync_total += cvat_sync_rows.get(key, 0)
                cur_d += timedelta(days=1)
            if sync_total <= 0:
                continue
            target_extra = extra_rw_by_day if is_rw else extra_fp_by_day
            for cur_day, secs in per_day_secs.items():
                if start_date <= cur_day <= today:
                    target_extra[cur_day] += sync_total * (secs / total_s)

    def _to_day_shares(
        job_day_secs: dict[tuple[date, int], dict[date, float]],
    ) -> dict[date, dict[tuple[date, int], float]]:
        shares_by_day: dict[date, dict[tuple[date, int], float]] = defaultdict(dict)
        for src_key, per_day in job_day_secs.items():
            total_s = sum(per_day.values())
            if total_s <= 0:
                continue
            for cur_day, secs in per_day.items():
                if start_date <= cur_day <= today:
                    shares_by_day[cur_day][src_key] = secs / total_s
        return shares_by_day

    return (
        day_fp_intervals,
        day_rw_intervals,
        _to_day_shares(fp_job_day_secs),
        _to_day_shares(rw_job_day_secs),
        extra_fp_by_day,
        extra_rw_by_day,
    )


def _build_daily_productivity(
    out: dict[str, Any],
    day_fp_intervals: dict[date, list[tuple[datetime, datetime]]],
    day_rw_intervals: dict[date, list[tuple[datetime, datetime]]],
    measured_fp_shares: dict[date, dict[tuple[date, int], float]],
    measured_rw_shares: dict[date, dict[tuple[date, int], float]],
    start_date: date,
    days: int,
    *,
    extra_fp_by_day: dict[date, float] | None = None,
    extra_rw_by_day: dict[date, float] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    daily_productivity = []
    total_objects = 0
    total_submitted = 0
    total_unsubmitted_cvat = 0
    measured_objects_exact = 0.0
    total_hours = 0.0
    active_days = 0
    for i in range(days):
        d = start_date + timedelta(days=i)
        fp = out["fp_total"].get(d, 0)
        rw = out["rw_total"].get(d, 0)
        sub_d = out["submitted_total"].get(d, 0)
        sync_d = out["cvat_sync_total"].get(d, 0)
        day_total = fp + rw
        is_off = day_total == 0 and d.weekday() == 6

        fp_iv = day_fp_intervals.get(d, [])
        rw_iv = day_rw_intervals.get(d, [])
        fp_hrs = min(24.0, _merged_hours(fp_iv))
        rw_hrs = min(24.0, _merged_hours(rw_iv))
        # Hợp nhất cả 2 nhánh (không bịa 7.5h, không cộng đúp khi WIP >= 2 chạy song song)
        hrs = min(24.0, _merged_hours(fp_iv + rw_iv))

        fp_measured = sum(
            out["fp_by_job"].get(src_day, {}).get(jid, 0) * share
            for (src_day, jid), share in measured_fp_shares.get(d, {}).items()
        ) + (extra_fp_by_day or {}).get(d, 0.0)
        rw_measured = sum(
            out["rw_by_job"].get(src_day, {}).get(jid, 0) * share
            for (src_day, jid), share in measured_rw_shares.get(d, {}).items()
        ) + (extra_rw_by_day or {}).get(d, 0.0)

        if day_total > 0:
            active_days += 1
            total_objects += day_total
            total_submitted += sub_d
            total_unsubmitted_cvat += sync_d
        if hrs > 0:
            total_hours += hrs
            if fp_hrs > 0:
                measured_objects_exact += fp_measured
            if rw_hrs > 0:
                measured_objects_exact += rw_measured

        day_measured = round((fp_measured if fp_hrs > 0 else 0.0) + (rw_measured if rw_hrs > 0 else 0.0))
        daily_productivity.append({
            "date": d.isoformat(),
            "label": d.strftime("%d/%m"),
            "first_pass_objects": fp,
            "rework_objects": rw,
            "submitted_objects": sub_d,
            "unsubmitted_cvat_objects": sync_d,
            "measured_objects": day_measured,
            "first_pass_per_hour": round(fp_measured / fp_hrs, 1) if fp_hrs > 0 else None,
            "rework_per_hour": round(rw_measured / rw_hrs, 1) if rw_hrs > 0 else None,
            "hours": round(hrs, 1),
            "hours_status": "provisional" if hrs > 0 else "unavailable",
            "is_off_day": is_off,
        })
    return daily_productivity, {
        "total_objects": total_objects,
        "total_submitted": total_submitted,
        "total_unsubmitted_cvat": total_unsubmitted_cvat,
        "measured_objects": round(measured_objects_exact),
        "total_hours": total_hours,
        "active_days": active_days,
    }


def _build_weekly_forecast(
    out: dict[str, Any], week_start: date, today: date, avg_daily: int
) -> tuple[list[dict[str, Any]], int, int]:
    remaining_workdays = sum(
        1 for offset in range(7) if (week_start + timedelta(days=offset)) > today and offset < 6
    )
    weekly_series = []
    for offset in range(7):
        d = week_start + timedelta(days=offset)
        if d <= today:
            actual = out["fp_total"].get(d, 0) + out["rw_total"].get(d, 0)
            weekly_series.append({
                "date": d.isoformat(),
                "day_label": d.strftime("%d"),
                "actual_objects": actual,
                "forecast_objects": 0,
                "is_forecast": False,
                "is_off_day": actual == 0 and d.weekday() == 6,
            })
        else:
            is_sun = d.weekday() == 6
            weekly_series.append({
                "date": d.isoformat(),
                "day_label": d.strftime("%d"),
                "actual_objects": 0,
                "forecast_objects": 0 if is_sun else avg_daily,
                "is_forecast": True,
                "is_off_day": is_sun,
            })
    return weekly_series, remaining_workdays, avg_daily * remaining_workdays


def _compute_annotator_ranks(
    project: Any,
    user: Any,
    start_date: date,
    today: date,
    prev_start_date: date,
) -> tuple[int | None, int | None, int]:
    annotator_ids = list(
        RoleAssignment.objects.filter(project=project, role=Role.ANNOTATOR, user__is_active=True)
        .values_list("user_id", flat=True)
        .distinct()
    )
    if user.id not in annotator_ids:
        annotator_ids.append(user.id)

    def _rank_for_window(w_start: date, w_end_inclusive: date, *, none_if_empty: bool = False) -> int | None:
        rows = list(
            DailyOutputRecord.objects.filter(
                project=project,
                user_id__in=annotator_ids,
                user__is_active=True,
                work_date__gte=w_start,
                work_date__lte=w_end_inclusive,
            )
            .values("user_id")
            .annotate(total=Sum("object_count"))
        )
        if not rows:
            return None if none_if_empty else 1
        scores = {uid: 0 for uid in annotator_ids}
        for row in rows:
            scores[row["user_id"]] = int(row["total"] or 0)
        if none_if_empty and all(v == 0 for v in scores.values()):
            return None
        my_score = scores.get(user.id, 0)
        return 1 + sum(1 for v in scores.values() if v > my_score)

    return (
        _rank_for_window(start_date, today, none_if_empty=False),
        _rank_for_window(prev_start_date, start_date - timedelta(days=1), none_if_empty=True),
        len(annotator_ids),
    )


@extend_schema(responses={200: OpenApiTypes.OBJECT})
class AnnotatorAnalyticsView(ProjectScopedViewMixin, APIView):
    """GET /api/projects/{id}/annotator/analytics/?range=7d|30d|week — Phân tích cá nhân P2 (PQ01, KPI10)."""

    required_capabilities = {"*": Cap.ANNOTATE_JOBS}

    def get(self, request: Any, project_id: Any) -> Response:
        project = self.project
        user = request.user
        now = timezone.now()
        today = local_date(now)
        iso_year, iso_week, _ = today.isocalendar()
        range_key, days, start_date = _resolve_analytics_window(request.query_params.get("range", "7d"), today)

        week_start = today - timedelta(days=today.weekday())
        query_start_date = min(start_date, week_start)
        start_dt = _local_day_start(start_date)
        prev_start_date = start_date - timedelta(days=days)

        # 1. Sản lượng theo ngày từ DailyOutputRecord (tách rõ first_pass/rework & SUBMIT vs CVAT_SYNC)
        out = _daily_output_breakdown(project, user, query_start_date, today)
        submit_logs = list(
            ActivityLog.objects.filter(
                project=project,
                actor=user,
                action="job.status",
                after__status=JobStatus.PENDING_QC1,
                created_at__gte=start_dt,
                created_at__lte=now,
            )
            .select_related("job")
            .order_by("created_at", "id")
        )
        # 2. Giờ làm phiên thực tế theo từng loại (NS01, NS03)
        (
            day_fp_intervals,
            day_rw_intervals,
            measured_fp_jobs,
            measured_rw_jobs,
            extra_fp_by_day,
            extra_rw_by_day,
        ) = _collect_session_intervals(
            project, user, start_dt, start_date, today, now, submit_logs=submit_logs
        )
        daily_productivity, stats = _build_daily_productivity(
            out,
            day_fp_intervals,
            day_rw_intervals,
            measured_fp_jobs,
            measured_rw_jobs,
            start_date,
            days,
            extra_fp_by_day=extra_fp_by_day,
            extra_rw_by_day=extra_rw_by_day,
        )
        total_hours = stats["total_hours"]
        objects_per_hour = round(stats["measured_objects"] / total_hours) if total_hours > 0 else None

        # 3. Dự báo sản lượng tuần hiện tại (DB05 · KPI01)
        avg_daily = round(stats["total_objects"] / stats["active_days"]) if stats["active_days"] > 0 else 0
        weekly_series, remaining_workdays, estimated_objects = _build_weekly_forecast(
            out, week_start, today, avg_daily
        )
        # 4. Xếp hạng sản lượng cá nhân (KPI10)
        current_rank, previous_rank, total_annotators = _compute_annotator_ranks(
            project, user, start_date, today, prev_start_date
        )
        rework_cycle = annotator_rework_cycle(project, user, start_dt, now, submit_logs=submit_logs)

        return Response({
            "range": range_key,
            "week_label": f"Tuần {iso_week}",
            "iso_year": iso_year,
            "avg_productivity": {
                "objects_per_hour": objects_per_hour,
                "measured_objects": stats["measured_objects"],
                "total_objects": stats["total_objects"],
                "submitted_objects": stats["total_submitted"],
                "unsubmitted_cvat_objects": stats["total_unsubmitted_cvat"],
                "total_hours": round(total_hours, 1),
                "status": "provisional" if total_hours > 0 else "unavailable",
                "formula": (
                    "Sản lượng thuộc các phiên đã nộp có đo thời gian (measured_objects) "
                    "÷ tổng giờ phiên ước tính (NS03)"
                ),
                "hours_provenance": {
                    "source": "workflow_elapsed_session",
                    "status": "provisional" if total_hours > 0 else "unavailable",
                    "unit": "hours",
                    "clamp_min_minutes": 15,
                    "clamp_max_minutes": 600,
                    "description": (
                        "Ước tính từ khoảng phiên làm việc (ANNOTATING → PENDING_QC1, "
                        "giới hạn [15 phút, 10 giờ]/phiên, hợp nhất khi WIP ≥ 2)."
                    ),
                },
            },
            "forecast": {
                "estimated_objects": estimated_objects,
                "avg_daily_objects": avg_daily,
                "remaining_workdays": remaining_workdays,
                "daily_target": project.kpi_annotation_target or 0,
            },
            "ranking": {
                "rank": current_rank,
                "total_annotators": total_annotators,
                "previous_rank": previous_rank,
            },
            "rework_cycle": rework_cycle,
            "daily_productivity": daily_productivity,
            "weekly_forecast_series": weekly_series,
        })
