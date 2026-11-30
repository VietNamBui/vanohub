import { renderToStaticMarkup } from 'react-dom/server'
import { MemoryRouter } from 'react-router'
import { describe, expect, it, vi } from 'vitest'
import { KpiBarChart } from '../shared/ui/charts'
import type { KpiLine } from './anno/api'
import { StageBadge, StateBadge } from './data/components'
import { jobBucket, jobStage } from './data/pipeline'
import { ACTION_LABELS } from './jobs/constants'
import type { Job } from './jobs/types'
import { MemberStatusDot, PositionBadges } from './people/components'
import type { OrgMember } from './people/types'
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

import MembersPage from './people/pages/MembersPage'
import TeamBoardPage from './people/pages/TeamBoardPage'
import DeliveryPage from './projects/pages/DeliveryPage'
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

  it('renders KpiBarChart cleanly when kpi is null or zero and shows dashed target line when positive', () => {
    const rows = [
      { date: '2026-11-29', value: 12 },
      { date: '2026-11-30', value: 24 },
    ]
    const nullKpiHtml = renderToStaticMarkup(<KpiBarChart rows={rows} kpi={null} unit="object" />)
    expect(nullKpiHtml).not.toContain('stroke-dasharray="5 4"')
    expect(nullKpiHtml).not.toContain('KPI ')
    expect(nullKpiHtml).not.toContain('NaN')

    const zeroKpiHtml = renderToStaticMarkup(<KpiBarChart rows={rows} kpi={0} unit="object" />)
    expect(zeroKpiHtml).not.toContain('stroke-dasharray="5 4"')
    expect(zeroKpiHtml).not.toContain('NaN')

    const activeKpiHtml = renderToStaticMarkup(<KpiBarChart rows={rows} kpi={400} unit="object" />)
    expect(activeKpiHtml).toContain('stroke-dasharray="5 4"')
    expect(activeKpiHtml).toContain('KPI 400')
  })

  it('renders nullable KpiLine across MembersPage and TeamBoardPage without null% or NaN', () => {
    const nullableLine: KpiLine = { value: 15, target: null, unit: 'object', percent: null }
    expect(nullableLine.target).toBeNull()
    expect(nullableLine.percent).toBeNull()

    const members: OrgMember[] = [
      {
        user: { id: 1, username: 'ann1', full_name: 'Nguyen Van A' },
        email: 'ann1@example.com',
        roles: ['annotator'],
        direct_roles: ['annotator'],
        team: { id: 10, name: 'Team Alpha' },
        status: 'onboard',
        last_seen_at: '2026-11-30T00:00:00Z',
        held: { anno: 2, qc1: 0, qc2: 0, total: 2 },
        active_jobs: 2,
        today: { anno: 15, qc1: 0, qc2: 0 },
        kpi: { key: 'anno', value: 15, target: null, unit: 'object', percent: null },
        cvat_linked: true,
        cvat_username: 'ann1_cvat',
        has_initial_password: false,
      },
      {
        user: { id: 2, username: 'qc1', full_name: 'Tran Thi B' },
        email: 'qc1@example.com',
        roles: ['qc1'],
        direct_roles: ['qc1'],
        team: { id: 10, name: 'Team Alpha' },
        status: 'onboard',
        last_seen_at: '2026-11-30T00:00:00Z',
        held: { anno: 0, qc1: 1, qc2: 0, total: 1 },
        active_jobs: 1,
        today: { anno: 0, qc1: 6, qc2: 0 },
        kpi: { key: 'qc1', value: 6, target: 8, unit: 'job', percent: 75 },
        cvat_linked: true,
        cvat_username: 'qc1_cvat',
        has_initial_password: false,
      },
    ]

    mockUseProject.mockReturnValue({ projectId: 1, can: () => false })
    mockUseRequest.mockImplementation((key: string) => {
      if (key.startsWith('teams:')) {
        return { data: [{ id: 10, name: 'Team Alpha' }], error: null, isLoading: false, retry: vi.fn() }
      }
      return { data: members, error: null, isLoading: false, retry: vi.fn() }
    })

    const membersHtml = renderToStaticMarkup(
      <MemoryRouter>
        <MembersPage />
      </MemoryRouter>,
    )
    expect(membersHtml).toContain('Chưa đặt chỉ tiêu')
    expect(membersHtml).toContain('6/8 job')
    expect(membersHtml).not.toContain('null%')
    expect(membersHtml).not.toContain('NaN')

    const teamHtml = renderToStaticMarkup(
      <MemoryRouter>
        <TeamBoardPage />
      </MemoryRouter>,
    )
    expect(teamHtml).toContain('Chưa đặt chỉ tiêu')
    expect(teamHtml).toContain('6/8 job · 75%')
    expect(teamHtml).not.toContain('null%')
    expect(teamHtml).not.toContain('NaN')
  })

  it('formats DeliveryPage cl12_reasons objects and strings cleanly without [object Object]', () => {
    const candidate: DeliveryCandidate = {
      batch: 99,
      batch_name: 'Batch CL12',
      dataset_name: 'Dataset A',
      status: 'active',
      dataset_status: 'active',
      deadline: '2026-12-01T00:00:00Z',
      is_overdue: false,
      due_state: 'normal',
      job_count: 3,
      approved_count: 3,
      locked_jobs: 0,
      pending_qc2_samples: 0,
      in_progress_audits: 0,
      open_audits: 0,
      blocking_issues: 0,
      cl12_status: 'pending',
      cl12_reasons: [
        { code: 'incomplete_sample_coverage', message: 'Mới đo được 2/3 mẫu QC2 CVAT' },
        { code: 'quality_cl_below_threshold', message: 'Quality CL 82% < ngưỡng 95%' },
        'Legacy plain-text reason',
      ],
      cl12_measured_samples: 2,
      cl12_total_samples: 3,
      cl12_coverage_pct: 66.7,
      cl12_requires_override: true,
      open_critical_errors: 0,
      ready: true,
    }

    mockUseProject.mockReturnValue({ projectId: 1 })
    mockUseRequest.mockImplementation((key: string) => {
      if (key.startsWith('delivery-candidates:')) {
        return { data: [candidate], error: null, isLoading: false, retry: vi.fn() }
      }
      return { data: [], error: null, isLoading: false, retry: vi.fn() }
    })

    const html = renderToStaticMarkup(<DeliveryPage />)
    expect(html).toContain('Mới đo được 2/3 mẫu QC2 CVAT')
    expect(html).toContain('Quality CL 82% &lt; ngưỡng 95%')
    expect(html).toContain('Legacy plain-text reason')
    expect(html).toContain('Độ phủ đo mẫu QC2: 2/3 (66.7%)')
    expect(html).toContain('Cần lý do ghi đè CL12 khi bàn giao')
    expect(html).not.toContain('[object Object]')

    const plainCandidate: DeliveryCandidate = {
      ...candidate,
      batch: 100,
      cl12_status: 'pass',
      cl12_reasons: [],
      cl12_total_samples: 0,
      cl12_measured_samples: 0,
      cl12_coverage_pct: null,
      cl12_requires_override: false,
    }
    mockUseRequest.mockImplementation((key: string) => {
      if (key.startsWith('delivery-candidates:')) {
        return { data: [plainCandidate], error: null, isLoading: false, retry: vi.fn() }
      }
      return { data: [], error: null, isLoading: false, retry: vi.fn() }
    })
    const plainHtml = renderToStaticMarkup(<DeliveryPage />)
    expect(plainHtml).not.toContain('Độ phủ đo mẫu QC2:')
    expect(plainHtml).not.toContain('Cần lý do ghi đè CL12 khi bàn giao')
  })
})
