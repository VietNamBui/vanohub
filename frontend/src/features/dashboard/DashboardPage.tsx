import { useState } from 'react'
import { Link } from 'react-router'
import { getErrorMessage } from '../../shared/api/errors'
import { useRequest } from '../../shared/hooks/useRequest'
import { elapsed, formatNumber, percent } from '../../shared/ui/format'
import { Badge, Button, Drawer, ErrorBox, Loading, Progress } from '../../shared/ui/primitives'
import { cx } from '../../utils/cx'
import AssignJobsDialog from '../data/dialogs/AssignJobsDialog'
import type { Job } from '../jobs/types'
import { listOrgMembers } from '../people/api'
import { useProject } from '../projects/projectContext'
import { getDashboard, type Dashboard } from './api'
import { LeaderboardTableCard, OutputCard } from './DashboardPanels'
import DataQueueBoard from './DataQueueBoard'

/** Dashboard PM: 4 ô số liệu · Luồng Job · Sản lượng theo ngày / tuần / tháng · Bảng xếp hạng. */
export default function DashboardPage() {
  const { projectId: orgId } = useProject()
  const { data, error, isLoading, retry } = useRequest(`dashboard:${orgId}`, () => getDashboard(orgId))
  const [drawer, setDrawer] = useState<'done' | 'overdue' | 'output' | null>(null)
  const [reassigning, setReassigning] = useState<Job | null>(null)

  if (isLoading) return <Loading />
  if (error != null || !data) return <ErrorBox message={getErrorMessage(error)} onRetry={retry} />

  const fpy = data.fpy.value
  return (
    <div className="space-y-3 xl:flex xl:h-full xl:flex-col xl:gap-3 xl:space-y-0">
      <div className="grid gap-3 sm:grid-cols-2 xl:shrink-0 xl:grid-cols-4">
        <Tile
          dot="bg-[#1570EF]"
          label="Tổng object hôm nay"
          value={formatNumber(data.output_today)}
          valueColor="text-[#1570EF]"
          unit="object"
          onClick={() => setDrawer('output')}
        />
        <Tile
          dot="bg-[#17B26A]"
          label="Tổng job đã hoàn thành"
          value={formatNumber(data.jobs_done)}
          valueColor="text-[#067647]"
          unit={`/ ${formatNumber(data.jobs_total)} job`}
          onClick={() => setDrawer('done')}
        />
        <Tile
          dot="bg-[#C11574]"
          label="Tổng job quá hạn"
          value={formatNumber(data.overdue)}
          valueColor="text-[#C11574]"
          unit="job"
          onClick={() => setDrawer('overdue')}
        />
        <Tile
          dot="bg-[#6938EF]"
          label="FPY toàn bộ job"
          value={fpy == null ? '—' : `${fpy.toLocaleString('vi-VN')}%`}
          valueColor="text-[#6938EF]"
          unit={fpy == null ? 'chưa có job qua QC1' : 'đạt ngay lần đầu'}
          to={`/projects/${orgId}/quality/overview`}
        />
      </div>
      <div className="xl:shrink-0">
        <DataQueueBoard />
      </div>
      <div className="grid gap-3 xl:min-h-0 xl:flex-1 xl:grid-cols-2">
        <OutputCard />
        <LeaderboardTableCard />
      </div>
      {drawer === 'done' && <DoneDrawer data={data} onClose={() => setDrawer(null)} />}
      {drawer === 'overdue' && (
        <OverdueDrawer
          data={data}
          onClose={() => setDrawer(null)}
          onReassign={(job) => {
            setDrawer(null)
            setReassigning(job)
          }}
        />
      )}
      {drawer === 'output' && <OutputDrawer data={data} onClose={() => setDrawer(null)} />}
      {reassigning && (
        <AssignJobsDialog
          jobs={[reassigning]}
          taskName={reassigning.batch_name}
          onClose={() => setReassigning(null)}
          onDone={() => {
            setReassigning(null)
            retry()
          }}
        />
      )}
    </div>
  )
}

/** Ô số liệu: chấm màu + nhãn, số lớn cùng màu, đơn vị nhỏ. Bấm mở ngăn chi tiết (hoặc sang trang khác). */
function Tile({
  dot,
  label,
  value,
  valueColor,
  unit,
  onClick,
  to,
}: {
  dot: string
  label: string
  value: string
  valueColor: string
  unit: string
  onClick?: () => void
  to?: string
}) {
  const body = (
    <>
      <span className="flex items-center gap-2 text-[15px] font-semibold text-[#3D3D3D]">
        <span className={cx('size-2 shrink-0 rounded-full', dot)} />
        <span className="truncate">{label}</span>
      </span>
      <span className="mt-0.5 flex items-baseline gap-2">
        <span className={cx('text-[30px] font-bold leading-tight', valueColor)}>{value}</span>
        <span className="truncate text-sm text-[#525252]">{unit}</span>
      </span>
    </>
  )
  const cls =
    'block rounded-2xl border border-[#ECEBEC] bg-white px-5 py-2.5 text-left transition-shadow hover:shadow-md'
  return to ? (
    <Link to={to} className={cx(cls, 'text-[#141414]!')}>
      {body}
    </Link>
  ) : (
    <button type="button" onClick={onClick} className={cls}>
      {body}
    </button>
  )
}

function DoneDrawer({ data, onClose }: { data: Dashboard; onClose: () => void }) {
  const pct = percent(data.jobs_done, data.jobs_total)
  return (
    <Drawer title="Job hoàn thành" subtitle="Tiến độ toàn Organization" onClose={onClose}>
      <div className="p-6">
        <div className="rounded-2xl border border-[#ECEBEC] bg-[#F7F6F7] p-4">
          <p className="text-sm text-[#6B6B6B]">Tổng số Job đã hoàn thành</p>
          <p className="mt-1 flex items-baseline justify-between">
            <span className="text-3xl font-bold">
              {data.jobs_done} / {data.jobs_total}
            </span>
            <span className="text-xl font-semibold text-[#1570EF]">{pct}%</span>
          </p>
          <Progress className="mt-3" value={pct} />
        </div>
        <h3 className="mb-2 mt-6 font-semibold">Tiến độ theo Task</h3>
        {data.tasks.map((t) => {
          const p = percent(t.done, t.total)
          return (
            <div key={t.id} className="border-b border-[#ECEBEC] py-3">
              <p className="flex justify-between text-sm">
                <b>{t.name}</b>
                <span className="text-[#6B6B6B]">
                  {t.done}/{t.total} job
                </span>
              </p>
              <div className="mt-2 flex items-center gap-3">
                <Progress value={p} tone={p >= 100 ? 'green' : 'blue'} />
                <span className="w-10 text-right text-xs font-semibold">{p}%</span>
              </div>
            </div>
          )
        })}
      </div>
    </Drawer>
  )
}

function OverdueDrawer({
  data,
  onClose,
  onReassign,
}: {
  data: Dashboard
  onClose: () => void
  onReassign: (job: Job) => void
}) {
  return (
    <Drawer title="Job quá hạn" subtitle={`${data.overdue} job cần xử lý`} onClose={onClose}>
      <div className="space-y-3 p-6">
        {data.overdue_jobs.length === 0 && <p className="text-sm text-[#6B6B6B]">Không có job quá hạn.</p>}
        {data.overdue_jobs.map((job) => {
          const holder = job.stage === 'qc1' ? job.qc1_reviewer : job.annotator
          return (
            <div key={job.id} className="rounded-2xl border border-[#ECEBEC] p-4">
              <p className="flex items-center justify-between">
                <b>{job.code}</b>
                <Badge tone="pink">+{elapsed(job.deadline)}</Badge>
              </p>
              <p className="text-sm">{job.batch_name}</p>
              <p className="mt-1 flex items-center gap-3 text-sm text-[#6B6B6B]">
                <span className="min-w-0 flex-1 truncate">{holder?.full_name ?? 'Chưa giao'}</span>
                <Badge tone={job.stage === 'qc1' ? 'orange' : 'purple'}>{job.stage === 'qc1' ? 'QC1' : 'Anno'}</Badge>
                <Button size="sm" variant="ghost" className="bg-[#EAF2FD]" onClick={() => onReassign(job)}>
                  Giao lại
                </Button>
              </p>
            </div>
          )
        })}
      </div>
    </Drawer>
  )
}

function OutputDrawer({ data, onClose }: { data: Dashboard; onClose: () => void }) {
  const { projectId: orgId } = useProject()
  const { data: members } = useRequest(`org-members:${orgId}`, () => listOrgMembers(orgId))
  const annos = (members ?? [])
    .filter((m) => m.direct_roles.includes('annotator'))
    .sort((a, b) => b.today.anno - a.today.anno)
  const pct = percent(data.output_today, data.team_kpi)
  const max = Math.max(data.kpi_person * 2, ...annos.map((m) => m.today.anno), 1)
  return (
    <Drawer title="Sản lượng hôm nay" subtitle="Kết quả theo Anno" onClose={onClose}>
      <div className="p-6">
        <div className="rounded-2xl border border-[#ECEBEC] bg-[#F7F6F7] p-4">
          <p className="text-3xl font-bold">{formatNumber(data.output_today)} object</p>
          <p className="mt-2 flex justify-between text-sm">
            <span className="text-[#6B6B6B]">KPI {formatNumber(data.team_kpi)} object</span>
            <span className={cx('font-semibold', pct >= 100 ? 'text-[#17B26A]' : 'text-[#C11574]')}>{pct}% KPI</span>
          </p>
          <Progress className="mt-2" value={pct} tone={pct >= 100 ? 'green' : 'blue'} />
        </div>
        <h3 className="mt-6 font-semibold">Xếp hạng Anno</h3>
        <p className="mb-2 text-xs text-[#6B6B6B]">KPI cá nhân · {data.kpi_person} object</p>
        {annos.map((m, i) => (
          <div key={m.user.id} className="flex items-center gap-3 border-b border-[#ECEBEC] py-3">
            <span className="w-4 text-xs text-[#6B6B6B]">{i + 1}</span>
            <span className="min-w-0 flex-1">
              <span className="flex justify-between text-sm">
                <b className="truncate">{m.user.full_name}</b>
                <b>{formatNumber(m.today.anno)} object</b>
              </span>
              <span className="relative mt-1.5 block">
                <Progress value={(m.today.anno * 100) / max} tone="green" />
                <span
                  className="absolute -top-0.5 h-2.5 w-px bg-[#141414]"
                  style={{ left: `${(data.kpi_person * 100) / max}%` }}
                />
              </span>
            </span>
          </div>
        ))}
      </div>
    </Drawer>
  )
}
