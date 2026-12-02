import { Download01, Eye, File06, Image01, LinkExternal01, Trash01, UploadCloud02 } from '@untitledui/icons'
import { useEffect, useRef, useState } from 'react'
import { useSearchParams } from 'react-router'
import { getErrorMessage } from '../../shared/api/errors'
import { useAction } from '../../shared/hooks/useAction'
import { useRequest } from '../../shared/hooks/useRequest'
import { dayMonthTime } from '../../shared/ui/format'
import { Button, Card, ErrorBox, Loading, Notice, PageHeader } from '../../shared/ui/primitives'
import { toast } from '../../shared/ui/toast'
import { cx } from '../../utils/cx'
import { useProject } from '../projects/projectContext'
import {
  deleteGuideFile,
  fetchGuideFile,
  getProjectGuide,
  listGuideProjects,
  uploadGuideFile,
  type GuideFile,
  type GuideList,
} from './api'

/**
 * Guideline theo Project, đồng bộ hai chiều với "Guide" của project trên CVAT (CVAT là nơi lưu):
 * PM (Chất lượng › Guidelines) xem mọi project, tải file lên / xoá; Anno / QC (Hướng dẫn) chỉ xem guideline
 * của project có job của mình. File chỉ nhận PDF và ảnh (giới hạn của CVAT).
 */
export default function ProjectGuidesPage() {
  const { projectId: orgId } = useProject()
  const [params, setParams] = useSearchParams()
  const list = useRequest(`guide-projects:${orgId}`, () => listGuideProjects(orgId))
  const projects = list.data?.projects ?? []
  const selectedId = Number(params.get('project')) || projects[0]?.id || null
  const canUpload = Boolean(list.data?.can_upload)

  return (
    <>
      <PageHeader
        title={canUpload ? 'Guidelines' : 'Hướng dẫn'}
        subtitle="Guideline của từng project — đồng bộ với mục Guide của project trên CVAT."
      />
      {list.isLoading && <Loading />}
      {list.error != null && <ErrorBox message={getErrorMessage(list.error)} onRetry={list.retry} />}
      {list.data && projects.length === 0 && (
        <Card bodyClassName="p-10 text-center text-sm text-[#6B6B6B]">
          {canUpload
            ? 'Organization chưa có project. Đồng bộ dữ liệu CVAT ở Dữ liệu › Project trước.'
            : 'Bạn chưa được giao job ở project nào nên chưa có guideline để xem.'}
        </Card>
      )}
      {list.data && projects.length > 0 && (
        <div className="grid gap-4 lg:grid-cols-[260px_minmax(0,1fr)]">
          <Card bodyClassName="p-2">
            <p className="px-3 pb-1 pt-2 text-xs font-semibold uppercase text-[#A3A3A3]">Project</p>
            {projects.map((proj) => (
              <button
                key={proj.id}
                type="button"
                onClick={() => setParams({ project: String(proj.id) }, { replace: true })}
                className={cx(
                  'flex w-full items-center gap-2.5 rounded-xl px-3 py-2.5 text-left text-sm transition-colors',
                  proj.id === selectedId ? 'bg-[#EAF2FD] font-semibold text-[#1570EF]' : 'hover:bg-[#F7F7F7]',
                )}>
                <File06 className="size-4 shrink-0" />
                <span className="truncate">{proj.name}</span>
              </button>
            ))}
          </Card>
          {selectedId && <GuidePanel key={selectedId} datasetId={selectedId} list={list.data} />}
        </div>
      )}
    </>
  )
}

function GuidePanel({ datasetId, list }: { datasetId: number; list: GuideList }) {
  const { projectId: orgId } = useProject()
  const guide = useRequest(`project-guide:${orgId}:${datasetId}`, () => getProjectGuide(orgId, datasetId))
  const { run, pending } = useAction()
  const input = useRef<HTMLInputElement>(null)
  const data = guide.data

  async function upload(file: File) {
    if (!list.types.includes(file.type)) {
      toast.error('Định dạng không hỗ trợ', 'CVAT chỉ nhận file PDF hoặc ảnh JPG, PNG, WEBP, GIF.')
      return
    }
    if (file.size > list.max_mb * 1024 * 1024) {
      toast.error('File quá lớn', `Mỗi file tối đa ${list.max_mb} MB.`)
      return
    }
    const done = await run(() => uploadGuideFile(orgId, datasetId, file), `Đã tải lên ${file.name}`)
    if (done) guide.retry()
  }

  async function remove(file: GuideFile) {
    if (!window.confirm(`Xoá "${file.name}" khỏi guideline? File cũng bị xoá trên CVAT.`)) return
    const done = await run(() => deleteGuideFile(orgId, datasetId, file.uuid), 'Đã xoá file')
    if (done !== undefined) guide.retry()
  }

  return (
    <Card bodyClassName="p-5">
      {guide.isLoading && <Loading />}
      {guide.error != null && <ErrorBox message={getErrorMessage(guide.error)} onRetry={guide.retry} />}
      {data && (
        <>
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div>
              <h2 className="text-lg font-semibold">{data.name}</h2>
              <p className="mt-0.5 text-sm text-[#6B6B6B]">
                {data.files.length} file
                {data.updated_at ? ` · cập nhật ${dayMonthTime(data.updated_at)}` : ''}
              </p>
            </div>
            <div className="flex items-center gap-2">
              {data.cvat_url && (
                <a
                  href={data.cvat_url}
                  target="_blank"
                  rel="noreferrer"
                  className="flex h-10 items-center gap-1.5 rounded-full border border-[#E3E2E3] px-4 text-sm font-semibold text-[#141414]! hover:bg-[#F7F7F7]">
                  <LinkExternal01 className="size-4" /> Mở trên CVAT
                </a>
              )}
              {list.can_upload && (
                <>
                  <input
                    ref={input}
                    type="file"
                    hidden
                    accept={list.types.join(',')}
                    onChange={(e) => {
                      const file = e.target.files?.[0]
                      e.target.value = ''
                      if (file) void upload(file)
                    }}
                  />
                  <Button
                    variant="primary"
                    icon={<UploadCloud02 className="size-4" />}
                    disabled={pending}
                    onClick={() => input.current?.click()}>
                    {pending ? 'Đang tải…' : 'Tải guideline lên'}
                  </Button>
                </>
              )}
            </div>
          </div>
          {list.can_upload && (
            <div className="mt-3">
              <Notice>
                PDF hoặc ảnh (JPG, PNG, WEBP, GIF), tối đa {list.max_mb} MB / file. File tải lên ở đây có ngay trong
                Guide của project trên CVAT, và ngược lại.
              </Notice>
            </div>
          )}
          {data.files.length === 0 && !data.text && (
            <p className="py-12 text-center text-sm text-[#6B6B6B]">
              Project chưa có guideline{list.can_upload ? '. Bấm "Tải guideline lên" để thêm.' : '.'}
            </p>
          )}
          {data.files.length > 0 && (
            <div className="mt-4 grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
              {data.files.map((file) => (
                <FileCard
                  key={file.uuid}
                  file={file}
                  datasetId={datasetId}
                  onRemove={list.can_upload ? () => void remove(file) : undefined}
                />
              ))}
            </div>
          )}
          {data.text && (
            <div className="mt-5">
              <h3 className="mb-2 text-sm font-semibold text-[#3D3D3D]">Nội dung trên CVAT</h3>
              <div className="whitespace-pre-wrap rounded-xl bg-[#F7F7F7] p-4 text-sm leading-6 text-[#141414]">
                {data.text}
              </div>
            </div>
          )}
        </>
      )}
    </Card>
  )
}

/** Thẻ một file: ảnh có ảnh thu nhỏ, PDF có biểu tượng; Xem (tab mới) / Tải về / Xoá (PM). */
function FileCard({ file, datasetId, onRemove }: { file: GuideFile; datasetId: number; onRemove?: () => void }) {
  const { projectId: orgId } = useProject()
  const [thumb, setThumb] = useState<string | null>(null)

  useEffect(() => {
    if (file.kind !== 'image') return
    let url: string | null = null
    let alive = true
    fetchGuideFile(orgId, datasetId, file.uuid)
      .then((blob) => {
        if (!alive) return
        url = URL.createObjectURL(blob)
        setThumb(url)
      })
      .catch(() => undefined)
    return () => {
      alive = false
      if (url) URL.revokeObjectURL(url)
    }
  }, [orgId, datasetId, file.uuid, file.kind])

  async function open(download: boolean) {
    // Mở tab trước (trong lúc bấm) để trình duyệt không chặn cửa sổ bật lên, rồi mới gán nội dung.
    const tab = download ? null : window.open('', '_blank')
    try {
      const url = URL.createObjectURL(await fetchGuideFile(orgId, datasetId, file.uuid))
      if (tab) tab.location.href = url
      else {
        const a = document.createElement('a')
        a.href = url
        a.download = file.name
        a.click()
      }
      setTimeout(() => URL.revokeObjectURL(url), 60_000)
    } catch (error) {
      tab?.close()
      toast.error('Không mở được file', getErrorMessage(error))
    }
  }

  return (
    <div className="flex flex-col overflow-hidden rounded-2xl border border-[#ECEBEC]">
      <div className="flex h-32 items-center justify-center bg-[#F7F7F7]">
        {file.kind === 'image' && thumb ? (
          <img src={thumb} alt={file.name} className="h-full w-full object-cover" />
        ) : file.kind === 'image' ? (
          <Image01 className="size-8 text-[#A3A3A3]" />
        ) : (
          <span className="flex size-14 items-center justify-center rounded-xl bg-[#FDEAEA] text-sm font-bold text-[#D92D20]">
            PDF
          </span>
        )}
      </div>
      <div className="flex items-center gap-1 px-3 py-2.5">
        <span className="min-w-0 flex-1 truncate text-sm font-semibold" title={file.name}>
          {file.name}
        </span>
        <IconButton label="Xem" onClick={() => void open(false)}>
          <Eye className="size-4" />
        </IconButton>
        <IconButton label="Tải về" onClick={() => void open(true)}>
          <Download01 className="size-4" />
        </IconButton>
        {onRemove && (
          <IconButton label="Xoá" danger onClick={onRemove}>
            <Trash01 className="size-4" />
          </IconButton>
        )}
      </div>
    </div>
  )
}

function IconButton({
  label,
  onClick,
  danger = false,
  children,
}: {
  label: string
  onClick: () => void
  danger?: boolean
  children: React.ReactNode
}) {
  return (
    <button
      type="button"
      aria-label={label}
      title={label}
      onClick={onClick}
      className={cx(
        'flex size-8 shrink-0 items-center justify-center rounded-full text-[#525252] transition-colors',
        danger ? 'hover:bg-[#FDEAF4] hover:text-[#C11574]' : 'hover:bg-[#EAF2FD] hover:text-[#1570EF]',
      )}>
      {children}
    </button>
  )
}
