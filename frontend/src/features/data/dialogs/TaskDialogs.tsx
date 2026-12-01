import { useState, type ReactNode } from 'react'
import { getErrorMessage } from '../../../shared/api/errors'
import { useRequest } from '../../../shared/hooks/useRequest'
import { fromDateInput, toDateInput } from '../../../shared/ui/format'
import { Button, CancelButton, Input, Modal, Notice, Progress, Select, Toggle } from '../../../shared/ui/primitives'
import { useProject } from '../../projects/projectContext'
import { listTeams } from '../../teams/api'
import { updateDataTask } from '../api'
import type { DataTask } from '../types'
import { toast } from '../../../shared/ui/toast'

/**
 * "Sửa task" (nút bút chì ở cuối mỗi hàng): thông tin của task dạng danh sách.
 * Chỉ Team phụ trách, Ngày giao, Hạn (và công tắc Tự khoá job quá hạn) sửa được; còn lại khoá.
 * Ngày giao không được sau Hạn; Hạn không được muộn hơn hạn project.
 */
export function TaskEditDialog({
  task,
  onClose,
  onSaved,
}: {
  task: DataTask
  onClose: () => void
  onSaved: () => void
}) {
  const { projectId: orgId } = useProject()
  const { data: teams } = useRequest(`teams:${orgId}`, () => listTeams(orgId))
  const [team, setTeam] = useState(task.team ? String(task.team) : '')
  const [assigned, setAssigned] = useState(toDateInput(task.assigned_at))
  const [deadline, setDeadline] = useState(toDateInput(task.deadline))
  const [autoLock, setAutoLock] = useState(task.auto_lock_overdue)
  const [pending, setPending] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const progress = task.job_count ? Math.round((task.done_count * 100) / task.job_count) : 0

  async function save() {
    if (assigned && !team) return setError('Chọn team phụ trách trước khi đặt ngày giao.')
    if (assigned && deadline && assigned > deadline) return setError('Ngày giao không được sau hạn task.')
    setPending(true)
    setError(null)
    try {
      await updateDataTask(orgId, task.id, {
        team: team ? Number(team) : null,
        // Ngày giao lưu lúc 08:00 giờ địa phương (đầu ngày làm việc); bỏ team thì backend tự xoá.
        assigned_at: team && assigned ? new Date(`${assigned}T08:00:00`).toISOString() : null,
        deadline: fromDateInput(deadline),
        auto_lock_overdue: autoLock,
      })
      toast.success('Đã lưu thay đổi')
      onSaved()
    } catch (e) {
      setError(getErrorMessage(e))
    } finally {
      setPending(false)
    }
  }

  return (
    <Modal
      title="Sửa task"
      subtitle={task.name}
      onClose={onClose}
      width="max-w-[560px]"
      footer={
        <>
          <CancelButton />
          <Button variant="primary" onClick={save} disabled={pending}>
            Lưu
          </Button>
        </>
      }>
      <dl>
        <Line label="Task">
          <Locked>{task.name}</Locked>
        </Line>
        <Line label="Project">
          <Locked>{task.dataset_name}</Locked>
        </Line>
        <Line label="Tiến độ">
          <span className="flex w-full items-center gap-3">
            <Progress value={progress} tone={progress >= 100 ? 'green' : 'blue'} />
            <span className="shrink-0 text-sm text-[#6B6B6B]">
              {task.done_count}/{task.job_count} job
            </span>
          </span>
        </Line>
        <Line label="Team phụ trách">
          <Select
            className="h-10"
            value={team}
            onChange={(e) => {
              setTeam(e.target.value)
              if (!e.target.value) setAssigned('')
            }}>
            <option value="">Chưa giao</option>
            {(teams ?? []).map((t) => (
              <option key={t.id} value={t.id}>
                {t.name}
              </option>
            ))}
          </Select>
        </Line>
        <Line label="Ngày giao" hint={team ? undefined : 'Chọn team trước.'}>
          <Input
            type="date"
            className="h-10"
            value={assigned}
            disabled={!team}
            max={deadline || undefined}
            onChange={(e) => setAssigned(e.target.value)}
          />
        </Line>
        <Line label="Hạn">
          <Input
            type="date"
            className="h-10"
            value={deadline}
            min={assigned || undefined}
            max={toDateInput(task.dataset_deadline) || undefined}
            onChange={(e) => setDeadline(e.target.value)}
          />
        </Line>
        <Line label="Tự khoá job quá hạn" hint="Job quá hạn bị khoá, gỡ người phụ trách để giao lại.">
          <Toggle checked={autoLock} onChange={setAutoLock} label="Tự khoá job quá hạn" />
        </Line>
      </dl>
      {error && (
        <div className="mt-3">
          <Notice tone="pink">{error}</Notice>
        </div>
      )}
    </Modal>
  )
}

function Line({ label, hint, children }: { label: string; hint?: string; children: ReactNode }) {
  return (
    <div className="flex items-start gap-4 border-b border-[#F1F0F1] py-3 last:border-b-0">
      <dt className="w-36 shrink-0 pt-2.5 text-sm text-[#6B6B6B]">{label}</dt>
      <dd className="min-w-0 flex-1">
        <div className="flex min-h-10 items-center">{children}</div>
        {hint && <p className="mt-1 text-xs text-[#6B6B6B]">{hint}</p>}
      </dd>
    </div>
  )
}

/** Giá trị chỉ xem (khoá). */
function Locked({ children }: { children: ReactNode }) {
  return (
    <span className="flex h-10 w-full items-center rounded-xl bg-[#F4F3F4] px-3.5 text-sm text-[#525252]" aria-readonly>
      {children}
    </span>
  )
}
