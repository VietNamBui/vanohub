import { ChevronRight } from '@untitledui/icons'
import { useNavigate, useSearchParams } from 'react-router'
import { getErrorMessage } from '../../shared/api/errors'
import { useRequest } from '../../shared/hooks/useRequest'
import { dayMonth } from '../../shared/ui/format'
import {
  Badge,
  Card,
  EmptyRow,
  ErrorBox,
  Loading,
  PageHeader,
  Segmented,
  Table,
  Td,
  Th,
} from '../../shared/ui/primitives'
import { cx } from '../../utils/cx'
import { SyncCvatJobsButton } from '../data/components'
import { useProject } from '../projects/projectContext'
import { auditBucket, listMyAudits, type Qc2Audit } from './api'

type Tab = 'all' | 'waiting' | 'doing' | 'closed'
const TABS: { value: Tab; label: string }[] = [
  { value: 'all', label: 'Tất cả' },
  { value: 'waiting', label: 'Chờ chấm' },
  { value: 'doing', label: 'Đang làm' },
  { value: 'closed', label: 'Đã đóng' },
]

export function AuditStatusBadge({ audit }: { audit: Qc2Audit }) {
  const bucket = auditBucket(audit)
  const judged = audit.passed + audit.rejected
  if (bucket === 'waiting') return <Badge tone="gray">Chờ chấm</Badge>
  if (bucket === 'doing') return <Badge tone="blue">Đang chấm</Badge>
  return audit.rejected > 0 ? (
    <Badge tone="pink">
      Trả về {audit.rejected}/{judged}
    </Badge>
  ) : (
    <Badge tone="green">
      Đạt {audit.passed}/{judged}
    </Badge>
  )
}

/** Audit (QC2): các đợt có job mẫu giao cho mình. Bấm một đợt → trang chấm. */
export default function Qc2AuditsPage() {
  const { projectId: orgId } = useProject()
  const navigate = useNavigate()
  const [params, setParams] = useSearchParams()
  const tab = (TABS.some((t) => t.value === params.get('tab')) ? params.get('tab') : 'all') as Tab
  const { data, error, isLoading, retry } = useRequest(`qc2-audits:${orgId}`, () => listMyAudits(orgId))
  const audits = data ?? []
  const count = (t: Tab) => (t === 'all' ? audits.length : audits.filter((a) => auditBucket(a) === t).length)
  const rows = audits.filter((a) => tab === 'all' || auditBucket(a) === tab)

  return (
    <>
      <PageHeader title="Audit" actions={<SyncCvatJobsButton onSynced={retry} />} />
      <div className="mb-4">
        <Segmented<Tab>
          value={tab}
          onChange={(t) => setParams(t === 'all' ? {} : { tab: t }, { replace: true })}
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
                  {data ? count(t.value) : '·'}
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
          <Table>
            <thead>
              <tr>
                <Th>Task</Th>
                <Th>Project</Th>
                <Th>Phạm vi</Th>
                <Th>Lấy mẫu</Th>
                <Th>Tiến độ</Th>
                <Th>Trạng thái</Th>
                <Th>Hạn</Th>
                <Th className="w-8" />
              </tr>
            </thead>
            <tbody>
              {rows.length === 0 && <EmptyRow colSpan={8}>Không có đợt audit nào.</EmptyRow>}
              {rows.map((a) => (
                <tr
                  key={a.id}
                  onClick={() => navigate(`/projects/${orgId}/qc2/audits/${a.id}`)}
                  className="cursor-pointer hover:bg-[#F7F9FC]">
                  <Td className="font-medium">{a.batch_name}</Td>
                  <Td>{a.dataset_name}</Td>
                  <Td>{a.scope === 'task' ? 'Task' : 'Job'}</Td>
                  <Td>{a.sampling_rate}% frame</Td>
                  <Td>
                    {a.passed + a.rejected} / {a.sample_count} Job
                  </Td>
                  <Td>
                    <AuditStatusBadge audit={a} />
                  </Td>
                  <Td>{a.deadline ? dayMonth(a.deadline) : <span className="text-[#A3A3A3]">—</span>}</Td>
                  <Td className="pr-0 text-right">
                    <ChevronRight className="ml-auto size-4 text-[#6B6B6B]" />
                  </Td>
                </tr>
              ))}
            </tbody>
          </Table>
        )}
      </Card>
    </>
  )
}
