"""Data Queue: luồng job Anno → QC1 → QC2 → Hoàn thành, mỗi bước chia 3 ô (ĐỀ XUẤT, chưa chốt):

    Chưa assign   — job ở bước này nhưng chưa có người giữ bước đó;
    Chưa bắt đầu  — đã có người, chưa mở job (CVAT state new; Anno: cả job bị trả về chưa mở lại);
    Đang làm      — người giữ đã mở job trên CVAT (state in progress).

    Quá hạn       — job ở bước này đã quá hạn (trùng được với 3 ô trên, không cộng vào tổng của bước).

Bàn giao: Chờ bàn giao = đã duyệt (acceptance · completed), Đã bàn giao = đã Deliver.

Mỗi ô có một khoá (vd. "anno_waiting") để trang Job lọc đúng danh sách khi PM bấm vào ô đó.
"""

from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from .models import JobStatus

STAGES = ("anno", "qc1", "qc2")
BUCKETS = ("unassigned", "waiting", "doing")


def _qc2_assigned():
    from quality.models import Audit, AuditSample  # import trễ: quality import jobs

    return Exists(
        AuditSample.objects.filter(
            job=OuterRef("pk"),
            result=AuditSample.Result.PENDING,
            auditor__isnull=False,
            audit__status=Audit.Status.IN_PROGRESS,
        )
    )


def pipeline_filter(key):
    """Q lọc job cho một ô của Data Queue, None nếu khoá không hợp lệ. Ô QC2 cần annotate thêm `qc2_assigned`."""
    anno = Q(status__in=[JobStatus.PENDING_ANNOTATION, JobStatus.ANNOTATING, JobStatus.REWORK])
    qc1 = Q(status__in=[JobStatus.PENDING_QC1, JobStatus.QC1_REVIEWING])
    qc2 = Q(status=JobStatus.PENDING_QC2)
    started = Q(cvat_state="in progress")
    late = Q(deadline__lt=timezone.now())
    return {
        "anno_unassigned": anno & Q(annotator__isnull=True),
        "anno_waiting": anno & Q(annotator__isnull=False) & ~Q(status=JobStatus.ANNOTATING),
        "anno_doing": Q(status=JobStatus.ANNOTATING, annotator__isnull=False),
        "qc1_unassigned": qc1 & Q(qc1_reviewer__isnull=True),
        "qc1_waiting": Q(status=JobStatus.PENDING_QC1, qc1_reviewer__isnull=False),
        "qc1_doing": Q(status=JobStatus.QC1_REVIEWING, qc1_reviewer__isnull=False),
        "qc2_unassigned": qc2 & Q(qc2_assigned=False),
        "qc2_waiting": qc2 & Q(qc2_assigned=True) & ~started,
        "qc2_doing": qc2 & Q(qc2_assigned=True) & started,
        "anno_overdue": anno & late,
        "qc1_overdue": qc1 & late,
        "qc2_overdue": qc2 & late,
        "done": Q(status__in=[JobStatus.APPROVED, JobStatus.DELIVERED]),
        "handover_waiting": Q(status=JobStatus.APPROVED),
        "handover_delivered": Q(status=JobStatus.DELIVERED),
    }.get(key)


def with_qc2_assigned(queryset):
    return queryset.annotate(qc2_assigned=_qc2_assigned())


def filter_pipeline(queryset, key):
    condition = pipeline_filter(key)
    if condition is None:
        return queryset
    return with_qc2_assigned(queryset).filter(condition)


def pipeline_counts(jobs):
    """{"anno": {"unassigned", "waiting", "doing", "total", "overdue"}, "qc1": {...}, "qc2": {...}, "done": n,
    "handover": {"waiting", "delivered"}}. "overdue" trùng với các ô khác nên không cộng vào "total"."""
    jobs = with_qc2_assigned(jobs)
    result = {}
    for stage in STAGES:
        row = {bucket: jobs.filter(pipeline_filter(f"{stage}_{bucket}")).count() for bucket in BUCKETS}
        row["total"] = sum(row.values())
        row["overdue"] = jobs.filter(pipeline_filter(f"{stage}_overdue")).count()
        result[stage] = row
    result["done"] = jobs.filter(pipeline_filter("done")).count()
    result["handover"] = {
        "waiting": jobs.filter(pipeline_filter("handover_waiting")).count(),
        "delivered": jobs.filter(pipeline_filter("handover_delivered")).count(),
    }
    return result
