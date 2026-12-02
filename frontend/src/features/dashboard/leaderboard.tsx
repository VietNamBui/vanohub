import { ArrowDown, ArrowUp, Calendar, ChevronSelectorVertical } from '@untitledui/icons'
import { Dropdown } from '../../shared/ui/Dropdown'
import { cx } from '../../utils/cx'
import type { LeaderboardDays } from './api'
import { PERIOD_OPTIONS, type SortDir } from './leaderboardData'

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
