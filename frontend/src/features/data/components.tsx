import { Check, Loading02, Stars02 } from '@untitledui/icons'
import { Avatar, Badge, type Tone } from '../../shared/ui/primitives'
import type { Job } from '../jobs/types'
import PersonHoverCard from '../people/PersonHoverCard'
import { jobPeopleWithRoles } from './utils'

/** State của CVAT job (new / in progress / rejected / completed). */
export function StateBadge({ state }: { state: string }) {
  const map: Record<string, { tone: Tone; icon: React.ReactNode }> = {
    new: { tone: 'gray', icon: <Stars02 className="size-3" /> },
    'in progress': { tone: 'blue', icon: <Loading02 className="size-3" /> },
    rejected: { tone: 'pink', icon: null },
    completed: { tone: 'green', icon: <Check className="size-3" /> },
  }
  const item = map[state] ?? { tone: 'gray' as Tone, icon: null }
  return <Badge tone={item.tone} icon={item.icon}>{state || '—'}</Badge>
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

