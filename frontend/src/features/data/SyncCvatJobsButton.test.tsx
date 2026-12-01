import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'
import type { Capability } from '../../shared/types/capabilities'
import type { ProjectContextValue } from '../projects/projectContext'
import { SyncCvatJobsButton } from './components'

const mockUseProject = vi.fn<() => ProjectContextValue>()

vi.mock('../projects/projectContext', () => ({
  useProject: () => mockUseProject(),
}))

function projectCtx(overrides?: { cvatOrgId?: number | null; caps?: Capability[] }): ProjectContextValue {
  const cvatOrgId = overrides?.cvatOrgId === undefined ? 1 : overrides.cvatOrgId
  const caps = new Set<Capability>(overrides?.caps ?? ['manage_data'])
  return {
    projectId: 15,
    can: (cap) => caps.has(cap),
    reload: vi.fn(),
    project: {
      id: 15,
      name: 'VanoHub E2E 3D Org',
      cvat_org_id: cvatOrgId,
      cvat_org_slug: cvatOrgId ? 'vanohub-e2e' : '',
    } as ProjectContextValue['project'],
  }
}

describe('SyncCvatJobsButton', () => {
  it.each<[string, Capability[]]>([
    ['PM (manage_data)', ['manage_data']],
    ['Annotator (annotate)', ['annotate']],
    ['QC1 (review_qc1)', ['review_qc1']],
    ['QC2 (perform_audit)', ['perform_audit']],
  ])('renders for %s when project is linked to CVAT org', (_label, caps) => {
    mockUseProject.mockReturnValue(projectCtx({ cvatOrgId: 1, caps }))

    const html = renderToStaticMarkup(<SyncCvatJobsButton />)

    expect(html).toContain('Đồng bộ từ CVAT')
  })

  it('hides when user has no sync-eligible role capability', () => {
    mockUseProject.mockReturnValue(projectCtx({ cvatOrgId: 1, caps: ['view_project'] }))

    const html = renderToStaticMarkup(<SyncCvatJobsButton />)

    expect(html).toBe('')
  })

  it('hides when project has no CVAT organization', () => {
    mockUseProject.mockReturnValue(projectCtx({ cvatOrgId: null, caps: ['manage_data', 'annotate'] }))

    const html = renderToStaticMarkup(<SyncCvatJobsButton />)

    expect(html).toBe('')
  })
})
