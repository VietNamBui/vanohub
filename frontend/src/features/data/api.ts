import { apiClient } from '../../shared/api/client'
import { cleanParams, type Paginated } from '../../shared/api/types'
import type { Job, JobDetail } from '../jobs/types'
import type { AutoAssignPayload, AutoAssignResult, Candidates, DataProject, DataTask } from './types'

const p = (orgId: number, path: string) => `/projects/${orgId}/${path}`

// ---- Project (CVAT project)
export const listDataProjects = async (orgId: number) =>
  (await apiClient.get<DataProject[]>(p(orgId, 'datasets/'))).data

export const updateDataProject = async (
  orgId: number,
  datasetId: number,
  data: Partial<Pick<DataProject, 'deadline' | 'sampling_rate_override' | 'description'>>,
) => (await apiClient.patch<DataProject>(p(orgId, `datasets/${datasetId}/`), data)).data

// ---- Task (CVAT task)
export const listDataTasks = async (orgId: number, dataset?: number | null) =>
  (await apiClient.get<DataTask[]>(p(orgId, 'batches/'), { params: cleanParams({ dataset }) })).data

export const getDataTask = async (orgId: number, taskId: number) =>
  (await apiClient.get<DataTask>(p(orgId, `batches/${taskId}/`))).data

export const updateDataTask = async (
  orgId: number,
  taskId: number,
  data: Partial<Pick<DataTask, 'deadline' | 'team' | 'auto_lock_overdue' | 'priority' | 'assigned_at'>>,
) => (await apiClient.patch<DataTask>(p(orgId, `batches/${taskId}/`), data)).data

export const confirmBatchQc2 = async (orgId: number, batchId: number, note = '') =>
  (await apiClient.post<DataTask>(p(orgId, `batches/${batchId}/confirm-qc2/`), { note })).data

// ---- Job
/** pipeline: một ô của Data Queue (vd. "anno_waiting") — lọc job trên mọi task. */
export const listTaskJobs = async (orgId: number, params: { batch?: number; cvat_state?: string; pipeline?: string; page?: number; page_size?: number }) =>
  (await apiClient.get<Paginated<Job>>(p(orgId, 'jobs/'), { params: cleanParams({ page_size: 500, ...params }) })).data

export const getJob = async (orgId: number, jobId: number) =>
  (await apiClient.get<JobDetail>(p(orgId, `jobs/${jobId}/`))).data

export const bulkAssign = async (orgId: number, ids: number[], data: { annotator?: number | null; qc1_reviewer?: number | null }) =>
  (await apiClient.post<{ updated: number }>(p(orgId, 'jobs/bulk-assign/'), { ids, ...data })).data

export const autoAssignJobs = async (orgId: number, payload: AutoAssignPayload) =>
  (await apiClient.post<AutoAssignResult>(p(orgId, 'jobs/auto-assign/'), payload)).data

export const setJobDeadline = async (orgId: number, jobId: number, deadline: string | null) =>
  (await apiClient.post<JobDetail>(p(orgId, `jobs/${jobId}/deadline/`), { deadline })).data

export const getCandidates = async (orgId: number) =>
  (await apiClient.get<Candidates>(p(orgId, 'jobs/assignee-candidates/'))).data

// ---- Hàng đợi
export const listQc2Queue = async (orgId: number) => (await apiClient.get<Job[]>(p(orgId, 'jobs/qc2-queue/'))).data

export const listReadyJobs = async (orgId: number) =>
  (await apiClient.get<Paginated<Job>>(p(orgId, 'jobs/'), { params: { status: 'approved', page_size: 500, ordering: 'deadline' } })).data

export const assignQc2 = async (orgId: number, jobId: number, auditor: number) =>
  (await apiClient.post<JobDetail>(p(orgId, `jobs/${jobId}/assign-qc2/`), { auditor })).data

export const deliverJobs = async (orgId: number, ids: number[]) =>
  (await apiClient.post<{ delivered: number }>(p(orgId, 'jobs/deliver/'), { ids })).data
