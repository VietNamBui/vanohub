import { AlertOctagon, AlertTriangle, Bell01, Check, CheckCircle, ClipboardCheck, Clock, InfoCircle, UserCheck01, XClose } from '@untitledui/icons'
import { useEffect, useEffectEvent, useState } from 'react'
import { useNavigate } from 'react-router'
import { Tabs } from '@/components/application/tabs/tabs'
import { Badge } from '@/components/base/badges/badges'
import { Button } from '@/components/base/buttons/button'
import { FeaturedIcon } from '@/components/foundations/featured-icon/featured-icon'
import { useAuth } from '../features/auth/useAuth'
import { markProjectNotificationsRead } from '../features/projects/api'
import { canMarkNotificationRead, sortUnifiedNotifications } from '../features/projects/projectHelpers'
import type { NotificationCategory, ProjectSummary, UnifiedNotification } from '../features/projects/types'
import { alertPath, listAlerts, parsePersistedNotificationId, type Alert } from '../features/shell/api'
import { formatDateTime, formatRelative } from '../shared/utils/format'
import { cx } from '@/utils/cx'

const POLL_MS = 60_000

const CATEGORY_LABELS: Record<NotificationCategory, string> = {
  escalated: 'Escalated',
  rework: 'Rework',
  deadline: 'Hạn nộp',
  review_needed: 'Cần kiểm',
  assigned: 'Giao việc',
  dispute: 'Khiếu nại',
  qc_pass: 'Đạt QC',
  announcement: 'Thông báo',
}

const CATEGORY_ORDER: NotificationCategory[] = [
  'escalated',
  'rework',
  'deadline',
  'review_needed',
  'assigned',
  'dispute',
  'qc_pass',
  'announcement',
]

interface ScopedNotification extends UnifiedNotification {
  projectId: number
  projectName: string
  scopedKey: string
}

interface FeedSnapshot {
  items: ScopedNotification[]
  allCount: number
  unreadCount: number
}

interface FeedState extends FeedSnapshot {
  scope: string
  error: unknown
}

function mapAlertToScoped(project: ProjectSummary, alert: Alert): ScopedNotification {
  const notifId = alert.notification_id ?? parsePersistedNotificationId(alert.key)
  const category: NotificationCategory =
    alert.kind === 'overdue' || alert.kind === 'due_soon'
      ? 'deadline'
      : alert.kind in CATEGORY_LABELS
        ? (alert.kind as NotificationCategory)
        : 'review_needed'
  return {
    id: alert.key,
    notification_id: notifId,
    source: notifId != null ? 'system' : 'deadline',
    category,
    title: alert.title,
    body: alert.subtitle,
    job_id: alert.link.type === 'job' || alert.link.type === 'my_job' || alert.link.type === 'qc1_job' ? (alert.link.id ?? null) : null,
    action_url: `/projects/${project.id}/${alertPath(alert)}`,
    is_read: Boolean(alert.is_read),
    is_pinned_pending: Boolean(alert.pinned),
    created_at: alert.at,
    projectId: project.id,
    projectName: project.name,
    scopedKey: `${project.id}:${alert.key}`,
  }
}

async function fetchNotifications(projects: ProjectSummary[], userId: number): Promise<FeedSnapshot> {
  if (!projects.length || !userId) return { items: [], allCount: 0, unreadCount: 0 }
  if (projects.length === 1) {
    const project = projects[0]
    const alerts = await listAlerts(project.id, { includeOps: false })
    const items = alerts.map((alert) => mapAlertToScoped(project, alert))
    return {
      allCount: items.length,
      unreadCount: items.filter((item) => !item.is_read).length,
      items,
    }
  }
  const results = await Promise.allSettled(
    projects.map(async (project) => {
      const alerts = await listAlerts(project.id, { includeOps: false })
      const items = alerts.map((alert) => mapAlertToScoped(project, alert))
      return {
        allCount: items.length,
        unreadCount: items.filter((item) => !item.is_read).length,
        items,
      }
    }),
  )
  const fulfilled = results.filter((r): r is PromiseFulfilledResult<FeedSnapshot> => r.status === 'fulfilled')
  if (fulfilled.length === 0 && results.length > 0) {
    const firstRejected = results.find((r): r is PromiseRejectedResult => r.status === 'rejected')
    throw firstRejected?.reason ?? new Error('Không tải được thông báo.')
  }
  return {
    allCount: fulfilled.reduce((sum, r) => sum + r.value.allCount, 0),
    unreadCount: fulfilled.reduce((sum, r) => sum + r.value.unreadCount, 0),
    items: sortUnifiedNotifications(fulfilled.flatMap((r) => r.value.items)),
  }
}

function CategoryIcon({ category }: { category: NotificationCategory }) {
  if (category === 'escalated') {
    return <FeaturedIcon icon={AlertOctagon} color="error" theme="light" size="md" />
  }
  if (category === 'rework') {
    return <FeaturedIcon icon={AlertTriangle} color="warning" theme="light" size="md" />
  }
  if (category === 'deadline') {
    return <FeaturedIcon icon={Clock} color="warning" theme="light" size="md" />
  }
  if (category === 'assigned') {
    return <FeaturedIcon icon={UserCheck01} color="brand" theme="light" size="md" />
  }
  if (category === 'review_needed') {
    return <FeaturedIcon icon={ClipboardCheck} color="brand" theme="light" size="md" />
  }
  if (category === 'dispute') {
    return <FeaturedIcon icon={InfoCircle} color="brand" theme="light" size="md" />
  }
  if (category === 'qc_pass') {
    return <FeaturedIcon icon={CheckCircle} color="success" theme="light" size="md" />
  }
  return <FeaturedIcon icon={Bell01} color="brand" theme="light" size="md" />
}

/**
 * Chuông thông báo + Drawer trượt phải 440px (Tất cả / Chưa đọc, Đánh dấu đã đọc).
 */
export default function NotificationBell({ projects }: { projects: ProjectSummary[] }) {
  const { user } = useAuth()
  const navigate = useNavigate()
  const userId = user?.id ?? 0
  const [open, setOpen] = useState(false)
  const [tab, setTab] = useState<'all' | 'unread'>('all')
  const [categoryFilter, setCategoryFilter] = useState<'all' | NotificationCategory>('all')
  const [refreshTick, setRefreshTick] = useState(0)
  const [feed, setFeed] = useState<FeedState>({ scope: '', items: [], allCount: 0, unreadCount: 0, error: null })
  const scopeKey = projects.map((p) => p.id).join(',')
  const fullScope = `${scopeKey}:${userId}`
  const multiProject = projects.length > 1

  const loadFeed = useEffectEvent(() => fetchNotifications(projects, userId))

  useEffect(() => {
    let ignore = false
    loadFeed().then(
      (snapshot) => {
        if (!ignore) setFeed({ scope: fullScope, ...snapshot, error: null })
      },
      (error: unknown) => {
        if (!ignore) {
          setFeed((prev) =>
            prev.scope === fullScope
              ? { ...prev, error }
              : { scope: fullScope, items: [], allCount: 0, unreadCount: 0, error },
          )
        }
      },
    )
    return () => {
      ignore = true
    }
  }, [fullScope, refreshTick])

  useEffect(() => {
    const timer = setInterval(() => setRefreshTick((t) => t + 1), POLL_MS)
    return () => clearInterval(timer)
  }, [])

  useEffect(() => {
    if (!open) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setOpen(false)
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [open])

  const isLoading = feed.scope !== fullScope
  const error = feed.scope === fullScope ? feed.error : null
  const items = feed.scope === fullScope ? feed.items : []
  const allCount = feed.scope === fullScope ? feed.allCount : 0
  const unreadCount = feed.scope === fullScope ? feed.unreadCount : 0
  const tabItems = tab === 'unread' ? items.filter((i) => !i.is_read) : items
  const availableCategories = CATEGORY_ORDER.filter(
    (cat) => cat === categoryFilter || items.some((item) => item.category === cat),
  )
  const visible = categoryFilter === 'all' ? tabItems : tabItems.filter((i) => i.category === categoryFilter)

  async function markAllRead() {
    setFeed((prev) => {
      const marked = prev.items.filter((item) => canMarkNotificationRead(item)).length
      return {
        ...prev,
        unreadCount: Math.max(0, prev.unreadCount - marked),
        items: prev.items.map((item) => (canMarkNotificationRead(item) ? { ...item, is_read: true } : item)),
      }
    })
    try {
      await Promise.allSettled(projects.map((p) => markProjectNotificationsRead(p.id)))
      setRefreshTick((t) => t + 1)
    } catch {
      // ignore optimistic failure
    }
  }

  async function handleItemClick(item: ScopedNotification) {
    if (canMarkNotificationRead(item)) {
      setFeed((prev) => ({
        ...prev,
        unreadCount: Math.max(0, prev.unreadCount - 1),
        items: prev.items.map((it) => (it.scopedKey === item.scopedKey ? { ...it, is_read: true } : it)),
      }))
      try {
        await markProjectNotificationsRead(item.projectId, item.notification_id ?? item.id)
      } catch {
        // ignore optimistic failure
      }
    }
    setOpen(false)
    if (item.action_url) {
      navigate(item.action_url)
    }
  }

  return (
    <>
      <button
        type="button"
        onClick={() => {
          setOpen(true)
          setRefreshTick((t) => t + 1)
        }}
        aria-label={unreadCount ? `Thông báo, ${unreadCount} chưa đọc` : 'Thông báo'}
        className="relative flex size-10 cursor-pointer items-center justify-center rounded-lg text-tertiary transition hover:bg-primary_hover hover:text-secondary"
      >
        <Bell01 className="size-5" />
        {unreadCount > 0 && (
          <span className="absolute top-1.5 right-1.5 size-2.5 rounded-full bg-fg-error-secondary ring-2 ring-white" />
        )}
      </button>

      {open && (
        <div className="fixed inset-0 z-50 flex justify-end" role="dialog" aria-modal="true" aria-label="Thông báo">
          <div className="fixed inset-0 bg-overlay/70 backdrop-blur-[2px]" onClick={() => setOpen(false)} />

          <aside className="relative z-10 flex h-full w-full max-w-110 flex-col border-l border-secondary bg-primary shadow-2xl">
            <div className="flex items-center justify-between px-6 pt-6 pb-4">
              <h2 className="text-xl font-semibold text-primary">Thông báo</h2>
              <div className="flex items-center gap-2">
                <Button
                  color="link-color"
                  size="sm"
                  iconLeading={Check}
                  onPress={() => void markAllRead()}
                >
                  Đánh dấu đã đọc
                </Button>
                <Button
                  color="tertiary"
                  size="xs"
                  iconLeading={XClose}
                  aria-label="Đóng thông báo"
                  onPress={() => setOpen(false)}
                />
              </div>
            </div>

            <Tabs selectedKey={tab} onSelectionChange={(key) => setTab(key as 'all' | 'unread')}>
              <Tabs.List type="underline" size="sm" aria-label="Bộ lọc thông báo" className="gap-6 px-6">
                <Tabs.Item id="all">
                  {({ isSelected }) => (
                    <>
                      Tất cả
                      <Badge size="sm" type="pill-color" color={isSelected ? 'brand' : 'gray'}>
                        {allCount}
                      </Badge>
                    </>
                  )}
                </Tabs.Item>
                <Tabs.Item id="unread">
                  {({ isSelected }) => (
                    <>
                      Chưa đọc
                      <Badge size="sm" type="pill-color" color={isSelected ? 'brand' : 'gray'}>
                        {unreadCount}
                      </Badge>
                    </>
                  )}
                </Tabs.Item>
              </Tabs.List>
            </Tabs>

            {availableCategories.length > 0 && (
              <div
                className="flex flex-wrap items-center gap-1.5 border-b border-secondary px-6 py-2.5"
                role="group"
                aria-label="Lọc theo loại thông báo"
              >
                <button
                  type="button"
                  onClick={() => setCategoryFilter('all')}
                  aria-pressed={categoryFilter === 'all'}
                  className={cx(
                    'cursor-pointer rounded-full px-2.5 py-1 text-xs font-medium transition',
                    categoryFilter === 'all'
                      ? 'bg-brand-solid text-white'
                      : 'bg-secondary text-secondary hover:bg-primary_hover',
                  )}
                >
                  Tất cả loại
                </button>
                {availableCategories.map((cat) => {
                  const active = categoryFilter === cat
                  return (
                    <button
                      key={cat}
                      type="button"
                      onClick={() => setCategoryFilter(active ? 'all' : cat)}
                      aria-pressed={active}
                      className={cx(
                        'cursor-pointer rounded-full px-2.5 py-1 text-xs font-medium transition',
                        active
                          ? 'bg-brand-solid text-white'
                          : 'bg-secondary text-secondary hover:bg-primary_hover',
                      )}
                    >
                      {CATEGORY_LABELS[cat]}
                    </button>
                  )
                })}
              </div>
            )}

            <div className="flex-1 overflow-y-auto py-2">
              {error != null && items.length === 0 ? (
                <p className="px-6 py-12 text-center text-sm text-error-primary">Không tải được thông báo.</p>
              ) : isLoading && items.length === 0 ? (
                <p className="px-6 py-12 text-center text-sm text-tertiary">Đang tải…</p>
              ) : visible.length === 0 ? (
                <div className="flex flex-col items-center gap-2 px-6 py-14 text-center">
                  <FeaturedIcon icon={Bell01} color="gray" theme="light" size="md" />
                  <p className="text-sm font-semibold text-secondary">
                    {categoryFilter !== 'all'
                      ? `Không có thông báo loại "${CATEGORY_LABELS[categoryFilter]}"`
                      : tab === 'unread'
                        ? 'Không có thông báo chưa đọc'
                        : 'Chưa có thông báo nào'}
                  </p>
                  <p className="text-xs text-tertiary">Các thông báo của organization về rework, hạn nộp và phản hồi sẽ hiện ở đây.</p>
                </div>
              ) : (
                <ul className="divide-y divide-secondary">
                  {visible.map((item) => (
                    <li key={item.scopedKey}>
                      <button
                        type="button"
                        onClick={() => void handleItemClick(item)}
                        className={cx(
                          'relative flex w-full cursor-pointer gap-3 px-6 py-4 text-left transition hover:bg-primary_hover',
                          !item.is_read && 'bg-brand-primary_alt',
                        )}
                      >
                        {!item.is_read && (
                          <span className="absolute top-7 left-2.5 size-2 rounded-full bg-brand-solid" aria-label="Chưa đọc" />
                        )}
                        <CategoryIcon category={item.category} />
                        <div className="min-w-0 flex-1">
                          <div className="flex items-center gap-2">
                            <p className="text-sm font-semibold text-primary">
                              {multiProject ? `${item.projectName} · ${item.title}` : item.title}
                            </p>
                            {item.is_pinned_pending && (
                              <Badge size="sm" type="pill-color" color={item.category === 'escalated' ? 'error' : 'warning'}>
                                {item.category === 'escalated' ? 'Escalated' : 'Cần xử lý'}
                              </Badge>
                            )}
                          </div>
                          {item.body && (
                            <p className="mt-0.5 line-clamp-2 text-sm text-tertiary">{item.body}</p>
                          )}
                          <time
                            className="mt-1.5 block text-xs text-quaternary"
                            title={formatDateTime(item.created_at)}
                          >
                            {formatRelative(item.created_at)}
                          </time>
                        </div>
                      </button>
                    </li>
                  ))}
                </ul>
              )}
            </div>

            <footer className="border-t border-secondary px-6 py-4 text-xs text-tertiary">
              {allCount > items.length
                ? `Hiển thị ${items.length}/${allCount} thông báo gần nhất. Các thông báo cần xử lý sẽ được giữ nổi bật cho tới khi hoàn tất.`
                : 'Các thông báo cần xử lý sẽ được giữ nổi bật cho tới khi hoàn tất.'}
            </footer>
          </aside>
        </div>
      )}
    </>
  )
}
