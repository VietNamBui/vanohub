import { useState } from 'react'

export interface PeriodBar {
  label: string
  /** null = kỳ chưa có số liệu (vd. chưa có lượt QC1 nào) — không vẽ cột. */
  value: number | null
  /** KPI của kỳ (hiện trong tooltip khi rê chuột). */
  kpi?: number
}

const AXIS = '#8A8A8A'
const GRID = '#ECEBEC'
const BAR = '#76A9EA'
const CURRENT = '#2E6FE0'
const ACTIVE = '#1570EF'

const fmt = (v: number, suffix = '') => `${v.toLocaleString('vi-VN')}${suffix}`

/** Bước chia trục: số "tròn" (1, 2, 5 × 10ⁿ, tối thiểu 1) sao cho ~4 khoảng phủ hết giá trị lớn nhất. */
function niceStep(value: number) {
  const raw = Math.max(value, 1) / 4
  const pow = 10 ** Math.floor(Math.log10(raw))
  const step = [1, 2, 5, 10].find((s) => s * pow >= raw) ?? 10
  return Math.max(1, step * pow)
}

/**
 * Biểu đồ cột theo kỳ (ngày / tuần / tháng): số ghi trên đầu mỗi cột, cột cuối (kỳ hiện tại) đậm hơn,
 * rê chuột vào một cột: cột sáng lên + tooltip (giá trị, KPI của kỳ). percent = trục 0–100 %.
 */
export default function PeriodBarChart({
  rows,
  unit,
  width,
  height,
  percent = false,
}: {
  rows: PeriodBar[]
  unit: string
  width: number
  height: number
  percent?: boolean
}) {
  const [hover, setHover] = useState<number | null>(null)
  const left = 44
  const top = 18
  const bottom = 24
  const values = rows.map((r) => r.value ?? 0)
  const step0 = percent ? 25 : niceStep(Math.max(...values, 1))
  const max = percent ? 100 : step0 * Math.ceil(Math.max(...values, 1) / step0)
  const ticks = Array.from({ length: Math.round(max / step0) + 1 }, (_, i) => i * step0)
  const plotH = Math.max(40, height - top - bottom)
  const step = (width - left) / Math.max(rows.length, 1)
  const bar = Math.min(44, step * 0.56)
  const y = (v: number) => top + plotH - (v / max) * plotH
  const suffix = percent ? '%' : ''
  const last = rows.length - 1

  return (
    <svg
      viewBox={`0 0 ${width} ${height}`}
      className="block w-full"
      role="img"
      aria-label={rows.map((r) => `${r.label}: ${r.value == null ? 'chưa có' : fmt(r.value, suffix)}`).join(', ')}>
      {ticks.map((t) => (
        <g key={t}>
          <line x1={left} x2={width} y1={y(t)} y2={y(t)} stroke={GRID} />
          <text x={left - 8} y={y(t) + 4} textAnchor="end" fontSize="11" fill={AXIS}>
            {fmt(t, suffix)}
          </text>
        </g>
      ))}
      {rows.map((row, i) => {
        const cx = left + i * step + step / 2
        const v = row.value
        const h = v == null ? 0 : Math.max(v > 0 ? 2 : 0, top + plotH - y(v))
        const active = hover === i
        const fill = active ? ACTIVE : i === last ? CURRENT : BAR
        return (
          <g key={row.label} onMouseEnter={() => setHover(i)} onMouseLeave={() => setHover(null)}>
            <title>
              {row.label}: {v == null ? 'chưa có số liệu' : fmt(v, suffix) + (percent ? '' : ` ${unit}`)}
              {row.kpi != null ? ` · KPI ${fmt(row.kpi)} ${unit}` : ''}
            </title>
            {/* Vùng bắt chuột rộng cả cột, cao cả biểu đồ. */}
            <rect x={left + i * step} y={0} width={step} height={height} fill="transparent" />
            {h > 0 && (
              <path
                d={`M${cx - bar / 2},${top + plotH} v${-(h - 4)} q0,-4 4,-4 h${bar - 8} q4,0 4,4 v${h - 4} z`}
                fill={fill}
              />
            )}
            <text
              x={cx}
              y={(v == null ? top + plotH : y(v)) - 6}
              textAnchor="middle"
              fontSize="12"
              fontWeight="600"
              fill={i === last || active ? ACTIVE : '#141414'}>
              {v == null ? '—' : fmt(v, suffix)}
            </text>
            <text x={cx} y={height - 6} textAnchor="middle" fontSize="11" fill={active ? ACTIVE : AXIS}>
              {row.label}
            </text>
          </g>
        )
      })}
    </svg>
  )
}
