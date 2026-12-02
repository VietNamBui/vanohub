import { Check, ChevronDown } from '@untitledui/icons'
import type { ReactNode } from 'react'
import { Button as AriaButton, ListBox, ListBoxItem, Popover, Select, SelectValue } from 'react-aria-components'
import { cx } from '../../utils/cx'
import { POPOVER_ANIM } from './primitives'

/**
 * Chọn nhanh dạng viên (Chỉ số, Khoảng thời gian…): nút + danh sách bật xuống, có dấu ✓ ở mục đang chọn.
 * Dùng Select của react-aria nên đi được bằng bàn phím (↑ ↓ Enter, Esc để đóng).
 */
export function Dropdown<T extends string | number>({
  value,
  options,
  onChange,
  label,
  icon,
}: {
  value: T
  options: { value: T; label: string }[]
  onChange: (v: T) => void
  label: string
  icon?: ReactNode
}) {
  return (
    <Select aria-label={label} selectedKey={value} onSelectionChange={(key) => key != null && onChange(key as T)}>
      <AriaButton
        className={cx(
          'inline-flex h-9 items-center gap-1.5 rounded-full border border-[#E3E2E3] bg-white pl-3 pr-2.5 text-sm text-[#141414] outline-none',
          'transition-colors hover:bg-[#F7F7F7] focus-visible:ring-2 focus-visible:ring-[#1570EF] pressed:bg-[#F1F0F1]',
          'in-data-open:border-[#1570EF] in-data-open:bg-[#EAF2FD] in-data-open:text-[#1570EF]',
        )}>
        {icon && <span className="text-[#6B6B6B] [&>svg]:size-4">{icon}</span>}
        {/* Chỉ lấy chữ của mục đang chọn — mặc định SelectValue vẽ lại cả dòng trong danh sách (kèm dấu ✓). */}
        <SelectValue className="flex items-center whitespace-nowrap font-semibold leading-5">
          {({ selectedText }) => selectedText}
        </SelectValue>
        <ChevronDown className="size-4 shrink-0 text-[#6B6B6B] transition-transform duration-200 in-data-open:rotate-180" />
      </AriaButton>
      <Popover
        placement="bottom end"
        offset={6}
        className={cx(
          'min-w-(--trigger-width) rounded-2xl border border-[#ECEBEC] bg-white p-1.5 shadow-lg outline-none',
          POPOVER_ANIM,
        )}>
        <ListBox className="outline-none">
          {options.map((o) => (
            <ListBoxItem
              key={o.value}
              id={o.value}
              textValue={o.label}
              className={cx(
                'flex cursor-pointer items-center gap-2.5 rounded-xl px-3 py-2 text-sm whitespace-nowrap text-[#141414] outline-none transition-colors',
                'hover:bg-[#F7F7F7] focus:bg-[#F7F7F7] selected:bg-[#EAF2FD] selected:font-semibold selected:text-[#1570EF]',
              )}>
              {({ isSelected }) => (
                <>
                  <span className="flex-1">{o.label}</span>
                  <Check className={cx('size-4 shrink-0', !isSelected && 'invisible')} />
                </>
              )}
            </ListBoxItem>
          ))}
        </ListBox>
      </Popover>
    </Select>
  )
}
