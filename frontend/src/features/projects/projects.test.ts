import { describe, expect, it } from 'vitest'
import { formatCvatSyncSummary, formatMyCvatSyncSummary } from './projectHelpers'

describe('projects helpers', () => {
  it('formats organization CVAT sync summaries', () => {
    expect(
      formatCvatSyncSummary({
        projects: 2,
        projects_created: 1,
        tasks: 5,
        tasks_created: 2,
        jobs_created: 8,
        jobs_updated: 3,
        assignees_pushed: 0,
        waiting_link: 0,
      }),
    ).toBe('Đã đồng bộ CVAT: 2 project, 5 task, 1 project mới, 2 task mới, 8 job mới, 3 job cập nhật.')
  })

  it('formats scoped personal CVAT sync summaries', () => {
    expect(formatMyCvatSyncSummary({ batches: 0, updated: 0, total: 0, missing: 0 })).toBe(
      'Chưa có job gắn CVAT nào để đồng bộ.',
    )
    expect(formatMyCvatSyncSummary({ batches: 2, updated: 3, total: 5, missing: 1 })).toBe(
      'Đã đồng bộ CVAT: 2 task, 5 job, 3 cập nhật, 1 task không còn trên CVAT.',
    )
  })
})
