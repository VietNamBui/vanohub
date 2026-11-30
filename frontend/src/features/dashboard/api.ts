import { apiClient } from '../../shared/api/client'
import { cleanParams } from '../../shared/api/types'
import type { Job } from '../jobs/types'
import type { Cl12Reason, Metric as SpecMetric } from '../projects/types'

export type TaskState = 'in_progress' | 'done' | 'overdue' | 'paused'

export interface DashboardAlerts {
  dead_outbox_count: number
  overdue_datasets: number
  is_project_overdue: boolean
}

export interface QualityStripGate {
  status: string
  reasons?: Cl12Reason[]
  open_critical_errors: number
  quality_cl: number | null
  defect_error_rate: number | null
  measured_samples?: number
  total_decided_samples?: number
  coverage_pct?: number | null
}

export interface QualityStrip {
  quality_gate: QualityStripGate
  quality_cl: SpecMetric
  defect_error_rate: SpecMetric
  edge_rate: SpecMetric
  full_flow_fpy: SpecMetric & { passed?: number; total?: number }
  avg_rework_rounds: SpecMetric
  avg_rework_hours: SpecMetric & { median_hours?: number | null; count?: number }
  kpi_compliance_rate?: SpecMetric & { passed?: number; total?: number }
  under_threshold_rate?: SpecMetric & { count?: number; total?: number }
  end_to_end_cycle_hours?: SpecMetric & { mean_hours?: number | null; count?: number }
  recent_completion_rate?: SpecMetric
}

export interface Dashboard {
  jobs_done: number
  jobs_total: number
  done_today: number
  overdue: number
  overdue_today: number
  /** Số object Anno nộp hôm nay. */
  output_today: number
  /** % thay đổi so với hôm qua (null nếu hôm qua = 0). */
  output_change: number | null
  /** KPI cả team = số Anno × KPI cá nhân. */
  team_kpi: number
  kpi_person: number
  tasks: { id: number; name: string; done: number; total: number; deadline: string | null; state: TaskState }[]
  qc2_queue: Job[]
  qc2_queue_count: number
  overdue_jobs: Job[]
  alerts?: DashboardAlerts
  quality_strip?: QualityStrip
}

export type Metric = 'output' | 'errors' | 'quality'

export interface Analysis {
  metric: Metric
  days: number
  rows: { date?: string; value?: number | null; category?: string; qc1?: number; qc2?: number; total?: number; percent?: number | null }[]
  kpi?: number
  total?: number
  insight: string | null
}

export interface QualityFilters {
  project?: number | null
  task?: number | null
  team?: number | null
  days: number
}

export interface QualityOverview {
  days: number
  summary: {
    qc1_return_rate: number | null
    audit_pass_rate: number | null
    qc1_miss_rate: number | null
    fpy: number | null
    counts: { qc1_passed: number; qc1_returned: number; qc2_judged: number; qc2_rejected: number }
  }
  daily: { date: string; qc1: number | null; qc2: number | null }[]
  severity: { critical: number; major: number; minor: number }
  targets: { fpy: number; qc1_return_max: number; qc2_pass_min: number; qc1_miss_max: number }
  quality_strip?: QualityStrip
}

export interface PersonQuality {
  user: { id: number; username: string; full_name: string }
  position: 'anno' | 'qc1'
  rate: number
  top_error: string | null
  trend: 'up' | 'down' | 'stable'
}

const p = (orgId: number, path: string) => `/projects/${orgId}/${path}`

export const getDashboard = async (orgId: number) => (await apiClient.get<Dashboard>(p(orgId, 'dashboard/'))).data
export const getAnalysis = async (orgId: number, metric: Metric, days: number) =>
  (await apiClient.get<Analysis>(p(orgId, 'dashboard/analysis/'), { params: { metric, days } })).data
export const getQualityOverview = async (orgId: number, f: QualityFilters) =>
  (await apiClient.get<QualityOverview>(p(orgId, 'quality/overview/'), { params: cleanParams({ ...f }) })).data
export const getQualityPeople = async (orgId: number, f: QualityFilters) =>
  (await apiClient.get<{ days: number; rows: PersonQuality[] }>(p(orgId, 'quality/people/'), { params: cleanParams({ ...f }) })).data
