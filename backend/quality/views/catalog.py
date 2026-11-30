from typing import Any

from django.db import IntegrityError, transaction
from rest_framework import mixins, viewsets
from rest_framework.exceptions import NotFound, ValidationError

from accounts.permissions import Cap, ProjectScopedViewMixin
from projects.models import ActivityLog

from ..models import ErrorCategory, ReviewError
from ..serializers import ErrorCategorySerializer


def _raise_category_integrity_error(exc: IntegrityError) -> None:
    if "unique_error_category_code" in str(exc):
        raise ValidationError({"code": "Danh mục đã có loại lỗi trùng mã."}) from exc
    raise ValidationError({"name": "Danh mục đã có loại lỗi trùng tên."}) from exc


class ErrorCategoryViewSet(
    ProjectScopedViewMixin,
    mixins.ListModelMixin,
    mixins.CreateModelMixin,
    mixins.UpdateModelMixin,
    mixins.DestroyModelMixin,
    viewsets.GenericViewSet,
):
    """Danh mục lỗi (Cấu hình › Danh mục lỗi).

    Xoá: loại lỗi chưa có ReviewError tham chiếu → xoá hẳn; đã có lỗi ghi nhận → tắt bằng is_active=False để giữ lịch sử.
    """

    serializer_class = ErrorCategorySerializer
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]
    required_capabilities = {"list": Cap.VIEW_PROJECT, "*": Cap.MANAGE_QUALITY_CATALOG}

    def get_queryset(self) -> Any:
        queryset = ErrorCategory.objects.filter(project=self.project)
        if self.request.query_params.get("active") == "1":
            queryset = queryset.filter(is_active=True)
        stage = self.request.query_params.get("stage")
        if stage in ("qc1", "qc2"):
            queryset = queryset.filter(applies_to__in=[stage, "both"], is_active=True)
        return queryset

    def perform_create(self, serializer: Any) -> None:
        try:
            with transaction.atomic():
                category = serializer.save(project=self.project)
                ActivityLog.record(
                    project=self.project,
                    actor=self.request.user,
                    action="error_category.create",
                    target=category,
                )
        except IntegrityError as exc:
            _raise_category_integrity_error(exc)

    def perform_update(self, serializer: Any) -> None:
        instance = serializer.instance
        try:
            with transaction.atomic():
                locked = ErrorCategory.objects.select_for_update().filter(pk=instance.pk, project=self.project).first()
                if locked is None:
                    raise NotFound("Không tìm thấy loại lỗi.")
                serializer.instance = locked
                category = serializer.save()
                ActivityLog.record(
                    project=self.project,
                    actor=self.request.user,
                    action="error_category.update",
                    target=category,
                )
        except IntegrityError as exc:
            _raise_category_integrity_error(exc)

    def perform_destroy(self, instance: Any) -> None:
        with transaction.atomic():
            locked = ErrorCategory.objects.select_for_update().filter(pk=instance.pk, project=self.project).first()
            if locked is None:
                raise NotFound("Không tìm thấy loại lỗi.")
            if ReviewError.objects.filter(category=locked).exists():
                locked.is_active = False
                locked.save(update_fields=["is_active"])
                ActivityLog.record(
                    project=self.project,
                    actor=self.request.user,
                    action="error_category.update",
                    target=locked,
                    after={"is_active": False},
                    note=locked.name,
                )
            else:
                ActivityLog.record(
                    project=self.project,
                    actor=self.request.user,
                    action="error_category.update",
                    target=locked,
                    after={"deleted": True},
                    note=locked.name,
                )
                locked.delete()
