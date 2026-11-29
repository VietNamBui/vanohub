from collections import defaultdict
from datetime import timedelta
from typing import Any, cast

from django.db import IntegrityError, transaction
from django.db.models import Count, IntegerField, OuterRef, Q, Subquery, Value
from django.db.models.functions import Coalesce
from django.utils import timezone
from rest_framework import mixins, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.response import Response

from accounts.datetime_utils import format_rfc3339_utc, parse_int_param
from accounts.permissions import Cap, ProjectScopedViewMixin
from accounts.validation import validated_dict
from jobs.models import Job, JobStatus
from quality.issues import acceptance_blocking_issues_for_jobs
from quality.models import Audit, AuditSample

from ..models import (
    ActivityLog,
    Batch,
    Dataset,
    DataStatus,
    Delivery,
    UserNotification,
)
from ..serializers import (
    DeliverySerializer,
)
from .data import _batch_job_count_sq, _batch_pending_sample_count_sq


class DeliveryViewSet(
    ProjectScopedViewMixin,
    mixins.ListModelMixin,
    mixins.CreateModelMixin,
    mixins.UpdateModelMixin,
    viewsets.GenericViewSet,
):
    """Bàn giao theo task: mọi job của task ở trạng thái Đã duyệt, không bị khoá, không còn lượt QC2 chờ kiểm."""

    serializer_class = DeliverySerializer
    required_capabilities = {
        "list": [Cap.MANAGE_DELIVERY, Cap.VIEW_DASHBOARD],
        "candidates": [Cap.MANAGE_DELIVERY, Cap.VIEW_DASHBOARD],
        "*": Cap.MANAGE_DELIVERY,
    }

    def get_queryset(self) -> Any:
        job_count_sq = Coalesce(
            Subquery(
                Job.objects.filter(batch_id=OuterRef("batch_id"))
                .order_by()
                .values("batch_id")
                .annotate(c=Count("id"))
                .values("c")[:1]
            ),
            Value(0),
            output_field=IntegerField(),
        )
        return (
            Delivery.objects.filter(project=self.project)
            .select_related("batch__dataset", "delivered_by")
            .annotate(job_count=job_count_sq)
        )

    def get_object(self) -> Any:
        lookup_url_kwarg = self.lookup_url_kwarg or self.lookup_field
        try:
            parse_int_param(self.kwargs.get(lookup_url_kwarg), "pk")
        except ValidationError as exc:
            raise NotFound("Không tìm thấy bản ghi bàn giao.") from exc
        return super().get_object()

    @action(detail=False)
    def candidates(self, request, project_id):
        """Các task chưa bàn giao + mức độ sẵn sàng + trạng thái hạn bàn giao (DH07)."""
        now = timezone.now()
        soon_cutoff = now + timedelta(hours=24)
        in_progress_audits_sq = Coalesce(
            Subquery(
                Audit.objects.filter(batch_id=OuterRef("pk"), status=Audit.Status.IN_PROGRESS)
                .order_by()
                .values("batch_id")
                .annotate(c=Count("id"))
                .values("c")[:1]
            ),
            Value(0),
            output_field=IntegerField(),
        )
        batches = list(
            Batch.objects.filter(project=self.project)
            .exclude(status=DataStatus.DELIVERED)
            .select_related("dataset")
            .annotate(
                job_count=_batch_job_count_sq(),
                approved_count=_batch_job_count_sq(Q(status=JobStatus.APPROVED)),
                locked_jobs=_batch_job_count_sq(Q(is_locked=True)),
                pending_qc2_samples=_batch_pending_sample_count_sq(),
                in_progress_audits=in_progress_audits_sq,
            )
        )
        blocking_by_batch: dict[int, int] = defaultdict(int)
        if self.project.issue_gate_enabled and batches:
            batch_ids = [b.id for b in batches]
            batch_jobs = list(Job.objects.filter(project=self.project, batch_id__in=batch_ids).only("id", "batch_id"))
            job_to_batch = {j.pk: j.batch_id for j in batch_jobs}
            for ji in acceptance_blocking_issues_for_jobs(self.project, batch_jobs):
                b_id = job_to_batch.get(ji.job_id)
                if b_id is not None:
                    blocking_by_batch[b_id] += 1
        rows: list[dict[str, Any]] = []
        for b in batches:
            if not b.deadline:
                due_state = "none"
            elif b.deadline < now:
                due_state = "overdue"
            elif b.deadline <= soon_cutoff:
                due_state = "soon"
            else:
                due_state = "normal"
            blocking_issues = blocking_by_batch.get(b.id, 0)
            rows.append({
                "batch": b.id,
                "batch_name": b.name,
                "dataset_name": b.dataset.name,
                "status": b.status,
                "dataset_status": b.dataset.status,
                "deadline": format_rfc3339_utc(b.deadline),
                "is_overdue": bool(b.deadline and b.deadline < now),
                "due_state": due_state,
                "job_count": b.job_count,
                "approved_count": b.approved_count,
                "locked_jobs": b.locked_jobs,
                "pending_qc2_samples": b.pending_qc2_samples,
                "in_progress_audits": getattr(b, "in_progress_audits", 0),
                # Giữ khoá open_audits theo số mẫu QC2 chờ kiểm để tương thích UI DeliveryPage.tsx hiện tại.
                "open_audits": b.pending_qc2_samples,
                "blocking_issues": blocking_issues,
                "ready": (
                    b.status == DataStatus.ACTIVE
                    and b.dataset.status == DataStatus.ACTIVE
                    and b.job_count > 0
                    and b.approved_count == b.job_count
                    and b.pending_qc2_samples == 0
                    and b.locked_jobs == 0
                    and blocking_issues == 0
                ),
            })
        return Response(rows)

    def perform_create(self, serializer):
        batch_id = validated_dict(serializer)["batch"].pk
        try:
            with transaction.atomic():
                dataset_id = (
                    Batch.objects.filter(pk=batch_id, project=self.project)
                    .values_list("dataset_id", flat=True)
                    .first()
                )
                if dataset_id is None:
                    raise ValidationError({"batch": "Task không thuộc organization này."})
                dataset = (
                    Dataset.objects.select_for_update(of=("self",))
                    .filter(pk=dataset_id, project=self.project)
                    .first()
                )
                batch = (
                    Batch.objects.select_for_update(of=("self",))
                    .filter(pk=batch_id, project=self.project)
                    .first()
                )
                if batch is None or dataset is None or batch.dataset_id != dataset.id:
                    raise ValidationError("Task vừa thay đổi project, vui lòng thử lại.")
                if batch.status == DataStatus.DELIVERED or Delivery.objects.filter(batch=batch).exists():
                    raise ValidationError("Task đã được bàn giao.")
                if batch.status != DataStatus.ACTIVE or dataset.status != DataStatus.ACTIVE:
                    raise ValidationError("Task hoặc Project đang bị khoá — mở khoá trước khi ghi nhận bàn giao.")
                jobs = list(Job.objects.select_for_update(of=("self",)).filter(batch=batch).order_by("id"))
                job_count = len(jobs)
                approved_count = sum(1 for j in jobs if j.status == JobStatus.APPROVED)
                locked_jobs = sum(1 for j in jobs if j.is_locked)
                if job_count == 0 or approved_count != job_count:
                    raise ValidationError("Chỉ bàn giao được khi mọi job trong task đã ở trạng thái Đã duyệt.")
                if locked_jobs > 0:
                    raise ValidationError("Task còn job đang bị khoá — mở khoá trước khi bàn giao.")
                if AuditSample.objects.filter(audit__batch=batch, result=AuditSample.Result.PENDING).exists():
                    raise ValidationError("Task còn lượt QC2 chưa kiểm.")
                issue_blockers = acceptance_blocking_issues_for_jobs(self.project, jobs)
                if issue_blockers:
                    ids_str = ", ".join(f"#{b.cvat_issue_id}" for b in issue_blockers[:5])
                    raise ValidationError(
                        f"Không thể bàn giao vì còn {len(issue_blockers)} issue chưa xử lý ({ids_str})."
                    )
                delivery = cast(
                    Delivery,
                    serializer.save(project=self.project, batch=batch, delivered_by=self.request.user),
                )
                Job.objects.filter(pk__in=[j.pk for j in jobs]).update(
                    status=JobStatus.DELIVERED,
                    updated_at=timezone.now(),
                )
                batch.status = DataStatus.DELIVERED
                batch.save(update_fields=["status"])
                # Bàn giao xong → chốt các đợt QC2 đang mở của task và gỡ ghim thông báo chờ duyệt của task.
                batch.audits.filter(status=Audit.Status.IN_PROGRESS).update(
                    status=Audit.Status.COMPLETED, completed_at=timezone.now()
                )
                UserNotification.objects.filter(
                    project=self.project,
                    category=UserNotification.Category.REVIEW_NEEDED,
                    is_pinned_pending=True,
                ).filter(
                    Q(batch=batch)
                    | Q(job__batch=batch)
                    | Q(
                        job__isnull=True,
                        batch__isnull=True,
                        title__in=[
                            f"Task {batch.name} đã được xác nhận chuyển QC2",
                            f"Task {batch.name} sẵn sàng xác nhận chuyển QC2",
                            f"Batch {batch.name} sẵn sàng xác nhận chuyển QC2",
                        ],
                    )
                ).update(is_pinned_pending=False)
                ActivityLog.record(
                    project=self.project,
                    actor=self.request.user,
                    action="batch.deliver",
                    target=batch,
                    after={
                        "delivery": delivery.id,
                        "jobs": job_count,
                        "recipient": delivery.recipient,
                        "output_path": delivery.output_path,
                    },
                )
        except IntegrityError as exc:
            raise ValidationError("Task đã được bàn giao.") from exc

    def perform_update(self, serializer):
        allowed = {"recipient", "output_path", "note", "client_feedback"}
        validated = validated_dict(serializer)
        extra = set(validated) - allowed
        if extra:
            raise ValidationError(f"Không được sửa: {', '.join(sorted(extra))}")
        instance = cast(Delivery, serializer.instance)
        with transaction.atomic():
            locked = (
                Delivery.objects.select_for_update(of=("self",))
                .select_related("batch__dataset", "delivered_by")
                .filter(pk=instance.pk, project=self.project)
                .first()
            )
            if locked is None:
                raise NotFound("Không tìm thấy bản ghi bàn giao.")
            before = {field: getattr(locked, field) for field in validated}
            serializer.instance = locked
            delivery = cast(Delivery, serializer.save())
            after = {field: getattr(delivery, field) for field in validated}
            changed = {k: v for k, v in after.items() if before.get(k) != v}
            if changed:
                ActivityLog.record(
                    project=self.project,
                    actor=self.request.user,
                    action="delivery.update",
                    target=delivery,
                    before={k: before[k] for k in changed},
                    after=changed,
                )
