from django.urls import path

from . import views

urlpatterns = [
    # Gửi username + password → nhận access token (ngắn hạn) và refresh token (dài hạn).
    path("token/", views.VanoHubTokenObtainPairView.as_view(), name="token_obtain_pair"),
    # Gửi refresh token → nhận access token mới khi access token cũ hết hạn.
    path("token/refresh/", views.VanoHubTokenRefreshView.as_view(), name="token_refresh"),
    path("logout/", views.LogoutView.as_view(), name="logout"),
    path("me/", views.me, name="me"),
    path("me/password/", views.change_password, name="change-password"),
]
