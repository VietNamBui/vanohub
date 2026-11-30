"""Chỉ số chất lượng từ nhật ký chuyển trạng thái job (`ActivityLog`) và kết quả QC2 (`AuditSample`)."""

from __future__ import annotations

from bisect import bisect_right
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from typing import Any

from django.db.models import Count, Q
from django.utils import timezone

from accounts.datetime_utils import app_timezone, parse_int_param
from accounts.models import User
from jobs.models import Job, JobStatus
from projects.models import ActivityLog, Project
from quality.models import AuditSample, ReviewError, ReviewStage

from .metrics import QC1_DECISION_Q, _fpy_stats

QC1_STATES = {JobStatus.PENDING_QC1, JobStatus.QC1_REVIEWING}
TRANSITION_ACTIONS = ["job.status", "qc1.pass", "qc1.reject", "qc2.pass", "qc2.reject"]
_QC1_LOG_DECISION_Q = QC1_DECISION_Q | Q(
    action="job.status",
    before__status__in=list(QC1_STATES),
    after__status__in=[JobStatus.PENDING_QC2, JobStatus.QC1_PASSED, JobStatus.REWORK],
)


def period_start(days: int) -> datetime:
    today = timezone.localtime(timezone.now(), app_timezone()).replace(hour=0, minute=0, second=0, microsecond=0)
    return today - timedelta(days=days - 1)


def filtered_jobs(
    project: Project,
    dataset: Any = None,
    batch: Any = None,
    team: Any = None,
) -> Any:
    jobs = Job.objects.filter(project=project)
    if dataset:
        jobs = jobs.filter(dataset_id=parse_int_param(dataset, "project"))
    if batch:
        jobs = jobs.filter(batch_id=parse_int_param(batch, "task"))
    if team:
        team_id = parse_int_param(team, "team")
        jobs = jobs.filter(
            Q(batch__team_id=team_id)
            | Q(annotator__team_memberships__team_id=team_id)
            | Q(qc1_reviewer__team_memberships__team_id=team_id)
        )
    return jobs.distinct()


def status_events(
    project: Project,
    job_ids: list[int],
    start: datetime,
    end: datetime | None = None,
) -> list[tuple[int, str, str | None, str | None, datetime]]:
    """Các lần đổi trạng thái job: `[(job_id, action, before_status, after_status, created_at)]`."""
    if not job_ids:
        return []
    logs = ActivityLog.objects.filter(
        project=project,
        action__in=TRANSITION_ACTIONS,
        job_id__in=job_ids,
        created_at__gte=start,
    )
    if end is not None:
        logs = logs.filter(created_at__lt=end)
    return [
        (
            int(job_id),
            action,
            before.get("status") if isinstance(before, dict) else None,
            after.get("status") if isinstance(after, dict) else None,
            created_at,
        )
        for job_id, action, before, after, created_at in logs.order_by("created_at", "id").values_list(
            "job_id", "action", "before", "after", "created_at"
        )
        if job_id is not None
    ]


def qc1_decisions(
    events: list[tuple[int, str, str | None, str | None, datetime]],
) -> tuple[list[tuple[int, datetime]], list[tuple[int, datetime]]]:
    """Tách các lần QC1 kết luận: `(passed, returned)` — mỗi phần tử `(job_id, created_at)`."""
    passed: list[tuple[int, datetime]] = []
    returned: list[tuple[int, datetime]] = []
    for job_id, action, before, after, at in events:
        if action == "qc1.pass" or (
            action == "job.status" and before in QC1_STATES and after in {JobStatus.PENDING_QC2, JobStatus.QC1_PASSED}
        ):
            passed.append((job_id, at))
        elif action == "qc1.reject" or (
            action == "job.status" and before in QC1_STATES and after == JobStatus.REWORK
        ):
            returned.append((job_id, at))
    return passed, returned


def pct(part: int | float, whole: int | float) -> float | None:
    return round(part * 100 / whole, 1) if whole else None


def quality_summary(
    project: Project,
    jobs: Any,
    start: datetime,
    end: datetime | None = None,
    *,
    job_ids: list[int] | None = None,
    events: list[tuple[int, str, str | None, str | None, datetime]] | None = None,
) -> dict[str, Any]:
    resolved_job_ids = list(jobs.values_list("pk", flat=True)) if job_ids is None else job_ids
    if not resolved_job_ids:
        return {
            "qc1_return_rate": None,
            "audit_pass_rate": None,
            "qc1_miss_rate": None,
            "fpy": None,
            "counts": {
                "qc1_passed": 0,
                "qc1_returned": 0,
                "qc2_judged": 0,
                "qc2_rejected": 0,
            },
        }
    resolved_events = status_events(project, resolved_job_ids, start, end) if events is None else events
    passed, returned = qc1_decisions(resolved_events)
    decided_in_window_ids = {jid for jid, _ in passed} | {jid for jid, _ in returned}
    fpy_value: float | None = None
    if decided_in_window_ids:
        prior_qc1_job_ids = set(
            ActivityLog.objects.filter(
                project=project,
                job_id__in=decided_in_window_ids,
                created_at__lt=start,
            )
            .filter(_QC1_LOG_DECISION_Q)
            .values_list("job_id", flat=True)
            .distinct()
        )
        first_decided_ids = decided_in_window_ids - prior_qc1_job_ids
        if first_decided_ids:
            fpy_value = _fpy_stats(Job.objects.filter(pk__in=first_decided_ids))["value"]
    samples = AuditSample.objects.filter(job_id__in=resolved_job_ids, reviewed_at__gte=start)
    if end is not None:
        samples = samples.filter(reviewed_at__lt=end)
    s = samples.aggregate(
        ok=Count("id", filter=Q(result=AuditSample.Result.PASS)),
        bad=Count("id", filter=Q(result=AuditSample.Result.REJECT)),
    )
    ok_n = int(s["ok"] or 0)
    bad_n = int(s["bad"] or 0)
    judged = ok_n + bad_n
    return {
        "qc1_return_rate": pct(len(returned), len(passed) + len(returned)),
        "audit_pass_rate": pct(ok_n, judged),
        "qc1_miss_rate": pct(bad_n, judged),
        "fpy": fpy_value,
        "counts": {
            "qc1_passed": len(passed),
            "qc1_returned": len(returned),
            "qc2_judged": judged,
            "qc2_rejected": bad_n,
        },
    }


def daily_quality(
    project: Project,
    jobs: Any,
    days: int,
    *,
    job_ids: list[int] | None = None,
    events: list[tuple[int, str, str | None, str | None, datetime]] | None = None,
    start: datetime | None = None,
) -> list[dict[str, Any]]:
    """Theo ngày: % đạt QC1 (= 100 − % trả về) và % đạt QC2 (O(D + L + S))."""
    tz = app_timezone()
    window_start = period_start(days) if start is None else start
    resolved_job_ids = list(jobs.values_list("pk", flat=True)) if job_ids is None else job_ids

    qc1_passed_by_day: Counter[date] = Counter()
    qc1_returned_by_day: Counter[date] = Counter()
    qc2_pass_by_day: Counter[date] = Counter()
    qc2_reject_by_day: Counter[date] = Counter()

    if resolved_job_ids:
        resolved_events = status_events(project, resolved_job_ids, window_start) if events is None else events
        passed, returned = qc1_decisions(resolved_events)
        for _, at in passed:
            qc1_passed_by_day[timezone.localtime(at, tz).date()] += 1
        for _, at in returned:
            qc1_returned_by_day[timezone.localtime(at, tz).date()] += 1

        for res, at in AuditSample.objects.filter(
            job_id__in=resolved_job_ids,
            reviewed_at__gte=window_start,
            result__in=[AuditSample.Result.PASS, AuditSample.Result.REJECT],
        ).values_list("result", "reviewed_at"):
            if at is None:
                continue
            day = timezone.localtime(at, tz).date()
            if res == AuditSample.Result.PASS:
                qc2_pass_by_day[day] += 1
            elif res == AuditSample.Result.REJECT:
                qc2_reject_by_day[day] += 1

    rows: list[dict[str, Any]] = []
    for offset in range(days):
        day = (window_start + timedelta(days=offset)).date()
        p = qc1_passed_by_day.get(day, 0)
        r = qc1_returned_by_day.get(day, 0)
        ok = qc2_pass_by_day.get(day, 0)
        bad = qc2_reject_by_day.get(day, 0)
        rows.append({"date": day.isoformat(), "qc1": pct(p, p + r), "qc2": pct(ok, ok + bad)})
    return rows


def error_counts(project: Project, jobs: Any, start: datetime) -> list[dict[str, Any]]:
    """Lỗi theo danh mục, tách QC1 / QC2: `[{"category", "qc1", "qc2", "total"}]` giảm dần."""
    errors = ReviewError.objects.filter(job__in=jobs, is_voided=False, created_at__gte=start)
    table: dict[str, dict[str, int]] = defaultdict(lambda: {"qc1": 0, "qc2": 0})
    for name, stage, n in errors.values_list("category__name", "stage").annotate(n=Count("id")):
        if stage in ("qc1", "qc2"):
            table[name][stage] += int(n or 0)
    rows = [{"category": k, **v, "total": v["qc1"] + v["qc2"]} for k, v in table.items()]
    return sorted(rows, key=lambda r: -r["total"])


def severity_counts(
    project: Project,
    jobs: Any,
    start: datetime,
    *,
    job_ids: list[int] | None = None,
) -> dict[str, int]:
    if job_ids is not None:
        if not job_ids:
            return {"critical": 0, "major": 0, "minor": 0}
        qs = ReviewError.objects.filter(job_id__in=job_ids, is_voided=False, created_at__gte=start)
    else:
        qs = ReviewError.objects.filter(job__in=jobs, is_voided=False, created_at__gte=start)
    counts = dict(qs.values_list("severity").annotate(n=Count("id")))
    return {key: int(counts.get(key, 0) or 0) for key in ("critical", "major", "minor")}


def _qc1_pass_history(
    project: Project,
    candidate_job_ids: set[int],
    job_map: dict[int, Job],
) -> dict[int, tuple[list[datetime], list[int | None]]]:
    """Lịch sử người QC1 duyệt qua từng vòng của job (khớp analytics/views/qc.py)."""
    if not candidate_job_ids:
        return {}
    history: dict[int, tuple[list[datetime], list[int | None]]] = {}
    for jid, action, after, passed_at, actor_id in (
        ActivityLog.objects.filter(project=project, job_id__in=candidate_job_ids)
        .filter(
            Q(action="qc1.pass", actor_id__isnull=False)
            | Q(action="job.status", after__status__in=[JobStatus.QC1_PASSED, JobStatus.PENDING_QC2])
        )
        .order_by("created_at", "id")
        .values_list("job_id", "action", "after", "created_at", "actor_id")
    ):
        if jid is None:
            continue
        jid_int = int(jid)
        is_synced_qc1_pass = isinstance(after, dict) and after.get("event") == "qc1.pass" and actor_id is not None
        fallback_job = job_map.get(jid_int)
        fallback_qc1_id = fallback_job.qc1_reviewer_id if fallback_job is not None else None
        resp_id: int | None = (
            int(actor_id) if (action == "qc1.pass" or is_synced_qc1_pass) and actor_id is not None else fallback_qc1_id
        )
        times, actors = history.setdefault(jid_int, ([], []))
        times.append(passed_at)
        actors.append(resp_id)
    return history


def _resolve_qc1_reviewer_id(
    job_id: int,
    ref_time: datetime,
    history: dict[int, tuple[list[datetime], list[int | None]]],
    job_map: dict[int, Job],
) -> int | None:
    hist = history.get(job_id)
    if hist:
        times, actors = hist
        idx = bisect_right(times, ref_time) - 1
        if idx >= 0:
            return actors[idx]
        return None
    job_obj = job_map.get(job_id)
    return job_obj.qc1_reviewer_id if job_obj is not None else None


def people_quality(
    project: Project,
    jobs: Any,
    start: datetime,
    prev_start: datetime,
) -> list[dict[str, Any]]:
    """Chất lượng theo người (Anno: tỉ lệ bị trả về; QC1: tỉ lệ bỏ sót), kèm lỗi hay mắc và xu hướng."""
    job_map: dict[int, Job] = {j.pk: j for j in jobs.select_related("annotator", "qc1_reviewer")}
    if not job_map:
        return []
    job_ids = list(job_map)
    now = timezone.now()
    events = status_events(project, job_ids, prev_start, now)

    anno_cur_sub: Counter[int] = Counter()
    anno_cur_ret: Counter[int] = Counter()
    anno_prev_sub: Counter[int] = Counter()
    anno_prev_ret: Counter[int] = Counter()
    for jid, act, _before, after, at in events:
        ann_id = job_map[jid].annotator_id
        if not ann_id:
            continue
        is_cur = at >= start
        if after == JobStatus.PENDING_QC1:
            if is_cur:
                anno_cur_sub[ann_id] += 1
            else:
                anno_prev_sub[ann_id] += 1
        if after == JobStatus.REWORK or act in ("qc1.reject", "qc2.reject"):
            if is_cur:
                anno_cur_ret[ann_id] += 1
            else:
                anno_prev_ret[ann_id] += 1

    samples = list(
        AuditSample.objects.filter(
            job_id__in=job_ids,
            result__in=[AuditSample.Result.PASS, AuditSample.Result.REJECT],
            reviewed_at__gte=prev_start,
            reviewed_at__lt=now,
        ).values_list("job_id", "result", "created_at", "reviewed_at")
    )
    error_rows = list(
        ReviewError.objects.filter(
            job_id__in=job_ids,
            is_voided=False,
            created_at__gte=start,
        ).values_list("job_id", "stage", "category__name", "created_at", "audit_sample__created_at")
    )

    candidate_qc1_job_ids = {int(jid) for jid, _, _, _ in samples} | {
        int(jid) for jid, stage, _, _, _ in error_rows if stage == ReviewStage.QC2
    }
    qc1_history = _qc1_pass_history(project, candidate_qc1_job_ids, job_map)

    qc1_cur_ok: Counter[int] = Counter()
    qc1_cur_bad: Counter[int] = Counter()
    qc1_prev_ok: Counter[int] = Counter()
    qc1_prev_bad: Counter[int] = Counter()
    referenced_qc1_ids: set[int] = set()
    for jid, res, sample_created_at, reviewed_at in samples:
        if reviewed_at is None:
            continue
        qc1_uid = _resolve_qc1_reviewer_id(int(jid), sample_created_at, qc1_history, job_map)
        if qc1_uid is None:
            continue
        referenced_qc1_ids.add(qc1_uid)
        is_cur = reviewed_at >= start
        if res == AuditSample.Result.PASS:
            if is_cur:
                qc1_cur_ok[qc1_uid] += 1
            else:
                qc1_prev_ok[qc1_uid] += 1
        elif res == AuditSample.Result.REJECT:
            if is_cur:
                qc1_cur_bad[qc1_uid] += 1
            else:
                qc1_prev_bad[qc1_uid] += 1

    anno_err_cats: dict[int, Counter[str]] = defaultdict(Counter)
    qc1_err_cats: dict[int, Counter[str]] = defaultdict(Counter)
    for jid, stage, cat_name, err_created_at, sample_created_at in error_rows:
        if not cat_name:
            continue
        jid_int = int(jid)
        ann_id = job_map[jid_int].annotator_id
        if ann_id:
            anno_err_cats[ann_id][cat_name] += 1
        if stage == ReviewStage.QC2:
            ref_time = sample_created_at if sample_created_at is not None else err_created_at
            qc1_uid = _resolve_qc1_reviewer_id(jid_int, ref_time, qc1_history, job_map)
            if qc1_uid is not None:
                qc1_err_cats[qc1_uid][cat_name] += 1

    people: dict[tuple[int, str], Any] = {}
    for job in job_map.values():
        if job.annotator and job.annotator_id:
            people.setdefault((job.annotator_id, "anno"), job.annotator)
        if job.qc1_reviewer and job.qc1_reviewer_id:
            people.setdefault((job.qc1_reviewer_id, "qc1"), job.qc1_reviewer)
    missing_qc1_ids = [uid for uid in referenced_qc1_ids if (uid, "qc1") not in people]
    if missing_qc1_ids:
        for uid, user_obj in User.objects.in_bulk(missing_qc1_ids).items():
            people[(uid, "qc1")] = user_obj

    rows: list[dict[str, Any]] = []
    for (user_id, position), user in people.items():
        if position == "anno":
            current = pct(anno_cur_ret[user_id], anno_cur_sub[user_id])
            previous = pct(anno_prev_ret[user_id], anno_prev_sub[user_id])
            cat_counter = anno_err_cats.get(user_id)
        else:
            current = pct(qc1_cur_bad[user_id], qc1_cur_ok[user_id] + qc1_cur_bad[user_id])
            previous = pct(qc1_prev_bad[user_id], qc1_prev_ok[user_id] + qc1_prev_bad[user_id])
            cat_counter = qc1_err_cats.get(user_id)
        if current is None and previous is None:
            continue
        top = cat_counter.most_common(1) if cat_counter else []
        trend = "stable"
        if current is not None and previous is not None and abs(current - previous) >= 0.5:
            trend = "up" if current > previous else "down"
        rows.append({
            "user": {
                "id": user.id,
                "username": user.username,
                "full_name": user.get_full_name() or user.username,
            },
            "position": position,
            "rate": current or 0,
            "top_error": top[0][0] if top else None,
            "trend": trend,
        })
    return sorted(rows, key=lambda r: (r["position"] != "anno", -r["rate"]))
