import { ChevronDown } from '@untitledui/icons'
import type { ReactNode } from 'react'
import { useRequest } from '../../../shared/hooks/useRequest'
import { listDataProjects, listDataTasks } from '../../data/api'
import type { QualityFilters } from '../../dashboard/api'
import { useProject } from '../../projects/projectContext'
import { listTeams } from '../../teams/api'

function Box({
  label,
  value,
  onChange,
  children,
}: {
  label: string
  value: string
  onChange: (v: string) => void
  children: ReactNode
}) {
  return (
    <label className="relative flex h-12 min-w-[140px] flex-col justify-center rounded-xl border border-[#E3E2E3] bg-white px-3 pr-8">
      <span className="text-[11px] text-[#6B6B6B]">{label}</span>
      <select
        value={value}
        onChange={(e) => onChange(e.target.value)}
        className="cursor-pointer appearance-none bg-transparent text-sm outline-none">
        {children}
      </select>
      <ChevronDown className="pointer-events-none absolute right-3 top-1/2 size-4 -translate-y-1/2" />
    </label>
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
  const num = (v: string) => (v ? Number(v) : null)
  return (
    <div className="mb-4 flex flex-wrap items-center gap-2">
      <Box
        label="Project"
        value={String(value.project ?? '')}
        onChange={(v) => onChange({ ...value, project: num(v), task: null })}>
        <option value="">Tất cả project</option>
        {projects.map((p) => (
          <option key={p.id} value={p.id}>
            {p.name}
          </option>
        ))}
      </Box>
      <Box label="Task" value={String(value.task ?? '')} onChange={(v) => onChange({ ...value, task: num(v) })}>
        <option value="">Tất cả task</option>
        {tasks
          .filter((t) => !value.project || t.dataset === value.project)
          .map((t) => (
            <option key={t.id} value={t.id}>
              {t.name}
            </option>
          ))}
      </Box>
      <Box label="Team" value={String(value.team ?? '')} onChange={(v) => onChange({ ...value, team: num(v) })}>
        <option value="">Tất cả team</option>
        {teams.map((t) => (
          <option key={t.id} value={t.id}>
            {t.name}
          </option>
        ))}
      </Box>
      <div className="ml-auto flex items-center gap-2">
        <Box label="Thời gian" value={String(value.days)} onChange={(v) => onChange({ ...value, days: Number(v) })}>
          {[3, 7, 14, 30].map((d) => (
            <option key={d} value={d}>
              {d} ngày
            </option>
          ))}
        </Box>
        {actions}
      </div>
    </div>
  )
}
