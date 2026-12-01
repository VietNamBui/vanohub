/**
 * Bộ component giao diện theo thiết kế "CVAT Ops" (uxui.pdf): thẻ bo góc lớn, nền xám nhạt,
 * màu chủ đạo xanh dương. Viết bằng Tailwind; Modal / Drawer / Menu dùng react-aria-components
 * (lo phần bàn phím, focus, đóng bằng Esc).
 */
import { ChevronRight, XClose } from '@untitledui/icons'
import { Fragment, createContext, useContext, useEffect, useEffectEvent, useState } from 'react'
import type { ButtonHTMLAttributes, InputHTMLAttributes, ReactNode, SelectHTMLAttributes } from 'react'
import { Link } from 'react-router'
import {
  Dialog,
  Menu,
  MenuItem,
  MenuTrigger,
  Modal as AriaModal,
  ModalOverlay,
  Popover,
  Button as AriaButton,
} from 'react-aria-components'
import { cx } from '../../utils/cx'
import { avatarTone, initials } from './format'

// ------------------------------------------------------------------ Bố cục

export function Card({
  title,
  extra,
  children,
  className,
  bodyClassName,
}: {
  title?: ReactNode
  extra?: ReactNode
  children: ReactNode
  className?: string
  bodyClassName?: string
}) {
  return (
    <section className={cx('rounded-2xl border border-[#ECEBEC] bg-white', className)}>
      {(title || extra) && (
        <header className="flex items-center justify-between gap-3 px-5 pt-5">
          {typeof title === 'string' ? <h2 className="text-lg font-semibold text-[#141414]">{title}</h2> : title}
          {extra && <div className="flex items-center gap-2 text-sm text-[#6B6B6B]">{extra}</div>}
        </header>
      )}
      <div className={cx('p-5', bodyClassName)}>{children}</div>
    </section>
  )
}

export interface Crumb {
  label: string
  to?: string
}

export function PageHeader({
  title,
  crumbs,
  actions,
  subtitle,
}: {
  title: ReactNode
  crumbs?: Crumb[]
  actions?: ReactNode
  subtitle?: ReactNode
}) {
  return (
    <div className="mb-5 flex flex-wrap items-end justify-between gap-3">
      <div className="min-w-0">
        {crumbs && crumbs.length > 0 && (
          <nav className="mb-1 flex items-center gap-1 text-xs text-[#6B6B6B]">
            {crumbs.map((crumb, i) => (
              <span key={i} className="flex items-center gap-1">
                {i > 0 && <ChevronRight className="size-3" />}
                {crumb.to ? (
                  <Link to={crumb.to} className="text-[#1570EF] hover:underline">
                    {crumb.label}
                  </Link>
                ) : (
                  crumb.label
                )}
              </span>
            ))}
          </nav>
        )}
        <h1 className="truncate text-2xl font-bold text-[#141414]">{title}</h1>
        {subtitle && <p className="mt-0.5 text-sm text-[#6B6B6B]">{subtitle}</p>}
      </div>
      {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
    </div>
  )
}

export function StatTile({
  label,
  value,
  unit,
  badge,
  hint,
}: {
  label: string
  value: ReactNode
  unit?: string
  badge?: ReactNode
  hint?: ReactNode
}) {
  return (
    <div className="rounded-2xl border border-[#ECEBEC] bg-white p-5">
      <div className="flex items-center justify-between gap-2">
        <span className="text-sm font-semibold text-[#141414]">{label}</span>
        {badge}
      </div>
      <div className="mt-4 text-[34px] font-bold leading-none text-[#141414]">
        {value}
        {unit && <span className="ml-1 text-base font-normal text-[#6B6B6B]">{unit}</span>}
      </div>
      {hint && <div className="mt-2 text-xs text-[#6B6B6B]">{hint}</div>}
    </div>
  )
}

// ------------------------------------------------------------------ Nút & bộ lọc

type ButtonVariant = 'primary' | 'secondary' | 'ghost' | 'danger'
const BUTTON: Record<ButtonVariant, string> = {
  primary: 'bg-[#1570EF] text-white hover:bg-[#175CD3] disabled:bg-[#B2CCFF]',
  secondary: 'border border-[#E3E2E3] bg-white text-[#141414] hover:bg-[#F7F7F7] disabled:text-[#A3A3A3]',
  ghost: 'text-[#1570EF] hover:bg-[#EAF2FD] disabled:text-[#A3A3A3]',
  danger: 'border border-[#C11574] bg-white text-[#C11574] hover:bg-[#FDEAF4]',
}

export function Button({
  variant = 'secondary',
  size = 'md',
  icon,
  className,
  children,
  ...props
}: ButtonHTMLAttributes<HTMLButtonElement> & { variant?: ButtonVariant; size?: 'sm' | 'md'; icon?: ReactNode }) {
  return (
    <button
      type="button"
      {...props}
      className={cx(
        'inline-flex shrink-0 items-center justify-center gap-1.5 rounded-full font-medium transition-colors disabled:cursor-not-allowed',
        size === 'sm' ? 'h-8 px-3 text-xs' : 'h-10 px-4 text-sm',
        BUTTON[variant],
        className,
      )}>
      {icon}
      {children}
    </button>
  )
}

export function Chip({
  active,
  onClick,
  children,
  onRemove,
}: {
  active?: boolean
  onClick?: () => void
  children: ReactNode
  onRemove?: () => void
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      className={cx(
        'inline-flex h-8 items-center gap-1.5 rounded-full border px-3.5 text-sm transition-colors',
        active
          ? 'border-[#1570EF] bg-[#EAF2FD] font-semibold text-[#1570EF]'
          : 'border-[#E3E2E3] bg-white text-[#3D3D3D] hover:bg-[#F7F7F7]',
      )}>
      {children}
      {active && onRemove && (
        <XClose
          className="size-3.5"
          onClick={(e) => {
            e.stopPropagation()
            onRemove()
          }}
        />
      )}
    </button>
  )
}

export function Segmented<T extends string>({
  value,
  options,
  onChange,
}: {
  value: T
  /** divider: vạch "|" ngăn cách trước lựa chọn này (vd. tách "Tất cả" khỏi các nhóm). */
  options: { value: T; label: ReactNode; divider?: boolean }[]
  onChange: (value: T) => void
}) {
  return (
    <div className="inline-flex items-center rounded-xl bg-[#E9E8E9] p-1">
      {options.map((option) => (
        <Fragment key={option.value}>
          {option.divider && <span aria-hidden className="mx-1.5 h-5 w-px shrink-0 bg-[#C4C4C4]" />}
          <button
            type="button"
            onClick={() => onChange(option.value)}
            className={cx(
              'rounded-lg px-3 py-1.5 text-sm transition-all duration-200',
              option.value === value
                ? 'bg-white font-semibold text-[#141414] shadow-sm'
                : 'text-[#6B6B6B] hover:text-[#141414]',
            )}>
            {option.label}
          </button>
        </Fragment>
      ))}
    </div>
  )
}

// ------------------------------------------------------------------ Nhãn, avatar, tiến độ

export type Tone = 'blue' | 'green' | 'pink' | 'orange' | 'purple' | 'teal' | 'gray'
const TONE: Record<Tone, string> = {
  blue: 'bg-[#EAF2FD] text-[#175CD3]',
  green: 'bg-[#E7F6EC] text-[#067647]',
  pink: 'bg-[#FDEAF4] text-[#C11574]',
  orange: 'bg-[#FEF0E7] text-[#C4320A]',
  purple: 'bg-[#F0EBFD] text-[#3E1C96]',
  teal: 'bg-[#E3F5F3] text-[#107569]',
  gray: 'bg-[#EFEFEF] text-[#525252]',
}
const DOT: Record<Tone, string> = {
  blue: 'bg-[#1570EF]',
  green: 'bg-[#17B26A]',
  pink: 'bg-[#C11574]',
  orange: 'bg-[#E04F16]',
  purple: 'bg-[#6938EF]',
  teal: 'bg-[#15B79E]',
  gray: 'bg-[#737373]',
}

export function Badge({
  tone = 'gray',
  dot,
  icon,
  children,
  className,
}: {
  tone?: Tone
  dot?: boolean
  icon?: ReactNode
  children: ReactNode
  className?: string
}) {
  return (
    <span
      className={cx(
        'inline-flex items-center gap-1 whitespace-nowrap rounded-full px-2 py-0.5 text-xs font-semibold',
        TONE[tone],
        className,
      )}>
      {dot && <span className={cx('size-1.5 rounded-full', DOT[tone])} />}
      {icon}
      {children}
    </span>
  )
}

export function StatusDot({ tone, children }: { tone: Tone; children: ReactNode }) {
  return (
    <span className="inline-flex items-center gap-2 text-sm text-[#141414]">
      <span className={cx('size-2 rounded-full', DOT[tone])} />
      {children}
    </span>
  )
}

/** noTitle: bỏ chú thích mặc định của trình duyệt (khi avatar đã có thẻ thông tin riêng lúc rê chuột). */
export function Avatar({
  name,
  size = 'md',
  className,
  noTitle,
}: {
  name: string
  size?: 'sm' | 'md' | 'lg'
  className?: string
  noTitle?: boolean
}) {
  const sizes = { sm: 'size-6 text-[10px]', md: 'size-8 text-xs', lg: 'size-12 text-lg' }
  return (
    <span
      title={noTitle ? undefined : name}
      className={cx(
        'inline-flex shrink-0 items-center justify-center rounded-full font-semibold ring-2 ring-white',
        sizes[size],
        avatarTone(name),
        className,
      )}>
      {initials(name)}
    </span>
  )
}

export function AvatarStack({ names, size = 'sm' }: { names: string[]; size?: 'sm' | 'md' }) {
  if (names.length === 0) return <span className="text-[#A3A3A3]">—</span>
  return (
    <span className="flex -space-x-1.5">
      {names.map((name, i) => (
        <Avatar key={i} name={name} size={size} />
      ))}
    </span>
  )
}

export function Person({ name, sub, size = 'md' }: { name: string; sub?: ReactNode; size?: 'sm' | 'md' }) {
  return (
    <span className="flex min-w-0 items-center gap-2.5">
      <Avatar name={name} size={size} />
      <span className="min-w-0">
        <span className="block truncate font-semibold text-[#141414]">{name}</span>
        {sub && <span className="block truncate text-xs text-[#6B6B6B]">{sub}</span>}
      </span>
    </span>
  )
}

export function Progress({
  value,
  tone,
  className,
}: {
  value: number
  tone?: 'blue' | 'green' | 'pink'
  className?: string
}) {
  const color = tone === 'green' ? 'bg-[#17B26A]' : tone === 'pink' ? 'bg-[#C11574]' : 'bg-[#1570EF]'
  return (
    <div className={cx('h-1.5 w-full overflow-hidden rounded-full bg-[#ECEBEC]', className)}>
      <div className={cx('h-full rounded-full', color)} style={{ width: `${Math.min(100, Math.max(0, value))}%` }} />
    </div>
  )
}

/** Vòng tiến độ nhỏ (danh sách "Task cần xử lý", chọn người nhận). */
export function Ring({
  value,
  tone = 'blue',
  size = 22,
}: {
  value: number
  tone?: 'blue' | 'green' | 'pink' | 'orange' | 'gray'
  size?: number
}) {
  const colors = { blue: '#1570EF', green: '#17B26A', pink: '#C11574', orange: '#F79009', gray: '#A3A3A3' }
  const r = (size - 4) / 2
  const c = 2 * Math.PI * r
  const v = Math.min(100, Math.max(0, value))
  return (
    <svg width={size} height={size} className="-rotate-90 shrink-0" aria-hidden>
      <circle cx={size / 2} cy={size / 2} r={r} fill="none" stroke="#ECEBEC" strokeWidth={3} />
      <circle
        cx={size / 2}
        cy={size / 2}
        r={r}
        fill="none"
        stroke={colors[tone]}
        strokeWidth={3}
        strokeDasharray={`${(v / 100) * c} ${c}`}
        strokeLinecap="round"
      />
    </svg>
  )
}

// ------------------------------------------------------------------ Bảng

export function Table({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <div className="-mx-5 overflow-x-auto px-5">
      <table
        className={cx(
          'w-full border-collapse text-sm [&_tbody_tr]:transition-colors [&_tbody_tr]:duration-150',
          className,
        )}>
        {children}
      </table>
    </div>
  )
}

export function Th({ children, className }: { children?: ReactNode; className?: string }) {
  return (
    <th className={cx('border-b border-[#ECEBEC] py-2.5 pr-3 text-left text-xs font-normal text-[#6B6B6B]', className)}>
      {children}
    </th>
  )
}

export function Td({
  children,
  className,
  onClick,
}: {
  children?: ReactNode
  className?: string
  onClick?: () => void
}) {
  return (
    <td onClick={onClick} className={cx('border-b border-[#ECEBEC] py-3 pr-3 align-middle text-[#141414]', className)}>
      {children}
    </td>
  )
}

export function EmptyRow({ colSpan, children }: { colSpan: number; children: ReactNode }) {
  return (
    <tr>
      <td colSpan={colSpan} className="py-10 text-center text-sm text-[#6B6B6B]">
        {children}
      </td>
    </tr>
  )
}

// ------------------------------------------------------------------ Form

export function Field({
  label,
  hint,
  children,
  className,
}: {
  label: ReactNode
  hint?: ReactNode
  children: ReactNode
  className?: string
}) {
  return (
    <label className={cx('block', className)}>
      <span className="mb-1.5 block text-sm font-semibold text-[#141414]">{label}</span>
      {children}
      {hint && <span className="mt-1 block text-xs text-[#6B6B6B]">{hint}</span>}
    </label>
  )
}

const INPUT =
  'h-11 w-full rounded-xl border border-[#E3E2E3] bg-white px-3.5 text-sm text-[#141414] outline-none placeholder:text-[#A3A3A3] focus:border-[#1570EF] focus:ring-2 focus:ring-[#1570EF]/15'

export function Input(props: InputHTMLAttributes<HTMLInputElement>) {
  return <input {...props} className={cx(INPUT, props.className)} />
}

export function Select({ children, ...props }: SelectHTMLAttributes<HTMLSelectElement>) {
  return (
    <select {...props} className={cx(INPUT, 'appearance-auto pr-8', props.className)}>
      {children}
    </select>
  )
}

export function Checkbox({
  checked,
  indeterminate,
  onChange,
  label,
  disabled,
}: {
  checked: boolean
  indeterminate?: boolean
  onChange: (checked: boolean) => void
  label?: ReactNode
  disabled?: boolean
}) {
  return (
    <label
      className={cx('inline-flex items-center gap-2 text-sm', disabled ? 'opacity-50' : 'cursor-pointer')}
      onClick={(e) => e.stopPropagation()}>
      <input
        type="checkbox"
        className="size-4 cursor-pointer rounded accent-[#1570EF]"
        checked={checked}
        disabled={disabled}
        ref={(el) => {
          if (el) el.indeterminate = Boolean(indeterminate)
        }}
        onChange={(e) => onChange(e.target.checked)}
      />
      {label}
    </label>
  )
}

export function Toggle({
  checked,
  onChange,
  disabled,
  label,
}: {
  checked: boolean
  onChange: (checked: boolean) => void
  disabled?: boolean
  label?: string
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={label}
      disabled={disabled}
      onClick={(e) => {
        e.stopPropagation()
        onChange(!checked)
      }}
      className={cx(
        'relative inline-flex h-6 w-11 shrink-0 rounded-full transition-colors disabled:opacity-50',
        checked ? 'bg-[#1570EF]' : 'bg-[#E3E2E3]',
      )}>
      <span
        className={cx(
          'absolute top-0.5 size-5 rounded-full bg-white shadow transition-all',
          checked ? 'left-[22px]' : 'left-0.5',
        )}
      />
    </button>
  )
}

// ------------------------------------------------------------------ Modal, Drawer, Menu

function CloseButton({ onClose }: { onClose: () => void }) {
  return (
    <button
      type="button"
      onClick={onClose}
      aria-label="Đóng"
      className="inline-flex size-9 shrink-0 items-center justify-center rounded-full bg-[#F1F0F1] text-[#3D3D3D] hover:bg-[#E5E4E5]">
      <XClose className="size-5" />
    </button>
  )
}

/** Hiệu ứng dùng chung (tailwindcss-animate + biến thể entering/exiting của react-aria). */
const OVERLAY_ANIM =
  'entering:animate-in entering:fade-in entering:duration-200 exiting:animate-out exiting:fade-out exiting:duration-150 exiting:fill-mode-forwards'
/** Lớp nền của Drawer: mờ đi cùng nhịp với ngăn trượt ra. */
const DRAWER_OVERLAY_ANIM =
  'entering:animate-in entering:fade-in entering:duration-300 exiting:animate-out exiting:fade-out exiting:duration-200 exiting:fill-mode-forwards'
export const POPOVER_ANIM =
  'entering:animate-in entering:fade-in entering:zoom-in-95 entering:duration-150 entering:ease-out ' +
  'placement-bottom:entering:slide-in-from-top-1 placement-top:entering:slide-in-from-bottom-1 ' +
  'exiting:animate-out exiting:fade-out exiting:zoom-out-95 exiting:duration-100 exiting:fill-mode-forwards'

/** Nút đóng trong footer của Modal / Drawer (vd. "Huỷ"): đóng có hiệu ứng thay vì biến mất ngay. */
const CloseContext = createContext<(() => void) | null>(null)

export function CancelButton({ children = 'Huỷ', className }: { children?: ReactNode; className?: string }) {
  const close = useContext(CloseContext)
  return (
    <Button className={className} onClick={() => close?.()}>
      {children}
    </Button>
  )
}

/**
 * Giữ Modal / Drawer trên trang tới khi hiệu ứng đóng chạy xong rồi mới báo onClose cho nơi gọi.
 * canClose (tuỳ chọn) trả false để huỷ việc đóng (vd. còn thay đổi chưa lưu).
 */
function useAnimatedClose(onClose: () => void, exitMs: number, canClose?: () => boolean) {
  const [open, setOpen] = useState(true)
  const finish = useEffectEvent(() => onClose())
  useEffect(() => {
    if (open) return
    const timer = setTimeout(finish, exitMs)
    return () => clearTimeout(timer)
  }, [open, exitMs])
  const requestClose = () => {
    if (canClose && !canClose()) return
    setOpen(false)
  }
  return { open, requestClose }
}

export function Modal({
  title,
  subtitle,
  onClose,
  footer,
  children,
  width = 'max-w-[560px]',
  canClose,
  bodyClassName,
}: {
  title: ReactNode
  subtitle?: ReactNode
  onClose: () => void
  footer?: ReactNode
  children: ReactNode
  width?: string
  canClose?: () => boolean
  /** Thay cách cuộn của thân hộp thoại (mặc định cuộn cả thân). VD "flex flex-col overflow-hidden" để một vùng con tự co giãn. */
  bodyClassName?: string
}) {
  const { open, requestClose } = useAnimatedClose(onClose, 160, canClose)
  return (
    <CloseContext.Provider value={requestClose}>
      <ModalOverlay
        isOpen={open}
        isDismissable
        onOpenChange={(next) => !next && requestClose()}
        className={cx('fixed inset-0 z-50 flex items-center justify-center bg-black/30 p-4', OVERLAY_ANIM)}>
        <AriaModal
          className={cx(
            'w-full',
            width,
            'entering:animate-in entering:fade-in entering:zoom-in-95 entering:slide-in-from-bottom-2 entering:duration-200 entering:ease-out',
            'exiting:animate-out exiting:fade-out exiting:zoom-out-95 exiting:duration-150 exiting:ease-in exiting:fill-mode-forwards',
          )}>
          <Dialog className="flex max-h-[90vh] flex-col overflow-hidden rounded-3xl bg-white shadow-xl outline-none">
            <div className="flex items-start justify-between gap-4 border-b border-[#ECEBEC] px-6 py-5">
              <div className="min-w-0">
                <h2 className="text-2xl font-bold text-[#141414]">{title}</h2>
                {subtitle && <p className="mt-1 text-sm text-[#6B6B6B]">{subtitle}</p>}
              </div>
              <CloseButton onClose={requestClose} />
            </div>
            <div className={cx('min-h-0 flex-1 px-6 py-5', bodyClassName ?? 'overflow-y-auto')}>{children}</div>
            {footer && <div className="flex justify-end gap-3 border-t border-[#ECEBEC] px-6 py-4">{footer}</div>}
          </Dialog>
        </AriaModal>
      </ModalOverlay>
    </CloseContext.Provider>
  )
}

export function Drawer({
  title,
  subtitle,
  onClose,
  footer,
  children,
  canClose,
}: {
  title: ReactNode
  subtitle?: ReactNode
  onClose: () => void
  footer?: ReactNode
  children: ReactNode
  canClose?: () => boolean
}) {
  const { open, requestClose } = useAnimatedClose(onClose, 220, canClose)
  return (
    <CloseContext.Provider value={requestClose}>
      <ModalOverlay
        isOpen={open}
        isDismissable
        onOpenChange={(next) => !next && requestClose()}
        className={cx('fixed inset-0 z-50 flex justify-end bg-black/30 p-3', DRAWER_OVERLAY_ANIM)}>
        <AriaModal
          className={cx(
            'h-full w-full max-w-[460px]',
            'entering:animate-[drawer-in_300ms_cubic-bezier(0.32,0.72,0,1)]',
            'exiting:animate-[drawer-out_200ms_cubic-bezier(0.4,0,1,1)_forwards]',
          )}>
          <Dialog className="flex h-full flex-col overflow-hidden rounded-3xl bg-white shadow-xl outline-none">
            <div className="flex items-start justify-between gap-4 border-b border-[#ECEBEC] px-6 py-5">
              <div className="min-w-0">
                <h2 className="text-xl font-bold text-[#141414]">{title}</h2>
                {subtitle && <p className="mt-1 text-sm text-[#6B6B6B]">{subtitle}</p>}
              </div>
              <CloseButton onClose={requestClose} />
            </div>
            <div className="min-h-0 flex-1 overflow-y-auto">{children}</div>
            {footer && <div className="flex gap-3 border-t border-[#ECEBEC] px-6 py-4">{footer}</div>}
          </Dialog>
        </AriaModal>
      </ModalOverlay>
    </CloseContext.Provider>
  )
}

export interface MenuAction {
  key: string
  label: ReactNode
  icon?: ReactNode
  danger?: boolean
  onAction: () => void
}

/** Nút "⋮" mở menu thao tác. */
export function ActionMenu({
  trigger,
  items,
  label = 'Thao tác',
}: {
  trigger: ReactNode
  items: MenuAction[]
  label?: string
}) {
  return (
    <MenuTrigger>
      <AriaButton
        aria-label={label}
        className="inline-flex size-8 items-center justify-center rounded-full text-[#3D3D3D] outline-none hover:bg-[#F1F0F1]">
        {trigger}
      </AriaButton>
      <Popover
        placement="bottom end"
        className={cx(
          'min-w-[240px] rounded-2xl border border-[#ECEBEC] bg-white p-1.5 shadow-lg outline-none',
          POPOVER_ANIM,
        )}>
        <Menu className="outline-none" onAction={(key) => items.find((i) => i.key === key)?.onAction()}>
          {items.map((item) => (
            <MenuItem
              key={item.key}
              id={item.key}
              className={cx(
                'flex cursor-pointer items-center gap-3 rounded-xl px-3 py-2.5 text-sm outline-none data-[focused]:bg-[#F5F5F5]',
                item.danger ? 'text-[#C11574]' : 'text-[#141414]',
              )}>
              {item.icon}
              {item.label}
            </MenuItem>
          ))}
        </Menu>
      </Popover>
    </MenuTrigger>
  )
}

// ------------------------------------------------------------------ Trạng thái trang

/** Khối đang tải: vòng xoay + "Đang tải" kèm ba dấu chấm chạy lần lượt. */
export function Loading({ label = 'Đang tải' }: { label?: string }) {
  return (
    <div
      role="status"
      aria-label={label}
      className="flex animate-[soft-in_250ms_ease-out_200ms_both] items-center justify-center gap-2 py-16 text-sm text-[#6B6B6B]">
      <span className="size-4 animate-spin rounded-full border-2 border-[#1570EF] border-t-transparent" />
      <span aria-hidden>
        {label.replace(/(…|\.\.\.)$/, '')}
        <span className="inline-block animate-[loading-dots_1.6s_steps(4,jump-none)_infinite]">...</span>
      </span>
    </div>
  )
}

export function ErrorBox({ message, onRetry }: { message: string; onRetry?: () => void }) {
  return (
    <div className="rounded-2xl border border-[#FBCFE8] bg-[#FDF2F8] p-5 text-sm text-[#9D174D]">
      <p>{message}</p>
      {onRetry && (
        <Button size="sm" className="mt-3" onClick={onRetry}>
          Thử lại
        </Button>
      )}
    </div>
  )
}

export function Notice({ tone = 'blue', children }: { tone?: 'blue' | 'orange' | 'pink'; children: ReactNode }) {
  const tones = {
    blue: 'border-[#D1E3FB] bg-[#EFF6FF] text-[#1849A9]',
    orange: 'border-[#FCD9BD] bg-[#FFF6ED] text-[#93370D]',
    pink: 'border-[#FBCFE8] bg-[#FDF2F8] text-[#9D174D]',
  }
  return <div className={cx('rounded-xl border px-3.5 py-2.5 text-sm', tones[tone])}>{children}</div>
}
