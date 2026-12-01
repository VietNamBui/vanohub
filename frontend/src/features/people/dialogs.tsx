import { Eye, EyeOff, XClose } from '@untitledui/icons'
import { useEffect, useRef, useState } from 'react'
import { getErrorMessage } from '../../shared/api/errors'
import type { UserBrief } from '../../shared/api/types'
import { useRequest } from '../../shared/hooks/useRequest'
import type { Role } from '../../shared/types/roles'
import {
  Badge,
  Button,
  CancelButton,
  Checkbox,
  Field,
  Input,
  Modal,
  Notice,
  Segmented,
  Select,
} from '../../shared/ui/primitives'
import { createMember, getMemberCredential, resetMemberPassword } from '../projects/api'
import { useProject } from '../projects/projectContext'
import type { MemberCredential } from '../projects/types'
import { listTeams } from '../teams/api'
import { addExistingMember, removeOrgMember, searchUsers, updateOrgMember } from './api'
import type { OrgMember } from './types'
import { toast } from '../../shared/ui/toast'

const POSITIONS: { role: Role; label: string }[] = [
  { role: 'annotator', label: 'Anno' },
  { role: 'qc1', label: 'QC1' },
  { role: 'qc2', label: 'QC2' },
]

function useTeams() {
  const { projectId: orgId } = useProject()
  return useRequest(`teams:${orgId}`, () => listTeams(orgId)).data ?? []
}

// ------------------------------------------------------------------ Thêm nhân sự

/**
 * "Thêm nhân sự": chọn tài khoản VanoHub có sẵn (tìm theo tên / email), hoặc tạo tài khoản mới
 * (hệ thống sinh mật khẩu tạm — giữ quyết định 2026-11-25). Chọn team và một hoặc nhiều vị trí.
 */
export function AddMemberDialog({ onClose, onDone }: { onClose: () => void; onDone: () => void }) {
  const { projectId: orgId, project } = useProject()
  const teams = useTeams()
  const [term, setTerm] = useState('')
  const [results, setResults] = useState<(UserBrief & { email: string; is_member?: boolean })[]>([])
  const [picked, setPicked] = useState<(UserBrief & { email: string })[]>([])
  const [creating, setCreating] = useState(false)
  const [fullName, setFullName] = useState('')
  const [email, setEmail] = useState('')
  const [team, setTeam] = useState('')
  const [roles, setRoles] = useState<Role[]>([])
  const [pending, setPending] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [created, setCreated] = useState<{ username: string; password: string } | null>(null)

  useEffect(() => {
    if (creating) return
    const timer = setTimeout(() => {
      searchUsers(orgId, term.trim()).then(setResults, () => setResults([]))
    }, 250)
    return () => clearTimeout(timer)
  }, [term, orgId, creating])

  const errorRef = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (error) errorRef.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' })
  }, [error])

  const isPicked = (id: number) => picked.some((u) => u.id === id)
  function togglePick(u: UserBrief & { email: string }) {
    setPicked((list) => (list.some((x) => x.id === u.id) ? list.filter((x) => x.id !== u.id) : [...list, u]))
  }

  async function submit() {
    if (roles.length === 0) {
      toast.error('Chưa chọn vị trí', 'Tick ít nhất một vị trí (Anno / QC1 / QC2) cạnh ô Team.')
      return setError('Chọn ít nhất một vị trí.')
    }
    setPending(true)
    setError(null)
    try {
      if (creating) {
        if (!fullName.trim()) throw new Error('Nhập họ tên.')
        const result = await createMember(orgId, {
          full_name: fullName.trim(),
          email: email.trim() || undefined,
          roles,
          team: team ? Number(team) : null,
        })
        setCreated({ username: result.username, password: result.password })
      } else {
        if (picked.length === 0) throw new Error('Chọn ít nhất một tài khoản.')
        // Thêm lần lượt từng người; ai lỗi thì giữ lại trong danh sách chọn để thử lại.
        const failed: (UserBrief & { email: string })[] = []
        const messages: string[] = []
        const cvatWarnings: string[] = []
        for (const u of picked) {
          try {
            const row = await addExistingMember(orgId, { user: u.id, roles, team: team ? Number(team) : null })
            cvatWarnings.push(...(row.cvat_membership?.warnings ?? []))
          } catch (e) {
            failed.push(u)
            messages.push(`${u.full_name}: ${getErrorMessage(e)}`)
          }
        }
        const added = picked.length - failed.length
        // Đã thêm trên VanoHub nhưng chưa vào được CVAT organization → báo để PM xử lý (họ sẽ không thấy job trên CVAT).
        if (cvatWarnings.length) toast.error('Chưa thêm được vào organization trên CVAT', cvatWarnings.join(' · '))
        if (failed.length === 0) {
          toast.success(`Đã thêm ${added} nhân sự vào organization`, picked.map((u) => u.full_name).join(', '))
          onDone()
        } else {
          if (added > 0) toast.success(`Đã thêm ${added} nhân sự vào organization`)
          setPicked(failed)
          setError(`Chưa thêm được ${failed.length} người — ${messages.join('; ')}`)
        }
      }
    } catch (e) {
      setError(e instanceof Error && !('isAxiosError' in e) ? e.message : getErrorMessage(e))
    } finally {
      setPending(false)
    }
  }

  if (created) {
    return (
      <Modal
        title="Đã tạo tài khoản"
        subtitle={project.name}
        onClose={onDone}
        footer={
          <Button variant="primary" onClick={onDone}>
            Xong
          </Button>
        }>
        <p className="mb-3 text-sm text-[#3D3D3D]">
          Gửi thông tin đăng nhập cho người dùng. Họ nên đổi mật khẩu sau lần đăng nhập đầu.
        </p>
        <div className="rounded-2xl bg-[#F4F3F4] p-4 text-[15px]">
          <p>
            Tài khoản: <b>{created.username}</b>
          </p>
          <p className="mt-1">
            Mật khẩu tạm: <b className="font-mono">{created.password}</b>
          </p>
        </div>
      </Modal>
    )
  }

  return (
    // Danh sách tài khoản co giãn theo chiều cao màn hình và tự cuộn bên trong, nên thân hộp thoại không cần thanh cuộn
    // (chỉ cuộn dự phòng khi màn hình quá thấp, không đủ chỗ cho danh sách tối thiểu 120px).
    <Modal
      title="Thêm nhân sự"
      subtitle={project.name}
      onClose={onClose}
      bodyClassName="flex flex-col overflow-y-auto"
      footer={
        <>
          <CancelButton />
          <Button variant="primary" onClick={submit} disabled={pending}>
            Thêm
          </Button>
        </>
      }>
      <div className="flex min-h-0 flex-auto flex-col gap-4 [&>*]:shrink-0">
        <Segmented<'existing' | 'new'>
          value={creating ? 'new' : 'existing'}
          onChange={(v) => {
            setCreating(v === 'new')
            setError(null)
          }}
          options={[
            { value: 'existing', label: 'Tài khoản có sẵn' },
            { value: 'new', label: 'Tạo tài khoản mới' },
          ]}
        />
        {creating ? (
          <div className="space-y-4">
            <Field label="Họ và tên">
              <Input
                value={fullName}
                onChange={(e) => setFullName(e.target.value)}
                placeholder="VD: Nguyễn Minh Anh"
                autoFocus
              />
            </Field>
            <Field label="Email" hint="Không bắt buộc. Hệ thống tự sinh tên tài khoản và mật khẩu tạm.">
              <Input
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                placeholder="ban@example.com"
                type="email"
              />
            </Field>
          </div>
        ) : (
          <>
            <div>
              <span className="mb-1.5 block text-sm font-semibold text-[#141414]">
                {picked.length ? `Tài khoản · Đã chọn ${picked.length}` : 'Tài khoản · Có thể chọn nhiều'}
              </span>
              {picked.length > 0 && (
                <div className="mb-2 flex max-h-[68px] flex-wrap gap-1.5 overflow-y-auto">
                  {picked.map((u) => (
                    <span
                      key={u.id}
                      className="inline-flex items-center gap-1 rounded-full border border-[#B2CCFF] bg-[#EAF2FD] py-1 pl-3 pr-1.5 text-sm">
                      <b className="font-semibold">{u.full_name}</b>
                      <button
                        type="button"
                        aria-label={`Bỏ chọn ${u.full_name}`}
                        onClick={() => togglePick(u)}
                        className="grid size-5 place-items-center rounded-full text-[#6B6B6B] hover:bg-white hover:text-[#1F1F1F]">
                        <XClose className="size-3.5" />
                      </button>
                    </span>
                  ))}
                  <button
                    type="button"
                    onClick={() => setPicked([])}
                    className="px-1.5 text-sm font-semibold text-[#6B6B6B] hover:text-[#1F1F1F]">
                    Bỏ chọn tất cả
                  </button>
                </div>
              )}
              <Input
                value={term}
                onChange={(e) => setTerm(e.target.value)}
                placeholder="Tìm theo tên tài khoản hoặc email"
              />
            </div>
            {/* Phần duy nhất co giãn: chiếm chỗ còn lại của hộp thoại, tối thiểu 120px, cuộn bên trong. */}
            <div className="-mt-2 min-h-[120px] flex-auto shrink! overflow-y-auto rounded-xl border border-[#ECEBEC]">
              {results.map((u) =>
                u.is_member ? (
                  // Đã thuộc organization: tích sẵn, làm mờ, không chọn lại được.
                  <label
                    key={u.id}
                    title="Đã là thành viên organization"
                    className="flex w-full cursor-not-allowed items-center gap-3 border-b border-[#F1F0F1] px-3.5 py-2 text-left text-sm opacity-50 last:border-0">
                    <input type="checkbox" className="size-4 rounded accent-[#1570EF]" checked disabled readOnly />
                    <span className="flex min-w-0 flex-1 items-baseline gap-2">
                      <b>{u.full_name}</b>
                      <span className="text-[#6B6B6B]">
                        @{u.username}
                        {u.email && ` · ${u.email}`}
                      </span>
                    </span>
                    <span className="shrink-0 text-xs font-medium text-[#6B6B6B]">Đã trong org</span>
                  </label>
                ) : (
                  <label
                    key={u.id}
                    className={`flex w-full cursor-pointer items-center gap-3 border-b border-[#F1F0F1] px-3.5 py-2 text-left text-sm last:border-0 ${isPicked(u.id) ? 'bg-[#F5F9FF] hover:bg-[#EAF2FD]' : 'hover:bg-[#F7F7F7]'}`}>
                    <input
                      type="checkbox"
                      className="size-4 cursor-pointer rounded accent-[#1570EF]"
                      checked={isPicked(u.id)}
                      onChange={() => togglePick(u)}
                    />
                    <span className="flex items-baseline gap-2">
                      <b>{u.full_name}</b>
                      <span className="text-[#6B6B6B]">
                        @{u.username}
                        {u.email && ` · ${u.email}`}
                      </span>
                    </span>
                  </label>
                ),
              )}
              {results.length === 0 && (
                <p className="px-3.5 py-3 text-sm text-[#6B6B6B]">
                  Không tìm thấy tài khoản.{' '}
                  <button
                    type="button"
                    className="font-semibold text-[#1570EF]"
                    onClick={() => {
                      setCreating(true)
                      setFullName(term.trim())
                    }}>
                    Tạo tài khoản mới{term.trim() && ` "${term.trim()}"`}
                  </button>
                </p>
              )}
            </div>
          </>
        )}
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="Team">
            <Select value={team} onChange={(e) => setTeam(e.target.value)}>
              <option value="">Chọn Team</option>
              {teams.map((t) => (
                <option key={t.id} value={t.id}>
                  {t.name}
                </option>
              ))}
            </Select>
          </Field>
          <div>
            <span className="mb-1.5 block text-sm font-semibold">Vị trí · Có thể chọn nhiều</span>
            <div className="flex h-11 items-center gap-6">
              {POSITIONS.map((p) => (
                <Checkbox
                  key={p.role}
                  label={p.label}
                  checked={roles.includes(p.role)}
                  onChange={(on) => setRoles(on ? [...roles, p.role] : roles.filter((r) => r !== p.role))}
                />
              ))}
            </div>
          </div>
        </div>
        {error && (
          // Danh sách chọn dài đẩy lỗi xuống dưới khung cuộn → tự cuộn tới để người dùng thấy.
          <div ref={errorRef}>
            <Notice tone="pink">{error}</Notice>
          </div>
        )}
      </div>
    </Modal>
  )
}

// ------------------------------------------------------------------ Đổi vị trí

/**
 * "Sửa nhân sự" (nút bút chì ở bảng, hoặc "Đổi vị trí" ở ngăn chi tiết): thông tin dạng danh sách,
 * chỉ Vị trí và Team sửa được; còn lại khoá. onRemove → thêm nút "Xoá khỏi Organization" ở góc trái.
 */
export function ChangePositionDialog({
  member,
  onClose,
  onDone,
  onRemove,
}: {
  member: OrgMember
  onClose: () => void
  onDone: () => void
  onRemove?: () => void
}) {
  const { projectId: orgId } = useProject()
  const teams = useTeams()
  const isPm = member.direct_roles.includes('project_manager')
  const [roles, setRoles] = useState<Role[]>(member.direct_roles.filter((r) => r !== 'project_manager'))
  const [team, setTeam] = useState(member.team ? String(member.team.id) : '')
  const [pending, setPending] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function save() {
    if (!isPm && roles.length === 0) return setError('Chọn ít nhất một vị trí.')
    setPending(true)
    setError(null)
    try {
      await updateOrgMember(orgId, member.user.id, { roles, team: team ? Number(team) : null })
      toast.success('Đã lưu thay đổi', member.user.full_name)
      onDone()
    } catch (e) {
      setError(getErrorMessage(e))
    } finally {
      setPending(false)
    }
  }

  const status = member.status === 'overloaded' ? 'Quá tải' : member.status === 'offline' ? 'Offline' : 'Onboard'
  return (
    <Modal
      title="Sửa nhân sự"
      subtitle={`${member.user.full_name} · @${member.user.username}`}
      onClose={onClose}
      width="max-w-[560px]"
      footer={
        <>
          {onRemove && !isPm && (
            <Button variant="danger" className="mr-auto" onClick={onRemove}>
              Xoá khỏi Organization
            </Button>
          )}
          <CancelButton />
          <Button variant="primary" onClick={save} disabled={pending}>
            Lưu
          </Button>
        </>
      }>
      <dl>
        <EditLine label="Họ và tên">
          <Locked>{member.user.full_name}</Locked>
        </EditLine>
        <EditLine label="Tài khoản">
          <Locked>{member.user.username}</Locked>
        </EditLine>
        <EditLine label="Email">
          <Locked>{member.email || '—'}</Locked>
        </EditLine>
        <EditLine label="Trạng thái">
          <Locked>{status}</Locked>
        </EditLine>
        <EditLine label="Job đang giữ">
          <Locked>{member.held.total} job</Locked>
        </EditLine>
        <EditLine label="Vị trí">
          <span className="flex flex-wrap items-center gap-x-6 gap-y-2">
            {isPm && (
              <Badge tone="blue" className="px-3 py-1 text-sm">
                PM
              </Badge>
            )}
            {POSITIONS.map((p) => (
              <Checkbox
                key={p.role}
                label={p.label}
                checked={roles.includes(p.role)}
                onChange={(on) => setRoles(on ? [...roles, p.role] : roles.filter((r) => r !== p.role))}
              />
            ))}
          </span>
        </EditLine>
        <EditLine label="Team">
          <span className="w-full">
            <Select className="h-10" value={team} onChange={(e) => setTeam(e.target.value)}>
              <option value="">Chưa có team</option>
              {/* Mỗi người một team: đang có team thì chỉ giữ team đó hoặc gỡ ra ("Chưa có team"). */}
              {teams.map((t) => (
                <option key={t.id} value={t.id} disabled={Boolean(member.team) && t.id !== member.team?.id}>
                  {t.name}
                </option>
              ))}
            </Select>
            {member.team && (
              <span className="mt-1 block text-xs text-[#6B6B6B]">
                Muốn chuyển team: chọn "Chưa có team", Lưu, rồi mới thêm vào team mới.
              </span>
            )}
          </span>
        </EditLine>
      </dl>
      {error && (
        <div className="mt-3">
          <Notice tone="pink">{error}</Notice>
        </div>
      )}
    </Modal>
  )
}

function EditLine({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex items-center gap-4 border-b border-[#F1F0F1] py-3 last:border-b-0">
      <dt className="w-32 shrink-0 text-sm text-[#6B6B6B]">{label}</dt>
      <dd className="flex min-h-10 min-w-0 flex-1 items-center">{children}</dd>
    </div>
  )
}

/** Giá trị chỉ xem (khoá). */
function Locked({ children }: { children: React.ReactNode }) {
  return (
    <span className="flex h-10 w-full items-center rounded-xl bg-[#F4F3F4] px-3.5 text-sm text-[#525252]" aria-readonly>
      {children}
    </span>
  )
}

// ------------------------------------------------------------------ Xoá nhân sự

export function RemoveMemberDialog({
  members,
  onClose,
  onDone,
}: {
  members: OrgMember[]
  onClose: () => void
  onDone: () => void
}) {
  const { projectId: orgId, project } = useProject()
  const [pending, setPending] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function remove() {
    setPending(true)
    setError(null)
    try {
      for (const member of members) await removeOrgMember(orgId, member.user.id)
      toast.success(
        members.length > 1 ? `Đã xoá ${members.length} người khỏi organization` : 'Đã xoá khỏi organization',
      )
      onDone()
    } catch (e) {
      setError(getErrorMessage(e))
      setPending(false)
    }
  }

  return (
    <Modal
      title="Xoá nhân sự"
      subtitle={project.name}
      onClose={onClose}
      width="max-w-[520px]"
      footer={
        <>
          <CancelButton />
          <Button variant="danger" onClick={remove} disabled={pending}>
            Xoá
          </Button>
        </>
      }>
      <p className="text-[15px]">
        Xoá {members.length === 1 ? <b>{members[0].user.full_name}</b> : `${members.length} nhân sự đã chọn`} khỏi
        Organization?
      </p>
      <p className="mt-2 text-sm text-[#6B6B6B]">Job người này đang giữ sẽ về trạng thái "Chưa giao".</p>
      {error && (
        <div className="mt-3">
          <Notice tone="pink">{error}</Notice>
        </div>
      )}
    </Modal>
  )
}

// ------------------------------------------------------------------ Tài khoản & mật khẩu tạm

/** Xem tài khoản + mật khẩu tạm (ẩn mặc định, bấm con mắt để hiện — mỗi lần xem được ghi lịch sử). */
export function CredentialDialog({ member, onClose }: { member: OrgMember; onClose: () => void }) {
  const { projectId: orgId } = useProject()
  const [credential, setCredential] = useState<MemberCredential | null>(null)
  const [visible, setVisible] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [pending, setPending] = useState(false)

  async function reveal() {
    if (credential) return setVisible(!visible)
    try {
      setCredential(await getMemberCredential(orgId, member.user.id))
      setVisible(true)
    } catch (e) {
      setError(getErrorMessage(e))
    }
  }

  async function reset() {
    setPending(true)
    try {
      setCredential(await resetMemberPassword(orgId, member.user.id))
      setVisible(true)
    } catch (e) {
      setError(getErrorMessage(e))
    } finally {
      setPending(false)
    }
  }

  const isPm = member.direct_roles.includes('project_manager')
  return (
    <Modal
      title="Tài khoản"
      subtitle={member.user.full_name}
      onClose={onClose}
      width="max-w-[480px]"
      footer={
        <>
          {!isPm && (
            <Button onClick={reset} disabled={pending}>
              Cấp lại mật khẩu
            </Button>
          )}
          <Button variant="primary" onClick={onClose}>
            Đóng
          </Button>
        </>
      }>
      <div className="space-y-3 rounded-2xl bg-[#F4F3F4] p-4 text-[15px]">
        <p>
          Tài khoản: <b>{member.user.username}</b>
        </p>
        <p className="flex items-center gap-2">
          Mật khẩu:{' '}
          {credential?.status === 'changed' && !visible ? (
            <span className="text-[#6B6B6B]">Người dùng đã tự đổi</span>
          ) : (
            <b className="font-mono">{visible && credential?.password ? credential.password : '••••••••'}</b>
          )}
          {(member.has_initial_password || credential?.password) && (
            <button
              type="button"
              aria-label={visible ? 'Ẩn mật khẩu' : 'Hiện mật khẩu'}
              onClick={reveal}
              className="text-[#6B6B6B]">
              {visible ? <EyeOff className="size-4" /> : <Eye className="size-4" />}
            </button>
          )}
        </p>
        <p>
          CVAT:{' '}
          {member.cvat_linked ? (
            <Badge tone="green">Đã liên kết · {member.cvat_username}</Badge>
          ) : (
            <Badge tone="gray">Chưa liên kết</Badge>
          )}
        </p>
      </div>
      {!member.has_initial_password && !credential && (
        <p className="mt-3 text-sm text-[#6B6B6B]">
          Người dùng đã tự đổi mật khẩu — PM không xem được. Bấm "Cấp lại mật khẩu" nếu họ quên.
        </p>
      )}
      {error && (
        <div className="mt-3">
          <Notice tone="pink">{error}</Notice>
        </div>
      )}
    </Modal>
  )
}
