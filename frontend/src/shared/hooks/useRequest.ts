import { useEffect, useEffectEvent, useState } from 'react'

type Result<T> = { key: string; data: T | null; error: unknown }

/**
 * Gọi một hàm bất đồng bộ (thường là API) và theo dõi trạng thái loading / data / error.
 *
 * `key` đại diện cho "dữ liệu nào đang cần": khi key đổi (vd. đổi projectId), hook gọi lại.
 * Kết quả cũ của key khác không bị hiển thị nhầm vì `isLoading` so sánh key.
 */
export function useRequest<T>(key: string, request: () => Promise<T>, options?: { refreshMs?: number }) {
  const [result, setResult] = useState<Result<T> | null>(null)
  const [attempt, setAttempt] = useState(0)
  const requestKey = `${key}#${attempt}`
  const refreshMs = options?.refreshMs

  // useEffectEvent: luôn dùng `request` mới nhất mà không phải đưa vào dependency của effect.
  const run = useEffectEvent(() => request())

  useEffect(() => {
    let ignore = false // bỏ kết quả nếu key đã đổi trước khi request cũ trả về
    run().then(
      (data) => !ignore && setResult({ key: requestKey, data, error: null }),
      (error: unknown) => !ignore && setResult({ key: requestKey, data: null, error }),
    )
    return () => {
      ignore = true
    }
  }, [requestKey])

  // refreshMs: tải lại ngầm theo chu kỳ và khi quay lại tab (vd. vừa làm bên CVAT) — giữ dữ liệu đang hiện,
  // không chớp "Đang tải"; lỗi khi tải ngầm thì bỏ qua, giữ số cũ.
  useEffect(() => {
    if (!refreshMs) return
    let ignore = false
    const refresh = () => {
      if (document.visibilityState !== 'visible') return
      run().then(
        (data) => !ignore && setResult({ key: requestKey, data, error: null }),
        () => {},
      )
    }
    const timer = window.setInterval(refresh, refreshMs)
    document.addEventListener('visibilitychange', refresh)
    return () => {
      ignore = true
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange', refresh)
    }
  }, [requestKey, refreshMs])

  const current = result?.key === requestKey ? result : null
  return {
    isLoading: current === null,
    data: current?.data ?? null,
    error: current?.error ?? null,
    retry: () => setAttempt((n) => n + 1),
  }
}
