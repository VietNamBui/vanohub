import { ChevronRight, Edit05 } from '@untitledui/icons'
import { useState } from 'react'
import { useNavigate, useSearchParams } from 'react-router'
import { getErrorMessage } from '../../../shared/api/errors'
import { useRequest } from '../../../shared/hooks/useRequest'
import { dayMonth, isPast } from '../../../shared/ui/format'
import {
  Badge,
  Card,
  Chip,
  EmptyRow,
  ErrorBox,
  Loading,
  PageHeader,
  Progress,
  StatTile,
  Table,
  Td,
  Th,
} from '../../../shared/ui/primitives'
import { useProject } from '../../projects/projectContext'
import { listDataProjects, listDataTasks } from '../api'
import { SyncCvatJobsButton } from '../components'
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

  const all = tasks.data ?? []
  const shown = projectFilter ? all.filter((t) => t.dataset === projectFilter) : all
  const selectedProject = projects.data?.find((p) => p.id === projectFilter)
  const jobsDone = shown.reduce((s, t) => s + t.done_count, 0)
  const jobsTotal = shown.reduce((s, t) => s + t.job_count, 0)
  const overdue = shown.reduce((s, t) => s + t.overdue_count, 0)
  const projectDeadline =
    selectedProject?.deadline ??
    (projects.data ?? [])
      .map((p) => p.deadline)
      .filter((d): d is string => Boolean(d))
      .sort()[0] ??
    null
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
        actions={
          <SyncCvatJobsButton
            onSynced={() => {
              tasks.retry()
              projects.retry()
            }}
          />
        }
      />
      <div className="mb-4 flex flex-wrap items-center gap-2">
        <span className="mr-1 text-sm font-semibold">Project</span>
        <Chip active={!projectFilter} onClick={() => setProject(null)}>
          Tất cả
        </Chip>
        {(projects.data ?? []).map((p) => (
          <Chip
            key={p.id}
            active={p.id === projectFilter}
            onClick={() => setProject(p.id)}
            onRemove={() => setProject(null)}>
            {p.name}
          </Chip>
        ))}
      </div>
      <div className="mb-4 grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <StatTile label="Task" value={shown.length} />
        <StatTile label="Job xong / tổng" value={`${jobsDone} / ${jobsTotal}`} />
        <StatTile
          label="Quá hạn"
          value={overdue}
          unit="job"
          badge={overdue > 0 && <Badge tone="pink">Cần xử lý</Badge>}
        />
        <StatTile label={selectedProject ? 'Hạn project' : 'Hạn project gần nhất'} value={dayMonth(projectDeadline)} />
      </div>
      <Card
        title="Danh sách Task"
        extra={tasks.data && `${shown.length} / ${all.length} task${projectFilter ? ' · đang lọc theo Project' : ''}`}>
        {tasks.isLoading && <Loading />}
        {tasks.error != null && <ErrorBox message={getErrorMessage(tasks.error)} onRetry={tasks.retry} />}
        {tasks.data && (
          <Table>
            <thead>
              <tr>
                <Th>Task</Th>
                <Th>Project</Th>
                <Th>Team phụ trách</Th>
                <Th>Ngày giao</Th>
                <Th>Hạn</Th>
                <Th className="w-[24%]">Tiến độ</Th>
                <Th />
              </tr>
            </thead>
            <tbody>
              {shown.length === 0 && <EmptyRow colSpan={7}>Chưa có task.</EmptyRow>}
              {shown.map((task) => {
                const progress = task.job_count ? Math.round((task.done_count * 100) / task.job_count) : 0
                return (
                  <tr
                    key={task.id}
                    className="cursor-pointer hover:bg-[#FAFAFA]"
                    onClick={() => navigate(`/projects/${orgId}/data/jobs?task=${task.id}`)}>
                    <Td className="font-semibold">
                      {task.name}
                      {task.overdue_count > 0 && (
                        <Badge tone="pink" className="ml-2">
                          {task.overdue_count} quá hạn
                        </Badge>
                      )}
                    </Td>
                    <Td>{task.dataset_name}</Td>
                    <Td>
                      {task.team_name ? (
                        <Badge tone="gray">{task.team_name}</Badge>
                      ) : (
                        <span className="text-[#A3A3A3]">Chưa giao</span>
                      )}
                    </Td>
                    <Td>{dayMonth(task.assigned_at)}</Td>
                    <Td className={isPast(task.deadline) && progress < 100 ? 'font-semibold text-[#C11574]' : ''}>
                      {dayMonth(task.deadline)}
                    </Td>
                    <Td>
                      <div className="flex items-center gap-3">
                        <Progress value={progress} tone={progress >= 100 ? 'green' : 'blue'} />
                        <span className="w-16 shrink-0 text-right text-[#6B6B6B]">
                          {task.done_count}/{task.job_count} job
                        </span>
                      </div>
                    </Td>
                    <Td className="w-12 text-right">
                      {canEdit ? (
                        <button
                          type="button"
                          aria-label={`Sửa task ${task.name}`}
                          title="Sửa task"
                          onClick={(e) => {
                            e.stopPropagation()
                            setEditing(task)
                          }}
                          className="inline-flex size-9 items-center justify-center rounded-full border border-[#E3E2E3] text-[#3D3D3D] hover:border-[#1570EF] hover:bg-[#EAF2FD] hover:text-[#1570EF]">
                          <Edit05 className="size-4" />
                        </button>
                      ) : (
                        <ChevronRight className="ml-auto size-4 text-[#6B6B6B]" />
                      )}
                    </Td>
                  </tr>
                )
              })}
            </tbody>
          </Table>
        )}
      </Card>
      {editing && (
        <TaskEditDialog
          task={editing}
          onClose={() => setEditing(null)}
          onSaved={() => {
            setEditing(null)
            tasks.retry()
          }}
        />
      )}
    </>
  )
}
