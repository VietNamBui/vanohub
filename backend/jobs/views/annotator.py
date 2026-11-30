from datetime import timedelta
from typing import Any

from django.db import transaction
from django.db.models import Case, Exists, F, IntegerField, OuterRef, Prefetch, Q, When
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.datetime_utils import (
    PG_INT32_MAX,
    parse_int_param,
)
from accounts.models import Role, RoleAssignment, User
from accounts.pagination import OptionalPagination, StandardPagination
from accounts.permissions import Cap, ProjectScopedViewMixin, capabilities_for_roles
from accounts.validation import validated_dict
from cvat_integration.assignee import schedule_assignee_push
from projects.models import ActivityLog, DataStatus, Project, UserNotification
from quality.issues import resolve_annotator_request_atomic
from quality.models import JobIssue, ReviewError
from teams.models import TeamMember

from ..models import (
    ACTIVE_ANNOTATOR_STATUSES,
    AnnotatorRequest,
    Job,
    JobStatus,
)
from ..serializers import (
    AnnotatorRequestCreateSerializer,
    AnnotatorRequestResolveSerializer,
    AnnotatorRequestSerializer,
    AnnotatorStartSerializer,
    AnnotatorSubmitSerializer,
    JobDetailSerializer,
    JobSerializer,
    JobWithErrorsSerializer,
    check_can_submit_job_request,
)
from ..services import (
    SubmitBlockedByIssuesError,
    lock_job,
    order_by_db06_priority,
    start_annotation,
    submit_annotation,
)
from ._common import _base_job_queryset, _parse_pk

ANNOTATOR_TABS = {
    "active": [JobStatus.REWORK, JobStatus.ANNOTATING, JobStatus.PENDING_ANNOTATION],
    "todo": [JobStatus.PENDING_ANNOTATION, JobStatus.ANNOTATING],
    "rework": [JobStatus.REWORK],
    "submitted": [JobStatus.PENDING_QC1, JobStatus.QC1_REVIEWING, JobStatus.QC1_PASSED, JobStatus.PENDING_QC2],
    "done": [JobStatus.APPROVED, JobStatus.DELIVERED],
}


class AnnotatorJobViewSet(
    ProjectScopedViewMixin, mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet
):
    """Không gian làm việc của Annotator: chỉ thấy và thao tác trên job được giao cho mình."""

    pagination_class = StandardPagination
    lookup_value_regex = r"\d+"
    required_capabilities = {"*": Cap.ANNOTATE_JOBS}

    def get_serializer_class(self) -> Any:
        if self.action == "retrieve":
            return JobDetailSerializer
        if self.action == "list" and self.request.query_params.get("include_errors") == "1":
            return JobWithErrorsSerializer
        return JobSerializer

    def get_queryset(self) -> Any:
        queryset = _base_job_queryset(self.project).filter(annotator=self.request.user)
        p = self.request.query_params
        if self.action == "list" and p.get("include_errors") == "1":
            queryset = queryset.prefetch_related(
                Prefetch("review_errors", queryset=ReviewError.objects.select_related("category", "reported_by"))
            )
        tab = p.get("tab")
        if tab in ANNOTATOR_TABS:
            queryset = queryset.filter(status__in=ANNOTATOR_TABS[tab])
        if p.get("status"):
            queryset = queryset.filter(status__in=p["status"].split(","))
        if p.get("batch"):
            queryset = queryset.filter(batch_id=parse_int_param(p["batch"], "batch"))
        if p.get("escalated") == "1":
            queryset = queryset.filter(is_escalated=True)
        if p.get("overdue") == "1":
            queryset = queryset.filter(deadline__lt=timezone.now(), status__in=ACTIVE_ANNOTATOR_STATUSES)
        if p.get("due_soon") == "1":
            now = timezone.now()
            queryset = queryset.filter(
                deadline__gte=now,
                deadline__lte=now + timedelta(hours=24),
                status__in=ACTIVE_ANNOTATOR_STATUSES,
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
            queryset = order_by_db06_priority(queryset)
        return queryset

    def _detail(self, job):
        fresh = _base_job_queryset(self.project).get(pk=job.pk)
        return Response(JobDetailSerializer(fresh, context=self.get_serializer_context()).data)

    @action(detail=False, methods=["post"])
    def claim(self, request, project_id):
        """Nhận job mới từ hàng chờ chưa phân công (tôn trọng giới hạn số job đang giữ)."""
        user = request.user

        with transaction.atomic():
            # Khoá dòng User để tuần tự hoá các yêu cầu claim đồng thời của cùng một annotator,
            # sau đó mới đọc vai trò, WIP limit và team_ids bên trong cùng giao dịch.
            locked_user = User.objects.select_for_update().get(pk=user.pk)
            project = Project.objects.only("id", "annotator_wip_limit").get(pk=self.project.pk)
            if Role.ANNOTATOR not in locked_user.get_project_roles(project):
                raise PermissionDenied("Bạn không còn vai trò Annotator trong organization.")
            wip_limit = project.annotator_wip_limit
            team_ids = list(
                TeamMember.objects.filter(user=locked_user, team__project=project).values_list("team_id", flat=True)
            )
            active_count = Job.objects.filter(
                project=project, annotator=locked_user, status__in=ACTIVE_ANNOTATOR_STATUSES
            ).count()
            if active_count >= wip_limit:
                raise ValidationError(
                    f"Bạn đang giữ {active_count}/{wip_limit} job. Hoàn tất bớt job trước khi nhận thêm."
                )

            pool = (
                Job.objects.select_for_update(of=("self",), skip_locked=True)
                .select_related("batch", "dataset")
                .filter(
                    project=project,
                    annotator__isnull=True,
                    status=JobStatus.PENDING_ANNOTATION,
                    is_locked=False,
                    is_escalated=False,
                    batch__status=DataStatus.ACTIVE,
                    dataset__status=DataStatus.ACTIVE,
                )
                .exclude(qc1_reviewer=locked_user)
                .exclude(
                    events__action__in=["qc1.start", "qc1.pass", "qc1.reject"],
                    events__actor=locked_user,
                )
                .exclude(
                    events__action__in=["job.status", "job.assign"],
                    events__after__event__in=["qc1.start", "qc1.pass", "qc1.reject"],
                    events__actor=locked_user,
                )
                .exclude(
                    events__action__in=["job.assign", "job.import"],
                    events__before__qc1_reviewer=locked_user.pk,
                )
                .exclude(
                    events__action__in=["job.assign", "job.import"],
                    events__after__qc1_reviewer=locked_user.pk,
                )
                .exclude(audit_samples__auditor=locked_user)
                .exclude(audit_samples__reviewed_by=locked_user)
                .exclude(review_errors__reported_by=locked_user)
                .exclude(
                    issues__authority_status=JobIssue.AuthorityStatus.VALID,
                    issues__author_stage__in=[JobIssue.AuthorStage.QC1, JobIssue.AuthorStage.QC2],
                    issues__author=locked_user,
                )
                .exclude(
                    Exists(
                        ActivityLog.objects.filter(
                            job=OuterRef("pk"),
                            action__in=("issue.resolve", "issue.reopen"),
                            actor=locked_user,
                        )
                    )
                )
            )
            if team_ids:
                # Chặn chặt theo team: chỉ nhận job thuộc task của team mình hoặc task chung (chưa gán team).
                pool = (
                    pool.filter(Q(batch__team_id__in=team_ids) | Q(batch__team__isnull=True))
                    .annotate(
                        _team_pref=Case(
                            When(batch__team_id__in=team_ids, then=0),
                            default=1,
                            output_field=IntegerField(),
                        )
                    )
                    .order_by("_team_pref", F("deadline").asc(nulls_last=True), "id")
                )
            else:
                pool = pool.filter(batch__team__isnull=True).order_by(F("deadline").asc(nulls_last=True), "id")

            job = pool.first()
            if job is None:
                raise ValidationError("Hiện không còn job mới sẵn sàng để nhận trong organization.")

            job.annotator = locked_user
            job.save(update_fields=["annotator", "updated_at"])
            ActivityLog.record(
                project=self.project,
                actor=locked_user,
                action="job.assign",
                target=job,
                job=job,
                before={"annotator": None},
                after={"annotator": locked_user.pk, "event": "annotator.claim"},
                note="Tự nhận job từ hàng chờ",
            )
            schedule_assignee_push([job.pk])
        return self._detail(job)

    @action(detail=True, methods=["post"])
    def start(self, request, project_id, pk=None):
        """Bắt đầu gán nhãn hoặc bắt đầu sửa Rework (PENDING_ANNOTATION / REWORK -> ANNOTATING)."""
        job = self.get_object()
        data = validated_dict(AnnotatorStartSerializer(data=request.data))
        updated = start_annotation(
            job.pk,
            project=self.project,
            actor=request.user,
            note=data["note"],
        )
        return self._detail(updated)

    @action(detail=True, methods=["post"])
    def submit(self, request, project_id, pk=None):
        """Nộp bài sang hàng chờ QC1 (ANNOTATING -> PENDING_QC1)."""
        job = self.get_object()
        data = validated_dict(AnnotatorSubmitSerializer(data=request.data))
        try:
            updated = submit_annotation(
                job.pk,
                project=self.project,
                actor=request.user,
                note=data["note"],
                object_count=data.get("object_count"),
            )
        except SubmitBlockedByIssuesError as exc:
            return Response(
                {"detail": exc.message_text, "blocking_issue_ids": exc.blocking_issue_ids},
                status=status.HTTP_400_BAD_REQUEST,
            )
        fresh = _base_job_queryset(self.project).get(pk=updated.pk)
        payload = dict(JobDetailSerializer(fresh, context=self.get_serializer_context()).data)
        payload["issue_sync_warning"] = bool(getattr(updated, "_issue_sync_warning", False))
        payload["object_count_sync_warning"] = bool(getattr(updated, "_object_count_sync_warning", False))
        return Response(payload)


def _project_pms(project) -> list[User]:
    """Danh sách PM của organization, sắp theo user_id để chọn handler nhất quán."""
    assignments = (
        RoleAssignment.objects.filter(project=project, role=Role.PROJECT_MANAGER)
        .select_related("user")
        .order_by("user_id")
    )
    seen: set[int] = set()
    pms: list[User] = []
    for a in assignments:
        if a.user_id not in seen:
            seen.add(a.user_id)
            pms.append(a.user)
    return pms


class AnnotatorRequestViewSet(
    ProjectScopedViewMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.CreateModelMixin,
    viewsets.GenericViewSet,
):
    """Yêu cầu của Annotator: phản hồi lỗi QC & báo dữ liệu bị chặn."""

    serializer_class = AnnotatorRequestSerializer
    pagination_class = OptionalPagination
    lookup_value_regex = r"\d+"
    required_capabilities = {
        "list": [Cap.ANNOTATE_JOBS, Cap.PERFORM_QC1, Cap.PERFORM_AUDIT, Cap.MANAGE_JOBS],
        "retrieve": [Cap.ANNOTATE_JOBS, Cap.PERFORM_QC1, Cap.PERFORM_AUDIT, Cap.MANAGE_JOBS],
        "create": [Cap.ANNOTATE_JOBS, Cap.PERFORM_QC1, Cap.PERFORM_AUDIT],
        "resolve": Cap.MANAGE_JOBS,
        "*": [Cap.ANNOTATE_JOBS, Cap.PERFORM_QC1, Cap.PERFORM_AUDIT, Cap.MANAGE_JOBS],
    }

    def _base_queryset(self):
        return AnnotatorRequest.objects.filter(project=self.project).select_related(
            "job__batch", "review_error__category", "job_issue", "created_by", "handler"
        )

    def get_queryset(self) -> Any:
        qs = self._base_queryset()
        if not self.has_cap(Cap.MANAGE_JOBS):
            qs = qs.filter(created_by=self.request.user)

        p = self.request.query_params
        if p.get("request_type"):
            qs = qs.filter(request_type=p["request_type"])
        if p.get("status"):
            qs = qs.filter(status__in=p["status"].split(","))
        if p.get("job"):
            qs = qs.filter(job_id=parse_int_param(p["job"], "job"))
        return qs

    def create(self, request, project_id):
        data = validated_dict(AnnotatorRequestCreateSerializer(data=request.data, context=self.get_serializer_context()))
        job_id = data["job_obj"].pk
        review_error_obj = data["review_error_obj"]
        review_error_id = review_error_obj.pk if review_error_obj is not None else None
        job_issue_obj = data.get("job_issue_obj")
        job_issue_id = job_issue_obj.pk if job_issue_obj is not None else None
        req_type = data["request_type"]

        pms = _project_pms(self.project)
        handler = pms[0] if pms else None
        handler_role = "PM"
        initial_status = AnnotatorRequest.Status.PENDING_PM
        default_progress = (
            "PM đang đối chiếu lỗi được phản hồi."
            if req_type == AnnotatorRequest.RequestType.ERROR_DISPUTE
            else "PM đang kiểm tra dữ liệu bị chặn và phương án thay thế."
        )

        with transaction.atomic():
            job = lock_job(self.project, job_id)
            caps = (
                set(capabilities_for_roles([Role.PROJECT_MANAGER]))
                if getattr(request.user, "is_superuser", False)
                else set(capabilities_for_roles(request.user.get_project_roles(self.project)))
            )
            check_can_submit_job_request(self.project, job, request.user, req_type=req_type, caps=caps)
            if job.status in (JobStatus.APPROVED, JobStatus.DELIVERED):
                raise ValidationError({"job": "Không thể gửi yêu cầu trên job đã duyệt hoặc đã bàn giao."})

            # Thứ tự khoá chuẩn: Job -> JobIssue -> ReviewError -> AnnotatorRequest
            job_issue = None
            if job_issue_id is not None:
                if req_type != AnnotatorRequest.RequestType.ERROR_DISPUTE:
                    raise ValidationError({"job_issue": "Chỉ gắn job_issue với yêu cầu phản hồi lỗi (error_dispute)."})
                if job.is_locked or job.batch.status != DataStatus.ACTIVE or job.dataset.status != DataStatus.ACTIVE:
                    raise ValidationError({"job": "Job, Task hoặc Project đang bị khoá."})
                job_issue = (
                    JobIssue.objects.select_for_update(of=("self",))
                    .filter(pk=job_issue_id, project=self.project, job=job)
                    .first()
                )
                if job_issue is None:
                    raise ValidationError({"job_issue": "Issue không thuộc job này."})
                if (
                    job_issue.authority_status != JobIssue.AuthorityStatus.VALID
                    or job_issue.status
                    not in (JobIssue.Status.OPEN, JobIssue.Status.REOPENED, JobIssue.Status.ADDRESSED)
                ):
                    raise ValidationError(
                        {"job_issue": "Issue này không hợp lệ hoặc không ở trạng thái có thể phản hồi."}
                    )

            review_error = None
            if review_error_id is not None:
                review_error = (
                    ReviewError.objects.select_for_update(of=("self",))
                    .select_related("category")
                    .filter(pk=review_error_id, job=job)
                    .first()
                )
                if review_error is None:
                    raise ValidationError({"review_error": "Lỗi không thuộc job này."})
                if review_error.is_voided:
                    raise ValidationError({"review_error": "Lỗi này đã được gỡ bỏ, không thể phản hồi lại."})
                if job_issue is not None and review_error.job_issue_id and review_error.job_issue_id != job_issue.pk:
                    raise ValidationError({"job_issue": "JobIssue không khớp với ReviewError đã chọn."})

            if req_type == AnnotatorRequest.RequestType.ERROR_DISPUTE:
                dup_qs = AnnotatorRequest.objects.filter(
                    project=self.project,
                    job=job,
                    request_type=req_type,
                    status=AnnotatorRequest.Status.PENDING_PM,
                )
                if review_error is not None and job_issue is not None:
                    dup_qs = dup_qs.filter(Q(review_error=review_error) | Q(job_issue=job_issue))
                elif review_error is not None:
                    dup_qs = dup_qs.filter(review_error=review_error)
                elif job_issue is not None:
                    dup_qs = dup_qs.filter(job_issue=job_issue)
                else:
                    dup_qs = dup_qs.filter(review_error__isnull=True, job_issue__isnull=True)
                if dup_qs.exists():
                    raise ValidationError("Đã có yêu cầu phản hồi lỗi đang chờ PM xử lý cho mục này.")
            elif (
                req_type == AnnotatorRequest.RequestType.DATA_ISSUE
                and AnnotatorRequest.objects.filter(
                    project=self.project,
                    job=job,
                    request_type=req_type,
                    status=AnnotatorRequest.Status.PENDING_PM,
                ).exists()
            ):
                raise ValidationError("Đã có báo cáo dữ liệu bị chặn đang chờ PM xử lý cho job này.")

            clean_reason = data["reason"].strip()
            if job_issue is not None and req_type == AnnotatorRequest.RequestType.ERROR_DISPUTE:
                job_issue.is_disputed = True
                job_issue.dispute_reason = clean_reason
                if job_issue.status in (JobIssue.Status.OPEN, JobIssue.Status.REOPENED, JobIssue.Status.ADDRESSED):
                    job_issue.status = JobIssue.Status.UNCLEAR
                job_issue.save(update_fields=["is_disputed", "dispute_reason", "status", "updated_at"])

            req = AnnotatorRequest.objects.create(
                project=self.project,
                job=job,
                review_error=review_error,
                job_issue=job_issue,
                request_type=req_type,
                status=initial_status,
                title=data["title"],
                reason=clean_reason,
                progress_note=default_progress,
                created_by=request.user,
                handler=handler,
                handler_role=handler_role,
            )
            after_payload: dict[str, Any] = {"request_id": req.id, "type": req_type, "status": initial_status}
            if job_issue is not None:
                after_payload["job_issue_id"] = job_issue.pk
            ActivityLog.record(
                project=self.project,
                actor=request.user,
                action=(
                    "annotator.dispute"
                    if req_type == AnnotatorRequest.RequestType.ERROR_DISPUTE
                    else "annotator.data_issue"
                ),
                target=job,
                job=job,
                after=after_payload,
                note=req.title,
            )
            reporter_name = request.user.get_full_name() or request.user.username
            if req_type == AnnotatorRequest.RequestType.ERROR_DISPUTE:
                detail_parts = [f"{reporter_name} phản hồi lỗi trên {job.batch.name}."]
                if review_error is not None:
                    loc = f" ({review_error.location})" if review_error.location else ""
                    detail_parts.append(f"Lỗi: {review_error.category.name}{loc}.")
                elif job_issue is not None:
                    detail_parts.append(f"Issue #{job_issue.cvat_issue_id} ({job_issue.defect_code or 'CVAT'}).")
                detail_parts.append(f"Lý do: {clean_reason}")
                pm_body = " ".join(detail_parts)
            else:
                pm_body = f"{reporter_name} báo dữ liệu lỗi/bị chặn trên {job.batch.name}: {clean_reason}"

            if request.user.notify_request_updates:
                handler_name = handler.get_full_name() or handler.username if handler else handler_role
                UserNotification.objects.create(
                    recipient=request.user,
                    project=self.project,
                    batch=job.batch,
                    job=job,
                    category=UserNotification.Category.DISPUTE,
                    title=f"{handler_role} đã nhận {req.get_request_type_display().lower()}",
                    body=f"{handler_name} đang xem yêu cầu '{req.title}' trên {job.name}.",
                    action_url=f"/projects/{self.project.id}/annotator/requests",
                    is_pinned_pending=True,
                )
            for pm in pms:
                if pm.id != request.user.id and pm.notify_request_updates:
                    UserNotification.objects.create(
                        recipient=pm,
                        project=self.project,
                        batch=job.batch,
                        job=job,
                        category=UserNotification.Category.DISPUTE,
                        title=f"{req.get_request_type_display()} · {job.name}",
                        body=pm_body,
                        action_url=f"/projects/{self.project.id}/annotator/requests",
                        is_pinned_pending=True,
                    )

        fresh = self._base_queryset().get(pk=req.pk)
        return Response(AnnotatorRequestSerializer(fresh).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"])
    def resolve(self, request, project_id, pk=None):
        """PM kết luận yêu cầu (RESOLVED hoặc REJECTED); nếu chấp nhận error_dispute thì gỡ lỗi / phán quyết issue."""
        data = validated_dict(AnnotatorRequestResolveSerializer(data=request.data))
        req_pk = _parse_pk(pk, "Không tìm thấy yêu cầu trong organization.")
        req = resolve_annotator_request_atomic(
            self.project,
            req_pk,
            actor=request.user,
            new_status=data["status"],
            progress_note=data["progress_note"],
            resolution_note=data["resolution_note"],
        )
        fresh = self._base_queryset().get(pk=req.pk)
        return Response(AnnotatorRequestSerializer(fresh).data)


@extend_schema(responses={200: OpenApiTypes.OBJECT})
class AnnotatorQuickSearchView(ProjectScopedViewMixin, APIView):
    """GET /api/projects/{id}/annotator/search/?q=... — Tìm kiếm nhanh (⌘K) trong phạm vi job của Annotator."""

    required_capabilities = {"*": Cap.ANNOTATE_JOBS}

    def get(self, request, project_id):
        q = (request.query_params.get("q") or "").strip()
        qs = order_by_db06_priority(
            Job.objects.filter(project=self.project, annotator=request.user).select_related("batch")
        )
        if q:
            cond = Q(name__icontains=q) | Q(batch__name__icontains=q)
            if q.isdigit():
                num = int(q)
                if num <= PG_INT32_MAX:
                    cond |= Q(cvat_job_id=num) | Q(pk=num)
            qs = qs.filter(cond)
        jobs = list(qs[:8])
        return Response({
            "jobs": [
                {
                    "id": j.id,
                    "name": j.name,
                    "batch_name": j.batch.name,
                    "status": j.status,
                    "status_label": j.get_status_display(),
                    "rework_round": j.rework_round,
                    "progress_percent": j.progress_percent,
                }
                for j in jobs
            ]
        })
