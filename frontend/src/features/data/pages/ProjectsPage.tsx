import { ChevronRight, Edit05 } from '@untitledui/icons'
import { useState } from 'react'
import { useNavigate } from 'react-router'
import { getErrorMessage } from '../../../shared/api/errors'
import { useRequest } from '../../../shared/hooks/useRequest'
import { dayMonth, fromDateInput, isPast, toDateInput } from '../../../shared/ui/format'
import {
  Badge, Button, CancelButton, Card, EmptyRow, ErrorBox, Field, Input, Loading, Modal, Notice, PageHeader, Progress, Table, Td, Th,
} from '../../../shared/ui/primitives'
import { toast } from '../../../shared/ui/toast'
import { useProject } from '../../projects/projectContext'
import { listDataProjects, updateDataProject } from '../api'
import type { DataProject } from '../types'

/** Dữ liệu › Project — các CVAT project của organization, tiến độ = job đã duyệt / tổng job. */
export default function ProjectsPage() {
  const { projectId: orgId, can } = useProject()
  const navigate = useNavigate()
  const { data, error, isLoading, retry } = useRequest(`data-projects:${orgId}`, () => listDataProjects(orgId))
  const [editing, setEditing] = useState<DataProject | null>(null)
  const canEdit = can('manage_data')

  return (
    <>
      <PageHeader
        title="Project"
        crumbs={[{ label: 'Dữ liệu', to: `/projects/${orgId}/data/projects` }, { label: 'Project' }]}
      />
      <Card title="Danh sách Project" extra={data && `${data.length} project · bấm 1 dòng để mở`}>
        {isLoading && <Loading />}
        {error != null && <ErrorBox message={getErrorMessage(error)} onRetry={retry} />}
        {data && (
          <Table>
            <thead>
              <tr>
                <Th>Project</Th><Th>Số Task</Th><Th>Số Job</Th><Th>Hạn</Th><Th className="w-[30%]">Tiến độ</Th><Th>Trạng thái</Th><Th />
              </tr>
            </thead>
            <tbody>
              {data.length === 0 && <EmptyRow colSpan={7}>Chưa có project. Tạo project trên CVAT rồi đồng bộ về.</EmptyRow>}
              {data.map((item) => (
                <tr key={item.id} className="cursor-pointer hover:bg-[#FAFAFA]" onClick={() => navigate(`/projects/${orgId}/data/tasks?project=${item.id}`)}>
                  <Td>
                    <div className="font-semibold">{item.name}</div>
                    <div className="text-xs text-[#6B6B6B]">P-{String(item.cvat_project_id ?? item.id).padStart(2, '0')}</div>
                  </Td>
                  <Td>{item.task_count}</Td>
                  <Td>{item.job_count}</Td>
                  <Td className={isPast(item.deadline) && !item.is_delivered ? 'font-semibold text-[#C11574]' : ''}>
                    {dayMonth(item.deadline)}
                  </Td>
                  <Td>
                    <div className="flex items-center gap-3">
                      <Progress value={item.progress} tone={item.progress >= 100 ? 'green' : 'blue'} />
                      <span className="w-10 text-right font-semibold">{item.progress}%</span>
                    </div>
                  </Td>
                  <Td>
                    {item.is_delivered
                      ? <Badge tone="gray" dot>Đã bàn giao</Badge>
                      : item.ready_for_delivery || item.delivery_status === 'ready'
                        ? <Badge tone="green" dot>Sẵn sàng bàn giao</Badge>
                        : <Badge tone="blue" dot>Đang chạy</Badge>}
                  </Td>
                  <Td className="w-16 text-right">
                    <span className="inline-flex items-center gap-2">
                      {canEdit && (
                        <button
                          type="button"
                          aria-label={`Đặt hạn ${item.name}`}
                          title="Đặt hạn project"
                          onClick={(e) => { e.stopPropagation(); setEditing(item) }}
                          className="inline-flex size-8 items-center justify-center rounded-full border border-[#E3E2E3] text-[#3D3D3D] hover:border-[#1570EF] hover:bg-[#EAF2FD] hover:text-[#1570EF]"
                        >
                          <Edit05 className="size-3.5" />
                        </button>
                      )}
                      <ChevronRight className="size-4 text-[#6B6B6B]" />
                    </span>
                  </Td>
                </tr>
              ))}
            </tbody>
          </Table>
        )}
      </Card>
      {editing && (
        <ProjectDeadlineDialog
          orgId={orgId}
          project={editing}
          onClose={() => setEditing(null)}
          onSaved={() => { setEditing(null); retry() }}
        />
      )}
    </>
  )
}

function ProjectDeadlineDialog({
  orgId,
  project,
  onClose,
  onSaved,
}: {
  orgId: number
  project: DataProject
  onClose: () => void
  onSaved: () => void
}) {
  const [deadline, setDeadline] = useState(toDateInput(project.deadline))
  const [pending, setPending] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function save() {
    setPending(true)
    setError(null)
    try {
      await updateDataProject(orgId, project.id, { deadline: fromDateInput(deadline) })
      toast.success('Đã lưu hạn project', project.name)
      onSaved()
    } catch (e) {
      setError(getErrorMessage(e))
      setPending(false)
    }
  }

  return (
    <Modal
      title={`Hạn project · ${project.name}`}
      onClose={onClose}
      width="max-w-[440px]"
      footer={<><CancelButton /><Button variant="primary" onClick={save} disabled={pending}>Lưu</Button></>}
    >
      <div className="space-y-4">
        <Field label="Hạn hoàn thành project" hint="Hạn của từng Task không được vượt quá hạn project.">
          <Input type="date" value={deadline} onChange={(e) => setDeadline(e.target.value)} />
        </Field>
        {error && <Notice tone="pink">{error}</Notice>}
      </div>
    </Modal>
  )
}
