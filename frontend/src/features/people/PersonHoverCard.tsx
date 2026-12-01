import type { ReactNode } from 'react'
import { Button as AriaButton, OverlayArrow, Tooltip, TooltipTrigger } from 'react-aria-components'
import type { UserBrief } from '../../shared/api/types'
import { Avatar, POPOVER_ANIM } from '../../shared/ui/primitives'
import { useProject } from '../projects/projectContext'
import { MemberStatusDot, PositionBadges } from './components'
import { useMemberDirectory } from './memberDirectory'

export type JobRole = 'Anno' | 'QC1' | 'QC2'

/** Avatar tròn; rê chuột (hoặc focus bằng bàn phím) → thẻ thông tin cơ bản của tài khoản. */
export default function PersonHoverCard({
  user,
  role,
  removed,
  children,
}: {
  user: UserBrief
  role?: JobRole
  removed?: boolean
  children: ReactNode
}) {
  const { projectId: orgId } = useProject()
  const directory = useMemberDirectory(orgId)
  const m = directory?.get(user.id)

  return (
    <TooltipTrigger delay={250} closeDelay={100}>
      <AriaButton
        aria-label={`${user.full_name}${role ? ` · ${role}` : ''}${removed ? ' (đã gỡ)' : ''}`}
        className="rounded-full outline-none focus-visible:ring-2 focus-visible:ring-[#1570EF]">
        {children}
      </AriaButton>
      <Tooltip
        placement="bottom"
        offset={8}
        className={`w-72 rounded-2xl border border-[#ECEBEC] bg-white p-4 text-left text-[#141414] shadow-xl outline-none ${POPOVER_ANIM}`}>
        <OverlayArrow>
          <svg
            width={12}
            height={12}
            viewBox="0 0 12 12"
            className="fill-white stroke-[#ECEBEC] group-placement-top:rotate-180">
            <path d="M0 12 L6 6 L12 12" />
          </svg>
        </OverlayArrow>
        <div className="flex items-start gap-3">
          <Avatar name={user.full_name} size="lg" />
          <div className="min-w-0 flex-1">
            <p className="truncate font-semibold">{user.full_name}</p>
            <p className="truncate text-sm text-[#6B6B6B]">@{user.username}</p>
            {m?.email && <p className="truncate text-xs text-[#6B6B6B]">{m.email}</p>}
          </div>
          {m && (
            <span className="shrink-0 pt-0.5 text-sm">
              <MemberStatusDot status={m.status} />
            </span>
          )}
        </div>
        {!directory && <p className="mt-3 text-sm text-[#6B6B6B]">Đang tải…</p>}
        {directory && !m && <p className="mt-3 text-sm text-[#6B6B6B]">Không còn thuộc organization này.</p>}
        {m && (
          <dl className="mt-3 space-y-2 border-t border-[#ECEBEC] pt-3 text-sm">
            <Line label="Team">{m.team?.name ?? <span className="text-[#A3A3A3]">Chưa có team</span>}</Line>
            <Line label="Vị trí">
              <PositionBadges roles={m.direct_roles} />
            </Line>
            <Line label="Đang giữ">{m.held.total} job</Line>
          </dl>
        )}
      </Tooltip>
    </TooltipTrigger>
  )
}

function Line({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex items-center gap-3">
      <dt className="w-20 shrink-0 text-[#6B6B6B]">{label}</dt>
      <dd className="flex min-w-0 flex-1 items-center">{children}</dd>
    </div>
  )
}
