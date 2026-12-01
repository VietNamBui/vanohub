import { apiClient } from '../../shared/api/client'
import type { UserBrief } from '../../shared/api/types'
import type { Role } from '../../shared/types/roles'
import type { OrgMember } from './types'

const p = (orgId: number, path: string) => `/projects/${orgId}/${path}`

export const listOrgMembers = async (orgId: number) => (await apiClient.get<OrgMember[]>(p(orgId, 'members/'))).data

/** Tìm tài khoản VanoHub chưa thuộc organization (theo tên, tài khoản, email). */
export const searchUsers = async (orgId: number, q: string) =>
  (
    await apiClient.get<(UserBrief & { email: string; is_member?: boolean })[]>(p(orgId, 'user-search/'), {
      params: { q },
    })
  ).data

/** Thêm tài khoản có sẵn vào organization. */
export const addExistingMember = async (orgId: number, data: { user: number; roles: Role[]; team: number | null }) =>
  (await apiClient.post<OrgMember & { cvat_membership?: CvatMembershipResult }>(p(orgId, 'members/'), data)).data

/** Kết quả tự thêm vào CVAT organization tương ứng: ai vừa được thêm, cảnh báo nếu không thêm được. */
export interface CvatMembershipResult {
  added: string[]
  warnings: string[]
}

/** "Đổi vị trí": đặt lại vị trí (Anno / QC1 / QC2) và team. */
export const updateOrgMember = async (orgId: number, userId: number, data: { roles?: Role[]; team?: number | null }) =>
  (await apiClient.patch<OrgMember>(p(orgId, `members/${userId}/`), data)).data

/** Xoá khỏi organization — job người đó đang giữ về "Chưa giao". */
export const removeOrgMember = async (orgId: number, userId: number) =>
  (await apiClient.delete<{ released_jobs: number }>(p(orgId, `members/${userId}/`))).data
