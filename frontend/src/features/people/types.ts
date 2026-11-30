import type { UserBrief } from '../../shared/api/types'
import type { Role } from '../../shared/types/roles'
import type { MemberStatus } from '../data/types'

export type PositionKey = 'anno' | 'qc1' | 'qc2'

/** Một dòng "Nhân sự tổ chức" (GET /projects/{id}/members/). */
export interface OrgMember {
  user: UserBrief
  email: string
  roles: Role[]
  direct_roles: Role[]
  team: { id: number; name: string } | null
  /** onboard · overloaded (đang giữ nhiều job) · offline (không dùng VanoHub 24 giờ) */
  status: MemberStatus
  last_seen_at: string | null
  held: Record<PositionKey | 'total', number>
  /** = held.total (giữ cho các component cũ dùng kiểu Member). */
  active_jobs: number
  today: Record<PositionKey, number>
  /** KPI ngày ở vị trí chính của người đó. */
  kpi: { key: PositionKey; value: number; target: number | null; unit: 'object' | 'job'; percent: number | null }
  cvat_linked: boolean
  cvat_username: string | null
  has_initial_password: boolean
}
