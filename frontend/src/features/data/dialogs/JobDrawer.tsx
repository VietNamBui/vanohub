import { AlertCircle, Check, LinkExternal01, Minus, Plus } from '@untitledui/icons'
import { useState, type ReactNode } from 'react'
import { getErrorMessage } from '../../../shared/api/errors'
import { useAction } from '../../../shared/hooks/useAction'
import { useRequest } from '../../../shared/hooks/useRequest'
import { dayMonth, dayMonthTime, fromDateInput, toDateInput } from '../../../shared/ui/format'
import { Badge, Button, Drawer, ErrorBox, Input, Loading, Person } from '../../../shared/ui/primitives'
import { cx } from '../../../utils/cx'
import type { UserBrief } from '../../../shared/api/types'
import type { JobStep } from '../../jobs/types'
import { useProject } from '../../projects/projectContext'
import { assignQc2, bulkAssign, getJob, setJobDeadline } from '../api'
import { StageBadge, StateBadge } from '../components'
import { jobStage } from '../pipeline'
import AssignJobsDialog, { type AssignPick } from './AssignJobsDialog'
import { AssignQc2Dialog } from './QueueDialogs'

/**
 * Chi tiết job (ngăn trượt bên phải): trạng thái CVAT, người phụ trách, hạn, lịch sử Anno → QC1 → QC2 → Delivery.
 * Đổi người phụ trách (nút +) và đổi hạn chỉ là bản nháp; bấm "Lưu" mới ghi lên hệ thống.
 */
export default function JobDrawer({
  jobId,
  onClose,
  onChanged,
}: {
  jobId: number
  onClose: () => void
  onChanged: () => void
}) {
  const { projectId: orgId, can } = useProject()
  const { data: job, error, isLoading, retry } = useRequest(`job:${orgId}:${jobId}`, () => getJob(orgId, jobId))
  const [picking, setPicking] = useState(false)
  const [assigningQc2, setAssigningQc2] = useState(false)
  const [draftPeople, setDraftPeople] = useState<AssignPick | null>(null)
  const [draftQc2, setDraftQc2] = useState<UserBrief | null>(null)
  const [draftDeadline, setDraftDeadline] = useState<string | null>(null)
  const { run, pending } = useAction()

  const editable = Boolean(job && can('manage_jobs') && !['approved', 'delivered'].includes(job.status))
  const people: AssignPick | null =
    draftPeople ?? (job ? { annotator: job.annotator, qc1_reviewer: job.qc1_reviewer } : null)
  const deadlineChanged = Boolean(job && draftDeadline !== null && draftDeadline !== toDateInput(job.deadline))
  // Mỗi vị trí (Anno / QC1) chỉ một người: đủ cả hai thì không thêm được nữa — phải loại người cũ trước.
  // Ô "+" chỉ giao vị trí của bước hiện tại: bước Anno → Anno, bước QC1 → QC1 (QC2 giao bằng "Giao QC2").
  const stage = job ? jobStage(job) : null
  const hasQc2 = Boolean((job?.qc2?.auditor && job.qc2.result === 'pending') || draftQc2)
  const full =
    stage === 'anno'
      ? Boolean(people?.annotator)
      : stage === 'qc1'
        ? Boolean(people?.qc1_reviewer)
        : stage === 'qc2'
          ? hasQc2
          : true
  const remove = (slot: keyof AssignPick) => people && setDraftPeople({ ...people, [slot]: null })

  // Có thay đổi thật so với dữ liệu đang lưu (gỡ rồi chọn lại đúng người cũ thì không tính).
  const peopleChanged = {
    annotator: Boolean(job && draftPeople && (job.annotator?.id ?? null) !== (draftPeople.annotator?.id ?? null)),
    qc1_reviewer: Boolean(
      job && draftPeople && (job.qc1_reviewer?.id ?? null) !== (draftPeople.qc1_reviewer?.id ?? null),
    ),
  }
  const hasChanges = peopleChanged.annotator || peopleChanged.qc1_reviewer || deadlineChanged || Boolean(draftQc2)

  const canClose = () => !hasChanges || window.confirm('Job còn thay đổi chưa lưu. Đóng và bỏ các thay đổi này?')

  async function save() {
    if (!job || !hasChanges) return
    const ok = await run(async () => {
      if (draftPeople && (peopleChanged.annotator || peopleChanged.qc1_reviewer)) {
        await bulkAssign(orgId, [job.id], {
          annotator: draftPeople.annotator?.id ?? null,
          qc1_reviewer: draftPeople.qc1_reviewer?.id ?? null,
        })
      }
      if (deadlineChanged) await setJobDeadline(orgId, job.id, fromDateInput(draftDeadline ?? ''))
      if (draftQc2) await assignQc2(orgId, job.id, draftQc2.id)
      return true
    }, 'Đã lưu thay đổi')
    if (ok) {
      setDraftPeople(null)
      setDraftDeadline(null)
      setDraftQc2(null)
      retry()
      onChanged()
    }
  }

  return (
    <Drawer
      title={job ? `Job ${job.code}` : 'Job'}
      subtitle={job ? `${job.batch_name} · ${job.dataset_name}` : undefined}
      onClose={onClose}
      canClose={canClose}
      footer={
        job && (
          <>
            {job.cvat_url && (
              <a
                href={job.cvat_url}
                target="_blank"
                rel="noreferrer"
                className="inline-flex h-11 items-center gap-1.5 rounded-full border border-[#E3E2E3] px-4 text-sm font-medium text-[#141414]! hover:bg-[#F7F7F7]">
                <LinkExternal01 className="size-4" /> Mở CVAT
              </a>
            )}
            {editable && (
              <Button variant="primary" className="h-11 flex-1" onClick={save} disabled={!hasChanges || pending}>
                Lưu
              </Button>
            )}
          </>
        )
      }>
      {isLoading && <Loading />}
      {error != null && (
        <div className="p-6">
          <ErrorBox message={getErrorMessage(error)} onRetry={retry} />
        </div>
      )}
      {job && people && (
        <>
          {hasChanges && (
            <div
              role="status"
              className="sticky top-0 z-10 flex items-center gap-2 border-b border-[#FEDF89] bg-[#FFFAEB] px-6 py-2 text-sm font-medium text-[#B54708]">
              <AlertCircle className="size-4 shrink-0" /> Có thay đổi chưa lưu
            </div>
          )}
          <dl className="px-6 py-2">
            <Row label="State">
              <StateBadge state={job.cvat_state} />
            </Row>
            <Row label="Stage">
              <StageBadge stage={job.cvat_stage} />
            </Row>
            <Row label="Trạng thái">
              <span className="flex flex-wrap gap-1.5">
                <Badge tone="gray">{job.status_label}</Badge>
                {job.is_locked && <Badge tone="pink">Đã khoá · chờ giao lại</Badge>}
                {job.rework_round > 0 && <Badge tone="orange">Trả về {job.rework_round} lần</Badge>}
              </span>
            </Row>
            <Row label="Frame">
              {job.frame_count} frame · {job.cvat_start_frame}–{job.cvat_start_frame + Math.max(job.frame_count - 1, 0)}
            </Row>
            <Row label="Object">{job.object_count}</Row>
            <Row label="Phụ trách">
              <span className="flex w-full flex-wrap items-center gap-x-4 gap-y-2">
                {people.annotator && (
                  <Holder
                    role="Anno"
                    tone="purple"
                    name={people.annotator.full_name}
                    onRemove={editable ? () => remove('annotator') : undefined}
                  />
                )}
                {people.qc1_reviewer && (
                  <Holder
                    role="QC1"
                    tone="orange"
                    name={people.qc1_reviewer.full_name}
                    onRemove={editable ? () => remove('qc1_reviewer') : undefined}
                  />
                )}
                {draftQc2 ? (
                  <Holder role="QC2" tone="blue" name={draftQc2.full_name} onRemove={() => setDraftQc2(null)} />
                ) : (
                  job.qc2?.auditor && <Holder role="QC2" tone="blue" name={job.qc2.auditor.full_name} />
                )}
                {!people.annotator && !people.qc1_reviewer && !job.qc2?.auditor && !editable && (
                  <span className="text-[#A3A3A3]">Chưa giao</span>
                )}
                {editable && (
                  <span className="group relative cursor-not-allowed has-[button:enabled]:cursor-auto">
                    <button
                      type="button"
                      onClick={() => (stage === 'qc2' ? setAssigningQc2(true) : setPicking(true))}
                      disabled={full}
                      aria-label={stage === 'qc2' ? 'Giao QC2' : 'Chọn người phụ trách'}
                      title={full ? undefined : stage === 'qc2' ? 'Giao QC2' : 'Chọn người phụ trách'}
                      className="flex size-8 items-center justify-center rounded-full border border-dashed border-[#1570EF] text-[#1570EF] hover:bg-[#EAF2FD] disabled:pointer-events-none disabled:border-[#C9C8C9] disabled:text-[#C9C8C9] disabled:hover:bg-transparent">
                      <Plus className="size-4" />
                    </button>
                    {full && (
                      <span
                        role="tooltip"
                        className="pointer-events-none absolute left-1/2 top-full z-20 mt-2 hidden w-60 -translate-x-1/2 rounded-lg bg-[#141414] px-3 py-2 text-xs leading-relaxed text-white shadow-lg group-hover:block">
                        {stage === 'anno' && (
                          <>
                            Bước Anno đã giao cho {people.annotator?.full_name}. Muốn giao lại, bấm dấu − đỏ để loại
                            người đó trước. QC1 được giao khi job sang bước QC1.
                          </>
                        )}
                        {stage === 'qc1' && (
                          <>
                            Bước QC1 đã giao cho {people.qc1_reviewer?.full_name}. Muốn giao lại, bấm dấu − đỏ để loại
                            người đó trước.
                          </>
                        )}
                        {stage === 'qc2' && (
                          <>
                            Đã chọn QC2: {(draftQc2 ?? job.qc2?.auditor)?.full_name}. Muốn đổi, bấm dấu − đỏ để bỏ
                            trước.
                          </>
                        )}
                        {stage !== 'anno' && stage !== 'qc1' && stage !== 'qc2' && (
                          <>Job đã xong các bước — không giao thêm người.</>
                        )}
                      </span>
                    )}
                  </span>
                )}
              </span>
            </Row>
            <Row label="Ngày giao">{dayMonth(job.assigned_at)}</Row>
            <Row label="Hạn">
              {draftDeadline !== null ? (
                <span className="flex items-center gap-2">
                  <Input
                    type="date"
                    className="h-9 w-44"
                    value={draftDeadline}
                    onChange={(e) => setDraftDeadline(e.target.value)}
                  />
                  <Button size="sm" onClick={() => setDraftDeadline(null)}>
                    Huỷ
                  </Button>
                </span>
              ) : (
                <span className="flex w-full items-center justify-between gap-2">
                  <span className={cx(job.is_overdue && 'font-semibold text-[#C11574]')}>
                    {dayMonth(job.deadline)}
                    {job.is_overdue && ' · quá hạn'}
                  </span>
                  {editable && (
                    <Button size="sm" onClick={() => setDraftDeadline(toDateInput(job.deadline))}>
                      Đổi hạn
                    </Button>
                  )}
                </span>
              )}
            </Row>
          </dl>
          {job.fpy && (job.fpy.measured || job.fpy.first_qc1_result) && (
            <div className="border-t border-[#ECEBEC] px-6 py-5">
              <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                <h3 className="text-lg font-bold">FPY vòng 0 (QC1)</h3>
                {job.fpy.first_qc1_result && (
                  <Badge tone={job.fpy.first_qc1_result === 'pass' ? 'green' : 'pink'}>
                    {job.fpy.first_qc1_result === 'pass' ? 'Job Pass lần đầu' : 'Job Reject lần đầu'}
                  </Badge>
                )}
              </div>
              {job.fpy.measured ? (
                <>
                  <div className="mb-2 flex flex-wrap items-baseline gap-x-3 gap-y-1 text-sm">
                    <span className="text-xl font-bold text-[#141414]">
                      {job.fpy.fpy != null ? `${String(job.fpy.fpy).replace('.', ',')}%` : '—'}
                    </span>
                    {job.fpy.edge_deviance != null && (
                      <span className="rounded-full bg-[#FEF0C7] px-2 py-0.5 text-xs font-semibold text-[#B54708]">
                        +{String(job.fpy.edge_deviance).replace('.', ',')}% Edge Deviance
                      </span>
                    )}
                    <span className="text-xs text-[#6B6B6B]">
                      {job.fpy.passed_tracks}/{job.fpy.denominator} track sạch
                      {job.fpy.missing_tracks > 0 ? ` · ${job.fpy.missing_tracks} thiếu` : ''}
                    </span>
                  </div>
                  <div className="mb-3 flex h-2 w-full overflow-hidden rounded-full bg-[#F1F0F1]">
                    <div className="h-full bg-[#17B26A]" style={{ width: `${job.fpy.fpy ?? 0}%` }} />
                    <div className="h-full bg-[#F79009]" style={{ width: `${job.fpy.edge_deviance ?? 0}%` }} />
                    <div className="h-full bg-[#C11574]" style={{ width: `${job.fpy.fail_rate ?? 0}%` }} />
                  </div>
                  {(job.fpy.unmapped_issues > 0 || job.fpy.unlinked_owner_issues > 0) && (
                    <p className="mb-3 text-xs text-[#B54708]">
                      {job.fpy.unmapped_issues > 0 && `Có ${job.fpy.unmapped_issues} issue chưa neo vào track_id. `}
                      {job.fpy.unlinked_owner_issues > 0 &&
                        `Có ${job.fpy.unlinked_owner_issues} issue từ tài khoản CVAT chưa liên kết.`}
                    </p>
                  )}
                  {job.fpy.tracks.length > 0 && (
                    <div className="max-h-56 overflow-y-auto rounded-lg border border-[#ECEBEC]">
                      <table className="w-full border-collapse text-left text-xs">
                        <thead className="sticky top-0 bg-[#FAFAFA] text-[#6B6B6B]">
                          <tr className="border-b border-[#ECEBEC]">
                            <th className="px-3 py-2 font-medium">Track / Object</th>
                            <th className="px-2 py-2 font-medium">Trạng thái</th>
                            <th className="px-2 py-2 text-right font-medium">Frame sạch</th>
                            <th className="px-3 py-2 text-right font-medium">FPY · Edge</th>
                          </tr>
                        </thead>
                        <tbody className="divide-y divide-[#F1F0F1]">
                          {job.fpy.tracks.map((tr) => (
                            <tr key={`${tr.kind}-${tr.object_id}`}>
                              <td className="px-3 py-1.5 font-mono font-medium">
                                {tr.kind === 'track' ? `Track #${tr.object_id}` : `Shape #${tr.object_id}`}
                              </td>
                              <td className="px-2 py-1.5">
                                <Badge tone={tr.status === 'pass' ? 'green' : tr.status === 'edge' ? 'orange' : 'pink'}>
                                  {tr.status === 'pass' ? 'Pass' : tr.status === 'edge' ? 'Edge' : 'Fail'}
                                </Badge>
                              </td>
                              <td className="px-2 py-1.5 text-right font-mono text-[#525252]">
                                {tr.pass_frames}/{tr.active_frames}f
                              </td>
                              <td className="px-3 py-1.5 text-right font-mono">
                                <b>{tr.fpy != null ? `${String(tr.fpy).replace('.', ',')}%` : '—'}</b>
                                {tr.edge_deviance != null && tr.edge_deviance > 0 && (
                                  <span className="ml-1 text-[#B54708]">
                                    +{String(tr.edge_deviance).replace('.', ',')}%
                                  </span>
                                )}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                </>
              ) : (
                <p className="text-xs text-[#6B6B6B]">
                  Chưa có snapshot track vòng 0 (job được kiểm trước khi bật đo track FPY).
                </p>
              )}
            </div>
          )}
          <div className="border-t border-[#ECEBEC] px-6 py-5">
            <h3 className="mb-4 text-lg font-bold">Lịch sử</h3>
            <Steps steps={job.steps} />
          </div>
        </>
      )}
      {assigningQc2 && job && (
        <AssignQc2Dialog
          job={job}
          onClose={() => setAssigningQc2(false)}
          onPick={(user) => {
            setDraftQc2(user)
            setAssigningQc2(false)
          }}
        />
      )}
      {picking && job && (
        <AssignJobsDialog
          jobs={[job]}
          taskName={job.batch_name}
          initial={people ?? undefined}
          onClose={() => setPicking(false)}
          onPick={(pick) => {
            setDraftPeople(pick)
            setPicking(false)
          }}
        />
      )}
    </Drawer>
  )
}

function Holder({
  role,
  tone,
  name,
  onRemove,
}: {
  role: string
  tone: 'purple' | 'orange' | 'blue'
  name: string
  onRemove?: () => void
}) {
  return (
    <span className="relative flex items-center gap-1.5 rounded-full border border-[#ECEBEC] py-1 pl-1.5 pr-3">
      <Badge tone={tone}>{role}</Badge>
      <Person name={name} size="sm" />
      {onRemove && (
        <button
          type="button"
          onClick={onRemove}
          aria-label={`Loại ${name} khỏi vị trí ${role}`}
          title={`Loại ${name} khỏi vị trí ${role}`}
          className="absolute -right-1.5 -top-1.5 flex size-5 items-center justify-center rounded-full bg-[#D92D20] text-white shadow ring-2 ring-white hover:bg-[#B42318]">
          <Minus className="size-3" />
        </button>
      )}
    </span>
  )
}

function Row({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex min-h-12 items-center gap-4 border-b border-[#F1F0F1] py-2 last:border-b-0">
      <dt className="w-24 shrink-0 text-sm text-[#6B6B6B]">{label}</dt>
      <dd className="flex min-w-0 flex-1 items-center text-sm">{children}</dd>
    </div>
  )
}

/** "Lịch sử": mỗi bước công việc theo thời gian — kể cả các lần trả về và làm lại — rồi bước đang làm, bước chưa tới. */
export function Steps({ steps }: { steps: JobStep[] }) {
  const currentIndex = steps.findIndex((s) => s.state === 'current' || s.state === 'todo')
  const reached = (i: number) => currentIndex === -1 || i < currentIndex
  return (
    <ol>
      {steps.map((step, i) => {
        const pink = step.state === 'returned'
        const muted = step.state === 'todo' || step.state === 'removed'
        return (
          <li key={i} className="relative flex gap-3 pb-5 last:pb-0">
            {i < steps.length - 1 && (
              <span
                className={cx(
                  'absolute left-[7px] top-5 h-[calc(100%-12px)] w-0.5',
                  reached(i + 1) ? 'bg-[#1570EF]' : 'bg-[#E3E2E3]',
                )}
              />
            )}
            <span className="relative z-10 mt-0.5 flex size-4 shrink-0 items-center justify-center">
              {step.state === 'done' && (
                <span className="flex size-4 items-center justify-center rounded-full bg-[#1570EF]">
                  <Check className="size-2.5 text-white" />
                </span>
              )}
              {step.state === 'returned' && <span className="size-3.5 rounded-full bg-[#C11574]" />}
              {step.state === 'removed' && (
                <span className="size-3.5 rounded-full border-2 border-[#A3A3A3] bg-[#EFEFEF]" />
              )}
              {step.state === 'current' && (
                <span className="flex size-4 items-center justify-center rounded-full border-2 border-[#1570EF] bg-white">
                  <span className="size-1.5 rounded-full bg-[#1570EF]" />
                </span>
              )}
              {step.state === 'todo' && <span className="size-4 rounded-full border-2 border-[#A3A3A3] bg-white" />}
            </span>
            <span className="w-24 shrink-0 text-sm text-[#6B6B6B]">{step.at ? dayMonthTime(step.at) : '—'}</span>
            <span className="w-36 shrink-0">
              <span className={cx('block text-sm font-semibold', pink && 'text-[#C11574]', muted && 'text-[#A3A3A3]')}>
                {step.label}
              </span>
              {step.sub && (
                <span className={cx('block text-xs', pink ? 'text-[#C11574]' : 'text-[#6B6B6B]')}>
                  {pink ? `(${step.sub})` : step.sub}
                </span>
              )}
            </span>
            <span className="min-w-0 flex-1 truncate text-sm">
              {step.who ? (
                <span className={cx('[&_span]:font-normal', muted && 'opacity-60')}>
                  <Person name={step.who.full_name} size="sm" />
                </span>
              ) : (
                <span className="text-[#A3A3A3]">—</span>
              )}
            </span>
          </li>
        )
      })}
    </ol>
  )
}
