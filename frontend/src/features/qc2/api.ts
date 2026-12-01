import { apiClient } from '../../shared/api/client'
import type { UserBrief } from '../../shared/api/types'
import type { KpiLine } from '../anno/api'
import type { Job } from '../jobs/types'
import type { AuditSample, ErrorInput, SampleJob } from '../quality/types'

/** Đánh dấu của QC2 trên một frame mẫu (chưa kết luận job). */
export interface FrameMark {
  state: 'ok' | 'error'
  category: number | null
  category_name: string | null
  note: string
}

export interface Qc2SampleJob extends SampleJob {
  code: string
  cvat_stage: string
  cvat_state: string
  deadline: string | null
  is_overdue: boolean
  assigned_at: string | null
}

export interface Qc2Sample extends Omit<AuditSample, 'job'> {
  job: Qc2SampleJob
  frame_marks: Record<string, FrameMark>
}

export interface Qc2Audit {
  id: number
  batch: number
  batch_name: string
  dataset_name: string
  status: 'in_progress' | 'completed'
  sampling_rate: number
  scope: 'task' | 'job'
  auditor: UserBrief | null
  target: string
  conclusion: {
    judged: number
    rejected: number
    pending: number
    error_rate: number | null
    verdict: 'pass' | 'fail' | null
  }
  created_at: string
  completed_at: string | null
  sample_count: number
  passed: number
  rejected: number
  pending: number
  deadline: string | null
}

export interface Qc2Dashboard {
  kpi_today: KpiLine
  daily: { date: string; value: number }[]
  target: number
  current: {
    id: number
    task: string
    rate: number
    deadline: string | null
    total: number
    viewed: number
    ok: number
    error: number
  } | null
  pending_frames: number
  serious: { count: number; recent: string[]; total: number }
  open_audits: {
    total: number
    doing: number
    waiting: number
    items: { id: number; task: string; done: number; total: number }[]
  }
  jobs: (Job & { sample_id: number; audit_id: number })[]
}

const p = (orgId: number, path: string) => `/projects/${orgId}/${path}`

export const listMyAudits = async (orgId: number) => (await apiClient.get<Qc2Audit[]>(p(orgId, 'audits/'))).data
export const getAudit = async (orgId: number, id: number) =>
  (await apiClient.get<Qc2Audit>(p(orgId, `audits/${id}/`))).data
export const listAuditSamples = async (orgId: number, audit: number) =>
  (await apiClient.get<Qc2Sample[]>(p(orgId, 'audit-samples/'), { params: { audit } })).data
export const markFrame = async (
  orgId: number,
  sampleId: number,
  data: { frame: number; state: 'ok' | 'error' | 'none'; category?: number | null; note?: string },
) => (await apiClient.post<Qc2Sample>(p(orgId, `audit-samples/${sampleId}/mark/`), data)).data
export const passSample = async (orgId: number, sampleId: number) =>
  (await apiClient.post<Qc2Sample>(p(orgId, `audit-samples/${sampleId}/pass/`), { comment: '' })).data
export const rejectSample = async (
  orgId: number,
  sampleId: number,
  data: { errors: ErrorInput[]; comment: string; to: 'anno' | 'qc1' },
) => (await apiClient.post<Qc2Sample>(p(orgId, `audit-samples/${sampleId}/reject/`), data)).data
export const startSample = async (orgId: number, sampleId: number) =>
  (await apiClient.post<{ cvat_state: string; status: string }>(p(orgId, `audit-samples/${sampleId}/start/`))).data
export const getQc2Dashboard = async (orgId: number) =>
  (await apiClient.get<Qc2Dashboard>(p(orgId, 'qc2/dashboard/'))).data

/** Nhóm của một đợt audit: đã đóng / đang mở mà chưa chấm job nào / đang chấm dở. */
export function auditBucket(a: Qc2Audit): 'waiting' | 'doing' | 'closed' {
  if (a.status !== 'in_progress') return 'closed'
  return a.passed + a.rejected === 0 ? 'waiting' : 'doing'
}
