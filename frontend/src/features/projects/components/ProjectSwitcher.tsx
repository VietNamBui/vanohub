import { useNavigate } from 'react-router'
import SearchableSelect from '../../../shared/components/ui/SearchableSelect'
import { useRequest } from '../../../shared/hooks/useRequest'
import { listProjects } from '../api'

/** Bộ chọn "Dự án đang chọn" trên thanh trên cùng. */
export default function ProjectSwitcher({ currentProjectId }: { currentProjectId: number }) {
  const navigate = useNavigate()
  const { data: projects, isLoading } = useRequest('projects', listProjects)

  return (
    <SearchableSelect
      className="w-70"
      ariaLabel="Dự án đang chọn"
      placeholder="Organization đang chọn"
      searchPlaceholder="Tìm organization…"
      size="sm"
      isDisabled={isLoading}
      selectedKey={projects ? currentProjectId : null}
      items={(projects ?? []).map((p) => ({ id: p.id, label: p.name }))}
      onSelectionChange={(key) => {
        if (key != null) navigate(`/projects/${key}`)
      }}
    />
  )
}
