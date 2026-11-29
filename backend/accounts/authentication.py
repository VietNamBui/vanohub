"""Xác thực JWT + ghi nhận "lần cuối hoạt động" của user (để biết ai đang Online / Offline)."""

from datetime import timedelta

from django.utils import timezone
from rest_framework_simplejwt.authentication import JWTAuthentication

# Không ghi DB mỗi request: chỉ cập nhật khi lần ghi trước đã cũ hơn khoảng này.
SEEN_WRITE_INTERVAL = timedelta(minutes=5)


class JWTAuthenticationWithLastSeen(JWTAuthentication):
    def authenticate(self, request):
        result = super().authenticate(request)
        if result is not None:
            user = result[0]
            now = timezone.now()
            if user.last_seen_at is None or now - user.last_seen_at > SEEN_WRITE_INTERVAL:
                type(user).objects.filter(pk=user.pk).update(last_seen_at=now)
                user.last_seen_at = now
        return result
