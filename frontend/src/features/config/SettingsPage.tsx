import { ArrowLeft, CheckCircle, Eye, EyeOff, Link01, LinkBroken01, LinkExternal01, Shield01 } from '@untitledui/icons'
import { useRef, useState, type ReactNode } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router'
import { getErrorMessage } from '../../shared/api/errors'
import { useAction } from '../../shared/hooks/useAction'
import { useRequest } from '../../shared/hooks/useRequest'
import { dayMonthTime, initials } from '../../shared/ui/format'
import {
  Badge, Button, CancelButton, Card, ErrorBox, Field, Input, Loading, Modal, Notice, PageHeader, Segmented, Toggle,
} from '../../shared/ui/primitives'
import { toast } from '../../shared/ui/toast'
import { cx } from '../../utils/cx'
import { changePassword, updateCurrentUser } from '../auth/api'
import type { CurrentUser } from '../auth/types'
import { useAuth } from '../auth/useAuth'
import { getCvatLink, linkCvat, summarizeOrganizationsSync, unlinkCvat, type CvatLinkState } from '../cvat/api'
import { useOptionalProject } from '../projects/projectContext'

type Tab = 'profile' | 'cvat'

const ROLE_SHORT: Record<string, string> = {
  project_manager: 'PM',
  qc2: 'QC2',
  qc1: 'QC1',
  annotator: 'Anno',
}

function fullNameOf(user: CurrentUser | null) {
  return user?.full_name || [user?.first_name, user?.last_name].filter(Boolean).join(' ') || user?.username || ''
}

/** Cài đặt cá nhân: Hồ sơ (ảnh đại diện, thông tin, thông báo, mật khẩu) · Liên kết CVAT. Dùng cả trong org và ở root. */
export default function SettingsPage({ defaultTab = 'profile' }: { defaultTab?: Tab }) {
  const projectCtx = useOptionalProject()
  const [params, setParams] = useSearchParams()
  const rawTab = params.get('tab')
  const tab: Tab = rawTab === 'cvat' ? 'cvat' : rawTab === 'profile' ? 'profile' : defaultTab
  const tabs = (
    <Segmented<Tab>
      value={tab}
      onChange={(t) => setParams({ tab: t }, { replace: true })}
      options={[
        { value: 'profile', label: 'Hồ sơ' },
        { value: 'cvat', label: 'Liên kết CVAT' },
      ]}
    />
  )

  const content = (
    <>
      <PageHeader
        title="Cài đặt"
        actions={
          !projectCtx ? (
            <Link
              to="/projects"
              className="inline-flex h-10 items-center gap-1.5 rounded-full border border-[#E3E2E3] bg-white px-4 text-sm font-medium text-[#141414]! hover:bg-[#F7F7F7]"
            >
              <ArrowLeft className="size-4" />
              Organization của tôi
            </Link>
          ) : undefined
        }
      />
      {tab === 'profile' ? (
        <ProfileTab tabs={tabs} onGoCvat={() => setParams({ tab: 'cvat' }, { replace: true })} />
      ) : (
        <>
          <div className="mb-4">{tabs}</div>
          <CvatTab showOrgLink={!projectCtx} />
        </>
      )}
    </>
  )

  if (!projectCtx) {
    return <div className="mx-auto flex w-full max-w-290 flex-col px-6 py-7">{content}</div>
  }
  return content
}

function ProfileTab({ tabs, onGoCvat }: { tabs: ReactNode; onGoCvat: () => void }) {
  const { user, setUser, refreshUser } = useAuth()
  const userSyncKey = [
    user?.id ?? 0,
    user?.email ?? '',
    user?.avatar_url ?? '',
    fullNameOf(user),
    String(user?.notify_rework ?? true),
    String(user?.notify_deadline ?? true),
    String(user?.notify_request_updates ?? true),
    String(user?.notify_qc_pass ?? true),
  ].join(':')

  return (
    <ProfileForm
      key={userSyncKey}
      user={user}
      tabs={tabs}
      onGoCvat={onGoCvat}
      onSaved={async (updated) => {
        setUser(updated)
        try {
          await refreshUser()
        } catch {
          // ignore transient refresh failure; local user state already updated
        }
      }}
    />
  )
}

function ProfileForm({
  user,
  tabs,
  onGoCvat,
  onSaved,
}: {
  user: CurrentUser | null
  tabs: ReactNode
  onGoCvat: () => void
  onSaved: (updated: CurrentUser) => Promise<void>
}) {
  const projectCtx = useOptionalProject()
  const project = projectCtx?.project ?? null
  const fileInputRef = useRef<HTMLInputElement>(null)
  const initialName = fullNameOf(user)
  const [name, setName] = useState(initialName)
  const [email, setEmail] = useState(user?.email ?? '')
  const [avatarUrl, setAvatarUrl] = useState(user?.avatar_url ?? '')
  const [avatarError, setAvatarError] = useState<string | null>(null)
  const [notifyRework, setNotifyRework] = useState(user?.notify_rework ?? true)
  const [notifyDeadline, setNotifyDeadline] = useState(user?.notify_deadline ?? true)
  const [notifyRequests, setNotifyRequests] = useState(user?.notify_request_updates ?? true)
  const [notifyQcPass, setNotifyQcPass] = useState(user?.notify_qc_pass ?? true)
  const [pw, setPw] = useState({ current: '', next: '', confirm: '' })
  const [pwError, setPwError] = useState<string | null>(null)
  const { run, pending } = useAction()
  const isManager = project?.my_roles.includes('project_manager' as never) ?? false
  const short = isManager ? 'PM' : initials(name || user?.username)
  const userProjects = user?.projects ?? []

  function handleAvatarFile(e: React.ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0]
    e.target.value = ''
    if (!file) return
    const allowedTypes = new Set(['image/png', 'image/jpeg', 'image/webp', 'image/gif'])
    if (!allowedTypes.has(file.type)) {
      setAvatarError('Chỉ chấp nhận ảnh PNG, JPG, WebP hoặc GIF.')
      return
    }
    if (file.size > 350 * 1024) {
      setAvatarError('Ảnh đại diện tối đa 350 KB (để khớp giới hạn lưu trữ an toàn).')
      return
    }
    setAvatarError(null)
    const reader = new FileReader()
    reader.onload = () => {
      if (typeof reader.result === 'string') setAvatarUrl(reader.result)
    }
    reader.readAsDataURL(file)
  }

  async function save() {
    const hasPasswordInput = Boolean(pw.current || pw.next || pw.confirm)
    if (hasPasswordInput) {
      if (!pw.current.trim()) return setPwError('Vui lòng nhập mật khẩu hiện tại.')
      if (pw.next.length < 8) return setPwError('Mật khẩu mới cần ít nhất 8 ký tự.')
      if (pw.next !== pw.confirm) return setPwError('Xác nhận mật khẩu mới không khớp.')
    }
    setPwError(null)
    const updated = await run(
      () =>
        updateCurrentUser({
          full_name: name.trim(),
          email: email.trim(),
          avatar_url: avatarUrl,
          notify_rework: notifyRework,
          notify_deadline: notifyDeadline,
          notify_request_updates: notifyRequests,
          notify_qc_pass: notifyQcPass,
        }),
      hasPasswordInput ? undefined : 'Đã lưu hồ sơ',
    )
    if (!updated) return
    await onSaved(updated)
    if (hasPasswordInput) {
      try {
        await changePassword(pw.current, pw.next)
        setPw({ current: '', next: '', confirm: '' })
        setPwError(null)
        toast.success('Đã lưu hồ sơ và đổi mật khẩu')
      } catch (e) {
        setPwError(getErrorMessage(e))
      }
    }
  }

  return (
    <>
      <div className="mb-4 flex items-center justify-between gap-3">
        {tabs}
        <Button variant="primary" onClick={save} disabled={pending}>
          Lưu thay đổi
        </Button>
      </div>
      <div className="grid gap-3 xl:grid-cols-2">
        <Card title="Hồ sơ">
          <div className="flex flex-wrap items-center gap-3 border-b border-[#ECEBEC] pb-4">
            <span className="flex size-14 shrink-0 items-center justify-center overflow-hidden rounded-full bg-[#EAF2FD] text-xl font-bold text-[#1570EF]">
              {avatarUrl ? <img src={avatarUrl} alt={name || user?.username} className="size-full object-cover" /> : short}
            </span>
            <span className="min-w-0 flex-1">
              <b className="block truncate text-lg">{name || user?.username}</b>
              <span className="text-sm text-[#6B6B6B]">@{user?.username}</span>
            </span>
            <div className="flex flex-wrap items-center gap-2">
              <input
                ref={fileInputRef}
                type="file"
                accept="image/*"
                className="hidden"
                onChange={handleAvatarFile}
              />
              <Button type="button" onClick={() => fileInputRef.current?.click()}>
                Tải ảnh lên
              </Button>
              {avatarUrl && (
                <Button
                  type="button"
                  onClick={() => {
                    setAvatarUrl('')
                    setAvatarError(null)
                  }}
                >
                  Xoá ảnh
                </Button>
              )}
            </div>
            {avatarError && <p className="w-full text-xs text-[#C11574]">{avatarError}</p>}
          </div>
          <div className="mt-4 space-y-4">
            <Field label={<span className="font-normal">Họ và tên</span>}>
              <Input value={name} onChange={(e) => setName(e.target.value)} className="bg-[#F4F3F4]" />
            </Field>
            <Field label={<span className="font-normal">Email</span>}>
              <Input type="email" value={email} onChange={(e) => setEmail(e.target.value)} className="bg-[#F4F3F4]" />
            </Field>
            <div className="grid grid-cols-1 gap-4 pt-2 text-sm sm:grid-cols-2">
              {project ? (
                <>
                  <div>
                    <p className="mb-1 text-[#6B6B6B]">Vị trí</p>
                    <span className="flex flex-wrap gap-1">
                      {project.my_roles.map((r) => (
                        <Badge key={r} tone="blue">
                          {ROLE_SHORT[r] ?? r}
                        </Badge>
                      ))}
                    </span>
                  </div>
                  <div>
                    <p className="mb-1 text-[#6B6B6B]">Organization</p>
                    <p>{project.name}</p>
                  </div>
                </>
              ) : (
                <div className="sm:col-span-2">
                  <p className="mb-1 text-[#6B6B6B]">Organization & vai trò</p>
                  {userProjects.length > 0 ? (
                    <ul className="space-y-1.5">
                      {userProjects.map((proj) => (
                        <li key={proj.id} className="flex flex-wrap items-center gap-2">
                          <Link to={`/projects/${proj.id}`} className="font-medium text-[#1570EF]! hover:underline">
                            {proj.name}
                          </Link>
                          {proj.roles.map((r) => (
                            <Badge key={r} tone="blue">
                              {ROLE_SHORT[r] ?? r}
                            </Badge>
                          ))}
                        </li>
                      ))}
                    </ul>
                  ) : (
                    <p className="text-[#6B6B6B]">Chưa thuộc organization nào.</p>
                  )}
                </div>
              )}
              <div>
                <p className="mb-1 text-[#6B6B6B]">Liên kết CVAT</p>
                <div className="flex flex-wrap items-center gap-2">
                  <Badge tone={user?.cvat_linked ? 'green' : 'orange'}>
                    {user?.cvat_linked ? `CVAT: ${user.cvat_username}` : 'Chưa liên kết'}
                  </Badge>
                  <button
                    type="button"
                    onClick={onGoCvat}
                    className="cursor-pointer text-xs font-medium text-[#1570EF] hover:underline"
                  >
                    Quản lý
                  </button>
                </div>
              </div>
              <div>
                <p className="mb-1 text-[#6B6B6B]">Múi giờ</p>
                <Badge tone="gray">(UTC+07:00) Việt Nam · Asia/Ho_Chi_Minh</Badge>
              </div>
            </div>
          </div>
        </Card>
        <div className="space-y-3">
          <Card title="Thông báo">
            <NotificationRow
              title="Job bị trả sửa (Rework)"
              sub="Nhận thông báo ngay khi QC1 hoặc QC2 trả lại lỗi cần sửa."
              checked={notifyRework}
              onChange={setNotifyRework}
            />
            <NotificationRow
              title="Cảnh báo sắp / quá hạn"
              sub="Nhắc nhở tự động khi job đang giữ còn dưới 24 giờ tới hạn."
              checked={notifyDeadline}
              onChange={setNotifyDeadline}
            />
            <NotificationRow
              title="Cập nhật phản hồi lỗi & báo dữ liệu"
              sub="Thông báo khi Project Manager tiếp nhận và kết luận yêu cầu của bạn."
              checked={notifyRequests}
              onChange={setNotifyRequests}
            />
            <NotificationRow
              title="Job đạt kiểm tra QC1"
              sub="Thông báo khi job vượt qua QC1 và được ghi nhận FPY."
              checked={notifyQcPass}
              onChange={setNotifyQcPass}
            />
          </Card>
          <Card title="Bảo mật">
            <div className="space-y-3">
              {(
                [
                  ['current', 'Mật khẩu hiện tại', 'Nhập mật khẩu hiện tại'],
                  ['next', 'Mật khẩu mới', 'Tối thiểu 8 ký tự'],
                  ['confirm', 'Xác nhận mật khẩu mới', 'Nhập lại mật khẩu mới'],
                ] as const
              ).map(([k, l, ph]) => (
                <Field key={k} label={<span className="font-normal">{l}</span>}>
                  <Input
                    type="password"
                    value={pw[k]}
                    placeholder={ph}
                    onChange={(e) => {
                      setPw({ ...pw, [k]: e.target.value })
                      if (pwError) setPwError(null)
                    }}
                    className="bg-[#F4F3F4]"
                  />
                </Field>
              ))}
              {pwError && <Notice tone="pink">{pwError}</Notice>}
            </div>
          </Card>
        </div>
      </div>
    </>
  )
}

function NotificationRow({
  title,
  sub,
  checked,
  onChange,
}: {
  title: string
  sub: string
  checked: boolean
  onChange: (v: boolean) => void
}) {
  return (
    <div className="flex items-center justify-between gap-4 border-b border-[#ECEBEC] py-3 first:pt-0 last:border-0 last:pb-0">
      <span>
        <b className="block font-medium">{title}</b>
        <span className="text-sm text-[#6B6B6B]">{sub}</span>
      </span>
      <Toggle label={title} checked={checked} onChange={onChange} />
    </div>
  )
}

const BENEFITS = [
  'Job được giao cho bạn trên VanoHub tự xuất hiện ở tab Jobs trong CVAT.',
  'Khi job chuyển bước (QC1, rework…), người giữ job bên CVAT được đổi theo.',
  'Thống kê năng suất, lỗi và rework được tính đúng người.',
]

function CvatTab({ showOrgLink }: { showOrgLink: boolean }) {
  const { user, refreshUser } = useAuth()
  const navigate = useNavigate()
  const [version, setVersion] = useState(0)
  const [override, setOverride] = useState<CvatLinkState | null>(null)
  const { data, error, isLoading, retry } = useRequest(`cvat-link:${version}`, getCvatLink)
  const state = override ?? data
  const [token, setToken] = useState('')
  const [show, setShow] = useState(false)
  const [confirmUnlink, setConfirmUnlink] = useState(false)
  const { run, pending } = useAction()
  const short = (user?.first_name || user?.username || '?').slice(0, 2).toUpperCase()

  const after = async (next: CvatLinkState | undefined) => {
    if (!next) return
    setOverride(next)
    setToken('')
    setConfirmUnlink(false)
    setVersion((v) => v + 1)
    try {
      await refreshUser()
    } catch {
      // ignore transient refresh failure; local link state already updated
    }
  }

  if (isLoading && !state) return <Loading />
  if ((error != null || !state) && !state) return <ErrorBox message={getErrorMessage(error)} onRetry={retry} />
  if (!state) return null

  const orgSync = state.linked ? summarizeOrganizationsSync(state.organizations) : null

  return (
    <div className="space-y-3">
      <Card>
        <div className="flex flex-wrap items-center gap-4">
          <span className="flex size-12 items-center justify-center rounded-full bg-[#F0EBFD] font-bold text-[#3E1C96]">
            {short}
          </span>
          {state.linked ? <Link01 className="size-5 text-[#17B26A]" /> : <LinkBroken01 className="size-5 text-[#6B6B6B]" />}
          <span className="flex size-12 items-center justify-center rounded-xl bg-black text-xs font-bold text-white">CVAT</span>
          <div className="min-w-0 flex-1">
            <p className="flex items-center gap-2 font-semibold">
              Tài khoản CVAT{' '}
              {state.linked ? <Badge tone="green" dot>Đã liên kết</Badge> : <Badge tone="gray">Chưa liên kết</Badge>}
            </p>
            <p className="text-sm text-[#6B6B6B]">
              Tài khoản VanoHub @{user?.username}{' '}
              {state.linked
                ? `đã liên kết với tài khoản CVAT ${state.cvat_username}.`
                : 'chưa được liên kết với tài khoản CVAT nào.'}
            </p>
          </div>
          {state.linked && (
            <Button variant="danger" disabled={pending} onClick={() => setConfirmUnlink(true)}>
              Huỷ liên kết
            </Button>
          )}
        </div>
        {state.linked && (
          <div className="mt-4 grid gap-4 border-t border-[#ECEBEC] pt-4 text-sm sm:grid-cols-3">
            <div>
              <p className="text-xs text-[#6B6B6B]">Tài khoản CVAT</p>
              <b>{state.cvat_username}</b>
            </div>
            <div>
              <p className="text-xs text-[#6B6B6B]">Máy chủ CVAT</p>
              <p>{state.cvat_url}</p>
            </div>
            <div>
              <p className="text-xs text-[#6B6B6B]">Liên kết lúc</p>
              <p>{dayMonthTime(state.linked_at)}</p>
            </div>
          </div>
        )}
        <SyncNotices state={state} orgSync={orgSync} showOrgLink={showOrgLink} onGoProjects={() => navigate('/projects')} />
      </Card>
      {!state.linked && (
        <Card
          title={
            <div>
              <h2 className="text-lg font-semibold">Liên kết tài khoản</h2>
              <p className="text-sm text-[#6B6B6B]">
                Liên kết bằng API Token của CVAT — không cần nhập mật khẩu CVAT.
              </p>
            </div>
          }
          extra={
            <a
              href={state.cvat_url}
              target="_blank"
              rel="noreferrer"
              className="inline-flex h-10 items-center gap-1.5 rounded-full border border-[#E3E2E3] px-4 text-sm font-medium text-[#141414]! hover:bg-[#F7F7F7]"
            >
              <LinkExternal01 className="size-4" />
              Mở CVAT
            </a>
          }
        >
          <ol className="space-y-4 border-t border-[#ECEBEC] pt-4">
            {[
              ['Đăng nhập CVAT', `Dùng đúng tài khoản bạn làm việc hằng ngày trên CVAT (${state.cvat_url}).`],
              ['Tạo API Token', 'Bấm tên tài khoản (góc trên bên phải) → Profile → Security → Create API Token. Đặt hạn ngắn và copy ngay.'],
              ['Dán token vào ô dưới', 'VanoHub kiểm tra token thuộc tài khoản CVAT nào rồi bỏ token đi.'],
            ].map(([title, sub], i) => (
              <li key={title} className="flex gap-3">
                <span className="flex size-6 shrink-0 items-center justify-center rounded-full bg-[#EAF2FD] text-xs font-semibold text-[#1570EF]">
                  {i + 1}
                </span>
                <span>
                  <b className="block text-sm">{title}</b>
                  <span className="text-sm text-[#6B6B6B]">{sub}</span>
                </span>
              </li>
            ))}
          </ol>
          <div className="mt-5 flex gap-2">
            <span className="relative flex-1">
              <Input
                type={show ? 'text' : 'password'}
                value={token}
                onChange={(e) => setToken(e.target.value)}
                placeholder="Dán API Token của CVAT"
                className="bg-[#F4F3F4] pr-10"
              />
              <button
                type="button"
                aria-label={show ? 'Ẩn token' : 'Hiện token'}
                onClick={() => setShow(!show)}
                className="absolute right-3 top-1/2 -translate-y-1/2 text-[#6B6B6B]"
              >
                {show ? <EyeOff className="size-4" /> : <Eye className="size-4" />}
              </button>
            </span>
            <Button
              variant="primary"
              icon={<Link01 className="size-4" />}
              disabled={pending || !token.trim()}
              onClick={async () => after(await run(() => linkCvat(token.trim()), 'Đã liên kết CVAT'))}
            >
              Liên kết
            </Button>
          </div>
        </Card>
      )}
      <Card title="Vì sao cần liên kết">
        <ul className="space-y-2">
          {BENEFITS.map((b) => (
            <li key={b} className="flex gap-2 text-sm">
              <CheckCircle className="size-4 shrink-0 text-[#17B26A]" />
              {b}
            </li>
          ))}
        </ul>
        <div className={cx('mt-4 flex gap-3 rounded-xl border border-[#ECEBEC] bg-[#F7F6F7] p-3 text-xs text-[#525252]')}>
          <Shield01 className="size-4 shrink-0" />
          VanoHub không lưu mật khẩu hay token CVAT của bạn — chỉ lưu tên tài khoản CVAT để biết giao job cho ai. Sau khi liên kết, bạn có thể xoá token trong CVAT và huỷ liên kết bất cứ lúc nào.
        </div>
      </Card>
      {confirmUnlink && (
        <Modal
          title="Huỷ liên kết CVAT?"
          onClose={() => !pending && setConfirmUnlink(false)}
          footer={
            <>
              <CancelButton>Giữ liên kết</CancelButton>
              <Button
                variant="danger"
                disabled={pending}
                onClick={async () => after(await run(unlinkCvat, 'Đã huỷ liên kết CVAT'))}
              >
                Huỷ liên kết
              </Button>
            </>
          }
        >
          <p className="text-sm text-[#525252]">
            Bạn vẫn làm việc trên VanoHub bình thường, nhưng job được giao sẽ không tự gắn cho bạn trên CVAT cho tới khi liên kết lại.
          </p>
        </Modal>
      )}
    </div>
  )
}

function SyncNotices({
  state,
  orgSync,
  showOrgLink,
  onGoProjects,
}: {
  state: CvatLinkState
  orgSync: { kind: 'synced' | 'error'; message: string } | null
  showOrgLink: boolean
  onGoProjects: () => void
}) {
  return (
    <>
      {state.sync?.error && (
        <div className="mt-4">
          <Notice tone="orange">
            Đã liên kết, nhưng chưa đồng bộ được job sang CVAT: {state.sync.error}
          </Notice>
        </div>
      )}
      {!state.sync?.error && state.linked && (state.sync || state.jobs_held > 0) && (
        <div className="mt-4">
          <Notice tone="blue">
            {state.sync?.pushed
              ? `Đã giao ${state.sync.pushed} job cho bạn trên CVAT. Mở tab Jobs trong CVAT để làm.`
              : state.jobs_held
                ? `Bạn đang giữ ${state.jobs_held} job — mở tab Jobs trong CVAT để làm.`
                : 'Hiện bạn chưa giữ job nào.'}
          </Notice>
        </div>
      )}
      {orgSync?.kind === 'error' && (
        <div className="mt-3">
          <Notice tone="orange">
            Chưa đồng bộ được danh sách Organization từ CVAT: {orgSync.message}
          </Notice>
        </div>
      )}
      {orgSync?.kind === 'synced' && (
        <div className="mt-3">
          <Notice tone="blue">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <span>{orgSync.message}</span>
              {showOrgLink && (
                <Button variant="primary" onClick={onGoProjects}>
                  Đi tới danh sách Organization
                </Button>
              )}
            </div>
          </Notice>
        </div>
      )}
    </>
  )
}
