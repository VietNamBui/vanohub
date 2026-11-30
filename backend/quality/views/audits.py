import logging
from datetime import timedelta
from typing import Any

from django.conf import settings
from django.db import transaction
from django.db.models import Count, Prefetch, Q
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework import mixins, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.datetime_utils import PG_INT32_MAX, app_timezone, format_rfc3339_utc, parse_int_param
from accounts.models import Role, User
from accounts.pagination import OptionalPagination
from accounts.permissions import Cap, ProjectScopedViewMixin
from accounts.serializers import UserBriefSerializer
from accounts.validation import validated_dict
from cvat_integration.assignee import schedule_assignee_push
from cvat_integration.client import CvatClient, CvatError
from cvat_integration.models import CvatAccount
from jobs.models import Job, JobStatus
from jobs.serializers import JobSerializer
from jobs.services import ensure_editable, ensure_not_escalated
from jobs.submissions import record_qc_baseline
from projects.models import ActivityLog, Batch, DataStatus, EscalationPolicy, UserNotification
from projects.notifications import (
    notify_assigned,
    notify_batch_audit_completed,
    notify_batch_ready_for_delivery,
    notify_escalated,
    notify_pm_rework_unassigned,
    notify_qc2_audit_assigned,
    notify_rework,
    notify_unassigned,
    summarize_review_errors,
)

from ..issues import acceptance_blocking_issues, materialize_reject_errors
from ..models import Audit, AuditSample, ErrorCategory, ReviewError, ReviewStage
from ..qc2 import ensure_qc2_sample, four_eyes_conflicts, maybe_close
from ..serializers import (
    AssignAuditorSerializer,
    AuditDetailSerializer,
    AuditSampleSerializer,
    AuditSerializer,
    CreateAuditSerializer,
    FrameMarkSerializer,
    PassSerializer,
    RejectSerializer,
)

logger = logging.getLogger(__name__)


class AuditViewSet(
    ProjectScopedViewMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    viewsets.GenericViewSet,
):
    """Các đợt QC2 theo task hoặc nhóm job.

    - PM (`Cap.MANAGE_AUDITS`) tạo đợt mới, mở lại, tăng % lấy mẫu và xem mọi đợt.
    - QC2 chuyên trách (`Cap.PERFORM_AUDIT`) chỉ thấy đợt có lượt của mình.
    """

    serializer_class = AuditSerializer
    pagination_class = OptionalPagination
    required_capabilities = {
        "list": [Cap.MANAGE_AUDITS, Cap.PERFORM_AUDIT, Cap.VIEW_DASHBOARD],
        "retrieve": [Cap.MANAGE_AUDITS, Cap.PERFORM_AUDIT, Cap.VIEW_DASHBOARD],
        "*": Cap.MANAGE_AUDITS,
    }

    def get_serializer_class(self) -> Any:
        return AuditDetailSerializer if self.action == "retrieve" else AuditSerializer

    def get_queryset(self) -> Any:
        queryset = (
            Audit.objects.filter(project=self.project)
            .select_related("batch__dataset", "created_by", "auditor", "project")
            .prefetch_related("samples__job")
            .annotate(
                sample_count=Count("samples"),
                passed=Count("samples", filter=Q(samples__result=AuditSample.Result.PASS)),
                rejected=Count("samples", filter=Q(samples__result=AuditSample.Result.REJECT)),
                pending=Count("samples", filter=Q(samples__result=AuditSample.Result.PENDING)),
            )
        )
        if not (self.has_cap(Cap.MANAGE_AUDITS) or self.has_cap(Cap.VIEW_DASHBOARD)):
            queryset = queryset.filter(Q(samples__auditor=self.request.user) | Q(auditor=self.request.user)).distinct()
        p = self.request.query_params
        if p.get("status"):
            queryset = queryset.filter(status=p["status"])
        batch_param = p.get("batch") or p.get("task")
        if batch_param:
            queryset = queryset.filter(batch_id=parse_int_param(batch_param, "batch"))
        if p.get("project"):
            queryset = queryset.filter(batch__dataset_id=parse_int_param(p["project"], "project"))
        if p.get("team"):
            queryset = queryset.filter(batch__team_id=parse_int_param(p["team"], "team"))
        if p.get("days"):
            days = parse_int_param(p["days"], "days", min_value=1, max_value=3650)
            queryset = queryset.filter(created_at__gte=timezone.now() - timedelta(days=days))
        return queryset.order_by("-created_at", "-id")

    @extend_schema(request=CreateAuditSerializer, responses={201: AuditSerializer(many=True)})
    def create(self, request: Any, project_id: Any) -> Response:
        v = validated_dict(CreateAuditSerializer(data=request.data))
        auditor = User.objects.filter(pk=v["auditor"], is_active=True).first()
        if not auditor or Role.QC2 not in auditor.get_project_roles(self.project):
            raise ValidationError({"auditor": "QC2 phụ trách phải có vị trí QC2 trong dự án."})

        chosen_method = v["method"] or self.project.sampling_method
        chosen_stratify = v["stratify_by"] or self.project.stratify_by
        created: list[Audit] = []
        assigned_by_audit: list[tuple[Audit, list[Job]]] = []
        replaced_auditors: list[tuple[Job, User]] = []
        pushed_job_ids: list[int] = []

        with transaction.atomic():
            if v["scope"] == Audit.Scope.TASK:
                batches = list(
                    Batch.objects.select_for_update(of=("self",))
                    .select_related("dataset")
                    .filter(project=self.project, pk__in=v["tasks"])
                    .order_by("id")
                )
                if not batches:
                    raise ValidationError({"tasks": "Không tìm thấy task hợp lệ trong dự án."})
                batch_ids = [b.pk for b in batches]
                open_audits = {
                    a.batch_id: a
                    for a in Audit.objects.select_for_update(of=("self",))
                    .filter(batch_id__in=batch_ids, scope=Audit.Scope.TASK, status=Audit.Status.IN_PROGRESS)
                    .order_by("id")
                }
                pending_job_ids = set(
                    AuditSample.objects.filter(
                        audit__batch_id__in=batch_ids,
                        result=AuditSample.Result.PENDING,
                    ).values_list("job_id", flat=True)
                )
                jobs_by_batch: dict[int, list[Job]] = {bid: [] for bid in batch_ids}
                for job in (
                    Job.objects.select_for_update(of=("self",))
                    .select_related("batch", "dataset", "project")
                    .filter(
                        project=self.project,
                        batch_id__in=batch_ids,
                        status__in=[JobStatus.PENDING_QC2, JobStatus.QC1_PASSED],
                        is_locked=False,
                    )
                    .exclude(pk__in=pending_job_ids)
                    .order_by("id")
                ):
                    jobs_by_batch[job.batch_id].append(job)

                now = timezone.now()
                for batch in batches:
                    audit = open_audits.get(batch.pk)
                    if audit is not None:
                        audit.sampling_rate = v["rate"]
                        audit.method = chosen_method
                        audit.stratify_by = chosen_stratify
                        audit.auditor = auditor
                        audit.save(update_fields=["sampling_rate", "method", "stratify_by", "auditor"])
                    else:
                        audit = Audit.objects.create(
                            project=self.project,
                            batch=batch,
                            scope=Audit.Scope.TASK,
                            method=chosen_method,
                            stratify_by=chosen_stratify,
                            sampling_rate=v["rate"],
                            seed=0,
                            eligible_count=0,
                            auditor=auditor,
                            created_by=request.user,
                        )
                    audit_jobs: list[Job] = []
                    for job in jobs_by_batch.get(batch.pk, []):
                        if auditor.pk in four_eyes_conflicts(job) or acceptance_blocking_issues(job):
                            continue
                        if job.status == JobStatus.QC1_PASSED:
                            job.status = JobStatus.PENDING_QC2
                            job.status_changed_at = now
                            job.save(update_fields=["status", "status_changed_at", "updated_at"])
                        ensure_qc2_sample(
                            job,
                            auditor=auditor,
                            actor=request.user,
                            audit=audit,
                        )
                        audit_jobs.append(job)
                        pushed_job_ids.append(job.pk)
                    created.append(audit)
                    if audit_jobs:
                        assigned_by_audit.append((audit, audit_jobs))
            else:
                requested_job_ids = list(dict.fromkeys(v["jobs"]))
                batch_ids = list(
                    Job.objects.filter(project=self.project, pk__in=requested_job_ids)
                    .values_list("batch_id", flat=True)
                    .distinct()
                )
                list(
                    Batch.objects.select_for_update(of=("self",))
                    .filter(project=self.project, pk__in=batch_ids)
                    .order_by("id")
                )
                pending_samples = {
                    s.job_id: s
                    for s in AuditSample.objects.select_for_update(of=("self",))
                    .select_related("auditor")
                    .filter(
                        job__project=self.project,
                        job_id__in=requested_job_ids,
                        result=AuditSample.Result.PENDING,
                    )
                    .order_by("id")
                }
                jobs = list(
                    Job.objects.select_for_update(of=("self",))
                    .select_related("batch", "dataset", "project")
                    .filter(
                        project=self.project,
                        pk__in=requested_job_ids,
                        status__in=[JobStatus.PENDING_QC2, JobStatus.QC1_PASSED],
                        is_locked=False,
                    )
                    .order_by("id")
                )
                if not jobs or len(jobs) != len(requested_job_ids):
                    raise ValidationError({"jobs": "Chỉ tạo audit cho job đang Chờ QC2 và không bị khoá."})

                now = timezone.now()
                for job in jobs:
                    if auditor.pk in four_eyes_conflicts(job):
                        raise ValidationError(f"Luật bốn mắt: QC2 đã annotate / QC1 job J-{job.cvat_job_id or job.pk}.")
                    blockers = acceptance_blocking_issues(job)
                    if blockers:
                        ids_str = ", ".join(f"#{b.cvat_issue_id}" for b in blockers[:5])
                        raise ValidationError(
                            f"Job J-{job.cvat_job_id or job.pk} còn {len(blockers)} issue chưa xử lý ({ids_str})."
                        )
                    if job.status == JobStatus.QC1_PASSED:
                        job.status = JobStatus.PENDING_QC2
                        job.status_changed_at = now
                        job.save(update_fields=["status", "status_changed_at", "updated_at"])
                    audit = Audit.objects.create(
                        project=self.project,
                        batch=job.batch,
                        scope=Audit.Scope.JOB,
                        method=chosen_method,
                        stratify_by=chosen_stratify,
                        sampling_rate=v["rate"],
                        seed=0,
                        eligible_count=1,
                        auditor=auditor,
                        created_by=request.user,
                    )
                    existing_pending = pending_samples.get(job.pk)
                    if existing_pending is not None:
                        if existing_pending.auditor is not None and existing_pending.auditor_id != auditor.pk:
                            replaced_auditors.append((job, existing_pending.auditor))
                        existing_pending.delete()
                    ensure_qc2_sample(
                        job,
                        auditor=auditor,
                        actor=request.user,
                        audit=audit,
                    )
                    pushed_job_ids.append(job.pk)
                    created.append(audit)
                    assigned_by_audit.append((audit, [job]))

            if pushed_job_ids:
                schedule_assignee_push(pushed_job_ids)
            with timezone.override(app_timezone()):
                for job, prev_auditor in replaced_auditors:
                    notify_unassigned(
                        self.project,
                        job,
                        prev_auditor,
                        role_label="QC2",
                        reason="Đã tạo đợt audit QC2 mới cho job.",
                        actor=request.user,
                    )
                for audit, audit_jobs in assigned_by_audit:
                    notify_qc2_audit_assigned(self.project, audit, audit_jobs, auditor, actor=request.user)
            for audit in created:
                ActivityLog.record(
                    project=self.project,
                    actor=request.user,
                    action="project.settings",
                    target=audit,
                    after={
                        "event": "audit.create",
                        "scope": audit.scope,
                        "rate": audit.sampling_rate,
                        "method": audit.method,
                        "stratify_by": audit.stratify_by,
                        "auditor": auditor.username,
                    },
                )
        rows = self.get_queryset().filter(pk__in=[a.pk for a in created])
        return Response(AuditSerializer(rows, many=True, context=self.get_serializer_context()).data, status=201)

    @extend_schema(request=None, responses={200: AuditSerializer})
    @action(detail=True, methods=["post"])
    def reopen(self, request: Any, project_id: Any, pk: Any = None) -> Response:
        """Mở lại đợt audit đã chốt để QC2 kiểm thêm."""
        try:
            audit_id = parse_int_param(pk, "pk")
        except ValidationError as exc:
            raise NotFound("Không tìm thấy đợt audit.") from exc
        with transaction.atomic():
            audit = Audit.objects.select_for_update(of=("self",)).filter(pk=audit_id, project=self.project).first()
            if audit is None:
                raise NotFound("Không tìm thấy đợt audit.")
            audit.status = Audit.Status.IN_PROGRESS
            audit.completed_at = None
            audit.save(update_fields=["status", "completed_at"])
            UserNotification.objects.filter(
                project=self.project,
                batch=audit.batch,
                category=UserNotification.Category.REVIEW_NEEDED,
                action_url=f"/projects/{self.project.id}/quality/audits/{audit.id}",
                is_pinned_pending=True,
            ).update(is_pinned_pending=False)
            ActivityLog.record(
                project=self.project,
                actor=request.user,
                action="project.settings",
                target=audit,
                after={"event": "audit.reopen", "status": Audit.Status.IN_PROGRESS},
            )
        return Response(
            AuditSerializer(self.get_queryset().get(pk=audit.pk), context=self.get_serializer_context()).data
        )

    @extend_schema(request=None, responses={200: AuditSerializer})
    @action(detail=True, methods=["post"], url_path="raise-rate")
    def raise_rate(self, request: Any, project_id: Any, pk: Any = None) -> Response:
        """Tăng % mẫu (+10, tối đa 100) và mở lại đợt audit."""
        try:
            audit_id = parse_int_param(pk, "pk")
        except ValidationError as exc:
            raise NotFound("Không tìm thấy đợt audit.") from exc
        with transaction.atomic():
            audit = Audit.objects.select_for_update(of=("self",)).filter(pk=audit_id, project=self.project).first()
            if audit is None:
                raise NotFound("Không tìm thấy đợt audit.")
            before = audit.sampling_rate
            audit.sampling_rate = min(100, before + 10)
            audit.status = Audit.Status.IN_PROGRESS
            audit.completed_at = None
            audit.save(update_fields=["sampling_rate", "status", "completed_at"])
            ActivityLog.record(
                project=self.project,
                actor=request.user,
                action="project.settings",
                target=audit,
                before={"sampling_rate": before},
                after={"event": "audit.raise_rate", "sampling_rate": audit.sampling_rate},
            )
        return Response(
            AuditSerializer(self.get_queryset().get(pk=audit.pk), context=self.get_serializer_context()).data
        )


class AuditSampleViewSet(
    ProjectScopedViewMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    viewsets.GenericViewSet,
):
    """Thực hiện QC2 theo frame: Pass / Reject / Mark / Start từng lượt audit và PM phân auditor."""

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
        """Khoá theo thứ tự chuẩn PostgreSQL Batch → AuditSample → Job trước khi kiểm tra và cập nhật."""
        try:
            sample_id = parse_int_param(pk, "pk")
        except ValidationError as exc:
            raise NotFound("Không tìm thấy mẫu QC2.") from exc
        batch_id = (
            AuditSample.objects.filter(pk=sample_id, audit__project=self.project)
            .values_list("audit__batch_id", flat=True)
            .first()
        )
        if batch_id is None:
            raise NotFound("Không tìm thấy mẫu QC2.")
        batch = Batch.objects.select_for_update(of=("self",)).filter(pk=batch_id, project=self.project).first()
        if batch is None:
            raise NotFound("Không tìm thấy mẫu QC2.")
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
        if sample.audit.batch_id != batch_id or job.batch_id != batch_id:
            raise ValidationError("Job vừa được chuyển task, vui lòng thử lại.")
        sample.job = job
        return sample, job

    def _prefetch_checked_object_count(self, pk: Any) -> tuple[int | None, list[int] | None]:
        """Đếm số cuboid trên các frame mẫu từ CVAT bên ngoài transaction (fail-open khi CVAT lỗi)."""
        if not (settings.CVAT_URL or "").strip():
            return None, None
        try:
            sample_id = parse_int_param(pk, "pk")
        except ValidationError:
            return None, None
        pre_sample = (
            AuditSample.objects.select_related("audit", "job", "job__batch", "job__dataset", "job__project")
            .filter(pk=sample_id, audit__project=self.project)
            .first()
        )
        if pre_sample is None or pre_sample.checked_object_count is not None:
            return None, None
        if pre_sample.result != AuditSample.Result.PENDING or pre_sample.audit.status != Audit.Status.IN_PROGRESS:
            return None, None
        if not self.has_cap(Cap.MANAGE_AUDITS) and pre_sample.auditor_id != self.request.user.id:
            return None, None
        pre_job = pre_sample.job
        if (
            pre_job.cvat_job_id is None
            or pre_job.status != JobStatus.PENDING_QC2
            or pre_job.is_locked
            or pre_job.batch.status != DataStatus.ACTIVE
            or pre_job.dataset.status != DataStatus.ACTIVE
            or (pre_job.is_escalated and pre_job.project.escalation_policy == EscalationPolicy.BLOCK)
        ):
            return None, None
        raw_frames = pre_sample.frames
        if not isinstance(raw_frames, list) or not raw_frames:
            return None, None
        if not all(isinstance(f, int) and not isinstance(f, bool) for f in raw_frames):
            return None, None
        frames = list(raw_frames)
        if self.request.user.id in four_eyes_conflicts(pre_job):
            return None, None

        client: CvatClient | None = None
        try:
            client = CvatClient(
                organization=self.project.cvat_org_slug or None,
                timeout=10,
                max_duration_seconds=12.0,
            )
            raw_count = client.count_job_objects(
                pre_job.cvat_job_id,
                start_frame=pre_job.cvat_start_frame,
                stop_frame=pre_job.cvat_stop_frame,
                included_frames=frames,
                allow_missing_meta=True,
            )
            if (
                not isinstance(raw_count, int)
                or isinstance(raw_count, bool)
                or raw_count < 0
                or raw_count > PG_INT32_MAX
            ):
                raise CvatError(f"Số object trả về từ CVAT không hợp lệ: {raw_count!r}")
            return raw_count, frames
        except CvatError as exc:
            logger.warning(
                "CVAT checked_object_count prefetch failed for sample %s (job %s, cvat_job_id=%s): %s",
                pre_sample.pk,
                pre_job.pk,
                pre_job.cvat_job_id,
                exc,
            )
            return None, None
        finally:
            if client is not None:
                client.close()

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

    def _finish(
        self,
        sample: AuditSample,
        result: str,
        comment: str,
        *,
        checked_object_count: int | None = None,
        prefetched_frames: list[int] | None = None,
    ) -> None:
        """Cập nhật kết quả lượt QC2 và lưu checked_object_count theo các frame mẫu nếu đã lấy từ CVAT."""
        sample.result = result
        sample.reviewed_by = self.request.user
        sample.reviewed_at = timezone.now()
        sample.reviewed_cvat_updated_at = sample.job.cvat_updated_at
        sample.comment = comment
        if not sample.auditor_id:
            sample.auditor = self.request.user
        update_fields = [
            "result",
            "reviewed_by",
            "reviewed_at",
            "reviewed_cvat_updated_at",
            "comment",
            "auditor",
        ]
        if (
            checked_object_count is not None
            and sample.checked_object_count is None
            and prefetched_frames is not None
            and sample.frames == prefetched_frames
        ):
            sample.checked_object_count = checked_object_count
            update_fields.append("checked_object_count")
        sample.save(update_fields=update_fields)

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
                Q(batch=batch, action_url__contains="/qc2/")
                | Q(batch=batch, action_url="")
                | Q(
                    job__isnull=True,
                    batch__isnull=True,
                    title=f"Task {batch.name} đã được xác nhận chuyển QC2",
                )
            ).update(is_pinned_pending=False)

    @extend_schema(request=PassSerializer, responses={200: AuditSampleSerializer})
    @action(detail=True, methods=["post"], url_path="pass")
    def pass_(self, request: Any, project_id: Any, pk: Any = None) -> Response:
        prefetched_count, prefetched_frames = self._prefetch_checked_object_count(pk)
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
            now = timezone.now()
            self._finish(
                sample,
                AuditSample.Result.PASS,
                data["comment"],
                checked_object_count=prefetched_count,
                prefetched_frames=prefetched_frames,
            )
            job.status = JobStatus.APPROVED
            job.status_changed_at = now
            job.save(update_fields=["status", "status_changed_at", "updated_at"])
            record_qc_baseline(job, job.object_count, now)
            audit_closed = maybe_close(sample.audit)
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
            notify_batch_audit_completed(
                self.project,
                job.batch,
                sample.audit,
                audit_closed=audit_closed,
                actor=request.user,
            )
            notify_batch_ready_for_delivery(self.project, job.batch, actor=request.user)
        return Response(self.get_serializer(self._base_queryset().get(pk=sample.pk)).data)

    @extend_schema(request=RejectSerializer, responses={200: AuditSampleSerializer})
    @action(detail=True, methods=["post"])
    def reject(self, request: Any, project_id: Any, pk: Any = None) -> Response:
        """Reject → ghi lỗi cấu trúc, job về Rework (Annotator sửa), tăng vòng rework, vượt ngưỡng thì Escalated."""
        prefetched_count, prefetched_frames = self._prefetch_checked_object_count(pk)
        with transaction.atomic():
            sample, job = self._lock_sample_and_job(pk)
            self._check_can_review(sample)
            data = validated_dict(RejectSerializer(data=request.data, context=self.get_serializer_context()))
            errors = data["errors"]
            rework_scope = data["rework_scope"]
            comment = data["comment"]
            now = timezone.now()
            self._finish(
                sample,
                AuditSample.Result.REJECT,
                comment,
                checked_object_count=prefetched_count,
                prefetched_frames=prefetched_frames,
            )

            round_at_review = max(job.total_rework_rounds, job.rework_round)
            err_count = materialize_reject_errors(
                job,
                project=self.project,
                stage=ReviewStage.QC2,
                actor=request.user,
                errors=errors,
                sample=sample,
            )
            error_summary = summarize_review_errors(job, stage=ReviewStage.QC2, rework_round=round_at_review)

            cleared_inactive = False
            prev_annotator_name = ""
            if job.annotator is not None and not job.annotator.is_active:
                prev_annotator_name = job.annotator.username
                job.annotator = None
                cleared_inactive = True
            job.status = JobStatus.REWORK
            job.status_changed_at = now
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
                "status_changed_at",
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
            record_qc_baseline(job, job.object_count, now)
            audit_closed = maybe_close(sample.audit)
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
                    error_summary=error_summary,
                    rework_scope=rework_scope,
                    actor=request.user,
                    include_qc1=True,
                )
            if cleared_inactive:
                notify_pm_rework_unassigned(self.project, job, previous_username=prev_annotator_name)
            if newly_escalated:
                notify_escalated(self.project, job, actor=request.user)
            notify_batch_audit_completed(
                self.project,
                job.batch,
                sample.audit,
                audit_closed=audit_closed,
                actor=request.user,
            )
        return Response(self.get_serializer(self._base_queryset().get(pk=sample.pk)).data)

    @extend_schema(request=None, responses={200: OpenApiTypes.OBJECT})
    @action(detail=True, methods=["post"])
    def start(self, request: Any, project_id: Any, pk: Any = None) -> Response:
        """QC2 bấm mở CVAT: chuyển state sang 'in progress' trên stage validation (hoặc acceptance cũ)."""
        with transaction.atomic():
            sample, job = self._lock_sample_and_job(pk)
            if not self.has_cap(Cap.MANAGE_AUDITS) and sample.auditor_id != request.user.id:
                raise NotFound("Không tìm thấy mẫu QC2.")
            if (
                sample.result == AuditSample.Result.PENDING
                and sample.audit.status == Audit.Status.IN_PROGRESS
                and job.status == JobStatus.PENDING_QC2
                and not job.is_locked
            ):
                if request.user.id in four_eyes_conflicts(job):
                    raise PermissionDenied("Luật bốn mắt: bạn đã annotate hoặc QC1 job này.")
                if (
                    job.cvat_job_id is not None
                    and bool((getattr(settings, "CVAT_URL", "") or "").strip())
                    and not CvatAccount.objects.filter(user=request.user).exists()
                ):
                    raise ValidationError(
                        "Vui lòng liên kết tài khoản CVAT trước khi bắt đầu kiểm tra job trên CVAT."
                    )
                target_stage = job.cvat_stage if job.cvat_stage in ("validation", "acceptance") else "validation"
                job.cvat_stage = target_stage
                job.cvat_state = "in progress"
                job.save(update_fields=["cvat_stage", "cvat_state", "updated_at"])
        return Response({"cvat_state": job.cvat_state, "status": job.status})

    @extend_schema(request=FrameMarkSerializer, responses={200: AuditSampleSerializer})
    @action(detail=True, methods=["post"])
    def mark(self, request: Any, project_id: Any, pk: Any = None) -> Response:
        """QC2 đánh dấu một frame mẫu đã xem / có lỗi (chưa kết luận job)."""
        with transaction.atomic():
            sample, _ = self._lock_sample_and_job(pk)
            self._check_can_review(sample)
            v = validated_dict(FrameMarkSerializer(data=request.data))
            if v["frame"] not in sample.frames:
                raise ValidationError("Frame này không nằm trong mẫu.")
            marks = dict(sample.frame_marks or {})
            key = str(v["frame"])
            if v["state"] == "none":
                marks.pop(key, None)
            else:
                category = None
                if v["state"] == "error":
                    category = ErrorCategory.objects.filter(
                        project=self.project,
                        pk=v.get("category"),
                        is_active=True,
                    ).first()
                    if category is None or category.applies_to == ErrorCategory.AppliesTo.QC1:
                        raise ValidationError("Chọn danh mục lỗi hợp lệ dùng cho QC2.")
                marks[key] = {
                    "state": v["state"],
                    "category": category.pk if category else None,
                    "category_name": category.name if category else None,
                    "note": v["note"],
                }
            sample.frame_marks = marks
            sample.save(update_fields=["frame_marks"])
        return Response(self.get_serializer(self._base_queryset().get(pk=sample.pk)).data)

    @extend_schema(request=AssignAuditorSerializer, responses={200: AuditSampleSerializer})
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
            note = (data.get("note") or "").strip()
            auditor = User.objects.select_for_update().filter(pk=data["auditor"], is_active=True).first()
            if not auditor or Role.QC2 not in auditor.get_project_roles(self.project):
                raise ValidationError("Auditor phải có quyền QC2 trong dự án.")
            if auditor.id in four_eyes_conflicts(job):
                raise ValidationError("Luật bốn mắt: người này đã annotate hoặc QC1 job.")
            prev_auditor = sample.auditor
            sample.auditor = auditor
            sample.save(update_fields=["auditor"])
            schedule_assignee_push([sample.job_id])
            ActivityLog.record(
                project=self.project,
                actor=request.user,
                action="qc2.assign_auditor",
                target=job,
                job=job,
                before={"auditor": prev_auditor.username if prev_auditor else None},
                after={"auditor": auditor.username},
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
        return Response(self.get_serializer(self._base_queryset().get(pk=sample.pk)).data)


SAMPLING_FIELDS = ("sampling_rate", "sampling_method", "stratify_by")


@extend_schema(responses={200: OpenApiTypes.OBJECT})
class AuditStrategyView(ProjectScopedViewMixin, APIView):
    """GET /api/projects/{id}/audit-strategy/ — quy tắc QC2 đang áp dụng (chỉ PM)."""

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
            "sampling_method": project.sampling_method,
            "stratify_by": project.stratify_by,
            "can_edit": self.has_cap(Cap.MANAGE_SETTINGS),
            "history": history[:20],
            "stats": {
                "pending": samples.filter(result=AuditSample.Result.PENDING).count(),
                "passed": samples.filter(result=AuditSample.Result.PASS).count(),
                "rejected": samples.filter(result=AuditSample.Result.REJECT).count(),
            },
        })


def frame_progress(samples: list[AuditSample]) -> dict[str, int]:
    """{"total", "viewed", "ok", "error"} theo frame của các lượt QC2."""
    total = viewed = error = 0
    for s in samples:
        marks = s.frame_marks or {}
        total += len(s.frames)
        if s.result == AuditSample.Result.PENDING:
            viewed += sum(1 for f in s.frames if str(f) in marks)
            error += sum(1 for f in s.frames if (marks.get(str(f)) or {}).get("state") == "error")
        else:
            viewed += len(s.frames)
            error += sum(1 for m in marks.values() if isinstance(m, dict) and m.get("state") == "error") or (
                1 if s.result == AuditSample.Result.REJECT else 0
            )
    return {"total": total, "viewed": viewed, "error": error, "ok": viewed - error}


@extend_schema(responses={200: OpenApiTypes.OBJECT})
class Qc2DashboardView(ProjectScopedViewMixin, APIView):
    """GET /api/projects/{id}/qc2/dashboard/ — Dashboard QC2 theo lượt audit của người dùng."""

    required_capabilities = {"*": Cap.PERFORM_AUDIT}

    def get(self, request: Any, project_id: Any) -> Response:
        project, user = self.project, request.user
        tz = app_timezone()
        today = timezone.localtime(timezone.now(), tz).date()
        first_day = today - timedelta(days=13)
        target = project.kpi_qc2_target

        mine = AuditSample.objects.filter(audit__project=project, auditor=user)
        reviewed = list(
            mine.filter(reviewed_at__isnull=False, reviewed_at__gte=timezone.now() - timedelta(days=15)).values_list(
                "reviewed_at", flat=True
            )
        )
        daily = [
            {
                "date": (first_day + timedelta(days=i)).isoformat(),
                "value": sum(
                    1 for at in reviewed if at is not None and timezone.localtime(at, tz).date() == first_day + timedelta(days=i)
                ),
            }
            for i in range(14)
        ]
        done_today = daily[-1]["value"]

        open_audits = list(
            Audit.objects.filter(project=project, status=Audit.Status.IN_PROGRESS, samples__auditor=user)
            .distinct()
            .select_related("batch")
            .order_by("-created_at", "-id")
            .annotate(
                mine_total=Count("samples", filter=Q(samples__auditor=user)),
                mine_done=Count(
                    "samples",
                    filter=Q(samples__auditor=user) & ~Q(samples__result=AuditSample.Result.PENDING),
                ),
            )
        )
        current: dict[str, Any] | None = None
        if open_audits:
            audit = open_audits[0]
            samples = list(audit.samples.filter(auditor=user))
            current = {
                "id": audit.pk,
                "task": audit.batch.name,
                "rate": audit.sampling_rate,
                "deadline": format_rfc3339_utc(audit.batch.deadline),
                **frame_progress(samples),
            }

        errors = ReviewError.objects.filter(
            job__project=project,
            stage=ReviewStage.QC2,
            reported_by=user,
            is_voided=False,
            created_at__gte=timezone.now() - timedelta(days=7),
        )
        pending = list(
            mine.filter(result=AuditSample.Result.PENDING, audit__status=Audit.Status.IN_PROGRESS)
            .select_related(
                "job__batch",
                "job__dataset",
                "job__annotator",
                "job__qc1_reviewer",
                "job__project",
            )
            .prefetch_related(
                Prefetch(
                    "job__audit_samples",
                    queryset=AuditSample.objects.filter(
                        audit__status=Audit.Status.IN_PROGRESS,
                        result=AuditSample.Result.PENDING,
                    )
                    .select_related("auditor")
                    .order_by("-id"),
                    to_attr="open_samples",
                )
            )
            .order_by("job__deadline", "id")[:5]
        )
        jobs = list(
            JobSerializer([s.job for s in pending], many=True, context={"request": request, "project": project}).data
        )
        for row, s in zip(jobs, pending, strict=True):
            row["sample_id"] = s.pk
            row["audit_id"] = s.audit_id
        return Response({
            "kpi_today": {
                "value": done_today,
                "target": target,
                "unit": "job",
                "percent": round(done_today * 100 / target) if target else 0,
            },
            "daily": daily,
            "target": target,
            "current": current,
            "pending_frames": (current["total"] - current["viewed"]) if current else 0,
            "serious": {
                "count": errors.filter(severity="critical").count(),
                "recent": list(errors.order_by("-created_at").values_list("severity", flat=True)[:6]),
                "total": errors.count(),
            },
            "open_audits": {
                "total": len(open_audits),
                "doing": sum(1 for a in open_audits if getattr(a, "mine_done", 0)),
                "waiting": sum(1 for a in open_audits if not getattr(a, "mine_done", 0)),
                "items": [
                    {
                        "id": a.pk,
                        "task": a.batch.name,
                        "done": int(getattr(a, "mine_done", 0) or 0),
                        "total": int(getattr(a, "mine_total", 0) or 0),
                    }
                    for a in open_audits[:3]
                ],
            },
            "jobs": jobs,
        })
