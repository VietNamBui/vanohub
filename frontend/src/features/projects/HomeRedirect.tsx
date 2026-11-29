import { Navigate } from 'react-router'
import StateView from '../../shared/components/StateView'
import { useRequest } from '../../shared/hooks/useRequest'
import { listProjects } from './api'
import { getLastProjectId } from './lastProject'

/**
 * Trang "/" sau khi đăng nhập: vào thẳng organization mở gần nhất (nếu vẫn còn quyền), không thì
 * organization đầu tiên. Đổi organization bằng nút "Org: …" trên thanh trên cùng.
 * Trong organization, ProjectIndexRedirect chọn trang theo quyền (PM → Dashboard).
 * Chưa có organization nào → về danh sách để thấy hướng dẫn đồng bộ từ CVAT.
 */
export default function HomeRedirect() {
  return <OpenLastProject />
}

function OpenLastProject() {
  const { data: projects, error, isLoading } = useRequest('projects', listProjects)

  if (isLoading) return <StateView kind="loading" />
  if (error != null || !projects?.length) return <Navigate to="/projects" replace />
  const last = getLastProjectId()
  const target = projects.find((p) => p.id === last) ?? projects[0]
  return <Navigate to={`/projects/${target.id}`} replace />
}
