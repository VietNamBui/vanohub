import { AlertCircle, CheckCircle, XClose } from '@untitledui/icons'
import { useEffect, useState } from 'react'
import { cx } from '../../utils/cx'
import { dismissToast, subscribeToasts, type ToastItem } from './toast'

/** Vùng hiển thị thông báo (gắn một lần ở gốc app). Nằm trên cả pop-up để vẫn thấy khi pop-up vừa đóng. */
export default function Toaster() {
  const [items, setItems] = useState<ToastItem[]>([])
  useEffect(() => subscribeToasts(setItems), [])

  return (
    <div
      aria-live="polite"
      className="pointer-events-none fixed right-4 top-4 z-[100] flex w-[360px] max-w-[calc(100vw-32px)] flex-col gap-2">
      {items.map((t) => (
        <div
          key={t.id}
          role="status"
          className="pointer-events-auto flex items-start gap-3 rounded-2xl border border-[#ECEBEC] bg-white px-4 py-3 shadow-lg animate-in fade-in slide-in-from-top-2 duration-200">
          <span
            className={cx(
              'mt-0.5 flex size-8 shrink-0 items-center justify-center rounded-full',
              t.tone === 'success' ? 'bg-[#E7F6EC] text-[#17B26A]' : 'bg-[#FDEAF4] text-[#C11574]',
            )}>
            {t.tone === 'success' ? <CheckCircle className="size-5" /> : <AlertCircle className="size-5" />}
          </span>
          <span className="min-w-0 flex-1 pt-1">
            <b className="block text-sm text-[#141414]">{t.text}</b>
            {t.detail && <span className="mt-0.5 block text-xs text-[#6B6B6B]">{t.detail}</span>}
          </span>
          <button
            type="button"
            aria-label="Đóng thông báo"
            onClick={() => dismissToast(t.id)}
            className="mt-1 text-[#A3A3A3] hover:text-[#141414]">
            <XClose className="size-4" />
          </button>
        </div>
      ))}
    </div>
  )
}
