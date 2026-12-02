import {
  BarChart10,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  Cube01,
  File06,
  LayersThree01,
  Settings01,
  Shield01,
  Sliders04,
  Users01,
} from '@untitledui/icons'
import { useState, type ReactNode } from 'react'
import { NavLink, useLocation } from 'react-router'
import type { Capability } from '../../shared/types/capabilities'
import { cx } from '../../utils/cx'
import KpiCard, { type KpiPosition } from './KpiCard'

interface Leaf {
  to: string
  label: string
  cap: Capability | Capability[]
  /** Ẩn với người có quyền này (vd. PM không dùng các trang làm việc của QC2). */
  hideFor?: Capability
}

interface Group {
  key: string
  label: string
  icon: ReactNode
  /** Nhóm không có mục con → chính nó là một liên kết. */
  to?: string
  cap?: Capability | Capability[]
  /** Ẩn với người có quyền này (vd. PM có Dashboard riêng nên không thấy Dashboard Anno). */
  hideFor?: Capability
  /** Vị trí (Anno / QC1 / QC2) — thêm vào nhãn khi một người thấy nhiều Dashboard cá nhân. */
  role?: string
  items?: Leaf[]
}

/**
 * Menu theo thiết kế: PM — Dashboard · Dữ liệu · Nhân sự · Chất lượng · Cấu hình;
 * Anno — Dashboard · Job của tôi · Hướng dẫn; QC1 — Dashboard · Hàng đợi QC1 · Hướng dẫn;
 * QC2 — Dashboard · Audit · Hướng dẫn (+ thẻ KPI hôm nay). Cài đặt ở đáy cho mọi người.
 */
const MENU: Group[] = [
  {
    key: 'dashboard',
    label: 'Dashboard',
    icon: <BarChart10 className="size-5" />,
    to: 'dashboard',
    cap: 'view_dashboard',
  },
  {
    key: 'qc2-dashboard',
    label: 'Dashboard',
    role: 'QC2',
    icon: <BarChart10 className="size-5" />,
    to: 'qc2/dashboard',
    cap: 'perform_audit',
    hideFor: 'view_dashboard',
  },
  {
    key: 'qc1-dashboard',
    label: 'Dashboard',
    role: 'QC1',
    icon: <BarChart10 className="size-5" />,
    to: 'qc1/dashboard',
    cap: 'review_qc1',
    hideFor: 'view_dashboard',
  },
  {
    key: 'anno-dashboard',
    label: 'Dashboard',
    role: 'Anno',
    icon: <BarChart10 className="size-5" />,
    to: 'anno/dashboard',
    cap: 'annotate',
    hideFor: 'view_dashboard',
  },
  {
    key: 'qc2-audits',
    label: 'Audit',
    icon: <Shield01 className="size-5" />,
    to: 'qc2/audits',
    cap: 'perform_audit',
    hideFor: 'manage_audits',
  },
  {
    key: 'qc1-queue',
    label: 'Hàng đợi QC1',
    icon: <LayersThree01 className="size-5" />,
    to: 'qc1/queue',
    cap: 'review_qc1',
  },
  {
    key: 'anno-jobs',
    label: 'Job của tôi',
    icon: <LayersThree01 className="size-5" />,
    to: 'anno/jobs',
    cap: 'annotate',
  },
  {
    key: 'data',
    label: 'Dữ liệu',
    icon: <LayersThree01 className="size-5" />,
    items: [
      { to: 'data/projects', label: 'Project', cap: 'view_jobs' },
      { to: 'data/tasks', label: 'Task', cap: 'view_jobs' },
      { to: 'data/jobs', label: 'Job', cap: 'view_jobs' },
    ],
  },
  {
    key: 'people',
    label: 'Nhân sự',
    icon: <Users01 className="size-5" />,
    items: [
      { to: 'people/members', label: 'Nhân sự tổ chức', cap: 'manage_team' },
      { to: 'people/teams', label: 'Team', cap: 'manage_team' },
    ],
  },
  {
    key: 'quality',
    label: 'Chất lượng',
    icon: <Shield01 className="size-5" />,
    items: [
      { to: 'quality/overview', label: 'Tổng quan', cap: 'manage_audits' },
      { to: 'quality/people', label: 'Theo người', cap: 'manage_audits' },
      { to: 'quality/audits', label: 'Audit', cap: 'manage_audits' },
      { to: 'quality/guidelines', label: 'Guidelines', cap: 'manage_quality_catalog' },
    ],
  },
  {
    key: 'config',
    label: 'Cấu hình',
    icon: <Sliders04 className="size-5" />,
    items: [
      { to: 'config/general', label: 'Chung', cap: 'manage_settings' },
      { to: 'config/kpi', label: 'KPI & Ngưỡng', cap: 'manage_settings' },
      { to: 'config/audit', label: 'Audit', cap: 'manage_settings' },
      { to: 'config/errors', label: 'Danh mục lỗi', cap: 'manage_quality_catalog' },
      { to: 'config/cvat', label: 'Tích hợp CVAT', cap: 'manage_team' },
      { to: 'announcements', label: 'Lịch sử thông báo', cap: 'view_dashboard' },
    ],
  },
  {
    key: 'guides',
    label: 'Hướng dẫn',
    icon: <File06 className="size-5" />,
    to: 'guidelines',
    cap: 'view_guidelines',
    hideFor: 'manage_audits',
  },
]

/** Vị trí có thẻ KPI (thứ tự "nặng" → "nhẹ") và quyền tương ứng; khoá trùng tiền tố đường dẫn (anno/…, qc1/…). */
const KPI_ORDER: KpiPosition[] = ['qc2', 'qc1', 'anno']
const KPI_CAP: Record<KpiPosition, Capability> = { qc2: 'perform_audit', qc1: 'review_qc1', anno: 'annotate' }

const allowed = (can: (cap: Capability) => boolean, cap?: Capability | Capability[]) =>
  !cap || (Array.isArray(cap) ? cap.some(can) : can(cap))

export default function Sidebar({
  base,
  can,
  collapsed,
  onToggle,
}: {
  base: string
  can: (cap: Capability) => boolean
  collapsed: boolean
  onToggle: () => void
}) {
  const { pathname } = useLocation()
  const sub = pathname.startsWith(base) ? pathname.slice(base.length) : ''
  const groups = MENU.map((g) => ({
    ...g,
    items: g.items?.filter((i) => allowed(can, i.cap) && !(i.hideFor && can(i.hideFor))),
  }))
    .filter((g) => (g.items ? g.items.length > 0 : allowed(can, g.cap) && !(g.hideFor && can(g.hideFor))))
    // Nhiều Dashboard cá nhân (vd. vừa Anno vừa QC1) → ghi rõ "Dashboard Anno", "Dashboard QC1".
    .map((g, _, all) => (g.role && all.filter((x) => x.role).length > 1 ? { ...g, label: `${g.label} ${g.role}` } : g))
  // Thẻ KPI hôm nay đi theo trang đang xem: trang Anno → KPI object, trang QC1 / QC2 → KPI job.
  // Trang chung (Hướng dẫn, Cài đặt…) giữ vị trí vừa xem; chưa xem trang nào thì lấy vị trí "nặng" nhất
  // (QC2 → QC1 → Anno). PM xem KPI ở Dashboard nên không có thẻ này.
  const positions = KPI_ORDER.filter((p) => can(KPI_CAP[p]))
  const fromRoute = positions.find((p) => sub === p || sub.startsWith(`${p}/`)) ?? null
  const [lastKpi, setLastKpi] = useState<KpiPosition | null>(fromRoute)
  if (fromRoute && fromRoute !== lastKpi) setLastKpi(fromRoute)
  const kpi: KpiPosition | null = can('view_dashboard')
    ? null
    : (fromRoute ?? (lastKpi && positions.includes(lastKpi) ? lastKpi : (positions[0] ?? null)))
  const activeGroup = groups.find((g) => g.items?.some((i) => sub === i.to || sub.startsWith(`${i.to}/`)))?.key
  // Chỉ mở một nhóm một lúc (mở nhóm khác thì nhóm đang mở tự đóng). undefined = mở nhóm chứa trang hiện tại.
  const [expanded, setExpanded] = useState<string | null | undefined>(undefined)
  const isOpen = (key: string) => (expanded === undefined ? key === activeGroup : expanded === key)

  return (
    <aside
      className={cx(
        'flex h-full shrink-0 flex-col overflow-hidden rounded-2xl border border-[#ECEBEC] bg-white p-3 transition-all',
        collapsed ? 'w-18' : 'w-58',
      )}>
      <div className="mb-6 flex items-center justify-between gap-2 px-1 pt-1">
        <span className="flex items-center gap-2.5">
          <span className="flex size-9 items-center justify-center rounded-full bg-[#1570EF] text-white">
            <Cube01 className="size-5" />
          </span>
          {!collapsed && <span className="text-xl font-bold text-[#141414]">VanoHub</span>}
        </span>
        {!collapsed && (
          <button
            type="button"
            onClick={onToggle}
            aria-label="Thu gọn menu"
            className="flex size-7 items-center justify-center rounded-full bg-[#F1F0F1] hover:bg-[#E5E4E5]">
            <ChevronLeft className="size-4" />
          </button>
        )}
      </div>
      {collapsed && (
        <button
          type="button"
          onClick={onToggle}
          aria-label="Mở rộng menu"
          className="mx-auto mb-4 flex size-7 items-center justify-center rounded-full bg-[#F1F0F1] hover:bg-[#E5E4E5]">
          <ChevronRight className="size-4" />
        </button>
      )}

      {/* Menu dài hơn màn hình → cuộn trong khung; -mx-3 px-3 để vạch xanh bên trái không bị cắt. */}
      <nav className="-mx-3 flex min-h-0 flex-1 flex-col gap-1 overflow-y-auto px-3 pb-2">
        {groups.map((group) => {
          const groupActive = group.to ? sub === group.to || sub.startsWith(`${group.to}/`) : group.key === activeGroup
          const rowClass = cx(
            'relative flex h-11 w-full items-center gap-3 rounded-xl px-3 text-[15px] transition-colors',
            groupActive ? 'bg-[#EAF2FD] font-semibold text-[#1570EF]!' : 'text-[#3D3D3D]! hover:bg-[#F7F7F7]',
            collapsed && 'justify-center px-0',
          )
          const bar = groupActive && <span className="absolute -left-3 top-2 h-7 w-1 rounded-r bg-[#1570EF]" />
          if (group.to) {
            return (
              <NavLink key={group.key} to={`${base}${group.to}`} className={rowClass} title={group.label}>
                {bar}
                {group.icon}
                {!collapsed && group.label}
              </NavLink>
            )
          }
          const expanded = isOpen(group.key) && !collapsed
          return (
            <div key={group.key}>
              <button
                type="button"
                className={rowClass}
                title={group.label}
                onClick={() => (collapsed ? onToggle() : setExpanded(isOpen(group.key) ? null : group.key))}>
                {bar}
                {group.icon}
                {!collapsed && <span className="flex-1 text-left">{group.label}</span>}
                {!collapsed && (expanded ? <ChevronDown className="size-4" /> : <ChevronRight className="size-4" />)}
              </button>
              {expanded && (
                <div className="ml-5.5 mt-1 flex flex-col border-l border-[#E3E2E3] pb-1 animate-in fade-in slide-in-from-top-1 duration-200">
                  {group.items!.map((item) => (
                    <NavLink
                      key={item.to}
                      to={`${base}${item.to}`}
                      className={({ isActive }) =>
                        cx(
                          'relative ml-3 rounded-lg px-2.5 py-1.5 text-sm before:absolute before:-left-3 before:top-1/2 before:h-px before:w-2.5 before:bg-[#E3E2E3]',
                          isActive || sub.startsWith(`${item.to}/`)
                            ? 'bg-[#EAF2FD] font-semibold text-[#141414]!'
                            : 'text-[#525252]! hover:bg-[#F7F7F7]',
                        )
                      }>
                      {item.label}
                    </NavLink>
                  ))}
                </div>
              )}
            </div>
          )
        })}
      </nav>

      {!collapsed && kpi && <KpiCard position={kpi} />}

      <NavLink
        to={`${base}settings`}
        title="Cài đặt"
        className={({ isActive }) =>
          cx(
            'relative mt-2 flex h-11 shrink-0 items-center gap-3 rounded-xl px-3 text-[15px]',
            isActive ? 'bg-[#EAF2FD] font-semibold text-[#1570EF]!' : 'text-[#3D3D3D]! hover:bg-[#F7F7F7]',
            collapsed && 'justify-center px-0',
          )
        }>
        <Settings01 className="size-5" />
        {!collapsed && 'Cài đặt'}
      </NavLink>
    </aside>
  )
}
