/** Người đăng nhập gần nhất trên trình duyệt này — để biết lần đăng nhập sau có phải cùng người không. */
const LAST_USER_KEY = 'vanohub.lastUser'

export function rememberUser(id: number) {
  try {
    localStorage.setItem(LAST_USER_KEY, String(id))
  } catch {
    /* trình duyệt chặn lưu → bỏ qua */
  }
}

export function readLastUser(): number | null {
  try {
    return Number(localStorage.getItem(LAST_USER_KEY)) || null
  } catch {
    return null
  }
}
