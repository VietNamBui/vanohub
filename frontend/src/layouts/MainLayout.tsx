import { ChevronDown, Cube01, Lock01, LogOut01 } from '@untitledui/icons'
import { useState } from 'react'
import { Button as AriaButton, Menu, MenuItem, MenuTrigger, Popover } from 'react-aria-components'
import { Link, Outlet, useMatch, useNavigate } from 'react-router'
import ChangePasswordDialog from '../features/auth/ChangePasswordDialog'
import { useAuth } from '../features/auth/useAuth'
import { listProjects } from '../features/projects/api'
import ProjectSwitcher from '../features/projects/components/ProjectSwitcher'
import { useRequest } from '../shared/hooks/useRequest'
import { Avatar, POPOVER_ANIM } from '../shared/ui/primitives'
import { cx } from '../utils/cx'
import HeaderRoles from './HeaderRoles'
import NotificationBell from './NotificationBell'

/**
 * Khung chung sau khi đăng nhập: thanh trên cùng + nội dung.
 * Dự án đang chọn lấy từ URL (/projects/:projectId/...) nên tải lại trang vẫn đúng.
 */
export default function MainLayout() {
  const { user, logout } = useAuth()
  const navigate = useNavigate()
  const [changingPassword, setChangingPassword] = useState(false)
  const projectMatch = useMatch('/projects/:projectId/*')
  const projectId = projectMatch ? Number(projectMatch.params.projectId) : null
  // Dùng chung cho vai trò + chuông. Tải lại khi đổi trang dự án → vai trò vừa được gán cũng hiện ra.
  const { data: projects } = useRequest(`header-projects:${projectId ?? 'all'}`, listProjects)
  const scopedProjects = (projects ?? []).filter((p) => projectId === null || p.id === projectId)
  const displayName = [user?.first_name, user?.last_name].filter(Boolean).join(' ') || user?.username || ''

  return (
    <div className="min-h-screen bg-[#F5F6F8]">
      <header className="sticky top-0 z-10 flex h-14 items-center gap-4 border-b border-[#ECEBEC] bg-white px-5">
        <Link to="/projects" className="w-49 text-lg font-bold text-[#141414]">
          Vanohub
        </Link>
        {projectId !== null && <ProjectSwitcher currentProjectId={projectId} />}
        <div className="ml-auto flex items-center gap-3">
          {scopedProjects.length > 0 && <NotificationBell projects={scopedProjects} />}
          <HeaderRoles projects={projects ?? []} projectId={projectId} />
          <MenuTrigger>
            <AriaButton className="inline-flex cursor-pointer items-center gap-2 rounded-full py-1 pl-1 pr-2 text-sm font-medium text-[#141414] outline-none hover:bg-[#F5F5F5] focus-visible:ring-2 focus-visible:ring-[#1570EF]">
              <Avatar name={displayName || 'U'} size="sm" />
              <span className="max-w-40 truncate">{displayName}</span>
              <ChevronDown className="size-3.5 text-[#6B6B6B]" />
            </AriaButton>
            <Popover
              placement="bottom end"
              className={cx(
                'min-w-56 rounded-2xl border border-[#ECEBEC] bg-white p-1.5 shadow-lg outline-none',
                POPOVER_ANIM,
              )}>
              <Menu
                className="outline-none"
                onAction={(key) => {
                  if (key === 'projects') navigate('/projects')
                  else if (key === 'password') setChangingPassword(true)
                  else if (key === 'logout') logout()
                }}>
                <MenuItem
                  id="projects"
                  className="flex cursor-pointer items-center gap-3 rounded-xl px-3 py-2.5 text-sm text-[#141414] outline-none data-focused:bg-[#F5F5F5]">
                  <Cube01 className="size-4 text-[#6B6B6B]" />
                  Organization của tôi
                </MenuItem>
                <MenuItem
                  id="password"
                  className="flex cursor-pointer items-center gap-3 rounded-xl px-3 py-2.5 text-sm text-[#141414] outline-none data-focused:bg-[#F5F5F5]">
                  <Lock01 className="size-4 text-[#6B6B6B]" />
                  Đổi mật khẩu
                </MenuItem>
                <MenuItem
                  id="logout"
                  className="flex cursor-pointer items-center gap-3 rounded-xl px-3 py-2.5 text-sm text-[#C11574] outline-none data-focused:bg-[#F5F5F5]">
                  <LogOut01 className="size-4" />
                  Đăng xuất
                </MenuItem>
              </Menu>
            </Popover>
          </MenuTrigger>
        </div>
      </header>
      <main>
        <Outlet />
      </main>
      {changingPassword && <ChangePasswordDialog onClose={() => setChangingPassword(false)} />}
    </div>
  )
}
