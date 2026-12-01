import { AlertCircle, File04, Shield01 } from '@untitledui/icons'
import { Button, Loading } from '../ui/primitives'

/** Bốn trạng thái màn hình dùng chung theo wireframe CMN-04. */
type Kind = 'loading' | 'empty' | 'error' | 'forbidden'

interface Props {
  kind: Kind
  title?: string
  description?: string
  action?: { label: string; onClick: () => void }
}

export default function StateView({ kind, title, description, action }: Props) {
  if (kind === 'loading') {
    return <Loading label={title ?? 'Đang tải'} />
  }

  const isEmpty = kind === 'empty'
  const isForbidden = kind === 'forbidden'
  const heading =
    title ?? (isEmpty ? 'Chưa có dữ liệu' : isForbidden ? 'Bạn không có quyền xem trang này' : 'Không tải được dữ liệu')
  const Icon = isEmpty ? File04 : isForbidden ? Shield01 : AlertCircle
  const tone = isEmpty ? 'bg-[#F5F5F5] text-[#6B6B6B]' : 'bg-[#FDF2F8] text-[#C11574]'

  return (
    <div className="flex flex-col items-center justify-center px-6 py-12 text-center">
      <div className={`mb-3 flex size-12 items-center justify-center rounded-full ${tone}`}>
        <Icon className="size-6" />
      </div>
      <p className="text-base font-semibold text-[#141414]">{heading}</p>
      {description && <p className="mt-1 max-w-md text-sm text-[#6B6B6B]">{description}</p>}
      {action && (
        <Button variant={isEmpty ? 'primary' : 'secondary'} className="mt-4" onClick={action.onClick}>
          {action.label}
        </Button>
      )}
    </div>
  )
}
