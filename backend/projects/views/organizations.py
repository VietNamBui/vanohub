from typing import Any, cast

from django.db import IntegrityError, transaction
from django.db.models import Count, F, Prefetch, Q
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework import mixins, status, viewsets
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.datetime_utils import parse_int_param
from accounts.models import Role, RoleAssignment, User
from accounts.permissions import CAPABILITY_ROLES, Cap, ProjectScopedViewMixin
from accounts.validation import validated_dict
from cvat_integration.client import CvatError, sanitize_cvat_gateway_error
from cvat_integration.sync import sync_organization
from jobs.models import OPEN_STATUSES, JobStatus

from ..models import (
    ActivityLog,
    Project,
)
from ..serializers import (
    ProjectDetailSerializer,
    ProjectListSerializer,
    ProjectSettingsSerializer,
    ProjectWriteSerializer,
    SyncCvatSerializer,
)


class ProjectViewSet(
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.CreateModelMixin,
    mixins.UpdateModelMixin,
    viewsets.GenericViewSet,
):
    """/api/projects/ — Người dùng xem organization của mình; PM tạo/sửa organization & gán PM."""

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
                and not u.is_staff
                and not u.is_superuser
                and (uid in member_ids or (not pre_existing_ids and uid == actor.pk))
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
            RoleAssignment.objects.filter(
                project=project, role=Role.PROJECT_MANAGER, user_id__in=to_remove
            ).delete()
            User.objects.filter(pk__in=to_remove).update(token_version=F("token_version") + 1)
        for uid in to_add:
            RoleAssignment.objects.get_or_create(
                project=project,
                user_id=uid,
                role=Role.PROJECT_MANAGER,
                defaults={"granted_by": actor},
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
                    after={"name": project.name, "pm_ids": pm_ids},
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
                serializer.instance = project
                project = cast(Project, serializer.save())
                if pm_ids is not None:
                    self._sync_pms(project, pm_ids, request.user)
                ActivityLog.record(
                    project=project,
                    actor=request.user,
                    action="project.update",
                    target=project,
                    after={"name": project.name, **({"pm_ids": pm_ids} if pm_ids is not None else {})},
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

    required_capabilities = {"get": Cap.VIEW_PROJECT, "patch": Cap.MANAGE_SETTINGS}

    def get(self, request, project_id):
        return Response(ProjectSettingsSerializer(self.project).data)

    def patch(self, request, project_id):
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
        try:
            result = sync_organization(self.project, actor=request.user, count_objects=count_objects)
        except CvatError as exc:
            return Response({"detail": sanitize_cvat_gateway_error(exc)}, status=status.HTTP_502_BAD_GATEWAY)
        return Response(result)
