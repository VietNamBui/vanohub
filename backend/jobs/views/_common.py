
from django.db.models import Count, F, Prefetch, Q
from django.db.models.functions import Greatest
from rest_framework.exceptions import NotFound

from accounts.datetime_utils import (
    PG_INT32_MAX,
    parse_int_param,
)
from projects.models import ActivityLog
from quality.models import Audit, AuditSample

from ..models import (
    Job,
    JobStatus,
)


def _parse_pk(raw, not_found_message="Không tìm thấy bản ghi trong organization."):
    try:
        pk = int(raw)
    except (TypeError, ValueError) as exc:
        raise NotFound(not_found_message) from exc
    if pk < 1 or pk > PG_INT32_MAX:
        raise NotFound(not_found_message)
    return pk


def _parse_int_list(raw: str, field_name: str) -> list[int]:
    return [parse_int_param(part, field_name) for part in raw.split(",")]


def _base_job_queryset(project):
    return (
        Job.objects.filter(project=project)
        .select_related("batch", "dataset", "annotator", "qc1_reviewer", "project")
        .annotate(
            _active_rework_error_count=Count(
                "review_errors",
                filter=(
                    Q(
                        status__in=[JobStatus.REWORK, JobStatus.ANNOTATING],
                        review_errors__rework_round=Greatest(F("total_rework_rounds"), F("rework_round")) - 1,
                        review_errors__is_voided=False,
                    )
                    & (Q(rework_round__gt=0) | Q(total_rework_rounds__gt=0))
                ),
                distinct=True,
            )
        )
        .prefetch_related(
            Prefetch(
                "audit_samples",
                queryset=AuditSample.objects.filter(audit__status=Audit.Status.IN_PROGRESS)
                .select_related("auditor")
                .order_by("id"),
                to_attr="open_samples",
            ),
            Prefetch(
                "events",
                queryset=ActivityLog.objects.filter(action__in=["job.assign", "qc2.assign_auditor"]).order_by(
                    "created_at", "id"
                ),
                to_attr="assign_events",
            ),
            Prefetch(
                "audit_samples",
                queryset=AuditSample.objects.all(),
                to_attr="all_samples",
            ),
        )
    )
