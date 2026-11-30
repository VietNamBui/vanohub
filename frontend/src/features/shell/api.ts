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
  | 'review_needed'
  | 'escalated'
  | 'deadline'
  | 'dispute'
  | 'qc_pass'
  | 'announcement'

export interface Alert {
  key: string
  notification_id?: number | null
  kind: AlertKind
  title: string
  subtitle: string
  at: string
  pinned?: boolean
  is_read?: boolean
  /** my_job = job của chính Anno (mở ở "Job của tôi"). */
  link: {
    type:
      | 'job'
      | 'task'
      | 'tasks'
      | 'deliver'
      | 'queue'
      | 'audit'
      | 'member'
      | 'cvat'
      | 'my_job'
      | 'qc1_job'
      | 'qc2_audit'
      | 'qc2_audits'
      | 'dashboard'
    id?: number | null
    task?: number | null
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

export const listAlerts = async (orgId: number, options?: { includeOps?: boolean }) =>
  (
    await apiClient.get<Alert[]>(`/projects/${orgId}/alerts/`, {
      params: options?.includeOps === false ? { include_ops: 0 } : undefined,
    })
  ).data

export const isAlertRead = (alert: Pick<Alert, 'key' | 'is_read'>, localRead: ReadonlySet<string>): boolean =>
  Boolean(alert.is_read) || localRead.has(alert.key)

export const parsePersistedNotificationId = (key: string): number | null => {
  if (!key.startsWith('notif:')) return null
  const id = Number(key.slice(6))
  return Number.isInteger(id) && id > 0 ? id : null
}

export function alertPath(alert: Alert): string {
  const link = alert.link
  switch (link.type) {
    case 'job':
      return link.task
        ? `data/jobs?task=${link.task}${link.id ? `&job=${link.id}` : ''}`
        : link.id
          ? `data/jobs?job=${link.id}`
          : 'data/jobs'
    case 'task':
      return link.id ? `data/jobs?task=${link.id}` : 'data/tasks'
    case 'tasks':
      return 'data/tasks'
    case 'deliver':
      return 'delivery'
    case 'queue':
      return link.tab === 'done' ? 'data/jobs?stage=done' : 'data/jobs?stage=qc2&status=unassigned'
    case 'audit':
      return link.id ? `quality/audits/${link.id}` : 'quality/audits'
    case 'cvat':
      return 'config/cvat'
    case 'member':
      return link.id ? `people/members?user=${link.id}` : 'people/members'
    case 'my_job':
      return link.id ? `anno/jobs?job=${link.id}` : 'anno/jobs'
    case 'qc1_job':
      return link.id ? `qc1/queue?job=${link.id}` : 'qc1/queue'
    case 'qc2_audit':
      return link.id ? `qc2/audits/${link.id}${link.sample ? `?sample=${link.sample}` : ''}` : 'qc2/audits'
    case 'qc2_audits':
      return 'qc2/audits'
    case 'dashboard':
    default:
      return 'dashboard'
  }
}

export const searchOrg = async (orgId: number, q: string) =>
  (await apiClient.get<SearchResult>(`/projects/${orgId}/search/`, { params: { q } })).data
