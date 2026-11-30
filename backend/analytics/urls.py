from django.urls import path

from . import views

P = "projects/<int:project_id>/"

urlpatterns = [
    path(f"{P}overview/", views.ProjectOverviewView.as_view(), name="project-overview"),
    path(f"{P}dashboard/", views.DashboardView.as_view(), name="dashboard"),
    path(f"{P}dashboard/analysis/", views.DashboardAnalysisView.as_view(), name="dashboard-analysis"),
    path(f"{P}quality/overview/", views.QualityOverviewView.as_view(), name="quality-overview"),
    path(f"{P}quality/people/", views.QualityPeopleView.as_view(), name="quality-people"),
    path(f"{P}members/<int:user_id>/detail/", views.MemberDetailView.as_view(), name="member-detail"),
]
