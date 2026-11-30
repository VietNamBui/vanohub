"""Truy vấn sản lượng Annotator thống nhất từ sổ chuẩn `DailyOutputRecord` (theo `recorded_at`).

Mọi màn Dashboard PM, Dashboard Annotator, Nhân sự/Team và KPI (`analytics/kpi.py`) đọc chung một sổ
`DailyOutputRecord` — bảo toàn quy tắc tính rework (partial error-target & full rework) và độ chính xác theo giờ.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from django.db.models import Sum
from django.db.models.functions import TruncDate
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from accounts.datetime_utils import app_timezone

from .models import DailyOutputRecord


def cvat_time(cvat_job: Any, now: datetime | None = None) -> datetime:
    """Lấy updated_date từ CVAT job (hoặc now nếu trống), không muộn hơn now."""
    now = now or timezone.now()
    raw = cvat_job.get("updated_date") if isinstance(cvat_job, dict) else getattr(cvat_job, "updated_date", None)
    value: datetime | None = None
    if isinstance(raw, datetime):
        value = raw
    elif isinstance(raw, str) and raw:
        value = parse_datetime(raw)
    if value is not None and timezone.is_naive(value):
        value = timezone.make_aware(value)
    return min(value, now) if value is not None else now


def _records_in_window(project: Any, start: datetime, end: datetime) -> Any:
    return DailyOutputRecord.objects.filter(
        project=project,
        recorded_at__gte=start,
        recorded_at__lt=end,
    )


def credited_objects(project: Any, start: datetime, end: datetime) -> int:
    """Tổng số object làm thêm trong [start, end) trên toàn organization."""
    if end <= start:
        return 0
    total = _records_in_window(project, start, end).aggregate(total=Sum("object_count"))["total"] or 0
    return max(0, int(total))


def credited_by_user(project: Any, start: datetime, end: datetime) -> dict[int, int]:
    """{user_id: credited_objects} trong [start, end) bằng 1 câu truy vấn tổng hợp."""
    if end <= start:
        return {}
    rows = (
        _records_in_window(project, start, end)
        .filter(user__isnull=False)
        .values_list("user_id")
        .annotate(total=Sum("object_count"))
    )
    return {int(uid): max(0, int(val or 0)) for uid, val in rows if uid is not None}


def credited_daily_for_project(project: Any, start: datetime, end: datetime) -> dict[date, int]:
    """{date: credited_objects} toàn organization theo ngày giờ Việt Nam bằng 1 truy vấn nhóm."""
    if end <= start:
        return {}
    tz = app_timezone()
    rows = (
        _records_in_window(project, start, end)
        .annotate(day=TruncDate("recorded_at", tzinfo=tz))
        .values_list("day")
        .annotate(total=Sum("object_count"))
    )
    return {day: max(0, int(val or 0)) for day, val in rows if day is not None}


def credited_daily_for_user(project: Any, user_id: int, start: datetime, end: datetime) -> dict[date, int]:
    """{date: credited_objects} theo ngày giờ Việt Nam bằng 1 truy vấn nhóm."""
    if end <= start:
        return {}
    tz = app_timezone()
    rows = (
        _records_in_window(project, start, end)
        .filter(user_id=user_id)
        .annotate(day=TruncDate("recorded_at", tzinfo=tz))
        .values_list("day")
        .annotate(total=Sum("object_count"))
    )
    return {day: max(0, int(val or 0)) for day, val in rows if day is not None}
