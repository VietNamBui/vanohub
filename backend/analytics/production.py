"""Số liệu theo người dùng chung cho Nhân sự, Team, hộp thoại Giao job / Giao QC2.

ĐỀ XUẤT (chưa chốt):
- Sản lượng hôm nay:
    Anno = số object người đó làm thêm trong hôm nay — cập nhật mỗi lần lưu trên CVAT, không cần chờ nộp;
           mỗi object chỉ tính một lần, sửa sau rework chỉ tính phần chênh (CHỐT 2026-11-29, jobs.submissions);
    QC1  = số job người đó cho qua QC1 hôm nay;
    QC2  = số lượt QC2 người đó chấm xong hôm nay.
- Job đang giữ = job chưa xong mà người đó đang là người phụ trách ở bước hiện tại.
- Trạng thái: Offline = không dùng VanoHub trong 24 giờ; Quá tải = đang giữ ≥ overload_job_threshold job;
  còn lại Onboard.
"""

from datetime import timedelta

from django.db.models import Count, Sum
from django.utils import timezone

from jobs.models import STAGE_STATUSES, Job, JobStatus
from jobs.submissions import credited_logs
from quality.models import AuditSample

OFFLINE_AFTER = timedelta(hours=24)


def start_of_today():
    now = timezone.localtime()
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


def held_jobs(project):
    """{user_id: {"anno": n, "qc1": n, "qc2": n, "total": n}}"""
    held = {}

    def add(rows, key):
        for user_id, n in rows:
            if user_id:
                entry = held.setdefault(user_id, {"anno": 0, "qc1": 0, "qc2": 0, "total": 0})
                entry[key] += n
                entry["total"] += n

    jobs = Job.objects.filter(project=project, is_locked=False)
    add(jobs.filter(status__in=STAGE_STATUSES["annotation"]).values_list("annotator").annotate(n=Count("id")), "anno")
    add(jobs.filter(status__in=STAGE_STATUSES["qc1"]).values_list("qc1_reviewer").annotate(n=Count("id")), "qc1")
    add(
        AuditSample.objects.filter(
            audit__project=project, result=AuditSample.Result.PENDING, job__status=JobStatus.PENDING_QC2
        )
        .values_list("auditor")
        .annotate(n=Count("id")),
        "qc2",
    )
    return held


def output_between(project, start, end=None):
    """{user_id: {"anno": object, "qc1": job, "qc2": job}} trong khoảng [start, end)."""
    end = end or timezone.now() + timedelta(seconds=1)
    out = {}

    def put(user_id, key, value):
        if user_id:
            out.setdefault(user_id, {"anno": 0, "qc1": 0, "qc2": 0})[key] += value or 0

    jobs = Job.objects.filter(project=project)
    # Anno: số object tăng thêm trong khoảng (cập nhật mỗi lần Anno lưu trên CVAT, kể cả chưa nộp) → người giữ job lúc đó.
    for user_id, n in credited_logs(project, start, end).values_list("annotator").annotate(n=Sum("credited")):
        put(user_id, "anno", n)
    for user_id, n in (
        jobs.filter(qc1_completed_at__gte=start, qc1_completed_at__lt=end)
        .values_list("qc1_reviewer")
        .annotate(n=Count("id"))
    ):
        put(user_id, "qc1", n)
    for user_id, n in (
        AuditSample.objects.filter(audit__project=project, reviewed_at__gte=start, reviewed_at__lt=end)
        .values_list("reviewed_by")
        .annotate(n=Count("id"))
    ):
        put(user_id, "qc2", n)
    return out


def daily_output(project, user_id, days):
    """Sản lượng từng ngày của một người trong `days` ngày gần nhất: [{"date", "anno", "qc1", "qc2"}]."""
    today = start_of_today()
    result = []
    for offset in range(days - 1, -1, -1):
        start = today - timedelta(days=offset)
        values = output_between(project, start, start + timedelta(days=1)).get(user_id, {})
        result.append(
            {
                "date": start.date().isoformat(),
                "anno": values.get("anno", 0),
                "qc1": values.get("qc1", 0),
                "qc2": values.get("qc2", 0),
            }
        )
    return result


def kpi_targets(project):
    return {"anno": project.kpi_annotation_target, "qc1": project.kpi_qc1_target, "qc2": project.kpi_qc2_target}


# Vị trí chính để tính KPI khi một người giữ nhiều vai trò: ưu tiên việc "nặng" hơn.
PRIMARY_ORDER = ("qc2", "qc1", "anno")
ROLE_KEY = {"annotator": "anno", "qc1": "qc1", "qc2": "qc2"}


def primary_position(direct_roles):
    keys = {ROLE_KEY[r] for r in direct_roles if r in ROLE_KEY}
    for key in PRIMARY_ORDER:
        if key in keys:
            return key
    return "anno"


def member_status(user, held_total, project, now=None):
    now = now or timezone.now()
    if user.last_seen_at is None or now - user.last_seen_at > OFFLINE_AFTER:
        return "offline"
    if held_total >= project.overload_job_threshold:
        return "overloaded"
    return "onboard"


def kpi_line(key, output, targets):
    """{"value", "target", "unit", "percent"} cho vị trí `key`."""
    value = output.get(key, 0)
    target = targets.get(key) or 0
    return {
        "key": key,
        "value": value,
        "target": target,
        "unit": "object" if key == "anno" else "job",
        "percent": round(value * 100 / target) if target else 0,
    }
