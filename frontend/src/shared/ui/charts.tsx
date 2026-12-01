/**
 * Biểu đồ SVG nhỏ theo thiết kế (không thêm thư viện): cột theo ngày có đường KPI, cột nhóm QC1/QC2,
 * đường bậc có tô nền, thanh ngang xếp chồng. Di chuột vào cột / điểm → hiện giá trị.
 */
import { useState } from 'react'
import { cx } from '../../utils/cx'
import { dayMonth } from './format'

const AXIS = '#6B6B6B'
const GRID = '#ECEBEC'

function niceMax(value: number) {
  if (value <= 0) return 1
  const exp = 10 ** Math.floor(Math.log10(value))
  const n = value / exp
  return (n <= 1 ? 1 : n <= 2 ? 2 : n <= 4 ? 4 : n <= 5 ? 5 : 10) * exp
}

const short = (n: number) => (n >= 1000 ? `${Math.round(n / 100) / 10}k`.replace('.0k', 'k') : String(n))

export interface DayValue {
  date: string
  value: number | null
}

/** Cột theo ngày: dưới KPI màu hồng, đạt KPI xanh nhạt, ngày đang chọn xanh đậm. */
/** width / height (px): vẽ đúng kích thước khung (mặc định 560 × 200, co giãn theo chiều ngang). */
export function KpiBarChart({
  rows,
  kpi,
  unit,
  yLabel,
  width = 560,
  height = 200,
}: {
  rows: DayValue[]
  kpi: number
  unit: string
  yLabel?: string
  width?: number
  height?: number
}) {
  const [selected, setSelected] = useState(rows.length - 1)
  const left = 36
  const bottom = 26
  const max = niceMax(Math.max(kpi, ...rows.map((r) => r.value ?? 0)) * 1.1)
  const plotH = height - bottom - 12
  const step = (width - left) / Math.max(rows.length, 1)
  const bar = Math.min(32, step * 0.6)
  const y = (v: number) => 12 + plotH - (v / max) * plotH
  const sel = rows[Math.min(selected, rows.length - 1)]
  const labelEvery = Math.ceil(rows.length / 7)

  return (
    <div>
      {yLabel && <p className="mb-1 pl-1 text-xs text-[#6B6B6B]">{yLabel}</p>}
      <svg viewBox={`0 0 ${width} ${height}`} className="w-full" role="img" aria-label={yLabel}>
        {[0, 0.5, 1].map((t) => (
          <g key={t}>
            <text x={left - 8} y={y(max * t) + 4} textAnchor="end" fontSize="11" fill={AXIS}>
              {short(Math.round(max * t))}
            </text>
          </g>
        ))}
        {kpi > 0 && (
          <g>
            <line
              x1={left}
              x2={width}
              y1={y(kpi)}
              y2={y(kpi)}
              stroke="#17B26A"
              strokeDasharray="5 4"
              strokeWidth="1.5"
            />
            <rect x={left + 8} y={y(kpi) - 11} width={short(kpi).length * 7 + 36} height={20} rx={10} fill="#E7F6EC" />
            <text x={left + 18} y={y(kpi) + 3} fontSize="11" fill="#067647" fontWeight="600">
              KPI {short(kpi)}
            </text>
          </g>
        )}
        {rows.map((row, i) => {
          const v = row.value ?? 0
          const x = left + i * step + (step - bar) / 2
          const active = i === selected
          const fill = active ? '#1570EF' : v >= kpi && kpi > 0 ? '#8EC0F5' : '#E8A2CB'
          return (
            <g
              key={row.date}
              onMouseEnter={() => setSelected(i)}
              onClick={() => setSelected(i)}
              className="cursor-pointer">
              <rect x={left + i * step} y={12} width={step} height={plotH} fill="transparent" />
              <rect x={x} y={y(v)} width={bar} height={Math.max(0, 12 + plotH - y(v))} rx={4} fill={fill} />
              {(i % labelEvery === 0 || active) &&
                (active ? (
                  <g>
                    <rect x={x + bar / 2 - 20} y={height - 21} width={40} height={18} rx={9} fill="#1570EF" />
                    <text x={x + bar / 2} y={height - 8} textAnchor="middle" fontSize="11" fill="#fff" fontWeight="600">
                      {dayMonth(row.date)}
                    </text>
                  </g>
                ) : (
                  <text x={x + bar / 2} y={height - 8} textAnchor="middle" fontSize="11" fill={AXIS}>
                    {dayMonth(row.date)}
                  </text>
                ))}
            </g>
          )
        })}
        {sel && (
          <g>
            <rect
              x={Math.min(width - 150, Math.max(left, left + selected * step + step / 2 - 70))}
              y={Math.max(0, y(sel.value ?? 0) - 30)}
              width={140}
              height={22}
              rx={11}
              fill="#fff"
              stroke={GRID}
            />
            <text
              x={Math.min(width - 80, Math.max(left + 70, left + selected * step + step / 2))}
              y={Math.max(15, y(sel.value ?? 0) - 15)}
              textAnchor="middle"
              fontSize="11"
              fontWeight="600"
              fill="#141414">
              {dayMonth(sel.date)} · {(sel.value ?? 0).toLocaleString('vi-VN')} {unit}
            </text>
          </g>
        )}
      </svg>
    </div>
  )
}

/** Đường bậc (step) có tô nền + đường KPI. Giá trị %. */
export function StepAreaChart({
  rows,
  kpi,
  yLabel,
  width = 560,
  height = 200,
}: {
  rows: DayValue[]
  kpi: number
  yLabel?: string
  width?: number
  height?: number
}) {
  const [selected, setSelected] = useState(rows.length - 1)
  const left = 40
  const bottom = 26
  const values = rows.map((r) => r.value).filter((v): v is number => v !== null)
  const min = Math.max(0, Math.floor((Math.min(kpi, ...values, 100) - 10) / 5) * 5)
  const max = 100
  const plotH = height - bottom - 12
  const step = (width - left) / Math.max(rows.length, 1)
  const y = (v: number) => 12 + plotH - ((v - min) / (max - min)) * plotH
  const base = 12 + plotH
  const points = rows.flatMap((row, i) =>
    row.value === null
      ? []
      : [
          [left + i * step, y(row.value)],
          [left + (i + 1) * step, y(row.value)],
        ],
  )
  const path = points.map(([px, py], i) => `${i ? 'L' : 'M'}${px},${py}`).join(' ')
  const area = points.length
    ? `M${points[0][0]},${base} ${points.map(([px, py]) => `L${px},${py}`).join(' ')} L${points[points.length - 1][0]},${base} Z`
    : ''
  const sel = rows[selected]
  // Nhiều ngày (vd. 30) thì chỉ ghi nhãn cách quãng (~7 nhãn) + ngày đang chọn, tránh chữ đè nhau.
  const labelEvery = Math.ceil(rows.length / 7)
  return (
    <div>
      {yLabel && <p className="mb-1 pl-1 text-xs text-[#6B6B6B]">{yLabel}</p>}
      <svg viewBox={`0 0 ${width} ${height}`} className="w-full" role="img" aria-label={yLabel}>
        {[min, (min + max) / 2, max].map((t) => (
          <text key={t} x={left - 8} y={y(t) + 4} textAnchor="end" fontSize="11" fill={AXIS}>
            {Math.round(t)}%
          </text>
        ))}
        {area && <path d={area} fill="#EAF2FD" />}
        {path && <path d={path} fill="none" stroke="#1570EF" strokeWidth="2" />}
        <line x1={left} x2={width} y1={y(kpi)} y2={y(kpi)} stroke="#17B26A" strokeDasharray="5 4" strokeWidth="1.5" />
        <rect x={left + 8} y={y(kpi) - 11} width={64} height={20} rx={10} fill="#E7F6EC" />
        <text x={left + 18} y={y(kpi) + 3} fontSize="11" fill="#067647" fontWeight="600">
          KPI {kpi}%
        </text>
        {rows.map((row, i) => (
          <g key={row.date} onMouseEnter={() => setSelected(i)} className="cursor-pointer">
            <rect x={left + i * step} y={12} width={step} height={plotH} fill="transparent" />
            {(i % labelEvery === 0 || i === selected) && (
              <text
                x={Math.min(width - 18, left + i * step + step / 2)}
                y={height - 8}
                textAnchor="middle"
                fontSize="11"
                fill={i === selected ? '#1570EF' : AXIS}
                fontWeight={i === selected ? 600 : 400}>
                {dayMonth(row.date)}
              </text>
            )}
          </g>
        ))}
        {sel && sel.value !== null && (
          <g>
            <circle
              cx={left + selected * step + step / 2}
              cy={y(sel.value)}
              r={5}
              fill="#fff"
              stroke="#1570EF"
              strokeWidth="2"
            />
            <text
              x={Math.min(width - 60, left + selected * step + step / 2)}
              y={Math.max(14, y(sel.value) - 12)}
              textAnchor="middle"
              fontSize="11"
              fontWeight="600"
              fill="#141414">
              {dayMonth(sel.date)} · {sel.value}%
            </text>
          </g>
        )}
        {values.length === 0 && (
          <text x={(width + left) / 2} y={height / 2} textAnchor="middle" fontSize="12" fill={AXIS}>
            Chưa có dữ liệu trong khoảng này
          </text>
        )}
      </svg>
    </div>
  )
}

/** Cột nhóm theo ngày (vd. % đạt QC1 và QC2) + đường KPI. */
export function GroupedBarChart({
  rows,
  series,
  kpi,
  kpiLabel,
}: {
  rows: { date: string; values: (number | null)[] }[]
  series: { label: string; color: string }[]
  kpi?: number
  kpiLabel?: string
}) {
  const [hover, setHover] = useState<number | null>(null)
  const width = 600
  const height = 220
  const left = 40
  const bottom = 26
  const all = rows.flatMap((r) => r.values).filter((v): v is number => v !== null)
  const min = Math.max(0, Math.floor((Math.min(kpi ?? 100, ...all, 100) - 10) / 5) * 5)
  const max = 100
  const plotH = height - bottom - 12
  const step = (width - left) / Math.max(rows.length, 1)
  const bar = Math.min(18, (step * 0.6) / series.length)
  const y = (v: number) => 12 + plotH - ((Math.max(v, min) - min) / (max - min)) * plotH
  return (
    <div>
      <div className="mb-2 flex flex-wrap gap-4 text-xs text-[#3D3D3D]">
        {series.map((s) => (
          <span key={s.label} className="flex items-center gap-1.5">
            <span className="size-2.5 rounded-sm" style={{ background: s.color }} />
            {s.label}
          </span>
        ))}
        {kpi !== undefined && (
          <span className="flex items-center gap-1.5">
            <span className="w-4 border-t-2 border-dashed border-[#525252]" />
            {kpiLabel}
          </span>
        )}
      </div>
      <svg viewBox={`0 0 ${width} ${height}`} className="w-full" role="img" aria-label="Biểu đồ theo ngày">
        {[min, (min + max) / 2, max].map((t) => (
          <g key={t}>
            <line x1={left} x2={width} y1={y(t)} y2={y(t)} stroke={GRID} />
            <text x={left - 8} y={y(t) + 4} textAnchor="end" fontSize="11" fill={AXIS}>
              {Math.round(t)}%
            </text>
          </g>
        ))}
        {kpi !== undefined && (
          <line x1={left} x2={width} y1={y(kpi)} y2={y(kpi)} stroke="#525252" strokeDasharray="5 4" />
        )}
        {rows.map((row, i) => {
          const groupW = bar * series.length + 4 * (series.length - 1)
          const x0 = left + i * step + (step - groupW) / 2
          return (
            <g key={row.date} onMouseEnter={() => setHover(i)} onMouseLeave={() => setHover(null)}>
              <rect
                x={left + i * step}
                y={12}
                width={step}
                height={plotH}
                fill={hover === i ? '#F7F7F7' : 'transparent'}
              />
              {row.values.map(
                (v, k) =>
                  v !== null && (
                    <rect
                      key={k}
                      x={x0 + k * (bar + 4)}
                      y={y(v)}
                      width={bar}
                      height={12 + plotH - y(v)}
                      rx={3}
                      fill={series[k].color}
                    />
                  ),
              )}
              <text x={left + i * step + step / 2} y={height - 8} textAnchor="middle" fontSize="11" fill={AXIS}>
                {dayMonth(row.date)}
              </text>
              {hover === i && (
                <text
                  x={left + i * step + step / 2}
                  y={10}
                  textAnchor="middle"
                  fontSize="11"
                  fontWeight="600"
                  fill="#141414">
                  {row.values.map((v, k) => `${series[k].label} ${v ?? '—'}%`).join(' · ')}
                </text>
              )}
            </g>
          )
        })}
        {all.length === 0 && (
          <text x={(width + left) / 2} y={height / 2} textAnchor="middle" fontSize="12" fill={AXIS}>
            Chưa có dữ liệu trong khoảng này
          </text>
        )}
      </svg>
    </div>
  )
}

/** Thanh ngang xếp chồng (vd. lỗi theo danh mục: QC1 trả về + QC2 trả về). */
export function StackedBars({
  rows,
  colors,
}: {
  rows: { label: string; parts: number[]; total: number; percent: number | null }[]
  colors: string[]
}) {
  const max = Math.max(1, ...rows.map((r) => r.total))
  return (
    <table className="w-full text-sm">
      <thead>
        <tr className="text-xs text-[#6B6B6B]">
          <th className="pb-2 text-left font-normal">Danh mục lỗi</th>
          <th className="pb-2 text-left font-normal">Tỉ lệ</th>
          <th className="pb-2 text-right font-normal">Số lần</th>
          <th className="pb-2 text-right font-normal">%</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((row, i) => (
          <tr key={row.label} className="border-t border-[#ECEBEC]">
            <td className={cx('py-2.5 pr-3', i === 0 && 'font-semibold')}>
              {i + 1}. {row.label}
            </td>
            <td className="w-1/2 py-2.5 pr-3">
              <div
                className="flex h-2.5 overflow-hidden rounded-full bg-[#ECEBEC]"
                style={{ width: `${(row.total / max) * 100}%` }}>
                {row.parts.map((part, k) => (
                  <div
                    key={k}
                    style={{ width: `${row.total ? (part / row.total) * 100 : 0}%`, background: colors[k] }}
                  />
                ))}
              </div>
            </td>
            <td className="py-2.5 text-right font-semibold">{row.total}</td>
            <td className="py-2.5 pl-3 text-right text-[#6B6B6B]">{row.percent ?? 0}%</td>
          </tr>
        ))}
      </tbody>
    </table>
  )
}
