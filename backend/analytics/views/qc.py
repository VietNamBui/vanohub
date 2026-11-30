"""Dashboard & KPI. Tổng hợp dữ liệu từ projects, jobs, quality, teams.

QUY ƯỚC:
- CL02, CL05, CL11 trả về giá trị thực khi đã đồng bộ `AuditSample.checked_object_count` (chỉ fallback `value=None`, `status="pending_definition"` trước khi đồng bộ); NS04, DB02/DB03 chưa chốt định nghĩa nên trả về `value=None` kèm `status="pending_definition"`.
- Múi giờ nghiệp vụ cắt ngày cố định theo Asia/Ho_Chi_Minh (settings.APP_TIME_ZONE).
"""

from bisect import bisect_right
from datetime import datetime, timedelta
from typing import Any

from django.db.models import (
    Count,
    F,
    Q,
)
from django.db.models.functions import TruncDate
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.datetime_utils import (
    app_timezone,
    format_rfc3339_utc,
    local_date,
)
from accounts.models import Role, RoleAssignment
from accounts.permissions import Cap, ProjectScopedViewMixin
from accounts.serializers import UserBriefSerializer
from jobs.models import (
    FirstQc1Result,
    Job,
    JobStatus,
)
from projects.models import ActivityLog, DataStatus, EscalationPolicy
from quality.models import Audit, AuditSample, ErrorVerdict, ReviewError, ReviewStage
from quality.qc1 import _exclude_qc1_four_eyes_conflicts, _qc1_pool_filter

from ..kpi import quality_gate
from ..metrics import (
    ACTIVE_QC1_STATUSES,
    QC1_DECISION_Q,
    QC1_PASS_Q,
    QC1_REJECT_Q,
    REACHED_QC2,
    _delta_metrics,
    _extract_log_deadline,
    _fpy_stats,
    _kpi_progress,
    _latest_decided_sample_ids,
    _local_day_start,
    _metric,
    _pct,
    _period_window,
    _prev_window_end,
    _qc2_quality_metrics,
    _severity_breakdown,
)


@extend_schema(responses={200: OpenApiTypes.OBJECT})
class Qc2SummaryView(ProjectScopedViewMixin, APIView):
    """GET /api/projects/{id}/qc2-summary/ — dashboard QC2 (QC2-01). PM xem toàn dự án, QC2 xem của mình."""

    required_capabilities = {"*": [Cap.PERFORM_AUDIT, Cap.VIEW_DASHBOARD]}

    def get(self, request: Any, project_id: Any) -> Response:
        project = self.project
        user = request.user
        base_samples = AuditSample.objects.filter(audit__project=project)
        can_project_scope = self.has_cap(Cap.MANAGE_AUDITS) or self.has_cap(Cap.VIEW_DASHBOARD)
        scope = "project" if can_project_scope and request.query_params.get("scope") != "mine" else "mine"

        # Không tính cover hộ & không đếm trùng:
        # - Hàng chờ đang giữ (pending/overdue/due_soon/assigned): theo auditor được giao.
        # - Sản lượng & lỗi đã kiểm (passed/rejected/audited/kpi/trend/errors): theo đúng reviewed_by.
        if scope == "mine":
            queue_samples = base_samples.filter(auditor=user)
            reviewed_samples = base_samples.filter(reviewed_by=user)
            progress_samples = base_samples.filter(
                Q(result=AuditSample.Result.PENDING, auditor=user)
                | Q(result__in=[AuditSample.Result.PASS, AuditSample.Result.REJECT], reviewed_by=user)
            )
        else:
            queue_samples = base_samples
            reviewed_samples = base_samples
            progress_samples = base_samples

        now = timezone.now()
        since, until, prev_start, trend_days = _period_window(request, now=now)
        prev_end = _prev_window_end(since, until, prev_start, request)
        tz = app_timezone()
        today = local_date(now)
        today_start = _local_day_start(today)
        cutoff = now + timedelta(hours=24)
        pending_filter = Q(result=AuditSample.Result.PENDING, audit__status=Audit.Status.IN_PROGRESS)

        queue_stats = queue_samples.aggregate(
            assigned=Count("id"),
            pending=Count("id", filter=pending_filter),
            overdue=Count("id", filter=pending_filter & Q(job__deadline__lt=now)),
            due_soon=Count("id", filter=pending_filter & Q(job__deadline__gte=now, job__deadline__lte=cutoff)),
        )
        review_stats = reviewed_samples.aggregate(
            passed=Count("id", filter=Q(result=AuditSample.Result.PASS)),
            rejected=Count("id", filter=Q(result=AuditSample.Result.REJECT)),
            audited_in_period=Count("id", filter=Q(reviewed_at__gte=since, reviewed_at__lte=until)),
            audited_today=Count("id", filter=Q(reviewed_at__gte=today_start)),
            on_time_total=Count(
                "id",
                filter=Q(reviewed_at__gte=since, reviewed_at__lte=until, job__deadline__isnull=False),
            ),
            on_time_count=Count(
                "id",
                filter=(
                    Q(reviewed_at__gte=since, reviewed_at__lte=until, job__deadline__isnull=False)
                    & Q(reviewed_at__lte=F("job__deadline"))
                ),
            ),
        )
        stats = {
            "assigned": queue_stats["assigned"],
            "pending": queue_stats["pending"],
            "passed": review_stats["passed"],
            "rejected": review_stats["rejected"],
            "audited_in_period": review_stats["audited_in_period"],
            "audited_today": review_stats["audited_today"],
            "overdue": queue_stats["overdue"],
            "due_soon": queue_stats["due_soon"],
        }

        errors = ReviewError.objects.filter(audit_sample__in=reviewed_samples, is_voided=False)
        by_category = list(errors.values("category__name").annotate(n=Count("id")).order_by("-n")[:10])
        by_severity = _severity_breakdown(errors)
        by_batch = list(
            progress_samples.values("audit__batch_id", "audit__batch__name", "audit__batch__dataset__name")
            .annotate(total=Count("id"), done=Count("id", filter=~Q(result=AuditSample.Result.PENDING)))
            .order_by("audit__batch__dataset__name", "audit__batch__name")
        )
        reworked_after_audit = reviewed_samples.filter(result=AuditSample.Result.REJECT).values("job").distinct().count()

        current_win = self._window(reviewed_samples, errors, since, until, inclusive_end=True)
        prev_win = self._window(reviewed_samples, errors, prev_start, prev_end, inclusive_end=False)
        kpi = {
            "current": current_win,
            "previous": prev_win,
            "comparison": {
                "audited": _delta_metrics(current_win["audited"], prev_win["audited"]),
                "passed": _delta_metrics(current_win["passed"], prev_win["passed"]),
                "rejected": _delta_metrics(current_win["rejected"], prev_win["rejected"]),
                "errors": _delta_metrics(current_win["errors"], prev_win["errors"]),
            },
        }

        start = today - timedelta(days=trend_days - 1)
        start_dt = _local_day_start(start)
        daily = {
            r["day"]: r
            for r in reviewed_samples.filter(reviewed_at__gte=start_dt)
            .annotate(day=TruncDate("reviewed_at", tzinfo=tz))
            .values("day")
            .annotate(audited=Count("id"), rejected=Count("id", filter=Q(result=AuditSample.Result.REJECT)))
        }
        daily_errors = dict(
            errors.filter(created_at__gte=start_dt)
            .annotate(day=TruncDate("created_at", tzinfo=tz))
            .values("day")
            .annotate(n=Count("id"))
            .values_list("day", "n")
        )
        trend = []
        for i in range(trend_days):
            day = start + timedelta(days=i)
            row = daily.get(day, {})
            trend.append({
                "date": day.isoformat(),
                "audited": row.get("audited", 0),
                "rejected": row.get("rejected", 0),
                "errors": daily_errors.get(day, 0),
            })

        latest_sample_ids = _latest_decided_sample_ids(reviewed_samples)
        qc2_cl_metrics = _qc2_quality_metrics(reviewed_samples, latest_sample_ids=latest_sample_ids)
        critical_errors_qs = ReviewError.objects.filter(job__project=project)
        if scope == "mine":
            critical_errors_qs = critical_errors_qs.filter(reported_by=user)
        on_time_total = review_stats["on_time_total"] or 0
        on_time_count = review_stats["on_time_count"] or 0
        effective_qc2_target = project.kpi_qc2_target
        if scope == "project" and project.kpi_qc2_target:
            active_qc2_count = max(
                1,
                RoleAssignment.objects.filter(
                    project=project, role=Role.QC2, user__is_active=True
                )
                .values("user_id")
                .distinct()
                .count(),
            )
            effective_qc2_target = project.kpi_qc2_target * active_qc2_count

        return Response({
            "kpi": kpi,
            "kpi_target": effective_qc2_target,
            "kpi_summary": _kpi_progress(review_stats["audited_today"] or 0, effective_qc2_target),
            "trend": trend,
            "error_percent_in_job": qc2_cl_metrics["defect_error_rate"],
            "defect_error_rate": qc2_cl_metrics["defect_error_rate"],
            "quality_cl": qc2_cl_metrics["quality_cl"],
            "edge_rate": qc2_cl_metrics["edge_rate"],
            "defect_rate_by_severity": qc2_cl_metrics["defect_rate_by_severity"],
            "quality_gate": quality_gate(
                project,
                qc2_cl_metrics,
                critical_errors_qs=critical_errors_qs,
                latest_sample_ids=latest_sample_ids,
            ),
            "on_time_pct": _pct(on_time_count, on_time_total),
            "on_time_count": on_time_count,
            "on_time_total": on_time_total,
            "audit_speed": _metric(
                None,
                status="pending_definition",
                formula="Chưa có dữ liệu thời gian bắt đầu / kết thúc audit từng job (NS04).",
            ),
            "scope": scope,
            "stats": stats,
            "pass_rate": _pct(stats["passed"], stats["passed"] + stats["rejected"]),
            "qc1_missed_errors": errors.filter(verdict=ErrorVerdict.FAIL).count(),
            "reworked_after_audit": reworked_after_audit,
            "errors_by_category": [{"category": r["category__name"], "count": r["n"]} for r in by_category],
            "errors_by_severity": by_severity,
            "progress_by_batch": [
                {
                    "batch_id": r["audit__batch_id"],
                    "batch": r["audit__batch__name"],
                    "dataset_name": r["audit__batch__dataset__name"],
                    "total": r["total"],
                    "done": r["done"],
                }
                for r in by_batch
            ],
        })

    @staticmethod
    def _window(
        samples: Any, errors: Any, start: datetime, end: datetime, *, inclusive_end: bool = False
    ) -> dict[str, Any]:
        sample_end_q = Q(reviewed_at__lte=end) if inclusive_end else Q(reviewed_at__lt=end)
        err_end_q = Q(created_at__lte=end) if inclusive_end else Q(created_at__lt=end)
        stats = samples.filter(Q(reviewed_at__gte=start) & sample_end_q).aggregate(
            audited=Count("id"),
            passed=Count("id", filter=Q(result=AuditSample.Result.PASS)),
            rejected=Count("id", filter=Q(result=AuditSample.Result.REJECT)),
        )
        stats["pass_rate"] = _pct(stats["passed"], stats["audited"])
        stats["errors"] = errors.filter(Q(created_at__gte=start) & err_end_q).count()
        return stats


def _qc1_queue_stats(
    project: Any,
    jobs: Any,
    user: Any,
    scope: str,
    now: datetime,
    cutoff: datetime,
) -> dict[str, int]:
    pool_q = Q(
        qc1_reviewer__isnull=True,
        status=JobStatus.PENDING_QC1,
        is_locked=False,
        batch__status=DataStatus.ACTIVE,
        dataset__status=DataStatus.ACTIVE,
    )
    if project.escalation_policy == EscalationPolicy.BLOCK:
        pool_q &= Q(is_escalated=False)

    qc1_open = Q(status__in=ACTIVE_QC1_STATUSES)
    if scope == "mine":
        mine_agg = jobs.aggregate(
            assigned=Count("id", filter=qc1_open),
            my_pending=Count("id", filter=Q(status=JobStatus.PENDING_QC1)),
            reviewing=Count("id", filter=Q(status=JobStatus.QC1_REVIEWING)),
            qc1_passed=Count("id", filter=Q(status=JobStatus.QC1_PASSED)),
            overdue=Count("id", filter=qc1_open & Q(deadline__isnull=False, deadline__lt=now)),
            due_soon=Count("id", filter=qc1_open & Q(deadline__isnull=False, deadline__gte=now, deadline__lte=cutoff)),
        )
        pool_pending = _exclude_qc1_four_eyes_conflicts(
            project,
            Job.objects.filter(project=project).filter(_qc1_pool_filter(project, user)),
            user,
        ).count()
        return {
            "assigned": mine_agg["assigned"],
            "pending": mine_agg["my_pending"] + pool_pending,
            "pool_pending": pool_pending,
            "reviewing": mine_agg["reviewing"],
            "qc1_passed": mine_agg["qc1_passed"],
            "overdue": mine_agg["overdue"],
            "due_soon": mine_agg["due_soon"],
        }

    return jobs.aggregate(
        assigned=Count("id", filter=qc1_open & Q(qc1_reviewer__isnull=False)),
        pending=Count("id", filter=Q(status=JobStatus.PENDING_QC1, qc1_reviewer__isnull=False) | pool_q),
        pool_pending=Count("id", filter=pool_q),
        reviewing=Count("id", filter=Q(status=JobStatus.QC1_REVIEWING)),
        qc1_passed=Count("id", filter=Q(status=JobStatus.QC1_PASSED)),
        overdue=Count("id", filter=qc1_open & Q(deadline__isnull=False, deadline__lt=now)),
        due_soon=Count("id", filter=qc1_open & Q(deadline__isnull=False, deadline__gte=now, deadline__lte=cutoff)),
    )


def _qc1_escape_summary(
    project: Any,
    user: Any,
    scope: str,
    since: datetime,
    until: datetime,
) -> tuple[int, int, float | int | None, int, list[dict[str, Any]]]:
    """Compute QC1 escape error metrics and top-20 escape error payloads attributed at sample creation."""
    decided_samples = list(
        AuditSample.objects.filter(
            audit__project=project,
            result__in=[AuditSample.Result.PASS, AuditSample.Result.REJECT],
        )
        .filter(
            Q(reviewed_at__gte=since, reviewed_at__lte=until)
            | Q(reviewed_at__isnull=True, created_at__gte=since, created_at__lte=until)
        )
        .select_related("job")
    )

    err_filter = Q(audit_sample__isnull=True, created_at__gte=since, created_at__lte=until)
    if decided_samples:
        err_filter |= Q(
            audit_sample__isnull=False,
            audit_sample__result__in=[AuditSample.Result.PASS, AuditSample.Result.REJECT],
        ) & (
            Q(audit_sample__reviewed_at__gte=since, audit_sample__reviewed_at__lte=until)
            | Q(
                audit_sample__reviewed_at__isnull=True,
                audit_sample__created_at__gte=since,
                audit_sample__created_at__lte=until,
            )
        )

    qc2_errors_all = list(
        ReviewError.objects.filter(
            job__project=project,
            stage=ReviewStage.QC2,
            is_voided=False,
            verdict=ErrorVerdict.FAIL,
        )
        .filter(err_filter)
        .select_related("job", "job__batch", "audit_sample", "category", "reported_by")
        .order_by("-created_at", "-id")
    )

    candidate_job_ids = {sample.job_id for sample in decided_samples} | {err.job_id for err in qc2_errors_all}
    if not candidate_job_ids:
        return 0, 0, None, 0, []

    qc1_pass_history: dict[int, tuple[list[datetime], list[int | None]]] = {}
    for jid, action, after, passed_at, actor_id, job_qc1_id in (
        ActivityLog.objects.filter(project=project, job_id__in=candidate_job_ids)
        .filter(
            Q(action="qc1.pass", actor_id__isnull=False)
            | Q(action="job.status", after__status__in=[JobStatus.QC1_PASSED, JobStatus.PENDING_QC2])
        )
        .order_by("created_at", "id")
        .values_list("job_id", "action", "after", "created_at", "actor_id", "job__qc1_reviewer_id")
    ):
        if jid is None:
            continue
        is_synced_qc1_pass = isinstance(after, dict) and after.get("event") == "qc1.pass" and actor_id is not None
        resp_id: int | None = actor_id if (action == "qc1.pass" or is_synced_qc1_pass) else job_qc1_id
        times, actors = qc1_pass_history.setdefault(jid, ([], []))
        times.append(passed_at)
        actors.append(resp_id)

    def _matches_scope(job_obj: Job, ref_time: datetime) -> bool:
        hist = qc1_pass_history.get(job_obj.pk)
        if hist:
            times, actors = hist
            idx = bisect_right(times, ref_time) - 1
            if idx < 0:
                return False
            resp_uid = actors[idx]
            return True if scope == "project" else resp_uid == user.id
        # Fallback cho job nhập trực tiếp từ CVAT ở trạng thái QC1_PASSED hoặc fixture đặt sẵn
        if (
            job_obj.status in REACHED_QC2
            or job_obj.first_qc1_result == FirstQc1Result.PASS
            or job_obj.qc1_reviewer_id is not None
        ):
            return True if scope == "project" else job_obj.qc1_reviewer_id == user.id
        return scope == "project"

    audited_job_ids = {sample.job_id for sample in decided_samples if _matches_scope(sample.job, sample.created_at)}
    matched_escape_errors = [
        err
        for err in qc2_errors_all
        if _matches_scope(err.job, err.audit_sample.created_at if err.audit_sample is not None else err.created_at)
    ]

    escaped_job_ids = {err.job_id for err in matched_escape_errors}
    audited_job_ids |= escaped_job_ids
    audited_jobs_count = len(audited_job_ids)
    escaped_jobs_count = len(escaped_job_ids)
    qc1_escape_job_rate = _pct(escaped_jobs_count, audited_jobs_count)
    escape_errors = [
        {
            "id": err.id,
            "job_id": err.job_id,
            "job_name": err.job.name,
            "batch_name": err.job.batch.name,
            "category": err.category.name,
            "severity": err.severity,
            "verdict": err.verdict,
            "frame_number": err.frame_number,
            "cvat_object_id": err.cvat_object_id,
            "is_missing_object": err.is_missing_object,
            "location": err.location,
            "description": err.description,
            "reported_by": UserBriefSerializer(err.reported_by).data if err.reported_by else None,
            "created_at": format_rfc3339_utc(err.created_at),
        }
        for err in matched_escape_errors[:20]
    ]
    return audited_jobs_count, escaped_jobs_count, qc1_escape_job_rate, len(matched_escape_errors), escape_errors


def _qc1_on_time_stats(logs: Any, since: datetime, until: datetime) -> tuple[int, int, float | int | None]:
    qc1_dated: list[tuple[datetime, datetime]] = []
    for log in (
        logs.filter(created_at__gte=since, created_at__lte=until)
        .select_related("job")
        .only("created_at", "after", "job__deadline")
    ):
        dl = _extract_log_deadline(log)
        if dl is not None:
            qc1_dated.append((log.created_at, dl))
    on_time_total = len(qc1_dated)
    on_time_count = sum(1 for created_at, dl in qc1_dated if created_at <= dl)
    return on_time_count, on_time_total, _pct(on_time_count, on_time_total)


def _qc1_trend(logs: Any, qc1_errors: Any, today: Any, trend_days: int, tz: Any) -> list[dict[str, Any]]:
    start = today - timedelta(days=trend_days - 1)
    start_dt = _local_day_start(start)
    daily = {
        r["day"]: r
        for r in logs.filter(created_at__gte=start_dt)
        .annotate(day=TruncDate("created_at", tzinfo=tz))
        .values("day")
        .annotate(reviewed=Count("id"), rejected=Count("id", filter=QC1_REJECT_Q))
    }
    daily_errors = dict(
        qc1_errors.filter(created_at__gte=start_dt)
        .annotate(day=TruncDate("created_at", tzinfo=tz))
        .values("day")
        .annotate(n=Count("id"))
        .values_list("day", "n")
    )
    trend = []
    for i in range(trend_days):
        day = start + timedelta(days=i)
        row = daily.get(day, {})
        trend.append({
            "date": day.isoformat(),
            "reviewed": row.get("reviewed", 0),
            "rejected": row.get("rejected", 0),
            "errors": daily_errors.get(day, 0),
        })
    return trend


@extend_schema(responses={200: OpenApiTypes.OBJECT})
class Qc1SummaryView(ProjectScopedViewMixin, APIView):
    """GET /api/projects/{id}/qc1-summary/?period=day|week|month — dashboard Level 1 QC."""

    required_capabilities = {"*": [Cap.PERFORM_QC1, Cap.VIEW_DASHBOARD]}

    def get(self, request: Any, project_id: Any) -> Response:
        project = self.project
        user = request.user
        scope = "project" if self.has_cap(Cap.VIEW_DASHBOARD) and request.query_params.get("scope") != "mine" else "mine"

        now = timezone.now()
        since, until, prev_start, trend_days = _period_window(request, now=now)
        prev_end = _prev_window_end(since, until, prev_start, request)
        tz = app_timezone()
        today = local_date(now)
        today_start = _local_day_start(today)
        cutoff = now + timedelta(hours=24)

        jobs = Job.objects.filter(project=project)
        logs = ActivityLog.objects.filter(project=project).filter(QC1_DECISION_Q)
        qc1_errors = ReviewError.objects.filter(job__project=project, stage=ReviewStage.QC1, is_voided=False)
        if scope == "mine":
            jobs = jobs.filter(qc1_reviewer=user)
            logs = logs.filter(actor=user)
            qc1_errors = qc1_errors.filter(reported_by=user)

        queue_stats = _qc1_queue_stats(project, jobs, user, scope, now, cutoff)
        # CL06 & CL07: neo thời điểm trên AuditSample.created_at (KHÔNG dùng Audit.created_at),
        # bao gồm cả job qua QC1 qua qc1.pass lẫn job đồng bộ CVAT sang QC1_PASSED / PENDING_QC2,
        # loại bỏ lỗi is_voided=True và verdict=EDGE, đồng bộ giữa qc2_escape_errors và escaped_jobs.
        audited_jobs_count, escaped_jobs_count, qc1_escape_job_rate, qc2_escape_error_count, escape_errors = (
            _qc1_escape_summary(project, user, scope, since, until)
        )

        decision_stats = logs.aggregate(
            passed=Count("id", filter=QC1_PASS_Q),
            rejected=Count("id", filter=QC1_REJECT_Q),
            reviewed_in_period=Count("id", filter=Q(created_at__gte=since, created_at__lte=until)),
            reviewed_today=Count("id", filter=Q(created_at__gte=today_start)),
        )
        stats = {
            **queue_stats,
            "passed": decision_stats["passed"],
            "rejected": decision_stats["rejected"],
            "reviewed_in_period": decision_stats["reviewed_in_period"],
            "reviewed_today": decision_stats["reviewed_today"],
        }

        # DH06 cho QC1: tỷ lệ hoàn tất kiểm QC1 đúng hạn trong kỳ
        on_time_count, on_time_total, on_time_pct = _qc1_on_time_stats(logs, since, until)

        current_win = self._window(logs, qc1_errors, since, until, inclusive_end=True)
        prev_win = self._window(logs, qc1_errors, prev_start, prev_end, inclusive_end=False)
        kpi = {
            "current": current_win,
            "previous": prev_win,
            "comparison": {
                "reviewed": _delta_metrics(current_win["reviewed"], prev_win["reviewed"]),
                "passed": _delta_metrics(current_win["passed"], prev_win["passed"]),
                "rejected": _delta_metrics(current_win["rejected"], prev_win["rejected"]),
                "errors": _delta_metrics(current_win["errors"], prev_win["errors"]),
            },
        }

        by_category = list(qc1_errors.values("category__name").annotate(n=Count("id")).order_by("-n")[:10])
        fpy = _fpy_stats(jobs)

        effective_qc1_target = project.kpi_qc1_target
        if scope == "project" and project.kpi_qc1_target:
            active_qc1_count = max(
                1,
                RoleAssignment.objects.filter(
                    project=project, role=Role.QC1, user__is_active=True
                )
                .values("user_id")
                .distinct()
                .count(),
            )
            effective_qc1_target = project.kpi_qc1_target * active_qc1_count

        return Response({
            "scope": scope,
            "stats": stats,
            "pass_rate": _pct(stats["passed"], stats["passed"] + stats["rejected"]),
            "on_time_pct": on_time_pct,
            "on_time_count": on_time_count,
            "on_time_total": on_time_total,
            "first_pass_yield": _metric(
                fpy["value"],
                formula="Job đạt QC1 ngay lần đầu ÷ tổng job đã có kết quả QC1 lần đầu (CL01)",
                passed=fpy["passed"],
                total=fpy["total"],
            ),
            "kpi": kpi,
            "kpi_summary": _kpi_progress(decision_stats["reviewed_today"] or 0, effective_qc1_target),
            "trend": _qc1_trend(logs, qc1_errors, today, trend_days, tz),
            "qc2_escape_errors": qc2_escape_error_count,
            "qc1_escape_job_rate": qc1_escape_job_rate,
            "escaped_jobs": escaped_jobs_count,
            "escaped_jobs_count": escaped_jobs_count,
            "audited_jobs_count": audited_jobs_count,
            "escape_errors": escape_errors,
            "errors_by_category": [{"category": r["category__name"], "count": r["n"]} for r in by_category],
            "errors_by_severity": _severity_breakdown(qc1_errors),
            "kpi_target": effective_qc1_target,
        })

    @staticmethod
    def _window(
        logs: Any, errors: Any, start: datetime, end: datetime, *, inclusive_end: bool = False
    ) -> dict[str, Any]:
        end_q = Q(created_at__lte=end) if inclusive_end else Q(created_at__lt=end)
        stats = logs.filter(Q(created_at__gte=start) & end_q).aggregate(
            reviewed=Count("id"),
            passed=Count("id", filter=QC1_PASS_Q),
            rejected=Count("id", filter=QC1_REJECT_Q),
        )
        stats["pass_rate"] = _pct(stats["passed"], stats["reviewed"])
        stats["errors"] = errors.filter(Q(created_at__gte=start) & end_q).count()
        return stats
