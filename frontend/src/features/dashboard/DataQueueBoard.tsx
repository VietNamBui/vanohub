import { ChevronRight } from '@untitledui/icons'
import { useState } from 'react'
import { getErrorMessage } from '../../shared/api/errors'
import { useRequest } from '../../shared/hooks/useRequest'
import { formatNumber } from '../../shared/ui/format'
import { ErrorBox, Loading } from '../../shared/ui/primitives'
import { cx } from '../../utils/cx'
import JobDrawer from '../data/dialogs/JobDrawer'
import { getPipeline, type PipelineCounts, type PipelineStage } from '../data/pipeline'
import { useProject } from '../projects/projectContext'
import PipelineDrawer, { type FlowStage, type FlowTab } from './PipelineDrawer'

interface StageMeta {
  key: FlowStage
  title: string
  sub: string
  /** Nền + chữ của thanh tiêu đề cột. */
  head: string
}

const STAGES: (StageMeta & { key: PipelineStage })[] = [
  { key: 'anno', title: 'Anno', sub: 'Gán nhãn', head: 'bg-[#F0EBFD] text-[#6938EF]' },
  { key: 'qc1', title: 'QC1', sub: 'Kiểm tra lần 1', head: 'bg-[#FEF0E7] text-[#E04F16]' },
  { key: 'qc2', title: 'QC2', sub: 'Audit lấy mẫu', head: 'bg-[#E3F6F3] text-[#0E9384]' },
]
const HANDOVER: StageMeta = {
  key: 'handover',
  title: 'Bàn giao',
  sub: 'Đã duyệt / đã bàn giao',
  head: 'bg-[#E7F6EC] text-[#067647]',
}

/** Các tab (= các dòng trong cột) của một bước, theo số đếm hiện tại. */
function tabsOf(stage: FlowStage, data: PipelineCounts): FlowTab[] {
  if (stage === 'handover')
    return [
      { key: 'handover_waiting', label: 'Chờ bàn giao', count: data.handover.waiting },
      { key: 'handover_delivered', label: 'Đã bàn giao', count: data.handover.delivered },
    ]
  const c = data[stage]
  return [
    { key: `${stage}_unassigned`, label: 'Chưa phân công', count: c.unassigned, tone: 'orange' },
    { key: `${stage}_waiting`, label: 'Chưa bắt đầu', count: c.waiting },
    { key: `${stage}_doing`, label: 'Đang làm', count: c.doing },
    { key: `${stage}_overdue`, label: 'Quá hạn', count: c.overdue, tone: 'pink' },
  ]
}

const totalOf = (stage: FlowStage, data: PipelineCounts) =>
  stage === 'handover' ? data.handover.waiting + data.handover.delivered : data[stage].total

/**
 * Luồng Job trên Dashboard PM: số job hiện tại ở từng bước Anno → QC1 → QC2 → Bàn giao.
 * Mỗi bước: Chưa phân công / Chưa bắt đầu / Đang làm + Quá hạn (trùng được với các dòng trên).
 * Bấm tiêu đề cột hoặc một dòng → ngăn bên phải liệt kê job; bấm job → ngăn chi tiết job.
 */
export default function DataQueueBoard() {
  const { projectId: orgId } = useProject()
  const { data, error, isLoading, retry } = useRequest(`pipeline:${orgId}`, () => getPipeline(orgId))
  const [open, setOpen] = useState<{ stage: StageMeta; key?: string } | null>(null)
  // Job đang xem chi tiết (mở từ ngăn của một bước); đóng thì quay lại ngăn bước đó, đúng tab cũ.
  const [jobId, setJobId] = useState<number | null>(null)
  const counts = data?.pipeline

  return (
    <section aria-label="Luồng Job" className="rounded-2xl border border-[#ECEBEC] bg-white px-5 pb-3 pt-3">
      <div className="mb-2 flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="text-lg font-semibold">Luồng Job</h2>
        <span className="text-xs text-[#6B6B6B]">Số job hiện tại · Quá hạn có thể trùng trạng thái</span>
      </div>
      {isLoading && !data && <Loading />}
      {error != null && !data && <ErrorBox message={getErrorMessage(error)} onRetry={retry} />}
      {counts && (
        <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
          {STAGES.map((stage) => (
            <Column
              key={stage.key}
              stage={stage}
              total={counts[stage.key].total}
              onOpen={(key) => setOpen({ stage, key })}>
              {tabsOf(stage.key, counts).map((t) => (
                <button
                  key={t.key}
                  type="button"
                  onClick={() => setOpen({ stage, key: t.key })}
                  className="group flex w-full items-center gap-2 rounded-lg px-3 py-1 text-left text-sm transition-colors hover:bg-[#F5F8FF]">
                  <span className={cx('flex-1 truncate', t.tone === 'pink' ? 'text-[#C11574]' : 'text-[#3D3D3D]')}>
                    {t.label}
                  </span>
                  <b
                    className={cx(
                      t.tone === 'pink' ? 'text-[#C11574]' : 'text-[#141414]',
                      t.count === 0 && 'opacity-60',
                    )}>
                    {formatNumber(t.count)}
                  </b>
                  <ChevronRight className="size-4 shrink-0 text-[#1570EF] transition-transform group-hover:translate-x-0.5" />
                </button>
              ))}
            </Column>
          ))}
          <Column stage={HANDOVER} onOpen={(key) => setOpen({ stage: HANDOVER, key })}>
            <div className="space-y-2 px-1 pt-0.5">
              {tabsOf('handover', counts).map((t) => (
                <button
                  key={t.key}
                  type="button"
                  onClick={() => setOpen({ stage: HANDOVER, key: t.key })}
                  className={cx(
                    'group flex w-full items-center gap-2 rounded-lg px-3 py-2.5 text-left text-sm transition-shadow hover:shadow-sm',
                    t.key === 'handover_delivered' ? 'bg-[#E7F6EC] text-[#067647]' : 'bg-[#F5F5F5] text-[#3D3D3D]',
                  )}>
                  <span className="flex-1 truncate">{t.label}</span>
                  <b className="text-[#141414]">{formatNumber(t.count)}</b>
                  <ChevronRight className="size-4 shrink-0 text-[#1570EF] transition-transform group-hover:translate-x-0.5" />
                </button>
              ))}
            </div>
          </Column>
        </div>
      )}
      {jobId != null && <JobDrawer jobId={jobId} onClose={() => setJobId(null)} onChanged={retry} />}
      {open && counts && jobId == null && (
        <PipelineDrawer
          stage={open.stage.key}
          title={open.stage.title}
          sub={open.stage.sub}
          total={totalOf(open.stage.key, counts)}
          tabs={tabsOf(open.stage.key, counts)}
          initialKey={open.key}
          onOpenJob={(id, key) => {
            setOpen({ ...open, key })
            setJobId(id)
          }}
          onClose={() => setOpen(null)}
        />
      )}
    </section>
  )
}

/** Một cột của Luồng Job: thanh tiêu đề màu (bấm → ngăn chi tiết của bước) + các dòng. */
function Column({
  stage,
  total,
  onOpen,
  children,
}: {
  stage: StageMeta
  /** Tổng job của bước; không truyền thì thanh tiêu đề chỉ có tên (cột Bàn giao). */
  total?: number
  onOpen: (key?: string) => void
  children: React.ReactNode
}) {
  return (
    <div className="flex flex-col rounded-xl border border-[#ECEBEC] p-1.5">
      <button
        type="button"
        aria-label={`Xem chi tiết bước ${stage.title}`}
        onClick={() => onOpen()}
        className={cx(
          'mb-0.5 flex items-center gap-2 rounded-lg px-3 py-1.5 text-left font-semibold outline-none transition-opacity hover:opacity-85 focus-visible:ring-2 focus-visible:ring-[#1570EF]',
          stage.head,
        )}>
        <span className="flex-1">{stage.title}</span>
        {total != null && <span>{formatNumber(total)}</span>}
        {total != null && <ChevronRight className="size-4 shrink-0" />}
      </button>
      {children}
    </div>
  )
}
