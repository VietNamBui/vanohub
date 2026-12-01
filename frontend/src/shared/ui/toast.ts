/**
 * Thông báo nhỏ góc trên bên phải ("Đã lưu thay đổi"...), tự ẩn sau vài giây.
 * Gọi được từ bất kỳ đâu: toast.success('Đã lưu'), toast.error('...'). <Toaster /> (gắn một lần ở gốc app) hiển thị.
 */
export type ToastTone = 'success' | 'error'

export interface ToastItem {
  id: number
  tone: ToastTone
  text: string
  detail?: string
}

type Listener = (items: ToastItem[]) => void

let items: ToastItem[] = []
let nextId = 1
const listeners = new Set<Listener>()
const emit = () => listeners.forEach((l) => l(items))

export function subscribeToasts(listener: Listener) {
  listeners.add(listener)
  listener(items)
  return () => {
    listeners.delete(listener)
  }
}

export function dismissToast(id: number) {
  items = items.filter((t) => t.id !== id)
  emit()
}

function show(tone: ToastTone, text: string, detail?: string) {
  const id = nextId++
  items = [...items.slice(-3), { id, tone, text, detail }] // giữ tối đa 4 thông báo
  emit()
  setTimeout(() => dismissToast(id), tone === 'error' ? 6000 : 3500)
}

export const toast = {
  success: (text: string, detail?: string) => show('success', text, detail),
  error: (text: string, detail?: string) => show('error', text, detail),
}
