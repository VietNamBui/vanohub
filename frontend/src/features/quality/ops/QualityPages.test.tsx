import { renderToStaticMarkup } from 'react-dom/server'
import { MemoryRouter } from 'react-router'
import { describe, expect, it, vi } from 'vitest'
import AnnoDashboardPage from '../../anno/AnnoDashboardPage'
import type { AnnoDashboard } from '../../anno/api'
import type { QualityOverview } from '../../dashboard/api'
import { QualityOverviewPage } from './QualityPages'

const mockUseRequest = vi.fn()

vi.mock('../../../shared/hooks/useRequest', () => ({
  useRequest: (...args: unknown[]) => mockUseRequest(...args),
}))

vi.mock('../../projects/projectContext', () => ({
  useProject: () => ({ projectId: 1 }),
}))

vi.mock('./FilterBar', () => ({
  default: () => <div data-testid="filter-bar" />,
}))

vi.mock('../../anno/useObjectUnit', () => ({
  useObjectUnit: () => 'Cuboid',
}))

describe('QualityOverviewPage FPY rendering', () => {
  it('does not render dangling percent signs when track FPY or rates are null', () => {
    const overview: QualityOverview = {
      days: 7,
      summary: {
        qc1_return_rate: null,
        audit_pass_rate: null,
        qc1_miss_rate: null,
        fpy: 100,
        job_fpy: {
          value: 100,
          edge_deviance: 0,
          fail_rate: 0,
          pass_plus_edge: 100,
          passed: 1,
          edge_only: 0,
          failed: 0,
          total: 1,
        },
        track_fpy: {
          value: null,
          edge_deviance: null,
          fail_rate: null,
          pass_plus_edge: null,
          passed_tracks: 0,
          edge_tracks: 0,
          fail_tracks: 0,
          missing_tracks: 0,
          total_tracks: 0,
          denominator: 0,
          unmapped_issues: 0,
          unlinked_owner_issues: 0,
          measured_jobs: 0,
          total_decided_jobs: 1,
        },
        counts: { qc1_passed: 0, qc1_returned: 0, qc2_judged: 0, qc2_rejected: 0 },
      },
      fpy_by_batch: [
        {
          id: 7,
          name: 'BDD100K-MVP-100-seed42',
          dataset_id: 4,
          dataset_name: 'bdd100k-build-phase',
          job_fpy: {
            value: 100,
            edge_deviance: 0,
            fail_rate: 0,
            pass_plus_edge: 100,
            passed: 1,
            edge_only: 0,
            failed: 0,
            total: 1,
          },
          track_fpy: {
            value: null,
            edge_deviance: null,
            fail_rate: null,
            pass_plus_edge: null,
            passed_tracks: 0,
            edge_tracks: 0,
            fail_tracks: 0,
            missing_tracks: 0,
            total_tracks: 0,
            denominator: 0,
            unmapped_issues: 0,
            unlinked_owner_issues: 0,
            measured_jobs: 0,
            total_decided_jobs: 1,
          },
        },
      ],
      fpy_by_dataset: [],
      daily: [],
      severity: { critical: 0, major: 0, minor: 0 },
      targets: { fpy: 90, qc1_return_max: 10, qc2_pass_min: 95, qc1_miss_max: 5 },
    }

    mockUseRequest.mockReturnValue({ data: overview, error: null, isLoading: false, retry: vi.fn() })
    const html = renderToStaticMarkup(
      <MemoryRouter>
        <QualityOverviewPage />
      </MemoryRouter>,
    )

    expect(html).toContain('FPY theo Job (CL01)')
    expect(html).toContain('100%')
    expect(html).toContain('Chưa có snapshot vòng 0')
    expect(html).toContain('Chưa đo')
    expect(html).not.toContain('—%')
    expect(html).not.toContain('+—%')
    expect(html).not.toMatch(/—\s*<span[^>]*>%<\/span>/)
  })

  it('renders job FPY, track FPY, edge deviance, missing tracks, and unmapped issues', () => {
    const overview: QualityOverview = {
      days: 7,
      summary: {
        qc1_return_rate: 33.3,
        audit_pass_rate: 95,
        qc1_miss_rate: 5,
        fpy: 66.7,
        job_fpy: {
          value: 66.7,
          edge_deviance: 16.7,
          fail_rate: 16.6,
          pass_plus_edge: 83.4,
          passed: 4,
          edge_only: 1,
          failed: 1,
          total: 6,
        },
        track_fpy: {
          value: 75,
          edge_deviance: 12.5,
          fail_rate: 12.5,
          pass_plus_edge: 87.5,
          passed_tracks: 6,
          edge_tracks: 1,
          fail_tracks: 0,
          missing_tracks: 1,
          total_tracks: 7,
          denominator: 8,
          unmapped_issues: 2,
          unlinked_owner_issues: 0,
          measured_jobs: 4,
          total_decided_jobs: 6,
        },
        counts: { qc1_passed: 4, qc1_returned: 2, qc2_judged: 20, qc2_rejected: 1 },
      },
      fpy_by_batch: [
        {
          id: 10,
          name: 'Task Lidar A',
          dataset_id: 2,
          dataset_name: 'Dataset 3D',
          job_fpy: {
            value: 66.7,
            edge_deviance: 16.7,
            fail_rate: 16.6,
            pass_plus_edge: 83.4,
            passed: 4,
            edge_only: 1,
            failed: 1,
            total: 6,
          },
          track_fpy: {
            value: 75,
            edge_deviance: 12.5,
            fail_rate: 12.5,
            pass_plus_edge: 87.5,
            passed_tracks: 6,
            edge_tracks: 1,
            fail_tracks: 0,
            missing_tracks: 1,
            total_tracks: 7,
            denominator: 8,
            unmapped_issues: 2,
            unlinked_owner_issues: 0,
            measured_jobs: 4,
            total_decided_jobs: 6,
          },
        },
      ],
      fpy_by_dataset: [],
      daily: [],
      severity: { critical: 1, major: 2, minor: 3 },
      targets: { fpy: 90, qc1_return_max: 10, qc2_pass_min: 95, qc1_miss_max: 5 },
    }

    mockUseRequest.mockReturnValue({ data: overview, error: null, isLoading: false, retry: vi.fn() })
    const html = renderToStaticMarkup(
      <MemoryRouter>
        <QualityOverviewPage />
      </MemoryRouter>,
    )

    expect(html).toContain('66,7')
    expect(html).toContain('+16,7% Edge')
    expect(html).toContain('+12,5% Edge')
    expect(html).toContain('6/8 track (4 job)')
    expect(html).toContain('Issue chưa neo track')
    expect(html).toContain('(1 thiếu)')
  })
})

describe('AnnoDashboardPage FPY rendering', () => {
  it('renders personal FPY, edge deviance, and cuboid track FPY cleanly', () => {
    const dash: AnnoDashboard = {
      unit: 'cuboid',
      kpi_today: { value: 20, target: 100, unit: 'cuboid', percent: 20 },
      daily: [],
      target: 100,
      errors: { days: 7, total: 0, open: 0, resolved: 0, recent: [] },
      fpy: {
        weeks: [
          { week: 'W48', value: 80, passed: 5, first_pass: 4 },
          { week: 'W49', value: 75, passed: 4, first_pass: 3, edge_only: 1, edge_deviance: 25 },
        ],
        value: 75,
        edge_deviance: 25,
        passed: 4,
        first_pass: 3,
        edge_only: 1,
        track_fpy: { value: 85.5, edge_deviance: 5.5, passed_tracks: 17, denominator: 20, measured_jobs: 4 },
        week: 'W49',
        delta: -5,
      },
      on_time: { weeks: [], on_time: 0, total: 0, value: null, best_week: null },
      speed: null,
      held: { total: 0, fix: 0, doing: 0, jobs: [] },
    }

    mockUseRequest
      .mockReturnValueOnce({ data: dash, error: null, isLoading: false, retry: vi.fn() })
      .mockReturnValueOnce({ data: { results: [], counts: { all: 0, doing: 0, submitted: 0, fix: 0, autoqc: 0 } } })

    const html = renderToStaticMarkup(
      <MemoryRouter>
        <AnnoDashboardPage />
      </MemoryRouter>,
    )

    expect(html).toContain('FPY cá nhân')
    expect(html).toContain('75%')
    expect(html).toContain('3 / 4 Job đạt lần đầu (+25% Edge) · Cuboid: 85,5% (17/20) · tuần 49')
  })
})
