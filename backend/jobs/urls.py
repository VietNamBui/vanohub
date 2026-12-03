from django.urls import path
from rest_framework.routers import SimpleRouter

from . import anno_views, qc1_views, views

router = SimpleRouter()
router.register(r"projects/(?P<project_id>\d+)/jobs", views.JobViewSet, basename="job")

urlpatterns = [
    path("projects/<int:project_id>/job-queue/", views.JobQueueView.as_view(), name="job-queue"),
    path(
        "projects/<int:project_id>/jobs/<int:job_id>/issues/<int:cvat_issue_id>/resolve/",
        views.JobIssueResolveView.as_view(),
        name="job-issue-resolve",
    ),
    # Màn hình Annotator: chỉ job của chính mình.
    path("projects/<int:project_id>/my/jobs/", anno_views.MyJobsView.as_view(), name="my-jobs"),
    path("projects/<int:project_id>/my/jobs/<int:pk>/", anno_views.MyJobDetailView.as_view(), name="my-job-detail"),
    path(
        "projects/<int:project_id>/my/jobs/<int:pk>/submit/", anno_views.MyJobSubmitView.as_view(), name="my-job-submit"
    ),
    path("projects/<int:project_id>/my/jobs/<int:pk>/start/", anno_views.MyJobStartView.as_view(), name="my-job-start"),
    path(
        "projects/<int:project_id>/my/jobs/<int:pk>/auto-qc/",
        anno_views.MyJobAutoQcView.as_view(),
        name="my-job-auto-qc",
    ),
    path("projects/<int:project_id>/my/dashboard/", anno_views.MyDashboardView.as_view(), name="my-dashboard"),
    # Màn hình QC1: chỉ job mình là QC1.
    path("projects/<int:project_id>/qc1/jobs/", qc1_views.Qc1JobsView.as_view(), name="qc1-jobs"),
    path("projects/<int:project_id>/qc1/jobs/<int:pk>/", qc1_views.Qc1JobDetailView.as_view(), name="qc1-job-detail"),
    path(
        "projects/<int:project_id>/qc1/jobs/<int:pk>/pass/",
        qc1_views.Qc1DecisionView.as_view(decision="pass"),
        name="qc1-job-pass",
    ),
    path(
        "projects/<int:project_id>/qc1/jobs/<int:pk>/return/",
        qc1_views.Qc1DecisionView.as_view(decision="return"),
        name="qc1-job-return",
    ),
    path("projects/<int:project_id>/qc1/jobs/<int:pk>/start/", qc1_views.Qc1StartView.as_view(), name="qc1-job-start"),
    path("projects/<int:project_id>/qc1/dashboard/", qc1_views.Qc1DashboardView.as_view(), name="qc1-dashboard"),
] + router.urls
