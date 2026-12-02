import { ChevronRight, Lock01 } from '@untitledui/icons'
import { useState, type ReactNode } from 'react'
import { Link } from 'react-router'
import { getErrorMessage } from '../../shared/api/errors'
import { useRequest } from '../../shared/hooks/useRequest'
import { dayMonth, daysLeft, formatNumber } from '../../shared/ui/format'
import { Badge, Drawer, ErrorBox, Loading } from '../../shared/ui/primitives'
import { cx } from '../../utils/cx'
import { listTaskJobs } from '../data/api'
import type { PipelineStage } from '../data/pipeline'
import type { Job } from '../jobs/types'
import { useProject } from '../projects/projectContext'

/** Bước của Luồng Job: Anno / QC1 / QC2 hoặc Bàn giao. */
export type FlowStage = PipelineStage | 'handover'

/** Một tab của ngăn: khoá lọc job ở backend (jobs/pipeline.py, vd. "anno_waiting", "qc1_overdue", "handover_waiting"). */
export interface FlowTab {
  key: string
  label: string
  count: number
  /** Tô màu số đếm khi > 0 (Chưa phân công: cam, Quá hạn: hồng). */
  tone?: 'orange' | 'pink'
}

/** Số job tối đa tải cho một tab; nhiều hơn thì xem đủ ở trang Job. */
const LIMIT = 50
const HOLDER_ROLE: Record<FlowStage, string> = { anno: 'Anno', qc1: 'QC1', qc2: 'QC2', handover: 'Anno' }
const TONE = { orange: 'bg-[#FEF0E7] text-[#C4320A]', pink: 'bg-[#FDEAF4] text-[#C11574]' }

/** Người đang giữ job ở bước đang xem (Bàn giao: người đã gán nhãn). */
function holder(job: Job, stage: FlowStage) {
  if (stage === 'qc1') return job.qc1_reviewer
  if (stage === 'qc2') return job.qc2?.auditor ?? null
  return job.annotator
}

/** Trang Job lọc sẵn đúng tab đang xem. */
function jobsPageQuery(key: string) {
  const [stage, bucket] = key.split('_')
  if (stage === 'handover') return 'stage=done'
  if (bucket === 'overdue') return `stage=${stage}&flag=overdue`
  return `pipeline=${key}`
}

/** Job quá hạn lên đầu, rồi theo hạn gần nhất; job chưa có hạn xuống cuối. */
function byUrgency(a: Job, b: Job) {
  if (a.is_overdue !== b.is_overdue) return a.is_overdue ? -1 : 1
  const da = a.deadline ? new Date(a.deadline).getTime() : Infinity
  const db = b.deadline ? new Date(b.deadline).getTime() : Infinity
  return da - db
}

function Deadline({ job, done }: { job: Job; done: boolean }) {
  if (!job.deadline) return <span className="text-xs text-[#A3A3A3]">Chưa có hạn</span>
  const left = daysLeft(job.deadline) ?? 0
  if (!done && job.is_overdue) return <Badge tone="pink">Quá hạn {Math.max(1, -left)} ngày</Badge>
  if (!done && left <= 1) return <Badge tone="orange">Hạn {left === 0 ? 'hôm nay' : 'ngày mai'}</Badge>
  return <span className="text-xs text-[#6B6B6B]">Hạn {dayMonth(job.deadline)}</span>
}

function JobRow({ job, stage, onOpen }: { job: Job; stage: FlowStage; onOpen: () => void }) {
  const person = holder(job, stage)
  const tags: ReactNode[] = []
  if (job.rework_round > 0)
    tags.push(
      <Badge key="rw" tone="purple">
        Sửa lần {job.rework_round}
      </Badge>,
    )
  if (job.is_escalated)
    tags.push(
      <Badge key="esc" tone="pink">
        Escalated
      </Badge>,
    )
  if (job.is_locked)
    tags.push(
      <Badge key="lock" tone="gray" icon={<Lock01 className="size-3" />}>
        Đang khoá
      </Badge>,
    )
  return (
    <button
      type="button"
      onClick={onOpen}
      className="group block w-full rounded-2xl border border-[#ECEBEC] px-4 py-3 text-left text-[#141414] transition-colors hover:border-[#B2CCFF] hover:bg-[#F5F8FF]">
      <span className="flex items-center justify-between gap-3">
        <b className="shrink-0">{job.code}</b>
        <Deadline job={job} done={stage === 'handover'} />
      </span>
      <span className="mt-0.5 block truncate text-sm text-[#3D3D3D]">{job.batch_name}</span>
      <span className="mt-2 flex items-center gap-2 text-sm">
        <span className="text-[#6B6B6B]">{HOLDER_ROLE[stage]}:</span>
        {person ? (
          <span className="min-w-0 flex-1 truncate font-semibold">{person.full_name}</span>
        ) : (
          <span className="flex-1 font-semibold text-[#C4320A]">Chưa giao</span>
        )}
        <span className="shrink-0 text-xs text-[#6B6B6B]">
          {formatNumber(job.frame_count)} frame · {formatNumber(job.object_count)} object
        </span>
        <ChevronRight className="size-4 shrink-0 text-[#C4C4C4] group-hover:text-[#1570EF]" />
      </span>
      {tags.length > 0 && <span className="mt-2 flex flex-wrap gap-1.5">{tags}</span>}
    </button>
  )
}

function JobList({
  stage,
  pipelineKey,
  onOpenJob,
}: {
  stage: FlowStage
  pipelineKey: string
  onOpenJob: (jobId: number) => void
}) {
  const { projectId: orgId } = useProject()
  const { data, error, isLoading, retry } = useRequest(`pipeline-jobs:${orgId}:${pipelineKey}`, () =>
    listTaskJobs(orgId, { pipeline: pipelineKey, page_size: LIMIT }),
  )
  if (isLoading) return <Loading />
  if (error != null || !data) return <ErrorBox message={getErrorMessage(error)} onRetry={retry} />
  const jobs = [...data.results].sort(byUrgency)
  return (
    <div className="space-y-2.5">
      {jobs.length === 0 && <p className="py-10 text-center text-sm text-[#6B6B6B]">Không có job nào ở đây.</p>}
      {jobs.map((job) => (
        <JobRow key={job.id} job={job} stage={stage} onOpen={() => onOpenJob(job.id)} />
      ))}
      {data.count > jobs.length && (
        <p className="pt-1 text-center text-xs text-[#6B6B6B]">
          Đang hiện {jobs.length} / {formatNumber(data.count)} job — xem đủ ở trang Job.
        </p>
      )}
    </div>
  )
}

/**
 * Ngăn chi tiết một bước của "Luồng Job": các job của bước đó, mỗi tab một ô
 * (Chưa phân công / Chưa bắt đầu / Đang làm / Quá hạn; Bàn giao: Chờ bàn giao / Đã bàn giao).
 */
export default function PipelineDrawer({
  stage,
  title,
  sub,
  total,
  tabs,
  initialKey,
  onOpenJob,
  onClose,
}: {
  stage: FlowStage
  title: string
  sub: string
  total: number
  tabs: FlowTab[]
  /** Tab mở sẵn (ô được bấm); không có = tab đầu tiên có job. */
  initialKey?: string
  /** Bấm một job: mở ngăn chi tiết job (kèm tab đang xem để quay lại đúng chỗ). */
  onOpenJob: (jobId: number, tabKey: string) => void
  onClose: () => void
}) {
  const { projectId: orgId } = useProject()
  const [key, setKey] = useState(initialKey ?? tabs.find((t) => t.count > 0)?.key ?? tabs[0].key)

  return (
    <Drawer
      title={title}
      subtitle={`${sub} · ${formatNumber(total)} job`}
      onClose={onClose}
      footer={
        <Link
          to={`/projects/${orgId}/data/jobs?${jobsPageQuery(key)}`}
          className="flex w-full items-center justify-center gap-1 rounded-full border border-[#E3E2E3] py-2.5 text-sm font-semibold text-[#1570EF]! hover:bg-[#F5F8FF]">
          Mở trên trang Job
          <ChevronRight className="size-4" />
        </Link>
      }>
      <div className="p-6">
        <div role="tablist" aria-label="Tình trạng" className="mb-4 flex flex-wrap gap-1.5">
          {tabs.map((t) => (
            <button
              key={t.key}
              type="button"
              role="tab"
              aria-selected={t.key === key}
              onClick={() => setKey(t.key)}
              className={cx(
                'flex items-center gap-1.5 rounded-full border px-3 py-1.5 text-sm transition-colors',
                t.key === key
                  ? 'border-[#84ADFF] bg-[#EAF2FD] font-semibold text-[#1570EF]'
                  : 'border-[#E3E2E3] text-[#525252] hover:bg-[#F7F7F7]',
              )}>
              {t.label}
              <span
                className={cx(
                  'rounded-full px-1.5 text-xs font-semibold',
                  t.tone && t.count > 0 ? TONE[t.tone] : 'bg-[#F1F0F1] text-[#525252]',
                )}>
                {t.count}
              </span>
            </button>
          ))}
        </div>
        <JobList key={key} stage={stage} pipelineKey={key} onOpenJob={(id) => onOpenJob(id, key)} />
      </div>
    </Drawer>
  )
}
