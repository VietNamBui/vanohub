import { Check, ChevronDown, XClose } from '@untitledui/icons'
import type { ReactNode } from 'react'
import { Button as AriaButton, Dialog, DialogTrigger, Popover } from 'react-aria-components'
import { POPOVER_ANIM } from '../../shared/ui/primitives'
import { cx } from '../../utils/cx'

export interface FilterOption {
  value: string
  label: ReactNode
  count: number
  /** Chấm màu đứng trước nhãn (vd. màu của bước). */
  dot?: string
  /** Số > 0 tô cam (việc cần chú ý). */
  warn?: boolean
}

/**
 * Nút lọc gọn: "Bước: Tất cả ▾". Bấm mới mở danh sách lựa chọn (kèm số job) ngay bên dưới.
 * multiple = chọn nhiều (vd. "Cần chú ý"); không thì chọn một, bấm lại lựa chọn đang chọn để bỏ.
 */
export function FilterMenu({
  label,
  options,
  value,
  onChange,
  multiple,
  allLabel = 'Tất cả',
  allCount,
}: {
  label: string
  options: FilterOption[]
  value: string[]
  onChange: (value: string[]) => void
  multiple?: boolean
  allLabel?: string
  allCount?: number
}) {
  const active = value.length > 0
  const picked = options.filter((o) => value.includes(o.value))
  const summary = !active ? allLabel : picked.length === 1 ? picked[0].label : `${picked.length} mục`

  return (
    <DialogTrigger>
      <AriaButton
        className={cx(
          'inline-flex h-9 items-center gap-1.5 rounded-full border px-3.5 text-sm outline-none transition-colors focus-visible:ring-2 focus-visible:ring-[#1570EF]',
          active
            ? 'border-[#1570EF] bg-[#EAF2FD] text-[#1570EF]'
            : 'border-[#E3E2E3] bg-white text-[#3D3D3D] hover:bg-[#F7F7F7]',
        )}>
        <span className={cx(active ? 'text-[#175CD3]' : 'text-[#6B6B6B]')}>{label}:</span>
        <span className="max-w-40 truncate font-semibold">{summary}</span>
        <ChevronDown className="size-4 shrink-0" />
      </AriaButton>
      <Popover
        placement="bottom start"
        offset={6}
        className={cx(
          'min-w-60 rounded-2xl border border-[#ECEBEC] bg-white p-1.5 shadow-lg outline-none',
          POPOVER_ANIM,
        )}>
        <Dialog aria-label={label} className="outline-none">
          {({ close }) => (
            <>
              {!multiple && (
                <Item
                  selected={!active}
                  label={allLabel}
                  count={allCount}
                  onClick={() => {
                    onChange([])
                    close()
                  }}
                />
              )}
              {options.map((o) => {
                const selected = value.includes(o.value)
                return (
                  <Item
                    key={o.value}
                    selected={selected}
                    label={o.label}
                    count={o.count}
                    dot={o.dot}
                    warn={o.warn}
                    checkbox={multiple}
                    onClick={() => {
                      if (multiple) onChange(selected ? value.filter((v) => v !== o.value) : [...value, o.value])
                      else {
                        onChange(selected ? [] : [o.value])
                        close()
                      }
                    }}
                  />
                )
              })}
              {multiple && active && (
                <button
                  type="button"
                  onClick={() => {
                    onChange([])
                    close()
                  }}
                  className="mt-1 flex w-full items-center gap-1.5 border-t border-[#F1F0F1] px-3 pb-1 pt-2 text-sm font-semibold text-[#1570EF] hover:underline">
                  <XClose className="size-3.5" />
                  Bỏ chọn
                </button>
              )}
            </>
          )}
        </Dialog>
      </Popover>
    </DialogTrigger>
  )
}

function Item({
  selected,
  label,
  count,
  dot,
  warn,
  checkbox,
  onClick,
}: {
  selected: boolean
  label: ReactNode
  count?: number
  dot?: string
  warn?: boolean
  checkbox?: boolean
  onClick: () => void
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-pressed={selected}
      className={cx(
        'flex w-full items-center gap-2.5 rounded-xl px-3 py-2 text-left text-sm transition-colors',
        selected ? 'bg-[#EAF2FD] font-semibold text-[#1570EF]' : 'text-[#141414] hover:bg-[#F7F7F7]',
      )}>
      {checkbox ? (
        <span
          className={cx(
            'flex size-4 shrink-0 items-center justify-center rounded border',
            selected ? 'border-[#1570EF] bg-[#1570EF] text-white' : 'border-[#C4C4C4]',
          )}>
          {selected && <Check className="size-3" />}
        </span>
      ) : (
        <span className="flex size-4 shrink-0 items-center justify-center">
          {selected && <Check className="size-4" />}
        </span>
      )}
      {dot && <span className={cx('size-2 shrink-0 rounded-full', dot)} />}
      <span className="flex-1 truncate">{label}</span>
      {count !== undefined && (
        <span
          className={cx(
            'min-w-6 rounded-full px-1.5 text-center text-xs font-semibold',
            warn && count > 0 ? 'bg-[#FEF0E7] text-[#C4320A]' : 'bg-[#F1F0F1] text-[#6B6B6B]',
          )}>
          {count}
        </span>
      )}
    </button>
  )
}
