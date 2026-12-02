import { BarChart10, Calendar, CheckCircle, Clock, Download01, LineChartUp01, Zap } from '@untitledui/icons'
import { useState } from 'react'
import { getErrorMessage } from '../../shared/api/errors'
import { useRequest } from '../../shared/hooks/useRequest'
import { useElementSize } from '../../shared/hooks/useElementSize'
import { KpiBarChart, StackedBars, StepAreaChart } from '../../shared/ui/charts'
import { Dropdown } from '../../shared/ui/Dropdown'
import { elapsed, formatNumber, percent } from '../../shared/ui/format'
import { Badge, Button, Card, Drawer, ErrorBox, Loading, Progress } from '../../shared/ui/primitives'
import { cx } from '../../utils/cx'
import DataQueueBoard from './DataQueueBoard'
import { LeaderboardCard } from './leaderboard'
import AssignJobsDialog from '../data/dialogs/AssignJobsDialog'
import type { Job } from '../jobs/types'
import { listOrgMembers } from '../people/api'
import { useProject } from '../projects/projectContext'
import { getAnalysis, getDashboard, type Analysis, type Dashboard, type Metric } from './api'

const METRICS: { value: Metric; label: string }[] = [
  { value: 'output', label: 'Sản lượng' },
  { value: 'errors', label: 'Lỗi hay gặp' },
  { value: 'quality', label: 'Chất lượng' },
]
const DAYS = [3, 7, 30]

/** Dashboard PM: Data Queue · Job hoàn thành · Job quá hạn · Sản lượng · Tốc độ · Phân tích · Bảng xếp hạng. */
export default function DashboardPage() {
  const { projectId: orgId } = useProject()
  const { data, error, isLoading, retry } = useRequest(`dashboard:${orgId}`, () => getDashboard(orgId))
  const [drawer, setDrawer] = useState<'done' | 'overdue' | 'output' | 'speed' | null>(null)
  const [reassigning, setReassigning] = useState<Job | null>(null)

  if (isLoading) return <Loading />
  if (error != null || !data) return <ErrorBox message={getErrorMessage(error)} onRetry={retry} />

  return (
    <div className="space-y-3 xl:flex xl:h-full xl:flex-col xl:gap-3 xl:space-y-0">
      {/* Luồng công việc ở đầu Dashboard: PM thấy ngay job đang dồn ở bước nào. */}
      <div className="xl:shrink-0">
        <DataQueueBoard />
      </div>
      <div className="grid gap-3 xl:min-h-0 xl:flex-1 xl:grid-cols-[minmax(0,1fr)_320px]">
        <div className="flex min-w-0 flex-col gap-3 xl:min-h-0">
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <Tile
              label="Job hoàn thành"
              value={`${data.jobs_done} / ${data.jobs_total}`}
              icon={<CheckCircle className="size-4" />}
              chip="bg-[#ECFDF3] text-[#17B26A]"
              delta={data.done_today ? `+${data.done_today}` : null}
              tone="green"
              onClick={() => setDrawer('done')}
            />
            <Tile
              label="Job quá hạn"
              value={String(data.overdue)}
              icon={<Clock className="size-4" />}
              chip="bg-[#FDEAF4] text-[#C11574]"
              delta={data.overdue_today ? `+${data.overdue_today}` : null}
              tone="pink"
              onClick={() => setDrawer('overdue')}
            />
            <Tile
              label="Sản lượng hôm nay"
              value={`${formatNumber(data.output_today)} object`}
              icon={<BarChart10 className="size-4" />}
              chip="bg-[#EAF2FD] text-[#1570EF]"
              delta={data.output_change !== null ? `${data.output_change > 0 ? '+' : ''}${data.output_change}%` : null}
              tone={(data.output_change ?? 0) >= 0 ? 'green' : 'pink'}
              onClick={() => setDrawer('output')}
            />
            <Tile
              label="Tốc độ hôm nay"
              value={data.speed_today?.per_hour != null ? `${formatNumber(data.speed_today.per_hour)} object/h` : '—'}
              icon={<Zap className="size-4" />}
              chip="bg-[#FEF0E7] text-[#E62E05]"
              delta={data.speed_change !== null ? `${data.speed_change > 0 ? '+' : ''}${data.speed_change}%` : null}
              tone={(data.speed_change ?? 0) >= 0 ? 'green' : 'pink'}
              onClick={() => setDrawer('speed')}
            />
          </div>
          <AnalysisCard />
        </div>
        {/* Bảng xếp hạng dạng cột: cao đúng bằng cột trái (thẻ số liệu + Phân tích). */}
        <div className="relative xl:min-h-0">
          <div className="h-full xl:absolute xl:inset-0">
            <LeaderboardCard />
          </div>
        </div>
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
      {drawer === 'speed' && <SpeedDrawer data={data} onClose={() => setDrawer(null)} />}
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

/** Thẻ số liệu: biểu tượng nhỏ cùng kiểu với các bước ở "Luồng công việc". */
function Tile({
  label,
  value,
  delta,
  tone,
  icon,
  chip,
  onClick,
}: {
  label: string
  value: string
  delta: string | null
  tone: 'green' | 'pink'
  icon: React.ReactNode
  chip: string
  onClick: () => void
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      className="rounded-2xl border border-[#ECEBEC] bg-white px-5 py-4 text-left transition-shadow hover:shadow-md">
      <span className="flex items-center gap-2.5">
        <span className={cx('flex size-8 shrink-0 items-center justify-center rounded-lg', chip)}>{icon}</span>
        <span className="flex-1 font-semibold">{label}</span>
        {delta && <Badge tone={tone}>{delta}</Badge>}
      </span>
      <span className="mt-2.5 block truncate text-[28px] font-bold leading-tight">{value}</span>
    </button>
  )
}

function AnalysisCard() {
  const { projectId: orgId } = useProject()
  const [metric, setMetric] = useState<Metric>('output')
  const [days, setDays] = useState(7)
  const { data, isLoading } = useRequest(`analysis:${orgId}:${metric}:${days}`, () => getAnalysis(orgId, metric, days))
  // Biểu đồ vẽ theo đúng kích thước khung còn trống (trừ dòng nhãn trục ~22px).
  const [box, rect] = useElementSize<HTMLDivElement>()
  const size = rect && rect.w > 0 ? { w: Math.round(rect.w), h: Math.max(90, Math.round(rect.h) - 22) } : null

  return (
    <Card
      className="flex min-h-0 flex-col xl:flex-1"
      bodyClassName="flex min-h-0 flex-1 flex-col pt-3"
      title="Phân tích"
      extra={
        <>
          <Dropdown<Metric>
            label="Chỉ số"
            icon={<LineChartUp01 />}
            value={metric}
            options={METRICS}
            onChange={setMetric}
          />
          <Dropdown<number>
            label="Khoảng thời gian"
            icon={<Calendar />}
            value={days}
            options={DAYS.map((d) => ({ value: d, label: `${d} ngày` }))}
            onChange={setDays}
          />
          <button
            type="button"
            aria-label="Tải dữ liệu CSV"
            disabled={!data}
            onClick={() => data && downloadCsv(data)}
            className="ml-1 flex size-8 items-center justify-center rounded-full hover:bg-[#F1F0F1]">
            <Download01 className="size-4" />
          </button>
        </>
      }>
      {isLoading || !data ? (
        <Loading />
      ) : (
        <div className="grid min-h-0 flex-1 gap-5 md:grid-cols-[170px_minmax(0,1fr)]">
          <div className="space-y-3 text-sm">
            <Legend metric={metric} />
          </div>
          <div ref={box} className="min-h-55 min-w-0 xl:min-h-0">
            {metric === 'output' && size && (
              <KpiBarChart
                rows={data.rows.map((r) => ({ date: r.date!, value: r.value ?? 0 }))}
                kpi={data.kpi ?? 0}
                unit="object"
                yLabel="Sản lượng (object)"
                width={size.w}
                height={size.h}
              />
            )}
            {metric === 'quality' && size && (
              <StepAreaChart
                rows={data.rows.map((r) => ({ date: r.date!, value: r.value ?? null }))}
                kpi={data.kpi ?? 95}
                yLabel="Tỉ lệ đạt QC1 (%)"
                width={size.w}
                height={size.h}
              />
            )}
            {metric === 'errors' &&
              (data.rows.length === 0 ? (
                <p className="py-10 text-center text-sm text-[#6B6B6B]">Chưa có lỗi được ghi trong {days} ngày qua.</p>
              ) : (
                <StackedBars
                  colors={['#E04F16', '#1570EF']}
                  rows={data.rows.map((r) => ({
                    label: r.category!,
                    parts: [r.qc1 ?? 0, r.qc2 ?? 0],
                    total: r.total ?? 0,
                    percent: r.percent ?? null,
                  }))}
                />
              ))}
          </div>
        </div>
      )}
    </Card>
  )
}

function Legend({ metric }: { metric: Metric }) {
  const item = (color: string, label: string, dashed = false) => (
    <span className="flex items-center gap-2">
      {dashed ? (
        <span className="w-3.5 border-t-2 border-dashed" style={{ borderColor: color }} />
      ) : (
        <span className="size-3 rounded-sm" style={{ background: color }} />
      )}
      {label}
    </span>
  )
  if (metric === 'errors')
    return (
      <div className="space-y-2">
        {item('#E04F16', 'QC1 trả về')}
        {item('#1570EF', 'QC2 trả về')}
      </div>
    )
  if (metric === 'quality')
    return (
      <div className="space-y-2">
        {item('#1570EF', 'Tỉ lệ đạt QC1')}
        {item('#17B26A', 'KPI', true)}
      </div>
    )
  return (
    <div className="space-y-2">
      {item('#8EC0F5', 'Đạt KPI')}
      {item('#E8A2CB', 'Chưa đạt')}
      {item('#1570EF', 'Ngày đang chọn')}
    </div>
  )
}

function downloadCsv(data: Analysis) {
  const header =
    data.metric === 'errors'
      ? ['Danh mục lỗi', 'QC1 trả về', 'QC2 trả về', 'Tổng', '%']
      : ['Ngày', data.metric === 'output' ? 'Sản lượng (object)' : 'Tỉ lệ đạt QC1 (%)']
  const lines =
    data.metric === 'errors'
      ? data.rows.map((r) => [r.category, r.qc1, r.qc2, r.total, r.percent])
      : data.rows.map((r) => [r.date, r.value ?? ''])
  const csv = [header, ...lines]
    .map((row) => row.map((v) => `"${String(v ?? '').replace(/"/g, '""')}"`).join(','))
    .join('\n')
  const url = URL.createObjectURL(new Blob([`\uFEFF${csv}`], { type: 'text/csv;charset=utf-8' }))
  const a = document.createElement('a')
  a.href = url
  a.download = `phan-tich-${data.metric}-${data.days}-ngay.csv`
  a.click()
  URL.revokeObjectURL(url)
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

/** Tốc độ hôm nay: object Anno làm được / giờ làm thực tế của Anno (không tính giờ QC mở job), theo từng người. */
function SpeedDrawer({ data, onClose }: { data: Dashboard; onClose: () => void }) {
  const s = data.speed_today
  const max = Math.max(1, ...(s?.by_user ?? []).map((u) => u.per_hour ?? 0))
  const hours = (h: number) => (h >= 1 ? `${formatNumber(Math.round(h * 10) / 10)} giờ` : `${Math.round(h * 60)} phút`)
  return (
    <Drawer title="Tốc độ hôm nay" subtitle="Object / giờ làm thực tế · theo Anno" onClose={onClose}>
      <div className="p-6">
        {!s ? (
          <p className="text-sm text-[#6B6B6B]">
            Chưa kết nối ClickHouse của CVAT (nguồn giờ làm thực tế) — cấu hình CLICKHOUSE_* trong backend/.env.
          </p>
        ) : (
          <>
            <div className="rounded-2xl border border-[#ECEBEC] bg-[#F7F6F7] p-4">
              <p className="text-3xl font-bold">{s.per_hour != null ? `${formatNumber(s.per_hour)} object/h` : '—'}</p>
              <p className="mt-2 text-sm text-[#6B6B6B]">
                {formatNumber(s.objects)} object · {hours(s.hours)} làm thực tế của Anno
              </p>
              <p className="mt-1 text-xs text-[#A3A3A3]">
                Giờ làm = thời gian thao tác trên CVAT (CVAT ghi lại), không tính lúc QC mở job.
              </p>
            </div>
            <h3 className="mb-2 mt-6 font-semibold">Theo Anno</h3>
            {s.by_user.length === 0 && <p className="text-sm text-[#6B6B6B]">Hôm nay chưa có Anno nào làm.</p>}
            {s.by_user.map((u) => (
              <div key={u.user.id} className="border-b border-[#ECEBEC] py-3">
                <span className="flex justify-between gap-3 text-sm">
                  <b className="truncate">{u.user.full_name}</b>
                  <b className="shrink-0">{u.per_hour != null ? `${formatNumber(u.per_hour)} object/h` : '—'}</b>
                </span>
                <Progress className="mt-1.5" value={((u.per_hour ?? 0) * 100) / max} tone="blue" />
                <span className="mt-1 block text-xs text-[#6B6B6B]">
                  {formatNumber(u.objects)} object · {hours(u.hours)}
                </span>
              </div>
            ))}
          </>
        )}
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
