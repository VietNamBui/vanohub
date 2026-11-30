import inspect
from typing import Any, cast

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Count, F, Prefetch, Q
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework import mixins, status, viewsets
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.datetime_utils import format_rfc3339_utc, parse_int_param
from accounts.models import Role, RoleAssignment, User
from accounts.permissions import CAPABILITY_ROLES, Cap, ProjectScopedViewMixin
from accounts.serializers import UserBriefSerializer
from accounts.validation import validated_dict
from cvat_integration.assignee import drain_cvat_outbox_quietly
from cvat_integration.client import CvatError, sanitize_cvat_gateway_error
from cvat_integration.models import CvatAssigneeOutbox
from cvat_integration.sync import sync_organization
from jobs.models import OPEN_STATUSES, JobStatus

from ..models import (
    ActivityLog,
    Project,
)
from ..serializers import (
    CvatOutboxRetrySerializer,
    ProjectDetailSerializer,
    ProjectListSerializer,
    ProjectSettingsSerializer,
    ProjectWriteSerializer,
    SyncCvatSerializer,
)
from .members import _role_removal_blocker


class ProjectViewSet(
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.CreateModelMixin,
    mixins.UpdateModelMixin,
    viewsets.GenericViewSet,
):
    """/api/projects/ — Người dùng xem organization của mình; PM tạo/sửa organization & gán PM."""

    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    def _base_queryset(self):
        user = self.request.user
        now = timezone.now()
        done = [JobStatus.APPROVED, JobStatus.DELIVERED]
        queryset = Project.objects.annotate(
            job_count=Count("jobs", distinct=True),
            done_count=Count("jobs", filter=Q(jobs__status__in=done), distinct=True),
            overdue_count=Count(
                "jobs", filter=Q(jobs__deadline__lt=now, jobs__status__in=OPEN_STATUSES), distinct=True
            ),
            escalated_count=Count("jobs", filter=Q(jobs__is_escalated=True), distinct=True),
        ).prefetch_related(
            Prefetch("role_assignments", queryset=RoleAssignment.objects.filter(user=user), to_attr="my_assignments"),
            Prefetch(
                "role_assignments",
                queryset=RoleAssignment.objects.filter(role=Role.PROJECT_MANAGER).select_related("user"),
                to_attr="pm_assignments",
            ),
        )
        if self.action in {"retrieve", "create", "update", "partial_update"}:
            queryset = queryset.prefetch_related("role_assignments")
        return queryset

    def get_queryset(self) -> Any:
        queryset = self._base_queryset()
        if getattr(self.request.user, "is_superuser", False):
            return queryset
        return queryset.filter(role_assignments__user=self.request.user).distinct()

    def get_object(self) -> Any:
        lookup_url_kwarg = self.lookup_url_kwarg or self.lookup_field
        try:
            parse_int_param(self.kwargs.get(lookup_url_kwarg), "pk")
        except ValidationError as exc:
            raise NotFound("Không tìm thấy organization.") from exc
        return super().get_object()

    def get_serializer_class(self) -> Any:
        if self.action in {"create", "update", "partial_update"}:
            return ProjectWriteSerializer
        return ProjectDetailSerializer if self.action == "retrieve" else ProjectListSerializer

    def _require_any_pm(self):
        user = cast(Any, self.request.user)
        if not user.is_pm():
            raise PermissionDenied("Chỉ Project Manager mới được tạo organization.")

    def _require_project_pm(self, project):
        user = cast(Any, self.request.user)
        if not user.is_superuser and not RoleAssignment.objects.filter(
            project=project, user=user, role=Role.PROJECT_MANAGER
        ).exists():
            raise PermissionDenied(
                "Chỉ Project Manager của organization mới được chỉnh sửa thông tin organization và gán PM."
            )

    def _sync_pms(self, project, pm_ids, actor):
        target_ids = sorted(set(pm_ids))
        if not target_ids:
            raise ValidationError({"pm_ids": "Mỗi organization phải có ít nhất một Project Manager."})

        pre_existing_ids = set(
            RoleAssignment.objects.filter(project=project, role=Role.PROJECT_MANAGER).values_list("user_id", flat=True)
        )
        lock_user_ids = sorted(set(target_ids) | pre_existing_ids)
        locked_users = {
            u.pk: u
            for u in User.objects.select_for_update(of=("self",)).filter(pk__in=lock_user_ids).order_by("id")
        }

        if getattr(actor, "is_superuser", False):
            allowed_targets = {uid for uid in target_ids if (u := locked_users.get(uid)) and u.is_active}
        else:
            member_ids = set(
                RoleAssignment.objects.filter(project=project, user_id__in=target_ids).values_list("user_id", flat=True)
            )
            allowed_targets = {
                uid
                for uid in target_ids
                if (u := locked_users.get(uid))
                and u.is_active
                and (
                    (
                        not u.is_staff
                        and not u.is_superuser
                        and (uid in member_ids or (not pre_existing_ids and uid == actor.pk))
                    )
                    or uid in pre_existing_ids
                )
            }
        if len(allowed_targets) != len(target_ids):
            raise ValidationError(
                {"pm_ids": "Danh sách PM chứa tài khoản không hợp lệ hoặc chưa thuộc organization này."}
            )

        current_ids = set(
            RoleAssignment.objects.select_for_update(of=("self",))
            .filter(project=project, role=Role.PROJECT_MANAGER)
            .order_by("id")
            .values_list("user_id", flat=True)
        )
        to_remove = sorted(current_ids - set(target_ids))
        to_add = [uid for uid in target_ids if uid not in current_ids]
        if to_remove:
            if not getattr(actor, "is_superuser", False):
                for uid in to_remove:
                    user_obj = locked_users.get(uid)
                    if user_obj is None:
                        user_obj = User.objects.filter(pk=uid).only("is_staff", "is_superuser").first()
                    if user_obj is not None and (user_obj.is_staff or user_obj.is_superuser):
                        raise ValidationError(
                            {"pm_ids": "Không thể gỡ Project Manager là tài khoản quản trị hệ thống."}
                        )
            direct_qc2_ids = set(
                RoleAssignment.objects.filter(
                    project=project,
                    role=Role.QC2,
                    user_id__in=to_remove,
                ).values_list("user_id", flat=True)
            )
            for uid in to_remove:
                if uid in direct_qc2_ids:
                    continue
                user_obj = locked_users.get(uid)
                if user_obj is not None:
                    blocker = _role_removal_blocker(project, user_obj, Role.QC2)
                    if blocker:
                        raise ValidationError({"pm_ids": f"{user_obj.username}: {blocker}"})
            RoleAssignment.objects.filter(
                project=project, role=Role.PROJECT_MANAGER, user_id__in=to_remove
            ).delete()
            User.objects.filter(pk__in=to_remove).update(token_version=F("token_version") + 1)
        for uid in to_add:
            RoleAssignment.objects.get_or_create(
                project=project,
                user_id=uid,
                role=Role.PROJECT_MANAGER,
                defaults={"granted_by": actor, "is_cvat_managed": False},
            )

    def create(self, request, *args, **kwargs):
        self._require_any_pm()
        serializer = ProjectWriteSerializer(data=request.data, context={"request": request})
        validated = validated_dict(serializer)
        pm_ids = validated.pop("pm_ids", None)
        if pm_ids is None:
            pm_ids = [cast(Any, request.user).pk]
        try:
            with transaction.atomic():
                project = cast(Project, serializer.save(created_by=request.user))
                self._sync_pms(project, pm_ids, request.user)
                ActivityLog.record(
                    project=project,
                    actor=request.user,
                    action="project.create",
                    target=project,
                    after={
                        "name": project.name,
                        "deadline": format_rfc3339_utc(project.deadline),
                        "pm_ids": pm_ids,
                    },
                )
        except IntegrityError as exc:
            raise ValidationError("Không thể tạo organization do xung đột dữ liệu.") from exc
        fresh = self._base_queryset().get(pk=project.pk)
        return Response(
            ProjectDetailSerializer(fresh, context=self.get_serializer_context()).data,
            status=status.HTTP_201_CREATED,
        )

    def update(self, request, *args, **kwargs):
        partial = kwargs.pop("partial", False)
        target = self.get_object()
        self._require_project_pm(target)
        serializer = ProjectWriteSerializer(target, data=request.data, partial=partial, context={"request": request})
        pm_ids = validated_dict(serializer).pop("pm_ids", None)
        try:
            with transaction.atomic():
                project = Project.objects.select_for_update().filter(pk=target.pk).first()
                if project is None:
                    raise NotFound("Không tìm thấy organization.")
                self._require_project_pm(project)
                before_pms = (
                    sorted(
                        RoleAssignment.objects.filter(project=project, role=Role.PROJECT_MANAGER).values_list(
                            "user_id", flat=True
                        )
                    )
                    if pm_ids is not None
                    else None
                )
                before_snapshot = {
                    "name": project.name,
                    "description": project.description,
                    "deadline": format_rfc3339_utc(project.deadline),
                    "max_rework_rounds": project.max_rework_rounds,
                    "escalation_policy": project.escalation_policy,
                    "annotator_wip_limit": project.annotator_wip_limit,
                    **({"pm_ids": before_pms} if before_pms is not None else {}),
                }
                serializer.instance = project
                project = cast(Project, serializer.save())
                if pm_ids is not None:
                    self._sync_pms(project, pm_ids, request.user)
                after_snapshot = {
                    "name": project.name,
                    "description": project.description,
                    "deadline": format_rfc3339_utc(project.deadline),
                    "max_rework_rounds": project.max_rework_rounds,
                    "escalation_policy": project.escalation_policy,
                    "annotator_wip_limit": project.annotator_wip_limit,
                    **({"pm_ids": sorted(set(pm_ids))} if pm_ids is not None else {}),
                }
                ActivityLog.record(
                    project=project,
                    actor=request.user,
                    action="project.update",
                    target=project,
                    before=before_snapshot,
                    after=after_snapshot,
                )
        except IntegrityError as exc:
            raise ValidationError("Không thể cập nhật organization do xung đột dữ liệu.") from exc
        fresh = self._base_queryset().get(pk=project.pk)
        return Response(ProjectDetailSerializer(fresh, context=self.get_serializer_context()).data)

    def partial_update(self, request, *args, **kwargs):
        kwargs["partial"] = True
        return self.update(request, *args, **kwargs)


@extend_schema(request=ProjectSettingsSerializer, responses={200: ProjectSettingsSerializer})
class ProjectSettingsView(ProjectScopedViewMixin, APIView):
    """GET/PATCH /api/projects/{id}/settings/ — cấu hình Rework, Sampling, ngưỡng KPI."""

    required_capabilities = {"get": Cap.VIEW_PROJECT, "patch": Cap.MANAGE_SETTINGS, "*": Cap.VIEW_PROJECT}

    def get(self, request, project_id):
        return Response(ProjectSettingsSerializer(self.project).data)

    def patch(self, request, project_id):
        pre_serializer = ProjectSettingsSerializer(self.project, data=request.data, partial=True)
        pre_data = validated_dict(pre_serializer)
        new_name = pre_data.get("name")
        if new_name and new_name != self.project.name and self.project.cvat_org_id:
            from django.conf import settings as django_settings

            from cvat_integration.client import CvatClient, sanitize_cvat_gateway_error

            if getattr(django_settings, "CVAT_URL", ""):
                try:
                    with CvatClient(timeout=10) as client:
                        client.update_organization(self.project.cvat_org_id, name=new_name)
                except CvatError as exc:
                    return Response(
                        {"detail": f"Không đổi được tên trên CVAT: {sanitize_cvat_gateway_error(exc)}"},
                        status=status.HTTP_502_BAD_GATEWAY,
                    )

        with transaction.atomic():
            project = Project.objects.select_for_update().get(pk=self.project.pk)
            before = dict(ProjectSettingsSerializer(project).data)
            serializer = ProjectSettingsSerializer(project, data=request.data, partial=True)
            validated_dict(serializer)
            serializer.save()
            after = dict(serializer.data)
            changed = {k: v for k, v in after.items() if before.get(k) != v}
            if changed:
                ActivityLog.record(
                    project=project,
                    actor=request.user,
                    action="project.settings",
                    target=project,
                    before={k: before[k] for k in changed},
                    after=changed,
                )
        self._project = project
        return Response(after)


@extend_schema(responses={200: OpenApiTypes.OBJECT})
class PermissionMatrixView(ProjectScopedViewMixin, APIView):
    """GET /api/projects/{id}/permission-matrix/ — ma trận quyền đang áp dụng (chỉ đọc)."""

    required_capabilities = {"*": Cap.VIEW_PROJECT}

    def get(self, request, project_id):
        self.get_project()
        return Response({
            "capabilities": {cap: sorted(roles) for cap, roles in CAPABILITY_ROLES.items()},
            "implied_roles": {Role.PROJECT_MANAGER: [Role.QC2]},
        })


@extend_schema(request=SyncCvatSerializer, responses={200: OpenApiTypes.OBJECT})
class ProjectCvatSyncView(ProjectScopedViewMixin, APIView):
    """POST /api/projects/{id}/cvat-sync/ {"count_objects": bool} — kéo project / task / job của organization từ CVAT."""

    required_capabilities = {"*": Cap.MANAGE_DATA}

    def post(self, request, project_id):
        count_objects = validated_dict(SyncCvatSerializer(data=request.data))["count_objects"]
        sync_kwargs: dict[str, Any] = {"actor": request.user, "count_objects": count_objects}
        params = inspect.signature(sync_organization).parameters
        if "timeout_seconds" in params or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
        ):
            sync_kwargs["timeout_seconds"] = 90.0
        try:
            result = sync_organization(self.project, **sync_kwargs)
        except CvatError as exc:
            return Response({"detail": sanitize_cvat_gateway_error(exc)}, status=status.HTTP_502_BAD_GATEWAY)
        return Response(result)


@extend_schema(responses={200: OpenApiTypes.OBJECT})
class ProjectCvatOutboxView(ProjectScopedViewMixin, APIView):
    """GET /api/projects/{id}/cvat-outbox/ — tình trạng hàng đợi đẩy assignee CVAT (pending/dead)."""

    required_capabilities = {"*": Cap.MANAGE_DATA}

    def get(self, request, project_id):
        base_qs = CvatAssigneeOutbox.objects.filter(project=self.project)
        raw_counts = dict(base_qs.values_list("status").annotate(n=Count("id")))
        counts = {
            CvatAssigneeOutbox.Status.PENDING.value: raw_counts.get(CvatAssigneeOutbox.Status.PENDING.value, 0),
            CvatAssigneeOutbox.Status.PROCESSING.value: raw_counts.get(CvatAssigneeOutbox.Status.PROCESSING.value, 0),
            CvatAssigneeOutbox.Status.DONE.value: raw_counts.get(CvatAssigneeOutbox.Status.DONE.value, 0),
            CvatAssigneeOutbox.Status.DEAD.value: raw_counts.get(CvatAssigneeOutbox.Status.DEAD.value, 0),
        }
        status_param = request.query_params.get("status")
        items_qs = base_qs.select_related("job", "target_holder")
        if status_param in set(CvatAssigneeOutbox.Status.values):
            items_qs = items_qs.filter(status=status_param)
        else:
            items_qs = items_qs.exclude(status=CvatAssigneeOutbox.Status.DONE)
        items = list(items_qs.order_by("-updated_at", "-id")[:50])
        return Response({
            "counts": counts,
            "dead_count": counts[CvatAssigneeOutbox.Status.DEAD.value],
            "pending_count": counts[CvatAssigneeOutbox.Status.PENDING.value],
            "items": [
                {
                    "id": row.pk,
                    "job": row.job_id,
                    "job_name": row.job.name,
                    "cvat_job_id": row.cvat_job_id,
                    "target_holder": UserBriefSerializer(row.target_holder).data if row.target_holder else None,
                    "target_cvat_user_id": row.target_cvat_user_id,
                    "status": row.status,
                    "attempts": row.attempts,
                    "next_retry_at": format_rfc3339_utc(row.next_retry_at),
                    "last_error": row.last_error,
                    "updated_at": format_rfc3339_utc(row.updated_at),
                }
                for row in items
            ],
        })


@extend_schema(request=CvatOutboxRetrySerializer, responses={200: OpenApiTypes.OBJECT})
class ProjectCvatOutboxRetryView(ProjectScopedViewMixin, APIView):
    """POST /api/projects/{id}/cvat-outbox/retry/ — đưa các mục DEAD về PENDING và kích hoạt đẩy lại."""

    required_capabilities = {"*": Cap.MANAGE_DATA}

    def post(self, request, project_id):
        data = validated_dict(CvatOutboxRetrySerializer(data=request.data))
        outbox_ids: list[int] | None = data.get("outbox_ids")
        now = timezone.now()
        retried_ids: list[int] = []
        retry_job_ids: list[int] = []

        with transaction.atomic():
            dead_qs = CvatAssigneeOutbox.objects.select_for_update().filter(
                project=self.project,
                status=CvatAssigneeOutbox.Status.DEAD,
            )
            if outbox_ids is not None:
                dead_qs = dead_qs.filter(pk__in=outbox_ids)
            dead_rows = list(dead_qs.order_by("id"))
            if dead_rows:
                job_ids = sorted({row.job_id for row in dead_rows})
                pending_by_job = {
                    row.job_id: row
                    for row in CvatAssigneeOutbox.objects.select_for_update()
                    .filter(job_id__in=job_ids, status=CvatAssigneeOutbox.Status.PENDING)
                    .order_by("id")
                }
                for row in dead_rows:
                    existing_pending = pending_by_job.get(row.job_id)
                    if existing_pending is not None:
                        row.status = CvatAssigneeOutbox.Status.DONE
                        row.last_error = "Superseded by pending retry"
                        row.save(update_fields=["status", "last_error", "updated_at"])
                        existing_pending.next_retry_at = now
                        existing_pending.save(update_fields=["next_retry_at", "updated_at"])
                    else:
                        row.status = CvatAssigneeOutbox.Status.PENDING
                        row.attempts = 0
                        row.next_retry_at = now
                        row.last_error = ""
                        row.save(update_fields=["status", "attempts", "next_retry_at", "last_error", "updated_at"])
                        pending_by_job[row.job_id] = row
                    retried_ids.append(row.pk)
                    if row.job_id not in retry_job_ids:
                        retry_job_ids.append(row.job_id)

                ActivityLog.record(
                    project=self.project,
                    actor=request.user,
                    action="cvat.outbox_retry",
                    target=self.project,
                    after={"retried": len(retried_ids), "job_ids": retry_job_ids},
                )
                limit = int(getattr(settings, "CVAT_OUTBOX_ON_COMMIT_LIMIT", 0))
                if limit > 0:
                    on_commit_jobs = list(retry_job_ids[:limit])
                    timeout = int(getattr(settings, "CVAT_OUTBOX_ON_COMMIT_TIMEOUT", 5))
                    transaction.on_commit(
                        lambda: drain_cvat_outbox_quietly(
                            job_ids=on_commit_jobs,
                            batch_limit=limit,
                            timeout=timeout,
                            max_duration_seconds=3.0,
                        )
                    )

        return Response({"retried": len(retried_ids), "outbox_ids": retried_ids, "job_ids": retry_job_ids})
