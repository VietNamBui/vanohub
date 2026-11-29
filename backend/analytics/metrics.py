"""Dashboard & KPI. Tổng hợp dữ liệu từ projects, jobs, quality, teams.

QUY ƯỚC:
- Chỉ số chưa chốt định nghĩa (CL02, CL05, CL11, NS04, DB02/DB03) trả về value=None kèm status="pending_definition".
- Múi giờ nghiệp vụ cắt ngày cố định theo Asia/Ho_Chi_Minh (settings.APP_TIME_ZONE).
"""

from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from django.db.models import (
    Count,
    Exists,
    OuterRef,
    Q,
    Sum,
)
from django.utils import timezone

from accounts.datetime_utils import (
    app_timezone,
    local_date,
    parse_query_date_range,
    parse_rfc3339_datetime,
)
from jobs.models import (
    STAGE_STATUSES,
    DailyOutputRecord,
    FirstQc1Result,
    JobStatus,
)
from projects.models import ActivityLog
from quality.models import AuditSample, ErrorVerdict, ReviewError, ReviewStage, Severity

PERIODS = {"day": 1, "week": 7, "month": 30}
DONE = STAGE_STATUSES["done"]
REACHED_QC2 = [JobStatus.QC1_PASSED, JobStatus.PENDING_QC2, *DONE]
BLOCKING_QC2_STATUSES = [
    JobStatus.PENDING_ANNOTATION,
    JobStatus.ANNOTATING,
    JobStatus.REWORK,
    JobStatus.PENDING_QC1,
    JobStatus.QC1_REVIEWING,
]
ACTIVE_QC1_STATUSES = [JobStatus.PENDING_QC1, JobStatus.QC1_REVIEWING]


def _metric(value: Any, *, status: str = "ok", formula: str = "", **extra: Any) -> dict[str, Any]:
    return {"value": value, "status": status, "formula": formula, **extra}


def _pending_quality_cl() -> dict[str, Any]:
    return _metric(
        None,
        status="pending_definition",
        formula="Chờ định nghĩa phân loại Cuboid Pass / Edge / Fail trên các frame được kiểm (CL11).",
    )


def _pending_defect_error_rate() -> dict[str, Any]:
    return _metric(
        None,
        status="pending_definition",
        formula="Chờ định nghĩa mẫu số cuboid trên các frame được kiểm (CL02).",
    )


def _pending_defect_rate_by_severity() -> dict[str, Any]:
    return _metric(
        None,
        status="pending_definition",
        formula="Chờ định nghĩa mẫu số cuboid theo mức độ trên các frame được kiểm (CL05).",
    )


def _qc2_quality_metrics(samples_qs: Any) -> dict[str, dict[str, Any]]:
    """CL11 (quality_cl), CL02 (defect_error_rate), CL05 (defect_rate_by_severity) từ AuditSample đã kiểm CVAT."""
    checked_rows = list(
        samples_qs.filter(
            result__in=[AuditSample.Result.PASS, AuditSample.Result.REJECT],
            checked_object_count__isnull=False,
            checked_object_count__gt=0,
        ).values("id", "checked_object_count")
    )
    denom = sum(int(r["checked_object_count"] or 0) for r in checked_rows)
    if denom <= 0:
        return {
            "quality_cl": _pending_quality_cl(),
            "defect_error_rate": _pending_defect_error_rate(),
            "defect_rate_by_severity": _pending_defect_rate_by_severity(),
        }

    sample_ids = [r["id"] for r in checked_rows]
    errors = list(ReviewError.objects.filter(audit_sample_id__in=sample_ids, is_voided=False))
    fail_by_sample: dict[int, list[ReviewError]] = defaultdict(list)
    edge_by_sample: dict[int, list[ReviewError]] = defaultdict(list)
    sev_by_sample: dict[str, dict[int, list[ReviewError]]] = {
        Severity.MINOR.value: defaultdict(list),
        Severity.MAJOR.value: defaultdict(list),
        Severity.CRITICAL.value: defaultdict(list),
    }
    for err in errors:
        sid = err.audit_sample_id
        if sid is None:
            continue
        if err.verdict == ErrorVerdict.FAIL:
            fail_by_sample[sid].append(err)
            if err.severity in sev_by_sample:
                sev_by_sample[err.severity][sid].append(err)
        elif err.verdict == ErrorVerdict.EDGE:
            edge_by_sample[sid].append(err)

    fail_existing = 0
    fail_missing = 0
    for errs in fail_by_sample.values():
        ex, ms = _count_unique_error_targets(errs)
        fail_existing += ex
        fail_missing += ms

    edge_existing = 0
    edge_missing = 0
    for errs in edge_by_sample.values():
        ex, ms = _count_unique_error_targets(errs)
        edge_existing += ex
        edge_missing += ms

    gt_denom = denom + fail_missing + edge_missing
    total_fail = fail_existing + fail_missing
    pass_objects = max(0, denom - fail_existing - edge_existing)
    sev_counts: dict[str, int] = {}
    for sev_key, by_sample in sev_by_sample.items():
        sev_total = 0
        for errs in by_sample.values():
            ex, ms = _count_unique_error_targets(errs)
            sev_total += ex + ms
        sev_counts[sev_key] = sev_total

    return {
        "quality_cl": _metric(
            _pct(pass_objects, gt_denom),
            formula="Cuboid đạt ÷ (Cuboid trên các frame đã kiểm CVAT + thiếu sót) × 100% (CL11)",
            passed_objects=pass_objects,
            checked_objects=gt_denom,
        ),
        "defect_error_rate": _metric(
            _pct(total_fail, gt_denom),
            formula="Mục tiêu lỗi FAIL ÷ (Cuboid trên các frame đã kiểm CVAT + thiếu sót) × 100% (CL02)",
            fail_objects=total_fail,
            checked_objects=gt_denom,
        ),
        "defect_rate_by_severity": _metric(
            {
                Severity.MINOR.value: _pct(sev_counts[Severity.MINOR.value], gt_denom),
                Severity.MAJOR.value: _pct(sev_counts[Severity.MAJOR.value], gt_denom),
                Severity.CRITICAL.value: _pct(sev_counts[Severity.CRITICAL.value], gt_denom),
            },
            formula="Mục tiêu lỗi FAIL theo mức độ ÷ (Cuboid trên các frame đã kiểm CVAT + thiếu sót) × 100% (CL05)",
            minor_count=sev_counts[Severity.MINOR.value],
            major_count=sev_counts[Severity.MAJOR.value],
            critical_count=sev_counts[Severity.CRITICAL.value],
            checked_objects=gt_denom,
        ),
    }


def _pct(part: int | float, whole: int | float, digits: int = 1) -> float | None:
    return round(part * 100 / whole, digits) if whole else None


def _format_decimal(value: Decimal | None) -> str | None:
    """Định dạng Decimal nhất quán với DRF DecimalField(max_digits=5, decimal_places=2)."""
    return f"{value:.2f}" if value is not None else None


def _local_day_start(day: date) -> datetime:
    return timezone.make_aware(datetime.combine(day, datetime.min.time()), app_timezone())


def _period_window(request: Any, *, now: datetime | None = None) -> tuple[datetime, datetime, datetime, int]:
    """Trả về (current_start, current_end, prev_start, trend_days).

    Hỗ trợ ?date_from=&date_to= (chuẩn hóa qua parse_query_date_range) hoặc ?period=day|week|month.
    Với ?period=day: cắt từ 00:00:00 theo giờ Việt Nam (Asia/Ho_Chi_Minh).
    """
    current = now or timezone.now()
    custom_start, custom_end = parse_query_date_range(
        request.query_params, from_key="date_from", to_key="date_to"
    )
    if custom_start is not None or custom_end is not None:
        end = custom_end or current
        start = custom_start or (end - timedelta(days=7))
        span = max(end - start, timedelta(days=1))
        trend_days = 30 if span.days >= 30 else 7
        return start, end, start - span, trend_days

    period = request.query_params.get("period", "week")
    if period == "day":
        start = _local_day_start(local_date(current))
        return start, current, start - timedelta(days=1), 7
    days = PERIODS.get(period, 7)
    start = current - timedelta(days=days)
    trend_days = 30 if days >= 30 else 7
    return start, current, start - timedelta(days=days), trend_days


def _delta_metrics(current_val: int | float, previous_val: int | float) -> dict[str, Any]:
    """KPI08 (chênh lệch) & KPI09 (% tăng/giảm, kỳ trước = 0 thì None)."""
    delta = current_val - previous_val
    pct_change = round(delta * 100 / previous_val, 1) if previous_val > 0 else None
    return {"delta": delta, "pct_change": pct_change}


def _kpi_progress(actual: int, target: int | None) -> dict[str, Any]:
    """KPI02 (gộp KPI07) + KPI03 (shortfall) + KPI04 (surplus)."""
    if target:
        return {
            "actual": actual,
            "target": target,
            "achievement_pct": _pct(actual, target),
            "shortfall": max(0, target - actual),
            "surplus": max(0, actual - target),
        }
    return {
        "actual": actual,
        "target": target,
        "achievement_pct": None,
        "shortfall": 0,
        "surplus": 0,
    }


def _reworked_q() -> Q:
    """RW02: job từng bị trả rework (không mất khi PM resolve-escalation đặt lại rework_round=0)."""
    return Q(total_rework_rounds__gt=0) | Q(rework_round__gt=0)


def _count_unique_error_targets(errors: list[ReviewError]) -> tuple[int, int]:
    """Đếm mục tiêu lỗi duy nhất: (existing_cuboid_targets, missing_object_targets)."""
    existing: set[tuple[object, ...]] = set()
    missing: set[tuple[object, ...]] = set()
    for err in errors:
        if err.is_missing_object:
            if err.frame_number is not None:
                missing.add(("missing", err.frame_number, err.category_id))
            else:
                missing.add(("missing_err", err.id))
        elif err.frame_number is not None and err.cvat_object_id is not None:
            existing.add(("obj", err.frame_number, err.cvat_object_id))
        elif err.location and err.location.strip():
            existing.add(("loc", err.location.strip().lower()))
        else:
            existing.add(("err", err.id))
    return len(existing), len(missing)


def _fpy_stats(jobs_qs: Any) -> dict[str, Any]:
    """CL01: FPY tại QC1 theo first_qc1_result bất biến, có fallback an toàn cho dữ liệu cũ / đồng bộ CVAT.

    - Tin tuyệt đối first_qc1_result khi đã ghi ("pass" hoặc "reject").
    - Khi first_qc1_result == "":
      - Nếu có bằng chứng đạt QC1 vòng 0 (AuditSample/QC2 error/qc1.pass vòng 0) và không bị QC1 reject vòng 0
        → tính đạt lần đầu (không đổ oan QC2 reject cũ thành QC1 reject).
      - Nếu bị QC1 reject vòng 0 hoặc từng rework / đang REWORK mà không qua QC1 vòng 0 → tính trượt lần đầu.
      - Nếu đã tới REACHED_QC2 với total_rework_rounds=0 và rework_round=0 và không có QC1 reject vòng 0 → đạt lần đầu.
    """
    passed_r0_evidence = (
        Exists(AuditSample.objects.filter(job_id=OuterRef("pk"), rework_round=0))
        | Exists(ReviewError.objects.filter(job_id=OuterRef("pk"), stage=ReviewStage.QC2, rework_round=0))
        | Exists(ActivityLog.objects.filter(job_id=OuterRef("pk"), action="qc1.pass", after__rework_round=0))
    )
    rejected_r0_at_qc1 = Exists(
        ReviewError.objects.filter(job_id=OuterRef("pk"), stage=ReviewStage.QC1, rework_round=0)
    ) | Exists(
        ActivityLog.objects.filter(job_id=OuterRef("pk"), action="qc1.reject").filter(
            Q(after__rework_round=0) | Q(after__rework_round=1, job__total_rework_rounds__lte=1)
        )
    )

    annotated = jobs_qs.annotate(
        _legacy_r0_passed_qc1=passed_r0_evidence,
        _legacy_r0_rejected_qc1=rejected_r0_at_qc1,
    )
    explicit_pass = Q(first_qc1_result=FirstQc1Result.PASS)
    explicit_reject = Q(first_qc1_result=FirstQc1Result.REJECT)
    fallback_base = Q(first_qc1_result="")
    fallback_pass = fallback_base & (
        (
            Q(status__in=REACHED_QC2, total_rework_rounds=0, rework_round=0)
            & Q(_legacy_r0_rejected_qc1=False)
        )
        | (Q(_legacy_r0_passed_qc1=True) & Q(_legacy_r0_rejected_qc1=False))
    )
    fallback_reject = fallback_base & (
        Q(_legacy_r0_rejected_qc1=True)
        | ((_reworked_q() | Q(status=JobStatus.REWORK)) & Q(_legacy_r0_passed_qc1=False))
    )

    agg = annotated.aggregate(
        passed=Count("id", filter=explicit_pass | fallback_pass),
        total=Count("id", filter=explicit_pass | explicit_reject | fallback_pass | fallback_reject),
    )
    passed = agg["passed"] or 0
    total = agg["total"] or 0
    return {"passed": passed, "total": total, "value": _pct(passed, total)}


def _severity_breakdown(errors_qs: Any) -> dict[str, int]:
    """CL04: phân bố lỗi chưa bị hủy theo mức độ minor / major / critical."""
    counts = dict(errors_qs.values_list("severity").annotate(n=Count("id")))
    return {
        Severity.MINOR.value: counts.get(Severity.MINOR.value, 0),
        Severity.MAJOR.value: counts.get(Severity.MAJOR.value, 0),
        Severity.CRITICAL.value: counts.get(Severity.CRITICAL.value, 0),
    }


def _merged_hours(intervals: list[tuple[datetime, datetime]]) -> float:
    """Hợp nhất các khoảng thời gian làm việc chồng lấn (tránh cộng đúp giờ khi WIP >= 2)."""
    if not intervals:
        return 0.0
    ordered = sorted(intervals, key=lambda pair: pair[0])
    cur_start, cur_end = ordered[0]
    total_secs = 0.0
    for s, e in ordered[1:]:
        if s <= cur_end:
            if e > cur_end:
                cur_end = e
        else:
            total_secs += (cur_end - cur_start).total_seconds()
            cur_start, cur_end = s, e
    total_secs += (cur_end - cur_start).total_seconds()
    return total_secs / 3600.0


def _extract_log_deadline(ev: ActivityLog) -> datetime | None:
    raw_dl = (ev.after or {}).get("deadline")
    if isinstance(raw_dl, str) and raw_dl:
        try:
            return parse_rfc3339_datetime(raw_dl)
        except ValueError:
            pass
    if ev.job is not None:
        return ev.job.deadline
    return None


def _daily_output_breakdown(
    project: Any,
    user: Any,
    start_date: date,
    end_date: date,
) -> dict[str, Any]:
    """Tổng hợp DailyOutputRecord (user__is_active=True) tách rõ first_pass/rework và SUBMIT vs CVAT_SYNC."""
    rows = (
        DailyOutputRecord.objects.filter(
            project=project,
            user=user,
            user__is_active=True,
            work_date__gte=start_date,
            work_date__lte=end_date,
        )
        .values("work_date", "job_id", "is_rework", "source")
        .annotate(total=Sum("object_count"))
    )
    fp_total: dict[date, int] = defaultdict(int)
    rw_total: dict[date, int] = defaultdict(int)
    submitted_total: dict[date, int] = defaultdict(int)
    cvat_sync_total: dict[date, int] = defaultdict(int)
    fp_by_job: dict[date, dict[int, int]] = defaultdict(lambda: defaultdict(int))
    rw_by_job: dict[date, dict[int, int]] = defaultdict(lambda: defaultdict(int))

    for r in rows:
        d: date = r["work_date"]
        jid: int = r["job_id"]
        val = int(r["total"] or 0)
        if r["is_rework"]:
            rw_total[d] += val
            rw_by_job[d][jid] += val
        else:
            fp_total[d] += val
            fp_by_job[d][jid] += val
        if r["source"] == DailyOutputRecord.Source.CVAT_SYNC:
            cvat_sync_total[d] += val
        else:
            submitted_total[d] += val

    return {
        "fp_total": fp_total,
        "rw_total": rw_total,
        "submitted_total": submitted_total,
        "cvat_sync_total": cvat_sync_total,
        "fp_by_job": fp_by_job,
        "rw_by_job": rw_by_job,
    }
