from typing import TYPE_CHECKING, Any

from django.conf import settings
from django.contrib.auth.models import AbstractUser
from django.db import models


class Role(models.TextChoices):
    """Bốn vai trò nghiệp vụ (chốt 2026-11-26: bỏ Director và Team Leader — PM quản lý tất cả).
    Giá trị (vế trái) được lưu trong DB, nhãn (vế phải) để hiển thị."""

    PROJECT_MANAGER = "project_manager", "Project Manager"
    QC2 = "qc2", "QC2 Auditor"
    QC1 = "qc1", "QC1 Reviewer"
    ANNOTATOR = "annotator", "Annotator"


# Vai trò "kéo theo" đã được xác nhận: PM luôn kiêm QC2.
# Chiều ngược lại KHÔNG đúng: có QC2 không có nghĩa là PM.
IMPLIED_ROLES = {
    Role.PROJECT_MANAGER: {Role.QC2},
}


def expand_roles(roles):
    """Từ các vai trò được gán trực tiếp, trả về toàn bộ vai trò có hiệu lực.

    Chuỗi đọc từ DB (vd. "project_manager") phải đổi về Role(...) trước khi tra từ điển:
    Enum tính hash theo TÊN member, nên "project_manager" và Role.PROJECT_MANAGER
    tuy bằng nhau (==) nhưng không khớp khi làm khoá dict/set.
    """
    effective = {Role(role) for role in roles}
    for role in list(effective):
        effective |= IMPLIED_ROLES.get(role, set())
    return effective


class User(AbstractUser):
    if TYPE_CHECKING:
        id: int
        role_assignments: Any
        annotated_jobs: Any
        qc1_jobs: Any
        team_memberships: Any
        notifications: Any
        cvat_account: Any
        audit_samples: Any
        owned_audits: Any
        object_logs: Any
        annotation_submissions: Any

    avatar_url = models.TextField(blank=True, default="")
    timezone_name = models.CharField(max_length=64, default="Asia/Ho_Chi_Minh")
    notify_rework = models.BooleanField(default=True)
    notify_deadline = models.BooleanField(default=True)
    notify_request_updates = models.BooleanField(default=True)
    notify_qc_pass = models.BooleanField(default=True)
    # Lần cuối gọi API (cập nhật tối đa 5 phút/lần) → trạng thái Online / Offline của nhân sự.
    last_seen_at = models.DateTimeField(null=True, blank=True)
    # Cài đặt › Thông báo cá nhân: {"progress": bool, "email_digest": bool}.
    notify_prefs = models.JSONField(default=dict, blank=True)
    # Mật khẩu tạm do hệ thống sinh khi PM tạo tài khoản, lưu MÃ HOÁ (accounts/credentials.py) để PM
    # xem lại trong bảng thành viên. Xoá ngay khi người dùng tự đổi mật khẩu.
    initial_password_encrypted = models.TextField(blank=True, default="")
    # Tăng đơn điệu mỗi khi đổi/cấp lại mật khẩu hoặc bị gỡ vai trò để thu hồi ngay JWT cũ.
    token_version = models.PositiveIntegerField(default=1)

    def is_pm(self):
        return self.is_superuser or self.role_assignments.filter(role=Role.PROJECT_MANAGER).exists()

    def get_project_roles(self, project):
        """Vai trò có hiệu lực của user trong một organization (đã tính vai trò kéo theo)."""
        direct = self.role_assignments.filter(project=project).values_list("role", flat=True)
        return expand_roles(direct)


class RoleAssignment(models.Model):
    """Gán một vai trò cho một user trong một organization (model Project).

    Một user có nhiều vai trò thì có nhiều dòng RoleAssignment.
    Chỉ lưu vai trò gán trực tiếp; vai trò kéo theo (PM → QC2) được tính trong code,
    nên không cần tạo thêm dòng QC2 cho PM.
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="role_assignments",
    )
    role = models.CharField(max_length=32, choices=Role.choices)
    project = models.ForeignKey(
        "projects.Project",  # Tham chiếu bằng chuỗi để tránh import vòng giữa các app.
        on_delete=models.CASCADE,
        related_name="role_assignments",
    )
    granted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    is_cvat_managed = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            # Không gán trùng cùng một vai trò trong cùng một organization.
            models.UniqueConstraint(fields=["user", "role", "project"], name="unique_role_per_project"),
        ]

    if TYPE_CHECKING:
        id: int
        user_id: int
        project_id: int

        def get_role_display(self) -> str: ...

    def __str__(self):
        return f"{self.user} · {self.get_role_display()} · {self.project}"
