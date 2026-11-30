/**
 * Kiểu dữ liệu cho nhóm "Dữ liệu" (Project / Task / Job / Hàng đợi) theo thiết kế mới.
 * Ánh xạ tên: Dataset (backend) = "Project" (CVAT project) · Batch (backend) = "Task" (CVAT task).
 */
import type { UserBrief } from '../../shared/api/types'

export interface DataProject {
  id: number
  name: string
  description: string
  status: 'active' | 'locked' | 'delivered'
  deadline: string | null
  is_overdue?: boolean
  due_state?: 'overdue' | 'soon' | 'normal' | 'none'
  cvat_project_id: number | null
  last_synced_at: string | null
  created_at: string
  task_count: number
  job_count: number
  done_count: number
  delivered_count: number
  delivered_batch_count?: number
  progress: number
  is_delivered: boolean
  ready_for_delivery?: boolean
  delivery_status?: 'empty' | 'delivered' | 'ready' | 'in_progress'
  /** % frame QC2 riêng của project (null = theo organization). */
  sampling_rate_override: number | null
}

export type Priority = 'low' | 'normal' | 'high'

export interface DataTask {
  id: number
  name: string
  dataset: number
  dataset_name: string
  dataset_deadline: string | null
  cvat_task_id: number | null
  status: 'active' | 'locked' | 'delivered'
  deadline: string | null
  team: number | null
  team_name: string | null
  assigned_at: string | null
  priority: Priority
  auto_lock_overdue: boolean
  last_synced_at: string | null
  created_at: string
  job_count: number
  done_count: number
  qc1_passed_count?: number
  pending_qc2_count: number
  ready_for_qc2_confirm?: boolean
  escalated_count: number
  overdue_count: number
  in_progress_count: number
}

export interface AutoAssignPayload {
  stage: 'annotation' | 'qc1'
  job_ids?: number[]
  batch?: number | null
  dataset?: number | null
  respect_wip_limit?: boolean
  require_cvat_linked?: boolean
  dry_run?: boolean
  note?: string
}

export interface AutoAssignResult {
  dry_run: boolean
  stage: 'annotation' | 'qc1'
  annotator_wip_limit: number
  effective_qc1_wip_limit: number
  assigned_count: number
  skipped_count: number
  assignments: { job_id: number; job_name: string; user_id: number; username: string; full_name: string }[]
  skipped: { job_id: number; job_name: string; reason: string }[]
}

export interface Candidate {
  user: UserBrief
  team: { id: number; name: string } | null
  status: MemberStatus
  /** Số job đang giữ ở vị trí này / tổng mọi vị trí. */
  held: number
  held_total: number
  /** Sản lượng hôm nay ở vị trí này (Anno: object, QC1/QC2: job) và KPI ngày. */
  today: number
  target: number
  cvat_linked: boolean
}

export interface Candidates {
  anno: Candidate[]
  qc1: Candidate[]
  qc2: Candidate[]
  /** KPI ngày của organization theo vị trí. */
  targets: { anno: number; qc1: number; qc2: number }
}

export type MemberStatus = 'onboard' | 'overloaded' | 'offline'

export type CvatState = 'new' | 'in progress' | 'rejected' | 'completed'
