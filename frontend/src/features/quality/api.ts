import { apiClient } from '../../shared/api/client'
import { cleanParams, type Paginated } from '../../shared/api/types'
import type { Job } from '../jobs/types'
import type {
  AuditSample,
  ErrorCategory,
  JobIssue,
  JobIssueDisputeResult,
  JobIssueImportResult,
  JobIssueListParams,
  JobIssueRulePayload,
  Qc1JobTab,
  Qc1Scope,
} from './types'

const p = (projectId: number, path: string) => `/projects/${projectId}/${path}`

// --- Danh mục lỗi ---
export const listErrorCategories = async (projectId: number, stage?: 'qc1' | 'qc2') =>
  (await apiClient.get<ErrorCategory[]>(p(projectId, 'error-categories/'), { params: cleanParams({ stage }) })).data

// --- Mẫu audit (QC2) ---
export const listAuditSamples = async (
  projectId: number,
  params: { audit?: number; result?: string; mine?: boolean; open?: boolean } = {},
) =>
  (
    await apiClient.get<AuditSample[]>(p(projectId, 'audit-samples/'), {
      params: cleanParams({ ...params, mine: params.mine ? 1 : undefined, open: params.open ? 1 : undefined }),
    })
  ).data

// --- Level 1 QC (QC1) ---
export const listQc1Jobs = async (
  projectId: number,
  params: {
    scope?: Qc1Scope
    tab?: Qc1JobTab
    search?: string
    page?: number
    page_size?: number
    overdue?: boolean
    due_soon?: boolean
  } = {},
) =>
  (
    await apiClient.get<Paginated<Job>>(p(projectId, 'qc1/jobs/'), {
      params: cleanParams({
        scope: params.scope,
        tab: params.tab === 'all' ? undefined : params.tab,
        search: params.search,
        page: params.page,
        page_size: params.page_size,
        overdue: params.overdue ? 1 : undefined,
        due_soon: params.due_soon ? 1 : undefined,
      }),
    })
  ).data

// --- Job Issues (đồng bộ một chiều từ CVAT + vòng đời VanoHub) ---
export const listJobIssues = async (projectId: number, params: JobIssueListParams = {}) =>
  (
    await apiClient.get<Paginated<JobIssue>>(p(projectId, 'issues/'), {
      params: cleanParams({
        job: params.job,
        status: params.status,
        severity: params.severity,
        primary_category: params.primary_category,
        authority_status: params.authority_status,
        is_clarification:
          params.is_clarification !== undefined ? (params.is_clarification ? 1 : 0) : undefined,
        is_disputed: params.is_disputed !== undefined ? (params.is_disputed ? 1 : 0) : undefined,
        tampered: params.tampered !== undefined ? (params.tampered ? 1 : 0) : undefined,
        source_missing: params.source_missing !== undefined ? (params.source_missing ? 1 : 0) : undefined,
        page: params.page,
        page_size: params.page_size,
      }),
    })
  ).data

export const importJobIssues = async (projectId: number, jobId: number) =>
  (await apiClient.post<JobIssueImportResult>(p(projectId, 'issues/import/'), { job: jobId })).data

export const addressJobIssue = async (projectId: number, issueId: number, note = '') =>
  (await apiClient.post<JobIssue>(p(projectId, `issues/${issueId}/address/`), { note })).data

export const disputeJobIssue = async (projectId: number, issueId: number, reason: string) =>
  (await apiClient.post<JobIssueDisputeResult>(p(projectId, `issues/${issueId}/dispute/`), { reason })).data

export const resolveJobIssue = async (projectId: number, issueId: number, note = '') =>
  (await apiClient.post<JobIssue>(p(projectId, `issues/${issueId}/resolve/`), { note })).data

export const reopenJobIssue = async (projectId: number, issueId: number, note = '') =>
  (await apiClient.post<JobIssue>(p(projectId, `issues/${issueId}/reopen/`), { note })).data

export const ruleJobIssue = async (projectId: number, issueId: number, payload: JobIssueRulePayload) =>
  (await apiClient.post<JobIssue>(p(projectId, `issues/${issueId}/rule/`), payload)).data
