"""Chỉ số chất lượng tính từ nhật ký chuyển trạng thái job (ActivityLog "job.status") và kết quả QC2.

ĐỀ XUẤT công thức (chưa chốt — sửa ở đây là đổi cho mọi màn hình):
- Tỉ lệ trả về QC1  = số lần QC1 trả về / số lần QC1 kết luận (đạt + trả về).
- FPY qua QC1 lần đầu = số job QC1 cho đạt mà CHƯA từng bị trả về / số job QC1 cho đạt.
- Tỉ lệ đạt audit   = số lượt QC2 Đạt / số lượt QC2 đã chấm.
- QC1 bỏ sót         = số lượt QC2 Trả về / số lượt QC2 đã chấm (lỗi QC2 bắt được mà QC1 đã cho qua).
- Anno: tỉ lệ bị trả về = số lần job của người đó bị trả về / số lần người đó nộp job.
- QC1: tỉ lệ bỏ sót = số lượt QC2 trả về trên job người đó đã cho qua / số lượt QC2 đã chấm trên các job đó.
"""

from collections import Counter, defaultdict
from datetime import timedelta

from django.db.models import Count, Q
from django.utils import timezone

from accounts.models import Role, RoleAssignment
from jobs.models import CvatIssue, Job, JobStatus
from projects.models import ActivityLog
from quality.models import AuditSample, ReviewError

from .fpy import aggregate_fpy

QC1_STATES = {JobStatus.PENDING_QC1, JobStatus.QC1_REVIEWING}
ANNO_STATES = {JobStatus.PENDING_ANNOTATION, JobStatus.ANNOTATING, JobStatus.REWORK}
STATUS_EVENT_ACTIONS = ("job.status", "qc2.pass", "qc2.reject")
CVAT_CATEGORY_LABELS = {
    "E1": "E1 · Thiếu đối tượng",
    "E2": "E2 · Sai nhãn / mơ hồ",
    "E3": "E3 · Sai hình học 3D",
    "E4": "E4 · Gán thừa đối tượng",
    "E5": "E5 · Sai thuộc tính / che khuất",
    "E6": "E6 · Lỗi nối track",
}
QC2_OR_LATER_STATUSES = {JobStatus.PENDING_QC2, JobStatus.APPROVED, JobStatus.DELIVERED}


def period_start(days):
    today = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)
    return today - timedelta(days=days - 1)


def filtered_jobs(project, dataset=None, batch=None, team=None):
    jobs = Job.objects.filter(project=project)
    if dataset:
        jobs = jobs.filter(dataset_id=dataset)
    if batch:
        jobs = jobs.filter(batch_id=batch)
    if team:
        jobs = jobs.filter(
            Q(annotator__team_memberships__team_id=team) | Q(qc1_reviewer__team_memberships__team_id=team)
        )
    return jobs.distinct()


def status_events(project, job_ids, start, end=None):
    """Các lần đổi trạng thái job (cả đồng bộ CVAT lẫn QC2 trên VanoHub): [(job_id, before, after, created_at)]."""
    logs = ActivityLog.objects.filter(
        project=project, action__in=STATUS_EVENT_ACTIONS, job_id__in=job_ids, created_at__gte=start
    )
    if end:
        logs = logs.filter(created_at__lt=end)
    return [
        ((log.job_id), (log.before or {}).get("status"), (log.after or {}).get("status"), log.created_at)
        for log in logs.order_by("created_at", "id")
    ]


def qc1_decisions(events):
    """Tách các lần QC1 kết luận: (đạt, trả về) — mỗi phần tử (job_id, created_at)."""
    passed, returned = [], []
    for job_id, before, after, at in events:
        if before in QC1_STATES and after == JobStatus.PENDING_QC2:
            passed.append((job_id, at))
        elif before in QC1_STATES and after == JobStatus.REWORK:
            returned.append((job_id, at))
    return passed, returned


def pct(part, whole):
    return round(part * 100 / whole, 1) if whole else None


def quality_summary(project, jobs, start, end=None, *, include_fpy_breakdowns=False):
    job_list = list(jobs.select_related("batch", "dataset"))
    job_ids = [j.pk for j in job_list]
    events = status_events(project, job_ids, start, end)
    passed, returned = qc1_decisions(events)
    fpy_agg = aggregate_fpy(project, job_list, start=start, end=end, include_breakdowns=include_fpy_breakdowns)
    samples = AuditSample.objects.filter(job_id__in=job_ids, reviewed_at__gte=start)
    if end:
        samples = samples.filter(reviewed_at__lt=end)
    s = samples.aggregate(ok=Count("id", filter=Q(result="pass")), bad=Count("id", filter=Q(result="reject")))
    judged = s["ok"] + s["bad"]
    out = {
        "qc1_return_rate": pct(len(returned), len(passed) + len(returned)),
        "audit_pass_rate": pct(s["ok"], judged),
        "qc1_miss_rate": pct(s["bad"], judged),
        "fpy": fpy_agg["job_fpy"]["value"],
        "job_fpy": fpy_agg["job_fpy"],
        "track_fpy": fpy_agg["track_fpy"],
        "counts": {
            "qc1_passed": len(passed),
            "qc1_returned": len(returned),
            "qc2_judged": judged,
            "qc2_rejected": s["bad"],
        },
    }
    if include_fpy_breakdowns:
        out["by_batch"] = fpy_agg["by_batch"]
        out["by_dataset"] = fpy_agg["by_dataset"]
    return out


def daily_quality(project, jobs, days):
    """Theo ngày: % đạt QC1 (= 100 − % trả về) và % đạt QC2."""
    start = period_start(days)
    job_ids = list(jobs.values_list("pk", flat=True))
    passed, returned = qc1_decisions(status_events(project, job_ids, start))
    samples = AuditSample.objects.filter(job_id__in=job_ids, reviewed_at__gte=start).values_list(
        "result", "reviewed_at"
    )
    rows = []
    for offset in range(days):
        day = (start + timedelta(days=offset)).date()
        p = sum(1 for _, at in passed if timezone.localtime(at).date() == day)
        r = sum(1 for _, at in returned if timezone.localtime(at).date() == day)
        ok = sum(1 for res, at in samples if timezone.localtime(at).date() == day and res == "pass")
        bad = sum(1 for res, at in samples if timezone.localtime(at).date() == day and res == "reject")
        rows.append({"date": day.isoformat(), "qc1": pct(p, p + r), "qc2": pct(ok, ok + bad)})
    return rows


def _reviewer_role_sets(project):
    """Tập user_id có vai trò QC1 và QC2 (gồm cả PM vì PM bao hàm QC2)."""
    qc1_ids: set[int] = set()
    qc2_ids: set[int] = set()
    for user_id, role in RoleAssignment.objects.filter(
        project=project, role__in=(Role.QC1, Role.QC2, Role.PROJECT_MANAGER)
    ).values_list("user_id", "role"):
        if role == Role.QC1:
            qc1_ids.add(user_id)
        else:
            qc2_ids.add(user_id)
    return qc1_ids, qc2_ids


def _fallback_cvat_issues(project, jobs, start, excluded_job_ids):
    """Issue QC hợp lệ trên CVAT của các job chưa có ReviewError trong kỳ (tránh đếm trùng hai nguồn).

    Loại Auto-QC, tác giả không có vai trò QC/PM và issue chính Annotator của job tự ghi.
    """
    qc1_ids, qc2_ids = _reviewer_role_sets(project)
    reviewer_ids = qc1_ids | qc2_ids
    if not reviewer_ids:
        return [], qc1_ids, qc2_ids
    qs = CvatIssue.objects.filter(
        job__project=project,
        job__in=jobs,
        created_at__gte=start,
        is_auto_qc=False,
        owner_id__in=reviewer_ids,
    )
    if excluded_job_ids:
        qs = qs.exclude(job_id__in=excluded_job_ids)
    rows = []
    for owner_id, issue_anno_id, job_anno_id, qc1_id, job_status, primary_cat, severity in qs.values_list(
        "owner_id",
        "annotator_id",
        "job__annotator_id",
        "job__qc1_reviewer_id",
        "job__status",
        "primary_category",
        "severity",
    ):
        if owner_id is None or owner_id in (issue_anno_id, job_anno_id):
            continue
        rows.append((owner_id, qc1_id, job_status, primary_cat, severity))
    return rows, qc1_ids, qc2_ids


def _infer_cvat_issue_stage(owner_id, qc1_id, job_status, qc1_ids, qc2_ids):
    if qc1_id is not None and owner_id == qc1_id:
        return "qc1"
    in_qc1 = owner_id in qc1_ids
    in_qc2 = owner_id in qc2_ids
    if in_qc1 and not in_qc2:
        return "qc1"
    if in_qc2 and not in_qc1:
        return "qc2"
    return "qc2" if job_status in QC2_OR_LATER_STATUSES else "qc1"


def error_counts(project, jobs, start):
    """Lỗi theo danh mục, tách QC1 / QC2: [{"category", "qc1", "qc2", "total"}] giảm dần.

    Giữ ReviewError làm chuẩn; với các job chưa có ReviewError trong kỳ, bổ sung CvatIssue QC hợp lệ
    nhóm theo E1–E6 (không đếm trùng).
    """
    errors = ReviewError.objects.filter(job__in=jobs, created_at__gte=start)
    table = defaultdict(lambda: {"qc1": 0, "qc2": 0})
    review_job_ids: set[int] = set()
    for job_id, name, stage in errors.values_list("job_id", "category__name", "stage"):
        review_job_ids.add(job_id)
        table[name][stage] += 1

    fallback_rows, qc1_ids, qc2_ids = _fallback_cvat_issues(project, jobs, start, review_job_ids)
    for owner_id, qc1_id, job_status, primary_cat, _severity in fallback_rows:
        label = CVAT_CATEGORY_LABELS.get(primary_cat, "Ghi chú CVAT khác")
        stage = _infer_cvat_issue_stage(owner_id, qc1_id, job_status, qc1_ids, qc2_ids)
        table[label][stage] += 1

    rows = [{"category": k, **v, "total": v["qc1"] + v["qc2"]} for k, v in table.items()]
    return sorted(rows, key=lambda r: -r["total"])


def severity_counts(project, jobs, start):
    """Đếm lỗi theo mức độ (critical / major / minor): ReviewError + CvatIssue QC hợp lệ ở job chưa có ReviewError."""
    errors = ReviewError.objects.filter(job__in=jobs, created_at__gte=start)
    counts: Counter[str] = Counter()
    review_job_ids: set[int] = set()
    for job_id, severity in errors.values_list("job_id", "severity"):
        review_job_ids.add(job_id)
        counts[severity] += 1

    fallback_rows, _qc1_ids, _qc2_ids = _fallback_cvat_issues(project, jobs, start, review_job_ids)
    for _owner_id, _qc1_id, _job_status, _primary_cat, severity in fallback_rows:
        counts[severity] += 1

    return {key: counts.get(key, 0) for key in ("critical", "major", "minor")}


def people_quality(project, jobs, start, prev_start):
    """Chất lượng theo người (Anno: tỉ lệ bị trả về; QC1: tỉ lệ bỏ sót), kèm lỗi hay mắc và xu hướng."""
    job_map = {j.pk: j for j in jobs.select_related("annotator", "qc1_reviewer")}
    events = status_events(project, list(job_map), prev_start)
    errors = ReviewError.objects.filter(job_id__in=list(job_map), created_at__gte=start).select_related(
        "category", "job"
    )

    def rate_anno(user_id, since, until):
        sub = [e for e in events if since <= e[3] < until and job_map[e[0]].annotator_id == user_id]
        submitted = sum(1 for _, b, a, _ in sub if b in ANNO_STATES and a == JobStatus.PENDING_QC1)
        returned = sum(1 for _, b, a, _ in sub if a == JobStatus.REWORK)
        return pct(returned, submitted)

    def rate_qc1(user_id, since, until):
        samples = AuditSample.objects.filter(
            job__qc1_reviewer_id=user_id, job__project=project, reviewed_at__gte=since, reviewed_at__lt=until
        )
        s = samples.aggregate(ok=Count("id", filter=Q(result="pass")), bad=Count("id", filter=Q(result="reject")))
        return pct(s["bad"], s["ok"] + s["bad"])

    now = timezone.now()
    people = {}
    for job in job_map.values():
        if job.annotator:
            people.setdefault((job.annotator_id, "anno"), job.annotator)
        if job.qc1_reviewer:
            people.setdefault((job.qc1_reviewer_id, "qc1"), job.qc1_reviewer)
    rows = []
    for (user_id, position), user in people.items():
        fn = rate_anno if position == "anno" else rate_qc1
        current, previous = fn(user_id, start, now), fn(user_id, prev_start, start)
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
        rows.append(
            {
                "user": {"id": user.id, "username": user.username, "full_name": user.get_full_name() or user.username},
                "position": position,
                "rate": current or 0,
                "top_error": top[0][0] if top else None,
                "trend": trend,
            }
        )
    return sorted(rows, key=lambda r: (r["position"] != "anno", -r["rate"]))
