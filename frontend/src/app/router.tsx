import type { ReactNode } from 'react'
import { createBrowserRouter, Navigate } from 'react-router'
import AnnoDashboardPage from '../features/anno/AnnoDashboardPage'
import MyJobsPage from '../features/anno/MyJobsPage'
import LoginPage from '../features/auth/LoginPage'
import ProjectGuidesPage from '../features/guides/ProjectGuidesPage'
import RequireAuth from '../features/auth/RequireAuth'
import {
  AuditConfigPage,
  CvatIntegrationPage,
  ErrorRulesPage,
  GeneralPage,
  KpiPage,
} from '../features/config/ConfigPages'
import SettingsPage from '../features/config/SettingsPage'
import DashboardPage from '../features/dashboard/DashboardPage'
import {
  AuditDetailPage,
  AuditListPage,
  QualityOverviewPage,
  QualityPeoplePage,
} from '../features/quality/ops/QualityPages'
import DataJobsPage from '../features/data/pages/JobsPage'
import DataProjectsPage from '../features/data/pages/ProjectsPage'
import DataTasksPage from '../features/data/pages/TasksPage'
import MembersPage from '../features/people/pages/MembersPage'
import TeamBoardPage from '../features/people/pages/TeamBoardPage'
import HomeRedirect from '../features/projects/HomeRedirect'
import AnnouncementsPage from '../features/projects/pages/AnnouncementsPage'
import ProjectListPage from '../features/projects/pages/ProjectListPage'
import ProjectLayout from '../features/projects/ProjectLayout'
import { ProjectIndexRedirect, RequireCap } from '../features/projects/RequireCap'
import AuditStrategyPage from '../features/quality/qc2/AuditStrategyPage'
import Qc1DashboardPage from '../features/qc1/Qc1DashboardPage'
import Qc1QueuePage from '../features/qc1/Qc1QueuePage'
import Qc2AuditPage from '../features/qc2/Qc2AuditPage'
import Qc2AuditsPage from '../features/qc2/Qc2AuditsPage'
import Qc2DashboardPage from '../features/qc2/Qc2DashboardPage'
import MainLayout from '../layouts/MainLayout'
import StateView from '../shared/components/StateView'
import type { Capability } from '../shared/types/capabilities'

/** Route trong organization, kèm capability cần có (khớp với capability backend kiểm tra ở API tương ứng). */
const guarded = (path: string, cap: Capability | Capability[], element: ReactNode) => ({
  path,
  element: <RequireCap cap={cap}>{element}</RequireCap>,
})

/** Đường dẫn cũ (trước giao diện mới) → đường dẫn mới, để link / bookmark cũ vẫn mở được. */
const moved = (path: string, to: string) => ({ path, element: <Navigate to={`../${to}`} replace /> })

export const router = createBrowserRouter([
  { path: '/login', element: <LoginPage /> },
  {
    element: <RequireAuth />,
    children: [
      {
        path: '/',
        element: <MainLayout />,
        children: [
          { index: true, element: <HomeRedirect /> },
          { path: 'projects', element: <ProjectListPage /> },
        ],
      },
      {
        // Trong một Organization: khung giao diện mới (sidebar + thanh trên cùng) — thiết kế uxui.pdf.
        path: '/projects/:projectId',
        element: <ProjectLayout />,
        children: [
          { index: true, element: <ProjectIndexRedirect /> },
          guarded('dashboard', 'view_dashboard', <DashboardPage />),
          guarded('anno/dashboard', 'annotate', <AnnoDashboardPage />),
          guarded('anno/jobs', 'annotate', <MyJobsPage />),
          guarded('data/projects', 'view_jobs', <DataProjectsPage />),
          guarded('data/tasks', 'view_jobs', <DataTasksPage />),
          guarded('data/jobs', 'view_jobs', <DataJobsPage />),
          guarded('people/members', 'manage_team', <MembersPage />),
          guarded('people/teams', 'manage_team', <TeamBoardPage />),
          guarded('quality/overview', ['manage_audits', 'view_dashboard'], <QualityOverviewPage />),
          guarded('quality/people', ['manage_audits', 'view_dashboard'], <QualityPeoplePage />),
          guarded('quality/guidelines', 'manage_quality_catalog', <ProjectGuidesPage />),
          guarded('quality/audits', 'manage_audits', <AuditListPage />),
          guarded('quality/audits/:auditId', 'manage_audits', <AuditDetailPage />),
          guarded('qc2/strategy', 'manage_audits', <AuditStrategyPage />),
          guarded('qc2/dashboard', 'perform_audit', <Qc2DashboardPage />),
          guarded('qc2/audits', 'perform_audit', <Qc2AuditsPage />),
          guarded('qc2/audits/:auditId', 'perform_audit', <Qc2AuditPage />),
          guarded('qc1/dashboard', 'review_qc1', <Qc1DashboardPage />),
          guarded('qc1/queue', 'review_qc1', <Qc1QueuePage />),
          guarded('guidelines', 'view_guidelines', <ProjectGuidesPage />),
          guarded('announcements', 'view_project', <AnnouncementsPage />),
          guarded('config/general', 'manage_settings', <GeneralPage />),
          guarded('config/kpi', 'manage_settings', <KpiPage />),
          guarded('config/audit', 'manage_settings', <AuditConfigPage />),
          guarded('config/errors', 'manage_quality_catalog', <ErrorRulesPage />),
          guarded('config/cvat', 'manage_team', <CvatIntegrationPage />),
          guarded('settings', 'view_project', <SettingsPage />),
          moved('overview', 'dashboard'),
          moved('datasets', 'data/projects'),
          moved('batches', 'data/tasks'),
          moved('jobs', 'data/jobs'),
          moved('queue', 'dashboard'),
          moved('data/queue', 'dashboard'),
          moved('data/backlog', 'dashboard'),
          moved('teams', 'people/teams'),
          moved('teams/:teamId', 'people/teams'),
          moved('cvat-link', 'settings'),
          moved('audits', 'quality/audits'),
          moved('team-ranking', 'people/teams'),
          moved('qc2/work', 'qc2/audits'),
        ],
      },
    ],
  },
  { path: '*', element: <StateView kind="empty" title="Không tìm thấy trang" /> },
])
