import { ChevronRight } from '@untitledui/icons'
import { useSearchParams } from 'react-router'
import { getErrorMessage } from '../../shared/api/errors'
import { useRequest } from '../../shared/hooks/useRequest'
import { dayMonth } from '../../shared/ui/format'
import { Card, EmptyRow, ErrorBox, Loading, PageHeader, Segmented, Table, Td, Th } from '../../shared/ui/primitives'
import { cx } from '../../utils/cx'
import { StageBadge, StateBadge, SyncCvatJobsButton } from '../data/components'
import { useProject } from '../projects/projectContext'
import type { Job } from '../jobs/types'
import { ANNO_REFRESH_MS, listMyJobs, type JobBucket, type MyJob } from './api'
import { AnnoJobDrawer, Deadline, ReworkBadge } from './components'
import { useObjectUnit } from './useObjectUnit'

type Tab = 'all' | JobBucket | 'autoqc'
// "Tất cả" đứng cuối, tách bằng vạch ngăn khỏi các nhóm (vẫn là tab mặc định).
const TABS: { value: Tab; label: string; divider?: boolean }[] = [
  { value: 'doing', label: 'Đang làm' },
  { value: 'autoqc', label: 'Auto QC' },
  { value: 'submitted', label: 'Đã nộp' },
  { value: 'fix', label: 'Cần sửa' },
  { value: 'all', label: 'Tất cả', divider: true },
]
const EMPTY: Record<Tab, string> = {
  all: 'Bạn chưa được giao job nào.',
  doing: 'Không có Job đang làm.',
  autoqc: 'Không có job đang được Auto QC kiểm hay bị Auto QC báo lỗi.',
  submitted: 'Chưa nộp Job nào.',
  fix: 'Không có Job cần sửa.',
}
/** Tab "Auto QC": job đang được tool kiểm hoặc tool vừa báo lỗi (còn ở bước Anno). */
const inAutoQc = (j: MyJob) =>
  j.bucket !== 'submitted' && (j.auto_qc?.state === 'running' || j.auto_qc?.state === 'issues')

/** Job của tôi: các job mình đang là Anno, chia tab Đang làm / Auto QC / Đã nộp / Cần sửa. Bấm một dòng → ngăn chi tiết. */
export default function MyJobsPage() {
  const { projectId: orgId } = useProject()
  const [params, setParams] = useSearchParams()
  const tab = (TABS.some((t) => t.value === params.get('tab')) ? params.get('tab') : 'all') as Tab
  const openId = Number(params.get('job')) || null
  const { data, error, isLoading, retry } = useRequest(`my-jobs:${orgId}`, () => listMyJobs(orgId), {
    refreshMs: ANNO_REFRESH_MS,
  })

  const set = (key: string, value: string | null) =>
    setParams(
      (prev) => {
        const next = new URLSearchParams(prev)
        if (value) next.set(key, value)
        else next.delete(key)
        return next
      },
      { replace: true },
    )

  const rows = (data?.results ?? []).filter((j) => tab === 'all' || (tab === 'autoqc' ? inAutoQc(j) : j.bucket === tab))
  return (
    <>
      <PageHeader title="Job của tôi" actions={<SyncCvatJobsButton onSynced={retry} />} />
      <div className="mb-4">
        <Segmented<Tab>
          value={tab}
          onChange={(t) => set('tab', t === 'all' ? null : t)}
          options={TABS.map((t) => ({
            value: t.value,
            divider: t.divider,
            label: (
              <span className="flex items-center gap-2">
                {t.label}
                <span
                  className={cx(
                    'rounded-full px-1.5 text-xs font-semibold',
                    t.value === tab ? 'bg-[#EAF2FD] text-[#1570EF]' : 'bg-white/70 text-[#525252]',
                  )}>
                  {data ? (t.value === 'all' ? data.counts.all : data.counts[t.value]) : '·'}
                </span>
              </span>
            ),
          }))}
        />
      </div>
      <Card>
        {isLoading && !data && <Loading />}
        {error != null && !data && <ErrorBox message={getErrorMessage(error)} onRetry={retry} />}
        {data && (
          <MyJobsTable jobs={rows} empty={EMPTY[tab]} activeId={openId} onOpen={(id) => set('job', String(id))} />
        )}
      </Card>
      {openId && <AnnoJobDrawer key={openId} jobId={openId} onClose={() => set('job', null)} onChanged={retry} />}
    </>
  )
}

/** Bảng job cá nhân (Job của tôi, Hàng đợi QC1, "Việc của tôi" trên các Dashboard). */
export function MyJobsTable({
  jobs,
  empty,
  activeId,
  onOpen,
}: {
  jobs: Job[]
  empty: string
  activeId?: number | null
  onOpen: (id: number) => void
}) {
  const unit = useObjectUnit()
  return (
    <Table>
      <thead>
        <tr>
          <Th>Mã Job</Th>
          <Th>Frame</Th>
          <Th>{unit}</Th>
          <Th>Rework</Th>
          <Th>State</Th>
          <Th>Stage</Th>
          <Th>Ngày giao</Th>
          <Th>Hạn</Th>
          <Th className="w-8" />
        </tr>
      </thead>
      <tbody>
        {jobs.length === 0 && <EmptyRow colSpan={9}>{empty}</EmptyRow>}
        {jobs.map((job) => (
          <tr
            key={job.id}
            onClick={() => onOpen(job.id)}
            className={cx(
              'cursor-pointer hover:bg-[#F7F9FC]',
              job.id === activeId && 'bg-[#EAF2FD] hover:bg-[#EAF2FD]',
            )}>
            <Td className="font-medium">{job.code}</Td>
            <Td>{job.frame_count}</Td>
            <Td>{job.object_count || <span className="text-[#A3A3A3]">—</span>}</Td>
            <Td>
              <ReworkBadge rounds={job.rework_round} />
            </Td>
            <Td>
              <StateBadge state={job.cvat_state} />
            </Td>
            <Td>
              <StageBadge stage={job.cvat_stage} />
            </Td>
            <Td>{job.assigned_at ? dayMonth(job.assigned_at) : <span className="text-[#A3A3A3]">—</span>}</Td>
            <Td>
              <Deadline value={job.deadline} overdue={job.is_overdue} />
            </Td>
            <Td className="pr-0 text-right">
              <ChevronRight className="ml-auto size-4 text-[#6B6B6B]" />
            </Td>
          </tr>
        ))}
      </tbody>
    </Table>
  )
}
