import { useState } from 'react'
import { getErrorMessage } from '../../shared/api/errors'
import { useRequest } from '../../shared/hooks/useRequest'
import { Button, CancelButton, Modal, Notice, Segmented } from '../../shared/ui/primitives'
import { cx } from '../../utils/cx'
import { useProject } from '../projects/projectContext'
import { listErrorCategories } from '../quality/api'
import { rejectSample, type Qc2Audit, type Qc2Sample } from './api'
import { toast } from '../../shared/ui/toast'

const LIMIT = 500

/**
 * QC2 trả về một job mẫu: cho QC1 kiểm lại hoặc cho Anno sửa nhãn. Danh mục lỗi (chọn nhiều) và lý do được
 * điền sẵn từ các frame đã đánh dấu "Có lỗi". Ghi chú hiện cho người nhận và PM trong lịch sử job.
 */
export default function Qc2ReturnDialog({
  audit,
  sample,
  onClose,
  onDone,
}: {
  audit: Qc2Audit
  sample: Qc2Sample
  onClose: () => void
  onDone: () => void
}) {
  const { projectId: orgId } = useProject()
  const categories = useRequest(`error-cats:qc2:${orgId}`, () => listErrorCategories(orgId, 'qc2')).data ?? []
  const marks = Object.entries(sample.frame_marks ?? {}).filter(([, m]) => m.state === 'error')
  const [to, setTo] = useState<'qc1' | 'anno'>('anno')
  const [picked, setPicked] = useState<number[]>(() => [
    ...new Set(marks.map(([, m]) => m.category).filter((c): c is number => c !== null)),
  ])
  const [reason, setReason] = useState(() =>
    marks.map(([f, m]) => `Frame #${f}: ${m.note || m.category_name}`).join('\n'),
  )
  const [pending, setPending] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const ready = picked.length > 0 && reason.trim()

  async function submit() {
    if (!ready) return
    setPending(true)
    setError(null)
    // Mỗi danh mục một lỗi; vị trí = các frame đã đánh dấu đúng danh mục đó.
    const errors = picked.map((category) => ({
      category,
      location: marks
        .filter(([, m]) => m.category === category)
        .map(([f]) => `#${f}`)
        .join(', ')
        .slice(0, 120),
      description: reason.trim(),
    }))
    try {
      await rejectSample(orgId, sample.id, { errors, comment: reason.trim(), to })
      toast.success(`Đã trả về ${sample.job.code}`, to === 'qc1' ? 'QC1 kiểm lại.' : 'Anno sửa nhãn.')
      onDone()
    } catch (e) {
      setError(getErrorMessage(e))
      setPending(false)
    }
  }

  return (
    <Modal
      title={`Trả về ${sample.job.code}`}
      width="max-w-[560px]"
      onClose={onClose}
      subtitle={`Audit ${audit.batch_name} · Anno ${sample.job.annotator?.full_name ?? '—'} · QC1 ${sample.job.qc1_reviewer?.full_name ?? '—'}`}
      footer={
        <>
          <CancelButton />
          <Button variant="danger" onClick={submit} disabled={pending || !ready}>
            Trả về
          </Button>
        </>
      }>
      <div className="space-y-5">
        <div>
          <p className="mb-2 text-sm font-semibold">
            Trả về cho<span className="text-[#C11574]">*</span>
          </p>
          <Segmented<'qc1' | 'anno'>
            value={to}
            onChange={setTo}
            options={[
              { value: 'qc1', label: 'QC1 — kiểm lại' },
              { value: 'anno', label: 'Anno — sửa nhãn' },
            ]}
          />
          <p className="mt-2 text-xs text-[#6B6B6B]">
            {to === 'anno'
              ? 'Anno sửa xong, job đi lại QC1 rồi quay về audit này.'
              : 'QC1 kiểm lại job (không cần Anno sửa), xong quay về audit này.'}
          </p>
        </div>
        <div>
          <p className="mb-2 flex justify-between text-sm">
            <b>Danh mục lỗi</b>
            <span className="text-[#6B6B6B]">Chọn ít nhất 1</span>
          </p>
          <div className="flex flex-wrap gap-2">
            {categories.map((c) => {
              const on = picked.includes(c.id)
              return (
                <button
                  key={c.id}
                  type="button"
                  aria-pressed={on}
                  onClick={() => setPicked(on ? picked.filter((x) => x !== c.id) : [...picked, c.id])}
                  className={cx(
                    'rounded-full px-3 py-1.5 text-sm font-medium transition-colors',
                    on ? 'bg-[#EAF2FD] text-[#1570EF]' : 'bg-[#EFEFEF] text-[#525252] hover:bg-[#E5E4E5]',
                  )}>
                  {c.name}
                </button>
              )
            })}
            {categories.length === 0 && <span className="text-sm text-[#6B6B6B]">Chưa có danh mục lỗi cho QC2.</span>}
          </div>
        </div>
        <div>
          <p className="mb-2 text-sm font-semibold">
            Lý do<span className="text-[#C11574]">*</span>
          </p>
          <div className="relative">
            <textarea
              value={reason}
              onChange={(e) => setReason(e.target.value.slice(0, LIMIT))}
              rows={4}
              placeholder="Frame nào sai, sai thế nào"
              className="w-full rounded-2xl border border-[#E3E2E3] px-4 py-3 pb-7 text-sm outline-none focus:border-[#1570EF]"
            />
            <span className="absolute bottom-3 right-4 text-xs text-[#A3A3A3]">
              {reason.length}/{LIMIT}
            </span>
          </div>
          <p className="mt-1 text-xs text-[#6B6B6B]">Ghi chú hiện cho người nhận và PM trong lịch sử job.</p>
        </div>
        {error && <Notice tone="pink">{error}</Notice>}
      </div>
    </Modal>
  )
}
