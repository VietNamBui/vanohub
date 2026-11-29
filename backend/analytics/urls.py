from django.urls import path

from . import views

P = "projects/<int:project_id>/"

urlpatterns = [
    path(f"{P}overview/", views.ProjectOverviewView.as_view(), name="project-overview"),
    path(f"{P}team-ranking/", views.TeamRankingView.as_view(), name="team-ranking"),
    path(f"{P}member-performance/", views.MemberPerformanceView.as_view(), name="member-performance"),
    path(f"{P}annotator/dashboard/", views.AnnotatorDashboardView.as_view(), name="annotator-dashboard"),
    path(f"{P}annotator/analytics/", views.AnnotatorAnalyticsView.as_view(), name="annotator-analytics"),
    path(f"{P}qc1-summary/", views.Qc1SummaryView.as_view(), name="qc1-summary"),
    path(f"{P}qc2-summary/", views.Qc2SummaryView.as_view(), name="qc2-summary"),
    path(f"{P}dashboard/", views.DashboardView.as_view(), name="dashboard"),
    path(f"{P}dashboard/analysis/", views.DashboardAnalysisView.as_view(), name="dashboard-analysis"),
    path(f"{P}quality/overview/", views.QualityOverviewView.as_view(), name="quality-overview"),
    path(f"{P}quality/people/", views.QualityPeopleView.as_view(), name="quality-people"),
    path(f"{P}members/<int:user_id>/detail/", views.MemberDetailView.as_view(), name="member-detail"),
]
