import { apiClient } from '../../shared/api/client'

export type AlertKind =
  | 'overdue'
  | 'due_soon'
  | 'rework'
  | 'ready'
  | 'audit'
  | 'audit_fail'
  | 'overload'
  | 'new_task'
  | 'cvat_unlinked'
  | 'assigned'

export interface Alert {
  key: string
  kind: AlertKind
  title: string
  subtitle: string
  at: string
  /** my_job = job của chính Anno (mở ở "Job của tôi"). */
  link: {
    type: 'job' | 'task' | 'queue' | 'audit' | 'member' | 'cvat' | 'my_job' | 'qc1_job' | 'qc2_audit'
    id?: number
    task?: number
    tab?: string
    sample?: number
  }
}

export interface SearchResult {
  projects: { id: number; name: string }[]
  tasks: { id: number; name: string; dataset_name: string }[]
  /** path: trang mở job theo vai trò (Anno / QC1 / QC2) — chỉ có khi tìm trong job của mình. */
  jobs: { id: number; code: string; task: number; task_name: string; path?: string }[]
  members: { id: number; full_name: string; username: string }[]
}

export const listAlerts = async (orgId: number) => (await apiClient.get<Alert[]>(`/projects/${orgId}/alerts/`)).data

export const searchOrg = async (orgId: number, q: string) =>
  (await apiClient.get<SearchResult>(`/projects/${orgId}/search/`, { params: { q } })).data
