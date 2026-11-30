from datetime import timedelta
from typing import Any

from django.db import transaction
from django.db.models import Count, Prefetch, Q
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
    app_timezone,
    parse_int_param,
    parse_query_date_range,
)
from accounts.pagination import StandardPagination
from accounts.permissions import Cap, ProjectScopedViewMixin
from accounts.validation import validated_dict
from cvat_integration.assignee import pending_samples_prefetch, schedule_assignee_push
from cvat_integration.models import CvatAssigneeOutbox
from cvat_integration.workflow import sync_if_stale
from projects.models import ActivityLog, Batch, Dataset, DataStatus, Delivery, UserNotification
from projects.notifications import (
    notify_assigned,
    notify_batch_ready_for_delivery,
    notify_unassigned,
)
from projects.services import member_rows
from quality.issues import acceptance_blocking_issues, acceptance_blocking_issues_for_jobs
from quality.models import Audit, AuditSample
from quality.qc2 import ensure_qc2_sample, four_eyes_conflicts, qc2_candidates

from ..auto_assign import smart_auto_assign
from ..models import (
    OPEN_STATUSES,
    STAGE_STATUSES,
    Job,
    JobStatus,
)
from ..pipeline import filter_pipeline, pipeline_counts
from ..serializers import (
    AssignQc2Serializer,
    AssignSerializer,
    AutoAssignSerializer,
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
    lock_job_with_batch,
    set_job_deadline,
)
from ._common import _base_job_queryset, _parse_int_list, _parse_pk


def _management_job_queryset(project: Any) -> Any:
    return (
        _base_job_queryset(project)
        .select_related("annotator__cvat_account", "qc1_reviewer__cvat_account")
        .prefetch_related(
            pending_samples_prefetch(),
            Prefetch(
                "cvat_assignee_outbox",
                queryset=CvatAssigneeOutbox.objects.order_by("-id"),
                to_attr="_cvat_outbox_entries",
            ),
        )
    )


class JobViewSet(ProjectScopedViewMixin, mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    """Danh sách & chi tiết Job cấp organization (PM)."""

    pagination_class = StandardPagination
    required_capabilities = {
        "list": Cap.VIEW_JOBS,
        "retrieve": Cap.VIEW_JOBS,
        "qc2_queue": Cap.VIEW_JOBS,
        "assignee_candidates": Cap.VIEW_JOBS,
        "assign_qc2": [Cap.MANAGE_JOBS, Cap.MANAGE_AUDITS],
        "deliver": Cap.MANAGE_DELIVERY,
        "*": Cap.MANAGE_JOBS,
    }

    def get_serializer_class(self) -> Any:
        return JobDetailSerializer if self.action == "retrieve" else JobSerializer

    def list(self, request: Any, *args: Any, **kwargs: Any) -> Response:
        sync_if_stale(self.project, request.user)
        return super().list(request, *args, **kwargs)

    def get_queryset(self) -> Any:
        queryset = _management_job_queryset(self.project)
        p = self.request.query_params
        now = timezone.now()
        if p.get("cvat_state"):
            queryset = queryset.filter(cvat_state__in=p["cvat_state"].split(","))
        if p.get("status"):
            queryset = queryset.filter(status__in=p["status"].split(","))
        if p.get("stage") in STAGE_STATUSES:
            queryset = queryset.filter(status__in=STAGE_STATUSES[p["stage"]])
        if p.get("pipeline"):
            queryset = filter_pipeline(queryset, p["pipeline"])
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
        if ordering in {
            "deadline",
            "-deadline",
            "rework_round",
            "-rework_round",
            "updated_at",
            "-updated_at",
            "cvat_job_id",
            "-cvat_job_id",
            "status_changed_at",
            "-status_changed_at",
        }:
            queryset = queryset.order_by(ordering, "id")
        else:
            queryset = queryset.order_by("deadline", "id")
        return queryset

    def _detail(self, job):
        fresh = _management_job_queryset(self.project).get(pk=job.pk)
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
        job_id = _parse_pk(pk, "Không tìm thấy job trong organization.")
        with transaction.atomic():
            job = lock_job_with_batch(self.project, job_id) if not locked else lock_job(self.project, job_id)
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
            if not locked and job.status == JobStatus.APPROVED:
                notify_batch_ready_for_delivery(self.project, job.batch, actor=request.user)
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
                        data={"annotator": res_data["annotator"], "note": res_data["note"]},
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

    @action(detail=False, methods=["post"], url_path="auto-assign")
    def auto_assign(self, request, project_id):
        """Phân bổ thông minh job chưa có người phụ trách theo WIP/capacity, team và luật bốn mắt."""
        data = validated_dict(AutoAssignSerializer(data=request.data, context=self.get_serializer_context()))
        result = smart_auto_assign(
            self.project,
            stage=data["stage"],
            actor=request.user,
            job_ids=data.get("job_ids"),
            batch_id=data.get("batch"),
            dataset_id=data.get("dataset"),
            candidate_user_ids=data.get("candidate_user_ids"),
            respect_wip_limit=data["respect_wip_limit"],
            require_cvat_linked=data["require_cvat_linked"],
            dry_run=data["dry_run"],
            note=data["note"],
        )
        return Response(result)

    @action(detail=False, methods=["post"], url_path="bulk-deadline")
    def bulk_deadline(self, request, project_id):
        data = validated_dict(BulkDeadlineSerializer(data=request.data))
        with transaction.atomic():
            jobs = list(
                Job.objects.select_for_update(of=("self",))
                .select_related("batch", "dataset", "project", "annotator", "qc1_reviewer")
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

    @action(detail=True, methods=["post"], url_path="assign-qc2")
    def assign_qc2(self, request: Any, project_id: Any, pk: Any = None) -> Response:
        """PM phân hoặc đổi người QC2 cho job đang Chờ QC2."""
        job_id = _parse_pk(pk, "Không tìm thấy job trong organization.")
        data = validated_dict(AssignQc2Serializer(data=request.data, context=self.get_serializer_context()))
        auditor = data["auditor"]
        note = (data.get("note") or "").strip()
        with transaction.atomic():
            batch_id = Job.objects.filter(pk=job_id, project=self.project).values_list("batch_id", flat=True).first()
            if batch_id is None:
                from rest_framework.exceptions import NotFound

                raise NotFound("Không tìm thấy job trong organization.")
            Batch.objects.select_for_update(of=("self",)).filter(pk=batch_id).first()
            existing_pending = list(
                AuditSample.objects.select_for_update(of=("self",))
                .select_related("auditor")
                .filter(job_id=job_id, result=AuditSample.Result.PENDING)
                .order_by("id")
            )
            prev_auditor = existing_pending[0].auditor if existing_pending else None
            job = lock_job(self.project, job_id)
            ensure_editable(job)
            if job.status not in (JobStatus.PENDING_QC2, JobStatus.QC1_PASSED):
                raise ValidationError("Chỉ giao QC2 cho job đang Chờ QC2.")
            if auditor.pk in four_eyes_conflicts(job):
                raise ValidationError("Luật bốn mắt: QC2 không được là Anno / QC1 của chính job đó.")
            blockers = acceptance_blocking_issues(job)
            if blockers:
                ids_str = ", ".join(f"#{b.cvat_issue_id}" for b in blockers[:5])
                raise ValidationError(f"Không thể giao QC2 vì còn {len(blockers)} issue chưa xử lý ({ids_str}).")
            if job.status == JobStatus.QC1_PASSED:
                job.status = JobStatus.PENDING_QC2
                job.status_changed_at = timezone.now()
                job.save(update_fields=["status", "status_changed_at", "updated_at"])
            sample = ensure_qc2_sample(job, auditor=auditor, actor=request.user)
            if sample is None:
                raise ValidationError("Không tạo được lượt QC2 cho job này.")
            if sample.auditor_id != auditor.pk:
                sample.auditor = auditor
                sample.save(update_fields=["auditor"])
            ActivityLog.record(
                project=self.project,
                actor=request.user,
                action="qc2.assign_auditor",
                target=job,
                job=job,
                before={"auditor_id": prev_auditor.pk if prev_auditor else None},
                after={"auditor": auditor.username, "auditor_id": auditor.pk, "frames": len(sample.frames)},
                note=note,
            )
            with timezone.override(app_timezone()):
                if prev_auditor is not None and prev_auditor.pk != auditor.pk:
                    notify_unassigned(
                        self.project,
                        job,
                        prev_auditor,
                        role_label="QC2",
                        reason=note,
                        actor=request.user,
                    )
                if prev_auditor is None or prev_auditor.pk != auditor.pk:
                    notify_assigned(
                        self.project,
                        job,
                        auditor,
                        role_label="QC2",
                        actor=request.user,
                        reason=note,
                    )
            schedule_assignee_push([job.pk])
        return self._detail(job)

    @action(detail=False, url_path="qc2-queue")
    def qc2_queue(self, request: Any, project_id: Any) -> Response:
        """Hàng 'Chờ QC2': job đã qua QC1 nhưng chưa có người QC2 được giao."""
        sync_if_stale(self.project, request.user)
        assigned = AuditSample.objects.filter(result=AuditSample.Result.PENDING, auditor__isnull=False).values("job_id")
        jobs = (
            _management_job_queryset(self.project)
            .filter(status__in=[JobStatus.PENDING_QC2, JobStatus.QC1_PASSED])
            .exclude(pk__in=assigned)
            .order_by("status_changed_at", "id")
        )
        if request.query_params.get("batch"):
            jobs = jobs.filter(batch_id=parse_int_param(request.query_params["batch"], "batch"))
        return Response(JobSerializer(jobs, many=True, context=self.get_serializer_context()).data)

    @action(detail=False, url_path="assignee-candidates")
    def assignee_candidates(self, request: Any, project_id: Any) -> Response:
        """Danh sách ứng viên nhận job (Anno / QC1 / QC2) kèm tải đang giữ và sản lượng hôm nay."""
        rows = member_rows(self.project, include_password_flag=False)
        qc2_ids = set(qc2_candidates(self.project).values_list("pk", flat=True))
        defaults = {
            "anno": int(self.project.kpi_annotation_target if self.project.kpi_annotation_target is not None else 400),
            "qc1": int(self.project.kpi_qc1_target if self.project.kpi_qc1_target is not None else 8),
            "qc2": int(self.project.kpi_qc2_target if self.project.kpi_qc2_target is not None else 5),
        }

        def pick(role: str, key: str) -> list[dict[str, Any]]:
            result: list[dict[str, Any]] = []
            for row in rows:
                if role not in row["roles"] and not (key == "qc2" and row["user"]["id"] in qc2_ids):
                    continue
                row_target = row["kpi"]["target"]
                target = row_target if (row["kpi"]["key"] == key and row_target is not None) else defaults[key]
                result.append(
                    {
                        "user": row["user"],
                        "team": row["team"],
                        "status": row["status"],
                        "held": row["held"][key],
                        "held_total": row["held"]["total"],
                        "today": row["today"][key],
                        "cvat_linked": row["cvat_linked"],
                        "target": target,
                    }
                )
            return result

        return Response(
            {
                "anno": pick("annotator", "anno"),
                "qc1": pick("qc1", "qc1"),
                "qc2": pick("qc2", "qc2"),
                "targets": defaults,
            }
        )

    @action(detail=False, methods=["post"])
    def deliver(self, request: Any, project_id: Any) -> Response:
        """Bàn giao các job đã duyệt (APPROVED → DELIVERED). Khi toàn bộ job của task đã bàn giao, chốt Task & Delivery."""
        ids_data = validated_dict(BulkSerializer(data=request.data))
        raw_ids = ids_data["ids"]
        job_refs = list(
            Job.objects.filter(project=self.project, pk__in=raw_ids).values_list("id", "batch_id", "dataset_id")
        )
        if not job_refs:
            raise ValidationError("Chọn ít nhất một job.")
        dataset_ids = sorted({ds_id for _, _, ds_id in job_refs})
        batch_ids = sorted({b_id for _, b_id, _ in job_refs})
        now = timezone.now()
        with transaction.atomic():
            locked_datasets = {
                d.pk: d
                for d in Dataset.objects.select_for_update(of=("self",))
                .filter(project=self.project, pk__in=dataset_ids)
                .order_by("id")
            }
            locked_batches = {
                b.pk: b
                for b in Batch.objects.select_for_update(of=("self",))
                .filter(project=self.project, pk__in=batch_ids)
                .order_by("id")
            }
            jobs = list(
                Job.objects.select_for_update(of=("self",))
                .select_related("batch", "dataset", "project")
                .filter(project=self.project, pk__in=raw_ids)
                .order_by("id")
            )
            if not jobs:
                raise ValidationError("Chọn ít nhất một job.")
            for job in jobs:
                ds = locked_datasets.get(job.dataset_id)
                bt = locked_batches.get(job.batch_id)
                if ds is None or bt is None or ds.status != DataStatus.ACTIVE or bt.status != DataStatus.ACTIVE:
                    raise ValidationError(f"Task hoặc Project của job {job} đã khoá hoặc đã bàn giao.")
                if job.is_locked:
                    raise ValidationError(f"Job {job} đang bị khoá.")
            not_ready = [str(j) for j in jobs if j.status != JobStatus.APPROVED]
            if not_ready:
                raise ValidationError(f"Chỉ Deliver được job đã duyệt. Chưa sẵn sàng: {', '.join(not_ready[:5])}")
            issue_blockers = acceptance_blocking_issues_for_jobs(self.project, jobs)
            if issue_blockers:
                ids_str = ", ".join(f"#{b.cvat_issue_id}" for b in issue_blockers[:5])
                raise ValidationError(f"Không thể Deliver vì còn {len(issue_blockers)} issue chưa xử lý ({ids_str}).")

            by_batch: dict[int, list[int]] = {}
            for job in jobs:
                job.status = JobStatus.DELIVERED
                job.status_changed_at = now
                job.delivered_at = now
                job.save(update_fields=["status", "status_changed_at", "delivered_at", "updated_at"])
                ActivityLog.record(
                    project=self.project,
                    actor=request.user,
                    action="job.status",
                    target=job,
                    job=job,
                    before={"status": JobStatus.APPROVED},
                    after={"status": JobStatus.DELIVERED, "sub_action": "job.deliver"},
                )
                by_batch.setdefault(job.batch_id, []).append(job.pk)

            for batch_id, delivered_job_ids in by_batch.items():
                batch = locked_batches[batch_id]
                if not batch.jobs.exclude(status=JobStatus.DELIVERED).exists():
                    if not Delivery.objects.filter(batch=batch, reopened_at__isnull=True).exists():
                        Delivery.objects.create(
                            project=self.project,
                            batch=batch,
                            delivered_by=request.user,
                            note=f"{len(delivered_job_ids)} job",
                        )
                    batch.status = DataStatus.DELIVERED
                    batch.save(update_fields=["status"])
                    batch.audits.filter(status=Audit.Status.IN_PROGRESS).update(
                        status=Audit.Status.COMPLETED,
                        completed_at=now,
                    )
                    UserNotification.objects.filter(
                        project=self.project,
                        category=UserNotification.Category.REVIEW_NEEDED,
                        is_pinned_pending=True,
                    ).filter(Q(batch=batch) | Q(job__batch=batch)).update(is_pinned_pending=False)
                    ActivityLog.record(
                        project=self.project,
                        actor=request.user,
                        action="batch.deliver",
                        target=batch,
                    )

            delivered_ids = [j.pk for j in jobs]
            schedule_assignee_push(delivered_ids)
        return Response({"delivered": len(jobs)})


@extend_schema(responses={200: OpenApiTypes.OBJECT})
class JobQueueView(ProjectScopedViewMixin, APIView):
    """GET /api/projects/{id}/job-queue/ — Data Queue tổng hợp số lượng job theo stage."""

    required_capabilities = {"*": Cap.VIEW_JOBS}

    def get(self, request, project_id):
        jobs = Job.objects.filter(project=self.project)
        batch = request.query_params.get("batch")
        if batch:
            jobs = jobs.filter(batch_id=parse_int_param(batch, "batch"))
        team = request.query_params.get("team")
        if team:
            jobs = jobs.filter(batch__team_id=parse_int_param(team, "team"))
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
        return Response(
            {
                "stages": result,
                "done": done,
                "total": jobs.count(),
                "pipeline": pipeline_counts(jobs),
            }
        )
