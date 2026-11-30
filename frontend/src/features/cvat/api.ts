import { apiClient } from '../../shared/api/client'

export interface CvatLinkState {
  linked: boolean
  cvat_user_id: number | null
  cvat_username: string | null
  linked_at: string | null
  /** Địa chỉ CVAT mở trên trình duyệt (để tạo Access Token). */
  cvat_url: string
  /** Số job (có trên CVAT) bạn đang giữ. */
  jobs_held: number
  /** Chỉ có sau khi liên kết / huỷ liên kết: kết quả đẩy assignee sang CVAT. */
  sync?: { pushed: number; error: string | null }
  /** Chỉ có sau khi liên kết: kết quả đồng bộ organization từ CVAT. */
  organizations?: unknown
}

export const getCvatLink = async () => (await apiClient.get<CvatLinkState>('/cvat/link/')).data
/** Token chỉ dùng để xác minh rồi bị bỏ, backend không lưu. */
export const linkCvat = async (token: string) => (await apiClient.post<CvatLinkState>('/cvat/link/', { token })).data
export const unlinkCvat = async () => (await apiClient.delete<CvatLinkState>('/cvat/link/')).data

export function summarizeOrganizationsSync(organizations: unknown): { kind: 'synced' | 'error'; message: string } | null {
  if (organizations == null) return null
  if (Array.isArray(organizations)) {
    if (organizations.length === 0) return null
    return { kind: 'synced', message: `Đã đồng bộ ${organizations.length} organization từ CVAT.` }
  }
  if (typeof organizations !== 'object') return null
  const org = organizations as Record<string, unknown>
  if (typeof org.error === 'string' && org.error) {
    return { kind: 'error', message: org.error }
  }
  const created = Array.isArray(org.created) ? org.created.length : 0
  const updated = Array.isArray(org.updated) ? org.updated.length : 0
  const pmAdded = Array.isArray(org.pm_added) ? org.pm_added.length : 0
  const membersAdded = Array.isArray(org.members_added) ? org.members_added.length : 0
  const totalAdded = created + pmAdded + membersAdded
  if (totalAdded > 0 || updated > 0) {
    const parts: string[] = []
    if (created > 0) parts.push(`${created} organization mới`)
    if (pmAdded + membersAdded > 0) parts.push(`${pmAdded + membersAdded} lượt phân quyền thành viên`)
    if (updated > 0 && parts.length === 0) parts.push(`${updated} organization đã cập nhật`)
    return { kind: 'synced', message: `Đã đồng bộ từ CVAT: ${parts.join(', ')}.` }
  }
  if (typeof org.synced === 'number' && org.synced > 0) {
    return { kind: 'synced', message: `Đã đồng bộ ${org.synced} organization từ CVAT.` }
  }
  if (typeof org.count === 'number' && org.count > 0) {
    return { kind: 'synced', message: `Đã đồng bộ ${org.count} organization từ CVAT.` }
  }
  return null
}
