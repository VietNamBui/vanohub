import { SearchLg } from '@untitledui/icons'
import { useState } from 'react'
import { getErrorMessage } from '../../../shared/api/errors'
import type { UserBrief } from '../../../shared/api/types'
import { useRequest } from '../../../shared/hooks/useRequest'
import { dayMonth, formatNumber } from '../../../shared/ui/format'
import { Avatar, Badge, Button, CancelButton, Loading, Modal, Notice, Ring } from '../../../shared/ui/primitives'
import { cx } from '../../../utils/cx'
import type { Job } from '../../jobs/types'
import { useProject } from '../../projects/projectContext'
import { bulkAssign, getCandidates, listDataTasks } from '../api'
import { jobStage } from '../pipeline'
import type { Candidate } from '../types'
import { toast } from '../../../shared/ui/toast'

export interface AssignPick {
  annotator: UserBrief | null
  qc1_reviewer: UserBrief | null
}

/**
 * "Giao job": chọn Anno và QC1 cho các job đã chọn. Hiện số job mỗi người đang giữ và sản lượng hôm nay
 * so với KPI để PM chia việc. Job quá hạn: người phụ trách cũ bị gỡ, job được mở khoá.
 *
 * Có `onPick` → chỉ CHỌN người rồi trả về (nơi gọi tự lưu, vd. nút "Lưu" ở chi tiết job); không gọi API.
 * Khi đó chỉ hiện vị trí còn trống: mỗi vị trí (Anno / QC1) chỉ một người — muốn đổi phải loại người cũ trước.
 */
export default function AssignJobsDialog({
  jobs,
  taskName,
  onClose,
  onDone,
  onPick,
  initial,
}: {
  jobs: Job[]
  taskName: string
  onClose: () => void
  onDone?: () => void
  onPick?: (pick: AssignPick) => void
  initial?: AssignPick
}) {
  const { projectId: orgId } = useProject()
  const { data, isLoading } = useRequest(`candidates:${orgId}`, () => getCandidates(orgId))
  const single = jobs.length === 1 ? jobs[0] : null
  const [anno, setAnno] = useState<number | null>(initial?.annotator?.id ?? single?.annotator?.id ?? null)
  const [qc1, setQc1] = useState<number | null>(initial?.qc1_reviewer?.id ?? single?.qc1_reviewer?.id ?? null)
  const [pending, setPending] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const overdue = jobs.filter((j) => j.is_overdue || j.is_locked)
  const frames = jobs.reduce((s, j) => s + j.frame_count, 0)
  // Chỉ giao vị trí của bước job đang ở: job ở bước Anno → chọn Anno; job ở bước QC1 → chọn QC1
  // (QC1 giao khi job đã sang QC1). Chế độ chọn (onPick): vị trí đã có người thì khoá (không hiện cột).
  const annoJobs = jobs.filter((j) => jobStage(j) === 'anno')
  const qc1Jobs = jobs.filter((j) => jobStage(j) === 'qc1')
  const showAnno = annoJobs.length > 0 && (!onPick || !initial?.annotator)
  const showQc1 = qc1Jobs.length > 0 && (!onPick || !initial?.qc1_reviewer)
  // Task đã giao cho một team → chỉ chọn Anno trong team đó (các job chọn phải cùng một team).
  const tasks = useRequest(`data-tasks:${orgId}`, () => listDataTasks(orgId)).data
  const jobTeams = [...new Set(annoJobs.map((j) => tasks?.find((t) => t.id === j.batch)?.team ?? null))]
  const team =
    jobTeams.length === 1 && jobTeams[0] !== null
      ? { id: jobTeams[0], name: tasks?.find((t) => t.team === jobTeams[0])?.team_name ?? 'team' }
      : null
  const unlinked = [...(data?.anno ?? []), ...(data?.qc1 ?? [])].find(
    (c) => (c.user.id === anno || c.user.id === qc1) && !c.cvat_linked,
  )

  async function submit() {
    if ((!showAnno || anno === null) && (!showQc1 || qc1 === null)) {
      return setError(showAnno && showQc1 ? 'Chọn Anno hoặc QC1.' : showAnno ? 'Chọn Anno.' : 'Chọn QC1.')
    }
    if (anno !== null && anno === qc1) return setError('Luật bốn mắt: QC1 không được là Anno của chính job đó.')
    if (onPick) {
      const find = (list: Candidate[] | undefined, id: number | null) =>
        list?.find((c) => c.user.id === id)?.user ?? null
      const picked = {
        annotator: showAnno ? find(data?.anno, anno) : (initial?.annotator ?? null),
        qc1_reviewer: showQc1 ? find(data?.qc1, qc1) : (initial?.qc1_reviewer ?? null),
      }
      if (picked.annotator && picked.annotator.id === picked.qc1_reviewer?.id) {
        return setError('Luật bốn mắt: QC1 không được là Anno của chính job đó.')
      }
      return onPick(picked)
    }
    setPending(true)
    setError(null)
    try {
      // Anno chỉ giao cho job ở bước Anno, QC1 chỉ giao cho job ở bước QC1.
      if (showAnno && anno !== null)
        await bulkAssign(
          orgId,
          annoJobs.map((j) => j.id),
          { annotator: anno },
        )
      if (showQc1 && qc1 !== null)
        await bulkAssign(
          orgId,
          qc1Jobs.map((j) => j.id),
          { qc1_reviewer: qc1 },
        )
      toast.success(`Đã giao ${jobs.length} job`)
      onDone?.()
    } catch (e) {
      setError(getErrorMessage(e))
    } finally {
      setPending(false)
    }
  }

  return (
    <Modal
      title={onPick ? 'Chọn người phụ trách' : 'Giao job'}
      subtitle={`${taskName} · ${jobs.length} job đã chọn · ${formatNumber(frames)} frame`}
      width="max-w-[820px]"
      onClose={onClose}
      footer={
        <>
          <CancelButton />
          <Button variant="primary" onClick={submit} disabled={pending}>
            {onPick ? 'Chọn' : `Giao ${jobs.length} job`}
          </Button>
        </>
      }>
      <div className="mb-5 flex flex-wrap items-center gap-2">
        {jobs.slice(0, 12).map((j) => (
          <span key={j.id} className="rounded-full bg-[#F1F0F1] px-3 py-1.5 font-semibold">
            {j.code}
          </span>
        ))}
        {jobs.length > 12 && <span className="text-sm text-[#6B6B6B]">+{jobs.length - 12} job</span>}
        {overdue.length > 0 && (
          <span className="text-sm text-[#6B6B6B]">
            quá hạn {dayMonth(overdue[0].deadline)} · người phụ trách cũ sẽ bị gỡ
          </span>
        )}
      </div>
      {!showAnno && !showQc1 && (
        <Notice tone="orange">
          Job đã qua bước Anno / QC1 — giao QC2 bằng nút "Giao QC2", không giao Anno / QC1 ở đây.
        </Notice>
      )}
      {isLoading && <Loading />}
      {data && (
        <div className={cx('grid gap-5', showAnno && showQc1 && 'md:grid-cols-2')}>
          {showAnno && (
            <div>
              <CandidateColumn
                label="Anno"
                tone="purple"
                unit="object"
                kpi={`KPI ${data.targets.anno} object/ngày`}
                items={data.anno.filter(
                  (c) => c.user.id !== (showQc1 ? qc1 : initial?.qc1_reviewer?.id) && (!team || c.team?.id === team.id),
                )}
                empty={team ? `${team.name} chưa có ai ở vị trí Anno.` : undefined}
                value={anno}
                onChange={setAnno}
              />
              {team && (
                <p className="mt-2 text-xs text-[#6B6B6B]">
                  Chỉ hiện Anno của <b>{team.name}</b> — task đã giao cho team này.
                </p>
              )}
            </div>
          )}
          {showQc1 && (
            <CandidateColumn
              label="QC1"
              tone="orange"
              unit="job"
              kpi={`KPI ${data.targets.qc1} job/ngày`}
              items={data.qc1.filter((c) => c.user.id !== (showAnno ? anno : initial?.annotator?.id))}
              value={qc1}
              onChange={setQc1}
            />
          )}
        </div>
      )}
      <div className="mt-4 space-y-2">
        {unlinked && (
          <Notice tone="orange">
            {unlinked.user.full_name} chưa liên kết CVAT — vẫn giao được, job hiện trên CVAT khi họ liên kết xong.
          </Notice>
        )}
        {error && <Notice tone="pink">{error}</Notice>}
      </div>
    </Modal>
  )
}

/** Bỏ dấu tiếng Việt + chữ thường để tìm "nguyen van a" vẫn ra "Nguyễn Văn A". */
const fold = (text: string) =>
  text
    .normalize('NFD')
    .replace(/[\u0300-\u036f]/g, '')
    .replace(/đ/g, 'd')
    .replace(/Đ/g, 'd')
    .toLowerCase()

export function CandidateColumn({
  label,
  tone,
  unit,
  kpi,
  items,
  value,
  onChange,
  empty,
}: {
  label: string
  tone: 'purple' | 'orange' | 'blue'
  unit: 'object' | 'job'
  kpi: string
  items: Candidate[]
  value: number | null
  onChange: (id: number) => void
  /** Câu hiện khi không có ai (mặc định "Chưa có ai ở vị trí …"). */
  empty?: string
}) {
  const [query, setQuery] = useState('')
  const q = fold(query.trim())
  const shown = q ? items.filter((c) => fold(`${c.user.full_name} ${c.user.username}`).includes(q)) : items
  return (
    <div>
      <div className="mb-3 flex items-center justify-between">
        <Badge tone={tone} className="px-3 py-1 text-sm">
          {label}
        </Badge>
        <span className="text-sm text-[#6B6B6B]">{kpi}</span>
      </div>
      {items.length > 0 && (
        <label className="mb-3 flex h-10 items-center gap-2 rounded-full border border-[#E3E2E3] bg-white px-4 focus-within:border-[#1570EF]">
          <SearchLg className="size-4 shrink-0 text-[#6B6B6B]" />
          <input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder={`Tìm ${label} theo tên hoặc tài khoản…`}
            aria-label={`Tìm ${label}`}
            className="min-w-0 flex-1 bg-transparent text-sm outline-none placeholder:text-[#A3A3A3]"
          />
          {query && (
            <button type="button" onClick={() => setQuery('')} className="text-xs text-[#6B6B6B] hover:text-[#141414]">
              Xoá
            </button>
          )}
        </label>
      )}
      <div className="max-h-[360px] space-y-2.5 overflow-y-auto pr-1">
        {items.length === 0 && <p className="text-sm text-[#6B6B6B]">{empty ?? `Chưa có ai ở vị trí ${label}.`}</p>}
        {items.length > 0 && shown.length === 0 && (
          <p className="py-4 text-center text-sm text-[#6B6B6B]">Không tìm thấy "{query.trim()}".</p>
        )}
        {shown.map((c) => {
          const percent = c.target ? Math.round((c.today * 100) / c.target) : 0
          const overloaded = c.status === 'overloaded'
          return (
            <button
              key={c.user.id}
              type="button"
              onClick={() => onChange(c.user.id)}
              className={cx(
                'flex w-full items-center gap-3 rounded-2xl border px-4 py-3 text-left transition-colors',
                value === c.user.id ? 'border-[#1570EF] bg-[#EAF2FD]' : 'border-[#ECEBEC] hover:bg-[#FAFAFA]',
              )}>
              <span
                className={cx(
                  'flex size-5 shrink-0 items-center justify-center rounded-full border-2',
                  value === c.user.id ? 'border-[#1570EF]' : 'border-[#A3A3A3]',
                )}>
                {value === c.user.id && <span className="size-2.5 rounded-full bg-[#1570EF]" />}
              </span>
              <Avatar name={c.user.full_name} />
              <span className="min-w-0 flex-1">
                <span className="block truncate text-[15px] font-semibold">{c.user.full_name}</span>
                <span className={cx('block truncate text-sm', overloaded ? 'text-[#E04F16]' : 'text-[#6B6B6B]')}>
                  Giữ {c.held_total} job · {formatNumber(c.today)}/{formatNumber(c.target)} {unit}
                  {overloaded ? ' · Quá tải' : ''}
                </span>
              </span>
              <Ring value={percent} tone={percent >= 100 ? 'green' : 'blue'} size={30} />
            </button>
          )
        })}
      </div>
    </div>
  )
}
