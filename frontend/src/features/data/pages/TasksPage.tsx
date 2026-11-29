import { ChevronRight, Edit05 } from '@untitledui/icons'
import { useState } from 'react'
import { useNavigate, useSearchParams } from 'react-router'
import { getErrorMessage } from '../../../shared/api/errors'
import { useAction } from '../../../shared/hooks/useAction'
import { useRequest } from '../../../shared/hooks/useRequest'
import { dayMonth, isPast } from '../../../shared/ui/format'
import {
  Badge, Button, CancelButton, Card, Chip, EmptyRow, ErrorBox, Loading, Modal, Notice, PageHeader, Progress, StatTile, Table, Td, Th,
} from '../../../shared/ui/primitives'
import { useProject } from '../../projects/projectContext'
import { confirmBatchQc2, listDataProjects, listDataTasks } from '../api'
import { TaskEditDialog } from '../dialogs/TaskDialogs'
import type { DataTask } from '../types'

/** Dữ liệu › Task — CVAT task của organization, lọc theo Project; nút bút chì mở "Sửa task" (team, ngày giao, hạn). */
export default function TasksPage() {
  const { projectId: orgId, can } = useProject()
  const navigate = useNavigate()
  const [params, setParams] = useSearchParams()
  const projectFilter = params.get('project') ? Number(params.get('project')) : null
  const projects = useRequest(`data-projects:${orgId}`, () => listDataProjects(orgId))
  const tasks = useRequest(`data-tasks:${orgId}`, () => listDataTasks(orgId))
  const [editing, setEditing] = useState<DataTask | null>(null)
  const [confirmingQc2, setConfirmingQc2] = useState<DataTask | null>(null)
  const [confirmNote, setConfirmNote] = useState('')
  const [confirmError, setConfirmError] = useState<string | null>(null)
  const { run, pending: confirmingPending } = useAction()

  const all = tasks.data ?? []
  const shown = projectFilter ? all.filter((t) => t.dataset === projectFilter) : all
  const selectedProject = projects.data?.find((p) => p.id === projectFilter)
  const jobsDone = shown.reduce((s, t) => s + t.done_count, 0)
  const jobsTotal = shown.reduce((s, t) => s + t.job_count, 0)
  const overdue = shown.reduce((s, t) => s + t.overdue_count, 0)
  const projectDeadline = selectedProject?.deadline
    ?? (projects.data ?? []).map((p) => p.deadline).filter((d): d is string => Boolean(d)).sort()[0] ?? null
  const canEdit = can('manage_data')

  const setProject = (id: number | null) => {
    const next = new URLSearchParams(params)
    if (id) next.set('project', String(id))
    else next.delete('project')
    setParams(next, { replace: true })
  }

  return (
    <>
      <PageHeader
        title="Task"
        crumbs={[{ label: 'Dữ liệu', to: `/projects/${orgId}/data/projects` }, { label: 'Task' }]}
      />
      <div className="mb-4 flex flex-wrap items-center gap-2">
        <span className="mr-1 text-sm font-semibold">Project</span>
        <Chip active={!projectFilter} onClick={() => setProject(null)}>Tất cả</Chip>
        {(projects.data ?? []).map((p) => (
          <Chip key={p.id} active={p.id === projectFilter} onClick={() => setProject(p.id)} onRemove={() => setProject(null)}>{p.name}</Chip>
        ))}
      </div>
      <div className="mb-4 grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <StatTile label="Task" value={shown.length} />
        <StatTile label="Job xong / tổng" value={`${jobsDone} / ${jobsTotal}`} />
        <StatTile label="Quá hạn" value={overdue} unit="job" badge={overdue > 0 && <Badge tone="pink">Cần xử lý</Badge>} />
        <StatTile label={selectedProject ? 'Hạn project' : 'Hạn project gần nhất'} value={dayMonth(projectDeadline)} />
      </div>
      <Card title="Danh sách Task" extra={tasks.data && `${shown.length} / ${all.length} task${projectFilter ? ' · đang lọc theo Project' : ''}`}>
        {tasks.isLoading && <Loading />}
        {tasks.error != null && <ErrorBox message={getErrorMessage(tasks.error)} onRetry={tasks.retry} />}
        {tasks.data && (
          <Table>
            <thead>
              <tr><Th>Task</Th><Th>Project</Th><Th>Team phụ trách</Th><Th>Ngày giao</Th><Th>Hạn</Th><Th className="w-[24%]">Tiến độ</Th><Th /></tr>
            </thead>
            <tbody>
              {shown.length === 0 && <EmptyRow colSpan={7}>Chưa có task.</EmptyRow>}
              {shown.map((task) => {
                const progress = task.job_count ? Math.round((task.done_count * 100) / task.job_count) : 0
                return (
                  <tr key={task.id} className="cursor-pointer hover:bg-[#FAFAFA]" onClick={() => navigate(`/projects/${orgId}/data/jobs?task=${task.id}`)}>
                    <Td className="font-semibold">
                      {task.name}
                      {task.overdue_count > 0 && <Badge tone="pink" className="ml-2">{task.overdue_count} quá hạn</Badge>}
                      {task.pending_qc2_count > 0 && (
                        <Badge tone="teal" className="ml-2">Chờ QC2: {task.pending_qc2_count}</Badge>
                      )}
                    </Td>
                    <Td>{task.dataset_name}</Td>
                    <Td>{task.team_name ? <Badge tone="gray">{task.team_name}</Badge> : <span className="text-[#A3A3A3]">Chưa giao</span>}</Td>
                    <Td>{dayMonth(task.assigned_at)}</Td>
                    <Td className={isPast(task.deadline) && progress < 100 ? 'font-semibold text-[#C11574]' : ''}>{dayMonth(task.deadline)}</Td>
                    <Td>
                      <div className="flex items-center gap-3">
                        <Progress value={progress} tone={progress >= 100 ? 'green' : 'blue'} />
                        <span className="w-16 shrink-0 text-right text-[#6B6B6B]">{task.done_count}/{task.job_count} job</span>
                      </div>
                    </Td>
                    <Td className="text-right">
                      <div className="inline-flex items-center justify-end gap-2">
                        {canEdit && task.ready_for_qc2_confirm && (
                          <Button
                            size="sm"
                            variant="primary"
                            onClick={(e) => {
                              e.stopPropagation()
                              setConfirmNote('')
                              setConfirmError(null)
                              setConfirmingQc2(task)
                            }}
                          >
                            Xác nhận QC2
                          </Button>
                        )}
                        {canEdit ? (
                          <button type="button" aria-label={`Sửa task ${task.name}`} title="Sửa task"
                                  onClick={(e) => { e.stopPropagation(); setEditing(task) }}
                                  className="inline-flex size-9 items-center justify-center rounded-full border border-[#E3E2E3] text-[#3D3D3D] hover:border-[#1570EF] hover:bg-[#EAF2FD] hover:text-[#1570EF]">
                            <Edit05 className="size-4" />
                          </button>
                        ) : <ChevronRight className="ml-auto size-4 text-[#6B6B6B]" />}
                      </div>
                    </Td>
                  </tr>
                )
              })}
            </tbody>
          </Table>
        )}
      </Card>
      {editing && (
        <TaskEditDialog task={editing} onClose={() => setEditing(null)} onSaved={() => { setEditing(null); tasks.retry() }} />
      )}
      {confirmingQc2 && (
        <Modal
          title={`Xác nhận QC2 cho ${confirmingQc2.name}`}
          subtitle={`${confirmingQc2.dataset_name} · ${confirmingQc2.qc1_passed_count ?? confirmingQc2.job_count} job sẵn sàng chuyển QC2`}
          onClose={() => setConfirmingQc2(null)}
          width="max-w-[500px]"
          footer={
            <>
              <CancelButton />
              <Button
                variant="primary"
                disabled={confirmingPending}
                onClick={async () => {
                  setConfirmError(null)
                  const ok = await run(
                    () =>
                      confirmBatchQc2(orgId, confirmingQc2.id, confirmNote.trim()).catch((err: unknown) => {
                        setConfirmError(getErrorMessage(err))
                        throw err
                      }),
                    `Đã xác nhận chuyển ${confirmingQc2.name} sang QC2`,
                  )
                  if (ok) {
                    setConfirmingQc2(null)
                    tasks.retry()
                  }
                }}
              >
                Xác nhận QC2
              </Button>
            </>
          }
        >
          <div className="space-y-3 text-sm text-[#525252]">
            <p>
              Toàn bộ job ở trạng thái Đã qua QC1 trong task <b>{confirmingQc2.name}</b> sẽ chuyển sang Chờ QC2 và tạo lượt audit khung hình tự động.
            </p>
            <textarea
              rows={3}
              value={confirmNote}
              onChange={(e) => setConfirmNote(e.target.value)}
              placeholder="Ghi chú chuyển QC2 (tuỳ chọn)…"
              className="w-full rounded-xl border border-[#E3E2E3] p-3 text-sm outline-none focus:border-[#1570EF]"
            />
            {confirmError && <Notice tone="pink">{confirmError}</Notice>}
          </div>
        </Modal>
      )}
    </>
  )
}
