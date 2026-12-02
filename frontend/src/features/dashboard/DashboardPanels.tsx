import { ChevronRight } from '@untitledui/icons'
import { useState } from 'react'
import { Link, useNavigate } from 'react-router'
import { getErrorMessage } from '../../shared/api/errors'
import { useElementSize } from '../../shared/hooks/useElementSize'
import { useRequest } from '../../shared/hooks/useRequest'
import { StackedBars } from '../../shared/ui/charts'
import { dayMonth } from '../../shared/ui/format'
import { ErrorBox, Loading } from '../../shared/ui/primitives'
import { cx } from '../../utils/cx'
import { useProject } from '../projects/projectContext'
import {
  getPeriodAnalysis,
  type LeaderboardDays,
  type LeaderboardRole,
  type LeaderboardRow,
  type Metric,
  type Period,
} from './api'
import { useLeaderboard } from './leaderboardData'
import PeriodBarChart from './PeriodBarChart'

const PERIODS: { value: Period; label: string }[] = [
  { value: 'day', label: 'Ngày' },
  { value: 'week', label: 'Tuần' },
  { value: 'month', label: 'Tháng' },
]
const PERIOD_WORD: Record<Period, string> = { day: 'ngày', week: 'tuần', month: 'tháng' }
/** Khoảng của biểu đồ theo từng kỳ (khớp backend period_buckets). */
const RANGE_TEXT: Record<Period, string> = { day: '7 ngày', week: '8 tuần', month: '6 tháng' }

const num = (v: number | null | undefined) => (v == null ? '—' : v.toLocaleString('vi-VN'))
const pct = (v: number | null | undefined) => (v == null ? '—' : `${v.toLocaleString('vi-VN')}%`)

/** Nhóm nút nhỏ Ngày / Tuần / Tháng ở góc tiêu đề thẻ. */
function PeriodTabs({ value, onChange }: { value: Period; onChange: (p: Period) => void }) {
  return (
    <div role="tablist" aria-label="Kỳ" className="flex items-center gap-1">
      {PERIODS.map((p) => (
        <button
          key={p.value}
          type="button"
          role="tab"
          aria-selected={p.value === value}
          onClick={() => onChange(p.value)}
          className={cx(
            'rounded-lg px-2.5 py-1 text-sm transition-colors',
            p.value === value
              ? 'border border-[#B2CCFF] bg-[#EAF2FD] font-semibold text-[#1570EF]'
              : 'border border-transparent text-[#525252] hover:bg-[#F7F7F7]',
          )}>
          {p.label}
        </button>
      ))}
    </div>
  )
}

/** Hàng tab lớn (Sản lượng / Lỗi hay gặp / Chất lượng; Anno / QC1 / QC2 / Team). */
function BigTabs<T extends string>({
  value,
  options,
  onChange,
  label,
  stretch = false,
}: {
  value: T
  options: { value: T; label: string }[]
  onChange: (v: NoInfer<T>) => void
  label: string
  stretch?: boolean
}) {
  return (
    <div role="tablist" aria-label={label} className={cx('flex gap-1', stretch && 'grid grid-cols-4')}>
      {options.map((o) => (
        <button
          key={o.value}
          type="button"
          role="tab"
          aria-selected={o.value === value}
          onClick={() => onChange(o.value)}
          className={cx(
            'rounded-xl px-4 py-2 text-sm transition-colors',
            o.value === value
              ? 'border border-[#B2CCFF] bg-[#EAF2FD] font-semibold text-[#1570EF]'
              : 'border border-transparent text-[#525252] hover:bg-[#F7F7F7]',
          )}>
          {o.label}
        </button>
      ))}
    </div>
  )
}

const METRICS: { value: Metric; label: string }[] = [
  { value: 'output', label: 'Sản lượng' },
  { value: 'errors', label: 'Lỗi hay gặp' },
  { value: 'quality', label: 'Chất lượng' },
]

/** Sản lượng theo ngày / tuần / tháng (object, gồm 2D và 3D), lỗi hay gặp, chất lượng (% đạt QC1). */
export function OutputCard() {
  const { projectId: orgId } = useProject()
  const [period, setPeriod] = useState<Period>('day')
  const [metric, setMetric] = useState<Metric>('output')
  const { data, error, isLoading, retry } = useRequest(`period-analysis:${orgId}:${metric}:${period}`, () =>
    getPeriodAnalysis(orgId, metric, period),
  )
  const [box, rect] = useElementSize<HTMLDivElement>()
  const size = rect && rect.w > 0 ? { w: Math.round(rect.w), h: Math.max(120, Math.round(rect.h)) } : null

  return (
    <section className="flex min-h-90 flex-col rounded-2xl border border-[#ECEBEC] bg-white p-5 xl:min-h-0">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-lg font-semibold">Sản lượng theo {PERIOD_WORD[period]}</h2>
        <PeriodTabs value={period} onChange={setPeriod} />
      </div>
      <div className="mt-3">
        <BigTabs label="Chỉ số" value={metric} options={METRICS} onChange={setMetric} />
      </div>
      <p className="mt-3 text-xs text-[#6B6B6B]">
        {metric === 'output'
          ? 'Object đã làm (2D + 3D, Anno lưu trên CVAT)'
          : metric === 'quality'
            ? 'Tỉ lệ đạt QC1 (%)'
            : `Lỗi QC1 / QC2 ghi trong ${RANGE_TEXT[period]} gần nhất, theo danh mục`}
      </p>
      <div ref={box} className="mt-2 min-h-40 flex-1 overflow-hidden">
        {isLoading && <Loading />}
        {error != null && <ErrorBox message={getErrorMessage(error)} onRetry={retry} />}
        {data && metric !== 'errors' && size && (
          <PeriodBarChart
            rows={data.rows.map((r) => ({ label: r.label ?? '', value: r.value ?? null, kpi: r.kpi }))}
            unit={metric === 'output' ? 'object' : '%'}
            percent={metric === 'quality'}
            width={size.w}
            height={size.h}
          />
        )}
        {data &&
          metric === 'errors' &&
          (data.rows.length === 0 ? (
            <p className="py-10 text-center text-sm text-[#6B6B6B]">Chưa có lỗi được ghi trong khoảng này.</p>
          ) : (
            <div className="space-y-3">
              <div className="flex gap-4 text-xs text-[#6B6B6B]">
                <span className="flex items-center gap-1.5">
                  <span className="size-2.5 rounded-sm bg-[#E04F16]" /> QC1 trả về
                </span>
                <span className="flex items-center gap-1.5">
                  <span className="size-2.5 rounded-sm bg-[#1570EF]" /> QC2 trả về
                </span>
              </div>
              <StackedBars
                colors={['#E04F16', '#1570EF']}
                rows={data.rows.map((r) => ({
                  label: r.category ?? '',
                  parts: [r.qc1 ?? 0, r.qc2 ?? 0],
                  total: r.total ?? 0,
                  percent: r.percent ?? null,
                }))}
              />
            </div>
          ))}
      </div>
    </section>
  )
}

const ROLES: { value: LeaderboardRole; label: string }[] = [
  { value: 'anno', label: 'Anno' },
  { value: 'qc1', label: 'QC1' },
  { value: 'qc2', label: 'QC2' },
  { value: 'team', label: 'Team' },
]
/** Ngày / Tuần / Tháng của bảng xếp hạng = hôm nay / 7 ngày / 30 ngày gần nhất. */
const PERIOD_DAYS: Record<Period, LeaderboardDays> = { day: 1, week: 7, month: 30 }

/** Cột của từng tab: tiêu đề cột Giá trị / KPI, hai cột phụ, chữ "Xếp theo …". */
const COLUMNS: Record<
  LeaderboardRole,
  { value: string; sortBy: string; extra: [string, (r: LeaderboardRow) => string][] }
> = {
  anno: {
    value: 'Sản lượng / KPI',
    sortBy: 'object đã làm',
    extra: [
      ['Job đã nộp', (r) => num(r.submitted)],
      ['Đạt QC1 lần đầu', (r) => pct(r.first_pass)],
    ],
  },
  qc1: {
    value: 'Lượt kiểm / KPI',
    sortBy: 'lượt kiểm',
    extra: [
      ['Trả về', (r) => num(r.returned)],
      ['Tỉ lệ trả về', (r) => pct(r.return_rate)],
    ],
  },
  qc2: {
    value: 'Lượt chấm / KPI',
    sortBy: 'lượt chấm',
    extra: [
      ['Lỗi đã ghi', (r) => num(r.errors)],
      ['Tỉ lệ đạt', (r) => pct(r.pass_rate)],
    ],
  },
  team: {
    value: 'Sản lượng / KPI',
    sortBy: 'object đã làm',
    extra: [
      ['Job đã nộp', (r) => num(r.submitted)],
      ['Đạt QC1 lần đầu', (r) => pct(r.first_pass)],
    ],
  },
}

function RankBadge({ rank }: { rank: number }) {
  return (
    <span
      className={cx(
        'flex size-7 items-center justify-center rounded-lg text-xs font-semibold',
        rank === 1 ? 'bg-[#EAF2FD] text-[#1570EF]' : 'bg-[#F1F0F1] text-[#525252]',
      )}>
      {rank}
    </span>
  )
}

function ValueCell({ row }: { row: LeaderboardRow }) {
  const reached = (row.percent ?? 0) >= 100
  return (
    <div className="w-36">
      <div className="flex items-baseline justify-between text-xs">
        <span className="font-semibold text-[#141414]">
          {num(row.value)}/{num(row.target)}
        </span>
        <span className={cx('font-semibold', reached ? 'text-[#067647]' : 'text-[#1570EF]')}>
          {row.percent == null ? '—' : `${Math.round(row.percent)}%`}
        </span>
      </div>
      <div className="mt-1 h-1.5 overflow-hidden rounded-full bg-[#ECEBEC]">
        <div
          className={cx('h-full rounded-full', reached ? 'bg-[#17B26A]' : 'bg-[#1570EF]')}
          style={{ width: `${Math.min(100, row.percent ?? 0)}%` }}
        />
      </div>
    </div>
  )
}

/** Bảng xếp hạng dạng bảng: tab Anno / QC1 / QC2 / Team, kỳ Ngày / Tuần / Tháng. */
export function LeaderboardTableCard() {
  const { projectId: orgId } = useProject()
  const navigate = useNavigate()
  const [period, setPeriod] = useState<Period>('day')
  const [role, setRole] = useState<LeaderboardRole>('anno')
  const { data, error, isLoading, retry } = useLeaderboard(PERIOD_DAYS[period], role)
  const cols = COLUMNS[role]
  const today = new Date().toISOString()
  const range = data ? (data.days === 1 ? dayMonth(today) : `${dayMonth(data.start)} – ${dayMonth(today)}`) : ''
  const open = (row: LeaderboardRow) =>
    navigate(
      row.user
        ? `/projects/${orgId}/people/members?user=${row.user.id}`
        : `/projects/${orgId}/people/teams?team=${row.team?.id}`,
    )

  return (
    <section className="flex min-h-90 flex-col rounded-2xl border border-[#ECEBEC] bg-white p-5 xl:min-h-0">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-lg font-semibold">Bảng xếp hạng</h2>
        <PeriodTabs value={period} onChange={setPeriod} />
      </div>
      <div className="mt-3">
        <BigTabs label="Vai trò" value={role} options={ROLES} onChange={setRole} stretch />
      </div>
      <div className="mt-3 min-h-0 flex-1 overflow-y-auto">
        {isLoading && <Loading />}
        {error != null && <ErrorBox message={getErrorMessage(error)} onRetry={retry} />}
        {data && (
          <table className="w-full border-collapse text-sm">
            <thead className="sticky top-0 z-10">
              <tr className="bg-[#F5F5F5] text-left text-xs text-[#525252]">
                <th className="rounded-l-lg py-2.5 pl-3 font-semibold">Hạng</th>
                <th className="py-2.5 font-semibold">{role === 'team' ? 'Team' : 'Nhân sự'}</th>
                <th className="py-2.5 font-semibold">{cols.value}</th>
                {cols.extra.map(([label], i) => (
                  <th
                    key={label}
                    className={cx(
                      'py-2.5 text-right font-semibold',
                      i === cols.extra.length - 1 && 'rounded-r-lg pr-3',
                    )}>
                    {label}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {data.rows.length === 0 && (
                <tr>
                  <td colSpan={5} className="py-10 text-center text-[#6B6B6B]">
                    {role === 'team' ? 'Chưa có team.' : 'Chưa có nhân sự ở vị trí này.'}
                  </td>
                </tr>
              )}
              {data.rows.map((row) => (
                <tr
                  key={row.user?.id ?? `t${row.team?.id}`}
                  onClick={() => open(row)}
                  className="cursor-pointer border-b border-[#ECEBEC] transition-colors last:border-0 hover:bg-[#FAFAFA]">
                  <td className="py-3 pl-3">
                    <RankBadge rank={row.rank} />
                  </td>
                  <td className="max-w-44 py-3 pr-3">
                    <span className="block truncate font-semibold text-[#141414]">
                      {row.user?.full_name ?? row.team?.name}
                    </span>
                    {role === 'team' && <span className="text-xs text-[#6B6B6B]">{row.members ?? 0} thành viên</span>}
                  </td>
                  <td className="py-3 pr-3">
                    <ValueCell row={row} />
                  </td>
                  {cols.extra.map(([label, get], i) => (
                    <td
                      key={label}
                      className={cx('py-3 text-right font-semibold', i === cols.extra.length - 1 && 'pr-3')}>
                      {get(row)}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
      <div className="mt-2 flex items-center justify-between gap-3 border-t border-[#ECEBEC] pt-3 text-xs text-[#6B6B6B]">
        <span>Xếp theo {cols.sortBy} giảm dần</span>
        <span>{range}</span>
        <Link
          to={`/projects/${orgId}/people/${role === 'team' ? 'teams' : 'members'}`}
          className="flex items-center gap-0.5 text-sm font-semibold text-[#1570EF]!">
          Xem thêm <ChevronRight className="size-4" />
        </Link>
      </div>
    </section>
  )
}
