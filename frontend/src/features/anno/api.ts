import { apiClient } from '../../shared/api/client'
import type { UserBrief } from '../../shared/api/types'
import type { Job, JobDetail } from '../jobs/types'

/** Màn Anno tự tải lại ngầm sau chừng này (và khi quay lại tab) — sản lượng / số object đổi mỗi lần lưu trên CVAT. */
export const ANNO_REFRESH_MS = 30_000

/** Nhóm của job trong "Job của tôi": đang làm / đã nộp / cần sửa (bị QC1, QC2 trả về). */
export type JobBucket = 'doing' | 'submitted' | 'fix'

export interface MyJob extends Job {
  bucket: JobBucket
}

export interface MyJobs {
  results: MyJob[]
  counts: { all: number; doing: number; submitted: number; fix: number }
}

export interface LastReturn {
  stage: 'QC1' | 'QC2'
  by: UserBrief | null
  at: string
  note: string
  /** Issue QC ghi trên CVAT vào job này (chưa sửa trước, rồi theo frame). */
  issues: JobIssue[]
}

export interface JobIssue {
  id: number
  frame: number
  message: string
  resolved: boolean
  created_at: string
  by: string | null
}

export interface MyJobDetail extends JobDetail {
  bucket: JobBucket
  last_return: LastReturn | null
}

export interface KpiLine {
  value: number
  target: number | null
  unit: string
  percent: number | null
}

export interface AnnoDashboard {
  unit: string
  kpi_today: KpiLine
  daily: { date: string; value: number }[]
  target: number | null
  /** Số lỗi sai: issue QC1 ghi trên CVAT vào job của mình (1 issue = 1 lỗi). */
  errors: {
    days: number; total: number; open: number; resolved: number
    recent: { id: number; job_id: number; code: string; frame: number; message: string; resolved: boolean; created_at: string }[]
  }
  fpy: {
    weeks: { week: string; value: number | null; passed: number; total?: number; first_pass: number }[]
    value: number | null
    passed: number
    total?: number
    first_pass: number
    week: string
    delta: number | null
  }
  on_time: {
    weeks: { week: string; on_time: number; late: number }[]
    on_time: number
    total: number
    value: number | null
    best_week: string | null
  }
  held: {
    total: number
    fix: number
    doing: number
    jobs: { id: number; code: string; bucket: JobBucket; deadline: string | null; is_overdue: boolean; status: string }[]
  }
}

const p = (orgId: number, path: string) => `/projects/${orgId}/my/${path}`

export const listMyJobs = async (orgId: number) => (await apiClient.get<MyJobs>(p(orgId, 'jobs/'))).data
export const getMyJob = async (orgId: number, jobId: number) => (await apiClient.get<MyJobDetail>(p(orgId, `jobs/${jobId}/`))).data
/** "Mở CVAT": job new / bị trả về → in progress trên CVAT (CVAT không tự đổi khi mở). */
export const startMyJob = async (orgId: number, jobId: number) =>
  (await apiClient.post<{ cvat_state: string; status: string }>(p(orgId, `jobs/${jobId}/start/`))).data
export const getAnnoDashboard = async (orgId: number) => (await apiClient.get<AnnoDashboard>(p(orgId, 'dashboard/'))).data
