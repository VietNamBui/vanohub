import { useNavigate } from 'react-router'
import { getErrorMessage } from '../../shared/api/errors'
import { useElementSize } from '../../shared/hooks/useElementSize'
import { useRequest } from '../../shared/hooks/useRequest'
import { KpiBarChart } from '../../shared/ui/charts'
import { dayMonth } from '../../shared/ui/format'
import { Button, Card, ErrorBox, Loading, PageHeader } from '../../shared/ui/primitives'
import { DotRow, KpiLegend, MeterRow, MetricCard } from '../../shared/ui/widgets'
import { MyJobsTable } from '../anno/MyJobsPage'
import { useProject } from '../projects/projectContext'
import { getQc2Dashboard } from './api'

const SEVERITY_DOT: Record<string, string> = { critical: 'bg-[#C11574]', major: 'bg-[#F670C7]', minor: 'bg-[#F6C7DF]' }

/** Dashboard QC2: job audit theo ngày, tiến độ audit hiện tại, mẫu còn chờ, lỗi nghiêm trọng, audit đang mở, việc của tôi. */
export default function Qc2DashboardPage() {
  const { projectId: orgId } = useProject()
  const navigate = useNavigate()
  const {
    data: d,
    error,
    isLoading,
    retry,
  } = useRequest(`qc2-dash:${orgId}`, () => getQc2Dashboard(orgId), { refreshMs: 30_000 })
  const [chartBox, chartRect] = useElementSize<HTMLDivElement>()
  const [tableBox, tableRect] = useElementSize<HTMLDivElement>()
  // Màn rộng (xl): vừa khung màn hình, không thanh cuộn — biểu đồ co theo chỗ trống, "Việc của tôi" chỉ hiện
  // số dòng vừa khung (xem hết ở "Xem tất cả"). Màn hẹp / quá thấp vẫn cuộn để không đè nhau.
  const chartSize = chartRect && chartRect.w > 0 ? { w: Math.round(chartRect.w), h: Math.round(chartRect.h) } : null
  const fitRows = tableRect && tableRect.h > 0 ? Math.max(1, Math.floor((tableRect.h - JOB_HEAD) / JOB_ROW)) : 5

  if (isLoading && !d) return <Loading />
  if (error != null || !d) return <ErrorBox message={getErrorMessage(error)} onRetry={retry} />
  const c = d.current
  const jobs = d.jobs.slice(0, Math.min(5, fitRows))
  const openJob = (id: number) => {
    const job = d.jobs.find((j) => j.id === id)
    if (job) navigate(`/projects/${orgId}/qc2/audits/${job.audit_id}?sample=${job.sample_id}`)
  }

  return (
    <div className="xl:flex xl:h-full xl:flex-col">
      <PageHeader title="Dashboard QC2" />
      <div className="space-y-3 xl:flex xl:min-h-0 xl:flex-1 xl:flex-col xl:gap-3 xl:space-y-0">
        <div className="grid gap-3 xl:min-h-[170px] xl:flex-[3] xl:grid-cols-[minmax(0,1fr)_400px] xl:grid-rows-[minmax(0,1fr)]">
          <Card
            className="flex min-h-0 flex-col"
            bodyClassName="flex min-h-0 flex-1 flex-col pt-3"
            title="Job audit theo ngày"
            extra={<span className="text-xs font-semibold text-[#1570EF]">Chỉ tiêu {d.target} Job</span>}>
            <div ref={chartBox} className="min-h-[200px] min-w-0 xl:min-h-[80px] xl:flex-1">
              {chartSize && (
                <KpiBarChart rows={d.daily} kpi={d.target} unit="job" width={chartSize.w} height={chartSize.h} />
              )}
            </div>
            <KpiLegend />
          </Card>
          <Card
            className="flex min-h-0 flex-col xl:overflow-hidden"
            bodyClassName="min-h-0 flex-1 overflow-y-auto xl:pt-4"
            title={c ? `Audit ${c.task}` : 'Audit hiện tại'}>
            {c ? (
              <>
                {/* Màn rộng: số + chú thích một dòng, 3 thanh xếp 3 cột — để ô vừa chiều cao hàng trên. */}
                <div className="xl:flex xl:flex-wrap xl:items-baseline xl:gap-x-3">
                  <p className="flex items-baseline gap-3">
                    <b className="text-[44px] leading-none xl:text-[36px]">{c.viewed}</b>
                    <span className="text-xl text-[#6B6B6B]">/ {c.total}</span>
                  </p>
                  <p className="mb-5 mt-1 text-sm text-[#6B6B6B] xl:m-0">
                    Frame đã xem · mẫu {c.rate}%{c.deadline ? ` · hạn ${dayMonth(c.deadline)}` : ''}
                  </p>
                </div>
                <div className="space-y-4 xl:mt-5 xl:grid xl:grid-cols-3 xl:gap-4 xl:space-y-0">
                  <MeterRow
                    label="Đạt"
                    value={`${c.ok}/${c.viewed}`}
                    ratio={c.viewed ? c.ok / c.viewed : 0}
                    color="bg-[#17B26A]"
                  />
                  <MeterRow
                    label="Không đạt"
                    value={`${c.error}/${c.viewed}`}
                    ratio={c.viewed ? c.error / c.viewed : 0}
                    color="bg-[#DD2590]"
                  />
                  <MeterRow
                    label="Chưa kiểm"
                    value={`${c.total - c.viewed}/${c.total}`}
                    ratio={c.total ? (c.total - c.viewed) / c.total : 0}
                    color="bg-[#A3A3A3]"
                  />
                </div>
              </>
            ) : (
              <p className="py-8 text-center text-sm text-[#6B6B6B]">Không có đợt audit nào đang mở.</p>
            )}
          </Card>
        </div>

        <div className="grid gap-3 lg:grid-cols-3 xl:shrink-0">
          <MetricCard
            compact
            title="Mẫu còn chờ"
            value={d.pending_frames}
            unit="frame"
            sub={c ? `${d.pending_frames} / ${c.total} frame · ${c.task}` : 'Không có mẫu đang chờ'}>
            {c && (
              <div className="pt-4 xl:pt-1">
                <MeterRow
                  label="Đã xem"
                  value={`${c.viewed}/${c.total}`}
                  ratio={c.total ? c.viewed / c.total : 0}
                  color="bg-[#1570EF]"
                />
              </div>
            )}
          </MetricCard>
          <MetricCard
            compact
            title="Lỗi nghiêm trọng"
            valueClass="text-[#C11574]"
            value={d.serious.count}
            sub="Số lỗi Critical trong mẫu QC2 · 7 ngày">
            <div className="flex items-end justify-between gap-3 pt-6 xl:pt-2">
              <DotRow dots={d.serious.recent.map((s) => ({ color: SEVERITY_DOT[s] ?? 'bg-[#F6C7DF]', title: s }))} />
              {d.serious.total > 0 && <span className="text-xs text-[#6B6B6B]">{d.serious.total} lỗi ghi nhận</span>}
            </div>
          </MetricCard>
          <MetricCard
            compact
            title="Audit đang mở"
            value={d.open_audits.total}
            unit="audit"
            sub={`${d.open_audits.doing} đang chấm · ${d.open_audits.waiting} chờ chấm`}>
            <ul className="space-y-1">
              {d.open_audits.items.map((a) => (
                <li key={a.id}>
                  <button
                    type="button"
                    onClick={() => navigate(`/projects/${orgId}/qc2/audits/${a.id}`)}
                    className="flex w-full items-center justify-between gap-2 rounded-lg px-1 py-1 text-sm hover:bg-[#F7F7F7]">
                    <b className="truncate">{a.task}</b>
                    <span className="shrink-0 text-xs text-[#525252]">
                      {a.done} / {a.total} Job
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
          extra={<Button onClick={() => navigate(`/projects/${orgId}/qc2/audits`)}>Xem tất cả</Button>}>
          <div ref={tableBox} className="min-h-0 flex-1 overflow-hidden">
            {jobs.length === 0 ? (
              <p className="flex h-full min-h-14 items-center justify-center text-sm text-[#6B6B6B]">
                Không có job mẫu chờ chấm.
              </p>
            ) : (
              <MyJobsTable jobs={jobs} empty="Không có job mẫu chờ chấm." onOpen={openJob} />
            )}
          </div>
        </Card>
      </div>
    </div>
  )
}

/** Chiều cao (px) dòng tiêu đề và mỗi dòng của bảng job — để tính số dòng vừa khung "Việc của tôi". */
const JOB_HEAD = 38
const JOB_ROW = 53
