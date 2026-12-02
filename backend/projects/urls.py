from django.urls import path
from rest_framework.routers import DefaultRouter

from cvat_integration import guide_views

from . import shell_views, views

# Các route lồng trong dự án dùng tiền tố regex có project_id → view nhận kwargs["project_id"].
P = r"projects/(?P<project_id>\d+)"

router = DefaultRouter()
router.register("projects", views.ProjectViewSet, basename="project")
router.register(f"{P}/datasets", views.DatasetViewSet, basename="dataset")
router.register(f"{P}/batches", views.BatchViewSet, basename="batch")
router.register(f"{P}/deliveries", views.DeliveryViewSet, basename="delivery")
router.register(f"{P}/activity", views.ActivityLogViewSet, basename="activity")
router.register(f"{P}/announcements", views.AnnouncementViewSet, basename="announcement")
router.register(f"{P}/guidelines", views.GuidelineViewSet, basename="guideline")

urlpatterns = [
    # Guideline theo Project, đồng bộ annotation guide của CVAT (cvat_integration/guides.py).
    path("projects/<int:project_id>/project-guides/", guide_views.ProjectGuideListView.as_view(), name="project-guides"),
    path(
        "projects/<int:project_id>/project-guides/<int:dataset_id>/",
        guide_views.ProjectGuideDetailView.as_view(),
        name="project-guide",
    ),
    path(
        "projects/<int:project_id>/project-guides/<int:dataset_id>/files/",
        guide_views.ProjectGuideFilesView.as_view(),
        name="project-guide-files",
    ),
    path(
        "projects/<int:project_id>/project-guides/<int:dataset_id>/files/<uuid:uuid>/",
        guide_views.ProjectGuideFileView.as_view(),
        name="project-guide-file",
    ),
    path("projects/<int:project_id>/settings/", views.ProjectSettingsView.as_view(), name="project-settings"),
    path("projects/<int:project_id>/members/", views.ProjectMembersView.as_view(), name="project-members"),
    path(
        "projects/<int:project_id>/members/<int:user_id>/",
        views.ProjectMemberDetailView.as_view(),
        name="project-member-detail",
    ),
    path("projects/<int:project_id>/alerts/", shell_views.ProjectAlertsView.as_view(), name="project-alerts"),
    path("projects/<int:project_id>/search/", shell_views.ProjectSearchView.as_view(), name="project-search"),
    path(
        "projects/<int:project_id>/members/<int:user_id>/remind-cvat/",
        views.RemindCvatLinkView.as_view(),
        name="project-member-remind-cvat",
    ),
    path("projects/<int:project_id>/user-search/", views.UserSearchView.as_view(), name="project-user-search"),
    path("projects/<int:project_id>/cvat-sync/", views.ProjectCvatSyncView.as_view(), name="project-cvat-sync"),
    path("projects/<int:project_id>/my/cvat-sync/", views.ProjectMyCvatSyncView.as_view(), name="project-my-cvat-sync"),
    path(
        "projects/<int:project_id>/members/<int:user_id>/credential/",
        views.MemberCredentialView.as_view(),
        name="project-member-credential",
    ),
    path(
        "projects/<int:project_id>/members/<int:user_id>/reset-password/",
        views.MemberResetPasswordView.as_view(),
        name="project-member-reset-password",
    ),
    path(
        "projects/<int:project_id>/members/<int:user_id>/roles/<str:role>/",
        views.ProjectMemberRoleDetailView.as_view(),
        name="project-member-role-detail",
    ),
    path(
        "projects/<int:project_id>/members/<int:user_id>/roles/",
        views.ProjectMemberRolesView.as_view(),
        name="project-member-roles",
    ),
    path(
        "projects/<int:project_id>/permission-matrix/",
        views.PermissionMatrixView.as_view(),
        name="project-permission-matrix",
    ),
] + router.urls
