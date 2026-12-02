import { useRequest } from '../../shared/hooks/useRequest'
import { useProject } from '../projects/projectContext'
import { getLeaderboard, type LeaderboardDays, type LeaderboardRole } from './api'

/** Khoảng thời gian của bảng xếp hạng / cột "Object" ở Nhân sự tổ chức và Team. */
export const PERIOD_OPTIONS: { value: LeaderboardDays; label: string }[] = [
  { value: 1, label: 'Hôm nay' },
  { value: 3, label: '3 ngày' },
  { value: 7, label: '7 ngày' },
  { value: 30, label: '1 tháng' },
]

export const periodLabel = (days: LeaderboardDays) => PERIOD_OPTIONS.find((o) => o.value === days)?.label ?? ''

/** Bảng xếp hạng theo object của organization đang mở (cùng khoá cache cho Dashboard, Nhân sự, Team). */
export function useLeaderboard(days: LeaderboardDays, role: LeaderboardRole = 'anno') {
  const { projectId: orgId } = useProject()
  return useRequest(`leaderboard:${orgId}:${days}:${role}`, () => getLeaderboard(orgId, days, role))
}

/** Số object của từng người trong khoảng `days` ({user_id: object}); null khi đang tải. */
export function useObjectCounts(days: LeaderboardDays) {
  const { data } = useLeaderboard(days)
  return data ? new Map(data.rows.flatMap((r) => (r.user ? [[r.user.id, r.value] as const] : []))) : null
}

export type SortDir = 'desc' | 'asc' | null

/** Bấm tiêu đề cột: nhiều → ít, rồi ít → nhiều, rồi bỏ sắp xếp. */
export const nextSort = (dir: SortDir): SortDir => (dir === 'desc' ? 'asc' : dir === 'asc' ? null : 'desc')

/** Sắp danh sách theo số object (người không có trong bảng xếp hạng coi như 0); dir = null giữ nguyên thứ tự. */
export function sortByObjects<T>(
  items: T[],
  userId: (item: T) => number,
  counts: Map<number, number> | null,
  dir: SortDir,
) {
  if (!dir || !counts) return items
  const sign = dir === 'desc' ? -1 : 1
  return [...items].sort((a, b) => sign * ((counts.get(userId(a)) ?? 0) - (counts.get(userId(b)) ?? 0)))
}
