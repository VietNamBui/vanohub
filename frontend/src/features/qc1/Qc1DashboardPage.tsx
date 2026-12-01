import { useNavigate, useSearchParams } from 'react-router'
import { getErrorMessage } from '../../shared/api/errors'
import { useElementSize } from '../../shared/hooks/useElementSize'
import { useRequest } from '../../shared/hooks/useRequest'
import { KpiBarChart } from '../../shared/ui/charts'
import { dayMonth, pctText } from '../../shared/ui/format'
import { Badge, Button, Card, ErrorBox, Loading, PageHeader } from '../../shared/ui/primitives'
import { DeltaBadge, DotRow, KpiLegend, MeterRow, MetricCard, WeeklyStepLine } from '../../shared/ui/widgets'
import { cx } from '../../utils/cx'
import { MyJobsTable } from '../anno/MyJobsPage'
import { useProject } from '../projects/projectContext'
import { getQc1Dashboard, listQc1Jobs } from './api'
import Qc1JobDrawer from './Qc1JobDrawer'

/** Dashboard QC1: lượt kiểm theo ngày, chỉ tiêu hôm nay, tỷ lệ đúng hạn, lỗi bỏ sót, job chờ kiểm, việc của tôi. */
export default function Qc1DashboardPage() {
  const { projectId: orgId } = useProject()
  const navigate = useNavigate()
  const [params, setParams] = useSearchParams()
  const openId = Number(params.get('job')) || null
  // Tự tải lại ngầm: QC1 quyết định (Đạt / Trả về) ngay trên CVAT, VanoHub đồng bộ theo.
  const dash = useRequest(`qc1-dash:${orgId}`, () => getQc1Dashboard(orgId), { refreshMs: 30_000 })
  const jobs = useRequest(`qc1-jobs:${orgId}`, () => listQc1Jobs(orgId), { refreshMs: 30_000 })
  const open = (id: number | null) => setParams(id ? { job: String(id) } : {}, { replace: true })
  const [chartBox, chartRect] = useElementSize<HTMLDivElement>()
  const [tableBox, tableRect] = useElementSize<HTMLDivElement>()

  // Màn rộng (xl): vừa khung màn hình, không thanh cuộn — biểu đồ co theo chỗ trống, "Việc của tôi" chỉ hiện
  // số dòng vừa khung (xem hết ở "Xem tất cả"). Màn hẹp / quá thấp vẫn cuộn để không đè nhau.
  const chartSize = chartRect && chartRect.w > 0 ? { w: Math.round(chartRect.w), h: Math.round(chartRect.h) } : null
  const fitRows = tableRect && tableRect.h > 0 ? Math.max(1, Math.floor((tableRect.h - JOB_HEAD) / JOB_ROW)) : 5

  if (dash.isLoading && !dash.data) return <Loading />
  if (dash.error != null || !dash.data) return <ErrorBox message={getErrorMessage(dash.error)} onRetry={dash.retry} />
  const d = dash.data
  const today = d.kpi_today.value
  const max = Math.max(d.target, today, d.today.waiting, 1)
  const working = (jobs.data?.results ?? []).filter((j) => j.bucket !== 'done').slice(0, Math.min(5, fitRows))

  return (
    <div className="xl:flex xl:h-full xl:flex-col">
      <PageHeader title="Dashboard QC1" />
      <div className="space-y-3 xl:flex xl:min-h-0 xl:flex-1 xl:flex-col xl:gap-3 xl:space-y-0">
        <div className="grid gap-3 xl:min-h-[170px] xl:flex-[3] xl:grid-cols-[minmax(0,1fr)_400px] xl:grid-rows-[minmax(0,1fr)]">
          <Card
            className="flex min-h-0 flex-col"
            bodyClassName="flex min-h-0 flex-1 flex-col pt-3"
            title="Lượt kiểm theo ngày"
            extra={<span className="text-xs font-semibold text-[#1570EF]">Chỉ tiêu {d.target} Job</span>}>
            <div ref={chartBox} className="min-h-[200px] min-w-0 xl:min-h-[80px] xl:flex-1">
              {chartSize && (
                <KpiBarChart rows={d.daily} kpi={d.target} unit="lượt" width={chartSize.w} height={chartSize.h} />
              )}
            </div>
            <KpiLegend />
          </Card>
          <Card
            className="flex min-h-0 flex-col xl:overflow-hidden"
            bodyClassName="min-h-0 flex-1 overflow-y-auto xl:pt-4"
            title="Chỉ tiêu hôm nay">
            {/* Màn rộng: số + chú thích một dòng, 3 thanh xếp 3 cột — để ô vừa chiều cao hàng trên. */}
            <div className="xl:flex xl:items-baseline xl:gap-3">
              <p className="flex items-baseline gap-3">
                <b className="text-[44px] leading-none xl:text-[36px]">{today}</b>
                <span className="text-xl text-[#6B6B6B]">/ {d.target}</span>
              </p>
              <p className="mb-5 mt-1 text-sm text-[#6B6B6B] xl:m-0">Lượt kiểm hợp lệ</p>
            </div>
            <div className="space-y-4 xl:mt-5 xl:grid xl:grid-cols-3 xl:gap-4 xl:space-y-0">
              <MeterRow label="Kiểm đầu" value={d.today.first} ratio={d.today.first / max} color="bg-[#1570EF]" />
              <MeterRow label="Kiểm lại" value={d.today.recheck} ratio={d.today.recheck / max} color="bg-[#DD2590]" />
              <MeterRow label="Chờ kiểm" value={d.today.waiting} ratio={d.today.waiting / max} color="bg-[#A3A3A3]" />
            </div>
          </Card>
        </div>

        <div className="grid gap-3 lg:grid-cols-3 xl:shrink-0">
          <MetricCard
            compact
            title="Tỷ lệ đúng hạn"
            badge={<DeltaBadge delta={d.on_time.delta} />}
            value={pctText(d.on_time.value)}
            sub={
              d.on_time.total
                ? `${d.on_time.on_time} / ${d.on_time.total} lượt kiểm · tuần ${d.on_time.week.slice(1)}`
                : `Tuần ${d.on_time.week.slice(1)} chưa có lượt kiểm`
            }>
            <WeeklyStepLine
              weeks={d.on_time.weeks}
              label="Tỷ lệ đúng hạn theo tuần"
              empty="Chưa có lượt kiểm trong 6 tuần."
            />
          </MetricCard>
          <MetricCard
            compact
            title="Lỗi bỏ sót"
            valueClass="text-[#C11574]"
            value={pctText(d.missed.value)}
            badge={d.missed.jobs > 0 && <Badge tone="pink">{d.missed.jobs} Job</Badge>}
            sub={
              d.missed.judged
                ? `${d.missed.missed} / ${d.missed.judged} Job trong mẫu QC2 · 30 ngày`
                : 'Chưa có job nào được QC2 chấm'
            }>
            <div className="flex items-end justify-between gap-3 pt-6 xl:pt-3">
              <DotRow
                dots={d.missed.recent.map((r) => ({
                  color: r === 'reject' ? 'bg-[#DD2590]' : 'bg-[#F6C7DF]',
                  title: r === 'reject' ? 'QC2 trả về' : 'QC2 đạt',
                }))}
              />
              {d.missed.judged > 0 && <span className="text-xs text-[#6B6B6B]">{d.missed.missed} Job bỏ sót</span>}
            </div>
          </MetricCard>
          <MetricCard
            compact
            title="Job chờ kiểm"
            value={String(d.queue.total)}
            badge={d.queue.overdue > 0 && <Badge tone="pink">{d.queue.overdue} quá hạn</Badge>}
            sub={`${d.queue.recheck} cần kiểm lại · ${d.queue.total - d.queue.recheck} chờ kiểm`}>
            <ul className="space-y-1">
              {d.queue.jobs.map((job) => (
                <li key={job.id}>
                  <button
                    type="button"
                    onClick={() => open(job.id)}
                    className="flex w-full items-center justify-between gap-2 rounded-lg px-1 py-1 text-sm hover:bg-[#F7F7F7]">
                    <b>
                      {job.code}
                      {job.recheck && <span className="ml-2 text-xs font-normal text-[#C11574]">kiểm lại</span>}
                    </b>
                    <span className={cx('text-xs', job.is_overdue ? 'font-semibold text-[#C11574]' : 'text-[#525252]')}>
                      {job.deadline ? dayMonth(job.deadline) : '—'}
                      {job.is_overdue && ' · Quá hạn'}
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          </MetricCard>
        </div>

        <Card
          className="flex min-h-0 flex-col xl:min-h-[184px] xl:flex-[2]"
          bodyClassName="flex min-h-0 flex-1 flex-col pt-2"
          title="Việc của tôi"
          extra={<Button onClick={() => navigate(`/projects/${orgId}/qc1/queue`)}>Xem tất cả</Button>}>
          <div ref={tableBox} className="min-h-0 flex-1 overflow-hidden">
            {jobs.isLoading && !jobs.data ? (
              <Loading />
            ) : working.length === 0 ? (
              <p className="flex h-full min-h-14 items-center justify-center text-sm text-[#6B6B6B]">
                Không có job chờ kiểm.
              </p>
            ) : (
              <MyJobsTable jobs={working} empty="Không có job chờ kiểm." activeId={openId} onOpen={open} />
            )}
          </div>
        </Card>
      </div>
      {openId && (
        <Qc1JobDrawer
          key={openId}
          jobId={openId}
          onClose={() => open(null)}
          onChanged={() => {
            jobs.retry()
            dash.retry()
          }}
        />
      )}
    </div>
  )
}

/** Chiều cao (px) dòng tiêu đề và mỗi dòng của bảng job — để tính số dòng vừa khung "Việc của tôi". */
const JOB_HEAD = 38
const JOB_ROW = 53
