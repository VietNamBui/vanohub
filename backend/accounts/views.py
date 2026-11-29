from typing import Any

from django.db import transaction
from django.db.models import F
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView
from rest_framework_simplejwt.views import TokenObtainPairView

from .models import User
from .serializers import (
    ChangePasswordSerializer,
    CurrentUserSerializer,
    ProfileUpdateSerializer,
)


class AuthLoginThrottle(ScopedRateThrottle):
    scope = "auth_login"


class PasswordChangeThrottle(ScopedRateThrottle):
    scope = "password_change"


class VanoHubTokenObtainPairView(TokenObtainPairView):
    """Đăng nhập JWT kèm giới hạn tốc độ chống dò mật khẩu."""

    throttle_classes = [AuthLoginThrottle]


def _load_current_user(user_pk: Any) -> User:
    return (
        User.objects.select_related("cvat_account")
        .prefetch_related("role_assignments__project")
        .get(pk=user_pk)
    )


class MeView(APIView):
    """Đọc hoặc cập nhật hồ sơ & tuỳ chọn thông báo của user đang đăng nhập.

    Không khai báo permission_classes → dùng mặc định IsAuthenticated trong settings.
    """

    @extend_schema(responses={200: CurrentUserSerializer})
    def get(self, request: Request) -> Response:
        user = _load_current_user(request.user.pk)
        return Response(CurrentUserSerializer(user).data)

    @extend_schema(request=ProfileUpdateSerializer, responses={200: CurrentUserSerializer})
    def patch(self, request: Request) -> Response:
        with transaction.atomic():
            locked = User.objects.select_for_update(of=("self",)).get(pk=request.user.pk)
            serializer = ProfileUpdateSerializer(locked, data=request.data, partial=True)
            serializer.is_valid(raise_exception=True)
            serializer.save()
        user = _load_current_user(request.user.pk)
        return Response(CurrentUserSerializer(user).data)


class ChangePasswordView(APIView):
    """POST /api/auth/me/password/ — người dùng tự đổi mật khẩu.

    Đổi xong thì xoá bản mã hoá của mật khẩu tạm → PM không còn xem được mật khẩu nữa.
    """

    throttle_classes = [PasswordChangeThrottle]

    @extend_schema(request=ChangePasswordSerializer, responses={204: None})
    def post(self, request: Request) -> Response:
        serializer = ChangePasswordSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(status=status.HTTP_204_NO_CONTENT)


class LogoutView(APIView):
    """POST /api/auth/logout/ — tăng token_version để thu hồi mọi JWT hiện tại."""

    @extend_schema(request=None, responses={204: None})
    def post(self, request: Request) -> Response:
        with transaction.atomic():
            User.objects.select_for_update(of=("self",)).filter(pk=request.user.pk).update(
                token_version=F("token_version") + 1
            )
        return Response(status=status.HTTP_204_NO_CONTENT)
