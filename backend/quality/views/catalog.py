from typing import Any

from django.db import IntegrityError, transaction
from rest_framework import mixins, viewsets
from rest_framework.exceptions import NotFound, ValidationError

from accounts.permissions import Cap, ProjectScopedViewMixin
from projects.models import ActivityLog

from ..models import ErrorCategory
from ..serializers import (
    ErrorCategorySerializer,
)


def _raise_category_integrity_error(exc: IntegrityError) -> None:
    if "unique_error_category_code" in str(exc):
        raise ValidationError({"code": "Danh mục đã có loại lỗi trùng mã."}) from exc
    raise ValidationError({"name": "Danh mục đã có loại lỗi trùng tên."}) from exc


class ErrorCategoryViewSet(
    ProjectScopedViewMixin,
    mixins.ListModelMixin,
    mixins.CreateModelMixin,
    mixins.UpdateModelMixin,
    viewsets.GenericViewSet,
):
    """Danh mục lỗi. Không xoá (lỗi đã ghi đang tham chiếu) — tắt bằng is_active=false."""

    serializer_class = ErrorCategorySerializer
    required_capabilities = {"list": Cap.VIEW_PROJECT, "*": Cap.MANAGE_QUALITY_CATALOG}

    def get_queryset(self) -> Any:
        queryset = ErrorCategory.objects.filter(project=self.project)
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
