import { useProject } from '../projects/projectContext'

/** Đơn vị sản lượng theo loại dữ liệu của organization: "Cuboid" cho dữ liệu 3D / LiDAR, còn lại "Object". */
export function useObjectUnit() {
  const { project } = useProject()
  const kind = (project.data_type || '').toLowerCase()
  return /cuboid|3d|lidar/.test(kind) ? 'Cuboid' : 'Object'
}
