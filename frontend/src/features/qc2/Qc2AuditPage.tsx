import { ChevronLeft, Cube01, LinkExternal01 } from '@untitledui/icons'
import { useState } from 'react'
import { useNavigate, useParams, useSearchParams } from 'react-router'
import { getErrorMessage } from '../../shared/api/errors'
import { useRequest } from '../../shared/hooks/useRequest'
import { dayMonth, formatNumber } from '../../shared/ui/format'
import {
  Badge,
  Button,
  CancelButton,
  Card,
  ErrorBox,
  Loading,
  Modal,
  Notice,
  PageHeader,
} from '../../shared/ui/primitives'
import { Legend } from '../../shared/ui/widgets'
import { cx } from '../../utils/cx'
import { IssueMetaBadges, JobIssuesControl } from '../anno/components'
import { resolveIssueDisplay } from '../anno/issueEnvelope'
import { useObjectUnit } from '../anno/useObjectUnit'
import { listErrorRules } from '../config/api'
import { SyncCvatJobsButton } from '../data/components'
import { resolveJobIssue } from '../jobs/api'
import type { JobIssue } from '../jobs/types'
import { useProject } from '../projects/projectContext'
import { getAudit, listAuditSamples, markFrame, startSample, type Qc2Audit, type Qc2Sample } from './api'
import { AuditStatusBadge } from './Qc2AuditsPage'

const frameUrl = (sample: Qc2Sample, frame: number) =>
  sample.job.cvat_url ? `${sample.job.cvat_url}?frame=${frame}` : null

/**
 * Trang chấm một đợt audit (QC2): tiến độ, danh sách job mẫu của mình, lưới frame mẫu của job đang chọn.
 * Bấm từng frame → mở trên CVAT, đánh dấu "Không lỗi" / "Có lỗi" (kèm danh mục). Kết luận làm trên CVAT
 * (Đạt = chuyển state "completed", Trả về = "rejected"); trang tự tải lại ngầm để thấy kết quả.
 */
export default function Qc2AuditPage() {
  const { projectId: orgId } = useProject()
  const auditId = Number(useParams().auditId)
  const navigate = useNavigate()
  const [params, setParams] = useSearchParams()
  const audit = useRequest(`qc2-audit:${orgId}:${auditId}`, () => getAudit(orgId, auditId), { refreshMs: 30_000 })
  const samples = useRequest(`qc2-samples:${orgId}:${auditId}`, () => listAuditSamples(orgId, auditId), {
    refreshMs: 30_000,
  })
  const [override, setOverride] = useState<{ base: Qc2Sample[] | null; sample: Qc2Sample } | null>(null)

  if ((audit.isLoading && !audit.data) || (samples.isLoading && !samples.data)) return <Loading />
  if (audit.error != null || !audit.data)
    return <ErrorBox message={getErrorMessage(audit.error)} onRetry={audit.retry} />
  const a = audit.data
  const activeOverride = override && override.base === samples.data ? override.sample : null
  const list = (samples.data ?? []).map((s) => (activeOverride && s.id === activeOverride.id ? activeOverride : s))
  const chosenId = Number(params.get('sample')) || list.find((s) => s.result === 'pending')?.id || list[0]?.id
  const chosen = list.find((s) => s.id === chosenId)
  const judged = a.passed + a.rejected

  return (
    <>
      <PageHeader
        title={`${a.batch_name} · ${a.sampling_rate}% frame`}
        subtitle={`${a.dataset_name} · phạm vi ${a.scope === 'task' ? 'Task' : 'Job'}${a.deadline ? ` · hạn ${dayMonth(a.deadline)}` : ''}`}
        actions={
          <>
            <AuditStatusBadge audit={a} />
            <SyncCvatJobsButton
              onSynced={() => {
                audit.retry()
                samples.retry()
              }}
            />
            <Button icon={<ChevronLeft className="size-4" />} onClick={() => navigate(`/projects/${orgId}/qc2/audits`)}>
              Danh sách audit
            </Button>
          </>
        }
      />
      <div className="space-y-3">
        <section className="rounded-2xl border border-[#ECEBEC] bg-white px-5 py-4">
          <div className="mb-3 flex flex-wrap items-center justify-between gap-3 text-sm">
            <span>
              <b>Tiến độ chấm</b>{' '}
              <span className="ml-2 text-[#6B6B6B]">
                {judged}/{a.sample_count} job mẫu
              </span>
            </span>
            <span className="flex flex-wrap items-center gap-4 text-[#6B6B6B]">
              {a.status === 'in_progress' && <span>Audit tự đóng khi chấm xong</span>}
              <Legend color="rounded-full bg-[#17B26A]">Đạt {a.passed}</Legend>
              <Legend color="rounded-full bg-[#C11574]">Trả về {a.rejected}</Legend>
              <Legend color="rounded-full bg-[#A3A3A3]">Chưa chấm {a.pending}</Legend>
            </span>
          </div>
          <div className="flex h-2 overflow-hidden rounded-full bg-[#ECEBEC]">
            <div
              className="bg-[#17B26A] transition-all"
              style={{ width: `${(a.passed / Math.max(a.sample_count, 1)) * 100}%` }}
            />
            <div
              className="bg-[#C11574] transition-all"
              style={{ width: `${(a.rejected / Math.max(a.sample_count, 1)) * 100}%` }}
            />
          </div>
        </section>

        <div className="grid items-start gap-3 lg:grid-cols-[minmax(0,380px)_minmax(0,1fr)]">
          <Card title="Job mẫu" extra={`${list.length} job`}>
            <ul className="space-y-2.5">
              {list.length === 0 && (
                <li className="py-6 text-center text-sm text-[#6B6B6B]">
                  Bạn chưa được giao job mẫu nào trong đợt này.
                </li>
              )}
              {list.map((s) => (
                <li key={s.id}>
                  <button
                    type="button"
                    onClick={() => setParams({ sample: String(s.id) }, { replace: true })}
                    className={cx(
                      'w-full rounded-2xl border px-4 py-3 text-left transition-colors',
                      s.id === chosen?.id ? 'border-[#1570EF] bg-[#EAF2FD]' : 'border-[#ECEBEC] hover:bg-[#FAFAFA]',
                    )}>
                    <span className="flex items-center justify-between gap-2">
                      <span>
                        <b className={cx(s.id === chosen?.id && 'text-[#1570EF]')}>{s.job.code}</b>
                        <span className="ml-2 text-xs text-[#6B6B6B]">
                          frame {s.job.cvat_start_frame}–{s.job.cvat_start_frame + Math.max(s.job.frame_count - 1, 0)}
                        </span>
                      </span>
                      <ResultBadge result={s.result} />
                    </span>
                    <span className="mt-1 block truncate text-xs text-[#6B6B6B]">
                      Anno {s.job.annotator?.full_name ?? '—'} · QC1 {s.job.qc1_reviewer?.full_name ?? '—'}
                    </span>
                  </button>
                </li>
              ))}
            </ul>
            <p className="mt-4 text-xs text-[#6B6B6B]">
              Luồng chuẩn <b>Anno → QC1 → QC2</b>: phát hiện lỗi ở bất kỳ frame mẫu nào sẽ từ chối (Reject) cả job và
              trả thẳng về cho Annotator sửa lại.
            </p>
          </Card>
          {chosen ? (
            <SamplePanel
              key={chosen.id}
              audit={a}
              sample={chosen}
              onSample={(s) => {
                setOverride({ base: samples.data, sample: s })
                samples.retry()
              }}
            />
          ) : (
            <Card>
              <p className="py-10 text-center text-sm text-[#6B6B6B]">Chọn một job mẫu để chấm.</p>
            </Card>
          )}
        </div>
      </div>
    </>
  )
}

function ResultBadge({ result }: { result: Qc2Sample['result'] }) {
  if (result === 'pass') return <Badge tone="green">Đạt</Badge>
  if (result === 'reject') return <Badge tone="pink">Trả về</Badge>
  return <Badge tone="gray">Chưa chấm</Badge>
}

function SamplePanel({
  audit,
  sample,
  onSample,
}: {
  audit: Qc2Audit
  sample: Qc2Sample
  onSample: (s: Qc2Sample) => void
}) {
  const { projectId: orgId } = useProject()
  const unit = useObjectUnit().toLowerCase()
  const [frame, setFrame] = useState<number | null>(null)
  const marks = sample.frame_marks ?? {}
  const viewed = sample.frames.filter((f) => marks[String(f)]).length
  const errors = sample.frames.filter((f) => marks[String(f)]?.state === 'error')
  const open =
    sample.result === 'pending' && sample.audit_status === 'in_progress' && sample.job.status === 'pending_qc2'
  const firstUnseen = sample.frames.find((f) => !marks[String(f)])

  return (
    <section className="flex flex-col rounded-2xl border border-[#ECEBEC] bg-white p-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="text-xl font-bold">Frame mẫu · {sample.job.code}</h2>
          <p className="text-sm text-[#6B6B6B]">
            {sample.frames.length}/{sample.job.frame_count} frame ({audit.sampling_rate}%)
            {sample.job.object_count ? ` · ${formatNumber(sample.job.object_count)} ${unit}` : ''}
            {sample.job.qc1_reviewer ? ` · QC1 ${sample.job.qc1_reviewer.full_name} đã kiểm` : ''}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <JobIssuesControl
            key={sample.job.id}
            code={sample.job.code}
            issues={sample.job.issues}
            cvatUrl={sample.job.cvat_url}
            emptyLabel="Issue QC: không có"
            onOpenCvat={() => {
              if (open) startSample(orgId, sample.id).catch(() => {})
            }}
            onToggleResolve={
              open
                ? async (issue: JobIssue, nextResolved: boolean) => {
                    const updated = await resolveJobIssue(orgId, sample.job.id, issue.id, nextResolved)
                    onSample({
                      ...sample,
                      job: {
                        ...sample.job,
                        issues: (sample.job.issues ?? []).map((item) => (item.id === updated.id ? updated : item)),
                      },
                    })
                  }
                : undefined
            }
          />
          {sample.job.cvat_url && (
            <a
              href={frameUrl(sample, firstUnseen ?? sample.frames[0]) ?? undefined}
              target="_blank"
              rel="noreferrer"
              onClick={() => {
                if (open) startSample(orgId, sample.id).catch(() => {})
              }}
              className="inline-flex h-10 items-center gap-2 rounded-full border border-[#E3E2E3] px-4 text-sm font-medium text-[#141414]! hover:bg-[#F7F7F7]">
              <LinkExternal01 className="size-4" />
              Mở CVAT
            </a>
          )}
        </div>
      </div>

      <div className="mt-5 border-t border-[#ECEBEC] pt-4">
        <p className="mb-2 text-sm text-[#6B6B6B]">
          Đã xem{' '}
          <b className="text-[#141414]">
            {viewed}/{sample.frames.length} frame · {errors.length} có lỗi
          </b>
        </p>
        <div className="h-1.5 rounded-full bg-[#ECEBEC]">
          <div
            className="h-full rounded-full bg-[#1570EF] transition-all"
            style={{ width: `${(viewed / Math.max(sample.frames.length, 1)) * 100}%` }}
          />
        </div>
      </div>

      <div className="mt-4 grid grid-cols-2 gap-3 sm:grid-cols-3 xl:grid-cols-4">
        {sample.frames.map((f) => {
          const mark = marks[String(f)]
          return (
            <button
              key={f}
              type="button"
              onClick={() => setFrame(f)}
              className={cx(
                'rounded-2xl border p-3 text-left transition-colors',
                mark?.state === 'error'
                  ? 'border-[#DD2590] bg-[#FDEAF4]'
                  : 'border-[#ECEBEC] bg-[#F7F6F7] hover:bg-[#F1F0F1]',
              )}>
              <Cube01 className={cx('size-5', mark?.state === 'error' ? 'text-[#DD2590]' : 'text-[#525252]')} />
              <b className="mt-2 block text-xl">#{f}</b>
              {mark?.state === 'error' ? (
                <span className="text-xs font-semibold text-[#C11574]">Có lỗi</span>
              ) : mark ? (
                <Badge tone="green">Đã xem</Badge>
              ) : (
                <Badge tone="gray">Chưa xem</Badge>
              )}
            </button>
          )
        })}
      </div>

      {errors.length > 0 && (
        <div className="mt-5">
          <p className="mb-1 text-sm font-semibold">Lỗi đã ghi ở frame mẫu</p>
          <ul className="space-y-0.5 text-sm text-[#C11574]">
            {errors.map((f) => (
              <li key={f}>
                #{f} · {marks[String(f)].category_name}
                {marks[String(f)].note ? ` — ${marks[String(f)].note}` : ''}
              </li>
            ))}
          </ul>
        </div>
      )}
      {sample.result !== 'pending' && (
        <div className="mt-5">
          <Notice tone={sample.result === 'pass' ? 'blue' : 'pink'}>
            {sample.result === 'pass'
              ? 'Đã chấm: Đạt mẫu.'
              : `Đã trả về${sample.comment ? `: ${sample.comment}` : '.'}`}
          </Notice>
        </div>
      )}

      {open && (
        // Kết luận làm trên CVAT: Đạt = chuyển state "completed" (acceptance), Trả về = "rejected"; VanoHub tự đồng bộ.
        <p className="mt-6 border-t border-[#ECEBEC] pt-4 text-xs text-[#6B6B6B]">
          {viewed < sample.frames.length
            ? `Còn ${sample.frames.length - viewed} frame chưa xem — nên xem hết trước khi kết luận.`
            : 'Đã xem hết frame mẫu.'}
        </p>
      )}

      {frame !== null && (
        <FrameDialog
          sample={sample}
          frame={frame}
          readOnly={!open}
          onClose={() => setFrame(null)}
          onSaved={(s) => {
            onSample(s)
            setFrame(null)
          }}
        />
      )}
    </section>
  )
}

/** Một frame mẫu: đánh dấu không lỗi (`ok`) hoặc báo lỗi (`error` → từ chối cả job trả thẳng về Annotator). */
function FrameDialog({
  sample,
  frame,
  readOnly,
  onClose,
  onSaved,
}: {
  sample: Qc2Sample
  frame: number
  readOnly: boolean
  onClose: () => void
  onSaved: (s: Qc2Sample) => void
}) {
  const { projectId: orgId } = useProject()
  const rulesReq = useRequest(`qc2-error-rules:${orgId}`, () => listErrorRules(orgId))
  const qc2Rules = (rulesReq.data ?? []).filter((r) => r.is_active && r.applies_to !== 'qc1')
  const mark = sample.frame_marks?.[String(frame)]
  const frameIssues = (sample.job.issues ?? []).filter((i) =>
    typeof i.frame_start === 'number' && typeof i.frame_end === 'number'
      ? frame >= i.frame_start && frame <= i.frame_end
      : i.frame === frame,
  )
  const [reportingError, setReportingError] = useState(false)
  const [categoryId, setCategoryId] = useState<number | ''>('')
  const [note, setNote] = useState('')
  const [pending, setPending] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const url = frameUrl(sample, frame)
  const effectiveCategory = categoryId === '' ? (qc2Rules[0]?.id ?? null) : categoryId

  async function save(next: 'ok' | 'none' | 'error') {
    if (next === 'error' && !effectiveCategory) {
      setError('Chọn danh mục lỗi trước khi trả job về Annotator.')
      return
    }
    setPending(true)
    setError(null)
    try {
      onSaved(
        await markFrame(orgId, sample.id, {
          frame,
          state: next,
          category: next === 'error' ? effectiveCategory : null,
          note: next === 'error' ? note.trim() : '',
        }),
      )
    } catch (e) {
      setError(getErrorMessage(e))
      setPending(false)
    }
  }

  return (
    <Modal
      title={`Frame #${frame}`}
      subtitle={`${sample.job.code} · ${sample.job.batch_name}`}
      width="max-w-120"
      onClose={onClose}
      footer={
        readOnly ? (
          <CancelButton>Đóng</CancelButton>
        ) : reportingError ? (
          <>
            <Button variant="ghost" className="mr-auto" onClick={() => setReportingError(false)} disabled={pending}>
              Quay lại
            </Button>
            <CancelButton />
            <Button variant="danger" onClick={() => void save('error')} disabled={pending || !effectiveCategory}>
              Báo lỗi & trả cả job về Anno
            </Button>
          </>
        ) : (
          <>
            {mark && (
              <Button variant="ghost" className="mr-auto" onClick={() => void save('none')} disabled={pending}>
                Bỏ đánh dấu
              </Button>
            )}
            <CancelButton />
            <Button variant="danger" onClick={() => setReportingError(true)} disabled={pending}>
              Có lỗi (trả về Anno)
            </Button>
            {!mark && (
              <Button variant="primary" onClick={() => void save('ok')} disabled={pending}>
                Không lỗi (đã xem)
              </Button>
            )}
          </>
        )
      }>
      <div className="space-y-4">
        {url && (
          <a
            href={url}
            target="_blank"
            rel="noreferrer"
            onClick={() => {
              if (!readOnly) startSample(orgId, sample.id).catch(() => {})
            }}
            className="flex items-center justify-between rounded-2xl border border-[#E3E2E3] px-4 py-3 text-sm font-medium text-[#141414]! hover:bg-[#F7F7F7]">
            Mở frame #{frame} trên CVAT (chỉ đọc nhãn) <LinkExternal01 className="size-4" />
          </a>
        )}
        <p className="text-sm text-[#6B6B6B]">
          {mark
            ? mark.state === 'error'
              ? `Có lỗi: ${mark.category_name}${mark.note ? ` — ${mark.note}` : ''}`
              : 'Đã xem (không lỗi).'
            : 'Chưa xem.'}
          {!readOnly &&
            ' QC2 không sửa nhãn hộ Annotator; nếu phát hiện lỗi ở frame này, toàn bộ job sẽ bị từ chối và trả thẳng về cho Annotator.'}
        </p>
        {!readOnly && reportingError && (
          <div className="space-y-2.5 rounded-2xl border border-[#FBCFE8] bg-[#FDF2FA] p-3.5 text-sm">
            <label className="block font-semibold text-[#C11574]">
              Danh mục lỗi QC2
              <select
                value={effectiveCategory ?? ''}
                onChange={(e) => setCategoryId(e.target.value ? Number(e.target.value) : '')}
                className="mt-1 block h-10 w-full rounded-xl border border-[#E3E2E3] bg-white px-3 text-sm text-[#141414]">
                {qc2Rules.length === 0 && <option value="">Chưa có danh mục lỗi QC2 hoạt động</option>}
                {qc2Rules.map((r) => (
                  <option key={r.id} value={r.id}>
                    {r.name} ({r.severity})
                  </option>
                ))}
              </select>
            </label>
            <label className="block font-medium text-[#344054]">
              Mô tả lỗi cho Annotator sửa
              <textarea
                rows={2}
                value={note}
                onChange={(e) => setNote(e.target.value)}
                placeholder="Ghi rõ đối tượng / chi tiết cần Annotator sửa lại..."
                className="mt-1 block w-full rounded-xl border border-[#E3E2E3] bg-white px-3 py-2 text-sm text-[#141414]"
              />
            </label>
          </div>
        )}
        {frameIssues.length > 0 && (
          <div className="space-y-2 border-t border-[#ECEBEC] pt-3">
            <p className="text-xs font-semibold uppercase tracking-wide text-[#6B6B6B]">
              Issue QC trên frame #{frame} ({frameIssues.length})
            </p>
            <ul className="max-h-52 space-y-2 overflow-y-auto">
              {frameIssues.map((issue) => {
                const meta = resolveIssueDisplay(issue)
                return (
                  <li key={issue.id} className="rounded-xl border border-[#ECEBEC] px-3 py-2 text-sm">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <b>Issue #{issue.id}</b>
                      <IssueMetaBadges meta={meta} />
                      <span
                        className={cx(
                          'ml-auto rounded-full px-2 py-0.5 text-xs font-semibold',
                          issue.resolved ? 'bg-[#ECFDF3] text-[#067647]' : 'bg-[#FDEAF4] text-[#C11574]',
                        )}>
                        {issue.resolved ? 'QC đã nghiệm thu' : 'Chờ nghiệm thu'}
                      </span>
                    </div>
                    <p className="mt-1 whitespace-pre-line text-[#141414]">
                      {meta.text || <span className="text-[#A3A3A3]">Không có ghi chú</span>}
                    </p>
                    <p className="mt-1 text-xs text-[#6B6B6B]">
                      {meta.frameSpan} · {issue.by ?? 'QC'} · {dayMonth(issue.created_at)}
                    </p>
                  </li>
                )
              })}
            </ul>
          </div>
        )}
        {error && <Notice tone="pink">{error}</Notice>}
      </div>
    </Modal>
  )
}
