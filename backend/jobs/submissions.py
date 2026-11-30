"""Ghi nhận sản lượng Anno: số object của job theo thời gian (ObjectCountLog) + từng lần nộp (AnnotationSubmission).

Nguyên tắc bảo vệ biên quyền hạn (chỉ Annotator sửa nhãn; QC1/QC2 chỉ đánh dấu & xác nhận issue):
- ObjectCountLog chỉ ghi cho Annotator khi job ở bước Annotation (kind=WORK / SUBMIT).
- Khi QC trả về hoặc phát hiện object_count trôi ngoài bước Annotation → ghi mốc BASELINE (annotator_id=None)
  để không bao giờ tính nhầm sản lượng cho Annotator hay làm sai lệch KPI.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from django.db.models import F, OuterRef, Sum, Value
from django.db.models.functions import Coalesce, TruncDate
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from accounts.datetime_utils import app_timezone

from .models import AnnotationSubmission, Job, ObjectCountLog

_HOLDER = object()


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


def log_object_count(
    job: Job,
    count: int | None,
    at: datetime | None = None,
    kind: str = ObjectCountLog.Kind.WORK,
    annotator_id: Any = _HOLDER,
) -> ObjectCountLog | None:
    """Ghi số object của job nếu khác lần ghi trước. annotator_id=None = mốc BASELINE không tính sản lượng."""
    if not job.pk or count is None or count < 0:
        return None
    at = at or timezone.now()
    last = ObjectCountLog.objects.filter(job=job).order_by("-counted_at", "-id").first()
    if last is not None and last.object_count == count:
        return None
    if last is not None and at < last.counted_at:
        at = last.counted_at
    resolved_annotator = job.annotator_id if annotator_id is _HOLDER else annotator_id
    if kind == ObjectCountLog.Kind.BASELINE:
        resolved_annotator = None
    return ObjectCountLog.objects.create(
        job=job,
        annotator_id=resolved_annotator,
        counted_at=at,
        object_count=count,
        kind=kind,
    )


def record_qc_baseline(job: Job, count: int | None = None, at: datetime | None = None) -> ObjectCountLog | None:
    """Đặt mốc BASELINE (annotator_id=None) khi kết thúc review/trả về hoặc phát hiện thay đổi ngoài bước Anno."""
    target = job.object_count if count is None else count
    return log_object_count(job, target, at or timezone.now(), kind=ObjectCountLog.Kind.BASELINE, annotator_id=None)


def record_submission(
    job: Job,
    submitted_at: datetime,
    object_count: int | None,
    source: str = AnnotationSubmission.Source.CVAT,
) -> AnnotationSubmission | None:
    """Lưu lần nộp của vòng hiện tại (job.rework_round) + số object lúc nộp."""
    if not job.pk:
        return None
    safe_count = max(0, int(object_count or 0))
    round_num = max(job.total_rework_rounds, job.rework_round)
    submission, _ = AnnotationSubmission.objects.update_or_create(
        job=job,
        round=round_num,
        defaults={
            "annotator_id": job.annotator_id,
            "submitted_at": submitted_at,
            "object_count": safe_count,
            "source": source,
        },
    )
    log_object_count(job, safe_count, submitted_at, ObjectCountLog.Kind.SUBMIT)
    return submission


def credited_logs(project: Any, start: datetime, end: datetime) -> Any:
    """Các bản ghi ObjectCountLog trong [start, end) của Annotator kèm `credited = object_count - prev`."""
    prev_sq = (
        ObjectCountLog.objects.filter(job_id=OuterRef("job_id"))
        .filter(
            counted_at__lt=OuterRef("counted_at"),
        )
        .order_by("-counted_at", "-id")
        .values("object_count")[:1]
    )
    same_time_prev_sq = (
        ObjectCountLog.objects.filter(
            job_id=OuterRef("job_id"),
            counted_at=OuterRef("counted_at"),
            id__lt=OuterRef("id"),
        )
        .order_by("-id")
        .values("object_count")[:1]
    )
    previous = Coalesce(same_time_prev_sq, prev_sq, Value(0))
    return (
        ObjectCountLog.objects.filter(
            job__project=project,
            counted_at__gte=start,
            counted_at__lt=end,
            annotator__isnull=False,
        )
        .exclude(kind=ObjectCountLog.Kind.BASELINE)
        .annotate(credited=F("object_count") - previous)
    )


def credited_objects(project: Any, start: datetime, end: datetime) -> int:
    """Tổng số object làm thêm trong [start, end) trên toàn organization."""
    from .models import DailyOutputRecord

    log_qs = credited_logs(project, start, end)
    if log_qs.exists() or ObjectCountLog.objects.filter(job__project=project).exists():
        total = log_qs.aggregate(total=Sum("credited"))["total"] or 0
        return max(0, int(total))
    # Fallback tương thích ngược cho dữ liệu cũ chỉ có DailyOutputRecord.
    tz = app_timezone()
    start_day = timezone.localtime(start, tz).date()
    end_day = timezone.localtime(end, tz).date()
    fallback = (
        DailyOutputRecord.objects.filter(project=project, work_date__gte=start_day, work_date__lte=end_day)
        .aggregate(total=Sum("object_count"))["total"]
        or 0
    )
    return int(fallback)


def credited_by_user(project: Any, start: datetime, end: datetime) -> dict[int, int]:
    """{user_id: credited_objects} trong [start, end) bằng 1 câu truy vấn tổng hợp."""
    from .models import DailyOutputRecord

    if ObjectCountLog.objects.filter(job__project=project).exists():
        rows = credited_logs(project, start, end).values_list("annotator_id").annotate(total=Sum("credited"))
        return {int(uid): max(0, int(val or 0)) for uid, val in rows if uid is not None}
    tz = app_timezone()
    start_day = timezone.localtime(start, tz).date()
    end_day = timezone.localtime(end, tz).date()
    rows = (
        DailyOutputRecord.objects.filter(
            project=project,
            user__isnull=False,
            work_date__gte=start_day,
            work_date__lt=end_day if end_day > start_day else start_day,
        )
        if end_day > start_day
        else DailyOutputRecord.objects.filter(project=project, user__isnull=False, work_date=start_day)
    )
    agg = rows.values_list("user_id").annotate(total=Sum("object_count"))
    return {int(uid): int(val or 0) for uid, val in agg if uid is not None}


def credited_daily_for_project(project: Any, start: datetime, end: datetime) -> dict[date, int]:
    """{date: credited_objects} toàn organization theo ngày giờ Việt Nam bằng 1 truy vấn nhóm."""
    from .models import DailyOutputRecord

    if end <= start:
        return {}
    tz = app_timezone()
    rows = list(
        credited_logs(project, start, end)
        .annotate(day=TruncDate("counted_at", tzinfo=tz))
        .values_list("day")
        .annotate(total=Sum("credited"))
    )
    if rows or ObjectCountLog.objects.filter(job__project=project).exists():
        return {day: max(0, int(val or 0)) for day, val in rows if day is not None}
    start_day = timezone.localtime(start, tz).date()
    end_day = timezone.localtime(end - timedelta(microseconds=1), tz).date()
    fallback_rows = (
        DailyOutputRecord.objects.filter(
            project=project,
            work_date__gte=start_day,
            work_date__lte=end_day,
        )
        .values_list("work_date")
        .annotate(total=Sum("object_count"))
    )
    return {day: int(val or 0) for day, val in fallback_rows if day is not None}


def credited_daily_for_user(project: Any, user_id: int, start: datetime, end: datetime) -> dict[date, int]:
    """{date: credited_objects} theo ngày giờ Việt Nam bằng 1 câu truy vấn nhóm."""
    from .models import DailyOutputRecord

    tz = app_timezone()
    if ObjectCountLog.objects.filter(job__project=project).exists():
        rows = (
            credited_logs(project, start, end)
            .filter(annotator_id=user_id)
            .annotate(day=TruncDate("counted_at", tzinfo=tz))
            .values_list("day")
            .annotate(total=Sum("credited"))
        )
        return {day: max(0, int(val or 0)) for day, val in rows if day is not None}
    start_day = timezone.localtime(start, tz).date()
    end_day = timezone.localtime(end, tz).date()
    rows = (
        DailyOutputRecord.objects.filter(
            project=project,
            user_id=user_id,
            work_date__gte=start_day,
            work_date__lte=end_day,
        )
        .values_list("work_date")
        .annotate(total=Sum("object_count"))
    )
    return {day: int(val or 0) for day, val in rows if day is not None}
