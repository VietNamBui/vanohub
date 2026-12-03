import type { UserBrief } from '../../shared/api/types'
import type { ActivityLog } from '../projects/types'

export type JobStatus =
  | 'pending_annotation'
  | 'annotating'
  | 'pending_qc1'
  | 'qc1_reviewing'
  | 'rework'
  | 'pending_qc2'
  | 'approved'
  | 'delivered'

export type Stage = 'annotation' | 'qc1' | 'qc2' | 'done'

export interface Job {
  id: number
  /** Mã hiển thị "J-<id CVAT job>". */
  code: string
  name: string
  status: JobStatus
  status_label: string
  stage: Stage
  /** Task (CVAT task) chứa job. */
  batch: number
  batch_name: string
  dataset: number
  dataset_name: string
  annotator: UserBrief | null
  qc1_reviewer: UserBrief | null
  /** Chỉ có khi job được lấy mẫu trong đợt audit QC2 đang mở. */
  qc2: Qc2Assignment | null
  deadline: string | null
  is_overdue: boolean
  rework_round: number
  max_rework_rounds: number
  is_escalated: boolean
  is_locked: boolean
  frame_count: number
  object_count: number
  cvat_job_id: number | null
  cvat_task_id: number | null
  cvat_stage: string
  cvat_state: string
  cvat_url: string | null
  cvat_start_frame: number
  updated_at: string
  /** Ngày giao cho Anno. */
  assigned_at: string | null
  /** Lần đổi trạng thái gần nhất (vd. lúc vào hàng Chờ QC2). */
  status_changed_at: string | null
  annotation_completed_at: string | null
  qc1_completed_at: string | null
  first_qc1_result?: '' | 'pass' | 'reject'
  first_qc1_decided_at?: string | null
  delivered_at: string | null
  /** Mọi người đã / đang tham gia job (Anno → QC1 → QC2); current = false là người đã bị gỡ / đổi. */
  participants?: { user: UserBrief; role: 'Anno' | 'QC1' | 'QC2'; current: boolean }[]
}

export interface JobErrorBrief {
  id: number
  stage: 'qc1' | 'qc2'
  rework_round: number
  category: string
  severity: string
  location: string
  description: string
  reported_by: UserBrief | null
  created_at: string
}

/** Một dòng "Lịch sử thay đổi" (backend đã diễn giải thành câu). */
export interface JobHistoryItem {
  id: number
  at: string
  actor: UserBrief | null
  action: string
  summary: string
  note: string
}

/** Một bước trong mục "Lịch sử" (Giao job → Anno → QC1 trả về → Anno làm lại → …). */
export interface JobStep {
  label: string
  sub: string | null
  at: string | null
  who: UserBrief | null
  /** done: đã xong · returned: bị trả về · removed: gỡ người · current: đang làm · todo: chưa tới */
  state: 'done' | 'returned' | 'removed' | 'current' | 'todo'
}

export interface TrackFpyRow {
  kind: 'track' | 'shape'
  track_id: number | null
  shape_id: number | null
  object_id: number
  status: 'pass' | 'edge' | 'fail'
  active_frames: number
  pass_frames: number
  edge_frames: number
  fail_frames: number
  fpy: number | null
  edge_deviance: number | null
  fail_rate: number | null
  pass_plus_edge: number | null
}

export interface JobFpyDetail {
  measured: boolean
  first_qc1_result: 'pass' | 'reject' | null
  first_qc1_decided_at: string | null
  fpy: number | null
  edge_deviance: number | null
  fail_rate: number | null
  pass_plus_edge: number | null
  total_tracks: number
  missing_tracks: number
  denominator: number
  passed_tracks: number
  edge_tracks: number
  fail_tracks: number
  clarification_issues?: number
  unmapped_issues: number
  unlinked_owner_issues: number
  tracks: TrackFpyRow[]
}

/** Issue QC ghi trên CVAT vào job (không tính issue Auto QC và issue chính Anno tự ghi). */
export interface JobIssue {
  id: number
  frame: number
  message: string
  defect_code?: string
  primary_category?: string
  severity?: 'minor' | 'major' | 'critical' | string
  frame_start?: number | null
  frame_end?: number | null
  track_id?: number | null
  shape_id?: number | null
  resolved: boolean
  cvat_resolved?: boolean
  tampered?: boolean
  source_missing?: boolean
  created_at: string
  by: string | null
  resolved_by?: string | null
  resolved_at?: string | null
}

export interface JobDetail extends Job {
  timeline: ActivityLog[]
  history: JobHistoryItem[]
  steps: JobStep[]
  errors: JobErrorBrief[]
  fpy?: JobFpyDetail
  issues?: JobIssue[]
}

export interface JobFilters {
  page?: number
  page_size?: number
  stage?: Stage | ''
  status?: string
  dataset?: number
  /** Task (CVAT task). */
  batch?: number
  assignee?: number
  search?: string
  escalated?: boolean
  overdue?: boolean
  unassigned?: boolean
  locked?: boolean
  ordering?: string
}

export interface QueueStage {
  stage: 'annotation' | 'qc1' | 'qc2'
  total: number
  unassigned: number
  rework: number
  escalated: number
  overdue: number
  locked: number
  by_status: Partial<Record<JobStatus, number>>
}

export interface Qc2Assignment {
  sample_id: number
  audit_id: number
  result: 'pending' | 'pass' | 'reject'
  auditor: UserBrief | null
}
