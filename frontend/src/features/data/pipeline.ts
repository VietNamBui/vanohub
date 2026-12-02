import { apiClient } from '../../shared/api/client'
import { cleanParams } from '../../shared/api/types'

/** Data Queue: luồng Anno → QC1 → QC2 → Hoàn thành; mỗi bước chia 3 ô (khớp backend jobs/pipeline.py). */
export type PipelineStage = 'anno' | 'qc1' | 'qc2'
export type PipelineBucket = 'unassigned' | 'waiting' | 'doing'

/** Số job từng ô của một bước. overdue = job quá hạn ở bước đó (trùng với 3 ô kia, không cộng vào total). */
export type StageCounts = Record<PipelineBucket | 'total' | 'overdue', number>

export interface PipelineCounts {
  anno: StageCounts
  qc1: StageCounts
  qc2: StageCounts
  done: number
  /** Bàn giao: waiting = đã duyệt, chờ Deliver; delivered = đã bàn giao. */
  handover: { waiting: number; delivered: number }
}

export const STAGE_LABEL: Record<PipelineStage, string> = { anno: 'Anno', qc1: 'QC1', qc2: 'QC2' }
export const BUCKET_LABEL: Record<PipelineBucket, string> = {
  unassigned: 'Chưa assign',
  waiting: 'Chưa bắt đầu',
  doing: 'Đang làm',
}

/** Nhãn của một ô (vd. "anno_waiting" → "Anno · Chưa bắt đầu"), null nếu khoá không hợp lệ. */
export function pipelineLabel(key: string | null): string | null {
  if (key === 'done') return 'Hoàn thành'
  const [stage, bucket] = (key ?? '').split('_') as [PipelineStage, PipelineBucket]
  return STAGE_LABEL[stage] && BUCKET_LABEL[bucket] ? `${STAGE_LABEL[stage]} · ${BUCKET_LABEL[bucket]}` : null
}

export const getPipeline = async (orgId: number, batch?: number, team?: number) =>
  (
    await apiClient.get<{ pipeline: PipelineCounts; total: number }>(`/projects/${orgId}/job-queue/`, {
      params: cleanParams({ batch, team }),
    })
  ).data

// ---- Tính bước / tình trạng của một job ngay trên giao diện (khớp backend jobs/pipeline.py) ----

export type JobStageKey = PipelineStage | 'done'

const ANNO = ['pending_annotation', 'annotating', 'rework']
const QC1 = ['pending_qc1', 'qc1_reviewing']

interface PipelineJob {
  status: string
  cvat_state: string
  annotator: { id: number } | null
  qc1_reviewer: { id: number } | null
  qc2: { auditor: { id: number } | null; result: string } | null
}

export function jobStage(job: PipelineJob): JobStageKey | null {
  if (ANNO.includes(job.status)) return 'anno'
  if (QC1.includes(job.status)) return 'qc1'
  if (job.status === 'pending_qc2') return 'qc2'
  if (job.status === 'approved' || job.status === 'delivered') return 'done'
  return null
}

export function jobBucket(job: PipelineJob): PipelineBucket | null {
  switch (jobStage(job)) {
    case 'anno':
      return !job.annotator ? 'unassigned' : job.status === 'annotating' ? 'doing' : 'waiting'
    case 'qc1':
      return !job.qc1_reviewer ? 'unassigned' : job.status === 'qc1_reviewing' ? 'doing' : 'waiting'
    case 'qc2':
      return !(job.qc2?.auditor && job.qc2.result === 'pending')
        ? 'unassigned'
        : job.cvat_state === 'in progress'
          ? 'doing'
          : 'waiting'
    default:
      return null
  }
}
