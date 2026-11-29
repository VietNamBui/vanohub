import { Plus, RefreshCw01 } from '@untitledui/icons'
import { useState, type ReactNode } from 'react'
import { getErrorMessage } from '../../shared/api/errors'
import { useAction } from '../../shared/hooks/useAction'
import { useRequest } from '../../shared/hooks/useRequest'
import { dayMonthTime, fromDateInput, toDateInput } from '../../shared/ui/format'
import {
  Badge, Button, CancelButton, Card, EmptyRow, ErrorBox, Field, Input, Loading, Modal, Notice, PageHeader, Person, Segmented, Select, Table, Td, Th, Toggle,
} from '../../shared/ui/primitives'
import { cx } from '../../utils/cx'
import { listDataProjects } from '../data/api'
import { listOrgMembers } from '../people/api'
import { PositionBadges } from '../people/components'
import {
  addMemberRole, getCvatStatus, getSettings, listCvatOutbox, listProjects, retryCvatOutbox, syncProjectWithCvat,
  updateProject, updateSettings,
} from '../projects/api'
import { useProject } from '../projects/projectContext'
import type { ProjectSettings } from '../projects/types'
import {
  createErrorRule, createOrganization, DATA_TYPES, deleteErrorRule, listErrorRules, remindCvatLink, setProjectOverride,
  updateErrorRule, type ErrorRule,
} from './api'
import { toast } from '../../shared/ui/toast'

/** Tải cấu hình + bản nháp; "Lưu thay đổi" gửi những trường đã sửa. */
function useSettingsDraft() {
  const { projectId: orgId, reload } = useProject()
  const { data, error, isLoading, retry } = useRequest(`settings:${orgId}`, () => getSettings(orgId))
  const [draft, setDraft] = useState<Partial<ProjectSettings>>({})
  const { run, pending } = useAction()
  const value = data ? { ...data, ...draft } : null
  const set = <K extends keyof ProjectSettings>(key: K, v: ProjectSettings[K]) => setDraft((d) => ({ ...d, [key]: v }))
  const save = async () => {
    if (!Object.keys(draft).length) return
    const ok = await run(() => updateSettings(orgId, draft), 'Đã lưu thay đổi')
    if (ok) {
      setDraft({})
      retry()
      if ('name' in draft || 'data_type' in draft) reload()
    }
  }
  return { value, set, save, pending, dirty: Object.keys(draft).length > 0, error, isLoading, retry }
}

function SaveButton({ onClick, pending, dirty }: { onClick: () => void; pending: boolean; dirty: boolean }) {
  return <Button variant="primary" onClick={onClick} disabled={pending || !dirty}>Lưu thay đổi</Button>
}

function NumberField({ label, unit, hint, value, onChange, min = 0, max }: {
  label: string; unit: string; hint?: string; value: number; onChange: (v: number) => void; min?: number; max?: number
}) {
  return (
    <Field label={<span className="font-normal">{label}</span>} hint={hint}>
      <span className="relative block">
        <Input type="number" min={min} max={max} value={value} onChange={(e) => onChange(Number(e.target.value))} className="bg-[#F4F3F4] pr-24" />
        <span className="pointer-events-none absolute right-3.5 top-1/2 -translate-y-1/2 text-sm text-[#6B6B6B]">{unit}</span>
      </span>
    </Field>
  )
}

function State({ error, isLoading, retry, children }: { error: unknown; isLoading: boolean; retry: () => void; children: ReactNode }) {
  if (isLoading) return <Loading />
  if (error != null) return <ErrorBox message={getErrorMessage(error)} onRetry={retry} />
  return <>{children}</>
}

// ------------------------------------------------------------------ Chung

export function GeneralPage() {
  const s = useSettingsDraft()
  const { projectId: orgId, project, reload } = useProject()
  const orgs = useRequest('orgs', listProjects)
  const [creating, setCreating] = useState(false)
  const [deadlineDraft, setDeadlineDraft] = useState<string | null>(null)
  const { run: runProjectSave, pending: savingProject } = useAction()
  const v = s.value
  const currentDeadline = toDateInput(project.deadline)
  const deadlineValue = deadlineDraft ?? currentDeadline
  const deadlineDirty = deadlineDraft !== null && deadlineDraft !== currentDeadline

  async function saveAll() {
    await s.save()
    if (deadlineDirty) {
      const updated = await runProjectSave(
        () => updateProject(orgId, { deadline: fromDateInput(deadlineValue) }),
        'Đã lưu hạn Organization',
      )
      if (updated) {
        setDeadlineDraft(null)
        reload()
      }
    }
  }

  return (
    <>
      <PageHeader title="Chung" actions={<SaveButton onClick={saveAll} pending={s.pending || savingProject} dirty={s.dirty || deadlineDirty} />} />
      <State {...s}>
        {v && (
          <div className="space-y-3">
            <div className="grid gap-3 xl:grid-cols-2">
              <Card title="Thông tin Organization">
                <div className="grid gap-4 sm:grid-cols-2">
                  <Field label={<span className="font-normal">Tên Organization</span>} hint="Đổi tên cả trên CVAT.">
                    <Input value={v.name} onChange={(e) => s.set('name', e.target.value)} className="bg-[#F4F3F4]" />
                  </Field>
                  <Field label={<span className="font-normal">Loại dữ liệu</span>}>
                    <Select value={v.data_type} onChange={(e) => s.set('data_type', e.target.value)} className="bg-[#F4F3F4]">
                      <option value="">Chọn loại dữ liệu</option>
                      {[...new Set([...DATA_TYPES, v.data_type].filter(Boolean))].map((t) => <option key={t}>{t}</option>)}
                    </Select>
                  </Field>
                  <Field label={<span className="font-normal">Hạn Organization</span>} hint="Hạn tổng thể cấp organization (DA03).">
                    <Input type="date" value={deadlineValue} onChange={(e) => setDeadlineDraft(e.target.value)} className="bg-[#F4F3F4]" />
                  </Field>
                  <Field label={<span className="font-normal">Mô tả</span>} className="sm:col-span-2">
                    <textarea value={v.description} onChange={(e) => s.set('description', e.target.value)} rows={3}
                              className="w-full rounded-xl border border-[#E3E2E3] bg-[#F4F3F4] p-3 text-sm outline-none focus:border-[#1570EF]" />
                  </Field>
                </div>
              </Card>
              <Card title="Organization quản lý" extra={<Button icon={<Plus className="size-4" />} onClick={() => setCreating(true)}>Tạo Organization</Button>}>
                <Table>
                  <thead><tr><Th>Tên</Th><Th>Loại dữ liệu</Th><Th className="text-right">Thành viên</Th></tr></thead>
                  <tbody>
                    {(orgs.data ?? []).filter((o) => o.my_roles.includes('project_manager')).map((o) => (
                      <tr key={o.id}>
                        <Td>{o.name} {o.id === orgId && <Badge tone="blue">Hiện tại</Badge>}</Td>
                        <Td>{o.data_type || '—'}</Td>
                        <Td className="text-right">{o.member_count}</Td>
                      </tr>
                    ))}
                  </tbody>
                </Table>
              </Card>
            </div>
            <Card title="Cổng chặn CVAT Issue">
              <div className="flex items-center justify-between gap-4">
                <div>
                  <p className="font-semibold text-[#141414]">Bật Submit &amp; Acceptance Gate theo CVAT Issue</p>
                  <p className="text-xs text-[#6B6B6B]">
                    Khi bật, issue mức nặng/nghiêm trọng chưa sửa sẽ chặn nộp QC1; issue chưa rõ và issue chưa xác nhận sẽ chặn QC1 Pass / QC2 / Bàn giao.
                  </p>
                </div>
                <Toggle
                  label="Bật cổng chặn CVAT Issue"
                  checked={Boolean(v.issue_gate_enabled)}
                  onChange={(on) => s.set('issue_gate_enabled', on)}
                />
              </div>
            </Card>
            <Card title="Thông báo cho PM">
              <Table>
                <thead><tr><Th>Sự kiện</Th><Th className="w-28 text-center">Trong app</Th><Th className="w-28 text-center">Email</Th></tr></thead>
                <tbody>
                  {Object.entries(v.notifications ?? {}).map(([key, pref]) => (
                    <tr key={key}>
                      <Td>{pref.label}</Td>
                      <Td className="text-center"><Toggle label={`${pref.label} trong app`} checked={pref.app}
                                                          onChange={(on) => s.set('notifications', { ...(v.notifications ?? {}), [key]: { ...pref, app: on } })} /></Td>
                      <Td className="text-center"><Toggle label={`${pref.label} qua email`} checked={pref.email}
                                                          onChange={(on) => s.set('notifications', { ...(v.notifications ?? {}), [key]: { ...pref, email: on } })} /></Td>
                    </tr>
                  ))}
                </tbody>
              </Table>
              <p className="mt-3 text-xs text-[#6B6B6B]">Email gửi cho PM có email, qua lệnh <code>python manage.py send_alert_emails</code> chạy định kỳ.</p>
            </Card>
          </div>
        )}
      </State>
      {creating && <CreateOrgDialog onClose={() => setCreating(false)} onDone={() => { setCreating(false); orgs.retry() }} />}
    </>
  )
}

function CreateOrgDialog({ onClose, onDone }: { onClose: () => void; onDone: () => void }) {
  const [name, setName] = useState('')
  const [dataType, setDataType] = useState('')
  const [description, setDescription] = useState('')
  const [pending, setPending] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [warning, setWarning] = useState<string | null>(null)

  async function submit() {
    if (!name.trim()) return setError('Nhập tên Organization.')
    setPending(true)
    setError(null)
    try {
      const result = await createOrganization({ name: name.trim(), data_type: dataType, description })
      if (result.warning) setWarning(result.warning)
      else { toast.success('Đã tạo organization', name.trim()); onDone() }
    } catch (e) {
      setError(getErrorMessage(e))
    } finally {
      setPending(false)
    }
  }

  return (
    <Modal title="Tạo Organization" onClose={warning ? onDone : onClose}
           footer={warning ? <Button variant="primary" onClick={onDone}>Đóng</Button>
             : <><CancelButton /><Button variant="primary" onClick={submit} disabled={pending}>Tạo Organization</Button></>}>
      {warning ? <Notice tone="orange">Đã tạo organization. {warning}</Notice> : (
        <div className="space-y-5">
          <Field label="Tên Organization"><Input value={name} onChange={(e) => setName(e.target.value)} placeholder="Nhập tên Organization" autoFocus /></Field>
          <Field label="Loại dữ liệu">
            <Select value={dataType} onChange={(e) => setDataType(e.target.value)}>
              <option value="">Chọn loại dữ liệu</option>
              {DATA_TYPES.map((t) => <option key={t}>{t}</option>)}
            </Select>
          </Field>
          <Field label="Mô tả">
            <textarea value={description} onChange={(e) => setDescription(e.target.value)} rows={3} placeholder="Nhập mô tả (không bắt buộc)"
                      className="w-full rounded-xl border border-[#E3E2E3] p-3 text-sm outline-none focus:border-[#1570EF]" />
          </Field>
          <p className="text-xs text-[#6B6B6B]">Organization được tạo trên CVAT; tài khoản CVAT đã liên kết của bạn được thêm làm Maintainer (= PM).</p>
          {error && <Notice tone="pink">{error}</Notice>}
        </div>
      )}
    </Modal>
  )
}

// ------------------------------------------------------------------ KPI & Ngưỡng

export function KpiPage() {
  const s = useSettingsDraft()
  const v = s.value
  return (
    <>
      <PageHeader title="KPI & Ngưỡng" actions={<SaveButton onClick={s.save} pending={s.pending} dirty={s.dirty} />} />
      <State {...s}>
        {v && (
          <div className="space-y-3">
            <Card title="KPI sản lượng">
              <div className="grid gap-4 md:grid-cols-3">
                <NumberField label="Anno" unit="object/ngày" value={v.kpi_annotation_target ?? 0} onChange={(n) => s.set('kpi_annotation_target', n)} />
                <NumberField label="QC1" unit="job/ngày" value={v.kpi_qc1_target ?? 0} onChange={(n) => s.set('kpi_qc1_target', n)} />
                <NumberField label="QC2" unit="job/ngày" value={v.kpi_qc2_target ?? 0} onChange={(n) => s.set('kpi_qc2_target', n)} />
              </div>
            </Card>
            <Card title="KPI chất lượng">
              <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-4">
                <NumberField label="FPY (First Pass Yield)" unit="%" max={100} hint="Job qua QC1 ngay lần đầu" value={v.kpi_fpy_target ?? 0} onChange={(n) => s.set('kpi_fpy_target', n)} />
                <NumberField label="Tỉ lệ trả về QC1" unit="%" max={100} hint="Tối đa số job QC1 trả về" value={v.kpi_qc1_return_max ?? 0} onChange={(n) => s.set('kpi_qc1_return_max', n)} />
                <NumberField label="Tỉ lệ đạt audit QC2" unit="%" max={100} hint="Tối thiểu số job đạt audit" value={v.kpi_qc2_pass_min ?? 0} onChange={(n) => s.set('kpi_qc2_pass_min', n)} />
                <NumberField label="QC1 bỏ sót" unit="%" max={100} hint="Tối đa lỗi QC2 phát hiện lại" value={v.kpi_qc1_miss_max ?? 0} onChange={(n) => s.set('kpi_qc1_miss_max', n)} />
              </div>
            </Card>
            <Card title="Ngưỡng tự động">
              <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-4">
                <NumberField label="Tự khoá Job quá hạn sau" unit="giờ" hint="Chỉ với task bật Tự khoá" value={v.auto_lock_after_hours ?? 0} onChange={(n) => s.set('auto_lock_after_hours', n)} />
                <NumberField label='Audit "Không đạt" khi tỉ lệ lỗi >' unit="%" max={100} value={v.audit_fail_error_rate ?? 0} onChange={(n) => s.set('audit_fail_error_rate', n)} />
                <NumberField label="Cảnh báo khi bị trả về ≥" unit="lần/job" min={1} value={v.max_rework_rounds} onChange={(n) => s.set('max_rework_rounds', n)} />
                <NumberField label="Quá tải khi giữ ≥" unit="job" min={1} value={v.overload_job_threshold ?? 1} onChange={(n) => s.set('overload_job_threshold', n)} />
              </div>
            </Card>
            <Card title="Giới hạn WIP &amp; Phân bổ tự động">
              <div className="grid gap-4 md:grid-cols-2">
                <NumberField
                  label="Giới hạn job Annotator đang giữ"
                  unit="job"
                  min={1}
                  max={50}
                  hint="Áp dụng khi nhận/giao/phân bổ tự động Annotator."
                  value={v.annotator_wip_limit ?? 3}
                  onChange={(n) => s.set('annotator_wip_limit', Math.max(1, Math.min(50, n || 1)))}
                />
                <Field
                  label={<span className="font-normal">Giới hạn job QC1 đang giữ</span>}
                  hint={`Đang áp dụng: ${v.effective_qc1_wip_limit ?? v.qc1_wip_limit ?? 2} job (để trống = dùng mặc định)`}
                >
                  <Input
                    type="number"
                    min={1}
                    max={50}
                    placeholder="Mặc định hệ thống"
                    value={v.qc1_wip_limit ?? ''}
                    onChange={(e) =>
                      s.set('qc1_wip_limit', e.target.value === '' ? null : Math.max(1, Math.min(50, Number(e.target.value))))
                    }
                    className="bg-[#F4F3F4]"
                  />
                </Field>
              </div>
              <div className="mt-4 divide-y divide-[#ECEBEC] border-t border-[#ECEBEC] pt-2">
                <div className="flex items-center justify-between gap-4 py-3">
                  <div>
                    <p className="text-sm font-semibold text-[#141414]">Tự phân bổ Annotator khi đồng bộ CVAT</p>
                    <p className="text-xs text-[#6B6B6B]">Job mới đồng bộ chưa có người làm sẽ tự chia theo tải và WIP.</p>
                  </div>
                  <Toggle
                    label="Tự phân bổ Annotator khi đồng bộ CVAT"
                    checked={Boolean(v.auto_assign_on_sync)}
                    onChange={(on) => s.set('auto_assign_on_sync', on)}
                  />
                </div>
                <div className="flex items-center justify-between gap-4 py-3">
                  <div>
                    <p className="text-sm font-semibold text-[#141414]">Tự phân bổ QC1 khi Annotator nộp job</p>
                    <p className="text-xs text-[#6B6B6B]">Job vừa chuyển sang Chờ QC1 và chưa có QC1 sẽ tự chọn reviewer hợp lệ (4-eyes).</p>
                  </div>
                  <Toggle
                    label="Tự phân bổ QC1 khi Annotator nộp job"
                    checked={Boolean(v.auto_assign_on_submit)}
                    onChange={(on) => s.set('auto_assign_on_submit', on)}
                  />
                </div>
              </div>
            </Card>
          </div>
        )}
      </State>
    </>
  )
}

// ------------------------------------------------------------------ Audit

export function AuditConfigPage() {
  const s = useSettingsDraft()
  const { projectId: orgId } = useProject()
  const projects = useRequest(`data-projects:${orgId}`, () => listDataProjects(orgId))
  const [overrides, setOverrides] = useState<Record<number, string>>({})
  const { run } = useAction()
  const v = s.value

  async function saveAll() {
    await s.save()
    for (const [id, raw] of Object.entries(overrides)) {
      const rate = raw === '' ? null : Number(raw)
      if (rate !== null && !(rate >= 10 && rate <= 100)) continue
      await run(() => setProjectOverride(orgId, Number(id), rate), 'Đã lưu % lấy mẫu')
    }
    if (Object.keys(overrides).length) { setOverrides({}); projects.retry() }
  }

  return (
    <>
      <PageHeader title="Audit" actions={<SaveButton onClick={saveAll} pending={s.pending} dirty={s.dirty || Object.keys(overrides).length > 0} />} />
      <State {...s}>
        {v && (
          <div className="grid gap-3 xl:grid-cols-2">
            <Card title="Lấy mẫu mặc định">
              <NumberField label="% frame mỗi Job" unit="%" min={10} max={100} hint="Cho phép lấy mẫu từ 10% đến 100% frame."
                           value={v.sampling_rate} onChange={(n) => s.set('sampling_rate', n)} />
              <p className="mt-4 border-t border-[#ECEBEC] pt-4 text-sm text-[#6B6B6B]">
                Frame mẫu được chọn ngẫu nhiên trong mỗi job (cố định theo job và vòng sửa). Audit phạm vi Task giao mọi job của task cho QC2 phụ trách.
              </p>
            </Card>
            <Card title="Ghi đè theo Project">
              <Table>
                <thead><tr><Th>Project</Th><Th>Tỷ lệ riêng</Th><Th>Áp dụng</Th></tr></thead>
                <tbody>
                  {(projects.data ?? []).map((p) => {
                    const raw = overrides[p.id] ?? (p.sampling_rate_override === null ? '' : String(p.sampling_rate_override))
                    return (
                      <tr key={p.id}>
                        <Td>{p.name}</Td>
                        <Td>
                          <span className="relative inline-block w-24">
                            <Input type="number" min={10} max={100} value={raw} placeholder="—" className="h-9 bg-[#F4F3F4] pr-7"
                                   onChange={(e) => setOverrides({ ...overrides, [p.id]: e.target.value })} />
                            <span className="absolute right-2.5 top-1/2 -translate-y-1/2 text-xs text-[#6B6B6B]">%</span>
                          </span>
                        </Td>
                        <Td>{raw ? <Badge tone="blue">Ghi đè</Badge> : <span className="text-sm">Mặc định {v.sampling_rate}%</span>}</Td>
                      </tr>
                    )
                  })}
                </tbody>
              </Table>
            </Card>
          </div>
        )}
      </State>
    </>
  )
}

// ------------------------------------------------------------------ Danh mục lỗi

const SEVERITY: Record<ErrorRule['severity'], { label: string; tone: 'pink' | 'orange' | 'gray' }> = {
  critical: { label: 'Nghiêm trọng', tone: 'pink' },
  major: { label: 'Nặng', tone: 'orange' },
  minor: { label: 'Nhẹ', tone: 'gray' },
}

export function ErrorRulesPage() {
  const { projectId: orgId } = useProject()
  const { data, error, isLoading, retry } = useRequest(`error-rules:${orgId}`, () => listErrorRules(orgId))
  const [adding, setAdding] = useState(false)
  const { run } = useAction()

  return (
    <>
      <PageHeader title="Danh mục lỗi" />
      <Card title="Quy tắc xử lý lỗi" extra={<Button icon={<Plus className="size-4" />} onClick={() => setAdding(true)}>Thêm lỗi</Button>}>
        <State error={error} isLoading={isLoading} retry={retry}>
          <Table>
            <thead><tr><Th>Tên lỗi</Th><Th>Mức độ</Th><Th className="text-center">Trọng số điểm</Th><Th className="text-center">Tự trả về</Th><Th /></tr></thead>
            <tbody>
              {(data ?? []).length === 0 && <EmptyRow colSpan={5}>Chưa có loại lỗi. QC1 / QC2 cần danh mục lỗi để ghi lỗi khi trả về.</EmptyRow>}
              {(data ?? []).map((rule) => (
                <tr key={rule.id}>
                  <Td>{rule.name}{rule.description && <span className="block text-xs text-[#6B6B6B]">{rule.description}</span>}</Td>
                  <Td><Badge tone={SEVERITY[rule.severity].tone}>{SEVERITY[rule.severity].label}</Badge></Td>
                  <Td className="text-center">{rule.weight}</Td>
                  <Td className="text-center">
                    <Toggle label="Tự trả về" checked={rule.auto_return}
                            onChange={async (on) => { await run(() => updateErrorRule(orgId, rule.id, { auto_return: on })); retry() }} />
                  </Td>
                  <Td className="text-right">
                    <Button size="sm" variant="danger" onClick={async () => {
                      if (!window.confirm(`Xoá loại lỗi "${rule.name}"? Lỗi đã ghi trước đây vẫn được giữ.`)) return
                      await run(() => deleteErrorRule(orgId, rule.id), 'Đã xoá'); retry()
                    }}>Xoá</Button>
                  </Td>
                </tr>
              ))}
            </tbody>
          </Table>
        </State>
      </Card>
      {adding && <AddErrorDialog onClose={() => setAdding(false)} onDone={() => { setAdding(false); retry() }} />}
    </>
  )
}

function AddErrorDialog({ onClose, onDone }: { onClose: () => void; onDone: () => void }) {
  const { projectId: orgId } = useProject()
  const [name, setName] = useState('')
  const [severity, setSeverity] = useState<ErrorRule['severity'] | ''>('')
  const [weight, setWeight] = useState(1)
  const [autoReturn, setAutoReturn] = useState(false)
  const [description, setDescription] = useState('')
  const [pending, setPending] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function submit() {
    if (!name.trim()) return setError('Nhập tên lỗi.')
    if (!severity) return setError('Chọn mức độ.')
    setPending(true)
    setError(null)
    try {
      await createErrorRule(orgId, { name: name.trim(), severity, weight, auto_return: autoReturn, description, applies_to: 'both' })
      toast.success('Đã thêm danh mục lỗi', name.trim())
      onDone()
    } catch (e) {
      setError(getErrorMessage(e))
    } finally {
      setPending(false)
    }
  }

  return (
    <Modal title="Thêm lỗi" onClose={onClose} width="max-w-[520px]"
           footer={<><CancelButton /><Button variant="primary" onClick={submit} disabled={pending}>Thêm lỗi</Button></>}>
      <div className="space-y-5">
        <Field label={<span className="font-normal">Tên lỗi</span>}><Input value={name} onChange={(e) => setName(e.target.value)} placeholder="Nhập tên lỗi" autoFocus /></Field>
        <div className="grid grid-cols-2 gap-4">
          <Field label={<span className="font-normal">Mức độ</span>}>
            <Select value={severity} onChange={(e) => setSeverity(e.target.value as ErrorRule['severity'])}>
              <option value="">Chọn mức độ</option>
              {(Object.keys(SEVERITY) as ErrorRule['severity'][]).map((k) => <option key={k} value={k}>{SEVERITY[k].label}</option>)}
            </Select>
          </Field>
          <NumberField label="Trọng số điểm" unit="điểm" min={0} value={weight} onChange={setWeight} />
        </div>
        <div className="flex items-center justify-between"><span>Tự trả về</span><Toggle label="Tự trả về" checked={autoReturn} onChange={setAutoReturn} /></div>
        <Field label={<span className="font-normal">Mô tả ngắn</span>}>
          <textarea value={description} onChange={(e) => setDescription(e.target.value)} rows={3} placeholder="Nhập mô tả (không bắt buộc)"
                    className="w-full rounded-xl border border-[#E3E2E3] p-3 text-sm outline-none focus:border-[#1570EF]" />
        </Field>
        {error && <Notice tone="pink">{error}</Notice>}
      </div>
    </Modal>
  )
}

// ------------------------------------------------------------------ Tích hợp CVAT

export function CvatIntegrationPage() {
  const { projectId: orgId } = useProject()
  const cvat = useRequest('cvat-status', getCvatStatus)
  const settings = useRequest(`settings:${orgId}`, () => getSettings(orgId))
  const members = useRequest(`org-members:${orgId}`, () => listOrgMembers(orgId))
  const outbox = useRequest(`cvat-outbox:${orgId}`, () => listCvatOutbox(orgId))
  const [filter, setFilter] = useState<'all' | 'unlinked'>('all')
  const { run, pending } = useAction()
  const rows = (members.data ?? []).filter((m) => filter === 'all' || !m.cvat_linked)
  const linked = (members.data ?? []).filter((m) => m.cvat_linked).length

  async function resync() {
    await run(() => syncProjectWithCvat(orgId, true), 'Đã đồng bộ với CVAT')
    settings.retry()
    members.retry()
    outbox.retry()
  }

  async function handleRetryOutbox() {
    const res = await run(() => retryCvatOutbox(orgId), 'Đã kích hoạt đẩy lại assignee CVAT')
    if (res) outbox.retry()
  }

  return (
    <>
      <PageHeader title="Tích hợp CVAT" />
      <div className="space-y-3">
        <Card title={<h2 className="flex items-center gap-2 text-lg font-semibold">Máy chủ CVAT
          {cvat.data && (cvat.data.connected ? <Badge tone="green" dot>Đã kết nối</Badge> : <Badge tone="pink" dot>Mất kết nối</Badge>)}</h2>}
              extra={<Button icon={<RefreshCw01 className={cx('size-4', pending && 'animate-spin')} />} onClick={resync} disabled={pending}>Đồng bộ lại</Button>}>
            <div className="grid gap-4 sm:grid-cols-3">
            <div><p className="text-sm text-[#6B6B6B]">Địa chỉ máy chủ</p><p>{cvat.data?.url || '—'}</p></div>
            <div><p className="text-sm text-[#6B6B6B]">Phiên bản</p><p>{cvat.data?.version ?? cvat.data?.detail ?? '—'}</p></div>
            <div><p className="text-sm text-[#6B6B6B]">Đồng bộ lần cuối</p><p>{dayMonthTime(settings.data?.cvat_synced_at)}</p></div>
          </div>
        </Card>
        <Card
          title={
            <span className="flex items-center gap-2">
              Hàng đợi đẩy Assignee CVAT (Outbox)
              {outbox.data && outbox.data.dead_count > 0 && (
                <Badge tone="pink">{outbox.data.dead_count} lỗi chết</Badge>
              )}
              {outbox.data && outbox.data.pending_count > 0 && (
                <Badge tone="orange">{outbox.data.pending_count} đang chờ</Badge>
              )}
            </span>
          }
          extra={
            <Button
              icon={<RefreshCw01 className="size-4" />}
              onClick={handleRetryOutbox}
              disabled={pending || (outbox.data?.dead_count ?? 0) === 0}
            >
              Thử đẩy lại
            </Button>
          }
        >
          <State error={outbox.error} isLoading={outbox.isLoading} retry={outbox.retry}>
            {!outbox.data?.items.length ? (
              <p className="text-sm text-[#6B6B6B]">Không có mục outbox nào đang chờ hoặc lỗi.</p>
            ) : (
              <Table>
                <thead>
                  <tr>
                    <Th>Job</Th>
                    <Th>CVAT Job</Th>
                    <Th>Người phụ trách</Th>
                    <Th>Trạng thái</Th>
                    <Th>Số lần thử</Th>
                    <Th>Lỗi gần nhất</Th>
                  </tr>
                </thead>
                <tbody>
                  {outbox.data.items.map((item) => (
                    <tr key={item.id}>
                      <Td className="font-medium">{item.job_name}</Td>
                      <Td>#{item.cvat_job_id}</Td>
                      <Td>{item.target_holder?.full_name ?? 'Bỏ gán'}</Td>
                      <Td>
                        <Badge tone={item.status === 'dead' ? 'pink' : item.status === 'pending' ? 'orange' : 'blue'}>
                          {item.status}
                        </Badge>
                      </Td>
                      <Td>{item.attempts}</Td>
                      <Td className="max-w-72 truncate text-xs text-[#6B6B6B]">
                        <span title={item.last_error || undefined}>{item.last_error || '—'}</span>
                      </Td>
                    </tr>
                  ))}
                </tbody>
              </Table>
            )}
          </State>
        </Card>
        <Card title="Liên kết tài khoản thành viên"
              extra={<><Segmented<'all' | 'unlinked'> value={filter} onChange={setFilter} options={[{ value: 'all', label: 'Tất cả' }, { value: 'unlinked', label: 'Chưa liên kết' }]} />
                <Badge tone="blue">{linked}/{members.data?.length ?? 0} đã liên kết</Badge></>}>
          <State error={members.error} isLoading={members.isLoading} retry={members.retry}>
            <Table>
              <thead><tr><Th>Thành viên</Th><Th>Vai trò</Th><Th>CVAT</Th><Th>Team</Th><Th /></tr></thead>
              <tbody>
                {rows.map((m) => {
                  const missing = (['annotator', 'qc1', 'qc2'] as const).filter((r) => !m.roles.includes(r))
                  return (
                    <tr key={m.user.id}>
                      <Td><Person name={m.user.full_name} sub={`@${m.user.username}`} size="sm" /></Td>
                      <Td>
                        <span className="flex items-center gap-1.5">
                          <PositionBadges roles={m.direct_roles} />
                          {missing.length > 0 && !m.direct_roles.includes('project_manager') && (
                            <select aria-label="Thêm vai trò" value="" className="h-6 w-6 cursor-pointer appearance-none rounded-md border border-[#E3E2E3] bg-white text-center text-sm"
                                    onChange={async (e) => { await run(() => addMemberRole(orgId, m.user.id, e.target.value as 'qc1'), 'Đã thêm vai trò'); members.retry() }}>
                              <option value="">+</option>
                              {missing.map((r) => <option key={r} value={r}>{r === 'annotator' ? 'Anno' : r.toUpperCase()}</option>)}
                            </select>
                          )}
                        </span>
                      </Td>
                      <Td>
                        {m.cvat_linked ? <><Badge tone="green">Đã liên kết</Badge><span className="block text-xs text-[#6B6B6B]">{m.cvat_username}</span></>
                          : <Badge tone="gray">Chưa liên kết</Badge>}
                      </Td>
                      <Td>{m.team?.name ?? '—'}</Td>
                      <Td className="text-right">
                        {!m.cvat_linked && (
                          <Button size="sm" onClick={async () => {
                            const r = await run(() => remindCvatLink(orgId, m.user.id))
                            if (r) window.alert(`Đã gửi email nhắc tới ${r.sent_to}.`)
                          }}>Nhắc liên kết</Button>
                        )}
                      </Td>
                    </tr>
                  )
                })}
              </tbody>
            </Table>
          </State>
        </Card>
      </div>
    </>
  )
}
