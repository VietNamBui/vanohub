"""Phân quyền theo dự án (Multi-Role RBAC + Scope).

Ý tưởng: thay vì kiểm tra "có phải PM không" rải rác trong từng view, mỗi thao tác
được gắn với một *capability* (quyền nghiệp vụ). Bảng CAPABILITY_ROLES bên dưới chính
là "ma trận quyền": capability nào dành cho vai trò nào.

Vì PM kéo theo QC2 (expand_roles), capability dành cho QC2 tự động có ở PM,
nhưng capability dành cho PM KHÔNG có ở người chỉ có QC2.
"""

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any, cast

from django.shortcuts import get_object_or_404
from rest_framework.exceptions import NotFound
from rest_framework.permissions import BasePermission

from .models import Role, RoleAssignment, expand_roles

if TYPE_CHECKING:
    from rest_framework.generics import GenericAPIView

    from projects.models import Project

    # Chỉ cho type checker: mixin luôn được trộn trước một APIView/GenericAPIView của DRF.
    _ScopedViewBase = GenericAPIView
else:
    _ScopedViewBase = object

ALL_PROJECT_ROLES = set(Role)


class Cap:
    """Tên các capability. Dùng hằng số để tránh gõ sai chuỗi."""

    VIEW_PROJECT = "view_project"
    VIEW_DASHBOARD = "view_dashboard"
    VIEW_JOBS = "view_jobs"
    MANAGE_DATA = "manage_data"  # Dataset, Batch, nhập Job từ CVAT, khoá
    MANAGE_JOBS = "manage_jobs"  # giao lại, deadline, khoá job, xử lý escalation
    MANAGE_TEAM = "manage_team"  # team, roster, điều chuyển
    MANAGE_SETTINGS = "manage_settings"  # rework, sampling, ngưỡng KPI
    MANAGE_AUDITS = "manage_audits"  # tạo audit, phân auditor, chốt audit
    PERFORM_AUDIT = "perform_audit"  # QC2 Pass / Reject, ghi lỗi
    MANAGE_QUALITY_CATALOG = "manage_quality_catalog"  # danh mục lỗi, guideline
    VIEW_GUIDELINES = "view_guidelines"
    MANAGE_DELIVERY = "manage_delivery"
    SEND_ANNOUNCEMENT = "send_announcement"
    VIEW_ACTIVITY = "view_activity"
    ANNOTATE = "annotate"  # màn hình Anno: Job của tôi, nộp job, dashboard cá nhân
    REVIEW_QC1 = "review_qc1"  # màn hình QC1: hàng đợi, Đạt / Trả về, dashboard cá nhân


CAPABILITY_ROLES = {
    Cap.VIEW_PROJECT: ALL_PROJECT_ROLES,
    Cap.VIEW_DASHBOARD: {Role.PROJECT_MANAGER},
    Cap.VIEW_JOBS: {Role.PROJECT_MANAGER},
    Cap.MANAGE_DATA: {Role.PROJECT_MANAGER},
    Cap.MANAGE_JOBS: {Role.PROJECT_MANAGER},
    Cap.MANAGE_TEAM: {Role.PROJECT_MANAGER},
    Cap.MANAGE_SETTINGS: {Role.PROJECT_MANAGER},
    Cap.MANAGE_AUDITS: {Role.PROJECT_MANAGER},
    Cap.PERFORM_AUDIT: {Role.QC2},
    Cap.MANAGE_QUALITY_CATALOG: {Role.PROJECT_MANAGER},
    Cap.VIEW_GUIDELINES: ALL_PROJECT_ROLES,
    Cap.MANAGE_DELIVERY: {Role.PROJECT_MANAGER},
    Cap.SEND_ANNOUNCEMENT: {Role.PROJECT_MANAGER},
    Cap.VIEW_ACTIVITY: {Role.PROJECT_MANAGER},
    Cap.ANNOTATE: {Role.ANNOTATOR},
    Cap.REVIEW_QC1: {Role.QC1},
}


def capabilities_for_roles(roles):
    return {cap for cap, allowed in CAPABILITY_ROLES.items() if allowed & set(roles)}


def get_project_capabilities(user, project):
    roles = expand_roles(RoleAssignment.objects.filter(user=user, project=project).values_list("role", flat=True))
    return capabilities_for_roles(roles)


class HasProjectCapability(BasePermission):
    """Permission class của DRF: chặn với 403 nếu thiếu capability cần cho thao tác."""

    message = "Bạn không có quyền thực hiện thao tác này trong dự án."

    def has_permission(self, request, view):
        if not request.user or not request.user.is_authenticated:
            return False
        view = cast("ProjectScopedViewMixin", view)  # chỉ gắn cho view dùng ProjectScopedViewMixin
        view.get_project()
        required = view.get_required_capability()
        if required is None:
            return True
        if isinstance(required, (list, tuple, set)):  # chỉ cần một trong các capability
            return any(cap in view.capabilities for cap in required)
        return required in view.capabilities


class ProjectScopedViewMixin(_ScopedViewBase):
    """Dùng cho mọi view nằm dưới /api/projects/<project_id>/...

    - self.project: dự án lấy từ URL (404 nếu user không thuộc dự án).
    - self.capabilities: các capability của user trong dự án.
    - required_capabilities: {action hoặc HTTP method: capability}. Khoá "*" là mặc định.
    """

    required_capabilities: Mapping[str, str | Sequence[str]] = {"*": Cap.VIEW_PROJECT}
    # Thuộc tính lớp (không phải property): mixin đứng trước APIView trong MRO nên ghi đè mặc định của DRF.
    permission_classes = [HasProjectCapability]

    # Gán trong get_project() (chỉ khai báo kiểu, không tạo thuộc tính → hasattr(self, "_project") giữ nguyên).
    # Đặt trong TYPE_CHECKING để __annotations__ lúc runtime không tham chiếu Project (chỉ import khi type-check).
    if TYPE_CHECKING:
        capabilities: set[str]
        _project: Project

    def get_serializer_context(self):
        # Stub DRF khai báo Mapping; GenericAPIView.get_serializer_context() thực tế trả dict mới mỗi lần gọi.
        context = cast("dict[str, Any]", super().get_serializer_context())
        context["project"] = self.get_project()
        return context

    def get_project(self):
        if not hasattr(self, "_project"):
            from projects.models import Project  # import trễ để tránh import vòng

            self._project = get_object_or_404(Project, pk=self.kwargs["project_id"])
            self.capabilities = get_project_capabilities(self.request.user, self._project)
            if not self.capabilities:
                raise NotFound()  # Không tiết lộ dự án có tồn tại hay không.
        return self._project

    @property
    def project(self):
        return self.get_project()

    def get_required_capability(self):
        # request.method luôn có giá trị với request HTTP thật (stub Django khai báo str | None).
        key = getattr(self, "action", None) or cast(str, self.request.method).lower()
        return self.required_capabilities.get(key, self.required_capabilities.get("*"))

    def has_cap(self, capability):
        self.get_project()
        return capability in self.capabilities
