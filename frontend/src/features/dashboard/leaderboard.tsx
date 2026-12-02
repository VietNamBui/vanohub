import { ArrowDown, ArrowUp, Calendar, ChevronRight, ChevronSelectorVertical } from '@untitledui/icons'
import { useState } from 'react'
import { getErrorMessage } from '../../shared/api/errors'
import { useElementSize } from '../../shared/hooks/useElementSize'
import { Dropdown } from '../../shared/ui/Dropdown'
import { formatNumber } from '../../shared/ui/format'
import { Drawer, ErrorBox, Loading, Progress } from '../../shared/ui/primitives'
import { cx } from '../../utils/cx'
import type { Leaderboard, LeaderboardDays, LeaderboardRow } from './api'
import { PERIOD_OPTIONS, periodLabel, useLeaderboard, type SortDir } from './leaderboardData'

/** Chọn khoảng: Hôm nay / 3 ngày / 7 ngày / 1 tháng. icon = false bỏ biểu tượng lịch cho chỗ hẹp. */
export function PeriodDropdown({
  value,
  onChange,
  icon = true,
}: {
  value: LeaderboardDays
  onChange: (d: LeaderboardDays) => void
  icon?: boolean
}) {
  return (
    <Dropdown<LeaderboardDays>
      label="Khoảng thời gian"
      icon={icon ? <Calendar /> : undefined}
      value={value}
      options={PERIOD_OPTIONS}
      onChange={onChange}
    />
  )
}

/** Tiêu đề cột bấm được để sắp xếp (mũi tên cho biết đang sắp theo chiều nào). */
export function SortableTh({
  children,
  dir,
  onClick,
  className,
}: {
  children: React.ReactNode
  dir: SortDir
  onClick: () => void
  className?: string
}) {
  const Icon = dir === 'desc' ? ArrowDown : dir === 'asc' ? ArrowUp : ChevronSelectorVertical
  return (
    <th
      aria-sort={dir === 'desc' ? 'descending' : dir === 'asc' ? 'ascending' : 'none'}
      className={cx('border-b border-[#ECEBEC] py-1.5 pr-3 text-left text-xs font-normal text-[#6B6B6B]', className)}>
      <button
        type="button"
        onClick={onClick}
        title={dir === 'desc' ? 'Đang xếp nhiều → ít' : dir === 'asc' ? 'Đang xếp ít → nhiều' : 'Bấm để sắp xếp'}
        className={cx(
          'inline-flex items-center gap-1 rounded-md px-1.5 py-1 -ml-1.5 transition-colors hover:bg-[#F1F0F1]',
          dir && 'font-semibold text-[#1570EF]',
        )}>
        {children}
        <Icon className="size-3.5" />
      </button>
    </th>
  )
}

const MEDAL = ['bg-[#FEF0C7] text-[#B54708]', 'bg-[#F2F4F7] text-[#475467]', 'bg-[#FBE8DB] text-[#B93815]']

function RankBadge({ rank, small = false }: { rank: number; small?: boolean }) {
  return (
    <span
      className={cx(
        'flex shrink-0 items-center justify-center rounded-full font-bold',
        small ? 'size-5 text-[10px]' : 'size-7 text-xs',
        MEDAL[rank - 1] ?? 'text-[#6B6B6B]',
      )}>
      {rank}
    </span>
  )
}

/** Một người trong danh sách "Xem tất cả". */
function Row({ row, target }: { row: LeaderboardRow; target: number }) {
  const pct = row.percent ?? 0
  return (
    <div className="flex items-center gap-3">
      <RankBadge rank={row.rank} />
      <span className="min-w-0 flex-1">
        <span className="flex items-baseline justify-between gap-2 text-sm">
          <b className="truncate">{row.user.full_name}</b>
          <b className="shrink-0">{formatNumber(row.objects)}</b>
        </span>
        <Progress
          className="mt-1"
          value={target ? (row.objects * 100) / target : 0}
          tone={pct >= 100 ? 'green' : 'blue'}
        />
        <span className="mt-0.5 block truncate text-xs text-[#6B6B6B]">
          {row.team?.name ?? 'Chưa có team'} · {pct}% KPI
        </span>
      </span>
    </div>
  )
}

/** Bề rộng tối thiểu một cột (px) — để tính số người vừa khung. */
const COL_W = 46
/** Màu cột: cùng quy ước với biểu đồ Sản lượng ở khối Phân tích. */
const BAR = { reached: '#8EC0F5', below: '#E8A2CB', active: '#1570EF' }

/**
 * Dashboard › Bảng xếp hạng dạng cột: mỗi người một cột (cao theo số object), dưới chân cột là hạng + tên.
 * Đường nét đứt = KPI một người trong khoảng đang chọn (khi nằm trong thang). Chỉ hiện số người vừa chiều ngang, cả bảng ở "Xem tất cả".
 */
export function LeaderboardCard() {
  const [days, setDays] = useState<LeaderboardDays>(1)
  const [open, setOpen] = useState(false)
  const [active, setActive] = useState<number | null>(null)
  const { data, error, isLoading, retry } = useLeaderboard(days)
  const [box, rect] = useElementSize<HTMLDivElement>()
  const fit = rect ? Math.max(3, Math.floor(rect.w / COL_W)) : 6
  const shown = data?.rows.slice(0, fit) ?? []
  const target = data?.target ?? 0
  // Thang theo người nhiều object nhất (chừa 15% cho số trên đầu cột) để dễ so giữa các người.
  // KPI cao hơn thang thì không vẽ đường KPI (cột sẽ bị ép phẳng), chỉ ghi số KPI ở chú thích.
  const max = Math.max(1, ...shown.map((r) => r.objects)) * 1.15
  const kpiInScale = target > 0 && target <= max
  const height = (v: number) => `${(v * 100) / max}%`

  return (
    <section className="flex h-full min-h-105 flex-col rounded-2xl border border-[#ECEBEC] bg-white p-5 xl:min-h-0">
      <div className="flex items-center justify-between gap-2">
        <h2 className="whitespace-nowrap text-lg font-semibold">Bảng xếp hạng</h2>
        <PeriodDropdown value={days} onChange={setDays} icon={false} />
      </div>
      <div className="mt-2 flex flex-wrap gap-x-3 gap-y-1 text-xs text-[#6B6B6B]">
        <span>Số object · KPI {formatNumber(target)} / người</span>
        <span className="flex items-center gap-1">
          <span className="size-2 rounded-sm" style={{ background: BAR.reached }} />
          Đạt KPI
        </span>
        <span className="flex items-center gap-1">
          <span className="size-2 rounded-sm" style={{ background: BAR.below }} />
          Chưa đạt
        </span>
      </div>
      <div ref={box} className="mt-3 flex min-h-0 flex-1 flex-col">
        {isLoading && <Loading />}
        {error != null && <ErrorBox message={getErrorMessage(error)} onRetry={retry} />}
        {data && data.rows.length === 0 && (
          <p className="py-8 text-center text-sm text-[#6B6B6B]">Organization chưa có Anno.</p>
        )}
        {shown.length > 0 && (
          <>
            {/* Vùng cột: chân cột nằm trên vạch đáy, cao theo số object. */}
            <div className="relative flex min-h-24 flex-1 items-end gap-1.5 border-b border-[#ECEBEC]">
              {kpiInScale && (
                <div
                  className="pointer-events-none absolute inset-x-0 border-t-[1.5px] border-dashed border-[#17B26A]"
                  style={{ bottom: height(target) }}>
                  <span className="absolute -top-2.5 right-0 rounded-full bg-[#E7F6EC] px-1.5 text-[10px] font-semibold leading-5 text-[#067647]">
                    KPI {formatNumber(target)}
                  </span>
                </div>
              )}
              {shown.map((row, i) => {
                const isActive = active === row.user.id
                const reached = target > 0 && row.objects >= target
                return (
                  <button
                    key={row.user.id}
                    type="button"
                    aria-label={`Hạng ${row.rank}: ${row.user.full_name}, ${formatNumber(row.objects)} object`}
                    onMouseEnter={() => setActive(row.user.id)}
                    onMouseLeave={() => setActive(null)}
                    onFocus={() => setActive(row.user.id)}
                    onBlur={() => setActive(null)}
                    onClick={() => setOpen(true)}
                    className="relative flex h-full min-w-0 flex-1 flex-col items-center justify-end outline-none">
                    <span className="mb-1 text-[11px] font-semibold leading-none text-[#141414]">
                      {formatNumber(row.objects)}
                    </span>
                    <span
                      className="w-full max-w-7 rounded-t transition-colors"
                      style={{
                        height: height(row.objects),
                        minHeight: 2,
                        background: isActive ? BAR.active : reached ? BAR.reached : BAR.below,
                      }}
                    />
                    {isActive && (
                      <span
                        className={cx(
                          'absolute top-0 z-10 w-max max-w-48 rounded-xl border border-[#ECEBEC] bg-white px-3 py-2 text-left text-xs shadow-lg',
                          i < shown.length / 2 ? 'left-0' : 'right-0',
                        )}>
                        <b className="block truncate text-sm">{row.user.full_name}</b>
                        <span className="block text-[#6B6B6B]">{row.team?.name ?? 'Chưa có team'}</span>
                        <span className="mt-1 block">
                          <b>{formatNumber(row.objects)} object</b> · {row.percent ?? 0}% KPI
                        </span>
                      </span>
                    )}
                  </button>
                )
              })}
            </div>
            {/* Dưới chân mỗi cột: hạng + tên. */}
            <div className="flex gap-1.5 pt-2">
              {shown.map((row) => (
                <span key={row.user.id} className="flex min-w-0 flex-1 flex-col items-center gap-1">
                  <RankBadge rank={row.rank} small />
                  <span
                    title={row.user.full_name}
                    className={cx(
                      'line-clamp-2 w-full break-words text-center text-[11px] leading-tight',
                      active === row.user.id ? 'font-semibold text-[#1570EF]' : 'text-[#3D3D3D]',
                    )}>
                    {row.user.full_name}
                  </span>
                </span>
              ))}
            </div>
          </>
        )}
      </div>
      <button
        type="button"
        disabled={!data}
        onClick={() => setOpen(true)}
        className="group mt-3 flex items-center justify-center gap-1 border-t border-[#ECEBEC] pt-3 text-sm font-semibold text-[#1570EF]">
        Xem tất cả{data ? ` (${data.rows.length})` : ''}
        <ChevronRight className="size-4 transition-transform group-hover:translate-x-0.5" />
      </button>
      {open && data && <LeaderboardDrawer data={data} onClose={() => setOpen(false)} />}
    </section>
  )
}

function LeaderboardDrawer({ data, onClose }: { data: Leaderboard; onClose: () => void }) {
  return (
    <Drawer
      title="Bảng xếp hạng"
      subtitle={`Số object · ${periodLabel(data.days).toLowerCase()} · KPI ${formatNumber(data.target)} object / người`}
      onClose={onClose}>
      <div className="space-y-4 p-6">
        {data.rows.map((row) => (
          <Row key={row.user.id} row={row} target={data.target} />
        ))}
      </div>
    </Drawer>
  )
}
