from typing import Any, cast

from django.db import IntegrityError, transaction
from django.db.models import Count, IntegerField, OuterRef, Q, Subquery, Value
from django.db.models.functions import Coalesce
from django.utils import timezone
from rest_framework import mixins, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.response import Response

from accounts.datetime_utils import app_timezone, format_rfc3339_utc, parse_int_param
from accounts.models import Role
from accounts.pagination import OptionalPagination
from accounts.permissions import Cap, ProjectScopedViewMixin
from accounts.validation import validated_dict
from analytics.kpi import evaluate_batch_delivery_cl12
from cvat_integration.assignee import schedule_assignee_push
from cvat_integration.client import CvatError, sanitize_cvat_gateway_error
from cvat_integration.sync import dataset_labels
from cvat_integration.workflow import sync_if_stale
from jobs.models import OPEN_STATUSES, Job, JobStatus
from quality.issues import acceptance_blocking_batch_ids, acceptance_blocking_issues_for_jobs
from quality.models import AuditSample
from quality.qc2 import ensure_qc2_sample

from ..models import (
    ActivityLog,
    Batch,
    Dataset,
    DataStatus,
    UserNotification,
)
from ..notifications import (
    BLOCKING_QC2_STATUSES,
    notify_deadline_changed,
    notify_review_needed,
    project_users_with_roles,
)
from ..serializers import (
    BatchNoteSerializer,
    BatchSerializer,
    DatasetSerializer,
)

QC2_NON_BLOCKING_STATUSES = {
    JobStatus.QC1_PASSED,
    JobStatus.PENDING_QC2,
    JobStatus.APPROVED,
    JobStatus.DELIVERED,
}


def _set_status(obj, new_status, *, project, actor, action, note=""):
    before = obj.status
    if before == DataStatus.DELIVERED:
        raise ValidationError("Đã bàn giao, không thể thay đổi trạng thái.")
    if before == new_status:
        raise ValidationError(f"Đối tượng đã ở trạng thái {new_status}.")
    obj.status = new_status
    obj.save(update_fields=["status"])
    ActivityLog.record(
        project=project,
        actor=actor,
        action=action,
        target=obj,
        before={"status": before},
        after={"status": new_status},
        note=note,
    )


class DatasetViewSet(
    ProjectScopedViewMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.UpdateModelMixin,
    viewsets.GenericViewSet,
):
    """"Project" (CVAT project) của organization. Không tạo / xoá trên VanoHub: tạo trên CVAT rồi đồng bộ về."""

    serializer_class = DatasetSerializer
    required_capabilities = {"list": Cap.VIEW_JOBS, "retrieve": Cap.VIEW_JOBS, "*": Cap.MANAGE_DATA}

    def list(self, request, *args, **kwargs):
        sync_if_stale(self.project, request.user)
        return super().list(request, *args, **kwargs)

    def _base_queryset(self):
        return Dataset.objects.filter(project=self.project).annotate(
            task_count=Count("batches", distinct=True),
            delivered_batch_count=Count(
                "batches",
                filter=Q(batches__status=DataStatus.DELIVERED),
                distinct=True,
            ),
            job_count=Count("jobs", distinct=True),
            done_count=Count(
                "jobs",
                filter=Q(jobs__status__in=[JobStatus.APPROVED, JobStatus.DELIVERED]),
                distinct=True,
            ),
            delivered_count=Count(
                "jobs",
                filter=Q(jobs__status=JobStatus.DELIVERED),
                distinct=True,
            ),
        )

    def get_serializer_context(self) -> dict[str, Any]:
        context = super().get_serializer_context()
        blocked_batches = acceptance_blocking_batch_ids(self.project) if self.project.issue_gate_enabled else set()
        ready_by_dataset: dict[int, int] = {}
        active_batches = (
            Batch.objects.filter(project=self.project, status=DataStatus.ACTIVE, dataset__status=DataStatus.ACTIVE)
            .annotate(
                job_count=_batch_job_count_sq(),
                approved_count=_batch_job_count_sq(Q(status=JobStatus.APPROVED)),
                locked_jobs=_batch_job_count_sq(Q(is_locked=True)),
                pending_qc2_samples=_batch_pending_sample_count_sq(),
            )
            .only("id", "dataset_id")
        )
        ready_candidates = [
            batch
            for batch in active_batches
            if batch.job_count > 0
            and batch.approved_count == batch.job_count
            and batch.locked_jobs == 0
            and batch.pending_qc2_samples == 0
            and batch.pk not in blocked_batches
        ]
        cl12_by_batch = (
            evaluate_batch_delivery_cl12(self.project, [b.pk for b in ready_candidates]) if ready_candidates else {}
        )
        for batch in ready_candidates:
            if cl12_by_batch[batch.pk]["status"] != "fail":
                ready_by_dataset[batch.dataset_id] = ready_by_dataset.get(batch.dataset_id, 0) + 1
        context["ready_batch_counts"] = ready_by_dataset
        return context

    def get_queryset(self) -> Any:
        queryset = self._base_queryset()
        status_filter = self.request.query_params.get("status")
        if status_filter:
            queryset = queryset.filter(status=status_filter)
        search = self.request.query_params.get("search")
        if search:
            queryset = queryset.filter(name__icontains=search)
        return queryset

    def get_object(self):
        lookup_url_kwarg = self.lookup_url_kwarg or self.lookup_field
        try:
            parse_int_param(self.kwargs.get(lookup_url_kwarg), "pk")
        except ValidationError as exc:
            raise NotFound("Không tìm thấy project trong organization.") from exc
        return super().get_object()

    def update(self, request, *args, **kwargs):
        partial = kwargs.pop("partial", False)
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        self.perform_update(serializer)
        fresh = self._base_queryset().get(pk=instance.pk)
        return Response(self.get_serializer(fresh).data)

    def perform_update(self, serializer):
        instance = cast(Dataset, serializer.instance)
        with transaction.atomic():
            locked = (
                Dataset.objects.select_for_update(of=("self",))
                .filter(pk=instance.pk, project=self.project)
                .first()
            )
            if locked is None:
                raise NotFound("Không tìm thấy project trong organization.")
            if locked.status != DataStatus.ACTIVE:
                raise ValidationError("Project đã khoá hoặc đã bàn giao, không thể chỉnh sửa.")
            before_desc = locked.description
            before_deadline = locked.deadline
            before_override = locked.sampling_rate_override
            serializer.instance = locked
            dataset = cast(Dataset, serializer.save())
            before_changes: dict[str, Any] = {}
            after_changes: dict[str, Any] = {}
            if dataset.description != before_desc:
                before_changes["description"] = before_desc
                after_changes["description"] = dataset.description
            if dataset.deadline != before_deadline:
                before_changes["deadline"] = format_rfc3339_utc(before_deadline)
                after_changes["deadline"] = format_rfc3339_utc(dataset.deadline)
            if dataset.sampling_rate_override != before_override:
                before_changes["sampling_rate_override"] = before_override
                after_changes["sampling_rate_override"] = dataset.sampling_rate_override
            if after_changes:
                ActivityLog.record(
                    project=self.project,
                    actor=self.request.user,
                    action="dataset.update",
                    target=dataset,
                    before=before_changes,
                    after=after_changes,
                )

    @action(detail=True)
    def labels(self, request, project_id, pk=None):
        """Bộ nhãn của CVAT project (đặt trên CVAT) — chỉ đọc."""
        dataset = self.get_object()
        if not dataset.cvat_project_id:
            return Response({"labels": [], "detail": "Project này không gắn CVAT."})
        try:
            return Response({"labels": dataset_labels(dataset)})
        except CvatError as exc:
            return Response({"labels": [], "detail": sanitize_cvat_gateway_error(exc)})

    def _set_dataset_status(self, request, pk, new_status, action_name):
        try:
            dataset_pk = parse_int_param(pk, "pk")
        except ValidationError as exc:
            raise NotFound("Không tìm thấy project trong organization.") from exc
        with transaction.atomic():
            dataset = (
                Dataset.objects.select_for_update(of=("self",))
                .filter(pk=dataset_pk, project=self.project)
                .first()
            )
            if dataset is None:
                raise NotFound("Không tìm thấy project trong organization.")
            _set_status(dataset, new_status, project=self.project, actor=request.user, action=action_name)
        fresh = self._base_queryset().get(pk=dataset.pk)
        return Response(self.get_serializer(fresh).data)

    @action(detail=True, methods=["post"])
    def lock(self, request, project_id, pk=None):
        return self._set_dataset_status(request, pk, DataStatus.LOCKED, "dataset.lock")

    @action(detail=True, methods=["post"])
    def unlock(self, request, project_id, pk=None):
        return self._set_dataset_status(request, pk, DataStatus.ACTIVE, "dataset.unlock")


def _batch_job_count_sq(extra_filter: Q | None = None) -> Coalesce:
    qs = Job.objects.filter(batch_id=OuterRef("pk"))
    if extra_filter is not None:
        qs = qs.filter(extra_filter)
    return Coalesce(
        Subquery(qs.order_by().values("batch_id").annotate(c=Count("id")).values("c")[:1]),
        Value(0),
        output_field=IntegerField(),
    )


def _batch_pending_sample_count_sq() -> Coalesce:
    qs = AuditSample.objects.filter(audit__batch_id=OuterRef("pk"), result=AuditSample.Result.PENDING)
    return Coalesce(
        Subquery(qs.order_by().values("audit__batch_id").annotate(c=Count("id")).values("c")[:1]),
        Value(0),
        output_field=IntegerField(),
    )


class BatchViewSet(
    ProjectScopedViewMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.UpdateModelMixin,
    viewsets.GenericViewSet,
):
    """"Task" (CVAT task). Không tạo trên VanoHub — đồng bộ từ CVAT. PM đặt deadline, team, khoá/mở, xác nhận QC2."""

    serializer_class = BatchSerializer
    pagination_class = OptionalPagination
    required_capabilities = {
        "list": Cap.VIEW_PROJECT,
        "retrieve": Cap.VIEW_JOBS,
        "confirm_qc2": Cap.MANAGE_DATA,
        "*": Cap.MANAGE_DATA,
    }

    def list(self, request, *args, **kwargs):
        sync_if_stale(self.project, request.user)
        return super().list(request, *args, **kwargs)

    def _base_queryset(self):
        done = [JobStatus.APPROVED, JobStatus.DELIVERED]
        now = timezone.now()
        return (
            Batch.objects.filter(project=self.project)
            .select_related("team", "dataset", "qc2_confirmed_by")
            .annotate(
                job_count=_batch_job_count_sq(),
                done_count=_batch_job_count_sq(Q(status__in=done)),
                qc1_passed_count=_batch_job_count_sq(Q(status=JobStatus.QC1_PASSED)),
                blocking_qc2_count=_batch_job_count_sq(Q(status__in=BLOCKING_QC2_STATUSES)),
                pending_qc2_count=_batch_job_count_sq(Q(status=JobStatus.PENDING_QC2)),
                escalated_count=_batch_job_count_sq(Q(is_escalated=True)),
                overdue_count=_batch_job_count_sq(Q(deadline__lt=now, status__in=OPEN_STATUSES)),
                in_progress_count=_batch_job_count_sq(Q(status__in=OPEN_STATUSES)),
                locked_jobs=_batch_job_count_sq(Q(is_locked=True)),
                pending_qc2_samples=_batch_pending_sample_count_sq(),
            )
            .order_by("dataset__name", "name")
        )

    def get_queryset(self) -> Any:
        queryset = self._base_queryset()
        params = self.request.query_params
        if params.get("dataset"):
            queryset = queryset.filter(dataset_id=parse_int_param(params["dataset"], "dataset"))
        if params.get("status"):
            queryset = queryset.filter(status=params["status"])
        if params.get("search"):
            queryset = queryset.filter(name__icontains=params["search"])
        return queryset

    def get_object(self):
        lookup_url_kwarg = self.lookup_url_kwarg or self.lookup_field
        try:
            parse_int_param(self.kwargs.get(lookup_url_kwarg), "pk")
        except ValidationError as exc:
            raise NotFound("Không tìm thấy task trong organization.") from exc
        return super().get_object()

    def get_serializer_context(self) -> dict[str, Any]:
        context = super().get_serializer_context()
        if self.project.issue_gate_enabled:
            context["blocked_batch_ids"] = acceptance_blocking_batch_ids(self.project)
        return context

    def update(self, request, *args, **kwargs):
        partial = kwargs.pop("partial", False)
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        self.perform_update(serializer)
        fresh = self._base_queryset().get(pk=instance.pk)
        return Response(self.get_serializer(fresh).data)

    def perform_update(self, serializer):
        instance = cast(Batch, serializer.instance)
        try:
            with transaction.atomic():
                dataset_id = (
                    Batch.objects.filter(pk=instance.pk, project=self.project)
                    .values_list("dataset_id", flat=True)
                    .first()
                )
                if dataset_id is None:
                    raise NotFound("Không tìm thấy task trong organization.")
                locked_dataset = (
                    Dataset.objects.select_for_update(of=("self",))
                    .filter(pk=dataset_id, project=self.project)
                    .first()
                )
                locked_batch = (
                    Batch.objects.select_for_update(of=("self",))
                    .select_related("team", "dataset", "qc2_confirmed_by")
                    .filter(pk=instance.pk, project=self.project)
                    .first()
                )
                if locked_batch is None or locked_dataset is None or locked_batch.dataset_id != locked_dataset.id:
                    raise NotFound("Không tìm thấy task trong organization.")
                if locked_batch.status != DataStatus.ACTIVE:
                    raise ValidationError("Task đã khoá hoặc đã bàn giao, không thể chỉnh sửa.")
                if locked_dataset.status != DataStatus.ACTIVE:
                    raise ValidationError("Project của task đã khoá hoặc đã bàn giao, không thể chỉnh sửa.")
                before_deadline = locked_batch.deadline
                before_team = locked_batch.team
                serializer.instance = locked_batch
                vdata = serializer.validated_data
                deadline_note = (vdata.pop("deadline_note", "") or "").strip()
                extra_save: dict[str, Any] = {}
                if "team" in vdata and vdata["team"] != before_team:
                    if not vdata["team"]:
                        extra_save["assigned_at"] = None
                    elif not vdata.get("assigned_at"):
                        extra_save["assigned_at"] = timezone.now()
                batch = cast(Batch, serializer.save(**extra_save))
                target_jobs: list[Job] = []
                if batch.deadline != before_deadline:
                    # Deadline đặt theo task → khoá Batch → Job theo thứ tự id trước khi cập nhật.
                    target_jobs = list(
                        Job.objects.select_for_update(of=("self",))
                        .select_related("annotator", "qc1_reviewer", "batch")
                        .filter(batch=batch, is_locked=False)
                        .exclude(status__in=[JobStatus.APPROVED, JobStatus.DELIVERED])
                        .order_by("id")
                    )
                    if target_jobs:
                        Job.objects.filter(pk__in=[j.pk for j in target_jobs]).update(deadline=batch.deadline)
                if batch.team_id != (before_team and before_team.id):
                    ActivityLog.record(
                        project=self.project,
                        actor=self.request.user,
                        action="batch.assign_team",
                        target=batch,
                        before={"team": before_team and before_team.name},
                        after={"team": batch.team and batch.team.name},
                    )
                if batch.deadline != before_deadline:
                    ActivityLog.record(
                        project=self.project,
                        actor=self.request.user,
                        action="batch.deadline",
                        target=batch,
                        before={"deadline": format_rfc3339_utc(before_deadline)},
                        after={"deadline": format_rfc3339_utc(batch.deadline)},
                        note=deadline_note,
                    )
                    with timezone.override(app_timezone()):
                        notify_deadline_changed(
                            self.project,
                            old_deadline=before_deadline,
                            new_deadline=batch.deadline,
                            reason=deadline_note,
                            actor=self.request.user,
                            batch=batch,
                            affected_jobs=target_jobs,
                        )
        except IntegrityError as exc:
            raise ValidationError("Không thể cập nhật task do dữ liệu tham chiếu không hợp lệ.") from exc

    def _set_batch_status(self, request, pk, new_status, action_name):
        note = validated_dict(BatchNoteSerializer(data=request.data))["note"].strip()
        try:
            batch_pk = parse_int_param(pk, "pk")
        except ValidationError as exc:
            raise NotFound("Không tìm thấy task trong organization.") from exc
        with transaction.atomic():
            dataset_id = (
                Batch.objects.filter(pk=batch_pk, project=self.project)
                .values_list("dataset_id", flat=True)
                .first()
            )
            if dataset_id is None:
                raise NotFound("Không tìm thấy task trong organization.")
            dataset = (
                Dataset.objects.select_for_update(of=("self",))
                .filter(pk=dataset_id, project=self.project)
                .first()
            )
            batch = (
                Batch.objects.select_for_update(of=("self",))
                .filter(pk=batch_pk, project=self.project)
                .first()
            )
            if batch is None or dataset is None or batch.dataset_id != dataset.id:
                raise NotFound("Không tìm thấy task trong organization.")
            if new_status == DataStatus.ACTIVE and dataset.status != DataStatus.ACTIVE:
                raise ValidationError("Project của task đang bị khoá hoặc đã bàn giao — mở khoá Project trước.")
            _set_status(batch, new_status, project=self.project, actor=request.user, action=action_name, note=note)
        fresh = self._base_queryset().get(pk=batch.pk)
        return Response(self.get_serializer(fresh).data)

    @action(detail=True, methods=["post"])
    def lock(self, request, project_id, pk=None):
        return self._set_batch_status(request, pk, DataStatus.LOCKED, "batch.lock")

    @action(detail=True, methods=["post"])
    def unlock(self, request, project_id, pk=None):
        return self._set_batch_status(request, pk, DataStatus.ACTIVE, "batch.unlock")

    @action(detail=True, methods=["post"], url_path="confirm-qc2")
    def confirm_qc2(self, request, project_id, pk=None):
        """PM xác nhận chuyển cả task sang QC2 khi 100% job trong task đã đạt QC1 (không có job khoá)."""
        note = validated_dict(BatchNoteSerializer(data=request.data))["note"].strip()
        try:
            batch_pk = parse_int_param(pk, "pk")
        except ValidationError as exc:
            raise NotFound("Không tìm thấy task trong organization.") from exc

        with transaction.atomic():
            dataset_id = (
                Batch.objects.filter(pk=batch_pk, project=self.project)
                .values_list("dataset_id", flat=True)
                .first()
            )
            if dataset_id is None:
                raise NotFound("Không tìm thấy task trong organization.")
            dataset = (
                Dataset.objects.select_for_update(of=("self",))
                .filter(pk=dataset_id, project=self.project)
                .first()
            )
            batch = (
                Batch.objects.select_for_update(of=("self",))
                .filter(pk=batch_pk, project=self.project)
                .first()
            )
            if batch is None or dataset is None or batch.dataset_id != dataset.id:
                raise NotFound("Không tìm thấy task trong organization.")
            if batch.status != DataStatus.ACTIVE:
                raise ValidationError("Task đã khoá hoặc đã bàn giao.")
            if dataset.status != DataStatus.ACTIVE:
                raise ValidationError("Project của task đã khoá hoặc đã bàn giao.")

            jobs = list(Job.objects.select_for_update(of=("self",)).filter(batch=batch).order_by("id"))
            if not jobs:
                raise ValidationError("Task chưa có job nào.")
            locked_count = sum(1 for j in jobs if j.is_locked)
            if locked_count > 0:
                raise ValidationError("Task còn job đang bị khoá — mở khoá trước khi xác nhận chuyển QC2.")
            blocking_count = sum(1 for j in jobs if j.status not in QC2_NON_BLOCKING_STATUSES)
            if blocking_count > 0:
                raise ValidationError(
                    f"Còn {blocking_count} job chưa đạt QC1 — chỉ xác nhận chuyển QC2 khi 100% job trong task đã đạt QC1."
                )
            ready_jobs = [
                j
                for j in jobs
                if j.status == JobStatus.QC1_PASSED
                or (j.status == JobStatus.PENDING_QC2 and batch.qc2_confirmed_at is None)
            ]
            if not ready_jobs:
                raise ValidationError("Task không có job nào ở trạng thái Đạt QC1 cần chuyển sang QC2.")
            issue_blockers = acceptance_blocking_issues_for_jobs(self.project, jobs)
            if issue_blockers:
                ids_str = ", ".join(f"#{b.cvat_issue_id}" for b in issue_blockers[:5])
                raise ValidationError(
                    f"Không thể xác nhận chuyển QC2 vì còn {len(issue_blockers)} issue chưa xử lý ({ids_str})."
                )

            now = timezone.now()
            transitioned_ids = [j.pk for j in ready_jobs]
            Job.objects.filter(pk__in=transitioned_ids).update(status=JobStatus.PENDING_QC2, updated_at=now)
            for job in ready_jobs:
                job.status = JobStatus.PENDING_QC2
                job.updated_at = now
            batch.qc2_confirmed_by = request.user
            batch.qc2_confirmed_at = now
            batch.save(update_fields=["qc2_confirmed_by", "qc2_confirmed_at"])

            for job in ready_jobs:
                ensure_qc2_sample(job)

            UserNotification.objects.filter(
                project=self.project,
                category=UserNotification.Category.REVIEW_NEEDED,
                is_pinned_pending=True,
            ).filter(
                Q(job_id__in=transitioned_ids)
                | Q(batch=batch)
                | Q(
                    job__isnull=True,
                    batch__isnull=True,
                    title__in=[
                        f"Task {batch.name} sẵn sàng xác nhận chuyển QC2",
                        f"Batch {batch.name} sẵn sàng xác nhận chuyển QC2",
                    ],
                )
            ).update(is_pinned_pending=False)

            ActivityLog.record(
                project=self.project,
                actor=request.user,
                action="batch.confirm_qc2",
                target=batch,
                after={"moved_to_pending_qc2": len(transitioned_ids)},
                note=note,
            )
            recipients = project_users_with_roles(self.project, Role.PROJECT_MANAGER, Role.QC2)
            notify_review_needed(
                self.project,
                recipients,
                title=f"Task {batch.name} đã được xác nhận chuyển QC2",
                body=f"{len(transitioned_ids)} job đã sẵn sàng kiểm tra QC2.",
                action_url=f"/projects/{self.project.id}/qc2/work",
                batch=batch,
                actor=request.user,
            )
            schedule_assignee_push(transitioned_ids)

        fresh = self._base_queryset().get(pk=batch.pk)
        return Response(self.get_serializer(fresh).data)
