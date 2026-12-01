import { Badge, StatusDot, type Tone } from '../../shared/ui/primitives'
import type { Role } from '../../shared/types/roles'
import type { MemberStatus } from '../data/types'

const POSITION: Record<Role, { label: string; tone: Tone }> = {
  project_manager: { label: 'PM', tone: 'blue' },
  qc2: { label: 'QC2', tone: 'blue' },
  qc1: { label: 'QC1', tone: 'orange' },
  annotator: { label: 'Anno', tone: 'purple' },
}

/** Vị trí gán trực tiếp (PM kiêm QC2 chỉ hiện PM). */
export function PositionBadges({ roles }: { roles: Role[] }) {
  const order: Role[] = ['project_manager', 'qc2', 'qc1', 'annotator']
  return (
    <span className="flex flex-wrap gap-1.5">
      {order
        .filter((r) => roles.includes(r))
        .map((r) => (
          <Badge key={r} tone={POSITION[r].tone}>
            {POSITION[r].label}
          </Badge>
        ))}
    </span>
  )
}

export function MemberStatusDot({ status }: { status: MemberStatus }) {
  if (status === 'overloaded') return <StatusDot tone="orange">Quá tải</StatusDot>
  if (status === 'offline') return <StatusDot tone="gray">Offline</StatusDot>
  return <StatusDot tone="green">Onboard</StatusDot>
}
