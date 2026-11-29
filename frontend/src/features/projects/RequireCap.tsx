import type { ReactNode } from 'react'
import { Navigate, useNavigate, useParams } from 'react-router'
import StateView from '../../shared/components/StateView'
import type { Capability } from '../../shared/types/capabilities'
import { useProject } from './projectContext'

/** Chặn trang nếu thiếu capability (chỉ là lớp UI — API vẫn tự kiểm tra quyền). */
export function RequireCap({ cap, children }: { cap: Capability | Capability[]; children: ReactNode }) {
  const { project, projectId, can } = useProject()
  const navigate = useNavigate()
  const ok = Array.isArray(cap) ? cap.some(can) : can(cap)
  if (!ok) {
    const isPm = project.my_roles.includes('project_manager')
    return (
      <StateView
        kind="forbidden"
        description={
          isPm
            ? 'Tài khoản PM không có vai trò thực hiện màn hình này trong organization hiện tại.'
            : 'Liên hệ PM nếu bạn cần quyền truy cập.'
        }
        action={{ label: 'Về trang mặc định', onClick: () => navigate(`/projects/${projectId}`) }}
      />
    )
  }
  return <>{children}</>
}

/** Trang mặc định khi vào organization: PM → Dashboard, QC2 → Dashboard QC2, QC1 → Dashboard QC1, Anno → Dashboard Anno, còn lại → Hướng dẫn. */
export function ProjectIndexRedirect() {
  const { can } = useProject()
  if (can('view_dashboard')) return <Navigate to="dashboard" replace />
  if (can('perform_audit')) return <Navigate to="qc2/dashboard" replace />
  if (can('perform_qc1')) return <Navigate to="qc1/dashboard" replace />
  if (can('annotate_jobs')) return <Navigate to="anno/dashboard" replace />
  return <Navigate to="guidelines" replace />
}

/** Chuyển hướng deep-link thông báo /annotator/jobs/:jobId sang /anno/jobs?job=:jobId. */
export function AnnotatorJobRedirect() {
  const { projectId, jobId } = useParams()
  const base = projectId ? `/projects/${projectId}` : '..'
  const query = jobId ? `?job=${encodeURIComponent(jobId)}` : ''
  return <Navigate to={`${base}/anno/jobs${query}`} replace />
}
