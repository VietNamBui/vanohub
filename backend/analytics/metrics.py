"""Dashboard & KPI. Tổng hợp dữ liệu từ projects, jobs, quality, teams.

QUY ƯỚC:
- CL02, CL05, CL11 trả về giá trị thực khi đã đồng bộ `AuditSample.checked_object_count` (chỉ fallback `value=None`, `status="pending_definition"` trước khi đồng bộ); NS04, DB02/DB03 chưa chốt định nghĩa nên trả về `value=None` kèm `status="pending_definition"`.
- Múi giờ nghiệp vụ cắt ngày cố định theo Asia/Ho_Chi_Minh (settings.APP_TIME_ZONE).
"""

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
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

QC1_PASS_Q = Q(action="qc1.pass") | Q(action="job.status", after__event="qc1.pass")
QC1_REJECT_Q = Q(action="qc1.reject") | Q(action="job.status", after__event="qc1.reject")
QC1_DECISION_Q = QC1_PASS_Q | QC1_REJECT_Q

_SEVERITY_RANK = {
    Severity.MINOR.value: 1,
    Severity.MAJOR.value: 2,
    Severity.CRITICAL.value: 3,
}


def _metric(value: Any, *, status: str = "ok", formula: str = "", **extra: Any) -> dict[str, Any]:
    return {"value": value, "status": status, "formula": formula, **extra}


def _pending_quality_cl(**extra: Any) -> dict[str, Any]:
    return _metric(
        None,
        status="pending_definition",
        formula="Chờ định nghĩa phân loại Cuboid Pass / Edge / Fail trên các frame được kiểm (CL11).",
        **extra,
    )


def _pending_defect_error_rate(**extra: Any) -> dict[str, Any]:
    return _metric(
        None,
        status="pending_definition",
        formula="Chờ định nghĩa mẫu số cuboid trên các frame được kiểm (CL02).",
        **extra,
    )


def _pending_defect_rate_by_severity(**extra: Any) -> dict[str, Any]:
    return _metric(
        None,
        status="pending_definition",
        formula="Chờ định nghĩa mẫu số cuboid theo mức độ trên các frame được kiểm (CL05).",
        **extra,
    )


def _pending_edge_rate(**extra: Any) -> dict[str, Any]:
    return _metric(
        None,
        status="pending_definition",
        formula="Chờ dữ liệu cuboid đã kiểm (Edge %).",
        **extra,
    )


@dataclass(frozen=True, slots=True)
class _ErrorTargetRow:
    """Bản ghi gọn thay thế ReviewError khi tính CL02/CL05/CL11 từ .values()."""

    id: int | None
    verdict: str
    severity: str
    is_missing_object: bool
    frame_number: int | None
    category_id: int | None
    cvat_object_id: int | None
    location: str
    job_issue_id: int | None = None
    cvat_issue_id: int | None = None


def _error_target_key(err: ReviewError | _ErrorTargetRow) -> tuple[bool, tuple[object, ...]]:
    """Chuẩn hóa định danh mục tiêu lỗi trong 1 AuditSample: (is_missing, unique_key)."""
    if err.is_missing_object:
        if err.job_issue_id is not None or err.cvat_issue_id is not None:
            issue_key = err.job_issue_id if err.job_issue_id is not None else err.cvat_issue_id
            return True, ("missing_issue", issue_key)
        if err.frame_number is not None:
            return True, ("missing", err.frame_number, err.category_id)
        return True, ("missing_err", err.id)
    if err.frame_number is not None and err.cvat_object_id is not None:
        return False, ("obj", err.frame_number, err.cvat_object_id)
    if err.location and err.location.strip():
        return False, ("loc", err.location.strip().lower())
    return False, ("err", err.id)


def _aggregate_sample_targets(errors: Sequence[ReviewError | _ErrorTargetRow]) -> dict[str, Any]:
    """Tổng hợp mục tiêu lỗi duy nhất trong 1 AuditSample.

    - Nếu cùng mục tiêu có cả FAIL và EDGE, FAIL ghi đè EDGE.
    - CL05: mỗi mục tiêu FAIL chỉ tính 1 lần theo mức độ nghiêm trọng cao nhất.
    """
    target_verdict: dict[tuple[bool, tuple[object, ...]], str] = {}
    fail_max_severity: dict[tuple[bool, tuple[object, ...]], str] = {}

    for err in errors:
        if err.verdict not in (ErrorVerdict.FAIL, ErrorVerdict.EDGE):
            continue
        tkey = _error_target_key(err)
        if err.verdict == ErrorVerdict.FAIL:
            target_verdict[tkey] = ErrorVerdict.FAIL
            prev = fail_max_severity.get(tkey)
            if prev is None or _SEVERITY_RANK.get(err.severity, 0) > _SEVERITY_RANK.get(prev, 0):
                fail_max_severity[tkey] = err.severity
        elif tkey not in target_verdict:
            target_verdict[tkey] = ErrorVerdict.EDGE

    fail_missing = sum(1 for (is_ms, _), v in target_verdict.items() if v == ErrorVerdict.FAIL and is_ms)
    fail_total = sum(1 for v in target_verdict.values() if v == ErrorVerdict.FAIL)
    edge_missing = sum(1 for (is_ms, _), v in target_verdict.items() if v == ErrorVerdict.EDGE and is_ms)
    edge_total = sum(1 for v in target_verdict.values() if v == ErrorVerdict.EDGE)
    sev_counts = {
        Severity.MINOR.value: 0,
        Severity.MAJOR.value: 0,
        Severity.CRITICAL.value: 0,
    }
    for sev in fail_max_severity.values():
        if sev in sev_counts:
            sev_counts[sev] += 1

    return {
        "fail_total": fail_total,
        "fail_missing": fail_missing,
        "edge_total": edge_total,
        "edge_missing": edge_missing,
        "sev_counts": sev_counts,
    }


def _pending_qc2_quality_metrics(*, measured_samples: int = 0, total_decided_samples: int = 0) -> dict[str, dict[str, Any]]:
    coverage = {
        "measured_samples": measured_samples,
        "total_decided_samples": max(measured_samples, total_decided_samples),
    }
    return {
        "quality_cl": _pending_quality_cl(**coverage),
        "edge_rate": _pending_edge_rate(**coverage),
        "defect_error_rate": _pending_defect_error_rate(**coverage),
        "defect_rate_by_severity": _pending_defect_rate_by_severity(**coverage),
    }


def _latest_decided_sample_ids(samples_qs: Any) -> list[int]:
    """Trả về id mẫu QC2 đã chốt (PASS/REJECT) mới nhất cho mỗi job trong samples_qs."""
    return [
        int(sid)
        for sid in (
            samples_qs.filter(result__in=[AuditSample.Result.PASS, AuditSample.Result.REJECT])
            .order_by("job_id", "-id")
            .distinct("job_id")
            .values_list("id", flat=True)
        )
    ]


def _build_qc2_quality_metrics(
    checked_rows: list[dict[str, Any]],
    errors_by_sample: Mapping[int, Sequence[ReviewError | _ErrorTargetRow]],
    *,
    total_decided_samples: int | None = None,
) -> dict[str, dict[str, Any]]:
    """Tính CL11, edge_rate, CL02, CL05 từ danh sách AuditSample đã kiểm và ReviewError tương ứng."""
    measured_samples = len(checked_rows)
    resolved_total_samples = (
        max(measured_samples, total_decided_samples) if total_decided_samples is not None else measured_samples
    )
    if not checked_rows:
        return _pending_qc2_quality_metrics(
            measured_samples=0,
            total_decided_samples=resolved_total_samples,
        )

    denom = sum(int(r["checked_object_count"] or 0) for r in checked_rows)
    total_fail = fail_missing = total_edge = edge_missing = 0
    sev_counts = {
        Severity.MINOR.value: 0,
        Severity.MAJOR.value: 0,
        Severity.CRITICAL.value: 0,
    }
    for row in checked_rows:
        errs = errors_by_sample.get(int(row["id"]))
        if not errs:
            continue
        agg = _aggregate_sample_targets(errs)
        total_fail += agg["fail_total"]
        fail_missing += agg["fail_missing"]
        total_edge += agg["edge_total"]
        edge_missing += agg["edge_missing"]
        for sev_key, cnt in agg["sev_counts"].items():
            sev_counts[sev_key] += cnt

    gt_denom = denom + fail_missing + edge_missing
    if gt_denom <= 0:
        evidence_overflow = bool(total_fail + total_edge > 0)
        empty_measured_population = bool(total_fail == 0 and total_edge == 0)
        return {
            "quality_cl": _metric(
                None,
                status="pending_definition",
                formula="Chờ định nghĩa phân loại Cuboid Pass / Edge / Fail trên các frame được kiểm (CL11).",
                passed_objects=0,
                edge_objects=total_edge,
                fail_objects=total_fail,
                checked_objects=0,
                evidence_overflow=evidence_overflow,
                empty_measured_population=empty_measured_population,
                measured_samples=measured_samples,
                total_decided_samples=resolved_total_samples,
            ),
            "edge_rate": _metric(
                None,
                status="pending_definition",
                formula="Chờ dữ liệu cuboid đã kiểm (Edge %).",
                edge_objects=total_edge,
                checked_objects=0,
                evidence_overflow=evidence_overflow,
                empty_measured_population=empty_measured_population,
                measured_samples=measured_samples,
                total_decided_samples=resolved_total_samples,
            ),
            "defect_error_rate": _metric(
                None,
                status="pending_definition",
                formula="Chờ định nghĩa mẫu số cuboid trên các frame được kiểm (CL02).",
                fail_objects=total_fail,
                checked_objects=0,
                evidence_overflow=evidence_overflow,
                empty_measured_population=empty_measured_population,
                measured_samples=measured_samples,
                total_decided_samples=resolved_total_samples,
            ),
            "defect_rate_by_severity": _metric(
                None,
                status="pending_definition",
                formula="Chờ định nghĩa mẫu số cuboid theo mức độ trên các frame được kiểm (CL05).",
                minor_count=sev_counts[Severity.MINOR.value],
                major_count=sev_counts[Severity.MAJOR.value],
                critical_count=sev_counts[Severity.CRITICAL.value],
                checked_objects=0,
                evidence_overflow=evidence_overflow,
                empty_measured_population=empty_measured_population,
                measured_samples=measured_samples,
                total_decided_samples=resolved_total_samples,
            ),
        }

    pass_objects = max(0, gt_denom - total_fail - total_edge)
    evidence_overflow = bool(total_fail + total_edge > gt_denom)

    return {
        "quality_cl": _metric(
            _clamp_pct(_pct(gt_denom - total_fail, gt_denom)),
            formula="(Pass + Edge) ÷ (Cuboid trên các frame đã kiểm CVAT + thiếu sót) × 100% (CL11)",
            passed_objects=pass_objects,
            edge_objects=total_edge,
            fail_objects=total_fail,
            checked_objects=gt_denom,
            evidence_overflow=evidence_overflow,
            measured_samples=measured_samples,
            total_decided_samples=resolved_total_samples,
        ),
        "edge_rate": _metric(
            _clamp_pct(_pct(total_edge, gt_denom)),
            formula="Mục tiêu EDGE ÷ (Cuboid trên các frame đã kiểm CVAT + thiếu sót) × 100%",
            edge_objects=total_edge,
            checked_objects=gt_denom,
            evidence_overflow=evidence_overflow,
            measured_samples=measured_samples,
            total_decided_samples=resolved_total_samples,
        ),
        "defect_error_rate": _metric(
            _clamp_pct(_pct(total_fail, gt_denom)),
            formula="Mục tiêu lỗi FAIL ÷ (Cuboid trên các frame đã kiểm CVAT + thiếu sót) × 100% (CL02)",
            fail_objects=total_fail,
            checked_objects=gt_denom,
            evidence_overflow=evidence_overflow,
            measured_samples=measured_samples,
            total_decided_samples=resolved_total_samples,
        ),
        "defect_rate_by_severity": _metric(
            {
                Severity.MINOR.value: _clamp_pct(_pct(sev_counts[Severity.MINOR.value], gt_denom)),
                Severity.MAJOR.value: _clamp_pct(_pct(sev_counts[Severity.MAJOR.value], gt_denom)),
                Severity.CRITICAL.value: _clamp_pct(_pct(sev_counts[Severity.CRITICAL.value], gt_denom)),
            },
            formula="Mục tiêu lỗi FAIL theo mức độ ÷ (Cuboid trên các frame đã kiểm CVAT + thiếu sót) × 100% (CL05)",
            minor_count=sev_counts[Severity.MINOR.value],
            major_count=sev_counts[Severity.MAJOR.value],
            critical_count=sev_counts[Severity.CRITICAL.value],
            checked_objects=gt_denom,
            evidence_overflow=evidence_overflow,
            measured_samples=measured_samples,
            total_decided_samples=resolved_total_samples,
        ),
    }


def _qc2_quality_metrics_for_sample_ids(sample_ids: list[int]) -> dict[str, dict[str, Any]]:
    """CL11, edge_rate, CL02, CL05 từ danh sách id AuditSample đã chốt mới nhất mỗi job."""
    total_decided = len(sample_ids)
    if not sample_ids:
        return _pending_qc2_quality_metrics(measured_samples=0, total_decided_samples=0)

    checked_rows = list(
        AuditSample.objects.filter(
            pk__in=sample_ids,
            checked_object_count__isnull=False,
            checked_object_count__gte=0,
        ).values("id", "checked_object_count")
    )
    if not checked_rows:
        return _pending_qc2_quality_metrics(measured_samples=0, total_decided_samples=total_decided)

    checked_ids = [int(r["id"]) for r in checked_rows]
    errors_by_sample: dict[int, list[_ErrorTargetRow]] = defaultdict(list)
    for row in ReviewError.objects.filter(audit_sample_id__in=checked_ids, is_voided=False).values(
        "id",
        "audit_sample_id",
        "verdict",
        "severity",
        "is_missing_object",
        "frame_number",
        "category_id",
        "cvat_object_id",
        "location",
        "job_issue_id",
        "cvat_issue_id",
    ):
        sid = row["audit_sample_id"]
        if sid is not None:
            errors_by_sample[int(sid)].append(
                _ErrorTargetRow(
                    id=row["id"],
                    verdict=row["verdict"],
                    severity=row["severity"],
                    is_missing_object=bool(row["is_missing_object"]),
                    frame_number=row["frame_number"],
                    category_id=row["category_id"],
                    cvat_object_id=row["cvat_object_id"],
                    location=row["location"] or "",
                    job_issue_id=row["job_issue_id"],
                    cvat_issue_id=row["cvat_issue_id"],
                )
            )

    return _build_qc2_quality_metrics(checked_rows, errors_by_sample, total_decided_samples=total_decided)


def _qc2_quality_metrics(
    samples_qs: Any,
    *,
    latest_sample_ids: list[int] | None = None,
) -> dict[str, dict[str, Any]]:
    """CL11 (quality_cl), edge_rate, CL02 (defect_error_rate), CL05 (defect_rate_by_severity) trên mẫu QC2 mới nhất mỗi job."""
    latest_ids = _latest_decided_sample_ids(samples_qs) if latest_sample_ids is None else latest_sample_ids
    return _qc2_quality_metrics_for_sample_ids(latest_ids)


def _pct(part: int | float, whole: int | float, digits: int = 1) -> float | None:
    return round(part * 100 / whole, digits) if whole else None


def _clamp_pct(value: float | None) -> float | None:
    if value is None:
        return None
    return max(0.0, min(100.0, value))


def _output_date_bounds(since: datetime, until: datetime, request: Any = None) -> tuple[date, date]:
    """Chuẩn hóa cặp ngày (start_date, end_date) bao gồm 2 đầu mút cho truy vấn DailyOutputRecord.work_date."""
    end_day = local_date(until)
    params = getattr(request, "query_params", {}) if request is not None else {}
    if params.get("date_from") or params.get("date_to"):
        return local_date(since), end_day
    period = str(params.get("period") or "week")
    if period == "day":
        return end_day, end_day
    days = PERIODS.get(period, 7)
    return end_day - timedelta(days=days - 1), end_day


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


def _prev_window_end(since: datetime, until: datetime, prev_start: datetime, request: Any) -> datetime:
    """Mốc kết thúc cửa sổ kỳ trước: khớp theo giờ trong ngày (pace-matched) khi ?period=day."""
    params = getattr(request, "query_params", {}) if request is not None else {}
    if not params.get("date_from") and not params.get("date_to") and params.get("period") == "day":
        elapsed = max(until - since, timedelta(0))
        return min(prev_start + elapsed, since)
    return since


def _delta_metrics(current_val: int | float, previous_val: int | float) -> dict[str, Any]:
    """KPI08 (chênh lệch) & KPI09 (% tăng/giảm, kỳ trước = 0 thì None)."""
    delta = current_val - previous_val
    pct_change = round(delta * 100 / previous_val, 1) if previous_val > 0 else None
    return {"delta": delta, "pct_change": pct_change}


def _kpi_progress(actual: int, target: int | None) -> dict[str, Any]:
    """KPI02 (gộp KPI07) + KPI03 (shortfall) + KPI04 (surplus)."""
    if target and target > 0:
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
        "shortfall": None,
        "surplus": None,
    }


def _reworked_q() -> Q:
    """RW02: job từng bị trả rework (không mất khi PM resolve-escalation đặt lại rework_round=0)."""
    return Q(total_rework_rounds__gt=0) | Q(rework_round__gt=0)


def _count_unique_error_targets(errors: Iterable[ReviewError | _ErrorTargetRow]) -> tuple[int, int]:
    """Đếm mục tiêu lỗi duy nhất: (existing_cuboid_targets, missing_object_targets)."""
    existing: set[tuple[object, ...]] = set()
    missing: set[tuple[object, ...]] = set()
    for err in errors:
        is_missing, key = _error_target_key(err)
        if is_missing:
            missing.add(key)
        else:
            existing.add(key)
    return len(existing), len(missing)


def _annotate_fpy_flags(jobs_qs: Any) -> tuple[Any, Q, Q]:
    """Chú thích các cờ FPY vòng đầu (CL01) dùng chung cho _fpy_stats và dashboard cá nhân Annotator."""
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
    has_qc1_reject_evidence = Exists(
        ReviewError.objects.filter(job_id=OuterRef("pk"), stage=ReviewStage.QC1)
    ) | Exists(
        ActivityLog.objects.filter(job_id=OuterRef("pk")).filter(
            QC1_REJECT_Q
            | Q(
                action="job.status",
                before__status__in=[JobStatus.PENDING_QC1, JobStatus.QC1_REVIEWING],
                after__status=JobStatus.REWORK,
            )
        )
    )
    pre_qc1_annotating_rejected = (
        Exists(
            ActivityLog.objects.filter(
                job_id=OuterRef("pk"),
                action="job.status",
                before__status=JobStatus.ANNOTATING,
                after__status=JobStatus.REWORK,
            )
        )
        | Exists(
            ActivityLog.objects.filter(
                job_id=OuterRef("pk"),
                action="job.import",
                after__status=JobStatus.REWORK,
                after__cvat_stage="annotation",
            )
        )
        | Q(status=JobStatus.REWORK, cvat_stage="annotation", cvat_state="rejected")
    ) & ~has_qc1_reject_evidence
    passed_qc1_any_round = (
        Q(status__in=REACHED_QC2)
        | Exists(AuditSample.objects.filter(job_id=OuterRef("pk")))
        | Exists(ReviewError.objects.filter(job_id=OuterRef("pk"), stage=ReviewStage.QC2))
        | Exists(ActivityLog.objects.filter(job_id=OuterRef("pk")).filter(QC1_PASS_Q))
        | Exists(
            ActivityLog.objects.filter(
                job_id=OuterRef("pk"),
                action="job.status",
                before__status__in=ACTIVE_QC1_STATUSES,
                after__status__in=REACHED_QC2,
            )
        )
    )

    annotated = jobs_qs.annotate(
        _legacy_r0_passed_qc1=passed_r0_evidence,
        _legacy_r0_rejected_qc1=rejected_r0_at_qc1,
        _pre_qc1_annotating_rejected=pre_qc1_annotating_rejected,
        _passed_qc1_any_round=passed_qc1_any_round,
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
        | (Q(_pre_qc1_annotating_rejected=True) & Q(_passed_qc1_any_round=True))
    )
    fallback_reject = fallback_base & (
        Q(_legacy_r0_rejected_qc1=True)
        | (
            (_reworked_q() | Q(status=JobStatus.REWORK))
            & Q(_legacy_r0_passed_qc1=False)
            & Q(_pre_qc1_annotating_rejected=False)
        )
    )
    pass_q = explicit_pass | fallback_pass
    decided_q = explicit_pass | explicit_reject | fallback_pass | fallback_reject
    return annotated, pass_q, decided_q


def _fpy_stats(jobs_qs: Any) -> dict[str, Any]:
    """CL01: FPY tại QC1 theo first_qc1_result bất biến, có fallback an toàn cho dữ liệu cũ / đồng bộ CVAT.

    - Tin tuyệt đối first_qc1_result khi đã ghi ("pass" hoặc "reject").
    - Khi first_qc1_result == "":
      - Nếu có bằng chứng đạt QC1 vòng 0 (AuditSample/QC2 error/qc1.pass vòng 0) và không bị QC1 reject vòng 0
        → tính đạt lần đầu (không đổ oan QC2 reject cũ thành QC1 reject).
      - Nếu job chỉ từng bị trả sửa trước QC1 (`annotation/rejected` qua chuyển trạng thái hoặc import) và chưa từng
        bị QC1 reject: khi chưa qua QC1 thì loại khỏi mẫu số; khi đã vượt qua lần kiểm QC1 đầu → tính đạt lần đầu.
      - Nếu bị QC1 reject vòng 0 hoặc từng rework / đang REWORK mà không qua QC1 vòng 0 (trừ nhánh
        CVAT annotation/rejected trước khi vào QC1) → tính trượt lần đầu.
      - Nếu đã tới REACHED_QC2 với total_rework_rounds=0 và rework_round=0 và không có QC1 reject vòng 0 → đạt lần đầu.
    """
    annotated, pass_q, decided_q = _annotate_fpy_flags(jobs_qs)
    agg = annotated.aggregate(
        passed=Count("id", filter=pass_q),
        total=Count("id", filter=decided_q),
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
