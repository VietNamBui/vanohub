"""Các hàm tính KPI nâng cao (KPI05/06/11, RW05/06, NS07/08, CL12/CL13, DB01) không cần migration."""

from bisect import bisect_right
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from statistics import mean, median
from typing import Any

from django.db.models import Count, Exists, F, OuterRef, Q, Sum
from django.db.models.functions import Greatest

from accounts.datetime_utils import app_timezone, format_rfc3339_utc, local_date
from accounts.models import Role, RoleAssignment, User
from accounts.serializers import UserBriefSerializer
from cvat_integration.models import CvatAssigneeOutbox
from jobs.models import DailyOutputRecord, Job, JobStatus
from projects.models import ActivityLog, Project
from quality.models import AuditSample, ReviewError, Severity

from .metrics import (
    DONE,
    QC1_DECISION_Q,
    _build_qc2_quality_metrics,
    _ErrorTargetRow,
    _format_decimal,
    _latest_decided_sample_ids,
    _metric,
    _output_date_bounds,
    _pct,
    _qc2_quality_metrics_for_sample_ids,
    _reworked_q,
)

PERIOD_WORKDAYS = {"day": 1, "week": 6, "month": 26}

_TIMING_ACTIONS = (
    "job.import",
    "job.assign",
    "job.status",
    "qc1.start",
    "qc1.pass",
    "qc1.reject",
    "qc2.pass",
    "qc2.reject",
)
_REWORK_CYCLE_ACTIONS = ("qc1.reject", "qc2.reject", "job.status")


def _count_workdays(start_day: date, end_day: date) -> int:
    """Đếm số ngày làm việc (Thứ 2 – Thứ 7) trong khoảng [start_day, end_day], tối thiểu 1."""
    if end_day < start_day:
        return 1
    total_days = (end_day - start_day).days + 1
    full_weeks, rem = divmod(total_days, 7)
    workdays = full_weeks * 6
    start_wd = start_day.weekday()
    for offset in range(rem):
        if (start_wd + offset) % 7 != 6:
            workdays += 1
    return max(1, workdays)


def period_workdays(request: Any, since: datetime, until: datetime) -> int:
    """Số ngày làm việc quy đổi cho cửa sổ thống kê (Mon–Sat)."""
    params = getattr(request, "query_params", {})
    if params.get("date_from") or params.get("date_to"):
        return _count_workdays(local_date(since), local_date(until))
    return PERIOD_WORKDAYS.get(str(params.get("period", "week")), 6)


def _fetch_role_outputs(
    project: Project,
    role_users: dict[str, set[int]],
    since: datetime,
    until: datetime,
    request: Any = None,
) -> dict[str, dict[int, int]]:
    """Truy vấn sản lượng thực tế theo từng vai trò bằng query gộp (không N+1)."""
    outputs: dict[str, dict[int, int]] = {}
    ann_ids = role_users.get(Role.ANNOTATOR, set())
    if ann_ids:
        start_day, end_day = _output_date_bounds(since, until, request)
        outputs[Role.ANNOTATOR] = {
            int(r["user_id"]): int(r["total"] or 0)
            for r in DailyOutputRecord.objects.filter(
                project=project,
                user_id__in=ann_ids,
                work_date__gte=start_day,
                work_date__lte=end_day,
            )
            .values("user_id")
            .annotate(total=Sum("object_count"))
        }

    qc1_ids = role_users.get(Role.QC1, set())
    if qc1_ids:
        outputs[Role.QC1] = {
            int(r["actor_id"]): int(r["total"] or 0)
            for r in ActivityLog.objects.filter(
                project=project,
                actor_id__in=qc1_ids,
                created_at__gte=since,
                created_at__lte=until,
            )
            .filter(QC1_DECISION_Q)
            .values("actor_id")
            .annotate(total=Count("id"))
        }

    qc2_ids = role_users.get(Role.QC2, set())
    if qc2_ids:
        outputs[Role.QC2] = {
            int(r["reviewed_by_id"]): int(r["total"] or 0)
            for r in AuditSample.objects.filter(
                audit__project=project,
                result__in=[AuditSample.Result.PASS, AuditSample.Result.REJECT],
                reviewed_by_id__in=qc2_ids,
                reviewed_at__gte=since,
                reviewed_at__lte=until,
            )
            .values("reviewed_by_id")
            .annotate(total=Count("id"))
        }
    return outputs


def _build_under_threshold_members(
    under_raw: list[tuple[int, str, int, int, float | None]],
) -> list[dict[str, Any]]:
    if not under_raw:
        return []
    users_by_id = User.objects.in_bulk([item[0] for item in under_raw])
    under_members = []
    for uid, role_val, actual, target, pct in under_raw:
        user_obj = users_by_id.get(uid)
        if user_obj is None:
            continue
        under_members.append({
            "user": UserBriefSerializer(user_obj).data,
            "role": role_val,
            "actual": actual,
            "target": target,
            "achievement_pct": pct,
        })
    under_members.sort(
        key=lambda item: (
            item["achievement_pct"] if item["achievement_pct"] is not None else -1.0,
            item["user"]["username"],
            item["role"],
        )
    )
    return under_members[:20]


def member_kpi(
    project: Project,
    since: datetime,
    until: datetime,
    workdays: int,
    request: Any = None,
) -> dict[str, Any]:
    """KPI05 (đạt KPI), KPI06 (dưới ngưỡng 50%) và KPI11 (chỉ tiêu theo vai trò)."""
    configured: dict[str, int] = {}
    role_targets = (
        (Role.ANNOTATOR, project.kpi_annotation_target),
        (Role.QC1, project.kpi_qc1_target),
        (Role.QC2, project.kpi_qc2_target),
    )
    for role_val, daily_target in role_targets:
        if daily_target:
            configured[role_val] = int(daily_target)

    if not configured:
        return {
            "kpi_compliance_rate": _metric(
                None,
                status="pending_definition",
                formula="Chưa đặt chỉ tiêu KPI theo vai trò (KPI05)",
            ),
            "under_threshold_rate": _metric(
                None,
                status="pending_definition",
                formula="Chưa đặt chỉ tiêu KPI theo vai trò (KPI06)",
            ),
            "under_threshold_members": [],
            "kpi_targets": {"workdays": workdays},
        }

    # Chỉ tính thành viên được gán vai trò trực tiếp (không suy diễn PM -> QC2).
    role_users: dict[str, set[int]] = defaultdict(set)
    for role_val, uid in RoleAssignment.objects.filter(
        project=project, role__in=list(configured.keys()), user__is_active=True
    ).values_list("role", "user_id"):
        role_users[role_val].add(uid)

    outputs = _fetch_role_outputs(project, role_users, since, until, request=request)

    user_all_met: dict[int, bool] = {}
    user_any_under: dict[int, bool] = {}
    compliance_by_role: dict[str, dict[str, Any]] = {}
    under_by_role: dict[str, dict[str, Any]] = {}
    kpi_targets: dict[str, Any] = {"workdays": workdays}
    under_raw: list[tuple[int, str, int, int, float | None]] = []

    for role_val, daily_target in configured.items():
        uids = role_users.get(role_val, set())
        role_out = outputs.get(role_val, {})
        target = daily_target * workdays
        role_eval = len(uids)
        role_met = role_under = actual_total = 0

        for uid in uids:
            actual = role_out.get(uid, 0)
            actual_total += actual
            is_met = actual >= target
            is_under = actual * 100 < target * 50
            if is_met:
                role_met += 1
            if is_under:
                role_under += 1
                under_raw.append((uid, role_val, actual, target, _pct(actual, target)))
            user_all_met[uid] = user_all_met.get(uid, True) and is_met
            user_any_under[uid] = user_any_under.get(uid, False) or is_under

        compliance_by_role[role_val] = {
            "evaluated": role_eval,
            "met": role_met,
            "rate": _pct(role_met, role_eval),
        }
        under_by_role[role_val] = {
            "evaluated": role_eval,
            "under": role_under,
            "rate": _pct(role_under, role_eval),
        }
        target_total = target * role_eval
        kpi_targets[role_val] = {
            "daily_target": daily_target,
            "members": role_eval,
            "target_total": target_total,
            "actual_total": actual_total,
            "achievement_pct": _pct(actual_total, target_total),
        }

    evaluated = len(user_all_met)
    met = sum(1 for ok in user_all_met.values() if ok)
    under = sum(1 for flagged in user_any_under.values() if flagged)
    under_members = _build_under_threshold_members(under_raw)

    return {
        "kpi_compliance_rate": _metric(
            _pct(met, evaluated),
            formula="Thành viên đạt chỉ tiêu ÷ thành viên được đánh giá × 100% (KPI05)",
            met=met,
            evaluated=evaluated,
            workdays=workdays,
            by_role=compliance_by_role,
        ),
        "under_threshold_rate": _metric(
            _pct(under, evaluated),
            formula="Thành viên dưới 50% chỉ tiêu ÷ thành viên được đánh giá × 100% (KPI06)",
            threshold_pct=50,
            under=under,
            evaluated=evaluated,
            workdays=workdays,
            by_role=under_by_role,
        ),
        "under_threshold_members": under_members,
        "kpi_targets": kpi_targets,
    }


def _stats(hours: list[float]) -> dict[str, Any]:
    if not hours:
        return {"median_hours": None, "mean_hours": None, "count": 0}
    return {
        "median_hours": round(float(median(hours)), 1),
        "mean_hours": round(float(mean(hours)), 1),
        "count": len(hours),
    }


def _classify_log_event(action: str, after: dict[str, Any]) -> dict[str, bool]:
    """Phân loại 1 dòng ActivityLog theo các mốc quy trình (1 event có thể khớp nhiều mốc)."""
    status = after.get("status")
    event = after.get("event")
    return {
        "assign": action in ("job.import", "job.assign") and bool(after.get("annotator")),
        "rework": action in ("qc1.reject", "qc2.reject") or (action == "job.status" and status == JobStatus.REWORK),
        "submit": action == "job.status" and status == JobStatus.PENDING_QC1,
        "qc1_pickup": action in ("qc1.start", "qc1.pass", "qc1.reject")
        or (action == "job.status" and event in ("qc1.pass", "qc1.reject")),
        "qc1_passed": action == "qc1.pass"
        or (action == "job.status" and status in (JobStatus.QC1_PASSED, JobStatus.PENDING_QC2)),
        "approved": action == "qc2.pass",
    }


def _record_rework_submit(
    row: dict[str, Any],
    open_rework_at: datetime | None,
    in_window: bool,
    submit_actor_id: int | None,
    rework_entries: list[tuple[datetime, float]],
) -> None:
    if open_rework_at is not None and in_window and (submit_actor_id is None or row["actor_id"] == submit_actor_id):
        ts: datetime = row["created_at"]
        rework_entries.append((ts, max(0.0, (ts - open_rework_at).total_seconds() / 3600.0)))


def _process_job_events(
    job_id: int,
    rows: list[dict[str, Any]],
    since: datetime,
    until: datetime,
    submit_actor_id: int | None,
) -> dict[str, Any]:
    """Quét tuyến tính các sự kiện của 1 job để tính RW05, NS07 (anno→qc1), NS08 và mốc QC1 passed."""
    first_assign_at: datetime | None = None
    open_rework_at: datetime | None = None
    open_submit_at: datetime | None = None
    qc1_passed_times: list[datetime] = []
    rework_entries: list[tuple[datetime, float]] = []
    ann_to_qc1_hours: list[float] = []
    e2e_hours: list[float] = []

    for row in rows:
        raw_after = row["after"]
        after: dict[str, Any] = raw_after if isinstance(raw_after, dict) else {}
        flags = _classify_log_event(row["action"], after)
        ts: datetime = row["created_at"]
        in_window = since <= ts <= until

        if flags["assign"] and first_assign_at is None:
            first_assign_at = ts
        if flags["qc1_pickup"] and open_submit_at is not None:
            if in_window:
                ann_to_qc1_hours.append(max(0.0, (ts - open_submit_at).total_seconds() / 3600.0))
            open_submit_at = None
        if flags["rework"] and open_rework_at is None:
            open_rework_at = ts
        if flags["submit"]:
            _record_rework_submit(row, open_rework_at, in_window, submit_actor_id, rework_entries)
            open_rework_at = None
            open_submit_at = ts
        if flags["qc1_passed"]:
            qc1_passed_times.append(ts)
        if flags["approved"] and first_assign_at is not None and in_window:
            e2e_hours.append(max(0.0, (ts - first_assign_at).total_seconds() / 3600.0))

    return {
        "job_id": job_id,
        "qc1_passed_times": qc1_passed_times,
        "rework_entries": rework_entries,
        "ann_to_qc1_hours": ann_to_qc1_hours,
        "e2e_hours": e2e_hours,
    }


def annotator_rework_cycle(
    project: Project,
    user: Any,
    since: datetime,
    until: datetime,
    *,
    submit_logs: list[Any] | None = None,
) -> dict[str, Any]:
    """RW05/RW06 riêng cho 1 annotator: chỉ quét các job người đó có nộp trong kỳ (không quét toàn dự án)."""
    if submit_logs is None:
        submitted_job_ids = list(
            ActivityLog.objects.filter(
                project=project,
                actor=user,
                action="job.status",
                job_id__isnull=False,
                after__status=JobStatus.PENDING_QC1,
                created_at__gte=since,
                created_at__lte=until,
            )
            .values_list("job_id", flat=True)
            .distinct()
        )
    else:
        seen_ids: set[int] = set()
        for log in submit_logs:
            jid = log.get("job_id") if isinstance(log, dict) else getattr(log, "job_id", None)
            if jid is not None:
                seen_ids.add(int(jid))
        submitted_job_ids = sorted(seen_ids)
    if not submitted_job_ids:
        return _stats([])

    lookback_since = since - timedelta(days=90)
    logs_by_job: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for row in (
        ActivityLog.objects.filter(
            project=project,
            job_id__in=submitted_job_ids,
            action__in=_REWORK_CYCLE_ACTIONS,
            created_at__gte=lookback_since,
            created_at__lte=until,
        )
        .order_by("job_id", "created_at", "id")
        .values("job_id", "action", "after", "actor_id", "created_at")
    ):
        logs_by_job[int(row["job_id"])].append(row)

    rework_hours: list[float] = []
    for jid, rows in logs_by_job.items():
        res = _process_job_events(jid, rows, since, until, user.pk)
        for _, hrs in res["rework_entries"]:
            rework_hours.append(hrs)
    return _stats(rework_hours)


def workflow_timings(
    project: Project,
    since: datetime,
    until: datetime,
    *,
    submit_actor: Any = None,
    job_ids: list[int] | None = None,
) -> dict[str, Any]:
    """RW05/RW06 (thời gian vòng sửa), NS07 (chờ chuyển bước), NS08 (toàn luồng) trong 90 ngày."""
    if job_ids is not None and not job_ids:
        empty_recent: dict[str, Any] = {**_stats([]), "recent": []}
        return {
            "rework_cycle": empty_recent,
            "step_wait": {
                "annotation_to_qc1": _stats([]),
                "qc1_passed_to_qc2": _stats([]),
                "qc2_review": _stats([]),
            },
            "end_to_end": _stats([]),
            "lookback_days": 90,
        }

    lookback_since = since - timedelta(days=90)
    logs_qs = ActivityLog.objects.filter(
        project=project,
        job_id__isnull=False,
        action__in=_TIMING_ACTIONS,
        created_at__gte=lookback_since,
        created_at__lte=until,
    )
    if job_ids is not None:
        logs_qs = logs_qs.filter(job_id__in=job_ids)
    logs_by_job: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for row in logs_qs.order_by("job_id", "created_at", "id").values(
        "job_id", "action", "after", "actor_id", "created_at"
    ):
        logs_by_job[int(row["job_id"])].append(row)

    submit_actor_id = submit_actor.pk if submit_actor is not None else None
    qc1_passed_by_job: dict[int, list[datetime]] = {}
    rework_recent: list[tuple[datetime, int, float]] = []
    rework_hours: list[float] = []
    ann_to_qc1_hours: list[float] = []
    e2e_hours: list[float] = []

    for jid, rows in logs_by_job.items():
        res = _process_job_events(jid, rows, since, until, submit_actor_id)
        if res["qc1_passed_times"]:
            qc1_passed_by_job[jid] = res["qc1_passed_times"]
        for ended_at, hrs in res["rework_entries"]:
            rework_hours.append(hrs)
            rework_recent.append((ended_at, jid, hrs))
        ann_to_qc1_hours.extend(res["ann_to_qc1_hours"])
        e2e_hours.extend(res["e2e_hours"])

    qc1_to_qc2_hours: list[float] = []
    qc2_review_hours: list[float] = []
    samples_qs = AuditSample.objects.filter(audit__project=project).filter(
        Q(reviewed_at__gte=since, reviewed_at__lte=until) | Q(created_at__gte=since, created_at__lte=until)
    )
    if job_ids is not None:
        samples_qs = samples_qs.filter(job_id__in=job_ids)
    for sample in samples_qs.values("job_id", "created_at", "reviewed_at"):
        created_at = sample["created_at"]
        reviewed_at = sample["reviewed_at"]
        if reviewed_at and created_at and since <= reviewed_at <= until:
            qc2_review_hours.append(max(0.0, (reviewed_at - created_at).total_seconds() / 3600.0))
        if created_at and since <= created_at <= until:
            passed_times = qc1_passed_by_job.get(int(sample["job_id"]))
            if passed_times:
                idx = bisect_right(passed_times, created_at) - 1
                if idx >= 0:
                    qc1_to_qc2_hours.append(max(0.0, (created_at - passed_times[idx]).total_seconds() / 3600.0))

    rework_recent.sort(key=lambda item: item[0], reverse=True)
    rework_cycle = {
        **_stats(rework_hours),
        "recent": [
            {"job_id": jid, "hours": round(hrs, 1), "ended_at": format_rfc3339_utc(ts)}
            for ts, jid, hrs in rework_recent[:20]
        ],
    }

    return {
        "rework_cycle": rework_cycle,
        "step_wait": {
            "annotation_to_qc1": _stats(ann_to_qc1_hours),
            "qc1_passed_to_qc2": _stats(qc1_to_qc2_hours),
            "qc2_review": _stats(qc2_review_hours),
        },
        "end_to_end": _stats(e2e_hours),
        "lookback_days": 90,
    }


def _open_critical_errors_q(latest_sample_ids: list[int]) -> Q:
    """Điều kiện thống nhất cho lỗi CRITICAL chưa được xử lý (loại trừ job đã bàn giao).

    - Job đang REWORK/ANNOTATING: lỗi thuộc vòng kích hoạt rework (max_round - 1).
    - Mọi job chưa DELIVERED: lỗi thuộc vòng hiện tại (>= max_round) hoặc gắn với mẫu QC2 mới nhất.
    """
    max_round = Greatest(F("job__total_rework_rounds"), F("job__rework_round"))
    active_rework_q = (
        Q(job__status__in=[JobStatus.REWORK, JobStatus.ANNOTATING])
        & (Q(job__rework_round__gt=0) | Q(job__total_rework_rounds__gt=0))
        & Q(rework_round=max_round - 1)
    )
    q = active_rework_q | Q(rework_round__gte=max_round)
    if latest_sample_ids:
        q |= Q(audit_sample_id__in=latest_sample_ids)
    return q & ~Q(job__status=JobStatus.DELIVERED)


def _evaluate_cl12(
    project: Project,
    cl_metrics: dict[str, dict[str, Any]],
    open_critical: int,
    measured_samples: int = 0,
    total_decided_samples: int = 0,
    has_cvat_jobs: bool = False,
    cvat_decided_samples: int = 0,
    cvat_measured_samples: int = 0,
) -> dict[str, Any]:
    """Đánh giá trạng thái CL12 thống nhất từ ngưỡng dự án, bộ chỉ số CL và số lỗi CRITICAL đang mở."""
    reasons: list[dict[str, str]] = []
    q_metric = cl_metrics["quality_cl"]
    d_metric = cl_metrics["defect_error_rate"]
    q_thresh = project.quality_cl_threshold
    d_thresh = project.defect_rate_threshold

    if (
        q_thresh is not None
        and q_metric.get("status") == "ok"
        and q_metric.get("value") is not None
        and float(q_metric["value"]) < float(q_thresh)
    ):
        reasons.append({
            "code": "quality_cl_below_threshold",
            "message": f"Quality CL {q_metric['value']}% < ngưỡng {q_thresh}%",
        })

    if (
        d_thresh is not None
        and d_metric.get("status") == "ok"
        and d_metric.get("value") is not None
        and float(d_metric["value"]) > float(d_thresh)
    ):
        reasons.append({
            "code": "defect_rate_above_threshold",
            "message": f"Tỷ lệ lỗi {d_metric['value']}% > ngưỡng {d_thresh}%",
        })

    if open_critical > 0:
        reasons.append({
            "code": "open_critical_errors",
            "message": f"Còn {open_critical} lỗi nghiêm trọng chưa xử lý",
        })

    if (
        bool(q_metric.get("evidence_overflow"))
        and q_metric.get("checked_objects") == 0
        and int(q_metric.get("fail_objects") or 0) > 0
    ):
        zero_pop_fails = int(q_metric.get("fail_objects") or 0)
        reasons.append({
            "code": "inconsistent_zero_population_errors",
            "message": f"Có {zero_pop_fails} lỗi FAIL trên mẫu đo 0 cuboid (dữ liệu đối chiếu không nhất quán)",
        })

    has_fail = bool(reasons)
    incomplete_cvat_coverage = (
        (q_thresh is not None or d_thresh is not None)
        and has_cvat_jobs
        and (cvat_decided_samples == 0 or cvat_measured_samples < cvat_decided_samples)
    )
    if incomplete_cvat_coverage:
        reasons.append({
            "code": "incomplete_sample_coverage",
            "message": f"Mới đo được {cvat_measured_samples}/{cvat_decided_samples} mẫu QC2 CVAT",
        })

    is_valid_empty_population = bool(
        not incomplete_cvat_coverage
        and measured_samples > 0
        and measured_samples == total_decided_samples
        and q_metric.get("empty_measured_population") is True
        and not q_metric.get("evidence_overflow")
    )
    has_pending = (
        (
            not is_valid_empty_population
            and (
                (q_thresh is not None and q_metric.get("status") != "ok")
                or (d_thresh is not None and d_metric.get("status") != "ok")
            )
        )
        or incomplete_cvat_coverage
    )
    if has_fail:
        gate_status = "fail"
    elif has_pending:
        gate_status = "pending"
    elif q_thresh is None and d_thresh is None:
        gate_status = "unconfigured"
    else:
        gate_status = "pass"

    return {
        "status": gate_status,
        "reasons": reasons,
        "quality_cl": q_metric.get("value"),
        "defect_error_rate": d_metric.get("value"),
        "quality_cl_threshold": _format_decimal(q_thresh),
        "defect_rate_threshold": _format_decimal(d_thresh),
        "open_critical_errors": open_critical,
        "measured_samples": measured_samples,
        "total_decided_samples": total_decided_samples,
        "coverage_pct": _pct(measured_samples, total_decided_samples),
        "has_cvat_jobs": has_cvat_jobs,
        "cvat_decided_samples": cvat_decided_samples,
        "cvat_measured_samples": cvat_measured_samples,
    }


def quality_gate(
    project: Project,
    cl_metrics: dict[str, dict[str, Any]],
    *,
    critical_errors_qs: Any,
    samples_qs: Any = None,
    latest_sample_ids: list[int] | None = None,
) -> dict[str, Any]:
    """CL12 (cảnh báo tổng quan/QC2): dùng chung quy tắc đánh giá và lỗi CRITICAL với cổng bàn giao."""
    resolved_ids = (
        latest_sample_ids
        if latest_sample_ids is not None
        else (_latest_decided_sample_ids(samples_qs) if samples_qs is not None else [])
    )
    open_critical = (
        critical_errors_qs.filter(severity=Severity.CRITICAL, is_voided=False)
        .filter(_open_critical_errors_q(resolved_ids))
        .values("id")
        .distinct()
        .count()
    )
    total_decided = len(resolved_ids)
    measured = cvat_decided = cvat_measured = 0
    if resolved_ids:
        agg = AuditSample.objects.filter(pk__in=resolved_ids).aggregate(
            measured=Count("id", filter=Q(checked_object_count__isnull=False, checked_object_count__gte=0)),
            cvat_decided=Count("id", filter=Q(job__cvat_job_id__isnull=False)),
            cvat_measured=Count(
                "id",
                filter=Q(
                    job__cvat_job_id__isnull=False,
                    checked_object_count__isnull=False,
                    checked_object_count__gte=0,
                ),
            ),
        )
        measured = int(agg["measured"] or 0)
        cvat_decided = int(agg["cvat_decided"] or 0)
        cvat_measured = int(agg["cvat_measured"] or 0)
    return _evaluate_cl12(
        project,
        cl_metrics,
        open_critical,
        measured_samples=measured,
        total_decided_samples=total_decided,
        has_cvat_jobs=cvat_decided > 0,
        cvat_decided_samples=cvat_decided,
        cvat_measured_samples=cvat_measured,
    )


def evaluate_batch_delivery_cl12(project: Project, batch_ids: list[int]) -> dict[int, dict[str, Any]]:
    """Đánh giá cổng chất lượng CL12 theo từng Batch khi bàn giao (P5A, truy vấn gộp không N+1).

    Chỉ xét mẫu QC2 mới nhất đã chốt (PASS/REJECT) của từng job trong batch và dùng chung quy tắc
    lỗi CRITICAL chưa xử lý với `quality_gate`.
    """
    unique_ids = sorted(set(batch_ids))
    if not unique_ids:
        return {}

    cvat_batch_ids = set(
        Job.objects.filter(
            project=project,
            batch_id__in=unique_ids,
            cvat_job_id__isnull=False,
        )
        .values_list("batch_id", flat=True)
        .distinct()
    )

    sample_to_batch: dict[int, int] = {}
    cvat_sample_ids: set[int] = set()
    total_decided_by_batch: dict[int, int] = defaultdict(int)
    cvat_decided_by_batch: dict[int, int] = defaultdict(int)
    for sid, bid, cvat_jid in (
        AuditSample.objects.filter(
            audit__project=project,
            audit__batch_id__in=unique_ids,
            result__in=[AuditSample.Result.PASS, AuditSample.Result.REJECT],
        )
        .order_by("job_id", "-id")
        .distinct("job_id")
        .values_list("id", "audit__batch_id", "job__cvat_job_id")
    ):
        sid_int = int(sid)
        bid_int = int(bid)
        sample_to_batch[sid_int] = bid_int
        total_decided_by_batch[bid_int] += 1
        if cvat_jid is not None:
            cvat_sample_ids.add(sid_int)
            cvat_decided_by_batch[bid_int] += 1

    all_latest_sample_ids = list(sample_to_batch.keys())

    checked_rows_by_batch: dict[int, list[dict[str, Any]]] = defaultdict(list)
    cvat_measured_by_batch: dict[int, int] = defaultdict(int)
    errors_by_sample: dict[int, list[_ErrorTargetRow]] = defaultdict(list)
    if all_latest_sample_ids:
        checked_ids: list[int] = []
        for row in AuditSample.objects.filter(
            pk__in=all_latest_sample_ids,
            checked_object_count__isnull=False,
            checked_object_count__gte=0,
        ).values("id", "checked_object_count"):
            sid = int(row["id"])
            checked_ids.append(sid)
            bid = sample_to_batch[sid]
            checked_rows_by_batch[bid].append(row)
            if sid in cvat_sample_ids:
                cvat_measured_by_batch[bid] += 1
        if checked_ids:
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
                err_sid = row["audit_sample_id"]
                if err_sid is not None:
                    errors_by_sample[int(err_sid)].append(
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

    critical_by_batch: dict[int, int] = defaultdict(int)
    for row in (
        ReviewError.objects.filter(
            job__project=project,
            job__batch_id__in=unique_ids,
            severity=Severity.CRITICAL,
            is_voided=False,
        )
        .filter(_open_critical_errors_q(all_latest_sample_ids))
        .values("job__batch_id")
        .annotate(n=Count("id", distinct=True))
    ):
        critical_by_batch[int(row["job__batch_id"])] = int(row["n"] or 0)

    return {
        bid: _evaluate_cl12(
            project,
            _build_qc2_quality_metrics(
                checked_rows_by_batch.get(bid, []),
                errors_by_sample,
                total_decided_samples=total_decided_by_batch.get(bid, 0),
            ),
            critical_by_batch.get(bid, 0),
            measured_samples=len(checked_rows_by_batch.get(bid, [])),
            total_decided_samples=total_decided_by_batch.get(bid, 0),
            has_cvat_jobs=bid in cvat_batch_ids,
            cvat_decided_samples=cvat_decided_by_batch.get(bid, 0),
            cvat_measured_samples=cvat_measured_by_batch.get(bid, 0),
        )
        for bid in unique_ids
    }


def evaluate_single_batch_cl12(project: Project, batch_id: int) -> dict[str, Any]:
    return evaluate_batch_delivery_cl12(project, [batch_id])[batch_id]


def full_flow_fpy(jobs_qs: Any) -> dict[str, Any]:
    """CL13: tỷ lệ job được duyệt hoàn tất không qua rework."""
    agg = jobs_qs.aggregate(
        total_done=Count("id", filter=Q(status__in=DONE)),
        clean_done=Count("id", filter=Q(status__in=DONE) & ~_reworked_q()),
        open_jobs=Count("id", filter=~Q(status__in=DONE)),
    )
    done_count = int(agg["total_done"] or 0)
    clean_count = int(agg["clean_done"] or 0)
    open_jobs = int(agg["open_jobs"] or 0)
    return _metric(
        _pct(clean_count, done_count),
        formula="Job được duyệt không qua rework ÷ job đã được duyệt × 100% (CL13)",
        passed=clean_count,
        total=done_count,
        open_jobs=open_jobs,
    )


def recent_completion_rate(project: Project, now: datetime) -> dict[str, Any]:
    """DB01: tốc độ job được QC2 duyệt trong 14 ngày gần nhất ÷ số ngày làm việc."""
    today = local_date(now)
    start_day = today - timedelta(days=13)
    window_start = datetime.combine(start_day, time.min, tzinfo=app_timezone())
    workdays = _count_workdays(start_day, today)
    completed = (
        ActivityLog.objects.filter(
            project=project,
            action="qc2.pass",
            job_id__isnull=False,
            created_at__gte=window_start,
            created_at__lte=now,
        )
        .values("job_id")
        .distinct()
        .count()
    )
    return _metric(
        round(completed / workdays, 2),
        formula="Job được duyệt trong 14 ngày ÷ số ngày làm việc (DB01)",
        completed=completed,
        workdays=workdays,
        window_days=14,
    )


def project_operational_alerts(
    project: Project,
    now: datetime,
    *,
    total_jobs: int | None = None,
    done_jobs: int | None = None,
) -> dict[str, Any]:
    """Cảnh báo vận hành trên đầu Dashboard/Overview: Dead Outbox và quá hạn DA03."""
    dead_outbox_count = CvatAssigneeOutbox.objects.filter(
        project=project, status=CvatAssigneeOutbox.Status.DEAD
    ).count()
    overdue_datasets = (
        project.datasets.filter(deadline__lt=now)
        .filter(
            ~Exists(Job.objects.filter(dataset_id=OuterRef("pk")))
            | Exists(Job.objects.filter(dataset_id=OuterRef("pk")).exclude(status__in=DONE))
        )
        .count()
    )
    if total_jobs is None or done_jobs is None:
        agg = Job.objects.filter(project=project).aggregate(
            total=Count("id"),
            done=Count("id", filter=Q(status__in=DONE)),
        )
        total_jobs = int(agg["total"] or 0)
        done_jobs = int(agg["done"] or 0)
    is_project_overdue = bool(
        project.deadline and project.deadline < now and (total_jobs == 0 or done_jobs < total_jobs)
    )
    return {
        "dead_outbox_count": dead_outbox_count,
        "overdue_datasets": overdue_datasets,
        "is_project_overdue": is_project_overdue,
    }


def build_quality_strip(
    project: Project,
    jobs_qs: Any,
    *,
    now: datetime,
    since: datetime,
    until: datetime,
    job_ids: list[int] | None = None,
    include_ops_kpis: bool = False,
) -> dict[str, Any]:
    """Dải chỉ số CL12/CL11/CL02/Edge/Full-flow FPY/rework dùng chung cho Dashboard & QualityOverview."""
    samples = AuditSample.objects.filter(audit__project=project).exclude(result=AuditSample.Result.PENDING)
    active_errors = ReviewError.objects.filter(job__project=project, is_voided=False)
    if job_ids is not None:
        samples = samples.filter(job_id__in=job_ids)
        active_errors = active_errors.filter(job_id__in=job_ids)
    latest_sample_ids = _latest_decided_sample_ids(samples)
    qc2_cl_metrics = _qc2_quality_metrics_for_sample_ids(latest_sample_ids)
    gate = quality_gate(
        project,
        qc2_cl_metrics,
        critical_errors_qs=active_errors,
        latest_sample_ids=latest_sample_ids,
    )
    rounds_agg = jobs_qs.aggregate(
        total=Count("id"),
        sum_rounds=Sum(Greatest("total_rework_rounds", "rework_round")),
    )
    total_jobs = int(rounds_agg["total"] or 0)
    timings = workflow_timings(project, since, until, job_ids=job_ids)
    rework_cycle = timings["rework_cycle"]
    strip: dict[str, Any] = {
        "quality_gate": gate,
        "quality_cl": qc2_cl_metrics["quality_cl"],
        "defect_error_rate": qc2_cl_metrics["defect_error_rate"],
        "edge_rate": qc2_cl_metrics["edge_rate"],
        "full_flow_fpy": full_flow_fpy(jobs_qs),
        "avg_rework_rounds": _metric(
            round(int(rounds_agg["sum_rounds"] or 0) / total_jobs, 2) if total_jobs else None,
            formula="Tổng lượt trả sửa ÷ số job (RW03)",
        ),
        "avg_rework_hours": _metric(
            rework_cycle["mean_hours"],
            formula="TB thời gian từ trả sửa đến nộp lại (RW06)",
            median_hours=rework_cycle["median_hours"],
            count=rework_cycle["count"],
        ),
    }
    if include_ops_kpis:
        kpi = member_kpi(project, since, until, PERIOD_WORKDAYS["week"])
        e2e = timings["end_to_end"]
        strip.update({
            "kpi_compliance_rate": kpi["kpi_compliance_rate"],
            "under_threshold_rate": kpi["under_threshold_rate"],
            "end_to_end_cycle_hours": _metric(
                e2e["median_hours"],
                formula="Trung vị giờ từ lần giao đầu đến khi QC2 duyệt (NS08)",
                mean_hours=e2e["mean_hours"],
                count=e2e["count"],
            ),
            "recent_completion_rate": recent_completion_rate(project, now),
        })
    return strip
