import { apiClient } from '../../shared/api/client'
import { cleanParams } from '../../shared/api/types'
import type { Job } from '../jobs/types'

export type TaskState = 'in_progress' | 'done' | 'overdue' | 'paused'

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
  /** Tốc độ Anno hôm nay: object / giờ làm thực tế (ClickHouse của CVAT). null = chưa kết nối ClickHouse. */
  speed_today: AnnoSpeed | null
  /** % thay đổi tốc độ so với hôm qua. */
  speed_change: number | null
  /** KPI cả team = số Anno × KPI cá nhân. */
  team_kpi: number
  kpi_person: number
  tasks: { id: number; name: string; done: number; total: number; deadline: string | null; state: TaskState }[]
  qc2_queue: Job[]
  qc2_queue_count: number
  overdue_jobs: Job[]
}

export type Metric = 'output' | 'errors' | 'quality'

export interface Analysis {
  metric: Metric
  days: number
  rows: {
    date?: string
    value?: number | null
    category?: string
    qc1?: number
    qc2?: number
    total?: number
    percent?: number | null
  }[]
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

export interface JobFpySummary {
  value: number | null
  edge_deviance: number | null
  fail_rate: number | null
  pass_plus_edge: number | null
  passed: number
  edge_only: number
  failed: number
  total: number
}

export interface TrackFpySummary {
  value: number | null
  edge_deviance: number | null
  fail_rate: number | null
  pass_plus_edge: number | null
  passed_tracks: number
  edge_tracks: number
  fail_tracks: number
  missing_tracks: number
  total_tracks: number
  denominator: number
  unmapped_issues: number
  unlinked_owner_issues: number
  measured_jobs: number
  total_decided_jobs: number
}

export interface FpyGroupRow {
  id: number
  name: string
  dataset_id?: number
  dataset_name?: string
  job_fpy: JobFpySummary
  track_fpy: TrackFpySummary
}

export interface QualityOverview {
  days: number
  summary: {
    qc1_return_rate: number | null
    audit_pass_rate: number | null
    qc1_miss_rate: number | null
    fpy: number | null
    job_fpy?: JobFpySummary
    track_fpy?: TrackFpySummary
    counts: { qc1_passed: number; qc1_returned: number; qc2_judged: number; qc2_rejected: number }
  }
  fpy_by_batch?: FpyGroupRow[]
  fpy_by_dataset?: FpyGroupRow[]
  daily: { date: string; qc1: number | null; qc2: number | null }[]
  severity: { critical: number; major: number; minor: number }
  targets: { fpy: number; qc1_return_max: number; qc2_pass_min: number; qc1_miss_max: number }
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
/** Khoảng tính bảng xếp hạng: hôm nay, 3 ngày, 7 ngày, 1 tháng (30 ngày) — tính cả hôm nay. */
export type LeaderboardDays = 1 | 3 | 7 | 30

export interface LeaderboardRow {
  /** Bằng object thì cùng hạng (1, 1, 3…). */
  rank: number
  user: { id: number; username: string; full_name: string }
  team: { id: number; name: string } | null
  objects: number
  /** % so với KPI Anno của khoảng (KPI / ngày × số ngày). */
  percent: number | null
}

export interface Leaderboard {
  days: LeaderboardDays
  /** Ngày bắt đầu khoảng (YYYY-MM-DD). */
  start: string
  /** KPI một Anno trong cả khoảng. */
  target: number
  /** Mọi Anno của organization + người khác có object trong khoảng, nhiều object trước. */
  rows: LeaderboardRow[]
}

export const getLeaderboard = async (orgId: number, days: LeaderboardDays) =>
  (await apiClient.get<Leaderboard>(p(orgId, 'dashboard/leaderboard/'), { params: { days } })).data
export const getAnalysis = async (orgId: number, metric: Metric, days: number) =>
  (await apiClient.get<Analysis>(p(orgId, 'dashboard/analysis/'), { params: { metric, days } })).data
export const getQualityOverview = async (orgId: number, f: QualityFilters) =>
  (await apiClient.get<QualityOverview>(p(orgId, 'quality/overview/'), { params: cleanParams({ ...f }) })).data
export const getQualityPeople = async (orgId: number, f: QualityFilters) =>
  (
    await apiClient.get<{ days: number; rows: PersonQuality[] }>(p(orgId, 'quality/people/'), {
      params: cleanParams({ ...f }),
    })
  ).data

export interface AnnoSpeed {
  objects: number
  hours: number
  /** null khi chưa có giờ làm. */
  per_hour: number | null
  by_user: { user: { id: number; full_name: string }; objects: number; hours: number; per_hour: number | null }[]
}
