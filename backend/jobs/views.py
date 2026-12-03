from django.db import transaction
from django.db.models import Count, Prefetch, Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import mixins, serializers, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.pagination import StandardPagination
from accounts.permissions import Cap, ProjectScopedViewMixin
from cvat_integration.assignee import schedule_assignee_push
from cvat_integration.sync import sync_if_stale
from projects.models import ActivityLog, Batch, DataStatus, Delivery
from projects.queries import member_rows
from quality.models import Audit, AuditSample
from quality.qc2 import ensure_qc2_sample, qc2_candidates

from .models import OPEN_STATUSES, STAGE_STATUSES, CvatIssue, Job, JobStatus
from .serializers import (
    AssignQc2Serializer,
    AssignSerializer,
    BulkSerializer,
    DeadlineSerializer,
    JobDetailSerializer,
    JobSerializer,
)


def _iso(value):
    return value.isoformat() if value else None


def ensure_editable(job, allow_locked=False):
    """Quy tắc chung trước khi PM sửa job. Job bị khoá vì quá hạn vẫn giao lại được (allow_locked)."""
    if job.is_locked and not allow_locked:
        raise ValidationError(f"Job {job} đang bị khoá.")
    if job.batch.status != DataStatus.ACTIVE:
        raise ValidationError(f"Task của job {job} đã khoá hoặc đã bàn giao.")
    if job.dataset.status != DataStatus.ACTIVE:
        raise ValidationError(f"Project của job {job} đã khoá.")
    if job.status == JobStatus.DELIVERED:
        raise ValidationError(f"Job {job} đã bàn giao.")


def assign_job(job, data, actor, project):
    """Giao job. Job đang bị khoá (quá hạn) → giao lại thì gỡ người cũ và mở khoá."""
    ensure_editable(job, allow_locked=True)
    before, after = {}, {}
    for field in ("annotator", "qc1_reviewer"):
        if field in data:
            before[field] = getattr(job, f"{field}_id")
            setattr(job, field, data[field])
            after[field] = data[field].pk if data[field] else None
    if job.annotator_id and job.annotator_id == job.qc1_reviewer_id:
        raise ValidationError("Luật bốn mắt: người QC1 không được là annotator của chính job đó.")
    if "annotator" in after and after["annotator"] != before.get("annotator"):
        job.assigned_at = timezone.now() if job.annotator_id else None
    if job.is_locked:
        job.is_locked = False
        after["unlocked"] = True
    job.save()
    ActivityLog.record(
        project=project,
        actor=actor,
        action="job.assign",
        target=job,
        job=job,
        before=before,
        after=after,
        note=data.get("note", ""),
    )
    # Người nhận chưa liên kết CVAT vẫn giao được; assignee CVAT được đẩy khi họ liên kết xong.
    schedule_assignee_push([job.pk])


def set_job_deadline(job, deadline, note, actor, project):
    ensure_editable(job)
    before = job.deadline
    job.deadline = deadline
    job.save(update_fields=["deadline", "updated_at"])
    ActivityLog.record(
        project=project,
        actor=actor,
        action="job.deadline",
        target=job,
        job=job,
        before={"deadline": _iso(before)},
        after={"deadline": _iso(deadline)},
        note=note,
    )


class JobViewSet(ProjectScopedViewMixin, mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    """Danh sách & chi tiết Job cấp dự án (PM). Tạo Job: qua Batch → Nhập từ CVAT."""

    pagination_class = StandardPagination
    required_capabilities = {"list": Cap.VIEW_JOBS, "retrieve": Cap.VIEW_JOBS, "*": Cap.MANAGE_JOBS}

    def get_serializer_class(self):
        return JobDetailSerializer if self.action == "retrieve" else JobSerializer

    def list(self, request, *args, **kwargs):
        sync_if_stale(self.project, request.user)
        return super().list(request, *args, **kwargs)

    def retrieve(self, request, *args, **kwargs):
        sync_if_stale(self.project, request.user)
        return super().retrieve(request, *args, **kwargs)

    def get_queryset(self):
        queryset = (
            Job.objects.filter(project=self.project)
            .select_related("batch", "dataset", "annotator", "qc1_reviewer", "project")
            .prefetch_related(
                Prefetch(
                    "audit_samples",
                    queryset=AuditSample.objects.filter(audit__status=Audit.Status.IN_PROGRESS).select_related(
                        "auditor"
                    ),
                    to_attr="open_samples",
                ),
                # Cho cột "Nhân sự tham gia": người đã từng được giao (kể cả đã gỡ) và các lượt QC2 trước.
                Prefetch(
                    "events",
                    queryset=ActivityLog.objects.filter(
                        action__in=["job.assign", "job.assign_qc2", "qc2.assign_auditor"]
                    ).order_by("created_at", "id"),
                    to_attr="assign_events",
                ),
                Prefetch("audit_samples", queryset=AuditSample.objects.all(), to_attr="all_samples"),
            )
        )
        p = self.request.query_params
        if p.get("cvat_state"):
            queryset = queryset.filter(cvat_state__in=p["cvat_state"].split(","))
        if p.get("status"):
            queryset = queryset.filter(status__in=p["status"].split(","))
        if p.get("stage") in STAGE_STATUSES:
            queryset = queryset.filter(status__in=STAGE_STATUSES[p["stage"]])
        if p.get("pipeline"):  # một ô của Data Queue, vd. "anno_waiting"
            from .pipeline import filter_pipeline

            queryset = filter_pipeline(queryset, p["pipeline"])
        if p.get("batch"):
            queryset = queryset.filter(batch_id=p["batch"])
        if p.get("dataset"):
            queryset = queryset.filter(dataset_id=p["dataset"])
        if p.get("assignee"):
            queryset = queryset.filter(Q(annotator_id=p["assignee"]) | Q(qc1_reviewer_id=p["assignee"]))
        if p.get("escalated") == "1":
            queryset = queryset.filter(is_escalated=True)
        if p.get("locked") == "1":
            queryset = queryset.filter(is_locked=True)
        if p.get("unassigned") == "1":
            queryset = queryset.filter(annotator__isnull=True)
        if p.get("overdue") == "1":
            queryset = queryset.filter(deadline__lt=timezone.now(), status__in=OPEN_STATUSES)
        if p.get("search"):
            term = p["search"].strip()
            cond = Q(name__icontains=term)
            if term.isdigit():
                cond |= Q(cvat_job_id=int(term)) | Q(pk=int(term))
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
            "status_changed_at",
            "-status_changed_at",
        }:
            queryset = queryset.order_by(ordering, "id")
        else:
            queryset = queryset.order_by("cvat_job_id", "id")
        return queryset

    def _detail(self, job):
        return Response(
            JobDetailSerializer(self.get_queryset().get(pk=job.pk), context=self.get_serializer_context()).data
        )

    @action(detail=True, methods=["post"])
    def assign(self, request, project_id, pk=None):
        job = self.get_object()
        serializer = AssignSerializer(data=request.data, context=self.get_serializer_context())
        serializer.is_valid(raise_exception=True)
        assign_job(job, serializer.validated_data, request.user, self.project)
        return self._detail(job)

    @action(detail=True, methods=["post"])
    def deadline(self, request, project_id, pk=None):
        job = self.get_object()
        serializer = DeadlineSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        set_job_deadline(
            job, serializer.validated_data["deadline"], serializer.validated_data["note"], request.user, self.project
        )
        return self._detail(job)

    def _toggle_lock(self, request, locked):
        job = self.get_object()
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
            note=request.data.get("note", ""),
        )
        return self._detail(job)

    @action(detail=True, methods=["post"])
    def lock(self, request, project_id, pk=None):
        return self._toggle_lock(request, True)

    @action(detail=True, methods=["post"])
    def unlock(self, request, project_id, pk=None):
        return self._toggle_lock(request, False)

    @action(detail=True, methods=["post"], url_path="resolve-escalation")
    def resolve_escalation(self, request, project_id, pk=None):
        """PM xử lý job Escalated: giao cho annotator khác (tuỳ chọn) và gỡ cờ escalated.

        ĐỀ XUẤT: gỡ escalation thì đặt lại rework_round = 0 cho người mới, lịch sử lỗi vẫn giữ.
        """
        job = self.get_object()
        if not job.is_escalated:
            raise ValidationError("Job không ở trạng thái Escalated.")
        with transaction.atomic():
            if "annotator" in request.data:
                serializer = AssignSerializer(
                    data={"annotator": request.data["annotator"]}, context=self.get_serializer_context()
                )
                serializer.is_valid(raise_exception=True)
                assign_job(job, serializer.validated_data, request.user, self.project)
            before_round = job.rework_round
            job.is_escalated = False
            job.rework_round = 0
            job.save(update_fields=["is_escalated", "rework_round", "updated_at"])
            ActivityLog.record(
                project=self.project,
                actor=request.user,
                action="job.resolve_escalation",
                target=job,
                job=job,
                before={"rework_round": before_round},
                after={"rework_round": 0},
                note=request.data.get("note", ""),
            )
        return self._detail(job)

    @action(detail=False, methods=["post"], url_path="bulk-assign")
    def bulk_assign(self, request, project_id):
        ids = BulkSerializer(data=request.data)
        ids.is_valid(raise_exception=True)
        data = AssignSerializer(data=request.data, context=self.get_serializer_context())
        data.is_valid(raise_exception=True)
        jobs = list(self.get_queryset().filter(pk__in=ids.validated_data["ids"]))
        with transaction.atomic():  # một job lỗi → không job nào bị đổi
            for job in jobs:
                assign_job(job, data.validated_data, request.user, self.project)
        return Response({"updated": len(jobs)})

    @action(detail=True, methods=["post"], url_path="assign-qc2")
    def assign_qc2(self, request, project_id, pk=None):
        """ "Giao QC2": PM chọn người QC2 cho job đang Chờ QC2 → tạo lượt QC2 kiểm % frame của job."""
        job = self.get_object()
        if job.status != JobStatus.PENDING_QC2:
            raise ValidationError("Chỉ giao QC2 cho job đang Chờ QC2.")
        serializer = AssignQc2Serializer(data=request.data, context=self.get_serializer_context())
        serializer.is_valid(raise_exception=True)
        auditor = serializer.validated_data["auditor"]
        if auditor.pk in {job.annotator_id, job.qc1_reviewer_id}:
            raise ValidationError("Luật bốn mắt: QC2 không được là Anno / QC1 của chính job đó.")
        with transaction.atomic():
            sample = ensure_qc2_sample(job, auditor=auditor, actor=request.user)
            if sample is None:  # chỉ xảy ra khi job không ở Chờ QC2 (đã kiểm ở trên)
                raise ValidationError("Chỉ giao QC2 cho job đang Chờ QC2.")
            if sample.auditor_id != auditor.pk:
                sample.auditor = auditor
                sample.save(update_fields=["auditor"])
            ActivityLog.record(
                project=self.project,
                actor=request.user,
                action="job.assign_qc2",
                target=job,
                job=job,
                after={"auditor": auditor.pk, "frames": len(sample.frames)},
            )
            schedule_assignee_push([job.pk])
        return self._detail(job)

    @action(detail=False, url_path="qc2-queue")
    def qc2_queue(self, request, project_id):
        """Hàng "Chờ QC2": job QC1 đã đạt nhưng chưa được giao QC2."""
        sync_if_stale(self.project, request.user)
        assigned = AuditSample.objects.filter(result=AuditSample.Result.PENDING, auditor__isnull=False).values("job_id")
        jobs = (
            self.get_queryset()
            .filter(status=JobStatus.PENDING_QC2)
            .exclude(pk__in=assigned)
            .order_by("status_changed_at", "id")
        )
        if request.query_params.get("batch"):
            jobs = jobs.filter(batch_id=request.query_params["batch"])
        return Response(JobSerializer(jobs, many=True, context=self.get_serializer_context()).data)

    @action(detail=False, url_path="assignee-candidates")
    def assignee_candidates(self, request, project_id):
        """Người nhận được job theo vị trí (Anno / QC1 / QC2) + số job đang giữ + sản lượng hôm nay so với KPI."""
        rows = member_rows(self.project)
        qc2_ids = set(qc2_candidates(self.project).values_list("pk", flat=True))

        def pick(role, key):
            result = []
            for row in rows:
                if role not in row["roles"] and not (key == "qc2" and row["user"]["id"] in qc2_ids):
                    continue
                target = row["kpi"]["target"] if row["kpi"]["key"] == key else None
                result.append(
                    {
                        "user": row["user"],
                        "team": row["team"],
                        "status": row["status"],
                        "held": row["held"][key],
                        "held_total": row["held"]["total"],
                        "today": row["today"][key],
                        "cvat_linked": row["cvat_linked"],
                        "target": target
                        if target is not None
                        else {
                            "anno": self.project.kpi_annotation_target,
                            "qc1": self.project.kpi_qc1_target,
                            "qc2": self.project.kpi_qc2_target,
                        }[key],
                    }
                )
            return result

        return Response(
            {
                "anno": pick("annotator", "anno"),
                "qc1": pick("qc1", "qc1"),
                "qc2": pick("qc2", "qc2"),
                "targets": {
                    "anno": self.project.kpi_annotation_target,
                    "qc1": self.project.kpi_qc1_target,
                    "qc2": self.project.kpi_qc2_target,
                },
            }
        )

    @action(detail=False, methods=["post"])
    def deliver(self, request, project_id):
        """ "Deliver": job đã duyệt (acceptance · completed) → Đã bàn giao. Không hoàn tác.

        Khi mọi job của task đã bàn giao → task chuyển Đã bàn giao và chốt các đợt audit của task.
        """
        ids = BulkSerializer(data=request.data)
        ids.is_valid(raise_exception=True)
        jobs = list(self.get_queryset().filter(pk__in=ids.validated_data["ids"]))
        not_ready = [str(j) for j in jobs if j.status != JobStatus.APPROVED]
        if not_ready:
            raise ValidationError(f"Chỉ Deliver được job đã duyệt. Chưa sẵn sàng: {', '.join(not_ready[:5])}")
        if not jobs:
            raise ValidationError("Chọn ít nhất một job.")
        now = timezone.now()
        by_batch = {}
        with transaction.atomic():
            for job in jobs:
                job.status = JobStatus.DELIVERED
                job.status_changed_at = job.delivered_at = now
                job.save(update_fields=["status", "status_changed_at", "delivered_at", "updated_at"])
                ActivityLog.record(project=self.project, actor=request.user, action="job.deliver", target=job, job=job)
                by_batch.setdefault(job.batch_id, []).append(job.pk)
            for batch in Batch.objects.filter(pk__in=list(by_batch)):
                Delivery.objects.create(
                    project=self.project, batch=batch, delivered_by=request.user, note=f"{len(by_batch[batch.pk])} job"
                )
                if not batch.jobs.exclude(status=JobStatus.DELIVERED).exists():
                    batch.status = DataStatus.DELIVERED
                    batch.save(update_fields=["status"])
                    batch.audits.filter(status=Audit.Status.IN_PROGRESS).update(
                        status=Audit.Status.COMPLETED, completed_at=now
                    )
                    ActivityLog.record(project=self.project, actor=request.user, action="batch.deliver", target=batch)
        return Response({"delivered": len(jobs)})

    @action(detail=False, methods=["post"], url_path="bulk-deadline")
    def bulk_deadline(self, request, project_id):
        ids = BulkSerializer(data=request.data)
        ids.is_valid(raise_exception=True)
        data = DeadlineSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        jobs = list(self.get_queryset().filter(pk__in=ids.validated_data["ids"]))
        with transaction.atomic():
            for job in jobs:
                set_job_deadline(
                    job, data.validated_data["deadline"], data.validated_data["note"], request.user, self.project
                )
        return Response({"updated": len(jobs)})


class JobQueueView(ProjectScopedViewMixin, APIView):
    """GET /api/projects/{id}/job-queue/ — Data Queue.

    Quyết định (đề xuất): Data Queue là CÁCH XEM job theo stage, không phải bảng hàng đợi
    riêng trong DB. Đủ để PM theo dõi backlog mà không cần Queue Engine.
    """

    required_capabilities = {"*": Cap.VIEW_JOBS}

    def get(self, request, project_id):
        jobs = Job.objects.filter(project=self.project)
        batch = request.query_params.get("batch")
        if batch:
            jobs = jobs.filter(batch_id=batch)
        team = request.query_params.get("team")
        if team:  # job thuộc task đã giao cho team này
            jobs = jobs.filter(batch__team_id=team)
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
        from .pipeline import pipeline_counts

        done = jobs.filter(status__in=STAGE_STATUSES["done"]).count()
        return Response({"stages": result, "done": done, "total": jobs.count(), "pipeline": pipeline_counts(jobs)})


class _IssueResolveSerializer(serializers.Serializer):
    resolved = serializers.BooleanField(default=True)


class JobIssueResolveView(ProjectScopedViewMixin, APIView):
    """POST /api/projects/{id}/jobs/{job_id}/issues/{cvat_issue_id}/resolve/ — Nghiệm thu kết quả sửa lỗi của Anno.

    Quy tắc bất biến:
    - PM/QC1/QC2 không sửa hay đóng lỗi hộ Annotator; mọi lỗi phải trả về cho Annotator sửa rồi nộp lại.
    - Chỉ QC1 phụ trách (khi job đang ở bước QC1) hoặc QC2 phụ trách mẫu audit đang mở (khi job đang ở bước QC2)
      mới được nghiệm thu đạt / yêu cầu sửa lại. Chặn luật bốn mắt và chặn thao tác khi job đang ở bước Anno/Done.
    """

    required_capabilities = {"*": [Cap.REVIEW_QC1, Cap.PERFORM_AUDIT]}

    def post(self, request, project_id, job_id, cvat_issue_id):
        payload = _IssueResolveSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        next_resolved = bool(payload.validated_data["resolved"])

        with transaction.atomic():
            job = get_object_or_404(
                Job.objects.select_for_update(of=("self",)).select_related("batch", "dataset"),
                project=self.project,
                pk=job_id,
            )
            issue = get_object_or_404(
                CvatIssue.objects.select_for_update(of=("self",)).select_related("owner", "resolved_by"),
                job=job,
                cvat_issue_id=cvat_issue_id,
                is_auto_qc=False,
            )

            # Luật bốn mắt: không cho phép người annotate job tự nghiệm thu issue QC của chính mình.
            if request.user.id in (job.annotator_id, issue.annotator_id):
                raise PermissionDenied("Luật bốn mắt: không thể tự nghiệm thu issue trên job bạn trực tiếp gán nhãn.")

            is_assigned_qc1 = self.has_cap(Cap.REVIEW_QC1) and job.qc1_reviewer_id == request.user.id
            is_assigned_qc2 = (
                self.has_cap(Cap.PERFORM_AUDIT) and AuditSample.objects.filter(job=job, auditor=request.user).exists()
            )
            if not (is_assigned_qc1 or is_assigned_qc2):
                raise PermissionDenied(
                    "Chỉ QC1/QC2 trực tiếp phụ trách kiểm tra job mới được nghiệm thu issue (PM không đóng hộ)."
                )

            if job.status in STAGE_STATUSES["qc1"]:
                if not is_assigned_qc1:
                    raise PermissionDenied("Job đang ở bước QC1 — chỉ QC1 phụ trách mới được nghiệm thu issue.")
            elif job.status == JobStatus.PENDING_QC2:
                has_open_sample = (
                    self.has_cap(Cap.PERFORM_AUDIT)
                    and AuditSample.objects.filter(
                        job=job,
                        auditor=request.user,
                        result=AuditSample.Result.PENDING,
                        audit__status=Audit.Status.IN_PROGRESS,
                    ).exists()
                )
                if not has_open_sample:
                    raise PermissionDenied(
                        "Job đang ở bước QC2 — chỉ QC2 được giao mẫu audit đang mở mới được nghiệm thu issue."
                    )
            else:
                raise ValidationError(
                    "Chỉ được nghiệm thu issue khi job đang ở bước kiểm tra QC1/QC2 (sau khi Annotator đã sửa và nộp lại)."
                )

            if job.is_locked:
                raise ValidationError(f"Job {job} đang bị khoá.")

            old_resolved = issue.resolved
            now = timezone.now()
            issue.resolved = next_resolved
            issue.resolved_by = request.user
            issue.resolved_at = now
            issue.save(update_fields=["resolved", "resolved_by", "resolved_at"])

            ActivityLog.record(
                project=self.project,
                actor=request.user,
                action="issue.resolve" if next_resolved else "issue.reopen",
                target=job,
                job=job,
                before={"resolved": old_resolved, "cvat_issue_id": issue.cvat_issue_id},
                after={"resolved": next_resolved, "cvat_issue_id": issue.cvat_issue_id},
                note=f"Issue #{issue.cvat_issue_id} · frame {issue.frame}",
            )

        from .anno_views import serialize_job_issue

        return Response(serialize_job_issue(issue))
