import { useSearchParams } from 'react-router'
import { getErrorMessage } from '../../shared/api/errors'
import { useRequest } from '../../shared/hooks/useRequest'
import { Card, ErrorBox, Loading, PageHeader, Segmented } from '../../shared/ui/primitives'
import { cx } from '../../utils/cx'
import { MyJobsTable } from '../anno/MyJobsPage'
import { SyncCvatJobsButton } from '../data/components'
import { useProject } from '../projects/projectContext'
import { listQc1Jobs, type Qc1Bucket } from './api'
import Qc1JobDrawer from './Qc1JobDrawer'

type Tab = 'all' | Qc1Bucket
const TABS: { value: Tab; label: string; empty: string }[] = [
  { value: 'all', label: 'Tất cả', empty: 'Chưa có job nào trong hàng đợi.' },
  { value: 'waiting', label: 'Chờ kiểm', empty: 'Không có job chờ kiểm.' },
  { value: 'doing', label: 'Đang kiểm', empty: 'Không có job đang kiểm.' },
  { value: 'done', label: 'Đã xử lý', empty: 'Chưa xử lý job nào.' },
  { value: 'recheck', label: 'Cần kiểm lại', empty: 'Không có job cần kiểm lại.' },
]

/** Hàng đợi QC1: job mình là QC1, chia tab theo trạng thái kiểm. Bấm một dòng → ngăn chi tiết (Đạt / Trả về làm trên CVAT). */
export default function Qc1QueuePage() {
  const { projectId: orgId } = useProject()
  const [params, setParams] = useSearchParams()
  const tab = (TABS.some((t) => t.value === params.get('tab')) ? params.get('tab') : 'all') as Tab
  const openId = Number(params.get('job')) || null
  const { data, error, isLoading, retry } = useRequest(`qc1-jobs:${orgId}`, () => listQc1Jobs(orgId))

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
  const rows = (data?.results ?? []).filter((j) => tab === 'all' || j.bucket === tab)

  return (
    <>
      <PageHeader title="Hàng đợi QC1" actions={<SyncCvatJobsButton onSynced={retry} />} />
      <div className="mb-4">
        <Segmented<Tab>
          value={tab}
          onChange={(t) => set('tab', t === 'all' ? null : t)}
          options={TABS.map((t) => ({
            value: t.value,
            label: (
              <span className="flex items-center gap-2">
                {t.label}
                <span
                  className={cx(
                    'rounded-full px-1.5 text-xs font-semibold',
                    t.value === tab ? 'bg-[#EAF2FD] text-[#1570EF]' : 'bg-white/70 text-[#525252]',
                  )}>
                  {data ? data.counts[t.value] : '·'}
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
          <MyJobsTable
            jobs={rows}
            empty={TABS.find((t) => t.value === tab)!.empty}
            activeId={openId}
            onOpen={(id) => set('job', String(id))}
          />
        )}
      </Card>
      {openId && <Qc1JobDrawer key={openId} jobId={openId} onClose={() => set('job', null)} onChanged={retry} />}
    </>
  )
}
