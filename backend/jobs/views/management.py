from datetime import timedelta
from typing import Any

from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework import mixins, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.datetime_utils import (
    PG_INT32_MAX,
    parse_int_param,
    parse_query_date_range,
)
from accounts.pagination import StandardPagination
from accounts.permissions import Cap, ProjectScopedViewMixin
from accounts.validation import validated_dict
from cvat_integration.assignee import schedule_assignee_push
from projects.models import ActivityLog, Batch, Dataset, DataStatus, UserNotification
from quality.models import Audit

from ..models import (
    OPEN_STATUSES,
    STAGE_STATUSES,
    Job,
    JobStatus,
)
from ..serializers import (
    AssignSerializer,
    BulkDeadlineSerializer,
    BulkMoveBatchSerializer,
    BulkSerializer,
    DeadlineSerializer,
    JobDetailSerializer,
    JobNoteSerializer,
    JobSerializer,
    ResolveEscalationSerializer,
)
from ..services import (
    ASSIGN_LOCKED_STATUSES,
    assign_job,
    ensure_editable,
    lock_job,
    set_job_deadline,
)
from ._common import _base_job_queryset, _parse_int_list, _parse_pk


class JobViewSet(ProjectScopedViewMixin, mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    """Danh sách & chi tiết Job cấp organization (PM)."""

    pagination_class = StandardPagination
    required_capabilities = {"list": Cap.VIEW_JOBS, "retrieve": Cap.VIEW_JOBS, "*": Cap.MANAGE_JOBS}

    def get_serializer_class(self) -> Any:
        return JobDetailSerializer if self.action == "retrieve" else JobSerializer

    def get_queryset(self) -> Any:
        queryset = _base_job_queryset(self.project)
        p = self.request.query_params
        now = timezone.now()
        if p.get("status"):
            queryset = queryset.filter(status__in=p["status"].split(","))
        if p.get("stage") in STAGE_STATUSES:
            queryset = queryset.filter(status__in=STAGE_STATUSES[p["stage"]])
        if p.get("batch"):
            queryset = queryset.filter(batch_id__in=_parse_int_list(p["batch"], "batch"))
        if p.get("dataset"):
            queryset = queryset.filter(dataset_id__in=_parse_int_list(p["dataset"], "dataset"))
        if p.get("assignee"):
            assignee_id = parse_int_param(p["assignee"], "assignee")
            queryset = queryset.filter(Q(annotator_id=assignee_id) | Q(qc1_reviewer_id=assignee_id))
        if p.get("annotator"):
            queryset = queryset.filter(annotator_id=parse_int_param(p["annotator"], "annotator"))
        if p.get("qc1_reviewer"):
            queryset = queryset.filter(qc1_reviewer_id=parse_int_param(p["qc1_reviewer"], "qc1_reviewer"))
        if p.get("min_rework"):
            queryset = queryset.filter(rework_round__gte=parse_int_param(p["min_rework"], "min_rework", min_value=0))
        if p.get("max_rework"):
            queryset = queryset.filter(rework_round__lte=parse_int_param(p["max_rework"], "max_rework", min_value=0))
        deadline_from, deadline_to = parse_query_date_range(
            p,
            from_key="deadline_from",
            to_key="deadline_to",
            allow_datetime=True,
        )
        if deadline_from is not None:
            queryset = queryset.filter(deadline__gte=deadline_from)
        if deadline_to is not None:
            queryset = queryset.filter(deadline__lte=deadline_to)
        if p.get("escalated") == "1":
            queryset = queryset.filter(is_escalated=True)
        if p.get("locked") == "1":
            queryset = queryset.filter(is_locked=True)
        if p.get("issue"):
            issue_num = parse_int_param(p["issue"], "issue")
            queryset = queryset.filter(Q(issues__id=issue_num) | Q(issues__cvat_issue_id=issue_num)).distinct()
        if p.get("unassigned") == "1":
            queryset = queryset.filter(annotator__isnull=True)
        if p.get("overdue") == "1":
            queryset = queryset.filter(deadline__lt=now, status__in=OPEN_STATUSES)
        if p.get("due_soon") == "1":
            queryset = queryset.filter(
                deadline__gte=now,
                deadline__lte=now + timedelta(hours=24),
                status__in=OPEN_STATUSES,
            )
        if p.get("search"):
            term = p["search"].strip()
            cond = Q(name__icontains=term) | Q(batch__name__icontains=term)
            if term.isdigit():
                num = int(term)
                if num <= PG_INT32_MAX:
                    cond |= Q(cvat_job_id=num) | Q(pk=num)
            queryset = queryset.filter(cond)
        ordering = p.get("ordering")
        if ordering in {"deadline", "-deadline", "rework_round", "-rework_round", "updated_at", "-updated_at"}:
            queryset = queryset.order_by(ordering, "id")
        else:
            queryset = queryset.order_by("deadline", "id")
        return queryset

    def _detail(self, job):
        fresh = _base_job_queryset(self.project).get(pk=job.pk)
        return Response(JobDetailSerializer(fresh, context=self.get_serializer_context()).data)

    @action(detail=True, methods=["post"])
    def assign(self, request, project_id, pk=None):
        data = validated_dict(AssignSerializer(data=request.data, context=self.get_serializer_context()))
        with transaction.atomic():
            job = lock_job(self.project, _parse_pk(pk, "Không tìm thấy job trong organization."))
            assign_job(job, data, request.user, self.project)
        return self._detail(job)

    @action(detail=True, methods=["post"])
    def deadline(self, request, project_id, pk=None):
        data = validated_dict(DeadlineSerializer(data=request.data))
        with transaction.atomic():
            job = lock_job(self.project, _parse_pk(pk, "Không tìm thấy job trong organization."))
            set_job_deadline(job, data["deadline"], data["note"], request.user, self.project)
        return self._detail(job)

    def _toggle_lock(self, request, pk, locked: bool):
        note_data = validated_dict(JobNoteSerializer(data=request.data))
        with transaction.atomic():
            job = lock_job(self.project, _parse_pk(pk, "Không tìm thấy job trong organization."))
            if job.status == JobStatus.DELIVERED:
                raise ValidationError("Job đã bàn giao, không thể khoá hoặc mở khoá.")
            if job.is_locked == locked:
                raise ValidationError("Job đã ở trạng thái này.")
            job.is_locked = locked
            job.save(update_fields=["is_locked", "updated_at"])
            ActivityLog.record(
                project=self.project,
                actor=request.user,
                action="job.lock" if locked else "job.unlock",
                target=job,
                job=job,
                note=note_data["note"],
            )
        return self._detail(job)

    @action(detail=True, methods=["post"])
    def lock(self, request, project_id, pk=None):
        return self._toggle_lock(request, pk, True)

    @action(detail=True, methods=["post"])
    def unlock(self, request, project_id, pk=None):
        return self._toggle_lock(request, pk, False)

    @action(detail=True, methods=["post"], url_path="resolve-escalation")
    def resolve_escalation(self, request, project_id, pk=None):
        """PM xử lý job Escalated: giao cho annotator khác (tuỳ chọn), gỡ cờ escalated và unpin thông báo."""
        res_data = validated_dict(ResolveEscalationSerializer(data=request.data))
        with transaction.atomic():
            job = lock_job(self.project, _parse_pk(pk, "Không tìm thấy job trong organization."))
            ensure_editable(job)
            if not job.is_escalated:
                raise ValidationError("Job không ở trạng thái Escalated.")
            if "annotator" in res_data:
                if job.status in ASSIGN_LOCKED_STATUSES:
                    raise ValidationError(
                        f"Không thể đổi annotator khi job ở trạng thái {job.get_status_display()}."
                    )
                assign_data = validated_dict(
                    AssignSerializer(
                        data={"annotator": res_data["annotator"]},
                        context=self.get_serializer_context(),
                    )
                )
                assign_job(job, assign_data, request.user, self.project)
            before_round = job.rework_round
            job.total_rework_rounds = max(job.total_rework_rounds, before_round)
            job.is_escalated = False
            job.rework_round = 0
            job.save(update_fields=["is_escalated", "rework_round", "total_rework_rounds", "updated_at"])
            UserNotification.objects.filter(
                project=self.project,
                job=job,
                category=UserNotification.Category.ESCALATED,
                is_pinned_pending=True,
            ).update(is_pinned_pending=False, is_read=True)
            ActivityLog.record(
                project=self.project,
                actor=request.user,
                action="job.resolve_escalation",
                target=job,
                job=job,
                before={"rework_round": before_round},
                after={"rework_round": 0, "total_rework_rounds": job.total_rework_rounds},
                note=res_data["note"],
            )
        return self._detail(job)

    @action(detail=False, methods=["post"], url_path="bulk-assign")
    def bulk_assign(self, request, project_id):
        ids_data = validated_dict(BulkSerializer(data=request.data))
        assign_data = validated_dict(AssignSerializer(data=request.data, context=self.get_serializer_context()))
        changed_ids: list[int] = []
        with transaction.atomic():  # một job lỗi → không job nào bị đổi
            jobs = list(
                Job.objects.select_for_update(of=("self",))
                .select_related("batch", "dataset", "project", "annotator", "qc1_reviewer")
                .filter(project=self.project, pk__in=ids_data["ids"])
                .order_by("id")
            )
            for job in jobs:
                assign_job(job, assign_data, request.user, self.project, push_cvat=False)
                changed_ids.append(job.pk)
            if changed_ids:
                schedule_assignee_push(changed_ids)
        return Response({"updated": len(jobs)})

    @action(detail=False, methods=["post"], url_path="bulk-deadline")
    def bulk_deadline(self, request, project_id):
        data = validated_dict(BulkDeadlineSerializer(data=request.data))
        with transaction.atomic():
            jobs = list(
                Job.objects.select_for_update(of=("self",))
                .select_related("batch", "dataset", "project")
                .filter(project=self.project, pk__in=data["ids"])
                .order_by("id")
            )
            for job in jobs:
                set_job_deadline(job, data["deadline"], data["note"], request.user, self.project)
        return Response({"updated": len(jobs)})

    @action(detail=False, methods=["post"], url_path="bulk-move-batch")
    def bulk_move_batch(self, request, project_id):
        """Chuyển hàng loạt job nội bộ sang một task đích trong cùng organization (chặn job liên kết CVAT)."""
        move_data = validated_dict(BulkMoveBatchSerializer(data=request.data, context=self.get_serializer_context()))
        target_batch_id = move_data["batch"].pk
        note = move_data["note"]
        with transaction.atomic():
            target_dataset_id = (
                Batch.objects.filter(pk=target_batch_id, project=self.project)
                .values_list("dataset_id", flat=True)
                .first()
            )
            if target_dataset_id is None:
                raise ValidationError({"batch": "Task đích không thuộc organization này."})
            job_refs = list(
                Job.objects.filter(project=self.project, pk__in=move_data["ids"]).values_list(
                    "batch_id", "dataset_id"
                )
            )
            dataset_ids = sorted({target_dataset_id, *(ds_id for _, ds_id in job_refs)})
            batch_ids = sorted({target_batch_id, *(b_id for b_id, _ in job_refs)})
            locked_datasets = {
                d.pk: d
                for d in Dataset.objects.select_for_update(of=("self",))
                .filter(project=self.project, pk__in=dataset_ids)
                .order_by("id")
            }
            locked_batches = {
                b.pk: b
                for b in Batch.objects.select_for_update(of=("self",))
                .select_related("dataset")
                .filter(project=self.project, pk__in=batch_ids)
                .order_by("id")
            }
            target_batch = locked_batches.get(target_batch_id)
            if target_batch is None or target_batch.dataset_id not in locked_datasets:
                raise ValidationError({"batch": "Task đích không thuộc organization này."})
            target_dataset = locked_datasets[target_batch.dataset_id]
            if target_batch.status != DataStatus.ACTIVE or target_dataset.status != DataStatus.ACTIVE:
                raise ValidationError("Task hoặc Project đích đã khoá hoặc đã bàn giao.")

            jobs = list(
                Job.objects.select_for_update(of=("self",))
                .select_related("batch", "dataset", "project")
                .filter(project=self.project, pk__in=move_data["ids"])
                .order_by("id")
            )
            if not jobs:
                raise ValidationError("Không tìm thấy job phù hợp để chuyển task.")

            for job in jobs:
                ensure_editable(job)
                if job.cvat_job_id is not None:
                    raise ValidationError(
                        f"Job {job} đã liên kết CVAT (job #{job.cvat_job_id}) — không thể chuyển task trên VanoHub."
                    )
                if job.audit_samples.filter(audit__status=Audit.Status.IN_PROGRESS).exists():
                    raise ValidationError(f"Job {job} đang thuộc một đợt audit QC2 chưa chốt.")
                if job.batch_id == target_batch.id and job.dataset_id == target_batch.dataset_id:
                    continue
                if job.status == JobStatus.QC1_PASSED and target_batch.qc2_confirmed_at is not None:
                    raise ValidationError(
                        f"Task đích {target_batch.name} đã xác nhận chuyển QC2 — không thể chuyển job ở trạng thái Đạt QC1 vào."
                    )
                before_name = job.batch.name
                before_dataset_id = job.dataset_id
                job.batch = target_batch
                job.dataset = target_batch.dataset
                job.save(update_fields=["batch", "dataset", "updated_at"])
                ActivityLog.record(
                    project=self.project,
                    actor=request.user,
                    action="job.move_batch",
                    target=job,
                    job=job,
                    before={"batch": before_name, "dataset_id": before_dataset_id},
                    after={
                        "batch": target_batch.name,
                        "batch_id": target_batch.id,
                        "dataset_id": target_batch.dataset_id,
                    },
                    note=note,
                )
        return Response({"updated": len(jobs), "batch": target_batch.id, "batch_name": target_batch.name})


@extend_schema(responses={200: OpenApiTypes.OBJECT})
class JobQueueView(ProjectScopedViewMixin, APIView):
    """GET /api/projects/{id}/job-queue/ — Data Queue tổng hợp số lượng job theo stage."""

    required_capabilities = {"*": Cap.VIEW_JOBS}

    def get(self, request, project_id):
        jobs = Job.objects.filter(project=self.project)
        batch = request.query_params.get("batch")
        if batch:
            jobs = jobs.filter(batch_id=parse_int_param(batch, "batch"))
        now = timezone.now()
        result = []
        for stage in ("annotation", "qc1", "qc2"):
            stats = jobs.filter(status__in=STAGE_STATUSES[stage]).aggregate(
                total=Count("id"),
                unassigned=Count(
                    "id",
                    filter=Q(annotator__isnull=True)
                    if stage == "annotation"
                    else Q(qc1_reviewer__isnull=True)
                    if stage == "qc1"
                    else Q(pk__isnull=True),
                ),
                rework=Count("id", filter=Q(status=JobStatus.REWORK)),
                escalated=Count("id", filter=Q(is_escalated=True)),
                overdue=Count("id", filter=Q(deadline__lt=now)),
                locked=Count("id", filter=Q(is_locked=True)),
            )
            by_status = dict(
                jobs.filter(status__in=STAGE_STATUSES[stage]).values_list("status").annotate(n=Count("id"))
            )
            result.append({"stage": stage, **stats, "by_status": by_status})
        done = jobs.filter(status__in=STAGE_STATUSES["done"]).count()
        return Response({"stages": result, "done": done, "total": jobs.count()})
