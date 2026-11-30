import { ArrowLeft, ChevronRight, Minus, Plus } from '@untitledui/icons'
import { useState } from 'react'
import { useNavigate, useParams } from 'react-router'
import { getErrorMessage } from '../../../shared/api/errors'
import { useAction } from '../../../shared/hooks/useAction'
import { useRequest } from '../../../shared/hooks/useRequest'
import { GroupedBarChart } from '../../../shared/ui/charts'
import {
  Badge, Button, Card, EmptyRow, ErrorBox, Loading, PageHeader, Progress, StatTile, Table, Td, Th, type Tone,
} from '../../../shared/ui/primitives'
import { cx } from '../../../utils/cx'
import { getQualityOverview, getQualityPeople, type QualityFilters } from '../../dashboard/api'
import { getOverview } from '../../projects/api'
import { useProject } from '../../projects/projectContext'
import { getAudit, listAudits, raiseAuditRate, reopenAudit, type AuditRow } from './api'
import CreateAuditDialog from './CreateAuditDialog'
import FilterBar from './FilterBar'

const useFilters = () => useState<QualityFilters>({ days: 7 })
const fmt = (v: number | null) => (v === null ? '—' : String(v).replace('.', ','))
const fmtMetric = (v: number | null | undefined, unit = '') =>
  v === null || v === undefined ? '—' : `${String(v).replace('.', ',')}${unit}`

/** Chất lượng › Tổng quan. */
export function QualityOverviewPage() {
  const { projectId: orgId, can } = useProject()
  const [filters, setFilters] = useFilters()
  const { data, error, isLoading, retry } = useRequest(`q-overview:${orgId}:${JSON.stringify(filters)}`, () => getQualityOverview(orgId, filters))
  const overview = useRequest(
    `q-p1-strip:${orgId}:${filters.days}`,
    () => (can('view_dashboard') ? getOverview(orgId, filters.days === 30 ? 'month' : 'week') : Promise.resolve(null)),
  )
  const s = data?.summary
  const t = data?.targets
  const missBad = s?.qc1_miss_rate != null && t && s.qc1_miss_rate > t.qc1_miss_max
  const sev = data?.severity
  const sevMax = Math.max(1, sev?.critical ?? 0, sev?.major ?? 0, sev?.minor ?? 0)
  const ov = overview.data
  return (
    <>
      <PageHeader title="Tổng quan" />
      <FilterBar value={filters} onChange={setFilters} />
      {ov && (
        <div className="mb-3 flex flex-wrap items-center gap-x-5 gap-y-2 rounded-2xl border border-[#ECEBEC] bg-white px-4 py-3 text-xs text-[#525252]">
          <span className="inline-flex items-center gap-1.5">
            <span>Cổng chất lượng CL12:</span>
            <Badge tone={ov.quality_gate?.status === 'pass' ? 'green' : ov.quality_gate?.status === 'fail' ? 'pink' : 'orange'}>
              {ov.quality_gate?.status === 'pass' ? 'Đạt' : ov.quality_gate?.status === 'fail' ? 'Chặn' : 'Chờ dữ liệu'}
            </Badge>
          </span>
          <span title={ov.metrics.quality_cl?.formula}>Quality CL (CL11): <b className="text-[#141414]">{fmtMetric(ov.metrics.quality_cl?.value, '%')}</b></span>
          <span title={ov.metrics.defect_error_rate?.formula}>Lỗi cuboid (CL02): <b className="text-[#141414]">{fmtMetric(ov.metrics.defect_error_rate?.value, '%')}</b></span>
          <span>Tỉ lệ Edge: <b className="text-[#141414]">{fmtMetric(ov.metrics.edge_rate?.value, '%')}</b></span>
          <span>Full-flow FPY: <b className="text-[#141414]">{fmtMetric(ov.metrics.full_flow_fpy?.value, '%')}</b></span>
          <span>Lỗi nghiêm trọng đang mở: <b className="text-[#141414]">{ov.quality_gate?.open_critical_errors ?? 0}</b></span>
          <span>TB rework: <b className="text-[#141414]">{fmtMetric(ov.metrics.avg_rework_rounds?.value, ' vòng')} · {fmtMetric(ov.metrics.avg_rework_hours?.value, 'h')}</b></span>
        </div>
      )}
      {isLoading && <Loading />}
      {error != null && <ErrorBox message={getErrorMessage(error)} onRetry={retry} />}
      {data && s && t && sev && (
        <>
          <div className="mb-3 grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
            <StatTile label="Tỉ lệ trả về QC1" value={fmt(s.qc1_return_rate)} unit="%" hint={`${filters.days} ngày gần nhất · tối đa ${t.qc1_return_max}%`} />
            <StatTile label="Tỉ lệ đạt audit" value={fmt(s.audit_pass_rate)} unit="%" hint={`Trong ${filters.days} ngày gần nhất · tối thiểu ${t.qc2_pass_min}%`} />
            <StatTile label="QC1 bỏ sót" value={fmt(s.qc1_miss_rate)} unit="%" badge={missBad && <Badge tone="pink">Cần chú ý</Badge>}
                      hint="Lỗi QC2 bắt được, QC1 cho qua" />
            <StatTile label="FPY qua QC1 lần đầu" value={fmt(s.fpy)} unit="%" hint={`Mục tiêu ${t.fpy}%`} />
          </div>
          <div className="grid gap-3 xl:grid-cols-[minmax(0,1fr)_320px]">
            <Card title="Xu hướng tỉ lệ đạt QC1 & QC2" extra={`${filters.days} ngày gần nhất`}>
              <GroupedBarChart rows={data.daily.map((d) => ({ date: d.date, values: [d.qc1, d.qc2] }))}
                               series={[{ label: 'QC1', color: '#1570EF' }, { label: 'QC2', color: '#15B79E' }]}
                               kpi={t.qc2_pass_min} kpiLabel={`KPI QC2 ${t.qc2_pass_min}%`} />
            </Card>
            <Card title="Lỗi theo mức độ">
              {([['critical', 'Nghiêm trọng', 'pink'], ['major', 'Nặng', 'orange'], ['minor', 'Nhẹ', 'gray']] as const).map(([key, label, tone]) => (
                <div key={key} className="mb-4 flex items-center gap-3">
                  <Badge tone={tone} className="w-24 justify-center">{label}</Badge>
                  <div className="h-2 flex-1 overflow-hidden rounded-full bg-[#F1F0F1]">
                    <div className={cx('h-full rounded-full', tone === 'pink' ? 'bg-[#C11574]' : tone === 'orange' ? 'bg-[#E04F16]' : 'bg-[#525252]')}
                         style={{ width: `${(sev[key] * 100) / sevMax}%` }} />
                  </div>
                  <b className="w-10 text-right">{sev[key]}</b>
                </div>
              ))}
              <p className="border-t border-[#ECEBEC] pt-3 text-xs text-[#6B6B6B]">
                Đếm lỗi QC1 / QC2 ghi trong {filters.days} ngày. Trọng số và "Tự trả về" đặt ở Cấu hình › Danh mục lỗi.
              </p>
            </Card>
          </div>
        </>
      )}
    </>
  )
}

const TREND = {
  up: { icon: '▲', label: 'Tăng', cls: 'text-[#C11574]' },
  down: { icon: '▼', label: 'Giảm', cls: 'text-[#17B26A]' },
  stable: { icon: '—', label: 'Ổn định', cls: 'text-[#6B6B6B]' },
}

/** Chất lượng › Theo người. */
export function QualityPeoplePage() {
  const { projectId: orgId } = useProject()
  const navigate = useNavigate()
  const [filters, setFilters] = useFilters()
  const { data, error, isLoading, retry } = useRequest(`q-people:${orgId}:${JSON.stringify(filters)}`, () => getQualityPeople(orgId, filters))
  const max = Math.max(1, ...(data?.rows ?? []).map((r) => r.rate))
  return (
    <>
      <PageHeader title="Theo người" />
      <FilterBar value={filters} onChange={setFilters} />
      <Card title={`Chất lượng theo người · ${filters.days} ngày`} extra="Anno = tỉ lệ bị trả về · QC1 = tỉ lệ bỏ sót">
        {isLoading && <Loading />}
        {error != null && <ErrorBox message={getErrorMessage(error)} onRetry={retry} />}
        {data && (
          <Table>
            <thead><tr><Th>Nhân sự</Th><Th>Vị trí</Th><Th className="w-[28%]">Tỉ lệ trả về · bỏ sót</Th><Th>Lỗi hay mắc</Th><Th>Xu hướng {filters.days} ngày</Th><Th /></tr></thead>
            <tbody>
              {data.rows.length === 0 && <EmptyRow colSpan={6}>Chưa có ai được QC1 / QC2 kết luận trong {filters.days} ngày qua.</EmptyRow>}
              {data.rows.map((r) => (
                <tr key={`${r.user.id}-${r.position}`} className="cursor-pointer hover:bg-[#FAFAFA]" onClick={() => navigate(`/projects/${orgId}/people/members?user=${r.user.id}`)}>
                  <Td className="font-medium">{r.user.full_name}</Td>
                  <Td><Badge tone={r.position === 'anno' ? 'purple' : 'orange'}>{r.position === 'anno' ? 'Anno' : 'QC1'}</Badge></Td>
                  <Td>
                    <div className="flex items-center gap-3">
                      <Progress value={(r.rate * 100) / max} tone={r.rate >= 5 ? 'pink' : 'blue'} />
                      <b className="w-12 text-right">{fmt(r.rate)}%</b>
                    </div>
                  </Td>
                  <Td>{r.top_error ? <Badge tone="orange">{r.top_error}</Badge> : <span className="text-[#A3A3A3]">—</span>}</Td>
                  <Td><span className={cx('text-sm', TREND[r.trend].cls)}>{TREND[r.trend].icon} {TREND[r.trend].label}</span></Td>
                  <Td className="w-8"><ChevronRight className="size-4 text-[#6B6B6B]" /></Td>
                </tr>
              ))}
            </tbody>
          </Table>
        )}
        {data && <p className="mt-4 text-xs text-[#6B6B6B]">Hiển thị {data.rows.length} nhân sự hoạt động trong {filters.days} ngày · bấm 1 dòng để mở chi tiết</p>}
      </Card>
    </>
  )
}

function verdictBadge(a: AuditRow) {
  const v = a.conclusion.verdict
  if (v === null) return <span className="text-[#A3A3A3]">—</span>
  return <Badge tone={v === 'pass' ? 'green' : 'pink'} dot>{v === 'pass' ? 'Đạt' : 'Không đạt'}</Badge>
}

function statusBadge(a: AuditRow): { tone: Tone; label: string } {
  if (a.status === 'in_progress') return { tone: 'blue', label: 'Đang chấm' }
  return a.conclusion.verdict === 'fail' ? { tone: 'pink', label: 'Không đạt' } : { tone: 'green', label: 'Đã đóng' }
}

/** Chất lượng › Audit. */
export function AuditListPage() {
  const { projectId: orgId } = useProject()
  const navigate = useNavigate()
  const [filters, setFilters] = useFilters()
  const [creating, setCreating] = useState(false)
  const { data, error, isLoading, retry } = useRequest(`audits:${orgId}:${JSON.stringify(filters)}`, () => listAudits(orgId, filters))
  const { run } = useAction()
  return (
    <>
      <PageHeader title="Audit" />
      <FilterBar value={filters} onChange={setFilters}
                 actions={<Button variant="primary" icon={<Plus className="size-4" />} onClick={() => setCreating(true)}>Tạo audit</Button>} />
      <Card title="Audit" extra={data && 'Kết luận theo tỉ lệ lỗi so với ngưỡng (KPI & Ngưỡng) · bấm 1 dòng để mở'}>
        {isLoading && <Loading />}
        {error != null && <ErrorBox message={getErrorMessage(error)} onRetry={retry} />}
        {data && (
          <Table>
            <thead><tr><Th>Phạm vi</Th><Th>Mục tiêu</Th><Th>% frame</Th><Th>QC2</Th><Th>Kết luận</Th><Th>Trạng thái</Th><Th>Thao tác</Th><Th /></tr></thead>
            <tbody>
              {data.length === 0 && <EmptyRow colSpan={8}>Chưa có audit. Bấm "Tạo audit" hoặc giao QC2 ở Hàng đợi.</EmptyRow>}
              {data.map((a) => {
                const st = statusBadge(a)
                return (
                  <tr key={a.id} className="cursor-pointer hover:bg-[#FAFAFA]" onClick={() => navigate(`/projects/${orgId}/quality/audits/${a.id}`)}>
                    <Td className="font-semibold">{a.scope === 'task' ? 'Task' : 'Job'}</Td>
                    <Td>{a.target}</Td>
                    <Td>{a.sampling_rate}%</Td>
                    <Td>{a.auditor ? <Badge tone="blue">{a.auditor.full_name}</Badge> : <span className="text-[#A3A3A3]">—</span>}</Td>
                    <Td>{verdictBadge(a)}</Td>
                    <Td><Badge tone={st.tone}>{st.label}</Badge></Td>
                    <Td>
                      {a.status === 'completed' && a.conclusion.verdict === 'fail' ? (
                        <span className="flex gap-2" onClick={(e) => e.stopPropagation()}>
                          <Button size="sm" onClick={async () => { await run(() => reopenAudit(orgId, a.id), 'Đã mở lại audit'); retry() }}>Mở lại</Button>
                          <Button size="sm" onClick={async () => { await run(() => raiseAuditRate(orgId, a.id), 'Đã tăng % mẫu'); retry() }}>Tăng % mẫu</Button>
                        </span>
                      ) : <span className="text-[#A3A3A3]">—</span>}
                    </Td>
                    <Td className="w-8"><ChevronRight className="size-4 text-[#6B6B6B]" /></Td>
                  </tr>
                )
              })}
            </tbody>
          </Table>
        )}
      </Card>
      {creating && <CreateAuditDialog onClose={() => setCreating(false)} onDone={() => { setCreating(false); retry() }} />}
    </>
  )
}

/** Chất lượng › Audit › chi tiết: tiến độ chấm + các job mẫu (PM chỉ xem, QC2 chấm). */
export function AuditDetailPage() {
  const { projectId: orgId } = useProject()
  const auditId = Number(useParams().auditId)
  const navigate = useNavigate()
  const { data, error, isLoading, retry } = useRequest(`audit:${orgId}:${auditId}`, () => getAudit(orgId, auditId))
  if (isLoading) return <Loading />
  if (error != null || !data) return <ErrorBox message={getErrorMessage(error)} onRetry={retry} />
  const st = statusBadge(data)
  const judged = data.conclusion.judged
  const total = data.samples.length
  const range = (frames: number[]) => frames.length ? (frames.length === 1 ? `${frames[0]}` : `${frames[0]}–${frames[frames.length - 1]}`) : '—'
  return (
    <>
      <PageHeader title={`Audit · ${data.target}`}
                  subtitle={`${data.scope === 'task' ? 'Task' : 'Job'} · ${data.sampling_rate}% frame${data.auditor ? ` · QC2 ${data.auditor.full_name}` : ''}`}
                  actions={<Button icon={<ArrowLeft className="size-4" />} onClick={() => navigate(`/projects/${orgId}/quality/audits`)}>Về Chất lượng</Button>} />
      <Card className="mb-3" title="Tiến độ chấm" extra={<Badge tone={st.tone} dot>{st.label}</Badge>}>
        <p className="mb-3 text-xl">{judged}/{total} job đã chấm</p>
        <Progress value={total ? (judged * 100) / total : 0} />
        <p className="mt-3 text-xs text-[#6B6B6B]">
          Audit tự đóng khi chấm xong mọi job mẫu{data.scope === 'task' ? ' và mọi job của task đã qua QC2' : ''}.
          {data.conclusion.error_rate !== null && ` Tỉ lệ lỗi hiện tại ${fmt(data.conclusion.error_rate)}%.`}
        </p>
      </Card>
      <Card title={<div><h2 className="text-lg font-semibold">Job mẫu</h2><p className="text-xs text-[#6B6B6B]">PM chỉ xem · QC2 chấm kết quả</p></div>}>
        <Table>
          <thead><tr><Th>Job</Th><Th>Frame mẫu</Th><Th>Kết quả</Th><Th>Lý do trả về</Th></tr></thead>
          <tbody>
            {data.samples.length === 0 && <EmptyRow colSpan={4}>Chưa có job mẫu — job của task sẽ vào đây khi qua QC1.</EmptyRow>}
            {data.samples.map((s) => (
              <tr key={s.id}>
                <Td>{s.code}</Td>
                <Td><span title={s.frames.join(', ')}>{range(s.frames)} <span className="text-xs text-[#6B6B6B]">({s.frames.length} frame)</span></span></Td>
                <Td>{s.result === 'pass' ? <Badge tone="green" dot>Đạt</Badge> : s.result === 'reject' ? <Badge tone="pink" dot>Trả về</Badge> : <Badge tone="gray" dot>Chưa chấm</Badge>}</Td>
                <Td>{s.reason || <Minus className="size-4 text-[#A3A3A3]" />}</Td>
              </tr>
            ))}
          </tbody>
        </Table>
      </Card>
    </>
  )
}
