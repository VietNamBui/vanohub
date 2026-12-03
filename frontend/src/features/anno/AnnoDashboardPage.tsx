import { useNavigate, useSearchParams } from 'react-router'
import { getErrorMessage } from '../../shared/api/errors'
import { useElementSize } from '../../shared/hooks/useElementSize'
import { useRequest } from '../../shared/hooks/useRequest'
import { KpiBarChart } from '../../shared/ui/charts'
import { dayMonth, formatNumber, pctText } from '../../shared/ui/format'
import { Badge, Button, Card, ErrorBox, Loading, PageHeader } from '../../shared/ui/primitives'
import { DeltaBadge, KpiLegend, MetricCard, WeeklyStepLine } from '../../shared/ui/widgets'
import { cx } from '../../utils/cx'
import { useProject } from '../projects/projectContext'
import { ANNO_REFRESH_MS, getAnnoDashboard, listMyJobs, type AnnoDashboard } from './api'
import { AnnoJobDrawer } from './components'
import { useObjectUnit } from './useObjectUnit'
import { MyJobsTable } from './MyJobsPage'

/** Dashboard Anno: sản lượng theo ngày, số lỗi sai, FPY cá nhân, nộp đúng hạn, job đang giữ, việc của tôi. */
export default function AnnoDashboardPage() {
  const { projectId: orgId } = useProject()
  const navigate = useNavigate()
  const [params, setParams] = useSearchParams()
  const openId = Number(params.get('job')) || null
  // Tự cập nhật trong lúc làm: sản lượng đổi mỗi lần Anno lưu trên CVAT, không cần chờ nộp.
  const dash = useRequest(`anno-dash:${orgId}`, () => getAnnoDashboard(orgId), { refreshMs: ANNO_REFRESH_MS })
  const jobs = useRequest(`my-jobs:${orgId}`, () => listMyJobs(orgId), { refreshMs: ANNO_REFRESH_MS })
  const unit = useObjectUnit().toLowerCase()
  const open = (id: number | null) => setParams(id ? { job: String(id) } : {}, { replace: true })
  const [chartBox, chartRect] = useElementSize<HTMLDivElement>()
  const [tableBox, tableRect] = useElementSize<HTMLDivElement>()

  // Màn rộng (xl): cả dashboard vừa khung màn hình, không thanh cuộn — biểu đồ co theo chỗ trống,
  // "Việc của tôi" chỉ hiện số dòng vừa khung (xem hết ở "Xem tất cả"). Màn hẹp / quá thấp vẫn cuộn để không đè nhau.
  const chartSize = chartRect && chartRect.w > 0 ? { w: Math.round(chartRect.w), h: Math.round(chartRect.h) } : null
  const fitRows = tableRect && tableRect.h > 0 ? Math.max(1, Math.floor((tableRect.h - JOB_HEAD) / JOB_ROW)) : 5

  if (dash.isLoading && !dash.data) return <Loading />
  if (dash.error != null || !dash.data) return <ErrorBox message={getErrorMessage(dash.error)} onRetry={dash.retry} />
  const d = dash.data
  const working = (jobs.data?.results ?? []).filter((j) => j.bucket !== 'submitted').slice(0, Math.min(5, fitRows))

  return (
    <div className="xl:flex xl:h-full xl:flex-col">
      <PageHeader title="Dashboard Anno" />
      <div className="space-y-3 xl:flex xl:min-h-0 xl:flex-1 xl:flex-col xl:gap-3 xl:space-y-0">
        <div className="grid gap-3 xl:min-h-42.5 xl:flex-3 xl:grid-cols-[minmax(0,1fr)_400px] xl:grid-rows-[minmax(0,1fr)]">
          <Card
            className="flex min-h-0 flex-col"
            bodyClassName="flex min-h-0 flex-1 flex-col pt-3"
            title="Sản lượng theo ngày"
            extra={
              <span className="text-xs font-semibold text-[#1570EF]">
                Chỉ tiêu {formatNumber(d.target)} {unit}
              </span>
            }>
            <div ref={chartBox} className="min-h-50 min-w-0 xl:min-h-20 xl:flex-1">
              {chartSize && (
                <KpiBarChart rows={d.daily} kpi={d.target} unit={unit} width={chartSize.w} height={chartSize.h} />
              )}
            </div>
            <KpiLegend />
          </Card>
          <Card
            className="flex min-h-0 flex-col xl:overflow-hidden"
            bodyClassName="flex min-h-0 flex-1 flex-col pt-3"
            title="Số lỗi sai"
            extra={<span className="text-xs">QC1 ghi trên CVAT · {d.errors.days} ngày</span>}>
            <ErrorCount errors={d.errors} onOpen={open} />
          </Card>
        </div>

        <div className="grid gap-3 sm:grid-cols-2 xl:shrink-0 xl:grid-cols-4">
          <FpyCard fpy={d.fpy} />
          <OnTimeCard onTime={d.on_time} />
          <SpeedCard speed={d.speed} unit={unit} />
          <HeldCard held={d.held} onOpen={open} />
        </div>

        <Card
          className="flex min-h-0 flex-col xl:min-h-46 xl:flex-2"
          bodyClassName="flex min-h-0 flex-1 flex-col pt-2"
          title="Việc của tôi"
          extra={<Button onClick={() => navigate(`/projects/${orgId}/anno/jobs`)}>Xem tất cả</Button>}>
          <div ref={tableBox} className="min-h-0 flex-1 overflow-hidden">
            {jobs.isLoading && !jobs.data ? (
              <Loading />
            ) : working.length === 0 ? (
              // Không có job: một dòng chữ căn giữa ô (dòng trống của bảng cao hơn khung thu gọn → bị cắt).
              <p className="flex h-full min-h-14 items-center justify-center text-sm text-[#6B6B6B]">
                Không có job đang làm hay cần sửa.
              </p>
            ) : (
              <MyJobsTable jobs={working} empty="Không có job đang làm hay cần sửa." activeId={openId} onOpen={open} />
            )}
          </div>
        </Card>
      </div>
      {openId && (
        <AnnoJobDrawer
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

/** Số lỗi sai: mỗi issue QC1 ghi trên CVAT vào job của mình = 1 lỗi; danh sách lỗi gần nhất (bấm → mở job). */
function ErrorCount({ errors, onOpen }: { errors: AnnoDashboard['errors']; onOpen: (id: number) => void }) {
  return (
    <>
      <div className="flex shrink-0 items-baseline gap-3">
        <b className={cx('text-[36px] leading-none', errors.total > 0 && 'text-[#C11574]')}>{errors.total}</b>
        <span className="text-sm text-[#6B6B6B]">
          {errors.total ? `lỗi · ${errors.open} chưa sửa · ${errors.resolved} đã sửa` : 'lỗi'}
        </span>
      </div>
      {errors.recent.length === 0 ? (
        <p className="flex flex-1 items-center justify-center py-6 text-center text-sm text-[#6B6B6B]">
          Chưa có lỗi nào QC1 ghi trong {errors.days} ngày.
        </p>
      ) : (
        <ul className="-mx-2 mt-3 min-h-0 flex-1 space-y-0.5 overflow-y-auto">
          {errors.recent.map((e) => (
            <li key={e.id}>
              <button
                type="button"
                onClick={() => onOpen(e.job_id)}
                title={e.message || undefined}
                className="grid w-full grid-cols-[auto_1fr_auto] items-center gap-2.5 rounded-lg px-2 py-1.5 text-left text-sm hover:bg-[#F7F7F7]">
                <span className={cx('size-2 rounded-full', e.resolved ? 'bg-[#17B26A]' : 'bg-[#DD2590]')} />
                <span className="min-w-0 truncate">
                  <b>{e.code}</b>
                  <span className="text-[#6B6B6B]"> · frame {e.frame}</span>
                  {e.message && <span className="text-[#3D3D3D]"> · {e.message}</span>}
                </span>
                <span className="text-xs text-[#6B6B6B]">
                  {e.resolved ? 'QC đã nghiệm thu' : dayMonth(e.created_at)}
                </span>
              </button>
            </li>
          ))}
        </ul>
      )}
    </>
  )
}

/** FPY cá nhân theo tuần: đường bậc + cột mảnh, chấm đỏ ở tuần hiện tại. */
function FpyCard({ fpy }: { fpy: AnnoDashboard['fpy'] }) {
  const tf = fpy.track_fpy
  const edgeText = fpy.edge_deviance ? ` (+${String(fpy.edge_deviance).replace('.', ',')}% Edge)` : ''
  const trackText =
    tf && tf.denominator > 0 && tf.value != null
      ? ` · Cuboid: ${String(tf.value).replace('.', ',')}% (${tf.passed_tracks}/${tf.denominator})`
      : ''
  return (
    <MetricCard
      compact
      title="FPY cá nhân"
      badge={<DeltaBadge delta={fpy.delta} />}
      value={pctText(fpy.value)}
      sub={
        fpy.passed
          ? `${fpy.first_pass} / ${fpy.passed} Job đạt lần đầu${edgeText}${trackText} · tuần ${fpy.week.slice(1)}`
          : `Tuần ${fpy.week.slice(1)} chưa có job qua QC1`
      }>
      <WeeklyStepLine weeks={fpy.weeks} label="FPY theo tuần" empty="Chưa có dữ liệu QC1 trong 6 tuần." />
    </MetricCard>
  )
}

/** Nộp đúng hạn: mỗi cột một tuần, mỗi chấm một job (xanh đúng hạn, hồng trễ hạn). */
function OnTimeCard({ onTime }: { onTime: AnnoDashboard['on_time'] }) {
  const good = onTime.value !== null && onTime.value >= 90
  const maxDots = 6
  return (
    <MetricCard
      compact
      title="Nộp đúng hạn"
      value={pctText(onTime.value)}
      badge={
        onTime.value !== null && <Badge tone={good ? 'green' : 'orange'}>{good ? 'Đạt tốt' : 'Cần cải thiện'}</Badge>
      }
      sub={`${onTime.on_time} / ${onTime.total} Job đúng hạn · ${onTime.weeks.length} tuần`}>
      <div className="flex items-end justify-between gap-3">
        <div className="flex items-end gap-2" role="img" aria-label="Số job nộp đúng hạn theo tuần">
          {onTime.weeks.map((w, i) => {
            const total = w.on_time + w.late
            const scale = total > maxDots ? maxDots / total : 1
            const ok = Math.round(w.on_time * scale)
            const late = Math.min(maxDots - ok, Math.round(w.late * scale))
            return (
              <div
                key={w.week}
                title={`${w.week}: ${w.on_time} đúng hạn, ${w.late} trễ`}
                className="flex flex-col-reverse items-center gap-1">
                {Array.from({ length: ok }, (_, k) => (
                  <span
                    key={`o${k}`}
                    className={cx(
                      'size-2.5 rounded-full',
                      i === onTime.weeks.length - 1 ? 'bg-[#079455]' : 'bg-[#A6E3BF]',
                    )}
                  />
                ))}
                {Array.from({ length: late }, (_, k) => (
                  <span key={`l${k}`} className="size-2.5 rounded-full bg-[#F6C7DF]" />
                ))}
                {total === 0 && <span className="size-2.5 rounded-full bg-[#EFEFEF]" />}
              </div>
            )
          })}
        </div>
        {onTime.best_week && (
          <span className="rounded-full bg-[#EFEFEF] px-3 py-1 text-xs font-semibold text-[#525252]">
            Nhiều nhất · {onTime.best_week}
          </span>
        )}
      </div>
    </MetricCard>
  )
}

const HELD_LABEL: Record<string, string> = {
  pending_annotation: 'Chờ gán nhãn',
  annotating: 'Đang gán nhãn',
  rework: 'Đang gán nhãn',
}

/** Tốc độ hôm nay: object làm được / giờ thao tác thực tế trên CVAT (CVAT ghi lại), so với trung bình 7 ngày trước. */
function SpeedCard({ speed, unit }: { speed: AnnoDashboard['speed']; unit: string }) {
  const minutes = speed ? Math.round(speed.hours * 60) : 0
  const time = minutes >= 60 ? `${Math.round(speed!.hours * 10) / 10} giờ` : `${minutes} phút`
  const delta =
    speed?.per_hour != null && speed.week_per_hour
      ? Math.round(((speed.per_hour - speed.week_per_hour) * 100) / speed.week_per_hour)
      : null
  return (
    <MetricCard
      compact
      title="Tốc độ hôm nay"
      value={speed?.per_hour != null ? formatNumber(speed.per_hour) : '—'}
      unit={speed?.per_hour != null ? `${unit}/h` : undefined}
      badge={
        delta !== null && (
          <Badge tone={delta >= 0 ? 'green' : 'orange'}>
            {delta > 0 ? '+' : ''}
            {delta}%
          </Badge>
        )
      }
      sub={
        !speed
          ? 'Chưa có dữ liệu giờ làm'
          : speed.per_hour == null
            ? 'Hôm nay chưa làm'
            : `${formatNumber(speed.objects)} ${unit} · ${time} làm thực tế`
      }>
      {speed?.week_per_hour != null && (
        <p className="text-xs text-[#6B6B6B]">
          Trung bình 7 ngày trước:{' '}
          <b className="text-[#141414]">
            {formatNumber(speed.week_per_hour)} {unit}/h
          </b>
        </p>
      )}
    </MetricCard>
  )
}

function HeldCard({ held, onOpen }: { held: AnnoDashboard['held']; onOpen: (id: number) => void }) {
  return (
    <MetricCard
      compact
      title="Job đang giữ"
      value={String(held.total)}
      badge={held.fix > 0 && <Badge tone="pink">{held.fix} cần sửa</Badge>}
      sub={
        [held.fix && `${held.fix} Job cần sửa`, held.doing && `${held.doing} Job đang làm`]
          .filter(Boolean)
          .join(' · ') || 'Không giữ job nào'
      }>
      <ul className="space-y-1">
        {held.jobs.map((job) => (
          <li key={job.id}>
            <button
              type="button"
              onClick={() => onOpen(job.id)}
              className="grid w-full grid-cols-[72px_1fr_auto] items-center gap-2 rounded-lg px-1 py-1 text-left text-sm hover:bg-[#F7F7F7]">
              <b>{job.code}</b>
              <span className={cx(job.bucket === 'fix' ? 'text-[#C11574]' : 'text-[#525252]')}>
                {job.bucket === 'fix' ? 'Cần sửa' : (HELD_LABEL[job.status] ?? 'Đang gán nhãn')}
              </span>
              <span className={cx('text-xs font-semibold', job.is_overdue ? 'text-[#C11574]' : 'text-[#141414]')}>
                {job.deadline ? dayMonth(job.deadline) : '—'}
                {job.is_overdue && ' · Quá hạn'}
              </span>
            </button>
          </li>
        ))}
      </ul>
    </MetricCard>
  )
}
