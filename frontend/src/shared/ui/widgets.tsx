/**
 * Khối dùng chung cho Dashboard cá nhân (Anno / QC1 / QC2): thẻ chỉ số, đường bậc theo tuần,
 * chú thích màu, dòng chỉ số có thanh tiến độ, huy hiệu chênh lệch.
 */
import { ArrowDown, ArrowUp } from '@untitledui/icons'
import type { ReactNode } from 'react'
import { cx } from '../../utils/cx'
import { Badge } from './primitives'

export function MetricCard({
  title,
  badge,
  value,
  unit,
  valueClass,
  sub,
  children,
  compact,
}: {
  title: ReactNode
  badge?: ReactNode
  value: ReactNode
  unit?: ReactNode
  valueClass?: string
  sub: ReactNode
  children?: ReactNode
  /** Gọn hơn trên màn rộng (xl) — dùng ở dashboard cần vừa một màn hình. */
  compact?: boolean
}) {
  return (
    <section
      className={cx(
        'flex min-w-0 flex-col rounded-2xl border border-[#ECEBEC] bg-white p-5',
        compact && 'xl:px-5 xl:py-4',
      )}>
      <div className="flex items-start justify-between gap-2">
        <h2 className="truncate text-lg font-semibold">{title}</h2>
        {badge}
      </div>
      <p
        className={cx(
          'mt-1 flex items-baseline gap-3 text-[40px] font-bold leading-tight',
          compact && 'xl:mt-0 xl:text-[32px]',
          valueClass,
        )}>
        {value}
        {unit && <span className="text-base font-normal text-[#6B6B6B]">{unit}</span>}
      </p>
      <p className="text-sm text-[#6B6B6B]">{sub}</p>
      <div className={cx('mt-3 flex-1', compact && 'xl:mt-2 xl:[&_svg]:max-h-[72px]')}>{children}</div>
    </section>
  )
}

/** Huy hiệu chênh lệch so với tuần trước ("↑ 1,2 đpt"). */
export function DeltaBadge({ delta }: { delta: number | null | undefined }) {
  if (delta === null || delta === undefined) return null
  return (
    <Badge
      tone={delta >= 0 ? 'green' : 'pink'}
      icon={delta >= 0 ? <ArrowUp className="size-3" /> : <ArrowDown className="size-3" />}>
      {Math.abs(delta).toLocaleString('vi-VN')} đpt
    </Badge>
  )
}

export function Legend({ color, children }: { color: string; children: ReactNode }) {
  return (
    <span className="flex items-center gap-1.5">
      <span className={cx('size-2.5 rounded-sm', color)} />
      {children}
    </span>
  )
}

/** Chú thích dưới biểu đồ cột theo ngày (KpiBarChart). */
export function KpiLegend() {
  return (
    <div className="mt-2 flex gap-5 text-xs text-[#6B6B6B]">
      <Legend color="bg-[#8EC0F5]">Đạt chỉ tiêu</Legend>
      <Legend color="bg-[#E8A2CB]">Chưa đạt</Legend>
      <Legend color="bg-[#1570EF]">Đang chọn</Legend>
    </div>
  )
}

/** Đường bậc theo tuần (giá trị %): mỗi tuần một đoạn ngang, cột mảnh tô nền, chấm ở tuần hiện tại. */
export function WeeklyStepLine({
  weeks,
  label,
  empty,
}: {
  weeks: { week: string; value: number | null }[]
  label: string
  empty: string
}) {
  const width = 320
  const height = 70
  const step = width / Math.max(weeks.length, 1)
  const values = weeks.map((w) => w.value)
  const known = values.filter((v): v is number => v !== null)
  if (known.length === 0) return <p className="pt-4 text-sm text-[#A3A3A3]">{empty}</p>
  const lo = Math.max(0, Math.min(...known) - 10)
  const y = (v: number) => 6 + (1 - (v - lo) / Math.max(1, 100 - lo)) * (height - 12)
  // Tuần chưa có số liệu giữ mức tuần trước.
  const points: string[] = []
  let prev: number | null = null
  for (const [i, v] of values.entries()) {
    const value: number | null = v ?? prev
    if (value === null) continue
    points.push(`${i * step},${y(value)}`, `${(i + 1) * step},${y(value)}`)
    prev = value
  }
  const last = values[values.length - 1]
  return (
    <svg viewBox={`0 0 ${width} ${height + 18}`} className="w-full" role="img" aria-label={label}>
      {weeks.map(
        (w, i) =>
          w.value !== null &&
          Array.from({ length: Math.max(1, Math.floor(step / 6)) }, (_, k) => (
            <line
              key={`${i}-${k}`}
              x1={i * step + 3 + k * 6}
              x2={i * step + 3 + k * 6}
              y1={y(w.value as number)}
              y2={height}
              stroke="#F6C7DF"
              strokeWidth="1"
            />
          )),
      )}
      <polyline points={points.join(' ')} fill="none" stroke="#DD2590" strokeWidth="2" />
      {last !== null && <circle cx={width - step / 2} cy={y(last)} r="3.5" fill="#DD2590" />}
      {weeks.map((w, i) => (
        <text key={w.week} x={i * step + step / 2} y={height + 15} textAnchor="middle" fontSize="11" fill="#6B6B6B">
          {w.week}
        </text>
      ))}
    </svg>
  )
}

/** Dòng "Nhãn ............ số" có thanh tiến độ mảnh bên dưới (thẻ "Chỉ tiêu hôm nay", "Audit …"). */
export function MeterRow({
  label,
  value,
  ratio,
  color,
}: {
  label: ReactNode
  value: ReactNode
  ratio: number
  color: string
}) {
  return (
    <div>
      <div className="mb-1 flex items-center justify-between text-sm">
        <span>{label}</span>
        <b>{value}</b>
      </div>
      <div className="h-1.5 rounded-full bg-[#F1F0F1]">
        <div
          className={cx('h-full rounded-full transition-all', color)}
          style={{ width: `${Math.max(0, Math.min(100, ratio * 100))}%` }}
        />
      </div>
    </div>
  )
}

/** Dãy chấm tròn (mỗi chấm một lượt), dùng cho "Lỗi bỏ sót", "Lỗi nghiêm trọng". */
export function DotRow({ dots }: { dots: { color: string; title?: string }[] }) {
  if (dots.length === 0) return <span className="text-sm text-[#A3A3A3]">Chưa có dữ liệu</span>
  return (
    <span className="flex items-center gap-2">
      {dots.map((d, i) => (
        <span key={i} title={d.title} className={cx('size-2.5 rounded-full', d.color)} />
      ))}
    </span>
  )
}
