import { ChevronLeft, File06 } from '@untitledui/icons'
import { useState, type ReactNode } from 'react'
import { useSearchParams } from 'react-router'
import { getErrorMessage } from '../../shared/api/errors'
import { useRequest } from '../../shared/hooks/useRequest'
import { dayMonthTime } from '../../shared/ui/format'
import {
  Button,
  CancelButton,
  Card,
  ErrorBox,
  Field,
  Input,
  Loading,
  Modal,
  Notice,
  PageHeader,
} from '../../shared/ui/primitives'
import { cx } from '../../utils/cx'
import { listGuidelines, publishGuideline } from '../projects/api'
import { useProject } from '../projects/projectContext'
import type { Guideline } from '../projects/types'
import { toast } from '../../shared/ui/toast'

/**
 * Hướng dẫn gán nhãn (thiết kế "Hướng dẫn"): danh sách tài liệu đang áp dụng → trang xem có mục lục, lật từng trang.
 * Nội dung lưu dạng văn bản (Markdown) có phiên bản; mỗi đề mục "## ..." là một trang.
 * Người quản lý danh mục chất lượng (PM) soạn được phiên bản mới.
 */
export default function GuidelinesPage() {
  const { projectId: orgId, project, can } = useProject()
  const [params, setParams] = useSearchParams()
  const [version, setVersion] = useState(0)
  const [editing, setEditing] = useState(false)
  const { data, error, isLoading, retry } = useRequest(`guidelines:${orgId}:${version}`, () => listGuidelines(orgId))
  const current = data?.[0]
  const reading = params.get('doc') === 'open' && current

  if (isLoading && !data) return <Loading />
  if (error != null || !data) return <ErrorBox message={getErrorMessage(error)} onRetry={retry} />

  const editButton = can('manage_quality_catalog') && (
    <Button onClick={() => setEditing(true)}>{current ? 'Soạn phiên bản mới' : 'Tạo hướng dẫn'}</Button>
  )

  return (
    <>
      {reading ? (
        <Reader
          doc={current}
          page={Math.max(1, Number(params.get('page')) || 1)}
          onPage={(n) => setParams({ doc: 'open', page: String(n) }, { replace: true })}
          onBack={() => setParams({}, { replace: true })}
        />
      ) : (
        <>
          <PageHeader
            title="Hướng dẫn"
            subtitle={`Tài liệu đang áp dụng · ${project.data_type || project.name}`}
            actions={editButton}
          />
          {!current ? (
            <Card>
              <p className="py-10 text-center text-sm text-[#6B6B6B]">Organization chưa có tài liệu hướng dẫn.</p>
            </Card>
          ) : (
            <Card bodyClassName="flex flex-wrap items-center gap-4 p-5">
              <span className="flex size-14 shrink-0 flex-col items-center justify-center rounded-xl bg-[#EAF2FD] text-[#1570EF]">
                <File06 className="size-5" />
                <span className="text-[10px] font-bold">DOC</span>
              </span>
              <div className="min-w-0 flex-1">
                <p className="text-lg font-semibold">{current.title}</p>
                <p className="text-sm text-[#6B6B6B]">
                  Phiên bản {current.version} · {sections(current).length} trang · cập nhật{' '}
                  {dayMonthTime(current.created_at)}
                  {current.created_by ? ` · ${current.created_by.full_name}` : ''}
                </p>
              </div>
              <Button
                variant="primary"
                icon={<File06 className="size-4" />}
                onClick={() => setParams({ doc: 'open' }, { replace: true })}>
                Mở tài liệu
              </Button>
            </Card>
          )}
        </>
      )}
      {editing && (
        <EditDialog
          current={current}
          onClose={() => setEditing(false)}
          onDone={() => {
            setEditing(false)
            setVersion((v) => v + 1)
          }}
        />
      )}
    </>
  )
}

interface Section {
  title: string
  lines: string[]
}

/** Tách nội dung thành từng trang theo đề mục "## " (không có thì theo "# "; không có đề mục → một trang). */
function sections(doc: Guideline): Section[] {
  const lines = doc.content.replace(/\r\n/g, '\n').split('\n')
  const marker = lines.some((l) => l.startsWith('## ')) ? '## ' : lines.some((l) => l.startsWith('# ')) ? '# ' : null
  if (!marker) return [{ title: doc.title, lines }]
  const result: Section[] = []
  for (const line of lines) {
    if (line.startsWith(marker)) result.push({ title: line.slice(marker.length).trim(), lines: [] })
    else if (result.length) result[result.length - 1].lines.push(line)
    else if (line.trim() && !line.startsWith('# ')) result.push({ title: 'Giới thiệu', lines: [line] })
  }
  return result
}

function Reader({
  doc,
  page,
  onPage,
  onBack,
}: {
  doc: Guideline
  page: number
  onPage: (n: number) => void
  onBack: () => void
}) {
  const pages = sections(doc)
  const index = Math.min(page, pages.length) - 1
  const section = pages[index]
  return (
    <>
      <button
        type="button"
        onClick={onBack}
        className="mb-3 inline-flex h-9 items-center gap-1.5 rounded-full border border-[#E3E2E3] bg-white px-4 text-sm hover:bg-[#F7F7F7]">
        <ChevronLeft className="size-4" />
        Hướng dẫn
      </button>
      <PageHeader title={doc.title} subtitle={`Phiên bản ${doc.version} · cập nhật ${dayMonthTime(doc.created_at)}`} />
      <div className="grid items-start gap-3 lg:grid-cols-[248px_minmax(0,1fr)]">
        <Card title="Mục lục tài liệu" bodyClassName="p-3">
          <ol className="space-y-1">
            {pages.map((s, i) => (
              <li key={i}>
                <button
                  type="button"
                  onClick={() => onPage(i + 1)}
                  className={cx(
                    'flex w-full gap-3 rounded-xl px-3 py-2.5 text-left text-sm',
                    i === index ? 'bg-[#EAF2FD] font-semibold text-[#1570EF]' : 'hover:bg-[#F7F7F7]',
                  )}>
                  <span className="w-4 shrink-0 text-[#6B6B6B]">{i + 1}</span>
                  {s.title}
                </button>
              </li>
            ))}
          </ol>
        </Card>
        <section className="rounded-2xl border border-[#ECEBEC] bg-[#F7F6F7]">
          <div className="flex items-center justify-between gap-3 border-b border-[#ECEBEC] px-4 py-3">
            <Button size="sm" disabled={index === 0} onClick={() => onPage(index)}>
              Trang trước
            </Button>
            <b className="text-sm">
              Trang {index + 1} / {pages.length}
            </b>
            <Button size="sm" disabled={index === pages.length - 1} onClick={() => onPage(index + 2)}>
              Trang sau
            </Button>
          </div>
          <article className="m-4 min-h-[60vh] rounded-xl border border-[#ECEBEC] bg-white px-8 py-7">
            <h2 className="border-b border-[#ECEBEC] pb-4 text-2xl font-bold">
              {String(index + 1).padStart(2, '0')} {section.title}
            </h2>
            <SectionBody lines={section.lines} />
            <p className="mt-8 text-right text-xs text-[#6B6B6B]">{index + 1}</p>
          </article>
        </section>
      </div>
    </>
  )
}

/** Hiển thị Markdown đơn giản: mục danh sách (- / 1.) thành các bước đánh số, "> " là ghi chú cuối trang, còn lại là đoạn văn. */
function SectionBody({ lines }: { lines: string[] }) {
  const blocks: ReactNode[] = []
  let step = 0
  lines.forEach((raw, i) => {
    const line = raw.trim()
    if (!line) return
    const item = line.match(/^(?:[-*]|\d+[.)])\s+(.*)$/)
    if (item) {
      step += 1
      const text = item[1].replace(/\*\*/g, '')
      const [title, ...rest] = text.split(/\s+[—–-]\s+|:\s+/)
      blocks.push(
        <div key={i} className="flex gap-3">
          <span className="mt-0.5 flex size-6 shrink-0 items-center justify-center rounded-full bg-[#EAF2FD] text-xs font-semibold text-[#1570EF]">
            {step}
          </span>
          <span>
            <b className="block">{rest.length ? title : text}</b>
            {rest.length > 0 && <span className="text-sm text-[#525252]">{rest.join(': ')}</span>}
          </span>
        </div>,
      )
    } else if (line.startsWith('> ')) {
      blocks.push(
        <p key={i} className="border-t border-[#ECEBEC] pt-4 text-sm text-[#525252]">
          {line.slice(2)}
        </p>,
      )
    } else if (line.startsWith('### ')) {
      blocks.push(
        <h3 key={i} className="pt-2 text-lg font-semibold">
          {line.slice(4)}
        </h3>,
      )
    } else {
      blocks.push(
        <p key={i} className="text-[15px] leading-relaxed text-[#3D3D3D]">
          {line.replace(/\*\*/g, '')}
        </p>,
      )
    }
  })
  if (blocks.length === 0) return <p className="mt-6 text-sm text-[#A3A3A3]">Trang này chưa có nội dung.</p>
  return <div className="mt-6 space-y-6">{blocks}</div>
}

function EditDialog({ current, onClose, onDone }: { current?: Guideline; onClose: () => void; onDone: () => void }) {
  const { projectId: orgId } = useProject()
  const [title, setTitle] = useState(current?.title ?? '')
  const [content, setContent] = useState(
    current?.content ?? '## Quy tắc chung\n- Tên quy tắc — mô tả ngắn\n\n## Ví dụ đúng / sai\n\n## Danh mục lỗi\n',
  )
  const [pending, setPending] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function save() {
    if (!title.trim() || !content.trim()) return setError('Nhập tiêu đề và nội dung.')
    setPending(true)
    try {
      await publishGuideline(orgId, { title: title.trim(), content })
      toast.success('Đã lưu phiên bản mới')
      onDone()
    } catch (e) {
      setError(getErrorMessage(e))
      setPending(false)
    }
  }

  return (
    <Modal
      title={current ? 'Soạn phiên bản mới' : 'Tạo hướng dẫn'}
      subtitle="Mỗi lần lưu tạo một phiên bản mới; phiên bản cũ được giữ lại."
      width="max-w-[760px]"
      onClose={onClose}
      footer={
        <>
          <CancelButton />
          <Button variant="primary" onClick={save} disabled={pending}>
            Lưu phiên bản
          </Button>
        </>
      }>
      <div className="space-y-4">
        <Field label="Tiêu đề">
          <Input value={title} onChange={(e) => setTitle(e.target.value)} />
        </Field>
        <Field
          label="Nội dung"
          hint={
            'Mỗi đề mục "## ..." là một trang; dòng "- Tiêu đề — mô tả" là một quy tắc đánh số; "> ..." là ghi chú cuối trang.'
          }>
          <textarea
            value={content}
            onChange={(e) => setContent(e.target.value)}
            rows={16}
            className="w-full rounded-xl border border-[#E3E2E3] px-3 py-2 font-mono text-sm outline-none focus:border-[#1570EF]"
          />
        </Field>
        {error && <Notice tone="pink">{error}</Notice>}
      </div>
    </Modal>
  )
}
