import { Edit05, Plus, SearchLg, ShieldTick } from '@untitledui/icons'
import { useState } from 'react'
import { useSearchParams } from 'react-router'
import MemberDrawer from '../MemberDrawer'
import MemberPasswordCell from '../../teams/components/MemberPasswordCell'
import { getErrorMessage } from '../../../shared/api/errors'
import { useRequest } from '../../../shared/hooks/useRequest'
import { CAPABILITY_LABELS, type Capability } from '../../../shared/types/capabilities'
import { ROLE_ORDER, ROLE_SHORT_LABELS } from '../../../shared/types/roles'
import { formatNumber } from '../../../shared/ui/format'
import {
  Button, Card, Drawer, EmptyRow, ErrorBox, Input, Loading, PageHeader, Person, Progress, Segmented, Table, Td, Th,
} from '../../../shared/ui/primitives'
import { getPermissionMatrix } from '../../projects/api'
import { useProject } from '../../projects/projectContext'
import { listOrgMembers } from '../api'
import { MemberStatusDot, PositionBadges } from '../components'
import { AddMemberDialog, ChangePositionDialog, OffboardMemberDialog, RemoveMemberDialog } from '../dialogs'
import type { OrgMember } from '../types'

type Filter = 'all' | 'annotator' | 'qc1' | 'qc2'

/** Nhân sự › Nhân sự tổ chức — mọi người trong organization: team, vị trí, trạng thái, job đang giữ, sản lượng hôm nay. */
export default function MembersPage() {
  const { projectId: orgId, can } = useProject()
  const [params, setParams] = useSearchParams()
  const { data, error, isLoading, retry } = useRequest(`org-members:${orgId}`, () => listOrgMembers(orgId))
  const [filter, setFilter] = useState<Filter>('all')
  const focusUser = params.get('user') ? Number(params.get('user')) : null
  const [searching, setSearching] = useState(false)
  const [term, setTerm] = useState('')
  const [matrixOpen, setMatrixOpen] = useState(false)
  const [dialog, setDialog] = useState<{ kind: 'add' } | { kind: 'position' | 'remove' | 'offboard'; member: OrgMember } | null>(null)
  const canManage = can('manage_team')

  const members = (data ?? [])
    .filter((m) => filter === 'all' || m.direct_roles.includes(filter) || (filter === 'qc2' && m.roles.includes('qc2')))
    .filter((m) => {
      const q = term.trim().toLowerCase()
      return !q || m.user.full_name.toLowerCase().includes(q) || m.user.username.toLowerCase().includes(q)
    })
  const done = () => {
    const clearUser = dialog?.kind === 'remove' || dialog?.kind === 'offboard'
    setDialog(null)
    retry()
    if (clearUser) setParams({}, { replace: true })
  }

  return (
    <>
      <PageHeader
        title="Nhân sự tổ chức"
        actions={<>
          {searching
            ? <Input autoFocus className="h-10 w-56 rounded-full" placeholder="Tìm tên, tài khoản…" value={term}
                     onChange={(e) => setTerm(e.target.value)} onBlur={() => !term && setSearching(false)} />
            : <button type="button" aria-label="Tìm nhân sự" onClick={() => setSearching(true)}
                      className="flex size-10 items-center justify-center rounded-full border border-[#ECEBEC] bg-white hover:bg-[#F7F7F7]">
                <SearchLg className="size-4" />
              </button>}
          <Button icon={<ShieldTick className="size-4" />} onClick={() => setMatrixOpen(true)}>Phân quyền (RBAC)</Button>
          {canManage && <Button variant="primary" icon={<Plus className="size-4" />} onClick={() => setDialog({ kind: 'add' })}>Thêm nhân sự</Button>}
        </>}
      />
      <div className="mb-4">
        <Segmented<Filter> value={filter} onChange={setFilter}
                           options={[{ value: 'all', label: 'Tất cả' }, { value: 'annotator', label: 'Anno' }, { value: 'qc1', label: 'QC1' }, { value: 'qc2', label: 'QC2' }]} />
      </div>
      <Card bodyClassName="p-5">
        {isLoading && <Loading />}
        {error != null && <ErrorBox message={getErrorMessage(error)} onRetry={retry} />}
        {data && (
          <Table>
            <thead>
              <tr><Th>Nhân sự</Th><Th>Tài khoản</Th><Th>Mật khẩu</Th><Th>Team</Th><Th>Vị trí</Th><Th>Trạng thái</Th><Th>Job đang giữ</Th><Th className="w-[22%]">Sản lượng hôm nay</Th><Th /></tr>
            </thead>
            <tbody>
              {members.length === 0 && <EmptyRow colSpan={9}>Không có nhân sự.</EmptyRow>}
              {members.map((m) => (
                <tr key={m.user.id} className="cursor-pointer hover:bg-[#FAFAFA]" onClick={() => setParams({ user: String(m.user.id) }, { replace: true })}>
                  <Td><Person name={m.user.full_name} sub={m.email || undefined} /></Td>
                  <Td className="font-mono text-sm">{m.user.username}</Td>
                  <Td>{canManage
                    ? <MemberPasswordCell projectId={orgId} member={m} canReset={!m.direct_roles.includes('project_manager')} />
                    : <span className="text-[#A3A3A3]">—</span>}</Td>
                  <Td>{m.team?.name ?? <span className="text-[#A3A3A3]">—</span>}</Td>
                  <Td><PositionBadges roles={m.direct_roles} /></Td>
                  <Td><MemberStatusDot status={m.status} /></Td>
                  <Td>{m.held.total}</Td>
                  <Td>
                    <div className="text-sm">
                      {m.kpi.target != null
                        ? `${formatNumber(m.kpi.value)}/${formatNumber(m.kpi.target)} ${m.kpi.unit === 'object' ? 'object' : 'job'}`
                        : `${formatNumber(m.kpi.value)} ${m.kpi.unit === 'object' ? 'object' : 'job'}`}
                    </div>
                    {m.kpi.percent != null ? (
                      <Progress className="mt-1.5 max-w-[150px]" value={m.kpi.percent} tone={m.kpi.percent >= 100 ? 'green' : 'blue'} />
                    ) : (
                      <div className="mt-1 text-xs text-[#6B6B6B]">Chưa đặt chỉ tiêu</div>
                    )}
                  </Td>
                  <Td className="w-10">
                    {canManage && (
                      <button type="button" aria-label={`Sửa ${m.user.full_name}`} title="Sửa nhân sự"
                              onClick={(e) => { e.stopPropagation(); setDialog({ kind: 'position', member: m }) }}
                              className="inline-flex size-9 items-center justify-center rounded-full border border-[#E3E2E3] text-[#3D3D3D] hover:border-[#1570EF] hover:bg-[#EAF2FD] hover:text-[#1570EF]">
                        <Edit05 className="size-4" />
                      </button>
                    )}
                  </Td>
                </tr>
              ))}
            </tbody>
          </Table>
        )}
      </Card>
      {focusUser && !dialog && (
        <MemberDrawer userId={focusUser} onClose={() => setParams({}, { replace: true })}
                      onChangePosition={(member) => setDialog({ kind: 'position', member })}
                      onRemove={(member) => setDialog({ kind: 'remove', member })}
                      onOffboard={canManage ? (member) => setDialog({ kind: 'offboard', member }) : undefined} />
      )}
      {matrixOpen && <PermissionMatrixDrawer projectId={orgId} onClose={() => setMatrixOpen(false)} />}
      {dialog?.kind === 'add' && <AddMemberDialog onClose={() => setDialog(null)} onDone={done} />}
      {dialog?.kind === 'position' && (
        <ChangePositionDialog member={dialog.member} onClose={() => setDialog(null)} onDone={done}
                              onRemove={() => setDialog({ kind: 'remove', member: dialog.member })}
                              onOffboard={canManage ? () => setDialog({ kind: 'offboard', member: dialog.member }) : undefined} />
      )}
      {dialog?.kind === 'remove' && <RemoveMemberDialog members={[dialog.member]} onClose={() => setDialog(null)} onDone={done} />}
      {dialog?.kind === 'offboard' && <OffboardMemberDialog member={dialog.member} onClose={() => setDialog(null)} onDone={done} />}
    </>
  )
}

function PermissionMatrixDrawer({ projectId, onClose }: { projectId: number; onClose: () => void }) {
  const { data, error, isLoading, retry } = useRequest(`permission-matrix:${projectId}`, () =>
    getPermissionMatrix(projectId),
  )
  const entries = data ? (Object.entries(data.capabilities) as [Capability, string[]][]) : []

  return (
    <Drawer title="Ma trận phân quyền (RBAC)" subtitle="PM mặc định kế thừa toàn bộ quyền của QC2 Auditor." onClose={onClose}>
      <div className="space-y-4 p-6">
        {isLoading && <Loading />}
        {error != null && <ErrorBox message={getErrorMessage(error)} onRetry={retry} />}
        {data && (
          <Table>
            <thead>
              <tr>
                <Th>Quyền hạn</Th>
                {ROLE_ORDER.map((r) => (
                  <Th key={r} className="text-center whitespace-nowrap">{ROLE_SHORT_LABELS[r]}</Th>
                ))}
              </tr>
            </thead>
            <tbody>
              {entries.map(([cap, roles]) => (
                <tr key={cap}>
                  <Td className="font-medium">{CAPABILITY_LABELS[cap] ?? cap}</Td>
                  {ROLE_ORDER.map((role) => {
                    const direct = roles.includes(role)
                    const inherited = !direct && (data.implied_roles[role] ?? []).some((ir) => roles.includes(ir))
                    return (
                      <Td key={role} className="text-center">
                        {direct ? (
                          <span className="font-semibold text-[#067647]">✓</span>
                        ) : inherited ? (
                          <span className="text-xs text-[#1570EF]" title="Kế thừa từ vai trò khác">Kế thừa</span>
                        ) : (
                          <span className="text-[#A3A3A3]">—</span>
                        )}
                      </Td>
                    )
                  })}
                </tr>
              ))}
            </tbody>
          </Table>
        )}
      </div>
    </Drawer>
  )
}
