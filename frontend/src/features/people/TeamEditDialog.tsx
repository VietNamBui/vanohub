import { Minus, SearchLg } from '@untitledui/icons'
import { useState } from 'react'
import { getErrorMessage } from '../../shared/api/errors'
import { Avatar, Badge, Button, CancelButton, Field, Input, Modal, Notice, Person } from '../../shared/ui/primitives'
import { cx } from '../../utils/cx'
import { useProject } from '../projects/projectContext'
import { updateTeam } from '../teams/api'
import type { Team } from '../teams/types'
import { updateOrgMember } from './api'
import { PositionBadges } from './components'
import type { OrgMember } from './types'
import { toast } from '../../shared/ui/toast'

/**
 * "Sửa team": đổi tên, loại / thêm thành viên. Mọi thay đổi chỉ ghi khi bấm Lưu.
 * Loại khỏi team → người đó vẫn ở lại organization (không thuộc team nào).
 * Mỗi người chỉ thuộc một team (chốt 2026-11-28): người đang ở team khác hiện mờ, không thêm được —
 * phải gỡ họ khỏi team đó trước.
 */
export default function TeamEditDialog({
  team,
  members,
  onClose,
  onSaved,
  onDelete,
}: {
  team: Team
  members: OrgMember[]
  onClose: () => void
  onSaved: () => void
  onDelete: () => void
}) {
  const { projectId: orgId } = useProject()
  const original = members.filter((m) => m.team?.id === team.id)
  const [name, setName] = useState(team.name)
  const [ids, setIds] = useState<number[]>(original.map((m) => m.user.id))
  const [pending, setPending] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const byId = new Map(members.map((m) => [m.user.id, m]))
  const inTeam = ids.map((id) => byId.get(id)).filter((m): m is OrgMember => Boolean(m))
  const others = members
    .filter((m) => !ids.includes(m.user.id))
    .sort(
      (a, b) => Number(Boolean(a.team)) - Number(Boolean(b.team)) || a.user.full_name.localeCompare(b.user.full_name),
    )
  const added = ids.filter((id) => !original.some((m) => m.user.id === id))
  const removed = original.filter((m) => !ids.includes(m.user.id)).map((m) => m.user.id)
  const dirty = name.trim() !== team.name || added.length > 0 || removed.length > 0

  async function save() {
    if (!name.trim()) return setError('Nhập tên team.')
    setPending(true)
    setError(null)
    try {
      if (name.trim() !== team.name) await updateTeam(orgId, team.id, { name: name.trim() })
      for (const id of added) await updateOrgMember(orgId, id, { team: team.id })
      for (const id of removed) await updateOrgMember(orgId, id, { team: null })
      toast.success('Đã lưu team', name.trim())
      onSaved()
    } catch (e) {
      setError(getErrorMessage(e))
    } finally {
      setPending(false)
    }
  }

  return (
    <Modal
      title="Sửa team"
      subtitle={team.name}
      onClose={onClose}
      width="max-w-[960px]"
      footer={
        <>
          <Button variant="danger" onClick={onDelete}>
            Xoá team
          </Button>
          <span className="mr-auto self-center text-sm text-[#B54708]">
            {(added.length > 0 || removed.length > 0) &&
              `Chưa lưu: thêm ${added.length} · loại ${removed.length} người`}
          </span>
          <CancelButton />
          <Button variant="primary" onClick={save} disabled={pending || !dirty}>
            Lưu
          </Button>
        </>
      }>
      <div className="space-y-5">
        <Field label="Tên team">
          <Input value={name} onChange={(e) => setName(e.target.value)} />
        </Field>
        <div className="grid gap-5 md:grid-cols-2">
          <div className="flex min-w-0 flex-col">
            <span className="mb-1.5 flex h-[21px] items-baseline justify-between text-sm font-semibold">
              Thành viên <span className="font-normal text-[#6B6B6B]">{inTeam.length} người</span>
            </span>
            <div className="h-[clamp(140px,calc(90vh-345px),420px)] overflow-y-auto rounded-xl border border-[#ECEBEC]">
              {inTeam.length === 0 && <p className="px-4 py-3 text-sm text-[#6B6B6B]">Team chưa có thành viên.</p>}
              {inTeam.map((m) => (
                <div
                  key={m.user.id}
                  className="flex items-center gap-3 border-b border-[#F1F0F1] px-4 py-2.5 last:border-b-0">
                  <span className="min-w-0 flex-1">
                    <Person name={m.user.full_name} sub={`@${m.user.username}`} size="sm" />
                  </span>
                  <PositionBadges roles={m.direct_roles} />
                  <button
                    type="button"
                    aria-label={`Loại ${m.user.full_name} khỏi team`}
                    title="Loại khỏi team"
                    onClick={() => setIds(ids.filter((id) => id !== m.user.id))}
                    className="flex size-6 shrink-0 items-center justify-center rounded-full bg-[#D92D20] text-white hover:bg-[#B42318]">
                    <Minus className="size-3.5" />
                  </button>
                </div>
              ))}
            </div>
          </div>
          <MemberPicker options={others} onPick={(id) => setIds([...ids, id])} />
        </div>
        {error && <Notice tone="pink">{error}</Notice>}
      </div>
    </Modal>
  )
}

/** Ô tìm người để thêm vào team: gõ để lọc (tên, tài khoản, team), ↑ ↓ Enter để chọn, bấm là thêm ngay. Danh sách luôn hiện. */
function MemberPicker({ options, onPick }: { options: OrgMember[]; onPick: (userId: number) => void }) {
  const [term, setTerm] = useState('')
  const [active, setActive] = useState(0)
  const q = term.trim().toLowerCase()
  const shown = options.filter(
    (m) =>
      !q ||
      m.user.full_name.toLowerCase().includes(q) ||
      m.user.username.toLowerCase().includes(q) ||
      (m.team?.name.toLowerCase().includes(q) ?? false),
  )
  const free = (m: OrgMember) => !m.team
  const pick = (m: OrgMember | undefined) => {
    if (!m || !free(m)) return
    onPick(m.user.id)
    setTerm('')
    setActive(0)
  }

  return (
    <div className="flex min-w-0 flex-col">
      <span className="mb-1.5 block h-[21px] text-sm font-semibold">Thêm thành viên</span>
      <div className="relative">
        <SearchLg className="pointer-events-none absolute left-3.5 top-1/2 size-4 -translate-y-1/2 text-[#A3A3A3]" />
        <Input
          value={term}
          className="pl-10"
          placeholder="Tìm theo tên, tài khoản hoặc team…"
          onChange={(e) => {
            setTerm(e.target.value)
            setActive(0)
          }}
          onKeyDown={(e) => {
            // ↑ ↓ bỏ qua người không thêm được (đang ở team khác).
            const step = (dir: 1 | -1) =>
              setActive((i) => {
                for (let j = i + dir; j >= 0 && j < shown.length; j += dir) if (free(shown[j])) return j
                return i
              })
            if (e.key === 'ArrowDown') {
              e.preventDefault()
              step(1)
            }
            if (e.key === 'ArrowUp') {
              e.preventDefault()
              step(-1)
            }
            if (e.key === 'Enter') {
              e.preventDefault()
              pick(shown[active])
            }
          }}
        />
      </div>
      <div
        className="mt-2 h-[clamp(88px,calc(90vh-419px),346px)] overflow-y-auto rounded-xl border border-[#ECEBEC] bg-white"
        role="listbox">
        {shown.length === 0 && <p className="px-4 py-3 text-sm text-[#6B6B6B]">Không tìm thấy ai.</p>}
        {shown.map((m, i) => (
          <button
            key={m.user.id}
            type="button"
            role="option"
            aria-selected={i === active}
            aria-disabled={!free(m)}
            title={
              free(m)
                ? undefined
                : `${m.user.full_name} đang ở ${m.team?.name}. Gỡ khỏi ${m.team?.name} trước rồi mới thêm vào team này.`
            }
            onMouseDown={(e) => e.preventDefault()}
            onMouseEnter={() => free(m) && setActive(i)}
            onClick={() => pick(m)}
            className={cx(
              'flex w-full items-center gap-3 border-b border-[#F1F0F1] px-4 py-2.5 text-left last:border-b-0',
              free(m) ? i === active && 'bg-[#EAF2FD]' : 'cursor-not-allowed opacity-50',
            )}>
            <Avatar name={m.user.full_name} size="sm" noTitle />
            <span className="min-w-0 flex-1">
              <span className="block truncate text-sm font-semibold">{m.user.full_name}</span>
              <span className="block truncate text-xs text-[#6B6B6B]">@{m.user.username}</span>
            </span>
            <PositionBadges roles={m.direct_roles} />
            {m.team ? <Badge tone="gray">Đang ở {m.team.name}</Badge> : <Badge tone="green">Chưa có team</Badge>}
          </button>
        ))}
      </div>
      <p
        className="mt-1.5 truncate text-xs text-[#6B6B6B]"
        title="Người đang ở team khác phải được gỡ khỏi team đó trước.">
        Chỉ thêm được người chưa có team.
      </p>
    </div>
  )
}
