"""Giờ làm thực tế của Anno (từ ClickHouse của CVAT, CHỈ ĐỌC) → tốc độ object/giờ.

CVAT ghi sự kiện `send:working_time` (cột `duration`, mili giây) khi người dùng thật sự thao tác trên một job.
Ở đây chỉ cộng thời gian của ANNO đang giữ job (user CVAT = tài khoản CVAT đã liên kết của annotator), không tính
thời gian QC mở job để kiểm.

Tốc độ = object Anno làm được trong khoảng (cách tính KPI, jobs.submissions) / giờ làm của Anno trong khoảng đó.
ClickHouse không cấu hình / lỗi → trả None (dashboard hiện "—"), không làm hỏng dashboard.
"""

import logging
import re
from collections import defaultdict
from datetime import UTC
from urllib.parse import urlparse

import requests
from django.conf import settings

from config.settings import redact_secrets
from jobs.models import Job

from .production import output_between

logger = logging.getLogger(__name__)

_CLICKHOUSE_DB_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")

QUERY = """
SELECT job_id, user_id, sum(duration) AS ms
FROM {db}.events
WHERE scope = 'send:working_time'
  AND job_id IN {{jobs:Array(UInt64)}}
  AND timestamp >= {{start:DateTime64(3)}} AND timestamp < {{end:DateTime64(3)}}
GROUP BY job_id, user_id
FORMAT JSON
"""


def _validate_clickhouse_url(url: str) -> bool:
    """Kiểm tra CLICKHOUSE_URL: chỉ chấp nhận http(s)://<host>[:port][/path], không chứa thông tin đăng nhập."""
    raw_input = url or ""
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_input):
        logger.warning("ClickHouse: CLICKHOUSE_URL chứa ký tự điều khiển không hợp lệ.")
        return False
    raw = raw_input.strip()
    if not raw:
        return False
    if any(ch.isspace() for ch in raw):
        logger.warning("ClickHouse: CLICKHOUSE_URL chứa khoảng trắng không hợp lệ.")
        return False
    try:
        parsed = urlparse(raw)
        port = parsed.port
    except ValueError:
        logger.warning("ClickHouse: CLICKHOUSE_URL không hợp lệ.")
        return False
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        logger.warning("ClickHouse: CLICKHOUSE_URL không hợp lệ: cần dạng http(s)://<host>.")
        return False
    if parsed.username is not None or parsed.password is not None:
        logger.warning("ClickHouse: CLICKHOUSE_URL không được chứa thông tin đăng nhập trong URL.")
        return False
    if parsed.query or parsed.fragment or "?" in raw or "#" in raw:
        logger.warning("ClickHouse: CLICKHOUSE_URL không được chứa query string hoặc fragment.")
        return False
    if port is not None and not (1 <= port <= 65535):
        logger.warning("ClickHouse: CLICKHOUSE_URL có port ngoài phạm vi 1..65535.")
        return False
    return True


def _validate_clickhouse_db(db: object) -> bool:
    if not isinstance(db, str) or not _CLICKHOUSE_DB_RE.fullmatch(db):
        logger.warning("ClickHouse: CLICKHOUSE_DB không hợp lệ.")
        return False
    return True


def available():
    return _validate_clickhouse_url(getattr(settings, "CLICKHOUSE_URL", "")) and _validate_clickhouse_db(
        getattr(settings, "CLICKHOUSE_DB", "")
    )


def _utc(dt):
    return dt.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]


def _working_ms(cvat_job_ids, start, end):
    """{(cvat_job_id, cvat_user_id): mili giây} hoặc None nếu không đọc được ClickHouse."""
    raw_url = getattr(settings, "CLICKHOUSE_URL", "") or ""
    db = getattr(settings, "CLICKHOUSE_DB", "")
    if not (_validate_clickhouse_url(raw_url) and _validate_clickhouse_db(db)):
        return None
    url = raw_url.strip()
    if not cvat_job_ids:
        return {}
    params = {
        "param_jobs": "[" + ",".join(str(int(i)) for i in cvat_job_ids) + "]",
        "param_start": _utc(start),
        "param_end": _utc(end),
        "readonly": "1",  # chỉ đọc: ClickHouse từ chối mọi câu lệnh ghi
    }
    try:
        with requests.Session() as session:
            session.trust_env = False
            response = session.post(
                url,
                params=params,
                timeout=10,
                allow_redirects=False,
                data=QUERY.format(db=db).encode("utf-8"),
                auth=(settings.CLICKHOUSE_USER, settings.CLICKHOUSE_PASSWORD) if settings.CLICKHOUSE_USER else None,
            )
        status_code = getattr(response, "status_code", None)
        if isinstance(status_code, int) and not isinstance(status_code, bool) and 300 <= status_code < 400:
            logger.warning("ClickHouse: từ chối chuyển hướng HTTP %s.", status_code)
            return None
        response.raise_for_status()
        rows = response.json().get("data", [])
    except (requests.RequestException, ValueError) as exc:
        logger.warning("ClickHouse: không đọc được giờ làm: %s", redact_secrets(str(exc)))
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
