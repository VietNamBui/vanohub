import { lazy } from 'react'

export const AccountSettingsPage = lazy(() => import('../features/accounts/AccountSettingsPage'))
export const ActivityLogPage = lazy(() => import('../features/projects/pages/ActivityLogPage'))
export const AnnotatorAnalyticsPage = lazy(() => import('../features/analytics/AnnotatorAnalyticsPage'))
export const LoginPage = lazy(() => import('../features/auth/LoginPage'))
export const CvatLinkPage = lazy(() => import('../features/cvat/pages/CvatLinkPage'))

export const DashboardPage = lazy(() => import('../features/dashboard/DashboardPage'))
export const AnnoDashboardPage = lazy(() => import('../features/anno/AnnoDashboardPage'))
export const MyJobsPage = lazy(() => import('../features/anno/MyJobsPage'))
export const DataProjectsPage = lazy(() => import('../features/data/pages/ProjectsPage'))
export const DataTasksPage = lazy(() => import('../features/data/pages/TasksPage'))
export const DataJobsPage = lazy(() => import('../features/data/pages/JobsPage'))
export const MembersPage = lazy(() => import('../features/people/pages/MembersPage'))
export const TeamBoardPage = lazy(() => import('../features/people/pages/TeamBoardPage'))

export const QualityOverviewPage = lazy(() =>
  import('../features/quality/ops/QualityPages').then((m) => ({ default: m.QualityOverviewPage })),
)
export const QualityPeoplePage = lazy(() =>
  import('../features/quality/ops/QualityPages').then((m) => ({ default: m.QualityPeoplePage })),
)
export const AuditListPage = lazy(() =>
  import('../features/quality/ops/QualityPages').then((m) => ({ default: m.AuditListPage })),
)
export const AuditDetailPage = lazy(() =>
  import('../features/quality/ops/QualityPages').then((m) => ({ default: m.AuditDetailPage })),
)

export const AuditStrategyPage = lazy(() => import('../features/quality/qc2/AuditStrategyPage'))
export const Qc2DashboardPage = lazy(() => import('../features/qc2/Qc2DashboardPage'))
export const Qc2AuditsPage = lazy(() => import('../features/qc2/Qc2AuditsPage'))
export const Qc2AuditPage = lazy(() => import('../features/qc2/Qc2AuditPage'))
export const Qc1DashboardPage = lazy(() => import('../features/qc1/Qc1DashboardPage'))
export const Qc1QueuePage = lazy(() => import('../features/qc1/Qc1QueuePage'))

export const GuidelinesPage = lazy(() => import('../features/guides/GuidelinesPage'))
export const AnnouncementsPage = lazy(() => import('../features/projects/pages/AnnouncementsPage'))
export const DeliveryPage = lazy(() => import('../features/projects/pages/DeliveryPage'))
export const ProjectListPage = lazy(() => import('../features/projects/pages/ProjectListPage'))

export const GeneralPage = lazy(() =>
  import('../features/config/ConfigPages').then((m) => ({ default: m.GeneralPage })),
)
export const KpiPage = lazy(() =>
  import('../features/config/ConfigPages').then((m) => ({ default: m.KpiPage })),
)
export const AuditConfigPage = lazy(() =>
  import('../features/config/ConfigPages').then((m) => ({ default: m.AuditConfigPage })),
)
export const ErrorRulesPage = lazy(() =>
  import('../features/config/ConfigPages').then((m) => ({ default: m.ErrorRulesPage })),
)
export const CvatIntegrationPage = lazy(() =>
  import('../features/config/ConfigPages').then((m) => ({ default: m.CvatIntegrationPage })),
)
export const SettingsPage = lazy(() => import('../features/config/SettingsPage'))
