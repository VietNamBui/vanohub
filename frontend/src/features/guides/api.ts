import { apiClient } from '../../shared/api/client'

/** Guideline theo Project = annotation guide của CVAT project (backend cvat_integration/guides.py). */
export interface GuideProject {
  id: number
  name: string
  cvat_project_id: number
}

export interface GuideList {
  /** PM: tải / xoá file được. Anno / QC: chỉ xem. */
  can_upload: boolean
  max_mb: number
  /** Định dạng CVAT nhận: application/pdf, image/jpeg, image/png, image/webp, image/gif. */
  types: string[]
  projects: GuideProject[]
}

export interface GuideFile {
  uuid: string
  name: string
  kind: 'pdf' | 'image' | 'file'
}

export interface ProjectGuide {
  id: number
  name: string
  /** Trang guideline của project trên CVAT. */
  cvat_url: string | null
  guide_id: number | null
  updated_at: string | null
  /** Phần chữ của guide (ngoài các file), soạn trên CVAT. */
  text: string
  files: GuideFile[]
}

const p = (orgId: number, path: string) => `/projects/${orgId}/project-guides/${path}`

export const listGuideProjects = async (orgId: number) => (await apiClient.get<GuideList>(p(orgId, ''))).data

export const getProjectGuide = async (orgId: number, datasetId: number) =>
  (await apiClient.get<ProjectGuide>(p(orgId, `${datasetId}/`))).data

export const uploadGuideFile = async (orgId: number, datasetId: number, file: File) => {
  const form = new FormData()
  form.append('file', file)
  return (await apiClient.post<{ uuid: string; name: string }>(p(orgId, `${datasetId}/files/`), form)).data
}

export const deleteGuideFile = async (orgId: number, datasetId: number, uuid: string) => {
  await apiClient.delete(p(orgId, `${datasetId}/files/${uuid}/`))
}

/** Nội dung file (tải qua VanoHub nên người xem không cần đăng nhập CVAT). */
export const fetchGuideFile = async (orgId: number, datasetId: number, uuid: string) =>
  (await apiClient.get<Blob>(p(orgId, `${datasetId}/files/${uuid}/`), { responseType: 'blob' })).data
