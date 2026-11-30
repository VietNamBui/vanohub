import { apiClient } from '../../shared/api/client'
import { cleanParams, type Paginated, type UserBrief } from '../../shared/api/types'
import type {
  ActivityLog,
  Batch,
  CreatedMember,
  CreateMemberInput,
  CvatStatus,
  Delivery,
  DeliveryCandidate,
  Guideline,
  Member,
  MemberCredential,
  NotificationFeed,
  PermissionMatrix,
  ProjectDetail,
  ProjectOverview,
  ProjectSettings,
  ProjectSettingsUpdateInput,
  ProjectSummary,
  ProjectWriteInput,
  ProjectsSyncResult,
  ProjectSyncResult,
} from './types'

const p = (projectId: number, path: string) => `/projects/${projectId}/${path}`

export const listProjects = async () => (await apiClient.get<ProjectSummary[]>('/projects/')).data
export const getProject = async (id: number) => (await apiClient.get<ProjectDetail>(`/projects/${id}/`)).data
export const createProject = async (data: ProjectWriteInput) =>
  (await apiClient.post<ProjectDetail>('/projects/', data)).data
export const updateProject = async (id: number, data: Partial<ProjectWriteInput>) =>
  (await apiClient.patch<ProjectDetail>(`/projects/${id}/`, data)).data

// --- Cấu hình & thành viên ---
export const getSettings = async (id: number) => (await apiClient.get<ProjectSettings>(p(id, 'settings/'))).data
export const updateSettings = async (id: number, data: ProjectSettingsUpdateInput) =>
  (await apiClient.patch<ProjectSettings>(p(id, 'settings/'), data)).data
export const listMembers = async (id: number, role?: string) =>
  (await apiClient.get<Member[]>(p(id, 'members/'), { params: cleanParams({ role }) })).data
export const getPermissionMatrix = async (id: number) =>
  (await apiClient.get<PermissionMatrix>(p(id, 'permission-matrix/'))).data

// --- Task (Batch model) ---
export const confirmBatchQc2 = async (projectId: number, batchId: number, note = '') =>
  (await apiClient.post<Batch>(p(projectId, `batches/${batchId}/confirm-qc2/`), { note })).data

// --- Đồng bộ CVAT (Organization → Project → Task → Job) ---
export const syncProjectWithCvat = async (id: number, countObjects = false) =>
  (await apiClient.post<ProjectSyncResult>(p(id, 'cvat-sync/'), { count_objects: countObjects }, { timeout: 120_000 })).data
export const syncOrganizationsFromCvat = async () =>
  (await apiClient.post<ProjectsSyncResult>('/cvat/sync-organizations/', {}, { timeout: 120_000 })).data

// --- Bàn giao (Hybrid giữ để kiểm tra) ---
export const listDeliveries = async (id: number) => (await apiClient.get<Delivery[]>(p(id, 'deliveries/'))).data
export const listDeliveryCandidates = async (id: number) =>
  (await apiClient.get<DeliveryCandidate[]>(p(id, 'deliveries/candidates/'))).data
export const createDelivery = async (
  id: number,
  data: {
    batch: number
    recipient: string
    output_path: string
    note?: string
    client_feedback?: string
    cl12_override_reason?: string
  },
) => (await apiClient.post<Delivery>(p(id, 'deliveries/'), data)).data
export const updateDelivery = async (
  id: number,
  deliveryId: number,
  data: { recipient?: string; output_path?: string; note?: string; client_feedback?: string },
) => (await apiClient.patch<Delivery>(p(id, `deliveries/${deliveryId}/`), data)).data
export const reopenDelivery = async (
  id: number,
  deliveryId: number,
  data: { reason: string; job_ids?: number[]; rework_scope?: 'partial' | 'full' },
) => (await apiClient.post<Delivery>(p(id, `deliveries/${deliveryId}/reopen/`), data)).data

// --- Nhật ký, thông báo, guideline ---
export const listActivity = async (
  id: number,
  params: { page?: number; page_size?: number; actor?: number; action?: string; date_from?: string; date_to?: string },
) => (await apiClient.get<Paginated<ActivityLog>>(p(id, 'activity/'), { params: cleanParams(params) })).data
export const listProjectNotifications = async (id: number) =>
  (await apiClient.get<NotificationFeed>(p(id, 'notifications/'))).data
export const markProjectNotificationsRead = async (id: number, notification_id?: number | string) => {
  if (typeof notification_id === 'string' && notification_id.startsWith('due-')) {
    return { updated: 0 }
  }
  return (
    await apiClient.post<{ updated: number }>(
      p(id, 'notifications/mark-read/'),
      notification_id != null ? { notification_id } : {},
    )
  ).data
}
export const listGuidelines = async (id: number) => (await apiClient.get<Guideline[]>(p(id, 'guidelines/'))).data
export const publishGuideline = async (id: number, data: { title: string; content: string }) =>
  (await apiClient.post<Guideline>(p(id, 'guidelines/'), data)).data

// --- Analytics ---
export const getOverview = async (id: number, period: string) =>
  (await apiClient.get<ProjectOverview>(p(id, 'overview/'), { params: { period } })).data

// --- CVAT ---
export const getCvatStatus = async () =>
  (await apiClient.get<CvatStatus>('/cvat/status/')).data
export const createMember = async (id: number, data: CreateMemberInput) =>
  (await apiClient.post<CreatedMember>(p(id, 'members/'), data)).data
export const getMemberCredential = async (id: number, userId: number) =>
  (await apiClient.get<MemberCredential>(p(id, `members/${userId}/credential/`))).data
export const resetMemberPassword = async (id: number, userId: number) =>
  (await apiClient.post<MemberCredential>(p(id, `members/${userId}/reset-password/`))).data

export const offboardMember = async (id: number, userId: number) =>
  (
    await apiClient.post<{ user_id: number; offboarded_from_project: boolean; user_deactivated: boolean }>(
      p(id, `members/${userId}/offboard/`),
      {},
    )
  ).data

export interface CvatOutboxItem {
  id: number
  job: number
  job_name: string
  cvat_job_id: number
  target_holder: UserBrief | null
  target_cvat_user_id: number | null
  status: 'pending' | 'processing' | 'done' | 'dead'
  attempts: number
  next_retry_at: string | null
  last_error: string
  updated_at: string | null
}

export interface CvatOutboxResponse {
  counts: Record<'pending' | 'processing' | 'done' | 'dead', number>
  dead_count: number
  pending_count: number
  items: CvatOutboxItem[]
}

export const listCvatOutbox = async (id: number, status?: string) =>
  (await apiClient.get<CvatOutboxResponse>(p(id, 'cvat-outbox/'), { params: cleanParams({ status }) })).data

export const retryCvatOutbox = async (id: number, outboxIds?: number[]) =>
  (
    await apiClient.post<{ retried: number; outbox_ids: number[]; job_ids: number[] }>(
      p(id, 'cvat-outbox/retry/'),
      outboxIds && outboxIds.length > 0 ? { outbox_ids: outboxIds } : {},
    )
  ).data
