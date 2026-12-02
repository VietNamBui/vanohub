import { ChevronRight, Lock01 } from '@untitledui/icons'
import { useState, type ReactNode } from 'react'
import { Link } from 'react-router'
import { getErrorMessage } from '../../shared/api/errors'
import { useRequest } from '../../shared/hooks/useRequest'
import { dayMonth, daysLeft, formatNumber } from '../../shared/ui/format'
import { Badge, Drawer, ErrorBox, Loading, Segmented } from '../../shared/ui/primitives'
import { cx } from '../../utils/cx'
import { listTaskJobs } from '../data/api'
import { BUCKET_LABEL, type PipelineBucket, type PipelineStage } from '../data/pipeline'
import type { Job } from '../jobs/types'
import { useProject } from '../projects/projectContext'

/** Số job tối đa tải cho một ô; nhiều hơn thì xem đủ ở trang Job. */
const LIMIT = 50
const BUCKETS: PipelineBucket[] = ['unassigned', 'waiting', 'doing']
const HOLDER_ROLE: Record<PipelineStage | 'done', string> = { anno: 'Anno', qc1: 'QC1', qc2: 'QC2', done: 'Anno' }

/** Người đang giữ job ở bước đang xem (Hoàn thành: người đã gán nhãn). */
function holder(job: Job, stage: PipelineStage | 'done') {
  if (stage === 'qc1') return job.qc1_reviewer
  if (stage === 'qc2') return job.qc2?.auditor ?? null
  return job.annotator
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

function JobRow({ job, stage, onOpen }: { job: Job; stage: PipelineStage | 'done'; onOpen: () => void }) {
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
        <Deadline job={job} done={stage === 'done'} />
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
  stage: PipelineStage | 'done'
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
 * Ngăn chi tiết một bước của "Luồng công việc": các job đang ở bước đó, chia theo Chưa assign / Chưa bắt đầu / Đang làm.
 * Bước "Hoàn thành" chỉ có một danh sách (đã duyệt / đã bàn giao).
 */
export default function PipelineDrawer({
  stage,
  title,
  sub,
  counts,
  initialBucket,
  onOpenJob,
  onClose,
}: {
  stage: PipelineStage | 'done'
  title: string
  sub: string
  /** Số job từng ô (bước Hoàn thành: chỉ total). */
  counts: Partial<Record<PipelineBucket, number>> & { total: number }
  initialBucket?: PipelineBucket
  /** Bấm một job: mở ngăn chi tiết job đó (kèm ô đang xem để quay lại đúng tab). */
  onOpenJob: (jobId: number, bucket: PipelineBucket) => void
  onClose: () => void
}) {
  const { projectId: orgId } = useProject()
  const firstNonEmpty = BUCKETS.find((b) => (counts[b] ?? 0) > 0) ?? 'unassigned'
  const [bucket, setBucket] = useState<PipelineBucket>(initialBucket ?? firstNonEmpty)
  const key = stage === 'done' ? 'done' : `${stage}_${bucket}`

  return (
    <Drawer
      title={title}
      subtitle={`${sub} · ${formatNumber(counts.total)} job`}
      onClose={onClose}
      footer={
        <Link
          to={`/projects/${orgId}/data/jobs?pipeline=${key}`}
          className="flex w-full items-center justify-center gap-1 rounded-full border border-[#E3E2E3] py-2.5 text-sm font-semibold text-[#1570EF]! hover:bg-[#F5F8FF]">
          Mở trên trang Job
          <ChevronRight className="size-4" />
        </Link>
      }>
      <div className="p-6">
        {stage !== 'done' && (
          <div className="mb-4">
            <Segmented<PipelineBucket>
              value={bucket}
              onChange={setBucket}
              options={BUCKETS.map((b) => ({
                value: b,
                label: (
                  <span className="flex items-center gap-1.5">
                    {BUCKET_LABEL[b]}
                    <span
                      className={cx(
                        'rounded-full px-1.5 text-xs font-semibold',
                        b === 'unassigned' && (counts[b] ?? 0) > 0
                          ? 'bg-[#FEF0E7] text-[#C4320A]'
                          : 'bg-[#F1F0F1] text-[#525252]',
                      )}>
                      {counts[b] ?? 0}
                    </span>
                  </span>
                ),
              }))}
            />
          </div>
        )}
        <JobList key={key} stage={stage} pipelineKey={key} onOpenJob={(id) => onOpenJob(id, bucket)} />
      </div>
    </Drawer>
  )
}
