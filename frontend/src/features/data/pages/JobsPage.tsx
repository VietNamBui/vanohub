import { CheckSquare, ChevronLeft, ChevronRight, Clock, FilterLines, PackageCheck, SearchLg, ShieldTick, Users01, XClose } from '@untitledui/icons'
import { useMemo, useState } from 'react'
import { Link, useSearchParams } from 'react-router'
import { getErrorMessage } from '../../../shared/api/errors'
import { useAction } from '../../../shared/hooks/useAction'
import { useRequest } from '../../../shared/hooks/useRequest'
import { dayMonth, daysLeft } from '../../../shared/ui/format'
import {
  Badge, Button, CancelButton, Card, Checkbox, EmptyRow, ErrorBox, Loading, Modal, Notice, PageHeader, Segmented, Select, Table, Td, Th,
} from '../../../shared/ui/primitives'
import { cx } from '../../../utils/cx'
import type { Job } from '../../jobs/types'
import { useProject } from '../../projects/projectContext'
import { listJobIssues } from '../../quality/api'
import { listTeams } from '../../teams/api'
import { autoAssignJobs, listDataTasks, listTaskJobs } from '../api'
import { JobPeople, StateBadge } from '../components'
import AssignJobsDialog from '../dialogs/AssignJobsDialog'
import JobDrawer from '../dialogs/JobDrawer'
import { AssignQc2Dialog, DeliverDialog } from '../dialogs/QueueDialogs'
import { FilterMenu } from '../FilterMenu'
import { BUCKET_LABEL, jobBucket, jobStage, type JobStageKey, type PipelineBucket } from '../pipeline'
import type { AutoAssignResult } from '../types'

const PAGE_SIZE = 12
const CVAT_STATES = ['new', 'in progress', 'rejected', 'completed'] as const

const STAGES: { key: JobStageKey; label: string; dot: string; badge: string }[] = [
  { key: 'anno', label: 'Anno', dot: 'bg-[#7A5AF8]', badge: 'bg-[#F4F3FF] text-[#5925DC]' },
  { key: 'qc1', label: 'QC1', dot: 'bg-[#EF6820]', badge: 'bg-[#FEF6EE] text-[#C4320A]' },
  { key: 'qc2', label: 'QC2', dot: 'bg-[#15B79E]', badge: 'bg-[#F0FDF9] text-[#107569]' },
  { key: 'done', label: 'Hoàn thành', dot: 'bg-[#17B26A]', badge: 'bg-[#ECFDF3] text-[#067647]' },
]
const BUCKETS: PipelineBucket[] = ['unassigned', 'waiting', 'doing']

/** Cờ "Cần chú ý": bật nhiều cờ cùng lúc = job phải khớp tất cả. */
const FLAGS: { key: string; label: string; test: (j: Job) => boolean }[] = [
  { key: 'rework', label: 'Rework', test: (j) => j.rework_round > 0 },
  { key: 'overdue', label: 'Quá hạn', test: (j) => j.is_overdue },
  { key: 'locked', label: 'Bị khoá', test: (j) => j.is_locked },
  { key: 'escalated', label: 'Escalated', test: (j) => j.is_escalated },
]

/** Những người đang giữ job (Anno / QC1 / QC2) — dùng cho bộ lọc "Nhân sự". */
const holders = (j: Job) => [j.annotator, j.qc1_reviewer, j.qc2?.result === 'pending' ? j.qc2.auditor : null].filter((u): u is NonNullable<typeof u> => Boolean(u))

/**
 * Dữ liệu › Job — lọc theo luồng làm việc: Bước (Anno / QC1 / QC2 / Hoàn thành) → Tình trạng
 * (Chưa assign / Chưa bắt đầu / Đang làm), cờ cần chú ý, nhân sự, mã job, State CVAT; xem mọi task hoặc một task.
 * Mọi bộ lọc nằm trên URL nên mở từ Data Queue trên Dashboard (?pipeline=qc1_waiting…) vẫn đúng.
 * Chế độ "Chọn nhiều": Giao job (Anno / QC1), Giao QC2 (1 job ở bước QC2), Bàn giao (job đã duyệt).
 */
export default function JobsPage() {
  const { projectId: orgId, can } = useProject()
  const [params, setParams] = useSearchParams()
  const tasks = useRequest(`data-tasks:${orgId}`, () => listDataTasks(orgId))
  const taskId = params.get('task') ? Number(params.get('task')) : null
  const task = tasks.data?.find((t) => t.id === taskId) ?? null
  const teamParam = params.get('team')
  const noTeam = teamParam === 'none'
  const teamId = teamParam && !noTeam ? Number(teamParam) : null
  const teams = useRequest(`teams:${orgId}`, () => listTeams(orgId)).data ?? []
  const team = teams.find((t) => t.id === teamId) ?? null
  // Team của job = team được giao task chứa job đó.
  const taskTeam = useMemo(() => new Map((tasks.data ?? []).map((t) => [t.id, t.team])), [tasks.data])
  const taskOptions = (tasks.data ?? []).filter((t) => (noTeam ? !t.team : !teamId || t.team === teamId))
  const openJob = params.get('job') ? Number(params.get('job')) : null

  // Bộ lọc đọc từ URL (?pipeline= cũ của Data Queue = stage + status; ?status=unclear hoặc ?issue_status=unclear = issue chưa rõ).
  const [legacyStage, legacyStatus] = (params.get('pipeline') ?? '').split('_')
  const stage = (params.get('stage') ?? (legacyStage || null)) as JobStageKey | null
  const rawStatus = params.get('status')
  const urlUnclear = rawStatus === 'unclear' || params.get('issue_status') === 'unclear'
  const status = (rawStatus && rawStatus !== 'unclear' ? rawStatus : (legacyStatus || null)) as PipelineBucket | null
  const flagParam = params.get('flag') ?? ''
  const flags = useMemo(() => {
    const parsed = flagParam.split(',').filter(Boolean)
    return urlUnclear && !parsed.includes('unclear') ? [...parsed, 'unclear'] : parsed
  }, [flagParam, urlUnclear])
  const person = params.get('person') ? Number(params.get('person')) : null
  const cvatState = params.get('cvat')
  const query = params.get('q') ?? ''
  const fromQueue = params.has('pipeline') || params.get('from') === 'queue'

  const jobs = useRequest(`task-jobs:${orgId}:${taskId ?? 'all'}`, () => listTaskJobs(orgId, { batch: taskId ?? undefined }))
  const unclearIssues = useRequest(`unclear-issues:${orgId}`, () => listJobIssues(orgId, { status: 'unclear', page_size: 500 }))
  const unclearJobIds = useMemo(
    () => new Set((unclearIssues.data?.results ?? []).map((issue) => issue.job)),
    [unclearIssues.data],
  )
  const attentionFlags = useMemo(
    () => [...FLAGS, { key: 'unclear', label: 'Issue chưa rõ', test: (j: Job) => unclearJobIds.has(j.id) }],
    [unclearJobIds],
  )
  const [page, setPage] = useState(1)
  const [selected, setSelected] = useState<Set<number>>(new Set())
  // Chế độ "Chọn nhiều": chỉ khi bật mới hiện ô tick; tắt thì mỗi hàng là một liên kết mở chi tiết job.
  const [selecting, setSelecting] = useState(false)
  const [assigning, setAssigning] = useState<Job[] | null>(null)
  const [assigningQc2, setAssigningQc2] = useState<Job | null>(null)
  const [delivering, setDelivering] = useState<Job[] | null>(null)
  const [autoAssignOpen, setAutoAssignOpen] = useState(false)

  const all = useMemo(() => jobs.data?.results ?? [], [jobs.data])
  // Lọc "nền" (mọi thứ trừ Team / Bước / Tình trạng) → số đếm trên các nút đúng với bộ lọc còn lại.
  const common = useMemo(() => {
    const q = query.trim().toUpperCase().replace(/^J-/, '')
    return all.filter((j) =>
      (!q || (j.code ?? j.name).toUpperCase().replace(/^J-/, '').includes(q) || (j.batch_name ?? '').toUpperCase().includes(q))
      && (!person || holders(j).some((u) => u.id === person))
      && (!cvatState || j.cvat_state === cvatState)
      && flags.every((f) => attentionFlags.find((x) => x.key === f)?.test(j) ?? true))
  }, [all, query, person, cvatState, flags, attentionFlags])
  const teamOf = (j: Job) => taskTeam.get(j.batch) ?? null
  const base = noTeam ? common.filter((j) => !teamOf(j)) : teamId ? common.filter((j) => teamOf(j) === teamId) : common
  const inStage = stage ? base.filter((j) => jobStage(j) === stage) : base
  const shown = status && stage && stage !== 'done' ? inStage.filter((j) => jobBucket(j) === status) : inStage
  const people = useMemo(() => {
    const map = new Map<number, string>()
    all.forEach((j) => holders(j).forEach((u) => map.set(u.id, u.full_name)))
    return [...map].sort((a, b) => a[1].localeCompare(b[1], 'vi'))
  }, [all])

  const pages = Math.max(1, Math.ceil(shown.length / PAGE_SIZE))
  const pageItems = shown.slice((page - 1) * PAGE_SIZE, page * PAGE_SIZE)
  const selectable = (job: Job) => job.status !== 'delivered'
  const selectedJobs = all.filter((j) => selected.has(j.id))
  const pageSelectable = pageItems.filter(selectable)
  const allOnPage = pageSelectable.length > 0 && pageSelectable.every((j) => selected.has(j.id))
  const canAssign = can('manage_jobs')
  const canDeliver = can('manage_delivery')
  // Thao tác theo các job đang chọn (trước ở trang "Hàng đợi"):
  const assignable = selectedJobs.filter((j) => j.status !== 'approved')
  const qc2Job = selectedJobs.length === 1 && selectedJobs[0].status === 'pending_qc2' ? selectedJobs[0] : null
  const deliverable = selectedJobs.length > 0 && selectedJobs.every((j) => j.status === 'approved')
  const filtering = Boolean(stage || status || flags.length || person || cvatState || query || teamParam)

  /** Đổi một / nhiều tham số lọc trên URL (null = bỏ), về trang 1, bỏ chọn. */
  const update = (changes: Record<string, string | null>) => {
    setPage(1)
    setSelected(new Set())
    setParams((prev) => {
      const next = new URLSearchParams(prev)
      next.delete('pipeline')
      if (fromQueue) next.set('from', 'queue')
      for (const [k, v] of Object.entries(changes)) {
        if (v) next.set(k, v)
        else next.delete(k)
      }
      return next
    }, { replace: true })
  }
  const clearFilters = () => update({ stage: null, status: null, issue_status: null, flag: null, person: null, cvat: null, q: null, team: null })
  const setJob = (id: number | null) => setParams((prev) => {
    const next = new URLSearchParams(prev)
    if (id) next.set('job', String(id))
    else next.delete('job')
    return next
  }, { replace: true })
  const toggle = (id: number, on: boolean) => setSelected((prev) => {
    const next = new Set(prev)
    if (on) next.add(id)
    else next.delete(id)
    return next
  })
  const left = daysLeft(task?.deadline)

  return (
    <>
      <PageHeader
        title={task?.name ?? 'Job'}
        crumbs={[
          { label: 'Dữ liệu', to: `/projects/${orgId}/data/projects` },
          ...(fromQueue ? [{ label: 'Dashboard', to: `/projects/${orgId}/dashboard` }] : []),
          ...(task ? [{ label: task.dataset_name, to: `/projects/${orgId}/data/tasks?project=${task.dataset}` }, { label: task.name }] : [{ label: 'Job' }]),
        ]}
        actions={<>
          {task?.deadline && (
            <span className={cx('inline-flex h-10 items-center gap-2 rounded-full px-4 text-sm font-semibold',
              left !== null && left <= 1 ? 'bg-[#FDEAF4] text-[#C11574]' : 'bg-[#EAF2FD] text-[#175CD3]')}>
              <Clock className="size-4" />
              Hạn {dayMonth(task.deadline)} · {left !== null && left >= 0 ? `còn ${left} ngày` : `quá ${Math.abs(left ?? 0)} ngày`}
            </span>
          )}
          {tasks.data && tasks.data.length > 0 && (
            <Select className="h-10 w-56 rounded-full" value={taskId ?? ''} aria-label="Chọn task"
                    onChange={(e) => update({ task: e.target.value || null })}>
              <option value="">{teamId ? 'Mọi task của team' : noTeam ? 'Mọi task chưa giao team' : 'Tất cả task'}</option>
              {taskOptions.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
            </Select>
          )}
          {canAssign && (
            <>
              <Button variant="secondary" icon={<Users01 className="size-4" />} onClick={() => setAutoAssignOpen(true)}>
                Phân bổ tự động
              </Button>
            </>
          )}
        </>}
      />
      <Card bodyClassName="p-5">
        {/* Hàng 1: tìm mã job, nhân sự, State CVAT, chọn nhiều. */}
        <div className="flex flex-wrap items-center gap-2">
          <label className="flex h-9 w-64 items-center gap-2 rounded-full border border-[#E3E2E3] bg-white px-3.5 focus-within:border-[#1570EF]">
            <SearchLg className="size-4 shrink-0 text-[#6B6B6B]" />
            <input value={query} onChange={(e) => update({ q: e.target.value || null })} placeholder="Tìm mã job hoặc task…"
                   aria-label="Tìm mã job" className="min-w-0 flex-1 bg-transparent text-sm outline-none placeholder:text-[#A3A3A3]" />
          </label>
          <Select className="h-9 w-52 rounded-full text-sm" value={person ?? ''} aria-label="Lọc theo nhân sự"
                  onChange={(e) => update({ person: e.target.value || null })}>
            <option value="">Mọi nhân sự</option>
            {people.map(([id, name]) => <option key={id} value={id}>{name}</option>)}
          </Select>
          <Select className="h-9 w-44 rounded-full text-sm" value={cvatState ?? ''} aria-label="Lọc theo State CVAT"
                  onChange={(e) => update({ cvat: e.target.value || null })}>
            <option value="">State CVAT: tất cả</option>
            {CVAT_STATES.map((s) => <option key={s} value={s}>State: {s}</option>)}
          </Select>
          {canAssign && (
            <Button size="sm" variant={selecting ? 'primary' : 'secondary'} className="ml-auto" icon={!selecting ? <CheckSquare className="size-4" /> : undefined}
                    onClick={() => { setSelecting(!selecting); setSelected(new Set()) }}>
              {selecting ? 'Xong' : 'Chọn nhiều'}
            </Button>
          )}
        </div>

        {/* Hàng 2: Team · Bước · Tình trạng · Cần chú ý — mỗi nút bấm mới mở danh sách lựa chọn. */}
        <div className="mt-3 flex flex-wrap items-center gap-2">
          {teams.length > 0 && (
            <FilterMenu label="Team" value={teamParam ? [teamParam] : []} allCount={common.length}
                        onChange={([v]) => update({ team: v ?? null, task: null })}
                        options={[
                          ...teams.map((t) => ({ value: String(t.id), label: t.name, count: common.filter((j) => teamOf(j) === t.id).length })),
                          { value: 'none', label: 'Chưa giao team', count: common.filter((j) => !teamOf(j)).length },
                        ]} />
          )}
          <FilterMenu label="Bước" value={stage ? [stage] : []} allCount={base.length}
                      onChange={([v]) => update({ stage: v ?? null, status: null })}
                      options={STAGES.map((s) => ({ value: s.key, label: s.label, dot: s.dot, count: base.filter((j) => jobStage(j) === s.key).length }))} />
          {stage && stage !== 'done' && (
            <FilterMenu label="Tình trạng" value={status ? [status] : []} allCount={inStage.length}
                        onChange={([v]) => update({ status: v ?? null })}
                        options={BUCKETS.map((b) => ({ value: b, label: BUCKET_LABEL[b], warn: b === 'unassigned', count: inStage.filter((j) => jobBucket(j) === b).length }))} />
          )}
          <FilterMenu label="Cần chú ý" multiple allLabel="Không" value={flags}
                      onChange={(v) => update({
                        flag: v.join(',') || null,
                        ...(rawStatus === 'unclear' && !v.includes('unclear') ? { status: null } : {}),
                        ...(params.get('issue_status') === 'unclear' && !v.includes('unclear') ? { issue_status: null } : {}),
                      })}
                      options={attentionFlags.map((f) => ({ value: f.key, label: f.label, warn: true, count: base.filter(f.test).length }))} />
        </div>

        {/* Tóm tắt kết quả + xoá lọc. */}
        <div className="mt-3 flex flex-wrap items-center gap-3 text-sm">
          <span className="flex items-center gap-1.5 text-[#525252]">
            <FilterLines className="size-4" /><b className="text-[#141414]">{shown.length}</b> job
            {(team || noTeam) && <span className="rounded-full bg-[#F4F3FF] px-2 py-0.5 text-xs font-semibold text-[#5925DC]">{team?.name ?? 'Chưa giao team'}</span>}
            {!taskId && <span>· {teamId ? 'mọi task của team' : noTeam ? 'mọi task chưa giao team' : 'mọi task'}</span>}
          </span>
          {filtering && <button type="button" onClick={clearFilters} className="font-semibold text-[#1570EF] hover:underline">Xoá bộ lọc</button>}
          {fromQueue && <Link to={`/projects/${orgId}/dashboard`} className="ml-auto font-semibold text-[#1570EF]! hover:underline">← Về Dashboard</Link>}
        </div>

        {selected.size > 0 && (
          <div className="mt-3 flex items-center gap-3 rounded-xl bg-[#EAF2FD] px-3 py-2">
            <Checkbox checked indeterminate onChange={() => setSelected(new Set())} />
            <span className="text-sm font-semibold text-[#1570EF]">Đã chọn {selected.size} job</span>
            <Button size="sm" icon={<XClose className="size-3.5" />} onClick={() => setSelected(new Set())}>Bỏ chọn</Button>
            <span className="ml-auto flex flex-wrap gap-2">
              {canAssign && qc2Job && (
                <Button icon={<ShieldTick className="size-4" />} onClick={() => setAssigningQc2(qc2Job)}>Giao QC2</Button>
              )}
              {canDeliver && deliverable && (
                <Button variant="primary" icon={<PackageCheck className="size-4" />} onClick={() => setDelivering(selectedJobs)}>Bàn giao {selectedJobs.length} job</Button>
              )}
              {canAssign && assignable.length > 0 && !deliverable && (
                <Button variant="primary" icon={<Users01 className="size-4" />} onClick={() => setAssigning(assignable)}>Giao job</Button>
              )}
            </span>
          </div>
        )}
        {(tasks.isLoading || jobs.isLoading) && <Loading />}
        {jobs.error != null && <ErrorBox message={getErrorMessage(jobs.error)} onRetry={jobs.retry} />}
        {tasks.data?.length === 0 && <p className="py-10 text-center text-sm text-[#6B6B6B]">Organization chưa có task.</p>}
        {jobs.data && (
          <div className="mt-2">
            <Table>
              <thead>
                <tr>
                  {selecting && (
                    <Th className="w-10">
                      <Checkbox checked={allOnPage} indeterminate={!allOnPage && pageSelectable.some((j) => selected.has(j.id))}
                                onChange={(on) => pageSelectable.forEach((j) => toggle(j.id, on))} />
                    </Th>
                  )}
                  <Th>Mã job</Th>{!taskId && <Th>Task</Th>}<Th>Bước hiện tại</Th><Th>State</Th><Th>Frame</Th><Th>Nhân sự tham gia</Th><Th>Ngày giao</Th><Th>Hạn</Th>
                  {!selecting && <Th className="w-8" />}
                </tr>
              </thead>
              <tbody>
                {pageItems.length === 0 && <EmptyRow colSpan={10}>{filtering ? 'Không có job khớp bộ lọc.' : 'Không có job.'}</EmptyRow>}
                {pageItems.map((job) => (
                  <tr key={job.id}
                      onClick={() => (selecting ? selectable(job) && toggle(job.id, !selected.has(job.id)) : setJob(job.id))}
                      className={cx('group cursor-pointer', selected.has(job.id) ? 'bg-[#EAF2FD]' : 'hover:bg-[#FAFAFA]')}>
                    {selecting && (
                      <Td><Checkbox checked={selected.has(job.id)} disabled={!selectable(job)} onChange={(on) => toggle(job.id, on)} /></Td>
                    )}
                    <Td className="font-medium">
                      {job.code}
                      {job.rework_round > 0 && <span className="ml-1.5 rounded-full bg-[#FDEAF4] px-1.5 text-xs font-semibold text-[#C11574]">↻ {job.rework_round}</span>}
                      {job.is_locked && <span className="ml-1.5 text-xs text-[#C11574]">· khoá</span>}
                      {job.count_sync_pending && <Badge tone="orange" className="ml-1.5">Chờ đồng bộ</Badge>}
                    </Td>
                    {!taskId && <Td className="max-w-48 truncate text-[#525252]">{job.batch_name}</Td>}
                    <Td><StepBadge job={job} /></Td>
                    <Td><StateBadge state={job.cvat_state} /></Td>
                    <Td>{job.frame_count}</Td>
                    <Td><JobPeople job={job} /></Td>
                    <Td>{dayMonth(job.assigned_at)}</Td>
                    <Td className={cx(job.is_overdue && 'font-semibold text-[#C11574]')}>{dayMonth(job.deadline)}</Td>
                    {!selecting && (
                      <Td className="w-8 text-right">
                        <ChevronRight className="ml-auto size-4 text-[#A3A3A3] transition-colors group-hover:text-[#1570EF]" />
                      </Td>
                    )}
                  </tr>
                ))}
              </tbody>
            </Table>
            <div className="mt-4 flex items-center justify-between text-sm text-[#6B6B6B]">
              <span>
                Hiển thị {shown.length ? (page - 1) * PAGE_SIZE + 1 : 0}–{Math.min(page * PAGE_SIZE, shown.length)} / {shown.length} job · {selecting ? 'bấm 1 dòng để chọn / bỏ chọn' : 'bấm 1 dòng để xem chi tiết job'}
              </span>
              <span className="flex gap-2">
                <button type="button" aria-label="Trang trước" disabled={page <= 1} onClick={() => setPage(page - 1)}
                        className="flex size-8 items-center justify-center rounded-full border border-[#E3E2E3] disabled:opacity-40"><ChevronLeft className="size-4" /></button>
                <button type="button" aria-label="Trang sau" disabled={page >= pages} onClick={() => setPage(page + 1)}
                        className="flex size-8 items-center justify-center rounded-full border border-[#E3E2E3] disabled:opacity-40"><ChevronRight className="size-4" /></button>
              </span>
            </div>
          </div>
        )}
      </Card>
      {openJob && <JobDrawer jobId={openJob} onClose={() => setJob(null)} onChanged={jobs.retry} />}
      {assigning && (
        <AssignJobsDialog
          jobs={assigning}
          taskName={task?.name ?? ([...new Set(assigning.map((j) => j.batch_name))].length === 1 ? assigning[0].batch_name : 'Nhiều task')}
          onClose={() => setAssigning(null)}
          onDone={() => { setAssigning(null); setSelected(new Set()); jobs.retry() }}
        />
      )}
      {assigningQc2 && (
        <AssignQc2Dialog job={assigningQc2} onClose={() => setAssigningQc2(null)}
                         onDone={() => { setAssigningQc2(null); setSelected(new Set()); jobs.retry() }} />
      )}
      {delivering && (
        <DeliverDialog jobs={delivering} remaining={shown.filter((j) => j.status === 'approved').length - delivering.length}
                       onClose={() => setDelivering(null)}
                       onDone={() => { setDelivering(null); setSelected(new Set()); jobs.retry() }} />
      )}
      {autoAssignOpen && (
        <AutoAssignDialog
          orgId={orgId}
          taskId={taskId}
          taskName={task?.name ?? null}
          onClose={() => setAutoAssignOpen(false)}
          onDone={() => { setAutoAssignOpen(false); jobs.retry() }}
        />
      )}
    </>
  )
}

function AutoAssignDialog({
  orgId,
  taskId,
  taskName,
  onClose,
  onDone,
}: {
  orgId: number
  taskId: number | null
  taskName: string | null
  onClose: () => void
  onDone: () => void
}) {
  const [stage, setStage] = useState<'annotation' | 'qc1'>('annotation')
  const [respectWip, setRespectWip] = useState(true)
  const [preview, setPreview] = useState<AutoAssignResult | null>(null)
  const [error, setError] = useState<string | null>(null)
  const { run, pending } = useAction()

  async function execute(dryRun: boolean) {
    setError(null)
    const res = await run(
      () =>
        autoAssignJobs(orgId, {
          stage,
          ...(taskId ? { batch: taskId } : {}),
          respect_wip_limit: respectWip,
          dry_run: dryRun,
        }).catch((err: unknown) => {
          setError(getErrorMessage(err))
          throw err
        }),
      dryRun ? undefined : 'Đã phân bổ job tự động',
    )
    if (!res) return
    if (dryRun) setPreview(res)
    else onDone()
  }

  return (
    <Modal
      title="Phân bổ tự động"
      subtitle={taskName ? `Phạm vi task: ${taskName}` : 'Phạm vi: Toàn organization'}
      onClose={onClose}
      width="max-w-[560px]"
      footer={
        <>
          <CancelButton />
          <Button onClick={() => execute(true)} disabled={pending}>Xem trước</Button>
          <Button variant="primary" onClick={() => execute(false)} disabled={pending}>Xác nhận phân bổ</Button>
        </>
      }
    >
      <div className="space-y-4">
        <div>
          <p className="mb-2 text-sm font-semibold">Bước cần phân bổ</p>
          <Segmented<'annotation' | 'qc1'>
            value={stage}
            onChange={(next) => { setStage(next); setPreview(null) }}
            options={[
              { value: 'annotation', label: 'Annotation' },
              { value: 'qc1', label: 'QC1' },
            ]}
          />
        </div>
        <Checkbox
          checked={respectWip}
          onChange={(on) => { setRespectWip(on); setPreview(null) }}
          label="Tôn trọng giới hạn WIP và luật bốn mắt"
        />
        {preview && (
          <div className="space-y-2 rounded-xl border border-[#ECEBEC] bg-[#F7F6F7] p-3.5 text-sm">
            <p className="font-semibold text-[#141414]">
              Dự kiến phân bổ: {preview.assigned_count} job · Bỏ qua: {preview.skipped_count} job
            </p>
            <p className="text-xs text-[#6B6B6B]">
              WIP đang áp dụng: Annotator {preview.annotator_wip_limit} · QC1 {preview.effective_qc1_wip_limit}
            </p>
            {preview.assignments.length > 0 && (
              <ul className="max-h-36 space-y-1 overflow-y-auto text-xs text-[#3D3D3D]">
                {preview.assignments.slice(0, 12).map((a) => (
                  <li key={a.job_id}>
                    <b>{a.job_name}</b> → {a.full_name} (@{a.username})
                  </li>
                ))}
              </ul>
            )}
            {preview.skipped.length > 0 && (
              <p className="text-xs text-[#C11574]">
                Bỏ qua: {preview.skipped.slice(0, 3).map((s) => `${s.job_name} (${s.reason})`).join('; ')}
              </p>
            )}
          </div>
        )}
        {error && <Notice tone="pink">{error}</Notice>}
      </div>
    </Modal>
  )
}

/** "Bước hiện tại" của job theo luồng, vd. "QC1 · Chưa bắt đầu". */
function StepBadge({ job }: { job: Job }) {
  const stage = jobStage(job)
  const meta = STAGES.find((s) => s.key === stage)
  if (!meta) return <span className="text-[#A3A3A3]">—</span>
  const bucket = jobBucket(job)
  return (
    <span className={cx('inline-flex items-center gap-1.5 whitespace-nowrap rounded-full px-2.5 py-0.5 text-xs font-semibold', meta.badge)}>
      <span className={cx('size-1.5 rounded-full', meta.dot)} />
      {meta.label}{bucket ? <span className="font-normal opacity-80">· {BUCKET_LABEL[bucket]}</span> : null}
    </span>
  )
}
