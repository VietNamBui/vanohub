import type { ReactNode } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'
import type { JobIssue } from '../jobs/types'
import { IssueListModal, JobIssuesControl } from './components'
import { parseIssueEnvelopeDisplay } from './issueEnvelope'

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
    expect(html).toContain('1 chưa sửa')
  })

  it('omits open count when all issues are resolved', () => {
    const issues = [sampleIssue({ id: 1, resolved: true })]
    const html = renderToStaticMarkup(
      <JobIssuesControl code="J-49" issues={issues} cvatUrl="http://cvat/tasks/47/jobs/49" />,
    )

    expect(html).toContain('1 issue')
    expect(html).not.toContain('chưa sửa')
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
    expect(readOnlyHtml).not.toContain('Đánh dấu đã sửa')
    expect(readOnlyHtml).toContain('Xác nhận: QC1')

    const editableHtml = renderToStaticMarkup(
      <IssueListModal
        title="Issue QC · J-49"
        issues={issues}
        cvatUrl={null}
        onToggleResolve={async () => {}}
        onClose={() => {}}
      />,
    )
    expect(editableHtml).toContain('Đánh dấu đã sửa')
    expect(editableHtml).toContain('Mở lại')
  })
})
