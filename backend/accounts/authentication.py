"""Xác thực JWT + kiểm tra token_version + ghi nhận "lần cuối hoạt động" của user."""

from datetime import timedelta
from typing import Any, cast

from django.utils import timezone
from rest_framework.request import Request
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.exceptions import AuthenticationFailed
from rest_framework_simplejwt.tokens import Token

from .models import User

# Không ghi DB mỗi request: chỉ cập nhật khi lần ghi trước đã cũ hơn khoảng này.
SEEN_WRITE_INTERVAL = timedelta(minutes=5)


class JWTAuthenticationWithLastSeen(JWTAuthentication):
    """Xác thực Bearer access token kèm kiểm tra User.token_version và cập nhật last_seen_at."""

    def authenticate(self, request: Request) -> tuple[Any, Token] | None:
        result = super().authenticate(request)
        if result is not None:
            user = cast(User, result[0])
            now = timezone.now()
            if user.last_seen_at is None or now - user.last_seen_at > SEEN_WRITE_INTERVAL:
                User.objects.filter(pk=user.pk).update(last_seen_at=now)
                user.last_seen_at = now
        return result

    def get_user(self, validated_token: Token) -> Any:
        user = cast(User, super().get_user(validated_token))
        token_version = validated_token.get("tv")
        if type(token_version) is not int or token_version != user.token_version:
            raise AuthenticationFailed(
                "Phiên đăng nhập đã hết hiệu lực, vui lòng đăng nhập lại.",
                code="token_revoked",
            )
        return user


VanoHubJWTAuthentication = JWTAuthenticationWithLastSeen
