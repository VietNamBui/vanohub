import type { MyCvatSyncResult, ProjectSyncResult } from './types'

/** Định dạng thông báo tóm tắt kết quả đồng bộ organization với CVAT. */
export function formatCvatSyncSummary(result: ProjectSyncResult): string {
  const parts = [
    `${result.projects} project, ${result.tasks} task`,
    result.projects_created ? `${result.projects_created} project mới` : null,
    result.tasks_created ? `${result.tasks_created} task mới` : null,
    result.jobs_created ? `${result.jobs_created} job mới` : null,
    result.jobs_updated ? `${result.jobs_updated} job cập nhật` : null,
  ].filter(Boolean)
  return `Đã đồng bộ CVAT: ${parts.join(', ')}.`
}

/** Định dạng thông báo tóm tắt kết quả làm mới các batch của cá nhân từ CVAT. */
export function formatMyCvatSyncSummary(result: MyCvatSyncResult): string {
  if (result.batches === 0) return 'Chưa có job gắn CVAT nào để đồng bộ.'
  const parts = [
    `${result.batches} task`,
    `${result.total} job`,
    result.updated ? `${result.updated} cập nhật` : null,
    result.missing ? `${result.missing} task không còn trên CVAT` : null,
  ].filter(Boolean)
  return `Đã đồng bộ CVAT: ${parts.join(', ')}.`
}
