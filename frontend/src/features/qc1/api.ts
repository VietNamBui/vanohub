import { apiClient } from '../../shared/api/client'
import type { UserBrief } from '../../shared/api/types'
import type { JobIssue, KpiLine } from '../anno/api'
import type { Job, JobDetail } from '../jobs/types'

/** Nhóm trong Hàng đợi QC1: chờ kiểm / đang kiểm / cần kiểm lại / đã xử lý. */
export type Qc1Bucket = 'waiting' | 'doing' | 'recheck' | 'done'

export interface Qc1Job extends Job {
  bucket: Qc1Bucket
}

export interface Qc1Jobs {
  results: Qc1Job[]
  counts: Record<'all' | Qc1Bucket, number>
}

export interface Qc1JobDetail extends JobDetail {
  bucket: Qc1Bucket | null
  last_return: {
    stage: 'QC1' | 'QC2'
    by: UserBrief | null
    at: string
    note: string
    to?: 'qc1'
    issues?: JobIssue[]
  } | null
}

export interface Qc1Dashboard {
  kpi_today: KpiLine
  daily: { date: string; value: number }[]
  target: number
  today: { first: number; recheck: number; waiting: number }
  on_time: {
    weeks: { week: string; value: number | null; total: number; on_time: number }[]
    value: number | null
    on_time: number
    total: number
    week: string
    delta: number | null
  }
  missed: { value: number | null; missed: number; judged: number; jobs: number; recent: ('pass' | 'reject')[] }
  queue: {
    total: number
    recheck: number
    overdue: number
    jobs: { id: number; code: string; deadline: string | null; is_overdue: boolean; recheck: boolean }[]
  }
}

const p = (orgId: number, path: string) => `/projects/${orgId}/qc1/${path}`

export const listQc1Jobs = async (orgId: number) => (await apiClient.get<Qc1Jobs>(p(orgId, 'jobs/'))).data
export const getQc1Job = async (orgId: number, id: number) =>
  (await apiClient.get<Qc1JobDetail>(p(orgId, `jobs/${id}/`))).data
export const passQc1Job = async (orgId: number, id: number) =>
  (await apiClient.post<Qc1JobDetail>(p(orgId, `jobs/${id}/pass/`))).data
export const returnQc1Job = async (
  orgId: number,
  id: number,
  data: { category: number; description: string; location: string },
) => (await apiClient.post<Qc1JobDetail>(p(orgId, `jobs/${id}/return/`), data)).data
export const startQc1Job = async (orgId: number, id: number) =>
  (await apiClient.post<{ cvat_state: string; status: string }>(p(orgId, `jobs/${id}/start/`))).data
export const getQc1Dashboard = async (orgId: number) => (await apiClient.get<Qc1Dashboard>(p(orgId, 'dashboard/'))).data
