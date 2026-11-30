import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'
import { StageBadge, StateBadge } from './data/components'
import { jobBucket, jobStage } from './data/pipeline'
import { ACTION_LABELS } from './jobs/constants'
import type { Job } from './jobs/types'
import { MemberStatusDot, PositionBadges } from './people/components'
import { ACTIVITY_ACTION_LABELS, computeDeliveryDh07Summary } from './projects/projectHelpers'
import type { Delivery, DeliveryCandidate } from './projects/types'
import type { JobIssue } from './quality/types'

const mockUseRequest = vi.fn()
const mockUseProject = vi.fn()

vi.mock('../shared/hooks/useRequest', () => ({
  useRequest: (...args: unknown[]) => mockUseRequest(...args),
}))
vi.mock('./projects/projectContext', () => ({
  useProject: () => mockUseProject(),
}))

import JobIssuesPanel from './quality/components/JobIssuesPanel'
import KpiCard from './shell/KpiCard'

function makeIssue(overrides: Partial<JobIssue> = {}): JobIssue {
  return {
    id: 1,
    job: 10,
    job_name: 'Job #49',
    cvat_issue_id: 1574,
    first_comment_id: 1,
    defect_code: 'LBL-01',
    primary_category: 'E1',
    severity: 'major',
    source: 'manual',
    is_clarification: false,
    frame_number: 2,
    frame_start: null,
    frame_end: null,
    track_id: null,
    shape_id: null,
    position: [0, 0],
    message: 'Sai nhãn xe tải',
    author: { id: 2, username: 'qc1', full_name: 'QC One' },
    author_cvat_id: 106,
    author_stage: 'qc1',
    authority_status: 'valid',
    status: 'open',
    is_disputed: false,
    dispute_reason: '',
    cvat_resolved: false,
    cvat_last_comment_id: 1,
    cvat_reopen_drift: false,
    tampered: false,
    tamper_reason: '',
    source_missing: false,
    cvat_synced_at: '2026-11-30T00:00:00Z',
    ruling_label: '',
    ruling_attributes: {},
    ruling_note: '',
    ruled_by: null,
    ruled_at: null,
    created_at: '2026-11-30T00:00:00Z',
    updated_at: '2026-11-30T00:00:00Z',
    ...overrides,
  }
}

describe('MVP P1 UI components & helpers', () => {
  it('renders JobIssuesPanel per role and hides Annotator dispute actions by default', () => {
    const openIssue = makeIssue({ id: 11, cvat_issue_id: 1574, status: 'open' })
    const addressedIssue = makeIssue({ id: 12, cvat_issue_id: 1575, status: 'addressed' })
    const tamperedIssue = makeIssue({ id: 13, cvat_issue_id: 1576, status: 'unclear', tampered: true, tamper_reason: 'edited' })

    mockUseRequest.mockReturnValue({
      data: { count: 3, results: [openIssue, addressedIssue, tamperedIssue] },
      error: null,
      isLoading: false,
      retry: vi.fn(),
    })

    const annoHtml = renderToStaticMarkup(
      <JobIssuesPanel
        projectId={1}
        jobId={10}
        jobStatus="rework"
        cvatJobId={49}
        mode="annotator"
      />,
    )
    expect(annoHtml).toContain('#1574')
    expect(annoHtml).toContain('Đã sửa')
    expect(annoHtml).not.toContain('Phản hồi')

    const qc1Html = renderToStaticMarkup(
      <JobIssuesPanel
        projectId={1}
        jobId={10}
        jobStatus="qc1_reviewing"
        cvatJobId={49}
        mode="qc1"
      />,
    )
    expect(qc1Html).toContain('Xác nhận đã sửa')
    expect(qc1Html).toContain('Mở lại')

    const pmHtml = renderToStaticMarkup(
      <JobIssuesPanel
        projectId={1}
        jobId={10}
        jobStatus="rework"
        cvatJobId={49}
        mode="pm"
        canManageJobs
      />,
    )
    expect(pmHtml).toContain('Đồng bộ issue CVAT')
    expect(pmHtml).toContain('Phán quyết')
  })

  it('renders KpiCard safely when target or percent is null', () => {
    mockUseProject.mockReturnValue({ projectId: 1 })
    mockUseRequest.mockReturnValue({
      data: { kpi_today: { value: 0, target: null, percent: null } },
      error: null,
      isLoading: false,
      retry: vi.fn(),
    })

    const html = renderToStaticMarkup(<KpiCard position="qc1" />)
    expect(html).toContain('KPI hôm nay')
    expect(html).toContain('0%')
    expect(html).toContain('—')
  })

  it('renders people and data status badges accurately', () => {
    const posHtml = renderToStaticMarkup(<PositionBadges roles={['project_manager', 'qc1']} />)
    expect(posHtml).toContain('PM')
    expect(posHtml).toContain('QC1')

    const statusHtml = renderToStaticMarkup(<MemberStatusDot status="onboard" />)
    expect(statusHtml.length).toBeGreaterThan(0)

    const stageHtml = renderToStaticMarkup(<StageBadge stage="validation" />)
    expect(stageHtml).toContain('validation')

    const stateHtml = renderToStaticMarkup(<StateBadge state="completed" />)
    expect(stateHtml).toContain('completed')
  })

  it('registers issue.reauthorize activity labels and computes DH07 delivery summary with reopened items', () => {
    expect(ACTIVITY_ACTION_LABELS['issue.reauthorize']).toBeTruthy()
    expect(ACTION_LABELS['issue.reauthorize']).toBeTruthy()

    const deliveries: Delivery[] = [
      {
        id: 1,
        batch: 10,
        batch_name: 'B01',
        dataset_name: 'DS',
        deadline: '2026-11-30T10:00:00Z',
        delivered_by: null,
        delivered_at: '2026-11-30T09:00:00Z',
        is_on_time: true,
        recipient: 'Client A',
        output_path: 's3://a',
        note: '',
        client_feedback: '',
        job_count: 4,
        is_reopened: false,
        reopened_at: null,
        reopened_by: null,
        reopen_reason: '',
      },
      {
        id: 2,
        batch: 11,
        batch_name: 'B02',
        dataset_name: 'DS',
        deadline: '2026-11-29T10:00:00Z',
        delivered_by: null,
        delivered_at: '2026-11-30T09:00:00Z',
        is_on_time: false,
        recipient: 'Client B',
        output_path: 's3://b',
        note: '',
        client_feedback: '',
        job_count: 2,
        is_reopened: true,
        reopened_at: '2026-11-30T10:00:00Z',
        reopened_by: null,
        reopen_reason: 'Fix frame 1',
      },
    ]
    const candidates: DeliveryCandidate[] = [
      {
        batch: 12,
        batch_name: 'B03',
        dataset_name: 'DS',
        status: 'active',
        dataset_status: 'active',
        deadline: '2026-11-20T00:00:00Z',
        is_overdue: true,
        due_state: 'overdue',
        job_count: 2,
        approved_count: 1,
        locked_jobs: 0,
        open_audits: 0,
        pending_qc2_samples: 0,
        in_progress_audits: 0,
        blocking_issues: 0,
        open_critical_errors: 0,
        cl12_reasons: [],
        ready: false,
      },
    ]
    const summary = computeDeliveryDh07Summary(deliveries, candidates)
    expect(summary.onTimeCount).toBe(1)
    expect(summary.overdueUndeliveredCount).toBe(1)
    expect(summary.dueCount).toBeGreaterThanOrEqual(2)
  })

  it('maps job pipeline stages and buckets cleanly', () => {
    const baseJob = {
      id: 1,
      status: 'pending_qc1',
      annotator: { id: 1, username: 'a', full_name: 'A' },
      qc1_reviewer: null,
      qc2: null,
    } as unknown as Job

    expect(jobStage(baseJob)).toBe('qc1')
    expect(jobBucket(baseJob)).toBe('unassigned')
    expect(jobStage({ ...baseJob, status: 'approved' })).toBe('done')
  })
})
