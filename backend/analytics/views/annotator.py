"""Dashboard & KPI. Tổng hợp dữ liệu từ projects, jobs, quality, teams.

QUY ƯỚC:
- Chỉ số chưa chốt định nghĩa (CL02, CL05, CL11, NS04, DB02/DB03) trả về value=None kèm status="pending_definition".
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
        active_jobs_count = active_agg["active_jobs_count"]
        active_object_frames = active_agg["active_object_frames"]
        max_rework_round_active = active_agg["max_rework_round_active"]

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

        # Việc cần sửa nổi bật tìm trên toàn bộ active_base (không bỏ sót sau vị trí thứ 10)
        rework_job = (
            order_by_db06_priority(active_base.filter(status=JobStatus.REWORK).select_related("batch"), now=now).first()
            or order_by_db06_priority(
                active_base.filter(rework_round__gt=0).select_related("batch"), now=now
            ).first()
        )
        rework_focus = None
        if rework_job is not None:
            active_round = max(rework_job.total_rework_rounds, rework_job.rework_round) - 1
            if active_round >= 0:
                err_all = list(
                    rework_job.review_errors.filter(is_voided=False, rework_round=active_round)
                    .select_related("category", "reported_by")
                    .order_by("-created_at")
                )
            else:
                err_all = []
            err_list = err_all[:5]
            total_errs = len(err_all)
            if rework_job.rework_scope == ReworkScope.FULL:
                pending_frames = rework_job.object_count or rework_job.target_object_count
            else:
                ex_cnt, ms_cnt = _count_unique_error_targets(err_all)
                pending_frames = ex_cnt + ms_cnt
            rework_focus = {
                "job_id": rework_job.id,
                "job_name": rework_job.name,
                "batch_name": rework_job.batch.name,
                "deadline": format_rfc3339_utc(rework_job.deadline),
                "rework_round": rework_job.rework_round,
                "max_rework_rounds": project.max_rework_rounds,
                "rework_scope": rework_job.rework_scope,
                "rework_scope_label": rework_job.get_rework_scope_display(),
                "error_count": total_errs,
                "pending_object_frames": pending_frames,
                "errors": ReviewErrorBriefSerializer(err_list, many=True).data,
            }

        # Kết quả 7 ngày gần nhất theo giờ Việt Nam từ DailyOutputRecord (tách rõ SUBMIT vs CVAT_SYNC)
        start_day = today - timedelta(days=6)
        out = _daily_output_breakdown(project, user, start_day, today)
        daily_target = project.kpi_annotation_target or 0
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

        # DH06: tỷ lệ nộp đúng hạn theo lịch sử nộp (ưu tiên deadline snapshot lúc nộp) + job active quá hạn
        sub_events = list(
            ActivityLog.objects.filter(
                project=project,
                actor=user,
                action="job.status",
                after__status=JobStatus.PENDING_QC1,
            )
            .select_related("job")
            .only("created_at", "after", "job__deadline")
        )
        dated_events: list[tuple[datetime, datetime]] = []
        for ev in sub_events:
            dl = _extract_log_deadline(ev)
            if dl is not None:
                dated_events.append((ev.created_at, dl))

        active_overdue_count = totals["overdue"] or 0
        if dated_events:
            submitted_total = len(dated_events) + active_overdue_count
            on_time_count = sum(1 for created_at, dl in dated_events if created_at <= dl)
        else:
            active_overdue_q = Q(status__in=ACTIVE_ANNOTATOR_STATUSES, deadline__lt=now)
            on_time_agg = jobs.filter(deadline__isnull=False).aggregate(
                evaluated=Count("id", filter=Q(submitted_at__isnull=False) | active_overdue_q),
                on_time=Count(
                    "id",
                    filter=Q(submitted_at__isnull=False, submitted_at__lte=F("deadline")) & ~active_overdue_q,
                ),
            )
            submitted_total = on_time_agg["evaluated"]
            on_time_count = on_time_agg["on_time"]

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
        pending_req_count = req_qs.filter(status=AnnotatorRequest.Status.PENDING_PM).count()
        recent_req_items = AnnotatorRequestSerializer(req_qs[:5], many=True).data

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
                "active_jobs_count": active_jobs_count,
                "active_object_frames": active_object_frames,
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
                "max_rework_round_active": max_rework_round_active,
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
            "rework_focus": rework_focus,
            "daily_results": daily_results,
            "recent_requests": {
                "pending_count": pending_req_count,
                "items": recent_req_items,
            },
        })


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
        range_key = request.query_params.get("range", "7d")
        if range_key not in ("7d", "30d", "week"):
            range_key = "7d"

        if range_key == "30d":
            days = 30
            start_date = today - timedelta(days=29)
        elif range_key == "week":
            start_date = today - timedelta(days=today.weekday())
            days = (today - start_date).days + 1
        else:
            days = 7
            start_date = today - timedelta(days=6)

        week_start = today - timedelta(days=today.weekday())
        query_start_date = min(start_date, week_start)
        start_dt = _local_day_start(start_date)
        prev_start_date = start_date - timedelta(days=days)

        # 1. Sản lượng theo ngày từ DailyOutputRecord (tách rõ first_pass/rework & SUBMIT vs CVAT_SYNC)
        out = _daily_output_breakdown(project, user, query_start_date, today)

        # 2. Giờ làm phiên thực tế theo từng loại (NS01, NS03): tách riêng giờ lần đầu & giờ rework, hợp nhất khi WIP>=2
        logs = list(
            ActivityLog.objects.filter(
                project=project,
                actor=user,
                action="job.status",
                after__status=JobStatus.PENDING_QC1,
                created_at__gte=start_dt,
            )
            .select_related("job")
            .order_by("created_at")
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
        measured_fp_jobs: dict[date, set[int]] = defaultdict(set)
        measured_rw_jobs: dict[date, set[int]] = defaultdict(set)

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
                cur = session_start
                while cur < clamped_end:
                    cur_day = local_date(cur)
                    next_midnight = _local_day_start(cur_day + timedelta(days=1))
                    seg_end = min(clamped_end, next_midnight)
                    if start_date <= cur_day <= today and seg_end > cur:
                        interval = (cur, seg_end)
                        if is_rw:
                            day_rw_intervals[cur_day].append(interval)
                            if log.job_id is not None:
                                measured_rw_jobs[cur_day].add(log.job_id)
                        else:
                            day_fp_intervals[cur_day].append(interval)
                            if log.job_id is not None:
                                measured_fp_jobs[cur_day].add(log.job_id)
                    cur = seg_end

        daily_productivity = []
        total_objects = 0
        total_submitted = 0
        total_unsubmitted_cvat = 0
        measured_objects = 0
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
                cnt for jid, cnt in out["fp_by_job"].get(d, {}).items() if jid in measured_fp_jobs.get(d, set())
            )
            rw_measured = sum(
                cnt for jid, cnt in out["rw_by_job"].get(d, {}).items() if jid in measured_rw_jobs.get(d, set())
            )

            if day_total > 0:
                active_days += 1
                total_objects += day_total
                total_submitted += sub_d
                total_unsubmitted_cvat += sync_d
            if hrs > 0:
                total_hours += hrs
                if fp_hrs > 0:
                    measured_objects += fp_measured
                if rw_hrs > 0:
                    measured_objects += rw_measured

            day_measured = (fp_measured if fp_hrs > 0 else 0) + (rw_measured if rw_hrs > 0 else 0)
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

        objects_per_hour = round(measured_objects / total_hours) if total_hours > 0 else None

        # 3. Dự báo sản lượng tuần hiện tại (DB05 · KPI01)
        avg_daily = round(total_objects / active_days) if active_days > 0 else 0
        remaining_workdays = sum(
            1 for offset in range(7) if (week_start + timedelta(days=offset)) > today and offset < 6
        )
        estimated_objects = avg_daily * remaining_workdays
        daily_target = project.kpi_annotation_target or 0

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

        # 4. Xếp hạng sản lượng cá nhân (KPI10) — tổng hợp trên DB từ DailyOutputRecord (chỉ user đang hoạt động)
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

        current_rank = _rank_for_window(start_date, today, none_if_empty=False)
        previous_rank = _rank_for_window(prev_start_date, start_date - timedelta(days=1), none_if_empty=True)

        return Response({
            "range": range_key,
            "week_label": f"Tuần {iso_week}",
            "iso_year": iso_year,
            "avg_productivity": {
                "objects_per_hour": objects_per_hour,
                "measured_objects": measured_objects,
                "total_objects": total_objects,
                "submitted_objects": total_submitted,
                "unsubmitted_cvat_objects": total_unsubmitted_cvat,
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
                "daily_target": daily_target,
            },
            "ranking": {
                "rank": current_rank,
                "total_annotators": len(annotator_ids),
                "previous_rank": previous_rank,
            },
            "daily_productivity": daily_productivity,
            "weekly_forecast_series": weekly_series,
        })
