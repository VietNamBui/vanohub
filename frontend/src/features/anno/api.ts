import { apiClient } from '../../shared/api/client'
import type { UserBrief } from '../../shared/api/types'
import type { Job, JobDetail } from '../jobs/types'

/** Màn Anno tự tải lại ngầm sau chừng này (và khi quay lại tab) — sản lượng / số object đổi mỗi lần lưu trên CVAT. */
export const ANNO_REFRESH_MS = 30_000

/** Nhóm của job trong "Job của tôi": đang làm / đã nộp / cần sửa (bị QC1, QC2 trả về). */
export type JobBucket = 'doing' | 'submitted' | 'fix'

/**
 * Auto QC 2D (tool cvat-auto-qc) của một job — chỉ hỗ trợ Anno, không vào báo cáo.
 * state: '' chưa chạy · running đang kiểm · issues có lỗi / cảnh báo (đã trả lại) · passed sạch → QC1 ·
 * skipped không có rule áp dụng → QC1 · failed tool lỗi / quá giờ → QC1.
 */
export interface AutoQc {
  available: boolean
  enabled: boolean
  state: '' | 'running' | 'issues' | 'passed' | 'skipped' | 'failed'
  runs: number
  errors: number
  warnings: number
  started_at: string | null
  finished_at: string | null
  message: string
  can_toggle: boolean
  issues?: JobIssue[]
}

export interface MyJob extends Job {
  bucket: JobBucket
  auto_qc: AutoQc
}

export interface MyJobs {
  results: MyJob[]
  counts: { all: number; doing: number; submitted: number; fix: number; autoqc: number }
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
  auto_qc: AutoQc
}

export interface KpiLine {
  value: number
  target: number
  unit: string
  percent: number
}

export interface AnnoDashboard {
  unit: string
  kpi_today: KpiLine
  daily: { date: string; value: number }[]
  target: number
  /** Số lỗi sai: issue QC1 ghi trên CVAT vào job của mình (1 issue = 1 lỗi). */
  errors: {
    days: number
    total: number
    open: number
    resolved: number
    recent: {
      id: number
      job_id: number
      code: string
      frame: number
      message: string
      resolved: boolean
      created_at: string
    }[]
  }
  fpy: {
    weeks: {
      week: string
      value: number | null
      passed: number
      first_pass: number
      edge_only?: number
      edge_deviance?: number | null
    }[]
    value: number | null
    edge_deviance?: number | null
    passed: number
    first_pass: number
    edge_only?: number
    track_fpy?: {
      value: number | null
      edge_deviance: number | null
      passed_tracks: number
      denominator: number
      measured_jobs: number
    }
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
  /** Tốc độ của mình hôm nay (object / giờ làm thực tế); null = chưa kết nối ClickHouse. */
  speed: { per_hour: number | null; objects: number; hours: number; week_per_hour: number | null } | null
  held: {
    total: number
    fix: number
    doing: number
    jobs: {
      id: number
      code: string
      bucket: JobBucket
      deadline: string | null
      is_overdue: boolean
      status: string
    }[]
  }
}

const p = (orgId: number, path: string) => `/projects/${orgId}/my/${path}`

export const listMyJobs = async (orgId: number) => (await apiClient.get<MyJobs>(p(orgId, 'jobs/'))).data
export const getMyJob = async (orgId: number, jobId: number) =>
  (await apiClient.get<MyJobDetail>(p(orgId, `jobs/${jobId}/`))).data
/** "Mở CVAT": job new / bị trả về → in progress trên CVAT (CVAT không tự đổi khi mở). */
/** Anno bật / tắt Auto QC cho job của mình. */
export const setMyJobAutoQc = async (orgId: number, jobId: number, enabled: boolean) =>
  (await apiClient.post<AutoQc>(p(orgId, `jobs/${jobId}/auto-qc/`), { enabled })).data
export const startMyJob = async (orgId: number, jobId: number) =>
  (await apiClient.post<{ cvat_state: string; status: string }>(p(orgId, `jobs/${jobId}/start/`))).data
export const getAnnoDashboard = async (orgId: number) =>
  (await apiClient.get<AnnoDashboard>(p(orgId, 'dashboard/'))).data
