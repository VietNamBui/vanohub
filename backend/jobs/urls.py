from django.urls import path
from rest_framework.routers import SimpleRouter

from . import views

router = SimpleRouter()
router.register(r"projects/(?P<project_id>\d+)/jobs", views.JobViewSet, basename="job")
router.register(r"projects/(?P<project_id>\d+)/annotator/jobs", views.AnnotatorJobViewSet, basename="annotator-job")
router.register(
    r"projects/(?P<project_id>\d+)/annotator/requests",
    views.AnnotatorRequestViewSet,
    basename="annotator-request",
)

urlpatterns = [
    path("projects/<int:project_id>/job-queue/", views.JobQueueView.as_view(), name="job-queue"),
    path("projects/<int:project_id>/annotator/search/", views.AnnotatorQuickSearchView.as_view(), name="annotator-search"),
    path("projects/<int:project_id>/my/jobs/", views.MyJobsView.as_view(), name="my-jobs"),
    path("projects/<int:project_id>/my/jobs/<int:pk>/", views.MyJobDetailView.as_view(), name="my-job-detail"),
    path("projects/<int:project_id>/my/jobs/<int:pk>/start/", views.MyJobStartView.as_view(), name="my-job-start"),
    path("projects/<int:project_id>/my/jobs/<int:pk>/submit/", views.MyJobSubmitView.as_view(), name="my-job-submit"),
    path("projects/<int:project_id>/my/dashboard/", views.MyDashboardView.as_view(), name="my-dashboard"),
] + router.urls
