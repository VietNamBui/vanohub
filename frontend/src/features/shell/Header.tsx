import {
  AlertCircle,
  Bell01,
  Check,
  CheckCircle,
  ChevronDown,
  Clock,
  ClockRewind,
  Cube01,
  File02,
  File04,
  FileCheck02,
  Folder,
  LogOut01,
  SearchLg,
  Settings01,
  Shield01,
  Sliders04,
  User01,
  Users01,
  XClose,
} from '@untitledui/icons'
import { useEffect, useMemo, useState, type ReactNode } from 'react'
import { Button as AriaButton, Dialog, DialogTrigger, Popover } from 'react-aria-components'
import { Link, useNavigate } from 'react-router'
import { useRequest } from '../../shared/hooks/useRequest'
import { ago, initials } from '../../shared/ui/format'
import { POPOVER_ANIM } from '../../shared/ui/primitives'
import { cx } from '../../utils/cx'
import { useAuth } from '../auth/useAuth'
import { listProjects } from '../projects/api'
import type { ProjectDetail } from '../projects/types'
import { listAlerts, searchOrg, type Alert, type AlertKind, type SearchResult } from './api'
import {
  addHistory,
  clearHistory,
  loadHistory,
  removeHistory,
  type SearchHistoryItem,
  type SearchKind,
} from './searchHistory'

const POPOVER = `rounded-2xl border border-[#ECEBEC] bg-white shadow-lg outline-none ${POPOVER_ANIM}`
/** Phản hồi khi rê / bấm nút trên thanh trên cùng: nổi nhẹ, lún khi bấm, vòng sáng khi menu đang mở. */
const TRIGGER_FX =
  'transition-all duration-150 ease-out hover:-translate-y-px hover:shadow-md pressed:translate-y-0 pressed:scale-95 ' +
  'focus-visible:ring-2 focus-visible:ring-[#1570EF] aria-expanded:ring-2 aria-expanded:ring-[#B2CCFF] aria-expanded:shadow-md'

// ------------------------------------------------------------------ Chọn Organization

const ORG_ICON_TONES = ['bg-[#F0EBFD] text-[#6938EF]', 'bg-[#EAF2FD] text-[#1570EF]', 'bg-[#E7F6EC] text-[#17B26A]']

export function OrgSwitcher({ current }: { current: ProjectDetail }) {
  const navigate = useNavigate()
  const { data: orgs } = useRequest('orgs', listProjects)
  return (
    <DialogTrigger>
      <AriaButton
        className={cx(
          'flex h-11 items-center gap-2 rounded-full border border-[#ECEBEC] bg-white px-3 text-[15px] font-semibold text-[#141414] outline-none hover:bg-[#F7F7F7]',
          TRIGGER_FX,
        )}>
        <span className="flex size-6 items-center justify-center rounded-md bg-[#1570EF] text-white">
          <Cube01 className="size-4" />
        </span>
        <span className="max-w-55 truncate">Org: {current.name}</span>
        <ChevronDown className="size-4" />
      </AriaButton>
      <Popover placement="bottom start" className={cx(POPOVER, 'w-85 p-2')}>
        <Dialog className="outline-none" aria-label="Chọn Organization">
          {({ close }) => (
            <>
              {(orgs ?? []).map((org, i) => (
                <button
                  key={org.id}
                  type="button"
                  onClick={() => {
                    close()
                    navigate(`/projects/${org.id}`)
                  }}
                  className={cx(
                    'flex w-full items-center gap-3 rounded-xl p-3 text-left hover:bg-[#F7F7F7]',
                    org.id === current.id && 'bg-[#EAF2FD]',
                  )}>
                  <span className={cx('flex size-10 items-center justify-center rounded-xl', ORG_ICON_TONES[i % 3])}>
                    <Cube01 className="size-5" />
                  </span>
                  <span className="min-w-0 flex-1">
                    <span className="block truncate font-semibold text-[#141414]">{org.name}</span>
                    <span className="block truncate text-sm text-[#6B6B6B]">
                      {[org.data_type, `${org.member_count} thành viên`].filter(Boolean).join(' · ')}
                    </span>
                  </span>
                  {org.id === current.id && <Check className="size-5 text-[#1570EF]" />}
                </button>
              ))}
              <div className="my-1 border-t border-[#ECEBEC]" />
              <Link
                to={`/projects/${current.id}/config/general`}
                onClick={close}
                className="flex items-center gap-3 rounded-xl p-3 text-[#141414]! hover:bg-[#F7F7F7]">
                <Sliders04 className="size-5" /> Quản lý Organization
              </Link>
            </>
          )}
        </Dialog>
      </Popover>
    </DialogTrigger>
  )
}

// ------------------------------------------------------------------ Tìm kiếm

const KIND_META: Record<SearchKind, { label: string; icon: ReactNode; tone: string }> = {
  project: { label: 'Project', icon: <Folder className="size-4" />, tone: 'bg-[#F0EBFD] text-[#6938EF]' },
  task: { label: 'Task', icon: <File02 className="size-4" />, tone: 'bg-[#EFEFEF] text-[#525252]' },
  job: { label: 'Job', icon: <FileCheck02 className="size-4" />, tone: 'bg-[#EAF2FD] text-[#1570EF]' },
  member: { label: 'Nhân sự', icon: <User01 className="size-4" />, tone: 'bg-[#E7F6EC] text-[#17B26A]' },
}

/**
 * mine = Anno: chỉ tìm trong job của mình, bấm kết quả mở ở "Job của tôi".
 * Ô còn trống mà bấm vào → "Đã xem gần đây": các kết quả đã mở từ ô tìm kiếm (lưu theo tài khoản + organization).
 */
export function SearchBox({ orgId, mine }: { orgId: number; mine?: boolean }) {
  const navigate = useNavigate()
  const { user } = useAuth()
  const userId = user?.id ?? 0
  const [term, setTerm] = useState('')
  const [result, setResult] = useState<SearchResult | null>(null)
  const [open, setOpen] = useState(false)
  const scopeKey = `${userId}:${orgId}`
  const [historyScope, setHistoryScope] = useState(scopeKey)
  const [history, setHistory] = useState<SearchHistoryItem[]>(() => loadHistory(userId, orgId))
  if (historyScope !== scopeKey) {
    // Đổi organization / tài khoản → đọc lịch sử của phạm vi mới.
    setHistoryScope(scopeKey)
    setHistory(loadHistory(userId, orgId))
  }

  useEffect(() => {
    const q = term.trim()
    if (!q) return
    const timer = setTimeout(() => {
      searchOrg(orgId, q).then(setResult, () => setResult(null))
    }, 250)
    return () => clearTimeout(timer)
  }, [term, orgId])

  const go = (path: string) => {
    setOpen(false)
    setTerm('')
    navigate(`/projects/${orgId}/${path}`)
  }
  /** Mở một kết quả tìm kiếm và ghi vào lịch sử. */
  const pick = (kind: SearchKind, label: string, path: string, sub?: string) => {
    setHistory(addHistory(userId, orgId, { kind, label, sub, path }))
    go(path)
  }
  const empty =
    result && !result.projects.length && !result.tasks.length && !result.jobs.length && !result.members.length
  const typing = Boolean(term.trim())

  return (
    <div className="relative hidden md:block">
      <div className="flex h-11 w-65 items-center gap-2 rounded-full border border-[#ECEBEC] bg-white px-4 lg:w-75">
        <input
          value={term}
          onChange={(e) => {
            setTerm(e.target.value)
            setOpen(true)
          }}
          onFocus={() => setOpen(true)}
          onBlur={() => setTimeout(() => setOpen(false), 150)}
          onKeyDown={(e) => {
            if (e.key === 'Escape') setOpen(false)
          }}
          placeholder={mine ? 'Tìm job, task…' : 'Tìm job, task, nhân sự…'}
          className="min-w-0 flex-1 bg-transparent text-sm outline-none placeholder:text-[#A3A3A3]"
        />
        <SearchLg className="size-4 text-[#6B6B6B]" />
      </div>
      {open && !typing && (
        <div
          className={cx(
            POPOVER,
            'absolute right-0 top-12 z-40 w-85 p-2 animate-in fade-in slide-in-from-top-1 duration-150',
          )}>
          <div className="flex items-center justify-between px-3 py-1">
            <p className="flex items-center gap-1.5 text-xs font-semibold uppercase text-[#A3A3A3]">
              <ClockRewind className="size-3.5" /> Đã xem gần đây
            </p>
            {history.length > 0 && (
              <button
                type="button"
                onMouseDown={(e) => e.preventDefault()}
                onClick={() => setHistory(clearHistory(userId, orgId))}
                className="rounded-md px-1.5 py-0.5 text-xs font-semibold text-[#6B6B6B] hover:bg-[#F1F0F1] hover:text-[#C11574]">
                Xoá lịch sử
              </button>
            )}
          </div>
          {history.length === 0 ? (
            <p className="px-3 pb-2 pt-1 text-sm text-[#6B6B6B]">
              Chưa có lịch sử. Gõ mã job (vd. J-123), tên task{mine ? '' : ' hoặc tên nhân sự'} để tìm — kết quả bạn mở
              sẽ hiện ở đây.
            </p>
          ) : (
            history.map((h) => (
              <div key={h.path} className="group flex items-center rounded-lg hover:bg-[#F7F7F7]">
                <button
                  type="button"
                  onMouseDown={(e) => e.preventDefault()}
                  onClick={() => pick(h.kind, h.label, h.path, h.sub)}
                  className="flex min-w-0 flex-1 items-center gap-2.5 px-3 py-2 text-left text-sm">
                  <span
                    className={cx(
                      'flex size-7 shrink-0 items-center justify-center rounded-lg',
                      KIND_META[h.kind].tone,
                    )}>
                    {KIND_META[h.kind].icon}
                  </span>
                  <span className="min-w-0 flex-1">
                    <span className="block truncate font-semibold text-[#141414]">{h.label}</span>
                    <span className="block truncate text-xs text-[#6B6B6B]">
                      {[KIND_META[h.kind].label, h.sub, ago(h.at)].filter(Boolean).join(' · ')}
                    </span>
                  </span>
                </button>
                <button
                  type="button"
                  aria-label={`Xoá ${h.label} khỏi lịch sử`}
                  onMouseDown={(e) => e.preventDefault()}
                  onClick={() => setHistory(removeHistory(userId, orgId, h.path))}
                  className="mr-1.5 flex size-7 shrink-0 items-center justify-center rounded-full text-[#A3A3A3] opacity-0 hover:bg-[#ECEBEC] hover:text-[#141414] focus-visible:opacity-100 group-hover:opacity-100">
                  <XClose className="size-4" />
                </button>
              </div>
            ))
          )}
        </div>
      )}
      {open && typing && result && (
        <div
          className={cx(
            POPOVER,
            'absolute right-0 top-12 z-40 w-85 p-2 animate-in fade-in slide-in-from-top-1 duration-150',
          )}>
          {empty && <p className="p-3 text-sm text-[#6B6B6B]">Không tìm thấy kết quả.</p>}
          <SearchGroup title="Project">
            {result.projects.map((r) => (
              <SearchItem key={r.id} onClick={() => pick('project', r.name, `data/tasks?project=${r.id}`)}>
                {r.name}
              </SearchItem>
            ))}
          </SearchGroup>
          <SearchGroup title="Task">
            {result.tasks.map((r) => (
              <SearchItem
                key={r.id}
                sub={r.dataset_name}
                onClick={() => pick('task', r.name, `data/jobs?task=${r.id}`, r.dataset_name)}>
                {r.name}
              </SearchItem>
            ))}
          </SearchGroup>
          <SearchGroup title="Job">
            {result.jobs.map((r) => (
              <SearchItem
                key={r.id}
                sub={r.task_name}
                onClick={() =>
                  pick(
                    'job',
                    r.code,
                    r.path ?? (mine ? `anno/jobs?job=${r.id}` : `data/jobs?task=${r.task}&job=${r.id}`),
                    r.task_name,
                  )
                }>
                {r.code}
              </SearchItem>
            ))}
          </SearchGroup>
          <SearchGroup title="Nhân sự">
            {result.members.map((r) => (
              <SearchItem
                key={r.id}
                sub={`@${r.username}`}
                onClick={() => pick('member', r.full_name, `people/members?user=${r.id}`, `@${r.username}`)}>
                {r.full_name}
              </SearchItem>
            ))}
          </SearchGroup>
        </div>
      )}
    </div>
  )
}

function SearchGroup({ title, children }: { title: string; children: ReactNode[] }) {
  if (children.length === 0) return null
  return (
    <div className="py-1">
      <p className="px-3 py-1 text-xs font-semibold uppercase text-[#A3A3A3]">{title}</p>
      {children}
    </div>
  )
}

function SearchItem({ children, sub, onClick }: { children: ReactNode; sub?: string; onClick: () => void }) {
  return (
    <button
      type="button"
      onMouseDown={(e) => e.preventDefault()}
      onClick={onClick}
      className="flex w-full items-baseline gap-2 rounded-lg px-3 py-2 text-left text-sm hover:bg-[#F7F7F7]">
      <span className="font-semibold text-[#141414]">{children}</span>
      {sub && <span className="truncate text-xs text-[#6B6B6B]">{sub}</span>}
    </button>
  )
}

// ------------------------------------------------------------------ Thông báo

const ALERT_STYLE: Record<AlertKind, { icon: ReactNode; tone: string }> = {
  overdue: { icon: <Clock className="size-5" />, tone: 'bg-[#FDEAF4] text-[#C11574]' },
  rework: { icon: <AlertCircle className="size-5" />, tone: 'bg-[#FEF0E7] text-[#E04F16]' },
  ready: { icon: <CheckCircle className="size-5" />, tone: 'bg-[#E7F6EC] text-[#17B26A]' },
  audit: { icon: <Shield01 className="size-5" />, tone: 'bg-[#F0EBFD] text-[#6938EF]' },
  overload: { icon: <Users01 className="size-5" />, tone: 'bg-[#FEF0E7] text-[#E04F16]' },
  new_task: { icon: <File04 className="size-5" />, tone: 'bg-[#EFEFEF] text-[#525252]' },
  due_soon: { icon: <Clock className="size-5" />, tone: 'bg-[#FEF0E7] text-[#E04F16]' },
  audit_fail: { icon: <Shield01 className="size-5" />, tone: 'bg-[#FDEAF4] text-[#C11574]' },
  cvat_unlinked: { icon: <AlertCircle className="size-5" />, tone: 'bg-[#EAF2FD] text-[#1570EF]' },
  assigned: { icon: <File04 className="size-5" />, tone: 'bg-[#EAF2FD] text-[#1570EF]' },
}

const readKey = (userId: number, orgId: number) => `vanohub.alerts.read.${userId}.${orgId}`

function loadRead(userId: number, orgId: number): Set<string> {
  try {
    return new Set(JSON.parse(localStorage.getItem(readKey(userId, orgId)) ?? '[]') as string[])
  } catch {
    return new Set()
  }
}

function alertPath(alert: Alert) {
  const link = alert.link
  switch (link.type) {
    case 'job':
      return `data/jobs?task=${link.task}&job=${link.id}`
    case 'task':
      return `data/jobs?task=${link.id}`
    case 'queue':
      return link.tab === 'done' ? 'data/jobs?stage=done' : 'data/jobs?stage=qc2&status=unassigned'
    case 'audit':
      return `quality/audits/${link.id}`
    case 'cvat':
      return 'config/cvat'
    case 'member':
      return `people/members?user=${link.id}`
    case 'my_job':
      return `anno/jobs?job=${link.id}`
    case 'qc1_job':
      return `qc1/queue?job=${link.id}`
    case 'qc2_audit':
      return `qc2/audits/${link.id}${link.sample ? `?sample=${link.sample}` : ''}`
  }
}

export function AlertsBell({ orgId }: { orgId: number }) {
  const { user } = useAuth()
  const userId = user?.id ?? 0
  const navigate = useNavigate()
  const [tick, setTick] = useState(0)
  const { data } = useRequest(`alerts:${userId}:${orgId}:${tick}`, () => listAlerts(orgId))
  const scopeKey = `${userId}:${orgId}`
  const [readScope, setReadScope] = useState(scopeKey)
  const [read, setRead] = useState<Set<string>>(() => loadRead(userId, orgId))
  if (readScope !== scopeKey) {
    setReadScope(scopeKey)
    setRead(loadRead(userId, orgId))
  }
  const [tab, setTab] = useState<'all' | 'unread'>('all')
  useEffect(() => {
    const timer = setInterval(() => setTick((t) => t + 1), 60_000) // cập nhật mỗi phút
    return () => clearInterval(timer)
  }, [])

  const alerts = useMemo(() => data ?? [], [data])
  const unread = alerts.filter((a) => !read.has(a.key))
  const save = (next: Set<string>) => {
    setRead(next)
    try {
      localStorage.setItem(readKey(userId, orgId), JSON.stringify([...next].slice(-500)))
    } catch {
      /* trình duyệt chặn lưu → chỉ nhớ trong phiên */
    }
  }
  const shown = tab === 'all' ? alerts : unread

  return (
    <DialogTrigger>
      <AriaButton
        aria-label="Thông báo"
        className={cx(
          'relative flex size-11 items-center justify-center rounded-full border border-[#ECEBEC] bg-white outline-none hover:bg-[#F7F7F7]',
          TRIGGER_FX,
        )}>
        <Bell01 className="size-5" />
        {unread.length > 0 && (
          <span className="absolute right-2.5 top-2.5 size-2 rounded-full bg-[#C11574] ring-2 ring-white" />
        )}
      </AriaButton>
      <Popover placement="bottom end" className={cx(POPOVER, 'w-105 max-w-[calc(100vw-24px)]')}>
        <Dialog className="outline-none" aria-label="Thông báo">
          {({ close }) => (
            <>
              <div className="flex items-center justify-between px-5 pt-4">
                <h3 className="text-xl font-bold">Thông báo</h3>
                <button
                  type="button"
                  className="text-sm font-semibold text-[#1570EF]"
                  onClick={() => save(new Set([...read, ...alerts.map((a) => a.key)]))}>
                  Đánh dấu đã đọc
                </button>
              </div>
              <div className="flex gap-5 border-b border-[#ECEBEC] px-5 pt-3">
                {(['all', 'unread'] as const).map((key) => (
                  <button
                    key={key}
                    type="button"
                    onClick={() => setTab(key)}
                    className={cx(
                      '-mb-px flex items-center gap-1.5 border-b-2 pb-2 text-sm',
                      tab === key
                        ? 'border-[#1570EF] font-semibold text-[#1570EF]'
                        : 'border-transparent text-[#3D3D3D]',
                    )}>
                    {key === 'all' ? 'Tất cả' : 'Chưa đọc'}
                    {key === 'unread' && unread.length > 0 && (
                      <span className="rounded-full bg-[#F0EBFD] px-1.5 text-xs font-semibold text-[#3E1C96]">
                        {unread.length}
                      </span>
                    )}
                  </button>
                ))}
              </div>
              <div className="max-h-110 overflow-y-auto">
                {shown.length === 0 && <p className="p-6 text-center text-sm text-[#6B6B6B]">Không có thông báo.</p>}
                {shown.map((alert) => (
                  <button
                    key={alert.key}
                    type="button"
                    onClick={() => {
                      save(new Set([...read, alert.key]))
                      close()
                      navigate(`/projects/${orgId}/${alertPath(alert)}`)
                    }}
                    className="flex w-full items-start gap-3 border-b border-[#F1F0F1] px-5 py-3.5 text-left hover:bg-[#FAFAFA]">
                    <span
                      className={cx(
                        'flex size-10 shrink-0 items-center justify-center rounded-full',
                        ALERT_STYLE[alert.kind].tone,
                      )}>
                      {ALERT_STYLE[alert.kind].icon}
                    </span>
                    <span className="min-w-0 flex-1">
                      <span className="block font-semibold text-[#141414]">{alert.title}</span>
                      <span className="mt-0.5 flex justify-between gap-2 text-sm text-[#6B6B6B]">
                        <span className="truncate">{alert.subtitle}</span>
                        <span className="shrink-0">{ago(alert.at)}</span>
                      </span>
                    </span>
                    {!read.has(alert.key) && <span className="mt-2 size-2 shrink-0 rounded-full bg-[#1570EF]" />}
                  </button>
                ))}
              </div>
            </>
          )}
        </Dialog>
      </Popover>
    </DialogTrigger>
  )
}

// ------------------------------------------------------------------ Tài khoản

const ROLE_SHORT: Record<string, string> = { project_manager: 'PM', qc2: 'QC2', qc1: 'QC1', annotator: 'Anno' }

export function UserMenu({ project, onChangePassword }: { project: ProjectDetail; onChangePassword: () => void }) {
  const { user, logout } = useAuth()
  const navigate = useNavigate()
  const name = [user?.first_name, user?.last_name].filter(Boolean).join(' ') || user?.username || ''
  const mainRole =
    ['project_manager', 'qc2', 'qc1', 'annotator'].find((r) => project.my_roles.includes(r as never)) ?? 'annotator'
  const short = ROLE_SHORT[mainRole]
  // Avatar: PM giữ chữ "PM" như thiết kế; người khác dùng chữ cái đầu của tên (vd. "MA").
  const badge = mainRole === 'project_manager' ? short : initials(name)

  return (
    <DialogTrigger>
      <AriaButton
        aria-label="Tài khoản"
        className={cx(
          'relative flex size-11 items-center justify-center rounded-full bg-[#1570EF] text-sm font-bold text-white outline-none hover:bg-[#175CD3]',
          TRIGGER_FX,
        )}>
        {badge}
        <span className="absolute bottom-0.5 right-0.5 size-2.5 rounded-full bg-[#17B26A] ring-2 ring-white" />
      </AriaButton>
      <Popover placement="bottom end" className={cx(POPOVER, 'w-65 p-2')}>
        <Dialog className="outline-none" aria-label="Tài khoản">
          {({ close }) => (
            <>
              <div className="flex items-center gap-3 p-3">
                <span className="flex size-10 items-center justify-center rounded-full bg-[#EAF2FD] text-sm font-bold text-[#1570EF]">
                  {badge}
                </span>
                <span className="min-w-0">
                  <span className="block truncate font-semibold">{name}</span>
                  <span className="block truncate text-sm text-[#6B6B6B]">
                    @{user?.username} · {short}
                  </span>
                </span>
              </div>
              <div className="my-1 border-t border-[#ECEBEC]" />
              <MenuRow
                icon={<User01 className="size-5" />}
                onClick={() => {
                  close()
                  navigate(`/projects/${project.id}/settings`)
                }}>
                Hồ sơ
              </MenuRow>
              <MenuRow
                icon={<Settings01 className="size-5" />}
                onClick={() => {
                  close()
                  onChangePassword()
                }}>
                Đổi mật khẩu
              </MenuRow>
              <div className="my-1 border-t border-[#ECEBEC]" />
              <MenuRow icon={<LogOut01 className="size-5" />} onClick={logout}>
                Đăng xuất
              </MenuRow>
            </>
          )}
        </Dialog>
      </Popover>
    </DialogTrigger>
  )
}

function MenuRow({ icon, children, onClick }: { icon: ReactNode; children: ReactNode; onClick: () => void }) {
  return (
    <button
      type="button"
      onClick={onClick}
      className="group flex w-full items-center gap-3 rounded-xl px-3 py-2.5 text-left text-[#141414] outline-none transition-all duration-150 hover:bg-[#F2F4F7] focus-visible:bg-[#F2F4F7] active:scale-[0.98] active:bg-[#EAF2FD] [&>svg]:transition-colors hover:[&>svg]:text-[#1570EF]">
      {icon}
      {children}
    </button>
  )
}
