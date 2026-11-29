from datetime import timedelta
from typing import Any

from django.db.models import Count, F, Prefetch, Q
from django.db.models.functions import Greatest
from django.utils import timezone
from rest_framework import mixins, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.response import Response

from accounts.datetime_utils import PG_INT32_MAX, parse_int_param
from accounts.pagination import StandardPagination
from accounts.permissions import Cap, ProjectScopedViewMixin
from accounts.validation import validated_dict
from jobs.models import (
    OPEN_STATUSES,
    Job,
    JobStatus,
)
from jobs.serializers import JobDetailSerializer, JobSerializer
from jobs.services import order_by_db06_priority

from ..models import Audit, AuditSample
from ..qc1 import (
    QC1_TABS,
    _exclude_qc1_four_eyes_conflicts,
    _qc1_pool_filter,
    qc1_pass,
    qc1_reject,
    start_qc1,
)
from ..serializers import (
    PassSerializer,
    Qc1RejectSerializer,
    Qc1StartSerializer,
)


class Qc1JobViewSet(
    ProjectScopedViewMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    viewsets.GenericViewSet,
):
    """Không gian làm việc Level 1 QC:
    xem hàng chờ QC1 (chặn chặt theo team ở pool), nhận kiểm tra, Pass hoặc Reject trả về Rework.
    """

    pagination_class = StandardPagination
    lookup_value_regex = r"\d+"
    required_capabilities = {"*": Cap.PERFORM_QC1}

    def get_serializer_class(self) -> Any:
        return JobDetailSerializer if self.action == "retrieve" else JobSerializer

    def _base_queryset(self) -> Any:
        return (
            Job.objects.filter(project=self.project)
            .select_related("batch", "dataset", "batch__team", "annotator", "qc1_reviewer", "project")
            .annotate(
                _active_rework_error_count=Count(
                    "review_errors",
                    filter=Q(
                        status__in=[JobStatus.REWORK, JobStatus.ANNOTATING],
                        review_errors__is_voided=False,
                        review_errors__rework_round=Greatest(F("total_rework_rounds"), F("rework_round")) - 1,
                    )
                    & (Q(rework_round__gt=0) | Q(total_rework_rounds__gt=0)),
                    distinct=True,
                )
            )
            .prefetch_related(
                Prefetch(
                    "audit_samples",
                    queryset=AuditSample.objects.filter(
                        audit__status=Audit.Status.IN_PROGRESS,
                        result=AuditSample.Result.PENDING,
                    )
                    .select_related("auditor")
                    .order_by("-id"),
                    to_attr="open_samples",
                )
            )
        )

    def _exclude_four_eyes_conflicts(self, queryset: Any, user: Any) -> Any:
        return _exclude_qc1_four_eyes_conflicts(self.project, queryset, user)

    def get_queryset(self) -> Any:
        user = self.request.user
        queryset = self._exclude_four_eyes_conflicts(self._base_queryset(), user)
        pool_filter = _qc1_pool_filter(self.project, user)

        if self.action == "retrieve":
            return queryset.filter(Q(qc1_reviewer=user) | pool_filter)

        p = self.request.query_params
        scope = p.get("scope", "mine")
        if scope == "pool":
            queryset = queryset.filter(pool_filter)
        elif scope == "all":
            queryset = queryset.filter(Q(qc1_reviewer=user) | pool_filter)
        else:
            queryset = queryset.filter(qc1_reviewer=user)

        now = timezone.now()
        tab = p.get("tab")
        if tab in QC1_TABS:
            queryset = queryset.filter(status__in=QC1_TABS[tab])
        if p.get("status"):
            queryset = queryset.filter(status__in=p["status"].split(","))
        if p.get("batch"):
            queryset = queryset.filter(batch_id=parse_int_param(p["batch"], "batch"))
        if p.get("annotator"):
            queryset = queryset.filter(annotator_id=parse_int_param(p["annotator"], "annotator"))
        if p.get("overdue") == "1":
            queryset = queryset.filter(deadline__lt=now, status__in=OPEN_STATUSES)
        if p.get("due_soon") == "1":
            queryset = queryset.filter(
                deadline__gte=now, deadline__lte=now + timedelta(hours=24), status__in=OPEN_STATUSES
            )
        if p.get("search"):
            term = p["search"].strip()
            cond = Q(name__icontains=term) | Q(batch__name__icontains=term) | Q(annotator__username__icontains=term)
            if term.isdigit():
                num = int(term)
                if num <= PG_INT32_MAX:
                    cond |= Q(cvat_job_id=num) | Q(pk=num)
            queryset = queryset.filter(cond)
        ordering = p.get("ordering")
        if ordering in {"deadline", "-deadline", "rework_round", "-rework_round", "updated_at", "-updated_at"}:
            queryset = queryset.order_by(ordering, "id")
        else:
            queryset = order_by_db06_priority(queryset, now=now)
        return queryset

    def _parse_job_pk(self, pk: Any) -> int:
        try:
            return parse_int_param(pk, "pk")
        except ValidationError as exc:
            raise NotFound("Không tìm thấy job trong organization.") from exc

    def _detail(self, job: Job) -> Response:
        fresh = self._base_queryset().get(pk=job.pk)
        return Response(JobDetailSerializer(fresh, context=self.get_serializer_context()).data)

    @action(detail=True, methods=["post"])
    def start(self, request: Any, project_id: Any, pk: Any = None) -> Response:
        """Bắt đầu kiểm tra QC1 (PENDING_QC1 -> QC1_REVIEWING; tự nhận nếu job chưa có qc1_reviewer)."""
        job_id = self._parse_job_pk(pk)
        data = validated_dict(Qc1StartSerializer(data=request.data))
        updated = start_qc1(
            job_id,
            project=self.project,
            actor=request.user,
            note=data["note"],
        )
        return self._detail(updated)

    @action(detail=True, methods=["post"], url_path="pass")
    def pass_(self, request: Any, project_id: Any, pk: Any = None) -> Response:
        """Duyệt đạt QC1 (Hybrid A2: QC1_PASSED trước confirm-qc2, PENDING_QC2 + auto sample sau confirm-qc2)."""
        job_id = self._parse_job_pk(pk)
        data = validated_dict(PassSerializer(data=request.data))
        updated = qc1_pass(
            job_id,
            project=self.project,
            actor=request.user,
            comment=data["comment"],
        )
        return self._detail(updated)

    @action(detail=True, methods=["post"])
    def reject(self, request: Any, project_id: Any, pk: Any = None) -> Response:
        """Trả về Rework từ QC1: bắt buộc ghi ít nhất 1 lỗi (ReviewError stage=qc1)."""
        job_id = self._parse_job_pk(pk)
        data = validated_dict(Qc1RejectSerializer(data=request.data, context=self.get_serializer_context()))
        updated = qc1_reject(
            job_id,
            project=self.project,
            actor=request.user,
            errors=data["errors"],
            comment=data["comment"],
            rework_scope=data["rework_scope"],
        )
        return self._detail(updated)
