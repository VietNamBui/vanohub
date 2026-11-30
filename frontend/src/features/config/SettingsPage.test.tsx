import { renderToStaticMarkup } from 'react-dom/server'
import { MemoryRouter } from 'react-router'
import { describe, expect, it, vi } from 'vitest'
import type { CurrentUser } from '../auth/types'
import { summarizeOrganizationsSync, type CvatLinkState } from '../cvat/api'
import type { ProjectContextValue } from '../projects/projectContext'
import SettingsPage from './SettingsPage'

const mockUseOptionalProject = vi.fn<() => ProjectContextValue | null>()
const mockUseAuth = vi.fn()
const mockUseRequest = vi.fn()

vi.mock('../projects/projectContext', () => ({
  useOptionalProject: () => mockUseOptionalProject(),
}))

vi.mock('../auth/useAuth', () => ({
  useAuth: () => mockUseAuth(),
}))

vi.mock('../../shared/hooks/useRequest', () => ({
  useRequest: (...args: unknown[]) => mockUseRequest(...args),
}))

const SAMPLE_USER: CurrentUser = {
  id: 7,
  username: 'anno1',
  first_name: 'An',
  last_name: 'Nguyen',
  full_name: 'An Nguyen',
  email: 'anno1@vanohub.vn',
  avatar_url: '',
  notify_rework: true,
  notify_deadline: false,
  notify_request_updates: true,
  notify_qc_pass: false,
  is_pm: false,
  cvat_linked: false,
  cvat_username: null,
  role_assignments: [],
  projects: [
    {
      id: 3,
      name: 'Org Alpha',
      cvat_org_slug: 'org-alpha',
      roles: ['annotator'],
      direct_roles: ['annotator'],
      capabilities: ['view_project', 'annotate_jobs'],
    },
  ],
}

describe('SettingsPage consolidation', () => {
  it('renders profile, 4 notification toggles, and org list when outside ProjectLayout', () => {
    mockUseOptionalProject.mockReturnValue(null)
    mockUseAuth.mockReturnValue({
      user: SAMPLE_USER,
      setUser: vi.fn(),
      refreshUser: vi.fn(),
    })

    const html = renderToStaticMarkup(
      <MemoryRouter initialEntries={['/account/settings']}>
        <SettingsPage />
      </MemoryRouter>,
    )

    expect(html).toContain('Organization của tôi')
    expect(html).toContain('Org Alpha')
    expect(html).toContain('Tải ảnh lên')
    expect(html).toContain('Job bị trả sửa (Rework)')
    expect(html).toContain('Cảnh báo sắp / quá hạn')
    expect(html).toContain('Cập nhật phản hồi lỗi &amp; báo dữ liệu')
    expect(html).toContain('Job đạt kiểm tra QC1')
  })

  it('renders CVAT tab directly and shows synced organizations CTA on root /cvat-link', () => {
    mockUseOptionalProject.mockReturnValue(null)
    mockUseAuth.mockReturnValue({
      user: { ...SAMPLE_USER, projects: [] },
      setUser: vi.fn(),
      refreshUser: vi.fn(),
    })
    const cvatState: CvatLinkState = {
      linked: true,
      cvat_user_id: 99,
      cvat_username: 'cvat_anno1',
      linked_at: '2026-11-30T10:00:00Z',
      cvat_url: 'https://cvat.example.com',
      jobs_held: 2,
      sync: { pushed: 2, error: null },
      organizations: { created: ['org-new'], updated: [] },
    }
    mockUseRequest.mockReturnValue({ data: cvatState, error: null, isLoading: false, retry: vi.fn() })

    const html = renderToStaticMarkup(
      <MemoryRouter initialEntries={['/cvat-link']}>
        <SettingsPage defaultTab="cvat" />
      </MemoryRouter>,
    )

    expect(html).toContain('cvat_anno1')
    expect(html).toContain('Đã giao 2 job cho bạn trên CVAT')
    expect(html).toContain('Đã đồng bộ từ CVAT: 1 organization mới.')
    expect(html).toContain('Đi tới danh sách Organization')
  })

  it('renders scoped org name and roles when inside ProjectLayout', () => {
    mockUseOptionalProject.mockReturnValue({
      projectId: 3,
      can: () => true,
      reload: vi.fn(),
      project: {
        id: 3,
        name: 'Org Scoped',
        cvat_org_slug: 'org-scoped',
        my_roles: ['project_manager'],
      } as ProjectContextValue['project'],
    })
    mockUseAuth.mockReturnValue({
      user: SAMPLE_USER,
      setUser: vi.fn(),
      refreshUser: vi.fn(),
    })

    const html = renderToStaticMarkup(
      <MemoryRouter initialEntries={['/projects/3/settings']}>
        <SettingsPage />
      </MemoryRouter>,
    )

    expect(html).toContain('Org Scoped')
    expect(html).toContain('PM')
    expect(html).not.toContain('Organization của tôi')
  })

  it('summarizes CVAT organizations sync responses uniformly', () => {
    expect(summarizeOrganizationsSync(null)).toBeNull()
    expect(summarizeOrganizationsSync([])).toBeNull()
    expect(summarizeOrganizationsSync([1, 2])).toEqual({
      kind: 'synced',
      message: 'Đã đồng bộ 2 organization từ CVAT.',
    })
    expect(summarizeOrganizationsSync({ error: 'Token hết hạn' })).toEqual({
      kind: 'error',
      message: 'Token hết hạn',
    })
    expect(summarizeOrganizationsSync({ created: ['a'], pm_added: ['b', 'c'], members_added: [] })).toEqual({
      kind: 'synced',
      message: 'Đã đồng bộ từ CVAT: 1 organization mới, 2 lượt phân quyền thành viên.',
    })
  })
})
