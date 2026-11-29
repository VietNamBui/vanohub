import { useCallback, useState } from 'react'

/** Kích thước (px) của một phần tử, tự cập nhật khi khung đổi cỡ. Gắn ref trả về vào phần tử cần đo. */
export function useElementSize<T extends HTMLElement>(): [(el: T | null) => void, { w: number; h: number } | null] {
  const [rect, setRect] = useState<{ w: number; h: number } | null>(null)
  const ref = useCallback((el: T | null) => {
    if (!el) return
    const observer = new ResizeObserver(([entry]) => {
      const { width, height } = entry.contentRect
      setRect((prev) => (prev && prev.w === width && prev.h === height ? prev : { w: width, h: height }))
    })
    observer.observe(el)
    return () => observer.disconnect()
  }, [])
  return [ref, rect]
}
