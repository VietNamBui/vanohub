import { Plus, Trash01 } from '@untitledui/icons'
import { useState } from 'react'
import { getErrorMessage } from '../../shared/api/errors'
import { useRequest } from '../../shared/hooks/useRequest'
import { Badge, Button, CancelButton, Loading, Modal, Notice, Segmented } from '../../shared/ui/primitives'
import { useProject } from '../projects/projectContext'
import { listErrorCategories } from '../quality/api'
import { SEVERITY_LABELS } from '../quality/constants'
import type { ErrorCategory, ErrorVerdict, JobIssue, Severity } from '../quality/types'
import { rejectSample, type Qc2Audit, type Qc2Sample } from './api'
import {
  buildInitialQc2ReturnRows,
  buildQc2RejectErrors,
  createBlankQc2ReturnRow,
  patchCategoryOnRow,
  patchSeverityOnRow,
  type Qc2ReturnErrorRow,
} from './qc2ReturnHelpers'
import { toast } from '../../shared/ui/toast'

const LIMIT = 500

const VERDICT_OPTIONS: { value: ErrorVerdict; label: string }[] = [
  { value: 'fail', label: 'Lỗi (Fail)' },
  { value: 'edge', label: 'Cận biên (Edge)' },
]

/**
 * QC2 trả về một job mẫu cho Annotator sửa nhãn.
 * Ghi danh sách lỗi cấu trúc (frame mẫu, verdict Fail/Edge, thiếu đối tượng, CVAT Object ID, liên kết JobIssue)
 * khớp hợp đồng backend `AuditSampleViewSet.reject` và công thức `CL02`/`CL05`/`CL11`/`Edge %`.
 */
export default function Qc2ReturnDialog({
  audit,
  sample,
  initialIssues = [],
  onRemoveIssue,
  onClose,
  onDone,
}: {
  audit: Qc2Audit
  sample: Qc2Sample
  initialIssues?: JobIssue[]
  onRemoveIssue?: (issueId: number) => void
  onClose: () => void
  onDone: () => void
}) {
  const { projectId: orgId } = useProject()
  const categoriesReq = useRequest(`error-cats:qc2:${orgId}`, () => listErrorCategories(orgId, 'qc2'))

  if (categoriesReq.isLoading && !categoriesReq.data) {
    return (
      <Modal
        title={`Trả về ${sample.job.code}`}
        width="max-w-[640px]"
        onClose={onClose}
        subtitle={`Audit ${audit.batch_name} · Anno ${sample.job.annotator?.full_name ?? '—'} · QC1 ${sample.job.qc1_reviewer?.full_name ?? '—'}`}
        footer={<CancelButton />}
      >
        <Loading />
      </Modal>
    )
  }

  return (
    <Qc2ReturnForm
      key={sample.id}
      orgId={orgId}
      audit={audit}
      sample={sample}
      categories={categoriesReq.data ?? []}
      initialIssues={initialIssues}
      onRemoveIssue={onRemoveIssue}
      onClose={onClose}
      onDone={onDone}
    />
  )
}

function Qc2ReturnForm({
  orgId,
  audit,
  sample,
  categories,
  initialIssues,
  onRemoveIssue,
  onClose,
  onDone,
}: {
  orgId: number
  audit: Qc2Audit
  sample: Qc2Sample
  categories: ErrorCategory[]
  initialIssues: JobIssue[]
  onRemoveIssue?: (issueId: number) => void
  onClose: () => void
  onDone: () => void
}) {
  const marks = Object.entries(sample.frame_marks ?? {}).filter(([, m]) => m.state === 'error')
  const [reworkScope, setReworkScope] = useState<'partial' | 'full'>('partial')
  const [rows, setRows] = useState<Qc2ReturnErrorRow[]>(() =>
    buildInitialQc2ReturnRows(sample, categories, initialIssues),
  )
  const [reason, setReason] = useState(() => {
    if (initialIssues.length > 0) {
      return initialIssues
        .map((i) => `Frame #${i.frame_number} · Issue #${i.cvat_issue_id}: ${i.message}`)
        .join('\n')
        .slice(0, LIMIT)
    }
    return marks
      .map(([f, m]) => `Frame #${f}: ${m.note || m.category_name}`)
      .join('\n')
      .slice(0, LIMIT)
  })
  const [pending, setPending] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const patchRow = (key: number, change: Partial<Qc2ReturnErrorRow>) =>
    setRows((prev) => prev.map((r) => (r.key === key ? { ...r, ...change } : r)))

  const removeRow = (row: Qc2ReturnErrorRow) => {
    setRows((prev) => prev.filter((r) => r.key !== row.key))
    if (row.job_issue != null) {
      onRemoveIssue?.(row.job_issue)
    }
  }

  const addRow = () =>
    setRows((prev) => [...prev, createBlankQc2ReturnRow(Math.max(0, ...prev.map((r) => r.key)) + 1, sample.frames)])

  const built = buildQc2RejectErrors(rows, sample.frames, reason)
  const ready = built.valid && Boolean(reason.trim())

  async function submit() {
    if (!reason.trim()) {
      setError('Vui lòng nhập lý do trả về.')
      return
    }
    const check = buildQc2RejectErrors(rows, sample.frames, reason)
    if (!check.valid) {
      setError(check.message)
      return
    }
    setPending(true)
    setError(null)
    try {
      await rejectSample(orgId, sample.id, {
        errors: check.errors,
        comment: reason.trim(),
        to: 'anno',
        rework_scope: reworkScope,
      })
      toast.success(`Đã trả về ${sample.job.code}`, 'Đã gửi về Annotator sửa nhãn.')
      onDone()
    } catch (e) {
      setError(getErrorMessage(e))
      setPending(false)
    }
  }

  return (
    <Modal
      title={`Trả về ${sample.job.code}`}
      width="max-w-[680px]"
      onClose={onClose}
      subtitle={`Audit ${audit.batch_name} · Anno ${sample.job.annotator?.full_name ?? '—'} · QC1 ${sample.job.qc1_reviewer?.full_name ?? '—'}`}
      footer={
        <>
          <CancelButton />
          <Button variant="danger" onClick={submit} disabled={pending || !ready}>
            Trả về
          </Button>
        </>
      }
    >
      <div className="space-y-5">
        <div>
          <p className="mb-2 text-sm font-semibold">Phạm vi sửa nhãn (Annotator)</p>
          <Segmented<'partial' | 'full'>
            value={reworkScope}
            onChange={setReworkScope}
            options={[
              { value: 'partial', label: 'Sửa cục bộ' },
              { value: 'full', label: 'Làm lại toàn bộ' },
            ]}
          />
          <p className="mt-2 text-xs text-[#6B6B6B]">
            Job trả về cho Annotator sửa nhãn, đi qua QC1 kiểm lại rồi quay về đợt audit này.
          </p>
        </div>

        <div className="space-y-3">
          <div className="flex items-center justify-between gap-2">
            <div>
              <p className="text-sm font-semibold">Danh sách lỗi cấu trúc (CL02 / CL05 / CL11 / Edge)</p>
              <p className="text-xs text-[#6B6B6B]">
                Chọn đúng frame mẫu QC2; lỗi cận biên chọn Edge, lỗi thiếu cuboid đánh dấu Thiếu đối tượng.
              </p>
            </div>
            <Button size="sm" icon={<Plus className="size-3.5" />} onClick={addRow}>
              Thêm lỗi
            </Button>
          </div>

          {categories.length === 0 && (
            <Notice tone="orange">Chưa có danh mục lỗi cho QC2 — cần cấu hình trước khi trả về.</Notice>
          )}

          {rows.map((row, idx) => (
            <div key={row.key} className="space-y-3 rounded-2xl border border-[#ECEBEC] bg-[#FAFAFA] p-3.5">
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <span className="text-xs font-semibold text-[#525252]">Lỗi {idx + 1}</span>
                  {row.cvat_issue_id != null && <Badge tone="purple">Issue #{row.cvat_issue_id}</Badge>}
                </div>
                {rows.length > 1 && (
                  <button
                    type="button"
                    aria-label={`Xoá lỗi ${idx + 1}`}
                    onClick={() => removeRow(row)}
                    className="inline-flex size-7 items-center justify-center rounded-lg text-[#6B6B6B] hover:bg-[#EFEFEF] hover:text-[#C11574]"
                  >
                    <Trash01 className="size-4" />
                  </button>
                )}
              </div>

              <div className="grid gap-2.5 sm:grid-cols-2">
                <label className="block text-xs font-medium text-[#525252]">
                  <span>Danh mục lỗi *</span>
                  <select
                    value={row.category ?? ''}
                    onChange={(e) => {
                      const val = e.target.value ? Number(e.target.value) : null
                      patchRow(row.key, patchCategoryOnRow(row, val, categories))
                    }}
                    className="mt-1 h-9 w-full rounded-xl border border-[#E3E2E3] bg-white px-3 text-sm text-[#141414] outline-none focus:border-[#1570EF]"
                  >
                    <option value="">Chọn danh mục lỗi…</option>
                    {categories.map((c) => (
                      <option key={c.id} value={c.id}>
                        {c.code ? `${c.code} · ${c.name}` : c.name}
                      </option>
                    ))}
                  </select>
                </label>

                <label className="block text-xs font-medium text-[#525252]">
                  <span>Mức độ</span>
                  <select
                    value={row.severity ?? ''}
                    onChange={(e) => patchRow(row.key, patchSeverityOnRow((e.target.value || null) as Severity | null))}
                    className="mt-1 h-9 w-full rounded-xl border border-[#E3E2E3] bg-white px-3 text-sm text-[#141414] outline-none focus:border-[#1570EF]"
                  >
                    <option value="">Theo danh mục lỗi</option>
                    {(Object.keys(SEVERITY_LABELS) as Severity[]).map((sev) => (
                      <option key={sev} value={sev}>
                        {SEVERITY_LABELS[sev]}
                      </option>
                    ))}
                  </select>
                </label>
              </div>

              <div className="grid gap-2.5 sm:grid-cols-3">
                <label className="block text-xs font-medium text-[#525252]">
                  <span>Frame mẫu {sample.frames.length > 0 ? '*' : ''}</span>
                  {sample.frames.length > 0 ? (
                    <select
                      value={row.frame_number}
                      disabled={row.job_issue != null}
                      onChange={(e) => patchRow(row.key, { frame_number: e.target.value })}
                      className="mt-1 h-9 w-full rounded-xl border border-[#E3E2E3] bg-white px-3 text-sm text-[#141414] outline-none focus:border-[#1570EF] disabled:bg-[#F1F0F1]"
                    >
                      {sample.frames.map((frame) => (
                        <option key={frame} value={String(frame)}>
                          Frame #{frame}
                        </option>
                      ))}
                    </select>
                  ) : (
                    <input
                      type="text"
                      disabled
                      value="Không có frame mẫu"
                      className="mt-1 h-9 w-full rounded-xl border border-[#E3E2E3] bg-[#F1F0F1] px-3 text-sm text-[#6B6B6B]"
                    />
                  )}
                </label>

                <label className="block text-xs font-medium text-[#525252]">
                  <span>Kết luận (Verdict)</span>
                  <select
                    value={row.is_missing_object ? 'fail' : row.verdict}
                    disabled={row.is_missing_object}
                    onChange={(e) => patchRow(row.key, { verdict: e.target.value as ErrorVerdict })}
                    className="mt-1 h-9 w-full rounded-xl border border-[#E3E2E3] bg-white px-3 text-sm text-[#141414] outline-none focus:border-[#1570EF] disabled:bg-[#F1F0F1]"
                  >
                    {VERDICT_OPTIONS.map((opt) => (
                      <option key={opt.value} value={opt.value}>
                        {opt.label}
                      </option>
                    ))}
                  </select>
                </label>

                <label className="block text-xs font-medium text-[#525252]">
                  <span>CVAT Object ID</span>
                  <input
                    type="text"
                    inputMode="numeric"
                    disabled={row.is_missing_object || row.bound_object_locked}
                    placeholder={row.is_missing_object ? 'Không áp dụng' : 'VD: 42'}
                    value={row.cvat_object_id}
                    onChange={(e) => patchRow(row.key, { cvat_object_id: e.target.value })}
                    className="mt-1 h-9 w-full rounded-xl border border-[#E3E2E3] bg-white px-3 text-sm text-[#141414] outline-none focus:border-[#1570EF] disabled:bg-[#F1F0F1]"
                  />
                </label>
              </div>

              <div className="flex flex-wrap items-center justify-between gap-3">
                <label className="inline-flex items-center gap-2 text-xs text-[#3D3D3D]">
                  <input
                    type="checkbox"
                    checked={row.is_missing_object}
                    disabled={row.bound_object_locked || row.missing_object_locked}
                    onChange={(e) => {
                      const checked = e.target.checked
                      patchRow(
                        row.key,
                        checked
                          ? { is_missing_object: true, cvat_object_id: '', verdict: 'fail' }
                          : { is_missing_object: false },
                      )
                    }}
                    className="size-4 rounded border-[#D4D4D4] text-[#1570EF]"
                  />
                  <span>
                    {row.missing_object_locked
                      ? 'Thiếu đối tượng (EXI-MISS — tự chốt Fail)'
                      : 'Thiếu đối tượng (False Negative — tự chốt Fail)'}
                  </span>
                </label>
                <input
                  type="text"
                  placeholder="Vị trí (tuỳ chọn, VD: góc trái)"
                  value={row.location}
                  onChange={(e) => patchRow(row.key, { location: e.target.value.slice(0, 120) })}
                  className="h-8 min-w-[200px] flex-1 rounded-xl border border-[#E3E2E3] bg-white px-3 text-xs text-[#141414] outline-none focus:border-[#1570EF]"
                />
              </div>

              <input
                type="text"
                placeholder="Mô tả lỗi cụ thể (để trống sẽ dùng Lý do chung)"
                value={row.description}
                onChange={(e) => patchRow(row.key, { description: e.target.value })}
                className="h-8 w-full rounded-xl border border-[#E3E2E3] bg-white px-3 text-xs text-[#141414] outline-none focus:border-[#1570EF]"
              />
            </div>
          ))}
        </div>

        <div>
          <p className="mb-2 text-sm font-semibold">
            Lý do chung<span className="text-[#C11574]">*</span>
          </p>
          <div className="relative">
            <textarea
              value={reason}
              onChange={(e) => setReason(e.target.value.slice(0, LIMIT))}
              rows={3}
              placeholder="Frame nào sai, sai thế nào"
              className="w-full rounded-2xl border border-[#E3E2E3] px-4 py-3 pb-7 text-sm outline-none focus:border-[#1570EF]"
            />
            <span className="absolute bottom-3 right-4 text-xs text-[#A3A3A3]">
              {reason.length}/{LIMIT}
            </span>
          </div>
          <p className="mt-1 text-xs text-[#6B6B6B]">Ghi chú hiện cho người nhận và PM trong lịch sử job.</p>
        </div>

        {!built.valid && !error && <p className="text-xs text-[#B54708]">{built.message}</p>}
        {error && <Notice tone="pink">{error}</Notice>}
      </div>
    </Modal>
  )
}
