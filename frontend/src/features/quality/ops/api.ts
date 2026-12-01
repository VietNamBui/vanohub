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
}

export interface AuditDetail extends AuditRow {
  samples: {
    id: number
    job: number
    code: string
    task: number
    frames: number[]
    result: 'pending' | 'pass' | 'reject'
    reason: string
    auditor: UserBrief | null
  }[]
}

export interface CreateAuditInput {
  scope: 'task' | 'job'
  tasks?: number[]
  jobs?: number[]
  rate: number
  auditor: number
}

const p = (orgId: number, path: string) => `/projects/${orgId}/${path}`

export const listAudits = async (orgId: number, f: QualityFilters) =>
  (await apiClient.get<AuditRow[]>(p(orgId, 'audits/'), { params: cleanParams({ ...f }) })).data
export const getAudit = async (orgId: number, id: number) =>
  (await apiClient.get<AuditDetail>(p(orgId, `audits/${id}/`))).data
export const createAudit = async (orgId: number, input: CreateAuditInput) =>
  (await apiClient.post<AuditRow[]>(p(orgId, 'audits/'), input)).data
export const reopenAudit = async (orgId: number, id: number) =>
  (await apiClient.post<AuditRow>(p(orgId, `audits/${id}/reopen/`))).data
export const raiseAuditRate = async (orgId: number, id: number) =>
  (await apiClient.post<AuditRow>(p(orgId, `audits/${id}/raise-rate/`))).data
