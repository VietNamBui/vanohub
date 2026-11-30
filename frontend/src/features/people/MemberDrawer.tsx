import { getErrorMessage } from '../../shared/api/errors'
import { apiClient } from '../../shared/api/client'
import { useRequest } from '../../shared/hooks/useRequest'
import { KpiBarChart } from '../../shared/ui/charts'
import { dayMonth, formatNumber } from '../../shared/ui/format'
import { Avatar, Badge, Button, Drawer, ErrorBox, Loading, Ring } from '../../shared/ui/primitives'
import type { Job } from '../jobs/types'
import { useProject } from '../projects/projectContext'
import { MemberStatusDot, PositionBadges } from './components'
import type { OrgMember } from './types'

interface MemberDetail extends OrgMember {
  daily: { date: string; value: number }[]
  stat: { label: string; value: number | null; unit: string }
  held_jobs: Job[]
}

const STATUS_TEXT: Record<string, string> = {
  pending_annotation: 'Chờ làm', annotating: 'Đang làm', rework: 'Đang sửa', pending_qc1: 'Chờ QC1',
  qc1_reviewing: 'Đang QC1', pending_qc2: 'Chờ QC2',
}

/** Chi tiết nhân sự (thiết kế p.34): KPI ngày, sản lượng 14 ngày, job đang giữ; Nghỉ việc / Xoá / Đổi vị trí. */
export default function MemberDrawer({ userId, onClose, onChangePosition, onRemove, onOffboard }: {
  userId: number
  onClose: () => void
  onChangePosition: (m: OrgMember) => void
  onRemove: (m: OrgMember) => void
  onOffboard?: (m: OrgMember) => void
}) {
  const { projectId: orgId, project } = useProject()
  const { data: m, error, isLoading, retry } = useRequest(`member-detail:${orgId}:${userId}`,
    async () => (await apiClient.get<MemberDetail>(`/projects/${orgId}/members/${userId}/detail/`)).data)
  const unit = m?.kpi.unit === 'object' ? 'object' : 'job'
  const isPm = m?.direct_roles.includes('project_manager')

  return (
    <Drawer title={m?.user.full_name ?? 'Nhân sự'} subtitle={m && `@${m.user.username} · Org ${project.name}`} onClose={onClose}
            footer={m && !isPm && (
              <>
                {onOffboard && <Button variant="secondary" className="h-11" onClick={() => onOffboard(m)}>Nghỉ việc</Button>}
                <Button variant="danger" className="h-11 flex-1" onClick={() => onRemove(m)}>Xoá nhân sự</Button>
                <Button variant="primary" className="h-11 flex-1" onClick={() => onChangePosition(m)}>Đổi vị trí</Button>
              </>
            )}>
      {isLoading && <Loading />}
      {error != null && <div className="p-6"><ErrorBox message={getErrorMessage(error)} onRetry={retry} /></div>}
      {m && (
        <div className="space-y-5 p-6">
          <div className="flex items-center gap-4">
            <Avatar name={m.user.full_name} size="lg" className="size-16 text-2xl" />
            <div className="min-w-0 flex-1">
              <div className="flex flex-wrap items-center gap-2"><PositionBadges roles={m.direct_roles} /><MemberStatusDot status={m.status} /></div>
              <p className="mt-1.5 text-sm">{m.team?.name ?? 'Chưa có team'}</p>
            </div>
            <div className="flex flex-col items-center">
              <span className="relative flex items-center justify-center">
                <Ring
                  value={m.kpi.percent ?? 0}
                  tone={m.kpi.percent == null ? 'gray' : m.kpi.percent >= 100 ? 'green' : 'blue'}
                  size={64}
                />
                <span className="absolute text-sm font-bold">{m.kpi.percent != null ? `${m.kpi.percent}%` : '—'}</span>
              </span>
              <span className="mt-1 text-xs text-[#6B6B6B]">KPI ngày</span>
            </div>
          </div>
          <div className="grid grid-cols-3 gap-2">
            <Box
              label="Hôm nay"
              value={m.kpi.target != null ? `${formatNumber(m.kpi.value)}/${formatNumber(m.kpi.target)}` : formatNumber(m.kpi.value)}
              sub={unit}
            />
            <Box label={m.stat.label} value={m.stat.value === null ? '—' : `${String(m.stat.value).replace('.', ',')}${m.stat.unit === '%' ? '%' : ''}`}
                 sub={m.stat.unit === '%' ? '7 ngày' : `${m.stat.unit} · 7 ngày`} />
            <Box label="Job đang giữ" value={String(m.held.total)} sub="job" />
          </div>
          <div>
            <p className="mb-1 flex justify-between text-sm">
              <b>Sản lượng 14 ngày</b>
              <span className="text-[#6B6B6B]">
                {m.kpi.target != null ? `KPI ${formatNumber(m.kpi.target)} ${unit}/ngày` : 'Chưa đặt chỉ tiêu'}
              </span>
            </p>
            <KpiBarChart rows={m.daily} kpi={m.kpi.target} unit={unit} />
          </div>
          <div>
            <p className="mb-2 flex justify-between text-sm"><b>Job đang giữ</b><span className="text-[#6B6B6B]">{m.held_jobs.length} job</span></p>
            <div className="space-y-2">
              {m.held_jobs.length === 0 && <p className="text-sm text-[#6B6B6B]">Không giữ job nào.</p>}
              {m.held_jobs.map((j) => (
                <div key={j.id} className="rounded-xl bg-[#F4F3F4] px-4 py-2.5">
                  <p className="flex items-center gap-3 text-sm"><b>{j.code}</b><span className="flex-1 truncate">{j.batch_name}</span><span className="text-xs text-[#6B6B6B]">hạn {dayMonth(j.deadline)}</span></p>
                  <p className="mt-0.5 flex justify-between text-xs text-[#6B6B6B]">{STATUS_TEXT[j.status] ?? j.status_label}{j.is_overdue && <Badge tone="pink">Quá hạn</Badge>}</p>
                </div>
              ))}
            </div>
          </div>
        </div>
      )}
    </Drawer>
  )
}

function Box({ label, value, sub }: { label: string; value: string; sub: string }) {
  return (
    <div className="rounded-xl border border-[#ECEBEC] bg-[#F7F6F7] p-3">
      <p className="text-xs text-[#6B6B6B]">{label}</p>
      <p className="text-lg font-bold">{value}</p>
      <p className="text-xs text-[#6B6B6B]">{sub}</p>
    </div>
  )
}
