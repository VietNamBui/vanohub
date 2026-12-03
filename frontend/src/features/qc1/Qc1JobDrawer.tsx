import { ChevronRight, LinkExternal01 } from '@untitledui/icons'
import { useState } from 'react'
import { getErrorMessage } from '../../shared/api/errors'
import { useRequest } from '../../shared/hooks/useRequest'
import { dayMonth } from '../../shared/ui/format'
import { Drawer, ErrorBox, Loading, Notice } from '../../shared/ui/primitives'
import { DetailRow, Deadline, IssueListModal, JobIssuesControl } from '../anno/components'
import { useObjectUnit } from '../anno/useObjectUnit'
import { StageBadge, StateBadge } from '../data/components'
import { Steps } from '../data/dialogs/JobDrawer'
import { resolveJobIssue } from '../jobs/api'
import { JobFpyControl } from '../jobs/components/JobFpyControl'
import type { JobIssue } from '../jobs/types'
import { useProject } from '../projects/projectContext'
import { getQc1Job, startQc1Job, type Qc1JobDetail } from './api'

/**
 * Chi tiết job trong Hàng đợi QC1 (ngăn bên phải): trạng thái, hạn, lý do cần kiểm lại, lịch sử.
 * Không có nút Đạt / Trả về: QC1 quyết định ngay trên CVAT (Đạt = chuyển state "completed", Trả về = "rejected");
 * VanoHub đồng bộ theo CVAT. Ngăn tự tải lại ngầm để thấy trạng thái mới.
 */
export default function Qc1JobDrawer({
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
  } = useRequest(`qc1-job:${orgId}:${jobId}:${version}`, () => getQc1Job(orgId, jobId), { refreshMs: 30_000 })
  const open = job && job.bucket !== 'done' && job.bucket !== null && !job.is_locked
  const openCvat = () => {
    if (!job || !open) return
    startQc1Job(orgId, job.id).then(
      () => {
        setVersion((v) => v + 1)
        onChanged()
      },
      () => {},
    )
  }

  // Chỉ cho phép QC1 nghiệm thu issue khi job thực sự đang ở bước QC1 (sau khi Anno nộp / nộp lại).
  const canResolveIssues = Boolean(
    job && !job.is_locked && (job.status === 'pending_qc1' || job.status === 'qc1_reviewing'),
  )
  const toggleResolveIssue = async (issue: JobIssue, nextResolved: boolean) => {
    if (!job) return
    await resolveJobIssue(orgId, job.id, issue.id, nextResolved)
    setVersion((v) => v + 1)
    onChanged()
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
            <DetailRow label="Frame">
              {job.frame_count} frame · {job.cvat_start_frame}–{job.cvat_start_frame + Math.max(job.frame_count - 1, 0)}
            </DetailRow>
            <DetailRow label={unit}>{job.object_count || <span className="text-[#A3A3A3]">—</span>}</DetailRow>
            <DetailRow label="Rework">
              {job.rework_round ? `${job.rework_round} lượt` : <span className="text-[#A3A3A3]">—</span>}
            </DetailRow>
            <DetailRow label="Anno">{job.annotator?.full_name ?? <span className="text-[#A3A3A3]">—</span>}</DetailRow>
            <DetailRow label="Phụ trách">
              {job.qc1_reviewer?.full_name ?? <span className="text-[#A3A3A3]">—</span>}
            </DetailRow>
            <DetailRow label="Ngày giao">
              {job.assigned_at ? dayMonth(job.assigned_at) : <span className="text-[#A3A3A3]">—</span>}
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
                onToggleResolve={canResolveIssues ? toggleResolveIssue : undefined}
              />
            </DetailRow>
            <DetailRow label="FPY vòng 0">
              <JobFpyControl key={`fpy-${job.id}`} code={job.code} fpy={job.fpy} />
            </DetailRow>
          </dl>
          {job.is_locked && (
            <div className="mt-4">
              <Notice tone="orange">Job đang bị khoá vì quá hạn — liên hệ PM.</Notice>
            </div>
          )}
          {job.bucket === 'recheck' && job.last_return && (
            <RecheckBox
              job={job}
              onOpenCvat={openCvat}
              onToggleResolve={canResolveIssues ? toggleResolveIssue : undefined}
            />
          )}
          <h3 className="mb-4 mt-6 text-lg font-bold">Lịch sử</h3>
          <Steps steps={job.steps} />
        </div>
      )}
    </Drawer>
  )
}

/**
 * Job quay lại QC1 để kiểm lại sau khi Annotator đã sửa lỗi (do QC1 hoặc QC2 trả về ở vòng trước) và nộp lại.
 * Bấm → hộp thoại các issue đã ghi trên CVAT để QC1 đối chiếu và bấm "Nghiệm thu đạt".
 */
function RecheckBox({
  job,
  onOpenCvat,
  onToggleResolve,
}: {
  job: Qc1JobDetail
  onOpenCvat?: () => void
  onToggleResolve?: (issue: JobIssue, nextResolved: boolean) => Promise<void>
}) {
  const [open, setOpen] = useState(false)
  const ret = job.last_return!
  const issues = ret.issues ?? []
  const pending = issues.filter((i) => !i.resolved).length
  const who = ret.by ? `${ret.by.full_name} (${ret.stage})` : ret.stage
  const title = `Cần kiểm lại · Anno đã sửa lần ${job.rework_round}`
  const detail = `${job.annotator?.full_name ?? 'Anno'} đã sửa và nộp lại sau khi ${who} trả về.`
  return (
    <>
      <button
        type="button"
        onClick={() => setOpen(true)}
        disabled={issues.length === 0}
        className="mt-4 flex w-full items-center gap-3 rounded-2xl bg-[#FDEAF4] px-4 py-3 text-left transition-colors enabled:hover:bg-[#FBD9EC]">
        <span className="min-w-0 flex-1">
          <span className="block font-semibold text-[#C11574]">{title}</span>
          <span className="mt-1 block text-sm text-[#141414]">{detail}</span>
          {ret.note && <span className="mt-1 block whitespace-pre-line text-sm text-[#141414]">{ret.note}</span>}
          {issues.length > 0 && (
            <span className="mt-1 block text-sm text-[#525252]">
              {issues.length} issue đã ghi{pending ? ` · ${pending} chờ nghiệm thu` : ' · QC đã nghiệm thu hết'} — bấm
              để xem
            </span>
          )}
        </span>
        {issues.length > 0 && <ChevronRight className="size-5 shrink-0 text-[#C11574]" />}
      </button>
      {open && (
        <IssueListModal
          title={`Issue đã ghi · ${job.code}`}
          issues={issues}
          cvatUrl={job.cvat_url}
          onOpenCvat={onOpenCvat}
          onToggleResolve={onToggleResolve}
          onClose={() => setOpen(false)}
        />
      )}
    </>
  )
}
