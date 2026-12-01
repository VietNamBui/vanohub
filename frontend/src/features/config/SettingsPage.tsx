import { CheckCircle, Eye, EyeOff, Link01, LinkBroken01, LinkExternal01, Shield01 } from '@untitledui/icons'
import { useState } from 'react'
import { useSearchParams } from 'react-router'
import { getErrorMessage } from '../../shared/api/errors'
import { useAction } from '../../shared/hooks/useAction'
import { useRequest } from '../../shared/hooks/useRequest'
import { dayMonthTime, initials } from '../../shared/ui/format'
import {
  Badge,
  Button,
  Card,
  ErrorBox,
  Field,
  Input,
  Loading,
  Notice,
  PageHeader,
  Segmented,
  Toggle,
} from '../../shared/ui/primitives'
import { cx } from '../../utils/cx'
import { changePassword } from '../auth/api'
import { useAuth } from '../auth/useAuth'
import { getCvatLink, linkCvat, unlinkCvat, type CvatLinkState } from '../cvat/api'
import { useProject } from '../projects/projectContext'
import { toast } from '../../shared/ui/toast'
import { updateProfile } from './api'

type Tab = 'profile' | 'cvat'
const ROLE_SHORT: Record<string, string> = { project_manager: 'PM', qc2: 'QC2', qc1: 'QC1', annotator: 'Anno' }

/** Cài đặt cá nhân: Hồ sơ (thông tin, thông báo, mật khẩu) · Liên kết CVAT. */
export default function SettingsPage() {
  const [params, setParams] = useSearchParams()
  const tab: Tab = params.get('tab') === 'cvat' ? 'cvat' : 'profile'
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
  return (
    <>
      <PageHeader title="Cài đặt" />
      {tab === 'profile' ? (
        <ProfileTab tabs={tabs} />
      ) : (
        <>
          <div className="mb-4">{tabs}</div>
          <CvatTab />
        </>
      )}
    </>
  )
}

function ProfileTab({ tabs }: { tabs: React.ReactNode }) {
  const { user, refreshUser } = useAuth()
  const { project } = useProject()
  const [name, setName] = useState([user?.first_name, user?.last_name].filter(Boolean).join(' '))
  const [email, setEmail] = useState(user?.email ?? '')
  const prefs = user?.notify_prefs ?? {}
  const [progress, setProgress] = useState(prefs.progress ?? true)
  const [digest, setDigest] = useState(prefs.email_digest ?? false)
  const [pw, setPw] = useState({ current: '', next: '', confirm: '' })
  const [pwError, setPwError] = useState<string | null>(null)
  const { run, pending } = useAction()
  const isManager = project.my_roles.includes('project_manager' as never)
  const short = isManager ? 'PM' : initials(name || user?.username)

  async function save() {
    const ok = await run(
      () =>
        updateProfile({
          first_name: name.trim(),
          last_name: '',
          email: email.trim(),
          notify_prefs: { progress, email_digest: digest },
        }),
      pw.current || pw.next ? undefined : 'Đã lưu hồ sơ',
    )
    if (!ok) return
    if (pw.current || pw.next || pw.confirm) {
      if (pw.next !== pw.confirm) return setPwError('Mật khẩu nhập lại không khớp.')
      try {
        await changePassword(pw.current, pw.next)
        setPw({ current: '', next: '', confirm: '' })
        setPwError(null)
        toast.success('Đã lưu hồ sơ và đổi mật khẩu')
      } catch (e) {
        setPwError(getErrorMessage(e))
      }
    }
    await refreshUser()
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
          <div className="flex items-center gap-3 border-b border-[#ECEBEC] pb-4">
            <span className="flex size-14 items-center justify-center rounded-full bg-[#EAF2FD] text-xl font-bold text-[#1570EF]">
              {short}
            </span>
            <span>
              <b className="block text-lg">{name || user?.username}</b>
              <span className="text-sm text-[#6B6B6B]">@{user?.username}</span>
            </span>
          </div>
          <div className="mt-4 space-y-4">
            <Field label={<span className="font-normal">Họ và tên</span>}>
              <Input value={name} onChange={(e) => setName(e.target.value)} className="bg-[#F4F3F4]" />
            </Field>
            <Field label={<span className="font-normal">Email</span>}>
              <Input type="email" value={email} onChange={(e) => setEmail(e.target.value)} className="bg-[#F4F3F4]" />
            </Field>
            <div className="grid grid-cols-2 gap-4 pt-2 text-sm">
              <div>
                <p className="mb-1 text-[#6B6B6B]">Vị trí</p>
                <span className="flex gap-1">
                  {project.my_roles.map((r) => (
                    <Badge key={r} tone="blue">
                      {ROLE_SHORT[r]}
                    </Badge>
                  ))}
                </span>
              </div>
              <div>
                <p className="mb-1 text-[#6B6B6B]">Organization</p>
                <p>{project.name}</p>
              </div>
            </div>
          </div>
        </Card>
        <div className="space-y-3">
          <Card title="Thông báo">
            {isManager ? (
              <Row
                title="Tiến độ công việc"
                sub="Nhận tin khi Task trễ hạn hoặc audit hoàn tất."
                checked={progress}
                onChange={setProgress}
              />
            ) : (
              <Row
                title="Giao job và trả về"
                sub="Nhận tin khi có Job mới hoặc cần sửa."
                checked={progress}
                onChange={setProgress}
              />
            )}
            <Row
              title="Tóm tắt qua email"
              sub="Nhận bản tổng hợp hoạt động mỗi ngày."
              checked={digest}
              onChange={setDigest}
            />
          </Card>
          <Card title="Bảo mật">
            <div className="space-y-3">
              {(
                [
                  ['current', 'Mật khẩu hiện tại', 'Nhập mật khẩu hiện tại'],
                  ['next', 'Mật khẩu mới', 'Nhập mật khẩu mới'],
                  ['confirm', 'Xác nhận mật khẩu mới', 'Nhập lại mật khẩu mới'],
                ] as const
              ).map(([k, l, ph]) => (
                <Field key={k} label={<span className="font-normal">{l}</span>}>
                  <Input
                    type="password"
                    value={pw[k]}
                    placeholder={ph}
                    onChange={(e) => setPw({ ...pw, [k]: e.target.value })}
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

function Row({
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
    <div className="flex items-center justify-between gap-4 border-b border-[#ECEBEC] py-3 last:border-0">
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

function CvatTab() {
  const { user } = useAuth()
  const [version, setVersion] = useState(0)
  const { data, error, isLoading, retry } = useRequest(`cvat-link:${version}`, getCvatLink)
  const [token, setToken] = useState('')
  const [show, setShow] = useState(false)
  const [message, setMessage] = useState<string | null>(null)
  const { run, pending } = useAction()
  const initials = (user?.first_name || user?.username || '?').slice(0, 2).toUpperCase()

  const after = (state: CvatLinkState | undefined) => {
    if (!state) return
    setToken('')
    setMessage(state.sync?.error ?? null)
    setVersion((v) => v + 1)
  }

  if (isLoading && !data) return <Loading />
  if (error != null || !data) return <ErrorBox message={getErrorMessage(error)} onRetry={retry} />
  return (
    <div className="space-y-3">
      <Card>
        <div className="flex flex-wrap items-center gap-4">
          <span className="flex size-12 items-center justify-center rounded-full bg-[#F0EBFD] font-bold text-[#3E1C96]">
            {initials}
          </span>
          {data.linked ? (
            <Link01 className="size-5 text-[#17B26A]" />
          ) : (
            <LinkBroken01 className="size-5 text-[#6B6B6B]" />
          )}
          <span className="flex size-12 items-center justify-center rounded-xl bg-black text-xs font-bold text-white">
            CVAT
          </span>
          <div className="min-w-0 flex-1">
            <p className="flex items-center gap-2 font-semibold">
              Tài khoản CVAT{' '}
              {data.linked ? (
                <Badge tone="green" dot>
                  Đã liên kết
                </Badge>
              ) : (
                <Badge tone="gray">Chưa liên kết</Badge>
              )}
            </p>
            <p className="text-sm text-[#6B6B6B]">
              Tài khoản VanoHub @{user?.username}{' '}
              {data.linked
                ? `đã liên kết với tài khoản CVAT ${data.cvat_username}.`
                : 'chưa được liên kết với tài khoản CVAT nào.'}
            </p>
          </div>
          {data.linked && (
            <Button
              variant="danger"
              disabled={pending}
              onClick={async () => {
                if (
                  window.confirm('Huỷ liên kết? Job bạn đang giữ sẽ không còn hiện trên CVAT cho tới khi liên kết lại.')
                )
                  after(await run(unlinkCvat, 'Đã huỷ liên kết'))
              }}>
              Huỷ liên kết
            </Button>
          )}
        </div>
        {data.linked && (
          <div className="mt-4 grid gap-4 border-t border-[#ECEBEC] pt-4 text-sm sm:grid-cols-3">
            <div>
              <p className="text-xs text-[#6B6B6B]">Tài khoản CVAT</p>
              <b>{data.cvat_username}</b>
            </div>
            <div>
              <p className="text-xs text-[#6B6B6B]">Máy chủ CVAT</p>
              <p>{data.cvat_url}</p>
            </div>
            <div>
              <p className="text-xs text-[#6B6B6B]">Liên kết lúc</p>
              <p>{dayMonthTime(data.linked_at)}</p>
            </div>
          </div>
        )}
      </Card>
      {!data.linked && (
        <Card
          title={
            <div>
              <h2 className="text-lg font-semibold">Liên kết tài khoản</h2>
              <p className="text-sm text-[#6B6B6B]">Liên kết bằng API Token của CVAT — không cần nhập mật khẩu CVAT.</p>
            </div>
          }
          extra={
            <a
              href={data.cvat_url}
              target="_blank"
              rel="noreferrer"
              className="inline-flex h-10 items-center gap-1.5 rounded-full border border-[#E3E2E3] px-4 text-sm font-medium text-[#141414]! hover:bg-[#F7F7F7]">
              <LinkExternal01 className="size-4" />
              Mở CVAT
            </a>
          }>
          <ol className="space-y-4 border-t border-[#ECEBEC] pt-4">
            {[
              ['Đăng nhập CVAT', `Dùng đúng tài khoản bạn làm việc hằng ngày trên CVAT (${data.cvat_url}).`],
              [
                'Tạo API Token',
                'Bấm tên tài khoản (góc trên bên phải) → Profile → Security → Create API Token. Đặt hạn ngắn và copy ngay.',
              ],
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
                className="absolute right-3 top-1/2 -translate-y-1/2 text-[#6B6B6B]">
                {show ? <EyeOff className="size-4" /> : <Eye className="size-4" />}
              </button>
            </span>
            <Button
              variant="primary"
              icon={<Link01 className="size-4" />}
              disabled={pending || !token.trim()}
              onClick={async () => after(await run(() => linkCvat(token.trim()), 'Đã liên kết CVAT'))}>
              Liên kết
            </Button>
          </div>
        </Card>
      )}
      {message && <Notice tone="orange">{message}</Notice>}
      <Card title="Vì sao cần liên kết">
        <ul className="space-y-2">
          {BENEFITS.map((b) => (
            <li key={b} className="flex gap-2 text-sm">
              <CheckCircle className="size-4 shrink-0 text-[#17B26A]" />
              {b}
            </li>
          ))}
        </ul>
        <div
          className={cx('mt-4 flex gap-3 rounded-xl border border-[#ECEBEC] bg-[#F7F6F7] p-3 text-xs text-[#525252]')}>
          <Shield01 className="size-4 shrink-0" />
          VanoHub không lưu mật khẩu hay token CVAT của bạn — chỉ lưu tên tài khoản CVAT để biết giao job cho ai. Sau
          khi liên kết, bạn có thể xoá token trong CVAT và huỷ liên kết bất cứ lúc nào.
        </div>
      </Card>
    </div>
  )
}
