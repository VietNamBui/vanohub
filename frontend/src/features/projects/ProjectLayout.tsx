import { useEffect, useMemo, useRef, useState } from 'react'
import { Outlet, useLocation, useParams } from 'react-router'
import { getErrorKind, getErrorMessage } from '../../shared/api/errors'
import { useRequest } from '../../shared/hooks/useRequest'
import { ErrorBox, Loading } from '../../shared/ui/primitives'
import ChangePasswordDialog from '../auth/ChangePasswordDialog'
import { AlertsBell, OrgSwitcher, SearchBox, UserMenu } from '../shell/Header'
import Sidebar from '../shell/Sidebar'
import { getProject } from './api'
import { setLastProjectId } from './lastProject'
import { ProjectContext, type ProjectContextValue } from './projectContext'

const COLLAPSE_KEY = 'vanohub.sidebar.collapsed'

/**
 * Khung giao diện trong một Organization (thiết kế "CVAT Ops"): sidebar bên trái, thanh trên cùng
 * (chọn Organization, tìm kiếm, thông báo, tài khoản) và nội dung trang.
 * Organization đang chọn lấy từ URL (/projects/:projectId/...) nên tải lại trang vẫn đúng.
 */
export default function ProjectLayout() {
  const projectId = Number(useParams().projectId)
  const { data: project, error, isLoading, retry } = useRequest(`project:${projectId}`, () => getProject(projectId))
  const [collapsed, setCollapsed] = useState(() => {
    try {
      return localStorage.getItem(COLLAPSE_KEY) === '1'
    } catch {
      return false
    }
  })
  const [changingPassword, setChangingPassword] = useState(false)
  const { pathname } = useLocation()
  const mainRef = useRef<HTMLElement>(null)

  // Sang trang khác → cuộn vùng nội dung về đầu (đổi tham số trên URL như ?job= thì giữ nguyên vị trí).
  useEffect(() => {
    mainRef.current?.scrollTo({ top: 0 })
  }, [pathname])

  const context = useMemo<ProjectContextValue | null>(() => {
    if (!project) return null
    const caps = new Set(project.my_capabilities)
    return { project, projectId, can: (cap) => caps.has(cap), reload: retry }
  }, [project, projectId, retry])

  // Chỉ nhớ organization đã mở được (có quyền) → lần đăng nhập sau vào thẳng.
  useEffect(() => {
    if (project) setLastProjectId(project.id)
  }, [project])

  const toggle = () => {
    setCollapsed((value) => {
      try {
        localStorage.setItem(COLLAPSE_KEY, value ? '0' : '1')
      } catch {
        /* bỏ qua */
      }
      return !value
    })
  }

  if (isLoading)
    return (
      <div className="min-h-screen bg-[#F4F3F4]">
        <Loading />
      </div>
    )
  if (error != null || !context || !project) {
    return (
      <div className="min-h-screen bg-[#F4F3F4] p-6">
        <ErrorBox
          message={
            getErrorKind(error) === 'not_found'
              ? 'Không tìm thấy organization hoặc bạn không có quyền truy cập.'
              : getErrorMessage(error)
          }
          onRetry={retry}
        />
      </div>
    )
  }

  // Anno / QC1 / QC2: tìm kiếm và thông báo trong phạm vi việc của mình.
  const personal = context.can('annotate') || context.can('review_qc1') || context.can('perform_audit')

  return (
    <ProjectContext.Provider value={context}>
      {/* Khung cố định đúng bằng màn hình: sidebar và cột nội dung cùng cách mép dưới 12px.
          Chỉ vùng <main> tự cuộn → thanh trên cùng luôn đứng yên, mép dưới nội dung thẳng hàng với sidebar. */}
      <div className="flex h-screen gap-3 overflow-hidden bg-[#F4F3F4] p-3 text-[#141414]">
        <div className="hidden md:flex">
          <Sidebar base={`/projects/${projectId}/`} can={context.can} collapsed={collapsed} onToggle={toggle} />
        </div>
        <div className="flex min-h-0 min-w-0 flex-1 flex-col">
          <header className="mb-4 flex shrink-0 items-center gap-3">
            <OrgSwitcher current={project} />
            <div className="ml-auto flex items-center gap-2.5">
              {/* PM: tìm / thông báo toàn organization; Anno: chỉ trong job của mình. */}
              {(context.can('view_jobs') || personal) && (
                <SearchBox orgId={projectId} mine={!context.can('view_jobs')} />
              )}
              {(context.can('view_dashboard') || personal) && <AlertsBell key={projectId} orgId={projectId} />}
              <UserMenu project={project} onChangePassword={() => setChangingPassword(true)} />
            </div>
          </header>
          <main ref={mainRef} className="min-h-0 min-w-0 flex-1 overflow-y-auto">
            {/* key theo đường dẫn → mỗi lần sang trang mới chạy lại hiệu ứng hiện dần. */}
            <div
              key={pathname}
              className="h-full animate-[page-in_260ms_cubic-bezier(0.2,0,0,1)] motion-reduce:animate-none">
              <Outlet />
            </div>
          </main>
        </div>
      </div>
      {changingPassword && <ChangePasswordDialog onClose={() => setChangingPassword(false)} />}
    </ProjectContext.Provider>
  )
}
