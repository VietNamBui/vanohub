import { CheckVerified01, ChevronRight, ClipboardCheck, PenTool02, ShieldTick } from '@untitledui/icons'
import { useState, type CSSProperties, type ReactNode } from 'react'
import { getErrorMessage } from '../../shared/api/errors'
import { useRequest } from '../../shared/hooks/useRequest'
import { ErrorBox, Loading } from '../../shared/ui/primitives'
import { cx } from '../../utils/cx'
import { useProject } from '../projects/projectContext'
import { BUCKET_LABEL, getPipeline, type PipelineBucket, type PipelineStage } from '../data/pipeline'
import JobDrawer from '../data/dialogs/JobDrawer'
import PipelineDrawer from './PipelineDrawer'

interface StageMeta {
  key: PipelineStage | 'done'
  title: string
  sub: string
  icon: ReactNode
  /** Nền nhạt + màu biểu tượng; mã màu cho đường ống nối sang bước sau. */
  chip: string
  hex: string
}

const STAGES: StageMeta[] = [
  {
    key: 'anno',
    title: 'Anno',
    sub: 'Gán nhãn',
    icon: <PenTool02 className="size-4" />,
    chip: 'bg-[#F4F3FF] text-[#6938EF]',
    hex: '#7A5AF8',
  },
  {
    key: 'qc1',
    title: 'QC1',
    sub: 'Kiểm tra lần 1',
    icon: <ClipboardCheck className="size-4" />,
    chip: 'bg-[#FEF6EE] text-[#E04F16]',
    hex: '#EF6820',
  },
  {
    key: 'qc2',
    title: 'QC2',
    sub: 'Audit lấy mẫu',
    icon: <ShieldTick className="size-4" />,
    chip: 'bg-[#F0FDF9] text-[#15B79E]',
    hex: '#15B79E',
  },
]
const DONE: StageMeta = {
  key: 'done',
  title: 'Hoàn thành',
  sub: 'Đã duyệt / bàn giao',
  icon: <CheckVerified01 className="size-4" />,
  chip: 'bg-[#ECFDF3] text-[#17B26A]',
  hex: '#17B26A',
}

const BUCKETS: { key: PipelineBucket; dot: string; bar: string }[] = [
  { key: 'unassigned', dot: 'bg-[#F38744]', bar: 'bg-[#F38744]' },
  { key: 'waiting', dot: 'bg-[#A3A3A3]', bar: 'bg-[#C4C4C4]' },
  { key: 'doing', dot: 'bg-[#1570EF]', bar: 'bg-[#1570EF]' },
]

/**
 * Luồng công việc (Data Queue) trên Dashboard PM: job đang ở đâu trong luồng Anno → QC1 → QC2 → Hoàn thành.
 * Mỗi bước 3 ô (Chưa assign / Chưa bắt đầu / Đang làm). Bấm thẻ (hoặc một ô) → ngăn bên phải liệt kê các job
 * của bước đó theo từng ô; từ ngăn có thể mở trang Job đã lọc sẵn.
 * Cùng kiểu khung trắng với "Phân tích", "Task cần xử lý"; các bước nối bằng đường ống nhỏ chảy trái → phải.
 */
export default function DataQueueBoard() {
  const { projectId: orgId } = useProject()
  const { data, error, isLoading, retry } = useRequest(`pipeline:${orgId}`, () => getPipeline(orgId))
  const [open, setOpen] = useState<{ stage: StageMeta; bucket?: PipelineBucket } | null>(null)
  // Job đang xem chi tiết (mở từ ngăn của một bước); đóng thì quay lại ngăn bước đó, đúng tab cũ.
  const [jobId, setJobId] = useState<number | null>(null)
  const total = data
    ? STAGES.reduce((s, st) => s + data.pipeline[st.key as PipelineStage].total, 0) + data.pipeline.done
    : 0
  const donePct = total && data ? Math.round((data.pipeline.done * 100) / total) : 0

  return (
    <section aria-label="Luồng công việc" className="rounded-2xl border border-[#ECEBEC] bg-white px-5 pb-4 pt-4">
      <h2 className="mb-3 text-lg font-semibold">Luồng công việc</h2>
      {isLoading && !data && <Loading />}
      {error != null && !data && <ErrorBox message={getErrorMessage(error)} onRetry={retry} />}
      {data && (
        <div className="grid items-stretch gap-y-3 lg:grid-cols-[minmax(0,1fr)_64px_minmax(0,1fr)_64px_minmax(0,1fr)_64px_minmax(0,0.8fr)]">
          {STAGES.map((stage, i) => [
            <StageColumn
              key={stage.key}
              stage={stage}
              counts={data.pipeline[stage.key as PipelineStage]}
              onOpen={(bucket) => setOpen({ stage, bucket })}
            />,
            <Pipe key={`${stage.key}-pipe`} from={stage.hex} to={STAGES[i + 1]?.hex ?? DONE.hex} />,
          ])}
          <button
            type="button"
            onClick={() => setOpen({ stage: DONE })}
            style={{ borderTopColor: DONE.hex }}
            className="group flex flex-col rounded-xl border border-t-[3px] border-[#E3E2E3] bg-white px-3 py-2.5 text-left text-[#141414] transition-shadow hover:shadow-md">
            <Header stage={DONE} total={data.pipeline.done} />
            <div className="mt-3 h-1.5 overflow-hidden rounded-full bg-[#F1F0F1]">
              <div
                className="h-full rounded-full bg-[#17B26A] transition-all duration-500"
                style={{ width: `${donePct}%` }}
              />
            </div>
            <p className="mt-3 text-sm text-[#525252]">
              <b className="text-[#067647]">{donePct}%</b> tổng {total.toLocaleString('vi-VN')} job
            </p>
            <span className="mt-auto flex items-center gap-1 pt-2 text-sm font-semibold text-[#1570EF]">
              Xem job hoàn thành <ChevronRight className="size-4 transition-transform group-hover:translate-x-0.5" />
            </span>
          </button>
        </div>
      )}
      {jobId != null && <JobDrawer jobId={jobId} onClose={() => setJobId(null)} onChanged={retry} />}
      {open && data && jobId == null && (
        <PipelineDrawer
          stage={open.stage.key}
          title={open.stage.title}
          sub={open.stage.sub}
          counts={open.stage.key === 'done' ? { total: data.pipeline.done } : data.pipeline[open.stage.key]}
          initialBucket={open.bucket}
          onOpenJob={(id, bucket) => {
            setOpen({ ...open, bucket })
            setJobId(id)
          }}
          onClose={() => setOpen(null)}
        />
      )}
    </section>
  )
}

function Header({ stage, total }: { stage: StageMeta; total: number }) {
  return (
    <div className="flex items-center gap-2.5">
      <span className={cx('flex size-8 shrink-0 items-center justify-center rounded-lg', stage.chip)}>
        {stage.icon}
      </span>
      <span className="min-w-0 flex-1">
        <b className="block leading-tight">{stage.title}</b>
        <span className="block truncate text-xs text-[#6B6B6B]">{stage.sub}</span>
      </span>
      <b className="text-2xl leading-none">{total}</b>
    </div>
  )
}

function StageColumn({
  stage,
  counts,
  onOpen,
}: {
  stage: StageMeta
  counts: Record<PipelineBucket | 'total', number>
  /** Mở ngăn chi tiết; bucket = ô được bấm (không có = bấm cả thẻ). */
  onOpen: (bucket?: PipelineBucket) => void
}) {
  return (
    // Bấm chỗ trống của thẻ cũng mở ngăn (tiện cho chuột); bàn phím dùng nút ở tiêu đề hoặc từng ô.
    <div
      onClick={() => onOpen()}
      style={{ borderTopColor: stage.hex }}
      className="flex cursor-pointer flex-col rounded-xl border border-t-[3px] border-[#E3E2E3] bg-white px-3 py-2.5 transition-shadow hover:shadow-md">
      <button
        type="button"
        aria-label={`Xem chi tiết bước ${stage.title}`}
        onClick={(e) => {
          e.stopPropagation()
          onOpen()
        }}
        className="rounded-lg text-left outline-none focus-visible:ring-2 focus-visible:ring-[#1570EF]">
        <Header stage={stage} total={counts.total} />
      </button>
      <div className="mt-3 flex h-1.5 gap-0.5 overflow-hidden rounded-full bg-[#F1F0F1]">
        {BUCKETS.map(
          (b) =>
            counts[b.key] > 0 && (
              <div
                key={b.key}
                className={cx('h-full', b.bar)}
                style={{ width: `${(counts[b.key] / Math.max(counts.total, 1)) * 100}%` }}
              />
            ),
        )}
      </div>
      <div className="-mx-2 mt-2">
        {BUCKETS.map((b) => {
          const n = counts[b.key]
          return (
            <button
              key={b.key}
              type="button"
              onClick={(e) => {
                e.stopPropagation()
                onOpen(b.key)
              }}
              className="group flex w-full items-center gap-2.5 rounded-lg px-2 py-1.5 text-left text-sm text-[#141414] transition-colors hover:bg-[#F5F8FF]">
              <span className={cx('size-2 shrink-0 rounded-full', b.dot)} />
              <span className="flex-1 truncate text-[#3D3D3D]">{BUCKET_LABEL[b.key]}</span>
              <b
                className={cx(
                  'min-w-7 rounded-full px-2 text-center text-sm',
                  n === 0 ? 'text-[#A3A3A3]' : b.key === 'unassigned' ? 'bg-[#FEF0E7] text-[#C4320A]' : 'bg-[#F1F0F1]',
                )}>
                {n}
              </b>
              <ChevronRight className="size-4 text-[#C4C4C4] transition-transform group-hover:translate-x-0.5 group-hover:text-[#1570EF]" />
            </button>
          )
        })}
      </div>
    </div>
  )
}

/** Đường ống nhỏ nối hai bước (chuyển màu bước trước → bước sau, hạt sáng chảy trái → phải). */
function Pipe({ from, to }: { from: string; to: string }) {
  const style = { '--pipe-from': from, '--pipe-to': to } as CSSProperties
  return (
    <div aria-hidden className="flex items-center justify-center" style={style}>
      <div className="relative hidden w-full items-center lg:flex">
        <div className="pipe-tube h-3 flex-1 rounded-full" />
        <span
          className="-ml-1 flex size-6 shrink-0 items-center justify-center rounded-full bg-white shadow-sm ring-2"
          style={{ '--tw-ring-color': to } as CSSProperties}>
          <ChevronRight className="size-4" style={{ color: to }} />
        </span>
      </div>
      <div className="flex flex-col items-center lg:hidden">
        <div className="pipe-tube-down h-6 w-3 rounded-full" />
        <span
          className="-mt-1 flex size-6 rotate-90 items-center justify-center rounded-full bg-white shadow-sm ring-2"
          style={{ '--tw-ring-color': to } as CSSProperties}>
          <ChevronRight className="size-4" style={{ color: to }} />
        </span>
      </div>
    </div>
  )
}
