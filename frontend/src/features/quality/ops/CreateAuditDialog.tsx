import { useState } from 'react'
import { getErrorMessage } from '../../../shared/api/errors'
import { useRequest } from '../../../shared/hooks/useRequest'
import {
  Button,
  CancelButton,
  Checkbox,
  Field,
  Input,
  Modal,
  Notice,
  Segmented,
  Select,
} from '../../../shared/ui/primitives'
import { getCandidates, listDataProjects, listDataTasks, listQc2Queue } from '../../data/api'
import { getSettings } from '../../projects/api'
import { useProject } from '../../projects/projectContext'
import { createAudit } from './api'
import { toast } from '../../../shared/ui/toast'

/**
 * "Tạo audit".
 * - Task: mọi job của task vào Chờ QC2 (đang chờ và về sau) tự giao cho QC2 đã chọn.
 * - Job: chọn các job đang Chờ QC2 → giao ngay.
 */
export default function CreateAuditDialog({ onClose, onDone }: { onClose: () => void; onDone: () => void }) {
  const { projectId: orgId, project } = useProject()
  const tasks = useRequest(`data-tasks:${orgId}`, () => listDataTasks(orgId)).data ?? []
  const projects = useRequest(`data-projects:${orgId}`, () => listDataProjects(orgId)).data ?? []
  const queue = useRequest(`qc2-queue:${orgId}`, () => listQc2Queue(orgId)).data ?? []
  const settings = useRequest(`settings:${orgId}`, () => getSettings(orgId)).data
  const candidates = useRequest(`candidates:${orgId}`, () => getCandidates(orgId)).data
  const [scope, setScope] = useState<'task' | 'job'>('task')
  const [picked, setPicked] = useState<number[]>([])
  const [rate, setRate] = useState<string | null>(null)
  const [auditor, setAuditor] = useState('')
  const [pending, setPending] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const firstTask = tasks.find((t) => picked.includes(t.id))
  const override = firstTask ? projects.find((p) => p.id === firstTask.dataset)?.sampling_rate_override : null
  const rateValue = rate ?? String(override ?? settings?.sampling_rate ?? 20)
  const qc2 = candidates?.qc2 ?? []
  const items =
    scope === 'task'
      ? tasks.filter((t) => t.status !== 'delivered').map((t) => ({ id: t.id, label: t.name, right: t.dataset_name }))
      : queue.map((j) => ({ id: j.id, label: j.code, right: j.batch_name }))

  async function submit() {
    const r = Number(rateValue)
    if (picked.length === 0) return setError(scope === 'task' ? 'Chọn ít nhất một task.' : 'Chọn ít nhất một job.')
    if (!(r >= 10 && r <= 100)) return setError('% frame từ 10 đến 100.')
    const who = Number(auditor || qc2[0]?.user.id)
    if (!who) return setError('Chọn QC2 phụ trách.')
    setPending(true)
    setError(null)
    try {
      await createAudit(orgId, { scope, [scope === 'task' ? 'tasks' : 'jobs']: picked, rate: r, auditor: who })
      toast.success('Đã tạo audit')
      onDone()
    } catch (e) {
      setError(getErrorMessage(e))
    } finally {
      setPending(false)
    }
  }

  return (
    <Modal
      title="Tạo audit"
      onClose={onClose}
      footer={
        <>
          <CancelButton />
          <Button variant="primary" onClick={submit} disabled={pending}>
            Tạo audit
          </Button>
        </>
      }>
      <div className="space-y-5">
        <Field label="Organization">
          <Input value={project.name} readOnly />
        </Field>
        <div>
          <span className="mb-1.5 block text-sm font-semibold">Phạm vi</span>
          <Segmented
            value={scope}
            onChange={(s) => {
              setScope(s)
              setPicked([])
            }}
            options={[
              { value: 'job', label: 'Job' },
              { value: 'task', label: 'Task' },
            ]}
          />
        </div>
        <div>
          <span className="mb-1.5 block text-sm font-semibold">
            {scope === 'task' ? 'Task cần audit' : 'Job đang chờ QC2'}
          </span>
          <div className="max-h-52 overflow-y-auto rounded-2xl border border-[#E3E2E3] px-4">
            {items.length === 0 && (
              <p className="py-4 text-sm text-[#6B6B6B]">
                {scope === 'task' ? 'Chưa có task.' : 'Không có job đang Chờ QC2.'}
              </p>
            )}
            {items.map((item) => (
              <div
                key={item.id}
                className="flex items-center justify-between border-b border-[#F1F0F1] py-2.5 last:border-0">
                <Checkbox
                  label={<span className="text-[15px]">{item.label}</span>}
                  checked={picked.includes(item.id)}
                  onChange={(on) => setPicked(on ? [...picked, item.id] : picked.filter((x) => x !== item.id))}
                />
                <span className="text-sm text-[#6B6B6B]">{item.right}</span>
              </div>
            ))}
          </div>
          {scope === 'task' && (
            <p className="mt-1.5 text-xs text-[#6B6B6B]">Mọi job của task khi qua QC1 sẽ tự giao cho QC2 này.</p>
          )}
        </div>
        <div className="flex items-end gap-3">
          <Field label="% frame" className="w-36">
            <Input type="number" min={10} max={100} value={rateValue} onChange={(e) => setRate(e.target.value)} />
          </Field>
          <p className="pb-3 text-sm text-[#6B6B6B]">Từ 10 đến 100% frame mỗi Job.</p>
        </div>
        <Field label="QC2 phụ trách">
          <Select value={auditor} onChange={(e) => setAuditor(e.target.value)}>
            {qc2.map((c) => (
              <option key={c.user.id} value={c.user.id}>
                {c.user.full_name}
                {c.team ? ` · ${c.team.name}` : ''}
              </option>
            ))}
          </Select>
        </Field>
        {error && <Notice tone="pink">{error}</Notice>}
      </div>
    </Modal>
  )
}
