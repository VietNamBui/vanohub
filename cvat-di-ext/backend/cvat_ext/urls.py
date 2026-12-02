# SPDX-License-Identifier: MIT
# pyright: reportMissingImports=false, reportMissingModuleSource=false

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from cvat_ext.views import (
    DefectAnalyticsView,
    DefectExplorerView,
    ExecutiveQcSummaryView,
    IssueCitePrecedentView,
    IssueQcTransitionView,
    IssueTaxonomyView,
    JobAutoDetectDefectsView,
    JobBulkIssueCreateView,
    JobBulkIssueQcTransitionView,
    JobCustomToolCallbackView,
    JobCustomToolExecuteView,
    JobDefectMatrixThresholdsView,
    JobDefectMatrixView,
    JobIssueClearView,
    JobIssueOutcomesView,
    JobPreQcIngestView,
    JobQcEventsView,
    JobQcRosterView,
    JobQcStageTransitionView,
    JobQuality3DView,
    JobSnapshotsView,
    JobTier1PatchesView,
    PrecedentsView,
    QcActivityAnalyticsView,
    QcIntegrationsConfigView,
    QcSamplingStatusView,
    TaskQcJobsSummaryView,
    ThreeWayDiffAnalyticsView,
)

try:
    from django.urls import include, path, re_path
except ImportError:
    include: Any = None
    path: Any = None
    re_path: Any = None

urlpatterns: list[Any] = [
    re_path(r"^api/server/issue-taxonomy/?$", IssueTaxonomyView.as_view(), name="cvat-ext-issue-taxonomy"),
    re_path(r"^api/server/defect-analytics/?$", DefectAnalyticsView.as_view(), name="cvat-ext-defect-analytics"),
    re_path(r"^api/server/defect-explorer/?$", DefectExplorerView.as_view(), name="cvat-ext-defect-explorer"),
    re_path(
        r"^api/server/qc-dashboard-summary/?$",
        ExecutiveQcSummaryView.as_view(),
        name="cvat-ext-executive-qc-summary",
    ),
    re_path(
        r"^api/server/qc-activity-analytics/?$",
        QcActivityAnalyticsView.as_view(),
        name="cvat-ext-qc-activity-analytics",
    ),
    re_path(
        r"^api/server/precedents/?$",
        PrecedentsView.as_view(),
        name="cvat-ext-precedents",
    ),
    re_path(
        r"^api/server/three-way-analytics/?$",
        ThreeWayDiffAnalyticsView.as_view(),
        name="cvat-ext-three-way-analytics",
    ),
    re_path(
        r"^api/issues/(?P<issue_id>\d+)/cite-precedent/?$",
        IssueCitePrecedentView.as_view(),
        name="cvat-ext-issue-cite-precedent",
    ),
    re_path(
        r"^api/server/qc-sampling-status/?$",
        QcSamplingStatusView.as_view(),
        name="cvat-ext-server-qc-sampling-status",
    ),
    re_path(
        r"^api/jobs/(?P<job_id>\d+)/qc-sampling-status/?$",
        QcSamplingStatusView.as_view(),
        name="cvat-ext-job-qc-sampling-status",
    ),
    re_path(
        r"^api/issues/(?P<issue_id>\d+)/qc-transition/?$",
        IssueQcTransitionView.as_view(),
        name="cvat-ext-issue-qc-transition",
    ),
    re_path(
        r"^api/jobs/(?P<job_id>\d+)/defect-matrix/?$",
        JobDefectMatrixView.as_view(),
        name="cvat-ext-job-defect-matrix",
    ),
    re_path(
        r"^api/jobs/(?P<job_id>\d+)/defect-matrix/thresholds/?$",
        JobDefectMatrixThresholdsView.as_view(),
        name="cvat-ext-job-defect-matrix-thresholds",
    ),
    re_path(
        r"^api/jobs/(?P<job_id>\d+)/auto-detect-defects/?$",
        JobAutoDetectDefectsView.as_view(),
        name="cvat-ext-job-auto-detect-defects",
    ),
    re_path(
        r"^api/jobs/(?P<job_id>\d+)/preqc-ingest/?$",
        JobPreQcIngestView.as_view(),
        name="cvat-ext-job-preqc-ingest",
    ),
    re_path(
        r"^api/jobs/(?P<job_id>\d+)/snapshots/?$",
        JobSnapshotsView.as_view(),
        name="cvat-ext-job-snapshots",
    ),
    re_path(
        r"^api/jobs/(?P<job_id>\d+)/issue-outcomes/?$",
        JobIssueOutcomesView.as_view(),
        name="cvat-ext-job-issue-outcomes",
    ),
    re_path(
        r"^api/jobs/(?P<job_id>\d+)/qc-events/?$",
        JobQcEventsView.as_view(),
        name="cvat-ext-job-qc-events",
    ),
    re_path(
        r"^api/jobs/(?P<job_id>\d+)/qc-roster/?$",
        JobQcRosterView.as_view(),
        name="cvat-ext-job-qc-roster",
    ),
    re_path(
        r"^api/jobs/(?P<job_id>\d+)/qc-stage-transition/?$",
        JobQcStageTransitionView.as_view(),
        name="cvat-ext-job-qc-stage-transition",
    ),
    re_path(
        r"^api/jobs/(?P<job_id>\d+)/issues/bulk-create/?$",
        JobBulkIssueCreateView.as_view(),
        name="cvat-ext-job-bulk-issue-create",
    ),
    re_path(
        r"^api/jobs/(?P<job_id>\d+)/issues/bulk-qc-transition/?$",
        JobBulkIssueQcTransitionView.as_view(),
        name="cvat-ext-job-bulk-qc-transition",
    ),
    re_path(
        r"^api/jobs/(?P<job_id>\d+)/issues/clear/?$",
        JobIssueClearView.as_view(),
        name="cvat-ext-job-issues-clear",
    ),
    re_path(
        r"^api/jobs/(?P<job_id>\d+)/quality-3d/?$",
        JobQuality3DView.as_view(),
        name="cvat-ext-job-quality-3d",
    ),
    re_path(
        r"^api/jobs/(?P<job_id>\d+)/tier1-patches/?$",
        JobTier1PatchesView.as_view(),
        name="cvat-ext-job-tier1-patches",
    ),
    re_path(
        r"^api/server/qc-integrations/?$",
        QcIntegrationsConfigView.as_view(),
        name="cvat-ext-qc-integrations",
    ),
    re_path(
        r"^api/jobs/(?P<job_id>\d+)/tools/callback/?$",
        JobCustomToolCallbackView.as_view(),
        name="cvat-ext-job-custom-tool-callback",
    ),
    re_path(
        r"^api/jobs/(?P<job_id>\d+)/tools/(?P<tool_id>[A-Za-z0-9_-]+)/execute/?$",
        JobCustomToolExecuteView.as_view(),
        name="cvat-ext-job-custom-tool-execute",
    ),
    re_path(
        r"^api/tasks/(?P<task_id>\d+)/qc-jobs-summary/?$",
        TaskQcJobsSummaryView.as_view(),
        name="cvat-ext-task-qc-jobs-summary",
    ),
    path("", include("cvat.urls")),
]
