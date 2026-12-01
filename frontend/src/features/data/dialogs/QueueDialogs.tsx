import { useState } from 'react'
import { getErrorMessage } from '../../../shared/api/errors'
import { useRequest } from '../../../shared/hooks/useRequest'
import { Avatar, Button, CancelButton, Loading, Modal, Notice, Progress } from '../../../shared/ui/primitives'
import { cx } from '../../../utils/cx'
import type { UserBrief } from '../../../shared/api/types'
import type { Job } from '../../jobs/types'
import { useProject } from '../../projects/projectContext'
import { assignQc2, deliverJobs, getCandidates } from '../api'
import { JobPeople, StateBadge } from '../components'
import { toast } from '../../../shared/ui/toast'

/**
 * "Giao QC2": chọn người QC2 kiểm job (không được là Anno / QC1 của job — luật bốn mắt).
 * Có `onPick` → chỉ CHỌN rồi trả về (vd. nháp trong chi tiết job, bấm "Lưu" mới giao); không gọi API.
 */
export function AssignQc2Dialog({
  job,
  onClose,
  onDone,
  onPick,
}: {
  job: Job
  onClose: () => void
  onDone?: () => void
  onPick?: (auditor: UserBrief) => void
}) {
  const { projectId: orgId } = useProject()
  const { data, isLoading } = useRequest(`candidates:${orgId}`, () => getCandidates(orgId))
  const blocked = new Set([job.annotator?.id, job.qc1_reviewer?.id])
  const options = (data?.qc2 ?? []).filter((c) => !blocked.has(c.user.id))
  const [auditor, setAuditor] = useState<number | null>(null)
  const [pending, setPending] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const chosen = auditor ?? options[0]?.user.id ?? null

  async function submit() {
    if (!chosen) return setError('Chọn người phụ trách QC2.')
    if (onPick) {
      const user = options.find((c) => c.user.id === chosen)?.user
      return user && onPick(user)
    }
    setPending(true)
    setError(null)
    try {
      await assignQc2(orgId, job.id, chosen)
      toast.success(`Đã giao QC2 cho ${job.code}`)
      onDone?.()
    } catch (e) {
      setError(getErrorMessage(e))
    } finally {
      setPending(false)
    }
  }

  return (
    <Modal
      title="Giao QC2"
      subtitle={`${job.code} · ${job.batch_name}`}
      onClose={onClose}
      footer={
        <>
          <CancelButton />
          <Button variant="primary" onClick={submit} disabled={pending || !chosen}>
            {onPick ? 'Chọn' : 'Giao QC2'}
          </Button>
        </>
      }>
      <div className="grid grid-cols-2 gap-4 border-b border-[#ECEBEC] pb-4">
        <div>
          <p className="mb-2 text-sm font-semibold text-[#6B6B6B]">Anno</p>
          {job.annotator ? (
            <span className="flex items-center gap-2">
              <Avatar name={job.annotator.full_name} />
              {job.annotator.full_name}
            </span>
          ) : (
            '—'
          )}
        </div>
        <div>
          <p className="mb-2 text-sm font-semibold text-[#6B6B6B]">QC1</p>
          {job.qc1_reviewer ? (
            <span className="flex items-center gap-2">
              <Avatar name={job.qc1_reviewer.full_name} />
              {job.qc1_reviewer.full_name}
            </span>
          ) : (
            '—'
          )}
        </div>
      </div>
      <p className="mb-3 mt-4 font-semibold">Người phụ trách QC2</p>
      {isLoading && <Loading />}
      {data && options.length === 0 && (
        <Notice tone="orange">Chưa có người QC2 phù hợp. Thêm vị trí QC2 ở Nhân sự tổ chức.</Notice>
      )}
      <div className="space-y-2.5">
        {options.map((c) => {
          const percent = c.target ? Math.round((c.today * 100) / c.target) : 0
          return (
            <button
              key={c.user.id}
              type="button"
              onClick={() => setAuditor(c.user.id)}
              className={cx(
                'flex w-full items-center gap-3 rounded-2xl border px-4 py-3 text-left',
                chosen === c.user.id ? 'border-[#1570EF] bg-[#EAF2FD]' : 'border-[#ECEBEC] hover:bg-[#FAFAFA]',
              )}>
              <span
                className={cx(
                  'flex size-5 shrink-0 items-center justify-center rounded-full border-2',
                  chosen === c.user.id ? 'border-[#1570EF]' : 'border-[#A3A3A3]',
                )}>
                {chosen === c.user.id && <span className="size-2.5 rounded-full bg-[#1570EF]" />}
              </span>
              <Avatar name={c.user.full_name} />
              <span className="min-w-0 flex-1">
                <span className="block font-semibold">{c.user.full_name}</span>
                <span className="block text-sm text-[#6B6B6B]">{c.team?.name ?? 'Chưa có team'}</span>
              </span>
              <span className="w-40 shrink-0 text-right">
                <span className="block text-sm text-[#6B6B6B]">Đang giữ {c.held} job</span>
                <span className="mt-1 flex items-center gap-2 text-sm">
                  <span className="shrink-0 font-semibold">
                    {c.today}/{c.target} job
                  </span>
                  <Progress value={percent} tone={percent >= 100 ? 'green' : 'blue'} />
                </span>
              </span>
            </button>
          )
        })}
      </div>
      {error && (
        <div className="mt-3">
          <Notice tone="pink">{error}</Notice>
        </div>
      )}
    </Modal>
  )
}

/** "Deliver N job": job đã duyệt → Đã bàn giao. Không hoàn tác. */
export function DeliverDialog({
  jobs,
  remaining,
  onClose,
  onDone,
}: {
  jobs: Job[]
  remaining: number
  onClose: () => void
  onDone: () => void
}) {
  const { projectId: orgId } = useProject()
  const [pending, setPending] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const tasks = [...new Set(jobs.map((j) => j.batch_name))]

  async function submit() {
    setPending(true)
    setError(null)
    try {
      await deliverJobs(
        orgId,
        jobs.map((j) => j.id),
      )
      toast.success(`Đã bàn giao ${jobs.length} job`)
      onDone()
    } catch (e) {
      setError(getErrorMessage(e))
    } finally {
      setPending(false)
    }
  }

  return (
    <Modal
      title={`Deliver ${jobs.length} job`}
      subtitle={`${tasks.join(', ')} · State completed · Stage acceptance`}
      onClose={onClose}
      footer={
        <>
          <CancelButton />
          <Button variant="primary" onClick={submit} disabled={pending}>
            Deliver {jobs.length} job
          </Button>
        </>
      }>
      <p className="mb-4 text-[15px] text-[#3D3D3D]">
        Job sẽ chuyển sang Đã bàn giao và tính vào tiến độ bàn giao khách. Không hoàn tác được.
      </p>
      <div className="max-h-[320px] overflow-y-auto rounded-2xl bg-[#F4F3F4] px-5 py-2">
        {jobs.map((job) => (
          <div key={job.id} className="flex items-center gap-4 border-b border-[#E3E2E3] py-3 last:border-0">
            <span className="w-20 font-bold">{job.code}</span>
            <span className="w-20 text-[#6B6B6B]">{job.frame_count} frame</span>
            <StateBadge state={job.cvat_state} />
            <span className="ml-auto">
              <JobPeople job={job} size="md" />
            </span>
          </div>
        ))}
      </div>
      <p className="mt-4 text-sm text-[#6B6B6B]">{remaining} job còn lại giữ nguyên State / Stage hiện tại.</p>
      {error && (
        <div className="mt-3">
          <Notice tone="pink">{error}</Notice>
        </div>
      )}
    </Modal>
  )
}
