/** Hàm định dạng dùng chung cho giao diện mới (thiết kế "CVAT Ops"). */

export function initials(name: string | null | undefined) {
  // Tên tiếng Việt: lấy chữ cái đầu của TÊN (từ cuối). Bỏ qua từ là số ("User 01" → "U").
  const words = (name ?? '')
    .trim()
    .split(/\s+/)
    .filter((w) => /\p{L}/u.test(w[0] ?? ''))
  if (words.length === 0) return (name ?? '?').trim()[0]?.toUpperCase() ?? '?'
  return words[words.length - 1][0].toUpperCase()
}

/** Màu avatar cố định theo tên (cùng một người luôn cùng màu). */
const AVATAR_TONES = [
  'bg-[#F0EBFD] text-[#4A1FB8]',
  'bg-[#EAF2FD] text-[#175CD3]',
  'bg-[#FDEAF4] text-[#C11574]',
  'bg-[#E7F6EC] text-[#067647]',
  'bg-[#FEF0E7] text-[#C4320A]',
]
export function avatarTone(name: string | null | undefined) {
  let hash = 0
  for (const ch of name ?? '') hash = (hash * 31 + ch.charCodeAt(0)) >>> 0
  return AVATAR_TONES[hash % AVATAR_TONES.length]
}

const pad = (n: number) => String(n).padStart(2, '0')

/** "27/11" */
export function dayMonth(value: string | null | undefined) {
  if (!value) return '—'
  const d = new Date(value)
  return `${pad(d.getDate())}/${pad(d.getMonth() + 1)}`
}

/** "27/11 08:42" */
export function dayMonthTime(value: string | null | undefined) {
  if (!value) return '—'
  const d = new Date(value)
  return `${dayMonth(value)} ${pad(d.getHours())}:${pad(d.getMinutes())}`
}

/** "2 giờ", "45 phút", "3 ngày" — khoảng thời gian từ `value` tới giờ. */
export function elapsed(value: string | null | undefined) {
  if (!value) return '—'
  const minutes = Math.max(0, Math.round((Date.now() - new Date(value).getTime()) / 60000))
  if (minutes < 60) return `${Math.max(minutes, 1)} phút`
  const hours = Math.round(minutes / 60)
  if (hours < 48) return `${hours} giờ`
  return `${Math.round(hours / 24)} ngày`
}

export function ago(value: string | null | undefined) {
  return value ? `${elapsed(value)} trước` : '—'
}

/** Số ngày còn lại tới hạn (âm = quá hạn). */
export function daysLeft(value: string | null | undefined) {
  if (!value) return null
  const end = new Date(value)
  const today = new Date()
  end.setHours(0, 0, 0, 0)
  today.setHours(0, 0, 0, 0)
  return Math.round((end.getTime() - today.getTime()) / 86400000)
}

export function isPast(value: string | null | undefined) {
  return Boolean(value && new Date(value).getTime() < Date.now())
}

/** Ngày dạng yyyy-mm-dd cho <input type="date"> từ chuỗi ISO. */
export function toDateInput(value: string | null | undefined) {
  if (!value) return ''
  const d = new Date(value)
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
}

/** yyyy-mm-dd → ISO cuối ngày (giờ địa phương) để gửi API. */
export function fromDateInput(value: string) {
  if (!value) return null
  const [y, m, d] = value.split('-').map(Number)
  return new Date(y, m - 1, d, 23, 59, 0).toISOString()
}

export function formatNumber(value: number | null | undefined) {
  return value == null || !Number.isFinite(value) ? '—' : value.toLocaleString('vi-VN')
}

export function percent(part: number, whole: number) {
  return whole > 0 ? Math.round((part * 100) / whole) : 0
}

/** Phần trăm hiển thị kiểu Việt Nam ("94,4%"); chưa có số liệu → "—". */
export const pctText = (v: number | null | undefined) =>
  v === null || v === undefined ? '—' : `${v.toLocaleString('vi-VN', { maximumFractionDigits: 1 })}%`
