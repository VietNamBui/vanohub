import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'
import KpiCard from './KpiCard'

const mockUseRequest = vi.fn()

vi.mock('../../shared/hooks/useRequest', () => ({
  useRequest: (...args: unknown[]) => mockUseRequest(...args),
}))

vi.mock('../projects/projectContext', () => ({
  useProject: () => ({ projectId: 15 }),
}))

describe('KpiCard', () => {
  it('renders formatted KPI values when complete', () => {
    mockUseRequest.mockReturnValue({
      data: { kpi_today: { value: 250, target: 400, unit: 'object', percent: 63 }, unit: 'object' },
    })

    const html = renderToStaticMarkup(<KpiCard position="anno" />)

    expect(html).toContain('250')
    expect(html).toContain('400')
    expect(html).toContain('63%')
    expect(html).toContain('còn 150')
  })

  it('renders safely without throwing when target, value, or percent are null', () => {
    mockUseRequest.mockReturnValue({
      data: { kpi_today: { value: null, target: null, unit: 'job', percent: null } },
    })

    const html = renderToStaticMarkup(<KpiCard position="qc1" />)

    expect(html).toContain('KPI hôm nay')
    expect(html).toContain('—')
    expect(html).not.toContain('vượt')
    expect(html).not.toContain('còn')
  })

  it('returns empty markup when kpi_today is missing', () => {
    mockUseRequest.mockReturnValue({ data: {} })

    const html = renderToStaticMarkup(<KpiCard position="qc2" />)

    expect(html).toBe('')
  })
})
