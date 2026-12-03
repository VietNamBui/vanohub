import { AlertCircle, ChevronRight, LinkExternal01 } from '@untitledui/icons'
import { useState, type ReactNode } from 'react'
import { getErrorMessage } from '../../shared/api/errors'
import { useRequest } from '../../shared/hooks/useRequest'
import { dayMonth } from '../../shared/ui/format'
import { Badge, Drawer, ErrorBox, Loading, Modal, Notice, Toggle } from '../../shared/ui/primitives'
import { toast } from '../../shared/ui/toast'
import { cx } from '../../utils/cx'
import { StageBadge, StateBadge } from '../data/components'
import { Steps } from '../data/dialogs/JobDrawer'
import { JobFpyControl } from '../jobs/components/JobFpyControl'
import { useProject } from '../projects/projectContext'
import {
  ANNO_REFRESH_MS,
  getMyJob,
  setMyJobAutoQc,
  startMyJob,
  type JobIssue,
  type LastReturn,
  type MyJobDetail,
} from './api'
import { resolveIssueDisplay, type IssueSeverityLevel, type ResolvedIssueDisplay } from './issueEnvelope'
import { useObjectUnit } from './useObjectUnit'

/** Hạn của job: quá hạn → hồng. */
export function Deadline({ value, overdue, suffix }: { value: string | null; overdue: boolean; suffix?: boolean }) {
  if (!value) return <span className="text-[#A3A3A3]">—</span>
  return (
    <span className={cx(overdue && 'font-semibold text-[#C11574]')}>
      {dayMonth(value)}
      {overdue && suffix ? ' · quá hạn' : ''}
    </span>
  )
}

/** Số lượt rework: "↻ 2" màu hồng, chưa rework → "—". */
export function ReworkBadge({ rounds }: { rounds: number }) {
  if (!rounds) return <span className="text-[#A3A3A3]">—</span>
  return <Badge tone="pink">↻ {rounds}</Badge>
}

/**
 * Chi tiết job của Anno (ngăn bên phải): trạng thái, hạn, lý do bị trả về, lịch sử.
 * Anno nộp bằng thao tác trên CVAT (hoàn thành job → completed); VanoHub tự chuyển job sang QC1 khi đồng bộ.
 */
export function AnnoJobDrawer({
  jobId,
  onClose,
  onChanged,
}: {
  jobId: number
  onClose: () => void
  onChanged: () => void
}) {
  const { projectId: orgId } = useProject()
  const unit = useObjectUnit()
  const [version, setVersion] = useState(0)
  const {
    data: job,
    error,
    isLoading,
    retry,
  } = useRequest(`my-job:${orgId}:${jobId}:${version}`, () => getMyJob(orgId, jobId), { refreshMs: ANNO_REFRESH_MS })
  // Job còn ở bước Anno → bấm "Mở CVAT" / mở frame thì chuyển new / bị trả về sang in progress.
  const working = job && job.bucket !== 'submitted' && !job.is_locked
  const openCvat = () => {
    if (!job || !working) return
    startMyJob(orgId, job.id).then(
      () => {
        setVersion((v) => v + 1)
        onChanged()
      },
      () => {},
    )
  }

  const footer = job ? (
    <>
      {job.cvat_url && (
        <a
          href={job.cvat_url}
          target="_blank"
          rel="noreferrer"
          onClick={openCvat}
          className="inline-flex h-11 items-center gap-2 rounded-full border border-[#E3E2E3] px-5 text-sm font-medium text-[#141414]! hover:bg-[#F7F7F7]">
          <LinkExternal01 className="size-4" />
          Mở CVAT
        </a>
      )}
    </>
  ) : undefined

  return (
    <Drawer
      title={job ? `Job ${job.code}` : 'Job'}
      subtitle={job ? [job.batch_name, job.dataset_name].filter(Boolean).join(' · ') : undefined}
      onClose={onClose}
      footer={footer}>
      {isLoading && !job && <Loading />}
      {error != null && !job && (
        <div className="p-6">
          <ErrorBox message={getErrorMessage(error)} onRetry={retry} />
        </div>
      )}
      {job && (
        <div className="px-6 py-4">
          <dl>
            <DetailRow label="State">
              <StateBadge state={job.cvat_state} />
            </DetailRow>
            <DetailRow label="Stage">
              <StageBadge stage={job.cvat_stage} />
            </DetailRow>
            <DetailRow label="Frame">{job.frame_count} frame</DetailRow>
            <DetailRow label={unit}>{job.object_count || <span className="text-[#A3A3A3]">—</span>}</DetailRow>
            <DetailRow label="Rework">
              {job.rework_round ? `${job.rework_round} lượt` : <span className="text-[#A3A3A3]">—</span>}
            </DetailRow>
            <DetailRow label="Phụ trách">
              {job.annotator?.full_name ?? <span className="text-[#A3A3A3]">—</span>}
            </DetailRow>
            <DetailRow label="Hạn">
              <Deadline value={job.deadline} overdue={job.is_overdue} suffix />
            </DetailRow>
            <DetailRow label="Issue QC">
              <JobIssuesControl
                key={job.id}
                code={job.code}
                issues={job.issues}
                cvatUrl={job.cvat_url}
                onOpenCvat={openCvat}
              />
            </DetailRow>
            <DetailRow label="FPY vòng 0">
              <JobFpyControl key={`fpy-${job.id}`} code={job.code} fpy={job.fpy} />
            </DetailRow>
          </dl>
          {job.is_locked && (
            <div className="mt-4">
              <Notice tone="orange">Job đang bị khoá vì quá hạn — liên hệ PM để được mở lại.</Notice>
            </div>
          )}
          {job.auto_qc?.available && (
            <AutoQcBox
              job={job}
              onOpenCvat={openCvat}
              onChanged={() => {
                setVersion((v) => v + 1)
                onChanged()
              }}
            />
          )}
          {job.bucket === 'fix' && job.last_return && (
            <ReturnBox ret={job.last_return} cvatUrl={job.cvat_url} onOpenCvat={openCvat} />
          )}
          <h3 className="mb-4 mt-6 text-lg font-bold">Lịch sử</h3>
          <Steps steps={job.steps} />
        </div>
      )}
    </Drawer>
  )
}

/**
 * Auto QC 2D — chỉ hỗ trợ Anno, không vào báo cáo. Bật: nộp (completed trên CVAT) thì job chưa sang QC1 mà qua tool;
 * có lỗi / cảnh báo → trả lại để sửa, sạch → mới sang QC1. Bấm ô kết quả → danh sách lỗi (mở đúng frame trên CVAT).
 */
function AutoQcBox({
  job,
  onChanged,
  onOpenCvat,
}: {
  job: MyJobDetail
  onChanged: () => void
  onOpenCvat?: () => void
}) {
  const { projectId: orgId } = useProject()
  const qc = job.auto_qc
  const [open, setOpen] = useState(false)
  const [pending, setPending] = useState(false)
  const issues = qc.issues ?? []
  const pendingIssues = issues.filter((i) => !i.resolved).length

  async function toggle(enabled: boolean) {
    setPending(true)
    try {
      await setMyJobAutoQc(orgId, job.id, enabled)
      toast.success(
        enabled ? 'Đã bật Auto QC' : 'Đã tắt Auto QC',
        enabled ? 'Khi bạn nộp, job được tool kiểm trước khi sang QC1.' : 'Khi bạn nộp, job sang QC1 ngay.',
      )
      onChanged()
    } catch (e) {
      toast.error('Không đổi được Auto QC', getErrorMessage(e))
    } finally {
      setPending(false)
    }
  }

  const result =
    qc.state === 'running'
      ? { tone: 'bg-[#EAF2FD] text-[#1849A9]', text: 'Đang kiểm… job sẽ sang QC1 nếu không có lỗi.' }
      : qc.state === 'issues'
        ? {
            tone: 'bg-[#FDEAF4] text-[#C11574]',
            text: `Lần ${qc.runs} · ${[qc.errors && `${qc.errors} lỗi`, qc.warnings && `${qc.warnings} cảnh báo`].filter(Boolean).join(' · ')} — sửa trên CVAT rồi nộp lại`,
          }
        : qc.state === 'passed'
          ? { tone: 'bg-[#ECFDF3] text-[#067647]', text: `Sạch lỗi (lần ${qc.runs}) · đã chuyển QC1` }
          : qc.state === 'skipped'
            ? { tone: 'bg-[#F4F3F4] text-[#525252]', text: 'Không có rule nào áp dụng cho job này · đã chuyển QC1' }
            : qc.state === 'failed'
              ? {
                  tone: 'bg-[#FEF0E7] text-[#B93815]',
                  text: `Tool không chạy được${qc.message ? ` (${qc.message})` : ''} · đã chuyển QC1`,
                }
              : null

  return (
    <div className="mt-4 rounded-2xl border border-[#ECEBEC] px-4 py-3">
      <div className="flex items-center gap-3">
        <span className="min-w-0 flex-1">
          <b className="block">Auto QC</b>
          <span className="text-xs text-[#6B6B6B]">
            Tool kiểm lỗi trước khi sang QC1 · chỉ để hỗ trợ bạn, không tính vào báo cáo
          </span>
        </span>
        <Toggle
          checked={qc.enabled}
          disabled={!qc.can_toggle || pending}
          onChange={toggle}
          label="Dùng Auto QC khi nộp"
        />
      </div>
      {result && (
        <button
          type="button"
          disabled={issues.length === 0}
          onClick={() => setOpen(true)}
          className={cx(
            'mt-3 flex w-full items-center gap-2 rounded-xl px-3 py-2 text-left text-sm transition-opacity enabled:hover:opacity-85',
            result.tone,
          )}>
          {qc.state === 'running' && (
            <span className="size-3.5 shrink-0 animate-spin rounded-full border-2 border-current border-t-transparent" />
          )}
          <span className="min-w-0 flex-1">{result.text}</span>
          {issues.length > 0 && (
            <span className="shrink-0 text-xs font-semibold">
              {pendingIssues ? `${pendingIssues} chưa sửa` : 'đã sửa hết'} ›
            </span>
          )}
        </button>
      )}
      {open && (
        <IssueListModal
          title={`Lỗi Auto QC · ${job.code}`}
          issues={issues}
          cvatUrl={job.cvat_url}
          onOpenCvat={onOpenCvat}
          onClose={() => setOpen(false)}
        />
      )}
    </div>
  )
}

/**
 * Ô "QC1 / QC2 trả về": bấm → hộp thoại giữa màn hình liệt kê issue QC ghi trên CVAT (số issue, frame, ghi chú),
 * mỗi issue có link mở CVAT đúng frame đó.
 */
function ReturnBox({ ret, cvatUrl, onOpenCvat }: { ret: LastReturn; cvatUrl: string | null; onOpenCvat?: () => void }) {
  const [open, setOpen] = useState(false)
  const issues = ret.issues ?? []
  const pending = issues.filter((i) => !i.resolved).length
  const title = `${ret.stage} trả về${ret.by ? ` · ${ret.by.full_name}` : ''}`
  return (
    <>
      <button
        type="button"
        onClick={() => setOpen(true)}
        disabled={issues.length === 0}
        className="mt-4 flex w-full items-center gap-3 rounded-2xl bg-[#FDEAF4] px-4 py-3 text-left transition-colors enabled:hover:bg-[#FBD9EC]">
        <span className="min-w-0 flex-1">
          <span className="block font-semibold text-[#C11574]">{title}</span>
          {ret.note && <span className="mt-1 block whitespace-pre-line text-sm text-[#141414]">{ret.note}</span>}
          {issues.length > 0 ? (
            <span className="mt-1 block text-sm text-[#525252]">
              {issues.length} issue trên CVAT
              {pending ? ` · ${pending} chờ sửa & nghiệm thu` : ' · QC đã nghiệm thu hết'} — bấm để xem
            </span>
          ) : (
            !ret.note && (
              <span className="mt-1 block text-sm text-[#141414]">
                Không có ghi chú — xem lỗi được đánh dấu trên CVAT.
              </span>
            )
          )}
        </span>
        {issues.length > 0 && <ChevronRight className="size-5 shrink-0 text-[#C11574]" />}
      </button>
      {open && (
        <IssueListModal
          title={title}
          issues={issues}
          cvatUrl={cvatUrl}
          onOpenCvat={onOpenCvat}
          onClose={() => setOpen(false)}
        />
      )}
    </>
  )
}

/** Tóm tắt issue QC trên job ("N issue · x chờ nghiệm thu" — bấm mở danh sách issue), hoặc "Không có issue". */
export function JobIssuesControl({
  code,
  issues,
  cvatUrl,
  emptyLabel = 'Không có issue',
  onOpenCvat,
  onToggleResolve,
}: {
  code: string
  issues?: JobIssue[]
  cvatUrl: string | null
  emptyLabel?: string
  onOpenCvat?: () => void
  onToggleResolve?: (issue: JobIssue, nextResolved: boolean) => Promise<void>
}) {
  const [open, setOpen] = useState(false)
  const list = issues ?? []
  const pending = list.filter((i) => !i.resolved).length
  if (list.length === 0) return <span className="text-sm text-[#6B6B6B]">{emptyLabel}</span>
  return (
    <>
      <button
        type="button"
        onClick={() => setOpen(true)}
        className="inline-flex items-center gap-2 rounded-full border border-[#FBCFE8] bg-[#FDF2FA] px-3 py-1 text-sm font-semibold text-[#C11574] transition-colors hover:bg-[#FCE7F6]">
        <AlertCircle className="size-4 shrink-0" />
        {list.length} issue
        {pending > 0 && <span className="font-normal">· {pending} chờ nghiệm thu</span>}
      </button>
      {open && (
        <IssueListModal
          title={`Issue QC · ${code}`}
          issues={list}
          cvatUrl={cvatUrl}
          onOpenCvat={onOpenCvat}
          onToggleResolve={onToggleResolve}
          onClose={() => setOpen(false)}
        />
      )}
    </>
  )
}

const SEVERITY_BADGE: Record<IssueSeverityLevel, { label: string; cls: string }> = {
  critical: { label: 'Nghiêm trọng', cls: 'bg-[#FDEAF4] text-[#C11574]' },
  major: { label: 'Nặng', cls: 'bg-[#FEF0E7] text-[#B54708]' },
  minor: { label: 'Nhẹ', cls: 'bg-[#F3F4F6] text-[#525252]' },
}

/** Nhãn phân loại & đối tượng 3D cho một issue CVAT (E1–E6, mã lỗi, mức độ, Edge, Track/Shape). */
export function IssueMetaBadges({ meta }: { meta: ResolvedIssueDisplay }) {
  const sev = meta.severity ? SEVERITY_BADGE[meta.severity] : null
  return (
    <>
      {meta.primaryCategory && meta.primaryCategory !== meta.code && (
        <span className="rounded-md bg-[#EEF4FF] px-1.5 py-0.5 font-mono text-xs font-semibold text-[#1849A9]">
          {meta.primaryCategory}
        </span>
      )}
      {meta.code && (
        <span className="rounded-md bg-[#F3F4F6] px-2 py-0.5 font-mono text-xs font-semibold text-[#344054]">
          {meta.code}
        </span>
      )}
      {sev && (
        <span className={cx('rounded-md px-1.5 py-0.5 text-xs font-semibold', sev.cls)} title={meta.severity ?? ''}>
          {sev.label}
        </span>
      )}
      {meta.isEdge && (
        <span className="rounded-md bg-[#FFFAEB] px-1.5 py-0.5 text-xs font-semibold text-[#B54708]">Edge</span>
      )}
      {meta.targetLabel && (
        <span className="rounded-md bg-[#F4F3FF] px-1.5 py-0.5 font-mono text-xs font-semibold text-[#5925DC]">
          {meta.targetLabel}
        </span>
      )}
    </>
  )
}

/** Hộp thoại giữa màn hình: các issue QC ghi trên CVAT (số issue, frame, ghi chú, link mở CVAT đúng frame). */
export function IssueListModal({
  title,
  issues,
  cvatUrl,
  onOpenCvat,
  onToggleResolve,
  onClose,
}: {
  title: string
  issues: JobIssue[]
  cvatUrl: string | null
  onOpenCvat?: () => void
  onToggleResolve?: (issue: JobIssue, nextResolved: boolean) => Promise<void>
  onClose: () => void
}) {
  const [busyId, setBusyId] = useState<number | null>(null)
  const [actionError, setActionError] = useState<string | null>(null)
  const pending = issues.filter((i) => !i.resolved).length

  async function toggle(issue: JobIssue) {
    if (!onToggleResolve || busyId !== null) return
    setBusyId(issue.id)
    setActionError(null)
    try {
      await onToggleResolve(issue, !issue.resolved)
    } catch (err) {
      setActionError(err instanceof Error ? err.message : 'Không thể cập nhật trạng thái issue.')
    } finally {
      setBusyId(null)
    }
  }

  return (
    <Modal
      title={title}
      subtitle={`${issues.length} issue · ${pending} chờ nghiệm thu · ${issues.length - pending} đã nghiệm thu`}
      width="max-w-150"
      onClose={onClose}>
      <p className="mb-3 rounded-xl border border-[#EAECF0] bg-[#F9FAFB] px-3 py-2 text-xs leading-relaxed text-[#475467]">
        Chỉ <b>Annotator</b> được chỉnh sửa nhãn trên CVAT (luồng <b>Anno → QC1 → QC2</b>). QC1/QC2 kiểm tra ở chế độ
        chỉ đọc: nếu còn lỗi phải trả cả job về cho Annotator sửa, sau khi Annotator nộp lại mới bấm{' '}
        <b>Nghiệm thu đạt</b>.
      </p>
      {actionError && (
        <p className="mb-3 rounded-xl border border-[#FECDCA] bg-[#FEF3F2] px-3 py-2 text-xs text-[#B42318]">
          {actionError}
        </p>
      )}
      <ul className="space-y-2.5">
        {issues.map((issue) => {
          const meta = resolveIssueDisplay(issue)
          return (
            <li key={issue.id} className="rounded-2xl border border-[#ECEBEC] px-4 py-3 text-sm">
              <div className="flex flex-wrap items-center gap-1.5">
                <b className="text-[15px]">Issue #{issue.id}</b>
                <IssueMetaBadges meta={meta} />
                {issue.source_missing && (
                  <span className="rounded-md bg-[#FEF3F2] px-1.5 py-0.5 text-xs font-semibold text-[#B42318]">
                    Đã bị xóa trên CVAT
                  </span>
                )}
                {issue.tampered && !issue.source_missing && (
                  <span className="rounded-md bg-[#FFFAEB] px-1.5 py-0.5 text-xs font-semibold text-[#B54708]">
                    Bị chỉnh sửa trên CVAT
                  </span>
                )}
                {issue.cvat_resolved && !issue.resolved && (
                  <span className="rounded-md bg-[#EEF4FF] px-1.5 py-0.5 text-xs font-semibold text-[#1849A9]">
                    Đã đánh dấu trên CVAT
                  </span>
                )}
                <span className="text-[#6B6B6B]">· {meta.frameSpan}</span>
                <span
                  className={cx(
                    'ml-auto rounded-full px-2.5 py-0.5 text-xs font-semibold',
                    issue.resolved ? 'bg-[#ECFDF3] text-[#067647]' : 'bg-[#FDEAF4] text-[#C11574]',
                  )}>
                  {issue.resolved ? 'QC đã nghiệm thu' : 'Chờ nghiệm thu'}
                </span>
              </div>
              <p className="mt-1.5 whitespace-pre-line text-[#141414]">
                {meta.text || <span className="text-[#A3A3A3]">Không có ghi chú</span>}
              </p>
              <div className="mt-2 flex flex-wrap items-center gap-2 text-xs text-[#6B6B6B]">
                <span>
                  {issue.by ?? 'QC'} · {dayMonth(issue.created_at)}
                  {issue.resolved && issue.resolved_by ? ` · Nghiệm thu: ${issue.resolved_by}` : ''}
                </span>
                <span className="ml-auto flex items-center gap-3">
                  {onToggleResolve && (
                    <button
                      type="button"
                      disabled={busyId === issue.id}
                      onClick={() => void toggle(issue)}
                      className={cx(
                        'rounded-full border px-2.5 py-0.5 text-xs font-semibold transition-colors disabled:opacity-50',
                        issue.resolved
                          ? 'border-[#D0D5DD] text-[#344054] hover:bg-[#F9FAFB]'
                          : 'border-[#ABEFC6] bg-[#ECFDF3] text-[#067647] hover:bg-[#DCFAE6]',
                      )}>
                      {busyId === issue.id
                        ? 'Đang lưu...'
                        : issue.resolved
                          ? 'Chưa đạt (cần Anno sửa)'
                          : 'Nghiệm thu đạt'}
                    </button>
                  )}
                  {cvatUrl && (
                    <a
                      href={`${cvatUrl}?frame=${issue.frame}`}
                      target="_blank"
                      rel="noreferrer"
                      onClick={onOpenCvat}
                      className="inline-flex items-center gap-1 font-semibold text-[#1570EF]! hover:underline">
                      Mở frame {issue.frame} trên CVAT
                      <LinkExternal01 className="size-3.5" />
                    </a>
                  )}
                </span>
              </div>
            </li>
          )
        })}
      </ul>
    </Modal>
  )
}

/** Một dòng "Nhãn — giá trị" trong ngăn chi tiết job. */
export function DetailRow({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex min-h-11 items-center gap-4 border-b border-[#F1F0F1] py-2 last:border-b-0">
      <dt className="w-24 shrink-0 text-sm text-[#6B6B6B]">{label}</dt>
      <dd className="flex min-w-0 flex-1 items-center text-sm">{children}</dd>
    </div>
  )
}
