import { TrendUp01 } from '@untitledui/icons'
import { useRequest } from '../../shared/hooks/useRequest'
import { formatNumber } from '../../shared/ui/format'
import { ANNO_REFRESH_MS, getAnnoDashboard, type KpiLine } from '../anno/api'
import { useProject } from '../projects/projectContext'
import { getQc1Dashboard } from '../qc1/api'
import { getQc2Dashboard } from '../qc2/api'

export type KpiPosition = 'anno' | 'qc1' | 'qc2'

const LOAD: Record<KpiPosition, (orgId: number) => Promise<{ kpi_today: KpiLine; unit?: string }>> = {
  anno: getAnnoDashboard,
  qc1: getQc1Dashboard,
  qc2: getQc2Dashboard,
}
const KEY: Record<KpiPosition, string> = { anno: 'anno-dash', qc1: 'qc1-dash', qc2: 'qc2-dash' }

/** Thẻ "KPI hôm nay" ở chân sidebar: sản lượng hôm nay / chỉ tiêu ngày của vị trí đang làm. */
export default function KpiCard({ position }: { position: KpiPosition }) {
  const { projectId: orgId } = useProject()
  // Tự cập nhật trong lúc làm (sản lượng Anno đổi mỗi lần lưu trên CVAT).
  const data = useRequest(`${KEY[position]}:${orgId}`, () => LOAD[position](orgId), { refreshMs: ANNO_REFRESH_MS }).data
  if (!data?.kpi_today) return null
  const { value, target, percent } = data.kpi_today
  const unit = position === 'anno' ? (data.unit ?? 'object') : 'Job'
  const diff = value != null && target != null ? value - target : null
  const pct = percent != null && Number.isFinite(percent) ? percent : null
  return (
    <div className="mt-2 shrink-0 rounded-2xl bg-[#1570EF] p-4 text-white">
      <div className="flex items-center justify-between text-sm font-semibold">
        KPI hôm nay <TrendUp01 className="size-4" />
      </div>
      <p className="mt-1 flex items-baseline gap-1.5">
        <b className="text-[28px] leading-tight">{formatNumber(value)}</b>
        <span className="text-xs opacity-90">
          / {formatNumber(target)} {unit}
        </span>
      </p>
      <div className="mt-2 h-1 rounded-full bg-white/30">
        <div
          className="h-full rounded-full bg-white transition-all"
          style={{ width: `${Math.min(100, Math.max(0, pct ?? 0))}%` }}
        />
      </div>
      <p className="mt-2 text-xs opacity-90">
        {pct == null ? '—' : `${pct}%`}
        {diff !== null ? ` · ${diff >= 0 ? `vượt ${formatNumber(diff)}` : `còn ${formatNumber(-diff)}`}` : ''}
      </p>
    </div>
  )
}
