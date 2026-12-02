import logging
from typing import Any, cast

from django.db import transaction
from django.db.models import F
from rest_framework import status
from rest_framework.decorators import api_view
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.settings import api_settings
from rest_framework.throttling import SimpleRateThrottle, UserRateThrottle
from rest_framework.views import APIView
from rest_framework_simplejwt.exceptions import InvalidToken, TokenError
from rest_framework_simplejwt.views import TokenObtainPairView, TokenRefreshView

from config.exceptions import mark_request_logged

from .models import User
from .serializers import (
    ChangePasswordSerializer,
    CurrentUserSerializer,
    ProfileSerializer,
    VanoHubTokenObtainPairSerializer,
    VanoHubTokenRefreshSerializer,
)

logger = logging.getLogger(__name__)


def _exception_code(exc: Exception) -> str:
    detail = getattr(exc, "detail", None)
    candidates = [
        detail.get("code") if isinstance(detail, dict) else None,
        getattr(detail.get("detail"), "code", None) if isinstance(detail, dict) else None,
        getattr(detail, "code", None),
        getattr(exc, "default_code", None),
    ]
    for code in candidates:
        if isinstance(code, str) and code:
            return code
    return type(exc).__name__


class DynamicScopeRateMixin:
    """Đọc rate động từ api_settings.DEFAULT_THROTTLE_RATES (hỗ trợ override_settings) kèm fallback mặc định."""

    default_rate: str = ""

    def get_rate(self) -> str | None:
        rates = cast("dict[str, Any]", api_settings.DEFAULT_THROTTLE_RATES or {})
        scope_key = str(getattr(self, "scope", "") or "")
        if scope_key in rates:
            rate = rates[scope_key]
            return None if rate is None else str(rate)
        return self.default_rate


class AuthLoginThrottle(DynamicScopeRateMixin, SimpleRateThrottle):
    """Giới hạn tốc độ đăng nhập theo IP để chống dò mật khẩu."""

    scope = "auth_login"
    default_rate = "15/minute"

    def get_cache_key(self, request: Request, view: Any) -> str:
        return self.cache_format % {"scope": self.scope, "ident": self.get_ident(request)}


class PasswordChangeThrottle(DynamicScopeRateMixin, UserRateThrottle):
    """Giới hạn tốc độ đổi mật khẩu theo tài khoản đăng nhập."""

    scope = "password_change"
    default_rate = "10/minute"


class VanoHubTokenObtainPairView(TokenObtainPairView):
    """Đăng nhập JWT kèm giới hạn tốc độ chống dò mật khẩu và gắn claim token_version."""

    serializer_class = VanoHubTokenObtainPairSerializer
    throttle_classes = [AuthLoginThrottle]

    def post(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        serializer = self.get_serializer(data=request.data)
        try:
            serializer.is_valid(raise_exception=True)
        except TokenError as exc:
            logger.warning("auth.login_failed code=%s", _exception_code(exc))
            mark_request_logged(request, status.HTTP_401_UNAUTHORIZED)
            raise InvalidToken(exc.args[0]) from exc
        except Exception as exc:
            logger.warning("auth.login_failed code=%s", _exception_code(exc))
            mark_request_logged(request, getattr(exc, "status_code", status.HTTP_401_UNAUTHORIZED))
            raise
        user = getattr(serializer, "user", None)
        logger.info("auth.login_succeeded user_id=%s", getattr(user, "pk", None))
        return Response(serializer.validated_data, status=status.HTTP_200_OK)


class VanoHubTokenRefreshView(TokenRefreshView):
    """Làm mới access token khi refresh token còn hiệu lực và khớp User.token_version."""

    serializer_class = VanoHubTokenRefreshSerializer

    def post(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        try:
            return super().post(request, *args, **kwargs)
        except Exception as exc:
            logger.warning("auth.refresh_failed code=%s", _exception_code(exc))
            mark_request_logged(request, getattr(exc, "status_code", status.HTTP_401_UNAUTHORIZED))
            raise


class LogoutView(APIView):
    """POST /api/auth/logout/ — tăng token_version để thu hồi mọi JWT hiện tại."""

    def post(self, request: Request) -> Response:
        user_pk = request.user.pk
        if user_pk is not None:
            with transaction.atomic():
                User.objects.select_for_update(of=("self",)).filter(pk=user_pk).update(
                    token_version=F("token_version") + 1
                )
        logger.info("auth.logout user_id=%s", user_pk)
        return Response(status=status.HTTP_204_NO_CONTENT)


@api_view(["GET", "PATCH"])
def me(request):
    """GET: user đang đăng nhập kèm các vai trò được gán.
    PATCH {"first_name", "last_name", "email", "notify_prefs"}: Cài đặt › Hồ sơ / Thông báo.

    Không khai báo permission_classes → dùng mặc định IsAuthenticated trong settings.
    """
    if request.method == "PATCH":
        serializer = ProfileSerializer(request.user, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
    user = User.objects.prefetch_related("role_assignments__project").get(pk=request.user.pk)
    return Response(CurrentUserSerializer(user).data)


class ChangePasswordView(APIView):
    """POST /api/auth/me/password/ {"current_password", "new_password"} — người dùng tự đổi mật khẩu.

    Đổi xong thì xoá bản mã hoá của mật khẩu tạm và tăng token_version để thu hồi mọi JWT cũ.
    """

    throttle_classes = [PasswordChangeThrottle]

    def post(self, request: Request) -> Response:
        serializer = ChangePasswordSerializer(data=request.data, context={"request": request})
        try:
            serializer.is_valid(raise_exception=True)
            serializer.save()
        except Exception as exc:
            logger.warning(
                "auth.password_change_failed user_id=%s code=%s",
                request.user.pk,
                _exception_code(exc),
            )
            mark_request_logged(request, getattr(exc, "status_code", status.HTTP_400_BAD_REQUEST))
            raise
        logger.info("auth.password_changed user_id=%s", request.user.pk)
        return Response(status=status.HTTP_204_NO_CONTENT)


change_password = ChangePasswordView.as_view()
