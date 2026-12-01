import { Check, Loading02, RefreshCw01, Stars02 } from '@untitledui/icons'
import { useAction } from '../../shared/hooks/useAction'
import { Avatar, Badge, Button, type Tone } from '../../shared/ui/primitives'
import { toast } from '../../shared/ui/toast'
import { cx } from '../../utils/cx'
import type { Job } from '../jobs/types'
import PersonHoverCard from '../people/PersonHoverCard'
import { syncMyJobsWithCvat, syncProjectWithCvat } from '../projects/api'
import { useProject } from '../projects/projectContext'
import { formatCvatSyncSummary, formatMyCvatSyncSummary } from '../projects/projectHelpers'
import { jobPeopleWithRoles } from './utils'

/**
 * Nút đồng bộ project / task / job từ CVAT cho cả PM (toàn org) và Anno / QC1 / QC2 (các batch mình giữ).
 * Chỉ hiện khi organization đã gắn với CVAT (`project.cvat_org_id != null`).
 */
export function SyncCvatJobsButton({ onSynced }: { onSynced?: () => void }) {
  const { projectId: orgId, project, can, reload } = useProject()
  const { run, pending } = useAction()

  const canOrgSync = can('manage_data')
  const canSelfSync = can('annotate') || can('review_qc1') || can('perform_audit')
  if (!project.cvat_org_id || (!canOrgSync && !canSelfSync)) return null

  async function handleSync() {
    if (canOrgSync) {
      const result = await run(() => syncProjectWithCvat(orgId))
      if (!result) return
      toast.success(formatCvatSyncSummary(result), result.assignee_error || undefined)
    } else {
      const result = await run(() => syncMyJobsWithCvat(orgId, true))
      if (!result) return
      toast.success(formatMyCvatSyncSummary(result))
    }
    onSynced?.()
    reload()
  }

  return (
    <Button
      variant="secondary"
      icon={<RefreshCw01 className={cx('size-4', pending && 'animate-spin')} />}
      onClick={handleSync}
      disabled={pending}>
      {pending ? 'Đang đồng bộ…' : 'Đồng bộ từ CVAT'}
    </Button>
  )
}

/** State của CVAT job (new / in progress / rejected / completed). */
export function StateBadge({ state }: { state: string }) {
  const map: Record<string, { tone: Tone; icon: React.ReactNode }> = {
    new: { tone: 'gray', icon: <Stars02 className="size-3" /> },
    'in progress': { tone: 'blue', icon: <Loading02 className="size-3" /> },
    rejected: { tone: 'pink', icon: null },
    completed: { tone: 'green', icon: <Check className="size-3" /> },
  }
  const item = map[state] ?? { tone: 'gray' as Tone, icon: null }
  return (
    <Badge tone={item.tone} icon={item.icon}>
      {state || '—'}
    </Badge>
  )
}

/** Stage của CVAT job (annotation / validation / acceptance). */
export function StageBadge({ stage }: { stage: string }) {
  const tone: Tone = stage === 'validation' ? 'orange' : stage === 'acceptance' ? 'teal' : 'purple'
  return <Badge tone={tone}>{stage || '—'}</Badge>
}

/** Cụm avatar Anno → QC1 → QC2 của job; rê chuột vào từng avatar → thẻ thông tin tài khoản. */
export function JobPeople({ job, size = 'sm' }: { job: Job; size?: 'sm' | 'md' }) {
  // Người đang làm hiện rõ; người đã bị gỡ / đổi hiện mờ (vẫn xem được thông tin khi rê chuột).
  const people = job.participants ?? jobPeopleWithRoles(job).map((p) => ({ ...p, current: true }))
  if (people.length === 0) return <span className="text-[#A3A3A3]">—</span>
  return (
    // Chặn click lan lên dòng bảng (dòng bấm vào là mở chi tiết job).
    <span className="flex -space-x-1.5" onClick={(e) => e.stopPropagation()}>
      {people.map(({ user, role, current }) => (
        <PersonHoverCard key={`${role}-${user.id}`} user={user} role={role} removed={!current}>
          <Avatar name={user.full_name} size={size} noTitle className={current ? undefined : 'opacity-40 grayscale'} />
        </PersonHoverCard>
      ))}
    </span>
  )
}
