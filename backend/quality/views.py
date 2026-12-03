from datetime import timedelta

from django.db import transaction
from django.db.models import Count, Prefetch, Q
from django.utils import timezone
from rest_framework import mixins, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import Role, User
from accounts.permissions import Cap, ProjectScopedViewMixin
from accounts.serializers import UserBriefSerializer
from cvat_integration.assignee import schedule_assignee_push
from cvat_integration.sync import sync_if_stale
from cvat_integration.workflow import push_stage_quietly
from jobs.models import CvatIssue, JobStatus
from projects.models import ActivityLog

from .models import Audit, AuditSample, ErrorCategory, ReviewError, ReviewStage
from .qc2 import maybe_close
from .serializers import (
    AuditDetailSerializer,
    AuditSampleSerializer,
    AuditSerializer,
    CreateAuditSerializer,
    ErrorCategorySerializer,
    FrameMarkSerializer,
    PassSerializer,
    RejectSerializer,
)


class ErrorCategoryViewSet(
    ProjectScopedViewMixin,
    mixins.ListModelMixin,
    mixins.CreateModelMixin,
    mixins.UpdateModelMixin,
    mixins.DestroyModelMixin,
    viewsets.GenericViewSet,
):
    """Danh mục lỗi (Cấu hình › Danh mục lỗi).

    Xoá: lỗi chưa từng được ghi → xoá hẳn; đã có lỗi ghi theo loại này → chỉ ẩn (is_active=false) để giữ lịch sử.
    """

    def perform_destroy(self, instance):
        category = instance
        if category.errors.exists():
            category.is_active = False
            category.save(update_fields=["is_active"])
            action = "error_category.deactivate"
        else:
            category.delete()
            action = "error_category.delete"
        ActivityLog.record(
            project=self.project, actor=self.request.user, action=action, target=self.project, note=category.name
        )

    serializer_class = ErrorCategorySerializer
    required_capabilities = {"list": Cap.VIEW_PROJECT, "*": Cap.MANAGE_QUALITY_CATALOG}

    def get_queryset(self):
        queryset = ErrorCategory.objects.filter(project=self.project)
        if self.request.query_params.get("active") == "1":
            queryset = queryset.filter(is_active=True)
        stage = self.request.query_params.get("stage")
        if stage in ("qc1", "qc2"):
            queryset = queryset.filter(applies_to__in=[stage, "both"], is_active=True)
        return queryset

    def perform_create(self, serializer):
        category = serializer.save(project=self.project)
        ActivityLog.record(
            project=self.project, actor=self.request.user, action="error_category.create", target=category
        )

    def perform_update(self, serializer):
        category = serializer.save()
        ActivityLog.record(
            project=self.project, actor=self.request.user, action="error_category.update", target=category
        )


def _four_eyes_conflicts(job):
    """Luật bốn mắt: không audit job mình đã annotate hoặc đã QC1."""
    return {uid for uid in (job.annotator_id, job.qc1_reviewer_id) if uid}


class AuditViewSet(ProjectScopedViewMixin, mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    """Đợt audit QC2 (Chất lượng › Audit) — xem quality/qc2.py.

    - PM (Cap.MANAGE_AUDITS) thấy mọi đợt, tạo audit, mở lại, tăng % mẫu.
    - QC2 chuyên trách chỉ thấy đợt có lượt được giao cho mình.
    """

    required_capabilities = {
        "list": [Cap.MANAGE_AUDITS, Cap.PERFORM_AUDIT],
        "retrieve": [Cap.MANAGE_AUDITS, Cap.PERFORM_AUDIT],
        "*": Cap.MANAGE_AUDITS,
    }

    def get_serializer_class(self):
        return AuditDetailSerializer if self.action == "retrieve" else AuditSerializer

    def create(self, request, project_id):
        from projects.models import Batch

        from .qc2 import ensure_qc2_sample

        data = CreateAuditSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        v = data.validated_data
        auditor = User.objects.filter(pk=v["auditor"]).first()
        if not auditor or Role.QC2 not in auditor.get_project_roles(self.project):
            raise ValidationError({"auditor": "QC2 phụ trách phải có vị trí QC2 trong organization."})
        created = []
        with transaction.atomic():
            if v["scope"] == Audit.Scope.TASK:
                for batch in Batch.objects.filter(project=self.project, pk__in=v["tasks"]):
                    audit = Audit.objects.filter(
                        batch=batch, scope=Audit.Scope.TASK, status=Audit.Status.IN_PROGRESS
                    ).first()
                    if audit:  # đã có audit Task đang mở → cập nhật % và QC2
                        audit.sampling_rate, audit.auditor = v["rate"], auditor
                        audit.save(update_fields=["sampling_rate", "auditor"])
                    else:
                        audit = Audit.objects.create(
                            project=self.project,
                            batch=batch,
                            scope=Audit.Scope.TASK,
                            method="random",
                            sampling_rate=v["rate"],
                            seed=0,
                            eligible_count=0,
                            auditor=auditor,
                            created_by=request.user,
                        )
                    for job in batch.jobs.filter(status=JobStatus.PENDING_QC2).exclude(
                        audit_samples__result=AuditSample.Result.PENDING
                    ):
                        if auditor.pk not in _four_eyes_conflicts(job):
                            ensure_qc2_sample(job, auditor=auditor, actor=request.user, audit=audit)
                            schedule_assignee_push([job.pk])
                    created.append(audit)
            else:
                from jobs.models import Job

                jobs = Job.objects.filter(project=self.project, pk__in=v["jobs"], status=JobStatus.PENDING_QC2)
                if not jobs:
                    raise ValidationError({"jobs": "Chỉ tạo audit cho job đang Chờ QC2."})
                for job in jobs.select_related("batch"):
                    if auditor.pk in _four_eyes_conflicts(job):
                        raise ValidationError(f"Luật bốn mắt: QC2 đã annotate / QC1 job J-{job.cvat_job_id or job.pk}.")
                    audit = Audit.objects.create(
                        project=self.project,
                        batch=job.batch,
                        scope=Audit.Scope.JOB,
                        method="random",
                        sampling_rate=v["rate"],
                        seed=0,
                        eligible_count=0,
                        auditor=auditor,
                        created_by=request.user,
                    )
                    pending = job.audit_samples.filter(result=AuditSample.Result.PENDING).first()
                    if pending:  # đã giao QC2 trước đó → chuyển sang đợt mới với % frame mới
                        pending.delete()
                    ensure_qc2_sample(job, auditor=auditor, actor=request.user, audit=audit)
                    schedule_assignee_push([job.pk])
                    created.append(audit)
            for audit in created:
                ActivityLog.record(
                    project=self.project,
                    actor=request.user,
                    action="audit.create",
                    target=audit,
                    after={"scope": audit.scope, "rate": audit.sampling_rate, "auditor": auditor.username},
                )
        return Response(
            AuditSerializer(
                self.get_queryset().filter(pk__in=[a.pk for a in created]),
                many=True,
                context=self.get_serializer_context(),
            ).data,
            status=201,
        )

    @action(detail=True, methods=["post"])
    def reopen(self, request, project_id, pk=None):
        """Mở lại audit đã đóng (vd. Không đạt) để QC2 chấm thêm."""
        audit = self.get_object()
        audit.status, audit.completed_at = Audit.Status.IN_PROGRESS, None
        audit.save(update_fields=["status", "completed_at"])
        ActivityLog.record(project=self.project, actor=request.user, action="audit.reopen", target=audit)
        return Response(
            AuditSerializer(self.get_queryset().get(pk=audit.pk), context=self.get_serializer_context()).data
        )

    @action(detail=True, methods=["post"], url_path="raise-rate")
    def raise_rate(self, request, project_id, pk=None):
        """Tăng % mẫu (+10, tối đa 100) và mở lại: lượt QC2 tạo sau đó kiểm nhiều frame hơn."""
        audit = self.get_object()
        before = audit.sampling_rate
        audit.sampling_rate = min(100, before + 10)
        audit.status, audit.completed_at = Audit.Status.IN_PROGRESS, None
        audit.save(update_fields=["sampling_rate", "status", "completed_at"])
        ActivityLog.record(
            project=self.project,
            actor=request.user,
            action="audit.raise_rate",
            target=audit,
            before={"rate": before},
            after={"rate": audit.sampling_rate},
        )
        return Response(
            AuditSerializer(self.get_queryset().get(pk=audit.pk), context=self.get_serializer_context()).data
        )

    def get_queryset(self):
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
        if not self.has_cap(Cap.MANAGE_AUDITS):
            queryset = queryset.filter(samples__auditor=self.request.user).distinct()
        p = self.request.query_params
        if p.get("status"):
            queryset = queryset.filter(status=p["status"])
        if p.get("batch") or p.get("task"):
            queryset = queryset.filter(batch_id=p.get("batch") or p.get("task"))
        if p.get("project"):
            queryset = queryset.filter(batch__dataset_id=p["project"])
        if p.get("team"):
            queryset = queryset.filter(batch__team_id=p["team"])
        if p.get("days"):
            queryset = queryset.filter(created_at__gte=timezone.now() - timedelta(days=int(p["days"])))
        return queryset.order_by("-created_at")


class AuditSampleViewSet(
    ProjectScopedViewMixin, mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet
):
    """Thực hiện QC2: Pass / Reject từng job được lấy mẫu."""

    serializer_class = AuditSampleSerializer
    required_capabilities = {"assign": Cap.MANAGE_AUDITS, "*": Cap.PERFORM_AUDIT}

    def list(self, request, *args, **kwargs):
        sync_if_stale(self.project, request.user)
        return super().list(request, *args, **kwargs)

    def retrieve(self, request, *args, **kwargs):
        sync_if_stale(self.project, request.user)
        return super().retrieve(request, *args, **kwargs)

    def get_queryset(self):
        queryset = (
            AuditSample.objects.filter(audit__project=self.project)
            .select_related(
                "audit", "job__annotator", "job__qc1_reviewer", "job__batch", "job__dataset", "auditor", "reviewed_by"
            )
            .prefetch_related(
                "errors__category",
                "errors__reported_by",
                Prefetch(
                    "job__cvat_issues",
                    queryset=CvatIssue.objects.filter(is_auto_qc=False).select_related("owner", "resolved_by"),
                    to_attr="qc_issues",
                ),
            )
        )
        p = self.request.query_params
        if not self.has_cap(Cap.MANAGE_AUDITS) or p.get("mine") == "1":
            queryset = queryset.filter(auditor=self.request.user)
        if p.get("audit"):
            queryset = queryset.filter(audit_id=p["audit"])
        if p.get("result"):
            queryset = queryset.filter(result=p["result"])
        if p.get("open") == "1":
            queryset = queryset.filter(audit__status=Audit.Status.IN_PROGRESS)
        return queryset

    def _check_can_review(self, sample):
        user = self.request.user
        if sample.audit.status != Audit.Status.IN_PROGRESS:
            raise ValidationError("Task đã bàn giao, đợt QC2 đã chốt.")
        if sample.result != AuditSample.Result.PENDING:
            raise ValidationError("Mẫu này đã có kết quả.")
        if sample.auditor_id and sample.auditor_id != user.pk and not self.has_cap(Cap.MANAGE_AUDITS):
            raise PermissionDenied("Mẫu này được giao cho auditor khác.")
        if user.pk in _four_eyes_conflicts(sample.job):
            raise PermissionDenied("Luật bốn mắt: bạn đã annotate hoặc QC1 job này.")
        if sample.job.status != JobStatus.PENDING_QC2:
            raise ValidationError("Job không còn ở trạng thái Chờ QC2.")

    def _finish(self, sample, result, comment):
        sample.result = result
        sample.reviewed_by = self.request.user
        sample.reviewed_at = timezone.now()
        sample.comment = comment
        if not sample.auditor_id:
            sample.auditor = self.request.user
        sample.save()

    def _reject_sample_to_anno(self, sample, comment: str, error_rows: list[dict]):
        """Từ chối toàn bộ Job ở bước QC2 và trả thẳng về cho Annotator sửa lại (REWORK -> đi lại QC1 -> QC2)."""
        job = sample.job
        with transaction.atomic():
            self._finish(sample, AuditSample.Result.REJECT, comment)
            ReviewError.objects.bulk_create(
                [
                    ReviewError(
                        job=job,
                        stage=ReviewStage.QC2,
                        rework_round=job.rework_round,
                        audit_sample=sample,
                        category=e["category"],
                        severity=e.get("severity") or e["category"].severity,
                        location=e.get("location", ""),
                        description=e.get("description", ""),
                        reported_by=self.request.user,
                    )
                    for e in error_rows
                ]
            )
            job.status = JobStatus.REWORK
            job.rework_round += 1
            if job.rework_round > self.project.max_rework_rounds:
                job.is_escalated = True
            job.status_changed_at = timezone.now()
            job.save(update_fields=["status", "rework_round", "is_escalated", "status_changed_at", "updated_at"])
            push_stage_quietly(job.pk, stage="annotation", state="rejected")
            schedule_assignee_push([job.pk])
            maybe_close(sample.audit)
            ActivityLog.record(
                project=self.project,
                actor=self.request.user,
                action="qc2.reject",
                target=job,
                job=job,
                before={"status": JobStatus.PENDING_QC2},
                after={
                    "status": job.status,
                    "rework_round": job.rework_round,
                    "to": "anno",
                    "comment": comment,
                    "errors": len(error_rows),
                    "escalated": job.is_escalated,
                },
            )

    @action(detail=True, methods=["post"], url_path="pass")
    def pass_(self, request, project_id, pk=None):
        sample = self.get_object()
        self._check_can_review(sample)
        serializer = PassSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        job = sample.job
        open_issues = (
            CvatIssue.objects.filter(job=job, is_auto_qc=False, resolved=False)
            .exclude(owner_id=job.annotator_id)
            .count()
            if job.annotator_id
            else CvatIssue.objects.filter(job=job, is_auto_qc=False, resolved=False).count()
        )
        if open_issues > 0:
            raise ValidationError(
                f"Job còn {open_issues} issue QC chưa nghiệm thu — nếu có lỗi phải trả cả job về cho Annotator sửa."
            )
        with transaction.atomic():
            self._finish(sample, AuditSample.Result.PASS, serializer.validated_data["comment"])
            job.status = JobStatus.APPROVED
            job.status_changed_at = timezone.now()
            job.save(update_fields=["status", "status_changed_at", "updated_at"])
            push_stage_quietly(job.pk, stage="acceptance", state="completed")
            maybe_close(sample.audit)
            ActivityLog.record(
                project=self.project,
                actor=request.user,
                action="qc2.pass",
                target=job,
                job=job,
                before={"status": JobStatus.PENDING_QC2},
                after={"status": JobStatus.APPROVED},
            )
        return Response(self.get_serializer(self.get_queryset().get(pk=sample.pk)).data)

    @action(detail=True, methods=["post"])
    def reject(self, request, project_id, pk=None):
        """Reject → ghi lỗi, coi như từ chối cả job và trả thẳng về cho Annotator sửa (REWORK)."""
        sample = self.get_object()
        self._check_can_review(sample)
        serializer = RejectSerializer(data=request.data, context=self.get_serializer_context())
        serializer.is_valid(raise_exception=True)
        self._reject_sample_to_anno(
            sample,
            comment=serializer.validated_data["comment"],
            error_rows=serializer.validated_data["errors"],
        )
        return Response(self.get_serializer(self.get_queryset().get(pk=sample.pk)).data)

    @action(detail=True, methods=["post"])
    def start(self, request, project_id, pk=None):
        """QC2 bấm "Mở CVAT": job mẫu (stage validation; job cũ: acceptance) new → in progress."""
        from jobs.transitions import start_job

        sample = self.get_object()
        job = sample.job
        if (
            sample.result == AuditSample.Result.PENDING
            and sample.auditor_id == request.user.id
            and job.status == JobStatus.PENDING_QC2
        ):
            with transaction.atomic():
                start_job(
                    job,
                    job.cvat_stage if job.cvat_stage in ("validation", "acceptance") else "validation",
                    request.user,
                    "QC2 mở CVAT → bắt đầu chấm (in progress)",
                )
        return Response({"cvat_state": job.cvat_state, "status": job.status})

    @action(detail=True, methods=["post"])
    def mark(self, request, project_id, pk=None):
        """QC2 đánh dấu frame mẫu: `ok` / `none` cập nhật tiến độ xem; `error` từ chối ngay cả job về Annotator."""
        sample = self.get_object()
        self._check_can_review(sample)
        serializer = FrameMarkSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        v = serializer.validated_data
        if v["frame"] not in sample.frames:
            raise ValidationError("Frame này không nằm trong mẫu.")
        marks = dict(sample.frame_marks or {})
        key = str(v["frame"])
        if v["state"] == "none":
            marks.pop(key, None)
            sample.frame_marks = marks
            sample.save(update_fields=["frame_marks"])
            return Response(self.get_serializer(self.get_queryset().get(pk=sample.pk)).data)

        category = None
        if v["state"] == "error":
            category = ErrorCategory.objects.filter(project=self.project, pk=v.get("category"), is_active=True).first()
            if category is None or category.applies_to == ErrorCategory.AppliesTo.QC1:
                raise ValidationError("Chọn danh mục lỗi hợp lệ của QC2.")

        marks[key] = {
            "state": v["state"],
            "category": category.pk if category else None,
            "category_name": category.name if category else None,
            "note": v["note"],
        }
        sample.frame_marks = marks
        sample.save(update_fields=["frame_marks"])

        if v["state"] == "error":
            assert category is not None
            self._reject_sample_to_anno(
                sample,
                comment=v["note"] or f"Phát hiện lỗi tại frame mẫu #{v['frame']}",
                error_rows=[
                    {
                        "category": category,
                        "severity": category.severity,
                        "location": f"#{v['frame']}",
                        "description": v["note"] or category.name,
                    }
                ],
            )
        return Response(self.get_serializer(self.get_queryset().get(pk=sample.pk)).data)

    @action(detail=True, methods=["post"])
    def assign(self, request, project_id, pk=None):
        """PM phân (lại) auditor cho một mẫu."""
        sample = self.get_object()
        if sample.result != AuditSample.Result.PENDING:
            raise ValidationError("Mẫu đã có kết quả.")
        auditor = User.objects.filter(pk=request.data.get("auditor")).first()
        if not auditor or Role.QC2 not in auditor.get_project_roles(self.project):
            raise ValidationError("Auditor phải có quyền QC2 trong dự án.")
        if auditor.id in _four_eyes_conflicts(sample.job):
            raise ValidationError("Luật bốn mắt: người này đã annotate hoặc QC1 job.")
        sample.auditor = auditor
        sample.save(update_fields=["auditor"])
        schedule_assignee_push([sample.job_id])
        ActivityLog.record(
            project=self.project,
            actor=request.user,
            action="qc2.assign_auditor",
            target=sample.job,
            job=sample.job,
            after={"auditor": auditor.username, "auditor_id": auditor.pk},
        )
        return Response(self.get_serializer(self.get_queryset().get(pk=sample.pk)).data)


SAMPLING_FIELDS = ("sampling_rate",)


class AuditStrategyView(ProjectScopedViewMixin, APIView):
    """GET /api/projects/{id}/audit-strategy/ — quy tắc QC2 đang áp dụng (chỉ PM).

    QC2 kiểm MỌI job qua QC1, mỗi job ngẫu nhiên sampling_rate % số frame (làm tròn lên, ít nhất 1).
    PM sửa tỉ lệ qua /settings/. Kèm lịch sử thay đổi và thống kê lượt QC2.
    """

    required_capabilities = {"*": Cap.MANAGE_AUDITS}

    def get(self, request, project_id):
        project = self.project
        history = []
        logs = ActivityLog.objects.filter(project=project, action="project.settings").select_related("actor")
        for log in logs.order_by("-created_at")[:50]:
            after = {k: v for k, v in (log.after or {}).items() if k in SAMPLING_FIELDS}
            if after:
                before = {k: (log.before or {}).get(k) for k in after}
                history.append(
                    {
                        "at": log.created_at,
                        "actor": UserBriefSerializer(log.actor).data if log.actor else None,
                        "before": before,
                        "after": after,
                    }
                )
        samples = AuditSample.objects.filter(audit__project=project)
        return Response(
            {
                "sampling_rate": project.sampling_rate,
                "can_edit": self.has_cap(Cap.MANAGE_SETTINGS),
                "history": history[:20],
                "stats": {
                    "pending": samples.filter(result=AuditSample.Result.PENDING).count(),
                    "passed": samples.filter(result=AuditSample.Result.PASS).count(),
                    "rejected": samples.filter(result=AuditSample.Result.REJECT).count(),
                },
            }
        )
