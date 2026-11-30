from collections import defaultdict
from datetime import timedelta
from typing import Any, cast

from django.db import IntegrityError, transaction
from django.db.models import Count, IntegerField, OuterRef, Q, Subquery, Value
from django.db.models.functions import Coalesce
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import mixins, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.response import Response

from accounts.datetime_utils import app_timezone, format_rfc3339_utc, parse_int_param
from accounts.pagination import OptionalPagination
from accounts.permissions import Cap, ProjectScopedViewMixin
from accounts.validation import validated_dict
from analytics.kpi import evaluate_batch_delivery_cl12, evaluate_single_batch_cl12
from cvat_integration.assignee import schedule_assignee_push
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
from ..notifications import notify_escalated, notify_pm_rework_unassigned, notify_rework
from ..serializers import (
    DeliveryReopenSerializer,
    DeliverySerializer,
)
from .data import _batch_job_count_sq, _batch_pending_sample_count_sq


class DeliveryViewSet(
    ProjectScopedViewMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.CreateModelMixin,
    mixins.UpdateModelMixin,
    viewsets.GenericViewSet,
):
    """Bàn giao theo task: mọi job của task ở trạng thái Đã duyệt, không bị khoá, không còn lượt QC2 chờ kiểm."""

    serializer_class = DeliverySerializer
    pagination_class = OptionalPagination
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]
    required_capabilities = {
        "list": [Cap.MANAGE_DELIVERY, Cap.VIEW_DASHBOARD],
        "retrieve": [Cap.MANAGE_DELIVERY, Cap.VIEW_DASHBOARD],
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
            .select_related("batch__dataset", "delivered_by", "reopened_by")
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
        cl12_by_batch = evaluate_batch_delivery_cl12(self.project, [b.id for b in batches]) if batches else {}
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
            cl12 = cl12_by_batch[b.id]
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
                "cl12_status": cl12["status"],
                "cl12_reasons": cl12["reasons"],
                "open_critical_errors": cl12["open_critical_errors"],
                "cl12_measured_samples": cl12.get("measured_samples", 0),
                "cl12_total_samples": cl12.get("total_decided_samples", 0),
                "cl12_coverage_pct": cl12.get("coverage_pct"),
                "cl12_requires_override": bool(cl12.get("has_cvat_jobs") and cl12["status"] == "pending"),
                "ready": (
                    b.status == DataStatus.ACTIVE
                    and b.dataset.status == DataStatus.ACTIVE
                    and b.job_count > 0
                    and b.approved_count == b.job_count
                    and b.pending_qc2_samples == 0
                    and b.locked_jobs == 0
                    and blocking_issues == 0
                    and cl12["status"] != "fail"
                ),
            })
        return Response(rows)

    def perform_create(self, serializer):
        validated = validated_dict(serializer)
        batch_id = validated["batch"].pk
        override_reason = (validated.get("cl12_override_reason") or "").strip()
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
                if batch.status == DataStatus.DELIVERED or Delivery.objects.filter(
                    batch=batch, reopened_at__isnull=True
                ).exists():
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
                cl12 = evaluate_single_batch_cl12(self.project, batch.pk)
                if cl12["status"] == "fail":
                    reason_text = "; ".join(r["message"] for r in cl12["reasons"])
                    raise ValidationError(f"Không đạt cổng chất lượng bàn giao (CL12): {reason_text}.")
                requires_override = bool(cl12.get("has_cvat_jobs") and cl12["status"] == "pending")
                if requires_override and len(override_reason) < 5:
                    raise ValidationError({
                        "cl12_override_reason": (
                            "Task CVAT chưa đủ dữ liệu đo CL12 — nhập lý do ghi đè tối thiểu 5 ký tự để bàn giao."
                        )
                    })
                save_kwargs: dict[str, Any] = {
                    "project": self.project,
                    "batch": batch,
                    "delivered_by": self.request.user,
                }
                if requires_override and not (validated.get("note") or "").strip():
                    save_kwargs["note"] = f"[CL12 override] {override_reason}"
                delivery = cast(
                    Delivery,
                    serializer.save(**save_kwargs),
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
                after_payload: dict[str, Any] = {
                    "delivery": delivery.id,
                    "jobs": job_count,
                    "recipient": delivery.recipient,
                    "output_path": delivery.output_path,
                }
                if requires_override:
                    after_payload["cl12_override_reason"] = override_reason
                ActivityLog.record(
                    project=self.project,
                    actor=self.request.user,
                    action="batch.deliver",
                    target=batch,
                    after=after_payload,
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

    @extend_schema(request=DeliveryReopenSerializer, responses={200: DeliverySerializer})
    @action(detail=True, methods=["post"])
    def reopen(self, request, project_id, pk=None):
        """Mở lại một bản ghi bàn giao (P3A): giữ lịch sử Delivery cũ, mở lại task về ACTIVE và trả job về REWORK."""
        try:
            delivery_pk = parse_int_param(pk, "pk")
        except ValidationError as exc:
            raise NotFound("Không tìm thấy bản ghi bàn giao.") from exc

        data = validated_dict(DeliveryReopenSerializer(data=request.data))
        reason = data["reason"]
        requested_job_ids: list[int] | None = data.get("job_ids")
        rework_scope: str = data["rework_scope"]

        refs = (
            Delivery.objects.filter(pk=delivery_pk, project=self.project)
            .values("batch_id", "batch__dataset_id")
            .first()
        )
        if refs is None:
            raise NotFound("Không tìm thấy bản ghi bàn giao.")

        with transaction.atomic():
            # Khoá chuẩn PostgreSQL: Dataset → Batch → Job (theo id tăng dần) → Delivery.
            dataset = (
                Dataset.objects.select_for_update(of=("self",))
                .filter(pk=refs["batch__dataset_id"], project=self.project)
                .first()
            )
            batch = (
                Batch.objects.select_for_update(of=("self",))
                .filter(pk=refs["batch_id"], project=self.project)
                .first()
            )
            if dataset is None or batch is None or batch.dataset_id != dataset.pk:
                raise NotFound("Không tìm thấy bản ghi bàn giao.")

            jobs = list(
                Job.objects.select_for_update(of=("self",))
                .select_related("batch", "annotator", "qc1_reviewer")
                .filter(batch=batch)
                .order_by("id")
            )
            delivery = (
                Delivery.objects.select_for_update(of=("self",))
                .filter(pk=delivery_pk, project=self.project, batch=batch)
                .first()
            )
            if delivery is None:
                raise NotFound("Không tìm thấy bản ghi bàn giao.")
            if delivery.reopened_at is not None:
                raise ValidationError("Bản ghi bàn giao này đã được mở lại trước đó.")
            if batch.status != DataStatus.DELIVERED:
                raise ValidationError("Task không ở trạng thái Đã bàn giao.")
            if dataset.status != DataStatus.ACTIVE:
                raise ValidationError("Project đang bị khoá — mở khoá Project trước khi mở lại bàn giao.")
            if not jobs:
                raise ValidationError("Task không có job nào để mở lại.")

            if requested_job_ids is not None:
                batch_job_ids = {j.pk for j in jobs}
                invalid = [jid for jid in requested_job_ids if jid not in batch_job_ids]
                if invalid:
                    raise ValidationError({"job_ids": f"Job #{invalid[0]} không thuộc task bàn giao này."})
                target_id_set = set(requested_job_ids)
                target_jobs = [j for j in jobs if j.pk in target_id_set]
                other_jobs = [j for j in jobs if j.pk not in target_id_set]
            else:
                target_jobs = jobs
                other_jobs = []

            now = timezone.now()
            delivery.reopened_at = now
            delivery.reopened_by = request.user
            delivery.reopen_reason = reason
            delivery.save(update_fields=["reopened_at", "reopened_by", "reopen_reason"])

            # Giữ nguyên batch.qc2_confirmed_at để job sau khi qua QC1 vào thẳng PENDING_QC2 (Hybrid A2).
            batch.status = DataStatus.ACTIVE
            batch.save(update_fields=["status"])

            if other_jobs:
                Job.objects.filter(pk__in=[j.pk for j in other_jobs]).update(
                    status=JobStatus.APPROVED,
                    updated_at=now,
                )
                for other_job in other_jobs:
                    ActivityLog.record(
                        project=self.project,
                        actor=request.user,
                        action="job.status",
                        target=other_job,
                        job=other_job,
                        before={"status": JobStatus.DELIVERED},
                        after={
                            "status": JobStatus.APPROVED,
                            "event": "delivery.reopen",
                            "delivery_id": delivery.pk,
                        },
                        note=reason,
                    )

            scope_note = (
                "Phạm vi: toàn bộ task"
                if not other_jobs
                else f"Phạm vi: {len(target_jobs)}/{len(jobs)} job trong task"
            )
            rework_job_ids: list[int] = []
            for job in target_jobs:
                prev_status = job.status
                cleared_inactive = False
                prev_annotator_name = ""
                if job.annotator is not None and not job.annotator.is_active:
                    prev_annotator_name = job.annotator.username
                    job.annotator = None
                    cleared_inactive = True
                job.status = JobStatus.REWORK
                job.rework_round += 1
                job.total_rework_rounds = max(job.total_rework_rounds + 1, job.rework_round)
                job.rework_scope = rework_scope
                job.round_credited_objects = 0
                job.last_counted_objects = max(job.last_counted_objects, job.object_count)
                newly_escalated = False
                if job.rework_round > self.project.max_rework_rounds and not job.is_escalated:
                    job.is_escalated = True
                    newly_escalated = True
                job.updated_at = now
                update_fields = [
                    "status",
                    "rework_round",
                    "total_rework_rounds",
                    "rework_scope",
                    "round_credited_objects",
                    "last_counted_objects",
                    "is_escalated",
                    "updated_at",
                ]
                if cleared_inactive:
                    update_fields.append("annotator")
                job.save(update_fields=update_fields)
                rework_job_ids.append(job.pk)
                after_payload: dict[str, Any] = {
                    "status": JobStatus.REWORK,
                    "event": "delivery.reopen",
                    "delivery_id": delivery.pk,
                    "rework_round": job.rework_round,
                    "rework_scope": rework_scope,
                    "escalated": job.is_escalated,
                }
                if cleared_inactive:
                    after_payload["annotator_cleared_inactive"] = True
                ActivityLog.record(
                    project=self.project,
                    actor=request.user,
                    action="job.status",
                    target=job,
                    job=job,
                    before={"status": prev_status},
                    after=after_payload,
                    note=reason,
                )
                with timezone.override(app_timezone()):
                    notify_rework(
                        self.project,
                        job,
                        stage_label="Bàn giao (mở lại)",
                        reason=reason,
                        rework_scope=rework_scope,
                        scope_note=scope_note,
                        actor=request.user,
                        include_qc1=True,
                    )
                if cleared_inactive:
                    notify_pm_rework_unassigned(self.project, job, previous_username=prev_annotator_name)
                if newly_escalated:
                    notify_escalated(self.project, job, actor=request.user)

            ActivityLog.record(
                project=self.project,
                actor=request.user,
                action="delivery.reopen",
                target=batch,
                before={"status": DataStatus.DELIVERED, "delivery_id": delivery.pk},
                after={
                    "status": DataStatus.ACTIVE,
                    "delivery_id": delivery.pk,
                    "rework_job_ids": rework_job_ids,
                    "restored_approved_job_ids": [j.pk for j in other_jobs],
                },
                note=reason,
            )
            if rework_job_ids:
                schedule_assignee_push(rework_job_ids)

        fresh = self.get_queryset().get(pk=delivery_pk)
        return Response(self.get_serializer(fresh).data)
