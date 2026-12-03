import type { ReactNode } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'
import type { JobFpyDetail, JobIssue } from '../jobs/types'
import { JobFpyControl, JobFpyModal } from '../jobs/components/JobFpyControl'
import { IssueListModal, JobIssuesControl } from './components'
import { parseIssueEnvelopeDisplay, resolveIssueDisplay } from './issueEnvelope'

vi.mock('../../shared/ui/primitives', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../shared/ui/primitives')>()
  return {
    ...actual,
    Modal: ({ title, subtitle, children }: { title: string; subtitle?: string; children: ReactNode }) => (
      <div data-modal={title} data-subtitle={subtitle}>
        {children}
      </div>
    ),
  }
})

const sampleIssue = (overrides: Partial<JobIssue> = {}): JobIssue => ({
  id: 101,
  frame: 0,
  message: '[GEO-SIZE][major] Cuboid sai kích thước',
  resolved: false,
  created_at: '2026-12-01T00:00:00Z',
  by: 'QC1',
  ...overrides,
})

describe('JobIssuesControl', () => {
  it('renders empty message when issues are empty or undefined', () => {
    const emptyHtml = renderToStaticMarkup(
      <JobIssuesControl code="J-49" issues={[]} cvatUrl="http://cvat/tasks/47/jobs/49" />,
    )
    const undefinedHtml = renderToStaticMarkup(
      <JobIssuesControl code="J-49" issues={undefined} cvatUrl={null} emptyLabel="Issue QC: không có" />,
    )

    expect(emptyHtml).toContain('Không có issue')
    expect(emptyHtml).not.toContain('<button')
    expect(undefinedHtml).toContain('Issue QC: không có')
  })

  it('renders clickable summary button with total and open counts', () => {
    const issues = [sampleIssue({ id: 1, resolved: false }), sampleIssue({ id: 2, resolved: true })]
    const html = renderToStaticMarkup(
      <JobIssuesControl code="J-49" issues={issues} cvatUrl="http://cvat/tasks/47/jobs/49" />,
    )

    expect(html).toContain('<button')
    expect(html).toContain('2 issue')
    expect(html).toContain('1 chờ nghiệm thu')
  })

  it('omits open count when all issues are resolved', () => {
    const issues = [sampleIssue({ id: 1, resolved: true })]
    const html = renderToStaticMarkup(
      <JobIssuesControl code="J-49" issues={issues} cvatUrl="http://cvat/tasks/47/jobs/49" />,
    )

    expect(html).toContain('1 issue')
    expect(html).not.toContain('chờ nghiệm thu')
  })
})

describe('IssueListModal', () => {
  it('renders issue frame link when cvatUrl is provided and hides it when null', () => {
    const issues = [sampleIssue({ id: 42, frame: 7 })]
    const withUrl = renderToStaticMarkup(
      <IssueListModal
        title="Issue QC · J-49"
        issues={issues}
        cvatUrl="http://cvat/tasks/47/jobs/49"
        onClose={() => {}}
      />,
    )
    const withoutUrl = renderToStaticMarkup(
      <IssueListModal title="Issue QC · J-49" issues={issues} cvatUrl={null} onClose={() => {}} />,
    )

    expect(withUrl).toContain('href="http://cvat/tasks/47/jobs/49?frame=7"')
    expect(withUrl).toContain('Mở frame 7 trên CVAT')
    expect(withoutUrl).not.toContain('Mở frame 7 trên CVAT')
  })

  it('parses structured envelope into clean badge + text and toggles resolve controls only when callback provided', () => {
    const parsed = parseIssueEnvelopeDisplay(
      '[GEO-SIZE][major] Sai kích thước [PARAMS:sub_code=GEO-SIZE] [FRAMES:10-15]',
    )
    expect(parsed).toEqual({
      code: 'GEO-SIZE',
      severity: 'major',
      frameSpan: 'frame 10–15',
      text: 'Sai kích thước',
    })

    const issues = [
      sampleIssue({
        id: 42,
        frame: 10,
        message: '[GEO-SIZE][major] Sai kích thước [PARAMS:sub_code=GEO-SIZE] [FRAMES:10-15]',
        resolved: false,
      }),
      sampleIssue({ id: 43, frame: 11, message: 'Ghi chú thường', resolved: true, resolved_by: 'QC1' }),
    ]

    const readOnlyHtml = renderToStaticMarkup(
      <IssueListModal title="Issue QC · J-49" issues={issues} cvatUrl={null} onClose={() => {}} />,
    )
    expect(readOnlyHtml).toContain('GEO-SIZE')
    expect(readOnlyHtml).toContain('Sai kích thước')
    expect(readOnlyHtml).not.toContain('[PARAMS:')
    expect(readOnlyHtml).not.toContain('<button')
    expect(readOnlyHtml).toContain('QC đã nghiệm thu')
    expect(readOnlyHtml).toContain('Chờ nghiệm thu')
    expect(readOnlyHtml).toContain('Nghiệm thu: QC1')

    const editableHtml = renderToStaticMarkup(
      <IssueListModal
        title="Issue QC · J-49"
        issues={issues}
        cvatUrl={null}
        onToggleResolve={async () => {}}
        onClose={() => {}}
      />,
    )
    expect(editableHtml).toContain('Nghiệm thu đạt')
    expect(editableHtml).toContain('Chưa đạt (cần Anno sửa)')
  })

  it('renders tampered, source_missing, and cvat_resolved warning badges in IssueListModal', () => {
    const tamperedIssue = sampleIssue({
      id: 81,
      frame: 4,
      message: '[TRK-BRK][major] Đứt track',
      resolved: false,
      cvat_resolved: true,
      tampered: true,
      source_missing: false,
    })
    const deletedIssue = sampleIssue({
      id: 82,
      frame: 6,
      message: '[EXI-MISS][major] Thiếu xe',
      resolved: false,
      tampered: true,
      source_missing: true,
    })

    const html = renderToStaticMarkup(
      <IssueListModal
        title="Issue QC · J-49"
        issues={[tamperedIssue, deletedIssue]}
        cvatUrl={null}
        onClose={() => {}}
      />,
    )
    expect(html).toContain('Bị chỉnh sửa trên CVAT')
    expect(html).toContain('Đã bị xóa trên CVAT')
    expect(html).toContain('Đã đánh dấu trên CVAT')
  })

  it('prefers backend-parsed 3D metadata, category, severity, and Edge verdict in IssueListModal', () => {
    const issue3d = sampleIssue({
      id: 77,
      frame: 2,
      message: '[BND-DRIFT][major][PARAMS:verdict=edge] Lệch biên nhẹ [FRAMES:2-5]',
      defect_code: 'BND-DRIFT',
      primary_category: 'E3',
      severity: 'major',
      frame_start: 2,
      frame_end: 5,
      track_id: 14,
      shape_id: null,
    })
    const issueShape = sampleIssue({
      id: 78,
      frame: 9,
      message: '[CLS-UNK][major] Cụm điểm mờ',
      defect_code: 'CLS-UNK',
      primary_category: 'E2',
      severity: 'critical',
      track_id: null,
      shape_id: 88,
    })

    expect(resolveIssueDisplay(issue3d)).toEqual({
      code: 'BND-DRIFT',
      primaryCategory: 'E3',
      severity: 'major',
      isEdge: true,
      frameSpan: 'frame 2–5',
      targetLabel: 'Track #14',
      text: 'Lệch biên nhẹ',
    })

    const html = renderToStaticMarkup(
      <IssueListModal title="Issue QC · J-49" issues={[issue3d, issueShape]} cvatUrl={null} onClose={() => {}} />,
    )
    expect(html).toContain('E3')
    expect(html).toContain('BND-DRIFT')
    expect(html).toContain('Nặng')
    expect(html).toContain('Edge')
    expect(html).toContain('Track #14')
    expect(html).toContain('frame 2–5')
    expect(html).toContain('E2')
    expect(html).toContain('CLS-UNK')
    expect(html).toContain('Nghiêm trọng')
    expect(html).toContain('Shape #88')
  })
})

describe('JobFpyControl and JobFpyModal', () => {
  it('renders unmeasured and legacy states without dangling percent signs', () => {
    const emptyHtml = renderToStaticMarkup(<JobFpyControl code="J-49" fpy={undefined} />)
    expect(emptyHtml).toContain('Chưa đo')
    expect(emptyHtml).not.toContain('%')

    const legacyFpy: JobFpyDetail = {
      measured: false,
      first_qc1_result: 'pass',
      first_qc1_decided_at: '2026-12-01T00:00:00Z',
      fpy: null,
      edge_deviance: null,
      fail_rate: null,
      pass_plus_edge: null,
      total_tracks: 0,
      missing_tracks: 0,
      denominator: 0,
      passed_tracks: 0,
      edge_tracks: 0,
      fail_tracks: 0,
      unmapped_issues: 0,
      unlinked_owner_issues: 0,
      tracks: [],
    }
    const legacyHtml = renderToStaticMarkup(<JobFpyControl code="J-49" fpy={legacyFpy} />)
    expect(legacyHtml).toContain('Đạt QC1 lần đầu')
    expect(legacyHtml).toContain('Chưa có snapshot vòng 0')
    expect(legacyHtml).not.toContain('—%')
  })

  it('renders summary pill and Level-1 per-track/shape table in JobFpyModal', () => {
    const measured: JobFpyDetail = {
      measured: true,
      first_qc1_result: 'reject',
      first_qc1_decided_at: '2026-12-01T00:00:00Z',
      fpy: 40,
      edge_deviance: 20,
      fail_rate: 40,
      pass_plus_edge: 60,
      total_tracks: 4,
      missing_tracks: 1,
      denominator: 5,
      passed_tracks: 2,
      edge_tracks: 1,
      fail_tracks: 1,
      clarification_issues: 1,
      unmapped_issues: 1,
      unlinked_owner_issues: 1,
      tracks: [
        {
          kind: 'track',
          track_id: 1,
          shape_id: null,
          object_id: 1,
          status: 'fail',
          active_frames: 30,
          pass_frames: 19,
          edge_frames: 5,
          fail_frames: 6,
          fpy: 63.3,
          edge_deviance: 16.7,
          fail_rate: 20,
          pass_plus_edge: 80,
        },
        {
          kind: 'shape',
          track_id: null,
          shape_id: 12,
          object_id: 12,
          status: 'pass',
          active_frames: 1,
          pass_frames: 1,
          edge_frames: 0,
          fail_frames: 0,
          fpy: 100,
          edge_deviance: 0,
          fail_rate: 0,
          pass_plus_edge: 100,
        },
      ],
    }

    const controlHtml = renderToStaticMarkup(<JobFpyControl code="J-49" fpy={measured} />)
    expect(controlHtml).toContain('FPY 40%')
    expect(controlHtml).toContain('+20% Edge')
    expect(controlHtml).toContain('(2/5 track)')

    const modalHtml = renderToStaticMarkup(<JobFpyModal code="J-49" fpy={measured} onClose={() => {}} />)
    expect(modalHtml).toContain('FPY vòng 0 · J-49')
    expect(modalHtml).toContain('+ 1 thiếu (EXI-MISS)')
    expect(modalHtml).toContain('Track #1')
    expect(modalHtml).toContain('Shape #12')
    expect(modalHtml).toContain('63,3%')
    expect(modalHtml).toContain('+16,7%')
    expect(modalHtml).toContain('Issue chưa neo vào track/shape')
    expect(modalHtml).toContain('Issue chưa liên kết tài khoản CVAT')
    expect(modalHtml).toContain('Câu hỏi làm rõ (CLS-UNK, không trừ FPY)')
  })
})
