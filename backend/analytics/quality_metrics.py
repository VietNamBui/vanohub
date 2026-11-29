"""Chỉ số chất lượng từ nhật ký chuyển trạng thái job (`ActivityLog`) và kết quả QC2 (`AuditSample`)."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timedelta
from typing import Any

from django.db.models import Count, Q
from django.utils import timezone

from accounts.datetime_utils import app_timezone, parse_int_param
from jobs.models import Job, JobStatus
from projects.models import ActivityLog, Project
from quality.models import AuditSample, ReviewError

QC1_STATES = {JobStatus.PENDING_QC1, JobStatus.QC1_REVIEWING}
TRANSITION_ACTIONS = ["job.status", "qc1.pass", "qc1.reject", "qc2.pass", "qc2.reject"]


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
            int(log.job_id),
            log.action,
            (log.before or {}).get("status"),
            (log.after or {}).get("status"),
            log.created_at,
        )
        for log in logs.order_by("created_at", "id")
        if log.job_id is not None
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
) -> dict[str, Any]:
    job_ids = list(jobs.values_list("pk", flat=True))
    events = status_events(project, job_ids, start, end)
    passed, returned = qc1_decisions(events)
    reworked = {
        job_id
        for job_id, action, _, after, _ in status_events(project, job_ids, project.created_at)
        if after == JobStatus.REWORK or action in ("qc1.reject", "qc2.reject")
    }
    first_pass = [j for j, _ in passed if j not in reworked]
    samples = AuditSample.objects.filter(job_id__in=job_ids, reviewed_at__gte=start)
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
        "fpy": pct(len(first_pass), len(passed)),
        "counts": {
            "qc1_passed": len(passed),
            "qc1_returned": len(returned),
            "qc2_judged": judged,
            "qc2_rejected": bad_n,
        },
    }


def daily_quality(project: Project, jobs: Any, days: int) -> list[dict[str, Any]]:
    """Theo ngày: % đạt QC1 (= 100 − % trả về) và % đạt QC2."""
    tz = app_timezone()
    start = period_start(days)
    job_ids = list(jobs.values_list("pk", flat=True))
    passed, returned = qc1_decisions(status_events(project, job_ids, start))
    samples = list(
        AuditSample.objects.filter(job_id__in=job_ids, reviewed_at__gte=start).values_list("result", "reviewed_at")
    )
    rows: list[dict[str, Any]] = []
    for offset in range(days):
        day = (start + timedelta(days=offset)).date()
        p = sum(1 for _, at in passed if timezone.localtime(at, tz).date() == day)
        r = sum(1 for _, at in returned if timezone.localtime(at, tz).date() == day)
        ok = sum(
            1
            for res, at in samples
            if at is not None and timezone.localtime(at, tz).date() == day and res == AuditSample.Result.PASS
        )
        bad = sum(
            1
            for res, at in samples
            if at is not None and timezone.localtime(at, tz).date() == day and res == AuditSample.Result.REJECT
        )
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


def severity_counts(project: Project, jobs: Any, start: datetime) -> dict[str, int]:
    counts = dict(
        ReviewError.objects.filter(job__in=jobs, is_voided=False, created_at__gte=start)
        .values_list("severity")
        .annotate(n=Count("id"))
    )
    return {key: int(counts.get(key, 0) or 0) for key in ("critical", "major", "minor")}


def people_quality(
    project: Project,
    jobs: Any,
    start: datetime,
    prev_start: datetime,
) -> list[dict[str, Any]]:
    """Chất lượng theo người (Anno: tỉ lệ bị trả về; QC1: tỉ lệ bỏ sót), kèm lỗi hay mắc và xu hướng."""
    job_map = {j.pk: j for j in jobs.select_related("annotator", "qc1_reviewer")}
    events = status_events(project, list(job_map), prev_start)
    errors = list(
        ReviewError.objects.filter(job_id__in=list(job_map), is_voided=False, created_at__gte=start).select_related(
            "category", "job"
        )
    )

    def rate_anno(user_id: int, since: datetime, until: datetime) -> float | None:
        sub = [e for e in events if since <= e[4] < until and job_map[e[0]].annotator_id == user_id]
        submitted = sum(1 for _, _, _, a, _ in sub if a == JobStatus.PENDING_QC1)
        returned = sum(1 for _, act, _, a, _ in sub if a == JobStatus.REWORK or act in ("qc1.reject", "qc2.reject"))
        return pct(returned, submitted)

    def rate_qc1(user_id: int, since: datetime, until: datetime) -> float | None:
        samples = AuditSample.objects.filter(
            job__qc1_reviewer_id=user_id,
            job__project=project,
            reviewed_at__gte=since,
            reviewed_at__lt=until,
        )
        s = samples.aggregate(
            ok=Count("id", filter=Q(result=AuditSample.Result.PASS)),
            bad=Count("id", filter=Q(result=AuditSample.Result.REJECT)),
        )
        ok_n = int(s["ok"] or 0)
        bad_n = int(s["bad"] or 0)
        return pct(bad_n, ok_n + bad_n)

    now = timezone.now()
    people: dict[tuple[int, str], Any] = {}
    for job in job_map.values():
        if job.annotator and job.annotator_id:
            people.setdefault((job.annotator_id, "anno"), job.annotator)
        if job.qc1_reviewer and job.qc1_reviewer_id:
            people.setdefault((job.qc1_reviewer_id, "qc1"), job.qc1_reviewer)

    rows: list[dict[str, Any]] = []
    for (user_id, position), user in people.items():
        fn = rate_anno if position == "anno" else rate_qc1
        current = fn(user_id, start, now)
        previous = fn(user_id, prev_start, start)
        if current is None and previous is None:
            continue
        mine = [
            e
            for e in errors
            if (
                e.job.annotator_id == user_id
                if position == "anno"
                else e.job.qc1_reviewer_id == user_id and e.stage == "qc2"
            )
        ]
        top = Counter(e.category.name for e in mine).most_common(1)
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
