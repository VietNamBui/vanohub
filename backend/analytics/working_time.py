"""Giờ làm thực tế của Anno (từ ClickHouse của CVAT, CHỈ ĐỌC) → tốc độ object/giờ.

CVAT ghi sự kiện `send:working_time` (cột `duration`, mili giây) khi người dùng thật sự thao tác trên một job.
Ở đây chỉ cộng thời gian của ANNO đang giữ job (user CVAT = tài khoản CVAT đã liên kết của annotator), không tính
thời gian QC mở job để kiểm.

Tốc độ = object Anno làm được trong khoảng (cách tính KPI, jobs.submissions) / giờ làm của Anno trong khoảng đó.
ClickHouse không cấu hình / lỗi → trả None (dashboard hiện "—"), không làm hỏng dashboard.
"""

import logging
from collections import defaultdict
from datetime import timezone as dt_timezone

import requests
from django.conf import settings

from jobs.models import Job

from .production import output_between

logger = logging.getLogger(__name__)

QUERY = """
SELECT job_id, user_id, sum(duration) AS ms
FROM {db}.events
WHERE scope = 'send:working_time'
  AND job_id IN {{jobs:Array(UInt64)}}
  AND timestamp >= {{start:DateTime64(3)}} AND timestamp < {{end:DateTime64(3)}}
GROUP BY job_id, user_id
FORMAT JSON
"""


def available():
    return bool(settings.CLICKHOUSE_URL)


def _utc(dt):
    return dt.astimezone(dt_timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]


def _working_ms(cvat_job_ids, start, end):
    """{(cvat_job_id, cvat_user_id): mili giây} hoặc None nếu không đọc được ClickHouse."""
    if not cvat_job_ids:
        return {}
    params = {
        "param_jobs": "[" + ",".join(str(i) for i in cvat_job_ids) + "]",
        "param_start": _utc(start),
        "param_end": _utc(end),
        "readonly": "1",  # chỉ đọc: ClickHouse từ chối mọi câu lệnh ghi
    }
    try:
        response = requests.post(
            settings.CLICKHOUSE_URL,
            params=params,
            timeout=10,
            data=QUERY.format(db=settings.CLICKHOUSE_DB).encode("utf-8"),
            auth=(settings.CLICKHOUSE_USER, settings.CLICKHOUSE_PASSWORD) if settings.CLICKHOUSE_USER else None,
        )
        response.raise_for_status()
        rows = response.json().get("data", [])
    except (requests.RequestException, ValueError) as exc:
        logger.warning("ClickHouse: không đọc được giờ làm: %s", exc)
        return None
    return {(int(r["job_id"]), int(r["user_id"])): int(r["ms"]) for r in rows if r.get("user_id") is not None}


def anno_speed(project, start, end):
    """Tốc độ Anno của organization trong [start, end):
    {"objects", "hours", "per_hour", "by_user": [{"user", "objects", "hours", "per_hour"}]} — None nếu không có
    ClickHouse. per_hour = None khi chưa có giờ làm."""
    if not available():
        return None
    jobs = Job.objects.filter(
        project=project, cvat_job_id__isnull=False, annotator__cvat_account__isnull=False
    ).select_related("annotator__cvat_account")
    holder = {j.cvat_job_id: (j.annotator_id, j.annotator.cvat_account.cvat_user_id) for j in jobs}
    ms = _working_ms(list(holder), start, end)
    if ms is None:
        return None
    seconds = defaultdict(float)
    for (cvat_job, cvat_user), value in ms.items():
        user_id, annotator_cvat = holder.get(cvat_job, (None, None))
        if user_id and cvat_user == annotator_cvat:  # chỉ giờ của Anno giữ job (không tính QC)
            seconds[user_id] += value / 1000
    output = output_between(project, start, end)
    objects = {uid: v["anno"] for uid, v in output.items() if v.get("anno")}

    from accounts.models import User

    users = {u.id: u for u in User.objects.filter(pk__in=set(seconds) | set(objects))}
    by_user = []
    for uid in sorted(set(seconds) | set(objects), key=lambda i: -(objects.get(i, 0))):
        hours = seconds.get(uid, 0) / 3600
        obj = objects.get(uid, 0)
        user = users.get(uid)
        by_user.append(
            {
                "user": {"id": uid, "full_name": (user.get_full_name() or user.username) if user else "—"},
                "objects": obj,
                "hours": round(hours, 2),
                "per_hour": round(obj / hours, 1) if hours >= 1 / 60 else None,
            }
        )
    total_hours = sum(seconds.values()) / 3600
    total_objects = sum(objects.values())
    return {
        "objects": total_objects,
        "hours": round(total_hours, 2),
        "per_hour": round(total_objects / total_hours, 1) if total_hours >= 1 / 60 else None,
        "by_user": by_user,
    }
