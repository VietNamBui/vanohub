/**
 * Lịch sử ô tìm kiếm: các kết quả người dùng đã bấm mở (job, task, project, nhân sự).
 * Lưu localStorage theo từng tài khoản + organization; chỉ là tiện ích cho người xem,
 * mất (vd. trình duyệt ẩn danh, xoá dữ liệu trang) thì ô tìm kiếm vẫn chạy bình thường.
 */

export type SearchKind = 'project' | 'task' | 'job' | 'member'

export interface SearchHistoryItem {
  kind: SearchKind
  label: string
  sub?: string
  /** Đường dẫn trong organization (không có "/projects/{id}/"). */
  path: string
  /** Lúc bấm mở (ISO). */
  at: string
}

const MAX = 8
const key = (userId: number, orgId: number) => `vanohub.search.history.${userId}.${orgId}`

export function loadHistory(userId: number, orgId: number): SearchHistoryItem[] {
  try {
    const items = JSON.parse(localStorage.getItem(key(userId, orgId)) ?? '[]') as SearchHistoryItem[]
    return Array.isArray(items) ? items.slice(0, MAX) : []
  } catch {
    return []
  }
}

function save(userId: number, orgId: number, items: SearchHistoryItem[]) {
  try {
    localStorage.setItem(key(userId, orgId), JSON.stringify(items))
  } catch {
    // Không ghi được (chế độ riêng tư, hết dung lượng…) → bỏ qua, lịch sử chỉ là tiện ích.
  }
  return items
}

/** Thêm mục vừa mở lên đầu; mở lại mục cũ thì đưa nó lên đầu thay vì nhân đôi. */
export function addHistory(userId: number, orgId: number, item: Omit<SearchHistoryItem, 'at'>) {
  const rest = loadHistory(userId, orgId).filter((h) => h.path !== item.path)
  return save(userId, orgId, [{ ...item, at: new Date().toISOString() }, ...rest].slice(0, MAX))
}

export function removeHistory(userId: number, orgId: number, path: string) {
  return save(
    userId,
    orgId,
    loadHistory(userId, orgId).filter((h) => h.path !== path),
  )
}

export function clearHistory(userId: number, orgId: number) {
  return save(userId, orgId, [])
}
