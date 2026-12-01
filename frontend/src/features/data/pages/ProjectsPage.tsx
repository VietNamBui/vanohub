import { ChevronRight } from '@untitledui/icons'
import { useNavigate } from 'react-router'
import { getErrorMessage } from '../../../shared/api/errors'
import { useRequest } from '../../../shared/hooks/useRequest'
import {
  Badge,
  Card,
  EmptyRow,
  ErrorBox,
  Loading,
  PageHeader,
  Progress,
  Table,
  Td,
  Th,
} from '../../../shared/ui/primitives'
import { useProject } from '../../projects/projectContext'
import { listDataProjects } from '../api'
import { SyncCvatJobsButton } from '../components'

/** Dữ liệu › Project — các CVAT project của organization, tiến độ = job đã duyệt / tổng job. */
export default function ProjectsPage() {
  const { projectId: orgId } = useProject()
  const navigate = useNavigate()
  const { data, error, isLoading, retry } = useRequest(`data-projects:${orgId}`, () => listDataProjects(orgId))

  return (
    <>
      <PageHeader
        title="Project"
        crumbs={[{ label: 'Dữ liệu', to: `/projects/${orgId}/data/projects` }, { label: 'Project' }]}
        actions={<SyncCvatJobsButton onSynced={retry} />}
      />
      <Card title="Danh sách Project" extra={data && `${data.length} project · bấm 1 dòng để mở`}>
        {isLoading && <Loading />}
        {error != null && <ErrorBox message={getErrorMessage(error)} onRetry={retry} />}
        {data && (
          <Table>
            <thead>
              <tr>
                <Th>Project</Th>
                <Th>Số Task</Th>
                <Th>Số Job</Th>
                <Th className="w-[34%]">Tiến độ</Th>
                <Th>Trạng thái</Th>
                <Th />
              </tr>
            </thead>
            <tbody>
              {data.length === 0 && (
                <EmptyRow colSpan={6}>Chưa có project. Tạo project trên CVAT rồi đồng bộ về.</EmptyRow>
              )}
              {data.map((item) => (
                <tr
                  key={item.id}
                  className="cursor-pointer hover:bg-[#FAFAFA]"
                  onClick={() => navigate(`/projects/${orgId}/data/tasks?project=${item.id}`)}>
                  <Td>
                    <div className="font-semibold">{item.name}</div>
                    <div className="text-xs text-[#6B6B6B]">
                      P-{String(item.cvat_project_id ?? item.id).padStart(2, '0')}
                    </div>
                  </Td>
                  <Td>{item.task_count}</Td>
                  <Td>{item.job_count}</Td>
                  <Td>
                    <div className="flex items-center gap-3">
                      <Progress value={item.progress} tone={item.progress >= 100 ? 'green' : 'blue'} />
                      <span className="w-10 text-right font-semibold">{item.progress}%</span>
                    </div>
                  </Td>
                  <Td>
                    {item.is_delivered ? (
                      <Badge tone="gray" dot>
                        Đã bàn giao
                      </Badge>
                    ) : (
                      <Badge tone="blue" dot>
                        Đang chạy
                      </Badge>
                    )}
                  </Td>
                  <Td className="w-8">
                    <ChevronRight className="size-4 text-[#6B6B6B]" />
                  </Td>
                </tr>
              ))}
            </tbody>
          </Table>
        )}
      </Card>
    </>
  )
}
