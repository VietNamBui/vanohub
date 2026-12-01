from rest_framework import serializers

from .models import RoleAssignment, User


class UserBriefSerializer(serializers.ModelSerializer):
    """Dạng rút gọn của User để nhúng vào Job, Team, Audit..."""

    full_name = serializers.SerializerMethodField()

    class Meta:  # pyright: ignore[reportIncompatibleVariableOverride]  # DRF Meta is a config namespace, not a subtype
        model = User
        fields = ["id", "username", "full_name"]

    def get_full_name(self, user):
        return user.get_full_name() or user.username


class RoleAssignmentSerializer(serializers.ModelSerializer):
    project_name = serializers.CharField(source="project.name", default=None, read_only=True)

    class Meta:  # pyright: ignore[reportIncompatibleVariableOverride]  # DRF Meta is a config namespace, not a subtype
        model = RoleAssignment
        fields = ["id", "role", "project", "project_name"]


class CurrentUserSerializer(serializers.ModelSerializer):
    """Thông tin của người đang đăng nhập, dùng cho GET /api/auth/me/."""

    role_assignments = RoleAssignmentSerializer(many=True, read_only=True)

    class Meta:  # pyright: ignore[reportIncompatibleVariableOverride]  # DRF Meta is a config namespace, not a subtype
        model = User
        fields = ["id", "username", "first_name", "last_name", "email", "notify_prefs", "role_assignments"]


class ProfileSerializer(serializers.ModelSerializer):
    """Người dùng tự sửa hồ sơ (không đổi được tên tài khoản)."""

    class Meta:  # pyright: ignore[reportIncompatibleVariableOverride]  # DRF Meta is a config namespace, not a subtype
        model = User
        fields = ["first_name", "last_name", "email", "notify_prefs"]

    def validate_notify_prefs(self, value):
        if not isinstance(value, dict):
            raise serializers.ValidationError("Sai định dạng.")
        return {k: bool(v) for k, v in value.items() if k in ("progress", "email_digest")}
