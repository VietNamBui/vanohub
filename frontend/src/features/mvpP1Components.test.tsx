import type { ReactNode } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { MemoryRouter } from 'react-router'
import { describe, expect, it, vi } from 'vitest'
import { KpiBarChart } from '../shared/ui/charts'
import type { AnnoDashboard, KpiLine } from './anno/api'
import type { QualityOverview } from './dashboard/api'
import { StageBadge, StateBadge } from './data/components'
import { jobBucket, jobStage } from './data/pipeline'
import { ACTION_LABELS } from './jobs/constants'
import type { Job } from './jobs/types'
import { MemberStatusDot, PositionBadges } from './people/components'
import type { OrgMember } from './people/types'
import { ACTIVITY_ACTION_LABELS, computeDeliveryDh07Summary } from './projects/projectHelpers'
import type { Delivery, DeliveryCandidate, Metric, ProjectOverview } from './projects/types'
import type { Qc2Audit, Qc2Sample } from './qc2/api'
import type { ErrorCategory, JobIssue } from './quality/types'

const mockUseRequest = vi.fn()
const mockUseProject = vi.fn()

vi.mock('../shared/hooks/useRequest', () => ({
  useRequest: (...args: unknown[]) => mockUseRequest(...args),
}))
vi.mock('./projects/projectContext', () => ({
  useProject: () => mockUseProject(),
}))
vi.mock('react-aria-components', async (importOriginal) => {
  const actual = await importOriginal<typeof import('react-aria-components')>()
  return {
    ...actual,
    ModalOverlay: ({ isOpen = true, children }: { isOpen?: boolean; children?: ReactNode }) =>
      isOpen ? <div>{children}</div> : null,
    Modal: ({ children }: { children?: ReactNode }) => <div>{children}</div>,
    Dialog: ({ children }: { children?: ReactNode }) => <div role="dialog">{children}</div>,
  }
})

import AnnoDashboardPage from './anno/AnnoDashboardPage'
import MembersPage from './people/pages/MembersPage'
import TeamBoardPage from './people/pages/TeamBoardPage'
import DeliveryPage from './projects/pages/DeliveryPage'
import Qc2ReturnDialog from './qc2/Qc2ReturnDialog'
import JobIssuesPanel from './quality/components/JobIssuesPanel'
import { QualityOverviewPage } from './quality/ops/QualityPages'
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

  it('renders Qc2ReturnDialog structured inputs and Issue badge when initialIssues are passed', () => {
    const categories: ErrorCategory[] = [
      {
        id: 1,
        code: 'EXI-MISS',
        primary_category: 'E1',
        name: 'Thiếu đối tượng',
        description: '',
        severity: 'critical',
        applies_to: 'qc2',
        is_active: true,
      },
      {
        id: 2,
        code: 'LBL-01',
        primary_category: 'E2',
        name: 'Sai nhãn',
        description: '',
        severity: 'major',
        applies_to: 'both',
        is_active: true,
      },
    ]
    const audit: Qc2Audit = {
      id: 5,
      batch: 20,
      batch_name: 'Task Lidar 01',
      dataset_name: 'Dataset A',
      status: 'in_progress',
      sampling_rate: 20,
      scope: 'task',
      auditor: { id: 4, username: 'qc2', full_name: 'QC Two' },
      target: 'Task Lidar 01',
      conclusion: { judged: 0, rejected: 0, pending: 1, error_rate: null, verdict: null },
      created_at: '2026-11-30T00:00:00Z',
      completed_at: null,
      sample_count: 1,
      passed: 0,
      rejected: 0,
      pending: 1,
      deadline: null,
    }
    const sample: Qc2Sample = {
      id: 50,
      audit: 5,
      audit_status: 'in_progress',
      job: {
        id: 10,
        code: 'JOB-10',
        name: 'Job #10',
        status: 'pending_qc2',
        dataset_name: 'Dataset A',
        batch_name: 'Task Lidar 01',
        annotator: { id: 3, username: 'anno1', full_name: 'Nguyen Anno' },
        qc1_reviewer: { id: 2, username: 'qc1', full_name: 'Tran QC1' },
        deadline: null,
        is_overdue: false,
        due_state: 'none',
        hours_remaining: null,
        rework_round: 0,
        max_rework_rounds: 3,
        object_count: 120,
        frame_count: 50,
        cvat_start_frame: 0,
        cvat_job_id: 49,
        cvat_url: null,
        cvat_stage: 'acceptance',
        cvat_state: 'in progress',
        assigned_at: null,
      },
      job_name: 'Job #10',
      batch_name: 'Task Lidar 01',
      dataset_name: 'Dataset A',
      cvat_url: null,
      frames: [10, 20, 30],
      frame_marks: {},
      rework_round: 0,
      checked_object_count: 40,
      auditor: { id: 4, username: 'qc2', full_name: 'QC Two' },
      result: 'pending',
      created_at: '2026-11-30T00:00:00Z',
      reviewed_by: null,
      reviewed_at: null,
      comment: '',
      errors: [],
    }
    const initialIssues = [
      makeIssue({
        id: 77,
        cvat_issue_id: 2048,
        defect_code: 'LBL-01',
        primary_category: 'E2',
        frame_number: 20,
        track_id: 42,
        author_stage: 'qc2',
        message: 'Sai nhãn xe tải',
      }),
    ]

    mockUseProject.mockReturnValue({ projectId: 1 })
    mockUseRequest.mockReturnValue({
      data: categories,
      error: null,
      isLoading: false,
      retry: vi.fn(),
    })

    const withIssuesHtml = renderToStaticMarkup(
      <Qc2ReturnDialog
        audit={audit}
        sample={sample}
        initialIssues={initialIssues}
        onClose={vi.fn()}
        onDone={vi.fn()}
      />,
    )
    expect(withIssuesHtml).toContain('Trả về JOB-10')
    expect(withIssuesHtml).toContain('Frame #10')
    expect(withIssuesHtml).toContain('Frame #20')
    expect(withIssuesHtml).toContain('Cận biên (Edge)')
    expect(withIssuesHtml).toContain('Thiếu đối tượng')
    expect(withIssuesHtml).toContain('Issue #2048')
    expect(withIssuesHtml).toContain('value="42"')

    const withoutIssuesHtml = renderToStaticMarkup(
      <Qc2ReturnDialog audit={audit} sample={sample} onClose={vi.fn()} onDone={vi.fn()} />,
    )
    expect(withoutIssuesHtml).toContain('Frame #10')
    expect(withoutIssuesHtml).toContain('Cận biên (Edge)')
    expect(withoutIssuesHtml).toContain('Thiếu đối tượng')
    expect(withoutIssuesHtml).not.toContain('Issue #')

    // Deleting an issue-linked row updates parent initialIssues; Qc2ReturnForm must stay keyed solely
    // on sample.id so in-progress form edits and manually added rows are not discarded via remount.
    const formWithIssue = Qc2ReturnDialog({
      audit,
      sample,
      initialIssues,
      onClose: vi.fn(),
      onDone: vi.fn(),
    })
    const formAfterRemovingIssue = Qc2ReturnDialog({
      audit,
      sample,
      initialIssues: [],
      onClose: vi.fn(),
      onDone: vi.fn(),
    })
    expect(formWithIssue.key).toBe(String(sample.id))
    expect(formAfterRemovingIssue.key).toBe(String(sample.id))
  })

  it('renders QualityOverviewPage P1 strip with Quality CL (CL11), Lỗi cuboid (CL02), Edge, and CL12', () => {
    const okMetric = (value: number | null, formula = ''): Metric => ({ value, status: 'ok', formula })
    const qualityOverview: QualityOverview = {
      days: 7,
      summary: {
        qc1_return_rate: 8.5,
        audit_pass_rate: 94.2,
        qc1_miss_rate: 1.8,
        fpy: 88.4,
        counts: { qc1_passed: 20, qc1_returned: 2, qc2_judged: 18, qc2_rejected: 1 },
      },
      daily: [{ date: '2026-11-30', qc1: 91.5, qc2: 94.2 }],
      severity: { critical: 1, major: 3, minor: 2 },
      targets: { fpy: 85, qc1_return_max: 15, qc2_pass_min: 90, qc1_miss_max: 5 },
    }
    const projectOverview: ProjectOverview = {
      counts: {
        datasets: 1,
        batches: 2,
        ready_batches: 1,
        delivered_batches: 0,
        overdue_batches: 0,
        jobs: 20,
        remaining_jobs: 5,
        escalated: 0,
        overdue: 0,
      },
      by_status: {},
      by_stage: { annotation: 2, qc1: 3, qc2: 5, done: 10 },
      stage_progress: { annotation_passed: 18, qc1_passed: 15, qc2_approved: 10 },
      pending_decisions: {
        batches_ready_for_qc2_confirm: 0,
        batches_ready_for_qc2: 0,
        pending_qc2_samples: 0,
        pending_requests: 0,
        escalated_jobs: 0,
        escalated: 0,
        total: 0,
      },
      errors_by_category: [],
      errors_by_severity: { minor: 2, major: 3, critical: 1 },
      metrics: {
        total_objects: okMetric(1000),
        total_frames: okMetric(500),
        progress: okMetric(50),
        remaining_jobs: okMetric(5),
        delivery_readiness: okMetric(50),
        delivered_rate: okMetric(0),
        delivery_on_time_rate: okMetric(100),
        rework_rate: okMetric(10),
        avg_rework_rounds: okMetric(1.2),
        avg_rework_hours: okMetric(3.5),
        first_pass_yield: okMetric(88.4),
        full_flow_fpy: okMetric(84.5),
        qc2_pass_rate: okMetric(94.2),
        quality_cl: { ...okMetric(96.4, 'CL11'), measured_samples: 10, total_decided_samples: 10 },
        edge_rate: { ...okMetric(1.5, 'Edge'), measured_samples: 10, total_decided_samples: 10 },
        defect_error_rate: { ...okMetric(2.1, 'CL02'), measured_samples: 10, total_decided_samples: 10 },
        defect_rate_by_severity: okMetric(2.1),
        dispute_overturn_rate: okMetric(0),
        estimated_completion: okMetric(null),
        submitted_in_period: okMetric(20),
        active_members: okMetric(4),
      },
      thresholds: { quality_cl: '95', defect_error_rate: '5' },
      quality_gate: {
        status: 'pass',
        reasons: [],
        open_critical_errors: 0,
        quality_cl: 96.4,
        defect_error_rate: 2.1,
        measured_samples: 10,
        total_decided_samples: 10,
        coverage_pct: 100,
      },
      alerts: [],
    }

    mockUseProject.mockReturnValue({ projectId: 1, can: () => true })
    mockUseRequest.mockImplementation((key: string) => {
      if (key.startsWith('q-overview:')) {
        return { data: qualityOverview, error: null, isLoading: false, retry: vi.fn() }
      }
      if (key.startsWith('q-p1-strip:')) {
        return { data: projectOverview, error: null, isLoading: false, retry: vi.fn() }
      }
      return { data: [], error: null, isLoading: false, retry: vi.fn() }
    })

    const html = renderToStaticMarkup(
      <MemoryRouter>
        <QualityOverviewPage />
      </MemoryRouter>,
    )
    expect(html).toContain('Cổng chất lượng CL12:')
    expect(html).toContain('Đạt')
    expect(html).toContain('Quality CL (CL11):')
    expect(html).toContain('96,4%')
    expect(html).toContain('Lỗi cuboid (CL02):')
    expect(html).toContain('2,1%')
    expect(html).toContain('Tỉ lệ Edge:')
    expect(html).toContain('1,5%')
    expect(html).not.toContain('NaN')

    const nullOverview: ProjectOverview = {
      ...projectOverview,
      metrics: {
        ...projectOverview.metrics,
        quality_cl: okMetric(null, 'CL11'),
        edge_rate: okMetric(null, 'Edge'),
        defect_error_rate: okMetric(null, 'CL02'),
        full_flow_fpy: okMetric(null, 'CL13'),
        avg_rework_rounds: okMetric(null, 'RW01'),
        avg_rework_hours: okMetric(null, 'TD09'),
      },
      quality_gate: {
        status: 'pending',
        reasons: [],
        open_critical_errors: 0,
        quality_cl: null,
        defect_error_rate: null,
        measured_samples: 0,
        total_decided_samples: 0,
        coverage_pct: null,
      },
    }
    mockUseRequest.mockImplementation((key: string) => {
      if (key.startsWith('q-overview:')) {
        return { data: qualityOverview, error: null, isLoading: false, retry: vi.fn() }
      }
      if (key.startsWith('q-p1-strip:')) {
        return { data: nullOverview, error: null, isLoading: false, retry: vi.fn() }
      }
      return { data: [], error: null, isLoading: false, retry: vi.fn() }
    })
    const nullHtml = renderToStaticMarkup(
      <MemoryRouter>
        <QualityOverviewPage />
      </MemoryRouter>,
    )
    expect(nullHtml).toContain('Quality CL (CL11):')
    expect(nullHtml).not.toContain('—%')
    expect(nullHtml).not.toContain('— vòng · —h')
  })

  it('renders AnnoDashboardPage FPY card with first_pass / total and empty QC1 copy when total === 0', () => {
    const makeDash = (fpy: AnnoDashboard['fpy']): AnnoDashboard => ({
      unit: 'cuboid',
      kpi_today: { value: 120, target: 200, unit: 'cuboid', percent: 60 },
      daily: [{ date: '2026-11-30', value: 120 }],
      target: 200,
      errors: { days: 7, total: 0, open: 0, resolved: 0, recent: [] },
      fpy,
      on_time: {
        weeks: [{ week: 'W48', on_time: 2, late: 0 }],
        on_time: 2,
        total: 2,
        value: 100,
        best_week: 'W48',
      },
      held: { total: 0, fix: 0, doing: 0, jobs: [] },
    })

    mockUseProject.mockReturnValue({ projectId: 1, project: { data_type: '3D LiDAR' } })

    const populatedDash = makeDash({
      weeks: [{ week: 'W48', value: 60, passed: 3, total: 5, first_pass: 3 }],
      value: 60,
      passed: 3,
      total: 5,
      first_pass: 3,
      week: 'W48',
      delta: 5,
    })
    mockUseRequest.mockImplementation((key: string) => {
      if (key.startsWith('anno-dash:')) {
        return { data: populatedDash, error: null, isLoading: false, retry: vi.fn() }
      }
      return {
        data: { results: [], counts: { all: 0, doing: 0, submitted: 0, fix: 0 } },
        error: null,
        isLoading: false,
        retry: vi.fn(),
      }
    })

    const populatedHtml = renderToStaticMarkup(
      <MemoryRouter>
        <AnnoDashboardPage />
      </MemoryRouter>,
    )
    expect(populatedHtml).toContain('FPY cá nhân')
    expect(populatedHtml).toContain('60%')
    expect(populatedHtml).toContain('3 / 5 Job đạt lần đầu · tuần 48')
    expect(populatedHtml).not.toContain('chưa có job kiểm QC1')

    const emptyDash = makeDash({
      weeks: [{ week: 'W48', value: null, passed: 0, total: 0, first_pass: 0 }],
      value: null,
      passed: 0,
      total: 0,
      first_pass: 0,
      week: 'W48',
      delta: null,
    })
    mockUseRequest.mockImplementation((key: string) => {
      if (key.startsWith('anno-dash:')) {
        return { data: emptyDash, error: null, isLoading: false, retry: vi.fn() }
      }
      return {
        data: { results: [], counts: { all: 0, doing: 0, submitted: 0, fix: 0 } },
        error: null,
        isLoading: false,
        retry: vi.fn(),
      }
    })

    const emptyHtml = renderToStaticMarkup(
      <MemoryRouter>
        <AnnoDashboardPage />
      </MemoryRouter>,
    )
    expect(emptyHtml).toContain('FPY cá nhân')
    expect(emptyHtml).toContain('Tuần 48 chưa có job kiểm QC1')
    expect(emptyHtml).not.toContain('Job đạt lần đầu')
  })
})
