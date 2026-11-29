from typing import Any

from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework import mixins, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.datetime_utils import app_timezone, format_rfc3339_utc, parse_int_param
from accounts.models import Role, User
from accounts.pagination import OptionalPagination
from accounts.permissions import Cap, ProjectScopedViewMixin
from accounts.serializers import UserBriefSerializer
from accounts.validation import validated_dict
from cvat_integration.assignee import schedule_assignee_push
from jobs.models import (
    Job,
    JobStatus,
)
from jobs.services import ensure_editable, ensure_not_escalated
from projects.models import ActivityLog, UserNotification
from projects.notifications import (
    notify_assigned,
    notify_escalated,
    notify_pm_rework_unassigned,
    notify_rework,
)

from ..issues import (
    acceptance_blocking_issues,
    materialize_reject_errors,
)
from ..models import Audit, AuditSample, ReviewStage
from ..qc2 import four_eyes_conflicts
from ..serializers import (
    AssignAuditorSerializer,
    AuditSampleSerializer,
    AuditSerializer,
    PassSerializer,
    RejectSerializer,
)


class AuditViewSet(
    ProjectScopedViewMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    viewsets.GenericViewSet,
):
    """Các đợt QC2 theo task — CHỈ ĐỌC.

    Đợt QC2 tự tạo khi job đầu tiên của task vào Chờ QC2 (quality/qc2.py) và tự chốt khi task bàn giao.
    PM (Cap.MANAGE_AUDITS / Cap.VIEW_DASHBOARD) thấy mọi đợt; QC2 chuyên trách chỉ thấy đợt có lượt của mình.
    """

    serializer_class = AuditSerializer
    pagination_class = OptionalPagination
    required_capabilities = {"*": [Cap.MANAGE_AUDITS, Cap.PERFORM_AUDIT, Cap.VIEW_DASHBOARD]}

    def get_queryset(self) -> Any:
        queryset = (
            Audit.objects.filter(project=self.project)
            .select_related("batch__dataset")
            .annotate(
                sample_count=Count("samples"),
                passed=Count("samples", filter=Q(samples__result=AuditSample.Result.PASS)),
                rejected=Count("samples", filter=Q(samples__result=AuditSample.Result.REJECT)),
                pending=Count("samples", filter=Q(samples__result=AuditSample.Result.PENDING)),
            )
        )
        if not (self.has_cap(Cap.MANAGE_AUDITS) or self.has_cap(Cap.VIEW_DASHBOARD)):
            queryset = queryset.filter(samples__auditor=self.request.user).distinct()
        p = self.request.query_params
        if p.get("status"):
            queryset = queryset.filter(status=p["status"])
        if p.get("batch"):
            queryset = queryset.filter(batch_id=parse_int_param(p["batch"], "batch"))
        return queryset


class AuditSampleViewSet(
    ProjectScopedViewMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    viewsets.GenericViewSet,
):
    """Thực hiện QC2 theo frame: Pass / Reject từng lượt audit và PM phân auditor."""

    serializer_class = AuditSampleSerializer
    pagination_class = OptionalPagination
    required_capabilities = {"assign": Cap.MANAGE_AUDITS, "*": Cap.PERFORM_AUDIT}

    def _base_queryset(self) -> Any:
        return (
            AuditSample.objects.filter(audit__project=self.project)
            .select_related(
                "audit",
                "job__annotator",
                "job__qc1_reviewer",
                "job__batch",
                "job__dataset",
                "job__project",
                "auditor",
                "reviewed_by",
            )
            .prefetch_related("errors__category", "errors__reported_by")
        )

    def get_queryset(self) -> Any:
        queryset = self._base_queryset()
        p = self.request.query_params
        if not self.has_cap(Cap.MANAGE_AUDITS) or p.get("mine") == "1":
            queryset = queryset.filter(auditor=self.request.user)
        if p.get("audit"):
            queryset = queryset.filter(audit_id=parse_int_param(p["audit"], "audit"))
        if p.get("result"):
            queryset = queryset.filter(result=p["result"])
        if p.get("open") == "1":
            queryset = queryset.filter(audit__status=Audit.Status.IN_PROGRESS)
        return queryset

    def _lock_sample_and_job(self, pk: Any) -> tuple[AuditSample, Job]:
        """Khoá đồng thời AuditSample và Job trước khi kiểm tra điều kiện và cập nhật trạng thái."""
        try:
            sample_id = parse_int_param(pk, "pk")
        except ValidationError as exc:
            raise NotFound("Không tìm thấy mẫu QC2.") from exc
        sample = (
            AuditSample.objects.select_for_update(of=("self",))
            .select_related("audit", "job", "job__batch", "job__dataset")
            .filter(pk=sample_id, audit__project=self.project)
            .first()
        )
        if sample is None:
            raise NotFound("Không tìm thấy mẫu QC2.")
        job = (
            Job.objects.select_for_update(of=("self",))
            .select_related("batch", "dataset", "project", "annotator", "qc1_reviewer")
            .get(pk=sample.job_id)
        )
        sample.job = job
        return sample, job

    def _check_can_review(self, sample: AuditSample) -> None:
        user = self.request.user
        if sample.audit.status != Audit.Status.IN_PROGRESS:
            raise ValidationError("Task đã bàn giao, đợt QC2 đã chốt.")
        if sample.result != AuditSample.Result.PENDING:
            raise ValidationError("Mẫu này đã có kết quả.")
        if not self.has_cap(Cap.MANAGE_AUDITS) and sample.auditor_id != user.id:
            raise NotFound("Không tìm thấy mẫu QC2.")
        if user.id in four_eyes_conflicts(sample.job):
            raise PermissionDenied("Luật bốn mắt: bạn đã annotate hoặc QC1 job này.")
        ensure_editable(sample.job)
        ensure_not_escalated(sample.job)
        if sample.job.status != JobStatus.PENDING_QC2:
            raise ValidationError("Job không còn ở trạng thái Chờ QC2.")

    def _finish(self, sample: AuditSample, result: str, comment: str) -> None:
        """Cập nhật kết quả lượt QC2; giữ nguyên checked_object_count=None khi chưa chốt định nghĩa theo frame."""
        sample.result = result
        sample.reviewed_by = self.request.user
        sample.reviewed_at = timezone.now()
        sample.comment = comment
        if not sample.auditor_id:
            sample.auditor = self.request.user
        sample.save(update_fields=["result", "reviewed_by", "reviewed_at", "comment", "auditor"])

    def _unpin_qc2_notifications(self, job: Job) -> None:
        UserNotification.objects.filter(
            project=self.project,
            job=job,
            category=UserNotification.Category.REVIEW_NEEDED,
            is_pinned_pending=True,
        ).update(is_pinned_pending=False)
        batch = job.batch
        has_pending_qc2 = (
            AuditSample.objects.filter(audit__batch=batch, result=AuditSample.Result.PENDING).exists()
            or Job.objects.filter(batch=batch, status=JobStatus.PENDING_QC2).exists()
        )
        if not has_pending_qc2:
            UserNotification.objects.filter(
                project=self.project,
                category=UserNotification.Category.REVIEW_NEEDED,
                is_pinned_pending=True,
            ).filter(
                Q(batch=batch)
                | Q(
                    job__isnull=True,
                    batch__isnull=True,
                    title=f"Task {batch.name} đã được xác nhận chuyển QC2",
                )
            ).update(is_pinned_pending=False)

    @action(detail=True, methods=["post"], url_path="pass")
    def pass_(self, request: Any, project_id: Any, pk: Any = None) -> Response:
        with transaction.atomic():
            sample, job = self._lock_sample_and_job(pk)
            self._check_can_review(sample)
            blockers = acceptance_blocking_issues(job)
            if blockers:
                ids_str = ", ".join(f"#{b.cvat_issue_id}" for b in blockers[:5])
                raise ValidationError(
                    f"Không thể duyệt đạt QC2 vì còn {len(blockers)} issue/yêu cầu làm rõ chưa xử lý ({ids_str})."
                )
            data = validated_dict(PassSerializer(data=request.data))
            self._finish(sample, AuditSample.Result.PASS, data["comment"])
            job.status = JobStatus.APPROVED
            job.save(update_fields=["status", "updated_at"])
            self._unpin_qc2_notifications(job)
            schedule_assignee_push([job.pk])
            ActivityLog.record(
                project=self.project,
                actor=request.user,
                action="qc2.pass",
                target=job,
                job=job,
                before={"status": JobStatus.PENDING_QC2},
                after={"status": JobStatus.APPROVED},
                note=data["comment"],
            )
        return Response(self.get_serializer(self._base_queryset().get(pk=sample.pk)).data)

    @action(detail=True, methods=["post"])
    def reject(self, request: Any, project_id: Any, pk: Any = None) -> Response:
        """Reject → ghi lỗi cấu trúc, job về Rework, tăng vòng rework, vượt ngưỡng thì Escalated."""
        with transaction.atomic():
            sample, job = self._lock_sample_and_job(pk)
            self._check_can_review(sample)
            data = validated_dict(RejectSerializer(data=request.data, context=self.get_serializer_context()))
            errors = data["errors"]
            rework_scope = data["rework_scope"]
            comment = data["comment"]
            self._finish(sample, AuditSample.Result.REJECT, comment)

            err_count = materialize_reject_errors(
                job,
                project=self.project,
                stage=ReviewStage.QC2,
                actor=request.user,
                errors=errors,
                sample=sample,
            )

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
            self._unpin_qc2_notifications(job)
            schedule_assignee_push([job.pk])
            after_payload: dict[str, Any] = {
                "status": JobStatus.REWORK,
                "rework_round": job.rework_round,
                "rework_scope": rework_scope,
                "errors": err_count,
                "escalated": job.is_escalated,
            }
            if cleared_inactive:
                after_payload["annotator_cleared_inactive"] = True
            ActivityLog.record(
                project=self.project,
                actor=request.user,
                action="qc2.reject",
                target=job,
                job=job,
                before={"status": JobStatus.PENDING_QC2},
                after=after_payload,
                note=comment,
            )
            with timezone.override(app_timezone()):
                notify_rework(
                    self.project,
                    job,
                    error_count=err_count,
                    stage_label="QC2",
                    reason=comment,
                    actor=request.user,
                    include_qc1=True,
                )
            if cleared_inactive:
                notify_pm_rework_unassigned(self.project, job, previous_username=prev_annotator_name)
            if newly_escalated:
                notify_escalated(self.project, job, actor=request.user)
        return Response(self.get_serializer(self._base_queryset().get(pk=sample.pk)).data)

    @action(detail=True, methods=["post"])
    def assign(self, request: Any, project_id: Any, pk: Any = None) -> Response:
        """PM phân (lại) auditor cho một lượt QC2 đang chờ."""
        with transaction.atomic():
            sample, job = self._lock_sample_and_job(pk)
            if sample.audit.status != Audit.Status.IN_PROGRESS:
                raise ValidationError("Task đã bàn giao, đợt QC2 đã chốt.")
            if sample.result != AuditSample.Result.PENDING:
                raise ValidationError("Mẫu đã có kết quả.")
            ensure_editable(job)
            ensure_not_escalated(job)
            if job.status != JobStatus.PENDING_QC2:
                raise ValidationError("Job không còn ở trạng thái Chờ QC2.")
            data = validated_dict(AssignAuditorSerializer(data=request.data))
            auditor = User.objects.select_for_update().filter(pk=data["auditor"], is_active=True).first()
            if not auditor or Role.QC2 not in auditor.get_project_roles(self.project):
                raise ValidationError("Auditor phải có quyền QC2 trong dự án.")
            if auditor.id in four_eyes_conflicts(job):
                raise ValidationError("Luật bốn mắt: người này đã annotate hoặc QC1 job.")
            sample.auditor = auditor
            sample.save(update_fields=["auditor"])
            schedule_assignee_push([sample.job_id])
            ActivityLog.record(
                project=self.project,
                actor=request.user,
                action="qc2.assign_auditor",
                target=job,
                job=job,
                after={"auditor": auditor.username},
            )
            with timezone.override(app_timezone()):
                notify_assigned(self.project, job, auditor, role_label="QC2", actor=request.user)
        return Response(self.get_serializer(self._base_queryset().get(pk=sample.pk)).data)


SAMPLING_FIELDS = ("sampling_rate",)


@extend_schema(responses={200: OpenApiTypes.OBJECT})
class AuditStrategyView(ProjectScopedViewMixin, APIView):
    """GET /api/projects/{id}/audit-strategy/ — quy tắc QC2 đang áp dụng (chỉ PM).

    QC2 kiểm MỌI job qua QC1, mỗi job ngẫu nhiên sampling_rate % số frame (làm tròn lên, ít nhất 1).
    PM sửa tỉ lệ qua /settings/. Kèm lịch sử thay đổi và thống kê lượt QC2.
    """

    required_capabilities = {"*": Cap.MANAGE_AUDITS}

    def get(self, request: Any, project_id: Any) -> Response:
        project = self.project
        history = []
        logs = ActivityLog.objects.filter(project=project, action="project.settings").select_related("actor")
        for log in logs.order_by("-created_at")[:50]:
            after = {k: v for k, v in (log.after or {}).items() if k in SAMPLING_FIELDS}
            if after:
                before = {k: (log.before or {}).get(k) for k in after}
                history.append({
                    "at": format_rfc3339_utc(log.created_at),
                    "actor": UserBriefSerializer(log.actor).data if log.actor else None,
                    "before": before,
                    "after": after,
                })
        samples = AuditSample.objects.filter(audit__project=project)
        return Response({
            "sampling_rate": project.sampling_rate,
            "can_edit": self.has_cap(Cap.MANAGE_SETTINGS),
            "history": history[:20],
            "stats": {
                "pending": samples.filter(result=AuditSample.Result.PENDING).count(),
                "passed": samples.filter(result=AuditSample.Result.PASS).count(),
                "rejected": samples.filter(result=AuditSample.Result.REJECT).count(),
            },
        })
