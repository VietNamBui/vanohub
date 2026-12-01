import { apiClient } from '../../shared/api/client'
import type { CurrentUser } from '../auth/types'

export interface ErrorRule {
  id: number
  name: string
  description: string
  severity: 'minor' | 'major' | 'critical'
  applies_to: 'qc1' | 'qc2' | 'both'
  is_active: boolean
  weight: number
  auto_return: boolean
}

const p = (orgId: number, path: string) => `/projects/${orgId}/${path}`

export const listErrorRules = async (orgId: number) =>
  (await apiClient.get<ErrorRule[]>(p(orgId, 'error-categories/'), { params: { active: 1 } })).data
export const createErrorRule = async (orgId: number, data: Partial<ErrorRule>) =>
  (await apiClient.post<ErrorRule>(p(orgId, 'error-categories/'), data)).data
export const updateErrorRule = async (orgId: number, id: number, data: Partial<ErrorRule>) =>
  (await apiClient.patch<ErrorRule>(p(orgId, `error-categories/${id}/`), data)).data
export const deleteErrorRule = async (orgId: number, id: number) => {
  await apiClient.delete(p(orgId, `error-categories/${id}/`))
}

export const setProjectOverride = async (orgId: number, datasetId: number, rate: number | null) =>
  (await apiClient.patch(p(orgId, `datasets/${datasetId}/`), { sampling_rate_override: rate })).data

export const remindCvatLink = async (orgId: number, userId: number) =>
  (await apiClient.post<{ sent_to: string }>(p(orgId, `members/${userId}/remind-cvat/`))).data

export const createOrganization = async (data: { name: string; data_type: string; description: string }) =>
  (
    await apiClient.post<{ id: number; name: string; slug: string; warning: string | null }>(
      '/cvat/organizations/',
      data,
      { timeout: 60_000 },
    )
  ).data

export const updateProfile = async (data: {
  first_name?: string
  last_name?: string
  email?: string
  notify_prefs?: Record<string, boolean>
}) => (await apiClient.patch<CurrentUser & { notify_prefs: Record<string, boolean> }>('/auth/me/', data)).data

export const DATA_TYPES = [
  'Cuboid 3D',
  'Bounding box 2D',
  'Polygon / Segmentation',
  'Điểm landmark',
  'Polyline / Lane',
  'Phân loại ảnh',
]
