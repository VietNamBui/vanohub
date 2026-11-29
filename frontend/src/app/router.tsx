import { Suspense, type ReactNode } from 'react'
import { createBrowserRouter, Navigate } from 'react-router'
import RequireAuth from '../features/auth/RequireAuth'
import HomeRedirect from '../features/projects/HomeRedirect'
import ProjectLayout from '../features/projects/ProjectLayout'
import { AnnotatorJobRedirect, ProjectIndexRedirect, RequireCap } from '../features/projects/RequireCap'
import MainLayout from '../layouts/MainLayout'
import StateView from '../shared/components/StateView'
import PageState from '../shared/components/ui/PageState'
import type { Capability } from '../shared/types/capabilities'
import {
  AccountSettingsPage,
  ActivityLogPage,
  AnnoDashboardPage,
  AnnouncementsPage,
  AnnotatorAnalyticsPage,
  AuditConfigPage,
  AuditDetailPage,
  AuditListPage,
  AuditStrategyPage,
  CvatIntegrationPage,
  CvatLinkPage,
  DashboardPage,
  DataJobsPage,
  DataProjectsPage,
  DataTasksPage,
  DeliveryPage,
  ErrorRulesPage,
  GeneralPage,
  GuidelinesPage,
  KpiPage,
  LoginPage,
  MembersPage,
  MyJobsPage,
  ProjectListPage,
  Qc1DashboardPage,
  Qc1QueuePage,
  Qc2AuditPage,
  Qc2AuditsPage,
  Qc2DashboardPage,
  QualityOverviewPage,
  QualityPeoplePage,
  SettingsPage,
  TeamBoardPage,
} from './lazyPages'

const page = (element: ReactNode) => <Suspense fallback={<PageState kind="loading" />}>{element}</Suspense>

/** Route trong organization, kèm capability cần có (khớp với capability backend kiểm tra ở API tương ứng). */
const guarded = (path: string, cap: Capability | Capability[], element: ReactNode) => ({
  path,
  element: <RequireCap cap={cap}>{page(element)}</RequireCap>,
})

/** Đường dẫn cũ (trước giao diện uxui.pdf) → đường dẫn mới, để bookmark & action_url thông báo vẫn mở được. */
const moved = (path: string, to: string) => ({ path, element: <Navigate to={`../${to}`} replace /> })

export const router = createBrowserRouter([
  { path: '/login', element: page(<LoginPage />) },
  {
    element: <RequireAuth />,
    children: [
      {
        path: '/',
        element: <MainLayout />,
        children: [
          { index: true, element: <HomeRedirect /> },
          { path: 'projects', element: page(<ProjectListPage />) },
          { path: 'cvat-link', element: page(<CvatLinkPage />) },
          { path: 'account/settings', element: page(<AccountSettingsPage />) },
        ],
      },
      {
        path: '/projects/:projectId',
        element: <ProjectLayout />,
        children: [
          { index: true, element: <ProjectIndexRedirect /> },
          guarded('dashboard', 'view_dashboard', <DashboardPage />),
          guarded('anno/dashboard', 'annotate_jobs', <AnnoDashboardPage />),
          guarded('anno/jobs', 'annotate_jobs', <MyJobsPage />),
          guarded('annotator/analytics', 'annotate_jobs', <AnnotatorAnalyticsPage />),
          guarded('data/projects', 'view_jobs', <DataProjectsPage />),
          guarded('data/tasks', 'view_jobs', <DataTasksPage />),
          guarded('data/jobs', 'view_jobs', <DataJobsPage />),
          guarded('delivery', 'manage_delivery', <DeliveryPage />),
          guarded('people/members', 'manage_team', <MembersPage />),
          guarded('people/teams', 'manage_team', <TeamBoardPage />),
          guarded('quality/overview', ['manage_audits', 'view_dashboard'], <QualityOverviewPage />),
          guarded('quality/people', ['manage_audits', 'view_dashboard'], <QualityPeoplePage />),
          guarded('quality/audits', 'manage_audits', <AuditListPage />),
          guarded('quality/audits/:auditId', 'manage_audits', <AuditDetailPage />),
          guarded('qc2/strategy', 'manage_audits', <AuditStrategyPage />),
          guarded('qc2/dashboard', 'perform_audit', <Qc2DashboardPage />),
          guarded('qc2/audits', 'perform_audit', <Qc2AuditsPage />),
          guarded('qc2/audits/:auditId', 'perform_audit', <Qc2AuditPage />),
          guarded('qc1/dashboard', 'perform_qc1', <Qc1DashboardPage />),
          guarded('qc1/queue', 'perform_qc1', <Qc1QueuePage />),
          guarded('guidelines', 'view_guidelines', <GuidelinesPage />),
          guarded('announcements', 'view_project', <AnnouncementsPage />),
          guarded('activity', 'view_activity', <ActivityLogPage />),
          guarded('config/general', 'manage_settings', <GeneralPage />),
          guarded('config/kpi', 'manage_settings', <KpiPage />),
          guarded('config/audit', 'manage_settings', <AuditConfigPage />),
          guarded('config/errors', 'manage_quality_catalog', <ErrorRulesPage />),
          guarded('config/cvat', 'manage_team', <CvatIntegrationPage />),
          guarded('settings', 'view_project', <SettingsPage />),
          guarded('account/settings', 'view_project', <AccountSettingsPage />),
          moved('overview', 'dashboard'),
          moved('datasets', 'data/projects'),
          moved('batches', 'data/tasks'),
          moved('jobs', 'data/jobs'),
          moved('queue', 'dashboard'),
          moved('data/queue', 'dashboard'),
          moved('data/backlog', 'dashboard'),
          moved('teams', 'people/teams'),
          moved('teams/:teamId', 'people/teams'),
          moved('team-ranking', 'people/teams'),
          moved('workload', 'people/teams'),
          moved('audits', 'quality/audits'),
          moved('qc2/work', 'qc2/audits'),
          moved('qc1/work', 'qc1/queue'),
          moved('annotator/dashboard', 'anno/dashboard'),
          moved('annotator/jobs', 'anno/jobs'),
          { path: 'annotator/jobs/:jobId', element: <AnnotatorJobRedirect /> },
          moved('annotator/rework', 'anno/jobs'),
          moved('error-categories', 'config/errors'),
          moved('cvat-link', 'settings?tab=cvat'),
        ],
      },
    ],
  },
  { path: '*', element: <StateView kind="empty" title="Không tìm thấy trang" /> },
])
