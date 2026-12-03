"""Ghi nhận sản lượng Anno: số object của job theo thời gian (ObjectCountLog) + từng lần nộp (AnnotationSubmission).

Sản lượng KPI (CHỐT 2026-11-29): mỗi object chỉ tính một lần, vào ngày nó xuất hiện trong job — cập nhật cả
trong lúc làm (mỗi lần Anno lưu trên CVAT), không cần chờ nộp. Mỗi bản ghi số object được tính phần chênh
so với bản ghi trước của cùng job, cho người giữ job lúc đó.
"""

from django.db.models import F, OuterRef, Q, Subquery, Sum, Value
from django.db.models.functions import Coalesce
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from .models import AnnotationSubmission, ObjectCountLog

# Job đang ở bước Anno trên CVAT (chưa bắt đầu / đang làm / bị trả về): đếm lại object mỗi lần được lưu.
ANNO_STATES = ("new", "in progress", "rejected")
_HOLDER = object()  # mặc định của log_object_count: ghi cho người đang giữ job


def cvat_time(cvat_job, now=None):
    """`updated_date` của job CVAT (CVAT đổi mỗi lần lưu annotation / đổi state). Không đọc được → lúc này.
    Không bao giờ muộn hơn lúc này (phòng đồng hồ CVAT lệch)."""
    now = now or timezone.now()
    raw = cvat_job.get("updated_date")
    value = parse_datetime(raw) if isinstance(raw, str) else None
    return min(value, now) if value else now


# Giờ nộp thật = lần đổi cuối của job CVAT (chính là lúc chuyển sang completed).
cvat_submitted_at = cvat_time


def log_object_count(job, count, at, kind=ObjectCountLog.Kind.WORK, annotator_id=_HOLDER):
    """Ghi số object của job nếu khác lần ghi trước. Mặc định ghi cho người đang giữ job;
    annotator_id=None = mốc không tính cho ai (baseline)."""
    if not job.pk or count is None:
        return None
    last = ObjectCountLog.objects.filter(job=job).order_by("-counted_at", "-id").first()
    if last and last.object_count == count:
        return None
    if last and at < last.counted_at:
        at = last.counted_at  # giữ thứ tự thời gian để phần chênh tính đúng
    return ObjectCountLog.objects.create(
        job=job,
        annotator_id=job.annotator_id if annotator_id is _HOLDER else annotator_id,
        counted_at=at,
        object_count=count,
        kind=kind,
    )


def track_progress(job, cvat_job, client):
    """Gọi khi đồng bộ (sau apply_cvat_job): job CVAT vừa được lưu (updated_date đổi) và đang ở bước Anno
    → đếm lại object, ghi nhận sản lượng ngay cả khi chưa nộp. Trả về True nếu job cần save."""
    if "updated_date" not in cvat_job:
        return False
    updated = cvat_time(cvat_job)
    if job.cvat_updated_at == updated:
        return False
    # Lần đầu VanoHub thấy job này mà chưa có số liệu nào (vd. job đang làm dở lúc mới nâng cấp): không biết
    # object có từ ngày nào → chỉ ghi làm mốc, không tính cho ai (tránh dồn hết vào hôm nay).
    first_seen = job.cvat_updated_at is None and not job.object_logs.exists()
    job.cvat_updated_at = updated
    if client is not None and job.cvat_job_id and job.cvat_stage == "annotation" and job.cvat_state in ANNO_STATES:
        try:
            count = client.count_job_objects(job.cvat_job_id)
        except Exception:  # CVAT lỗi → để trống mốc, lần đồng bộ sau đếm lại
            job.cvat_updated_at = None
            return True
        job.object_count = count
        if first_seen:
            log_object_count(job, count, updated, ObjectCountLog.Kind.BASELINE, annotator_id=None)
        else:
            log_object_count(job, count, updated)
    return True


def record_submission(job, submitted_at, object_count, source=AnnotationSubmission.Source.CVAT):
    """Lưu lần nộp của vòng hiện tại (job.rework_round) + số object lúc nộp.
    Gặp lại cùng vòng (đồng bộ lặp) → cập nhật, không nhân đôi."""
    if not job.pk:
        return None
    submission, _ = AnnotationSubmission.objects.update_or_create(
        job=job,
        round=job.rework_round,
        defaults={
            "annotator_id": job.annotator_id,
            "submitted_at": submitted_at,
            "object_count": object_count or 0,
            "source": source,
        },
    )
    log_object_count(job, object_count or 0, submitted_at, ObjectCountLog.Kind.SUBMIT)
    return submission


def credited_logs(project, start, end):
    """Bản ghi số object trong [start, end) của người làm (bỏ baseline), kèm `credited` = phần chênh so với
    bản ghi trước của cùng job = số object được tính KPI."""
    previous = (
        ObjectCountLog.objects.filter(
            Q(job=OuterRef("job")),
            Q(counted_at__lt=OuterRef("counted_at")) | Q(counted_at=OuterRef("counted_at"), id__lt=OuterRef("id")),
        )
        .order_by("-counted_at", "-id")
        .values("object_count")[:1]
    )
    return ObjectCountLog.objects.filter(
        job__project=project, counted_at__gte=start, counted_at__lt=end, annotator__isnull=False
    ).annotate(credited=F("object_count") - Coalesce(Subquery(previous), Value(0)))


def credited_objects(project, start, end):
    """Tổng object được tính KPI của cả organization trong [start, end)."""
    return credited_logs(project, start, end).aggregate(n=Sum("credited"))["n"] or 0
