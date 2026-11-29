import { ChevronRight, LinkExternal01 } from '@untitledui/icons'
import { useState, type ReactNode } from 'react'
import { getErrorMessage } from '../../shared/api/errors'
import { useRequest } from '../../shared/hooks/useRequest'
import { dayMonth } from '../../shared/ui/format'
import { Badge, Drawer, ErrorBox, Loading, Modal, Notice } from '../../shared/ui/primitives'
import { cx } from '../../utils/cx'
import { StageBadge, StateBadge } from '../data/components'
import { Steps } from '../data/dialogs/JobDrawer'
import { useProject } from '../projects/projectContext'
import JobIssuesPanel from '../quality/components/JobIssuesPanel'
import { ANNO_REFRESH_MS, getMyJob, startMyJob, type JobIssue, type LastReturn } from './api'
import { useObjectUnit } from './useObjectUnit'

/** Hạn của job: quá hạn → hồng. */
export function Deadline({ value, overdue, suffix }: { value: string | null; overdue: boolean; suffix?: boolean }) {
  if (!value) return <span className="text-[#A3A3A3]">—</span>
  return <span className={cx(overdue && 'font-semibold text-[#C11574]')}>{dayMonth(value)}{overdue && suffix ? ' · quá hạn' : ''}</span>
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
export function AnnoJobDrawer({ jobId, onClose, onChanged }: { jobId: number; onClose: () => void; onChanged: () => void }) {
  const { projectId: orgId } = useProject()
  const unit = useObjectUnit()
  const [version, setVersion] = useState(0)
  const { data: job, error, isLoading, retry } = useRequest(`my-job:${orgId}:${jobId}:${version}`, () => getMyJob(orgId, jobId), { refreshMs: ANNO_REFRESH_MS })
  // Job còn ở bước Anno → bấm "Mở CVAT" thì chuyển new / bị trả về sang in progress.
  const working = job && job.bucket !== 'submitted' && !job.is_locked

  const footer = job ? (
    <>
      {job.cvat_url && (
        <a href={job.cvat_url} target="_blank" rel="noreferrer"
           onClick={() => { if (working) startMyJob(orgId, job.id).then(() => { setVersion((v) => v + 1); onChanged() }, () => {}) }}
           className="inline-flex h-11 items-center gap-2 rounded-full border border-[#E3E2E3] px-5 text-sm font-medium text-[#141414]! hover:bg-[#F7F7F7]">
          <LinkExternal01 className="size-4" />Mở CVAT
        </a>
      )}
    </>
  ) : undefined

  return (
    <Drawer title={job ? `Job ${job.code}` : 'Job'} subtitle={job ? [job.batch_name, job.dataset_name].filter(Boolean).join(' · ') : undefined}
            onClose={onClose} footer={footer}>
      {isLoading && !job && <Loading />}
      {error != null && !job && <div className="p-6"><ErrorBox message={getErrorMessage(error)} onRetry={retry} /></div>}
      {job && (
        <div className="px-6 py-4">
          <dl>
            <DetailRow label="State"><StateBadge state={job.cvat_state} /></DetailRow>
            <DetailRow label="Stage"><StageBadge stage={job.cvat_stage} /></DetailRow>
            <DetailRow label="Frame">{job.frame_count} frame</DetailRow>
            <DetailRow label={unit}>{job.object_count || <span className="text-[#A3A3A3]">—</span>}</DetailRow>
            <DetailRow label="Rework">{job.rework_round ? `${job.rework_round} lượt` : <span className="text-[#A3A3A3]">—</span>}</DetailRow>
            <DetailRow label="Phụ trách">{job.annotator?.full_name ?? <span className="text-[#A3A3A3]">—</span>}</DetailRow>
            <DetailRow label="Hạn"><Deadline value={job.deadline} overdue={job.is_overdue} suffix /></DetailRow>
          </dl>
          {job.is_locked && <div className="mt-4"><Notice tone="orange">Job đang bị khoá vì quá hạn — liên hệ PM để được mở lại.</Notice></div>}
          {job.bucket === 'fix' && job.last_return && <ReturnBox ret={job.last_return} cvatUrl={job.cvat_url} />}
          <div className="mt-5 border-t border-[#ECEBEC] pt-4">
            <JobIssuesPanel
              projectId={orgId}
              jobId={job.id}
              jobStatus={job.status}
              cvatJobId={job.cvat_job_id}
              isLocked={job.is_locked}
              mode="annotator"
              hideDisputeActions
              onChanged={() => { setVersion((v) => v + 1); onChanged() }}
            />
          </div>
          <h3 className="mb-4 mt-6 text-lg font-bold">Lịch sử</h3>
          <Steps steps={job.steps ?? []} />
        </div>
      )}
    </Drawer>
  )
}

/**
 * Ô "QC1 / QC2 trả về": bấm → hộp thoại giữa màn hình liệt kê issue QC ghi trên CVAT (số issue, frame, ghi chú),
 * mỗi issue có link mở CVAT đúng frame đó.
 */
function ReturnBox({ ret, cvatUrl }: { ret: LastReturn; cvatUrl: string | null }) {
  const [open, setOpen] = useState(false)
  const issues = ret.issues ?? []
  const pending = issues.filter((i) => !i.resolved).length
  const title = `${ret.stage} trả về${ret.by ? ` · ${ret.by.full_name}` : ''}`
  return (
    <>
      <button type="button" onClick={() => setOpen(true)} disabled={issues.length === 0}
              className="mt-4 flex w-full items-center gap-3 rounded-2xl bg-[#FDEAF4] px-4 py-3 text-left transition-colors enabled:hover:bg-[#FBD9EC]">
        <span className="min-w-0 flex-1">
          <span className="block font-semibold text-[#C11574]">{title}</span>
          <span className="mt-1 block whitespace-pre-line text-sm text-[#141414]">
            {issues.length
              ? `${issues.length} issue trên CVAT${pending ? ` · ${pending} chưa sửa` : ' · đã sửa hết'} — bấm để xem`
              : ret.note || 'Không có ghi chú — xem lỗi được đánh dấu trên CVAT.'}
          </span>
        </span>
        {issues.length > 0 && <ChevronRight className="size-5 shrink-0 text-[#C11574]" />}
      </button>
      {open && <IssueListModal title={title} issues={issues} cvatUrl={cvatUrl} onClose={() => setOpen(false)} />}
    </>
  )
}

/** Hộp thoại giữa màn hình: các issue QC ghi trên CVAT (số issue, frame, ghi chú, link mở CVAT đúng frame). */
export function IssueListModal({ title, issues, cvatUrl, onClose }: {
  title: string; issues: JobIssue[]; cvatUrl: string | null; onClose: () => void
}) {
  const pending = issues.filter((i) => !i.resolved).length
  return (
    <Modal title={title} subtitle={`${issues.length} issue · ${pending} chưa sửa · ${issues.length - pending} đã sửa`}
           width="max-w-[600px]" onClose={onClose}>
      <ul className="space-y-2.5">
        {issues.map((issue) => (
          <li key={issue.id} className="rounded-2xl border border-[#ECEBEC] px-4 py-3 text-sm">
            <div className="flex items-center gap-2">
              <b className="text-[15px]">Issue #{issue.id}</b>
              <span className="text-[#6B6B6B]">· frame {issue.frame}</span>
              <span className={cx('ml-auto rounded-full px-2.5 py-0.5 text-xs font-semibold',
                issue.resolved ? 'bg-[#ECFDF3] text-[#067647]' : 'bg-[#FDEAF4] text-[#C11574]')}>
                {issue.resolved ? 'Đã sửa' : 'Chưa sửa'}
              </span>
            </div>
            <p className="mt-1.5 whitespace-pre-line text-[#141414]">{issue.message || <span className="text-[#A3A3A3]">Không có ghi chú</span>}</p>
            <div className="mt-2 flex items-center gap-2 text-xs text-[#6B6B6B]">
              <span>{issue.by ?? 'QC'} · {dayMonth(issue.created_at)}</span>
              {cvatUrl && (
                <a href={`${cvatUrl}?frame=${issue.frame}`} target="_blank" rel="noreferrer"
                   className="ml-auto inline-flex items-center gap-1 font-semibold text-[#1570EF]! hover:underline">
                  Mở frame {issue.frame} trên CVAT<LinkExternal01 className="size-3.5" />
                </a>
              )}
            </div>
          </li>
        ))}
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
