import { CheckCircle, SearchLg } from '@untitledui/icons'
import { useEffect, useMemo, useState } from 'react'
import { useNavigate } from 'react-router'
import { cx } from '@/utils/cx'

interface QuickPage {
  id: string
  label: string
  path: string
  keywords: string
}

const TOP_LEVEL_PAGES: QuickPage[] = [
  { id: 'p-projects', label: 'Organization của tôi', path: '/projects', keywords: 'organizations projects' },
  { id: 'p-cvat', label: 'Liên kết CVAT', path: '/cvat-link', keywords: 'cvat link' },
  { id: 'p-settings', label: 'Cài đặt tài khoản', path: '/account/settings', keywords: 'settings account' },
]

/** Tìm kiếm nhanh (⌘K) ở màn hình ngoài organization: nhảy nhanh tới các trang tài khoản & danh sách organization. */
export default function QuickSearchModal({ open, onClose }: { open: boolean; onClose: () => void }) {
  if (!open) return null
  return <QuickSearchPalette onClose={onClose} />
}

function QuickSearchPalette({ onClose }: { onClose: () => void }) {
  const navigate = useNavigate()
  const [query, setQuery] = useState('')
  const [activeIndex, setActiveIndex] = useState(0)

  const pages = useMemo(() => {
    const needle = query.trim().toLowerCase()
    if (!needle) return TOP_LEVEL_PAGES
    return TOP_LEVEL_PAGES.filter(
      (item) => item.label.toLowerCase().includes(needle) || item.keywords.toLowerCase().includes(needle),
    )
  }, [query])

  const safeActiveIndex = pages.length ? Math.min(activeIndex, pages.length - 1) : 0

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault()
        onClose()
      } else if (e.key === 'ArrowDown') {
        e.preventDefault()
        setActiveIndex((i) => (pages.length ? (i + 1) % pages.length : 0))
      } else if (e.key === 'ArrowUp') {
        e.preventDefault()
        setActiveIndex((i) => (pages.length ? (i - 1 + pages.length) % pages.length : 0))
      } else if (e.key === 'Enter' && pages[safeActiveIndex]) {
        e.preventDefault()
        navigate(pages[safeActiveIndex].path)
        onClose()
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [pages, safeActiveIndex, navigate, onClose])

  return (
    <div
      className="fixed inset-0 z-50 flex items-start justify-center px-4 pt-[12vh]"
      role="dialog"
      aria-modal="true"
      aria-label="Tìm kiếm nhanh"
    >
      <div className="fixed inset-0 bg-overlay/50 backdrop-blur-[2px]" onClick={onClose} />

      <div className="relative z-10 flex w-full max-w-160 flex-col overflow-hidden rounded-xl border border-secondary bg-primary shadow-2xl">
        <div className="flex items-center gap-3 border-b border-secondary px-5 py-3.5">
          <SearchLg className="size-5 shrink-0 text-fg-quaternary" />
          <input
            autoFocus
            value={query}
            onChange={(e) => {
              setQuery(e.target.value)
              setActiveIndex(0)
            }}
            placeholder="Chuyển nhanh tới trang…"
            className="w-full bg-transparent text-md text-primary outline-none placeholder:text-placeholder"
          />
          <button
            type="button"
            onClick={onClose}
            className="shrink-0 cursor-pointer rounded border border-secondary bg-secondary px-2 py-0.5 text-xs font-medium text-tertiary transition hover:bg-primary_hover hover:text-secondary"
          >
            Esc
          </button>
        </div>

        <div className="max-h-95 overflow-y-auto p-2">
          <div className="px-3 py-1.5 text-xs font-semibold text-tertiary">Trang</div>
          {pages.length === 0 ? (
            <p className="px-3 py-2 text-sm text-tertiary">Không có trang khớp từ khoá.</p>
          ) : (
            <ul>
              {pages.map((page, idx) => (
                <li key={page.id}>
                  <button
                    type="button"
                    onMouseEnter={() => setActiveIndex(idx)}
                    onClick={() => {
                      navigate(page.path)
                      onClose()
                    }}
                    className={cx(
                      'flex w-full cursor-pointer items-center gap-3 rounded-lg px-3 py-2.5 text-left text-sm transition',
                      safeActiveIndex === idx ? 'bg-active text-primary' : 'text-secondary hover:bg-primary_hover',
                    )}
                  >
                    <CheckCircle className="size-4 text-fg-tertiary" />
                    <span>{page.label}</span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>
      </div>
    </div>
  )
}
