from django.urls import path
from rest_framework.routers import SimpleRouter

from . import qc2_views, views

P = r"projects/(?P<project_id>\d+)"

router = SimpleRouter()
router.register(f"{P}/error-categories", views.ErrorCategoryViewSet, basename="error-category")
router.register(f"{P}/audits", views.AuditViewSet, basename="audit")
router.register(f"{P}/audit-samples", views.AuditSampleViewSet, basename="audit-sample")

urlpatterns = [
    path("projects/<int:project_id>/audit-strategy/", views.AuditStrategyView.as_view(), name="audit-strategy"),
    path("projects/<int:project_id>/qc2/dashboard/", qc2_views.Qc2DashboardView.as_view(), name="qc2-dashboard"),
] + router.urls
