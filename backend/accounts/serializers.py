from typing import Any, cast

from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from rest_framework import serializers
from rest_framework_simplejwt.exceptions import AuthenticationFailed, InvalidToken
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer, TokenRefreshSerializer
from rest_framework_simplejwt.settings import api_settings

from .models import RoleAssignment, User


class ProjectScopedPrimaryKeyRelatedField(serializers.PrimaryKeyRelatedField):
    """PrimaryKeyRelatedField lọc queryset theo context['project'] để chống oracle đa organization."""

    def __init__(self, base_queryset: Any, *, does_not_exist: str, **kwargs: Any) -> None:
        self._base_queryset = base_queryset
        error_messages = dict(kwargs.pop("error_messages", None) or {})
        error_messages["does_not_exist"] = does_not_exist
        kwargs["error_messages"] = error_messages
        kwargs.setdefault("queryset", base_queryset.none())
        super().__init__(**kwargs)

    def get_queryset(self) -> Any:
        project = self.context.get("project")
        if project is None:
            return self._base_queryset.none()
        return self._base_queryset.filter(project=project)


class _StrictStringField(serializers.CharField):
    """Chỉ chấp nhận chuỗi ký tự thực sự (không tự ép int/bool/list/dict thành str)."""

    def to_internal_value(self, data: Any) -> str:
        if not isinstance(data, str):
            raise serializers.ValidationError("Giá trị phải là chuỗi ký tự.")
        return super().to_internal_value(data)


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


class ChangePasswordSerializer(serializers.Serializer):
    """Đổi mật khẩu cho người đang đăng nhập, xoá mật khẩu tạm và tăng token_version."""

    current_password = _StrictStringField(
        write_only=True,
        trim_whitespace=False,
        error_messages={"blank": "Vui lòng nhập mật khẩu hiện tại.", "null": "Vui lòng nhập mật khẩu hiện tại."},
    )
    new_password = _StrictStringField(
        write_only=True,
        trim_whitespace=False,
        error_messages={"blank": "Vui lòng nhập mật khẩu mới.", "null": "Vui lòng nhập mật khẩu mới."},
    )

    def validate_current_password(self, value: str) -> str:
        user: User = self.context["request"].user
        if not user.check_password(value):
            raise serializers.ValidationError("Mật khẩu hiện tại không đúng.")
        return value

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        user: User = self.context["request"].user
        current_password: str = attrs["current_password"]
        new_password: str = attrs["new_password"]
        if new_password == current_password:
            raise serializers.ValidationError({"new_password": "Mật khẩu mới phải khác mật khẩu hiện tại."})
        try:
            validate_password(new_password, user)
        except DjangoValidationError as exc:
            raise serializers.ValidationError({"new_password": list(exc.messages)}) from exc
        return attrs

    def save(self, **kwargs: Any) -> User:
        request_user: User = self.context["request"].user
        data = cast(dict[str, Any], self.validated_data)
        with transaction.atomic():
            user = User.objects.select_for_update(of=("self",)).get(pk=request_user.pk)
            if not user.check_password(data["current_password"]):
                raise serializers.ValidationError({"current_password": "Mật khẩu hiện tại không đúng."})
            user.set_password(data["new_password"])
            user.initial_password_encrypted = ""
            user.token_version += 1
            user.save(update_fields=["password", "initial_password_encrypted", "token_version"])
        return user


class VanoHubTokenObtainPairSerializer(TokenObtainPairSerializer):
    """Đưa User.token_version vào payload JWT để thu hồi tức thì khi đổi mật khẩu hoặc gỡ vai trò."""

    @classmethod
    def get_token(cls, user: Any) -> Any:
        token = super().get_token(user)
        token["tv"] = user.token_version
        return token


class VanoHubTokenRefreshSerializer(TokenRefreshSerializer):
    """Từ chối làm mới access token nếu token_version không khớp User.token_version hiện tại."""

    def validate(self, attrs: dict[str, Any]) -> dict[str, str]:
        refresh = self.token_class(attrs["refresh"])
        user_id = refresh.payload.get(api_settings.USER_ID_CLAIM)
        if user_id is None:
            raise InvalidToken("Token không chứa định danh người dùng.")
        user = User.objects.filter(**{api_settings.USER_ID_FIELD: user_id}).first()
        if user is None or not api_settings.USER_AUTHENTICATION_RULE(user):
            raise AuthenticationFailed(
                str(self.error_messages["no_active_account"]),
                "no_active_account",
            )
        token_version = refresh.payload.get("tv")
        if type(token_version) is not int or token_version != user.token_version:
            raise AuthenticationFailed(
                "Phiên đăng nhập đã hết hiệu lực, vui lòng đăng nhập lại.",
                code="token_revoked",
            )
        return super().validate(attrs)
