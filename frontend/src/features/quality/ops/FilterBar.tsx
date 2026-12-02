import { Calendar, Check, ChevronDown, File02, Folder, Users01 } from '@untitledui/icons'
import type { ReactNode } from 'react'
import { Button as AriaButton, ListBox, ListBoxItem, Popover, Select, SelectValue } from 'react-aria-components'
import { useRequest } from '../../../shared/hooks/useRequest'
import { POPOVER_ANIM } from '../../../shared/ui/primitives'
import { cx } from '../../../utils/cx'
import { listDataProjects, listDataTasks } from '../../data/api'
import type { QualityFilters } from '../../dashboard/api'
import { useProject } from '../../projects/projectContext'
import { listTeams } from '../../teams/api'

/** Giá trị "tất cả" của một ô lọc (react-aria cần khoá khác rỗng). */
const ALL = 'all'

/**
 * Một ô lọc: nhãn nhỏ ở trên, giá trị đang chọn ở dưới; bấm mở danh sách có dấu ✓ ở mục đang chọn.
 * active = đang lọc (khác "Tất cả…") → viền và chữ xanh để nhìn là biết đang lọc gì.
 */
function FilterSelect({
  label,
  icon,
  value,
  options,
  onChange,
  active,
}: {
  label: string
  icon: ReactNode
  value: string
  options: { value: string; label: string }[]
  onChange: (v: string) => void
  active: boolean
}) {
  return (
    <Select
      aria-label={label}
      selectedKey={value}
      onSelectionChange={(key) => key != null && onChange(String(key))}
      className="min-w-0">
      <AriaButton
        className={cx(
          'group flex h-12 min-w-40 max-w-60 items-center gap-2.5 rounded-xl border bg-white pl-3 pr-2.5 text-left outline-none transition-colors',
          'hover:bg-[#F7F7F7] focus-visible:ring-2 focus-visible:ring-[#1570EF]',
          'in-data-open:border-[#1570EF] in-data-open:ring-2 in-data-open:ring-[#B2CCFF]',
          active ? 'border-[#84ADFF] bg-[#F5F8FF]' : 'border-[#E3E2E3]',
        )}>
        <span
          className={cx(
            'flex size-7 shrink-0 items-center justify-center rounded-lg [&>svg]:size-4',
            active ? 'bg-[#EAF2FD] text-[#1570EF]' : 'bg-[#F1F0F1] text-[#6B6B6B]',
          )}>
          {icon}
        </span>
        <span className="min-w-0 flex-1">
          <span className="block text-[11px] leading-4 text-[#6B6B6B]">{label}</span>
          {/* Chỉ lấy chữ của mục đang chọn — mặc định SelectValue vẽ lại cả dòng trong danh sách (kèm dấu ✓). */}
          <SelectValue
            className={cx(
              'block truncate text-sm font-semibold leading-5',
              active ? 'text-[#1570EF]' : 'text-[#141414]',
            )}>
            {({ selectedText }) => selectedText}
          </SelectValue>
        </span>
        <ChevronDown className="size-4 shrink-0 text-[#6B6B6B] transition-transform duration-200 in-data-open:rotate-180" />
      </AriaButton>
      <Popover
        placement="bottom start"
        offset={6}
        className={cx(
          'max-h-80 min-w-(--trigger-width) overflow-y-auto rounded-2xl border border-[#ECEBEC] bg-white p-1.5 shadow-lg outline-none',
          POPOVER_ANIM,
        )}>
        <ListBox className="outline-none">
          {options.map((o) => (
            <ListBoxItem
              key={o.value}
              id={o.value}
              textValue={o.label}
              className={cx(
                'flex cursor-pointer items-center gap-2.5 rounded-xl px-3 py-2 text-sm text-[#141414] outline-none transition-colors',
                'hover:bg-[#F7F7F7] focus:bg-[#F7F7F7] selected:bg-[#EAF2FD] selected:font-semibold selected:text-[#1570EF]',
              )}>
              {({ isSelected }) => (
                <>
                  <span className="max-w-72 flex-1 truncate">{o.label}</span>
                  <Check className={cx('size-4 shrink-0', !isSelected && 'invisible')} />
                </>
              )}
            </ListBoxItem>
          ))}
        </ListBox>
      </Popover>
    </Select>
  )
}

/** Bộ lọc chung của Chất lượng: Project · Task · Team · Thời gian. */
export default function FilterBar({
  value,
  onChange,
  actions,
}: {
  value: QualityFilters
  onChange: (f: QualityFilters) => void
  actions?: ReactNode
}) {
  const { projectId: orgId } = useProject()
  const projects = useRequest(`data-projects:${orgId}`, () => listDataProjects(orgId)).data ?? []
  const tasks = useRequest(`data-tasks:${orgId}`, () => listDataTasks(orgId)).data ?? []
  const teams = useRequest(`teams:${orgId}`, () => listTeams(orgId)).data ?? []
  const num = (v: string) => (v === ALL ? null : Number(v))
  const key = (id: number | null | undefined) => (id == null ? ALL : String(id))
  return (
    <div className="mb-4 flex flex-wrap items-center gap-2">
      <FilterSelect
        label="Project"
        icon={<Folder />}
        value={key(value.project)}
        active={value.project != null}
        onChange={(v) => onChange({ ...value, project: num(v), task: null })}
        options={[
          { value: ALL, label: 'Tất cả project' },
          ...projects.map((p) => ({ value: String(p.id), label: p.name })),
        ]}
      />
      <FilterSelect
        label="Task"
        icon={<File02 />}
        value={key(value.task)}
        active={value.task != null}
        onChange={(v) => onChange({ ...value, task: num(v) })}
        options={[
          { value: ALL, label: 'Tất cả task' },
          ...tasks
            .filter((t) => !value.project || t.dataset === value.project)
            .map((t) => ({ value: String(t.id), label: t.name })),
        ]}
      />
      <FilterSelect
        label="Team"
        icon={<Users01 />}
        value={key(value.team)}
        active={value.team != null}
        onChange={(v) => onChange({ ...value, team: num(v) })}
        options={[{ value: ALL, label: 'Tất cả team' }, ...teams.map((t) => ({ value: String(t.id), label: t.name }))]}
      />
      <div className="ml-auto flex items-center gap-2">
        <FilterSelect
          label="Thời gian"
          icon={<Calendar />}
          value={String(value.days)}
          active={false}
          onChange={(v) => onChange({ ...value, days: Number(v) })}
          options={[3, 7, 14, 30].map((d) => ({ value: String(d), label: `${d} ngày` }))}
        />
        {actions}
      </div>
    </div>
  )
}
