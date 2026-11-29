"""Data Queue: luồng job Anno → QC1 → QC2 → Hoàn thành, mỗi bước chia 3 ô (unassigned / waiting / doing)."""

from __future__ import annotations

from typing import Any

from django.db.models import Count, Exists, OuterRef, Q

from .models import JobStatus

STAGES = ("anno", "qc1", "qc2")
BUCKETS = ("unassigned", "waiting", "doing")


def _qc2_assigned() -> Exists:
    from quality.models import Audit, AuditSample

    return Exists(
        AuditSample.objects.filter(
            job=OuterRef("pk"),
            result=AuditSample.Result.PENDING,
            auditor__isnull=False,
            audit__status=Audit.Status.IN_PROGRESS,
        )
    )


def pipeline_filter(key: str) -> Q | None:
    """Q lọc job cho một ô của Data Queue, None nếu khoá không hợp lệ. Ô QC2 cần annotate `qc2_assigned`."""
    anno = Q(status__in=[JobStatus.PENDING_ANNOTATION, JobStatus.ANNOTATING, JobStatus.REWORK])
    qc1 = Q(status__in=[JobStatus.PENDING_QC1, JobStatus.QC1_REVIEWING])
    qc2 = Q(status__in=[JobStatus.PENDING_QC2, JobStatus.QC1_PASSED])
    started = Q(cvat_state="in progress")
    return {
        "anno_unassigned": anno & Q(annotator__isnull=True),
        "anno_waiting": anno & Q(annotator__isnull=False) & ~Q(status=JobStatus.ANNOTATING),
        "anno_doing": Q(status=JobStatus.ANNOTATING, annotator__isnull=False),
        "qc1_unassigned": qc1 & Q(qc1_reviewer__isnull=True),
        "qc1_waiting": Q(status=JobStatus.PENDING_QC1, qc1_reviewer__isnull=False),
        "qc1_doing": Q(status=JobStatus.QC1_REVIEWING, qc1_reviewer__isnull=False),
        "qc2_unassigned": qc2 & Q(qc2_assigned=False),
        "qc2_waiting": Q(status=JobStatus.PENDING_QC2, qc2_assigned=True) & ~started,
        "qc2_doing": Q(status=JobStatus.PENDING_QC2, qc2_assigned=True) & started,
        "done": Q(status__in=[JobStatus.APPROVED, JobStatus.DELIVERED]),
    }.get(key)


def with_qc2_assigned(queryset: Any) -> Any:
    return queryset.annotate(qc2_assigned=_qc2_assigned())


def filter_pipeline(queryset: Any, key: str) -> Any:
    condition = pipeline_filter(key)
    if condition is None:
        return queryset
    return with_qc2_assigned(queryset).filter(condition)


def pipeline_counts(jobs: Any) -> dict[str, Any]:
    """{"anno": {"unassigned", "waiting", "doing", "total"}, "qc1": {...}, "qc2": {...}, "done": n} bằng 1 câu SQL."""
    annotated = with_qc2_assigned(jobs)
    agg_kwargs: dict[str, Any] = {}
    for stage in STAGES:
        for bucket in BUCKETS:
            key = f"{stage}_{bucket}"
            cond = pipeline_filter(key)
            if cond is not None:
                agg_kwargs[key] = Count("id", filter=cond)
    done_cond = pipeline_filter("done")
    assert done_cond is not None
    agg_kwargs["done"] = Count("id", filter=done_cond)

    raw = annotated.aggregate(**agg_kwargs)
    result: dict[str, Any] = {}
    for stage in STAGES:
        row = {bucket: int(raw.get(f"{stage}_{bucket}") or 0) for bucket in BUCKETS}
        row["total"] = sum(row.values())
        result[stage] = row
    result["done"] = int(raw.get("done") or 0)
    return result
