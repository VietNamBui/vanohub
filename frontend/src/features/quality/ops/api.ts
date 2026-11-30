import { apiClient } from '../../../shared/api/client'
import { cleanParams, type UserBrief } from '../../../shared/api/types'
import type { QualityFilters } from '../../dashboard/api'

export interface AuditRow {
  id: number
  batch: number
  batch_name: string
  dataset_name: string
  status: 'in_progress' | 'completed'
  sampling_rate: number
  scope: 'task' | 'job'
  auditor: UserBrief | null
  target: string
  conclusion: { judged: number; rejected: number; pending: number; error_rate: number | null; verdict: 'pass' | 'fail' | null }
  created_at: string
  completed_at: string | null
  sample_count: number
}

export interface AuditDetail extends AuditRow {
  samples: { id: number; job: number; code: string; task: number; frames: number[]; result: 'pending' | 'pass' | 'reject'; reason: string; auditor: UserBrief | null }[]
}

const p = (orgId: number, path: string) => `/projects/${orgId}/${path}`

export const listAudits = async (orgId: number, f: QualityFilters) =>
  (await apiClient.get<AuditRow[]>(p(orgId, 'audits/'), { params: cleanParams({ ...f }) })).data
export const getAudit = async (orgId: number, id: number) => (await apiClient.get<AuditDetail>(p(orgId, `audits/${id}/`))).data
