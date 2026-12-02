import { ChevronRight, Edit05, Plus } from '@untitledui/icons'
import { useState } from 'react'
import { useSearchParams } from 'react-router'
import { getErrorMessage } from '../../../shared/api/errors'
import { useAction } from '../../../shared/hooks/useAction'
import { useRequest } from '../../../shared/hooks/useRequest'
import { formatNumber } from '../../../shared/ui/format'
import {
  Button,
  CancelButton,
  Card,
  EmptyRow,
  ErrorBox,
  Field,
  Input,
  Loading,
  Modal,
  Notice,
  PageHeader,
  Person,
  Progress,
  Segmented,
  Table,
  Td,
  Th,
} from '../../../shared/ui/primitives'
import type { LeaderboardDays } from '../../dashboard/api'
import { PeriodDropdown, SortableTh } from '../../dashboard/leaderboard'
import { nextSort, periodLabel, sortByObjects, useObjectCounts, type SortDir } from '../../dashboard/leaderboardData'
import { useProject } from '../../projects/projectContext'
import { createTeam, deleteTeam, listTeams, updateTeam } from '../../teams/api'
import type { Team } from '../../teams/types'
import { listOrgMembers } from '../api'
import { MemberStatusDot, PositionBadges } from '../components'
import { ChangePositionDialog, RemoveMemberDialog } from '../dialogs'
import MemberDrawer from '../MemberDrawer'
import TeamEditDialog from '../TeamEditDialog'
import type { OrgMember } from '../types'
import { toast } from '../../../shared/ui/toast'

/** Nhân sự › Team — mỗi team một tab; thành viên xếp hạng theo % KPI ngày ở vị trí chính,
 * hoặc theo số object trong khoảng đang chọn khi bấm tiêu đề cột "Object". */
export default function TeamBoardPage() {
  const { projectId: orgId, can } = useProject()
  const [params, setParams] = useSearchParams()
  const teams = useRequest(`teams:${orgId}`, () => listTeams(orgId))
  const members = useRequest(`org-members:${orgId}`, () => listOrgMembers(orgId))
  const [editing, setEditing] = useState<Team | 'new' | null>(null)
  const [editingTeam, setEditingTeam] = useState<Team | null>(null)
  // Ngăn chi tiết nhân sự (bấm 1 dòng) + hộp Đổi vị trí / Xoá mở từ ngăn đó.
  const [openUser, setOpenUser] = useState<number | null>(null)
  const [memberDialog, setMemberDialog] = useState<{ kind: 'position' | 'remove'; member: OrgMember } | null>(null)
  const { run } = useAction()
  const canManage = can('manage_team')
  const [days, setDays] = useState<LeaderboardDays>(1)
  const [sort, setSort] = useState<SortDir>(null)
  const counts = useObjectCounts(days)

  const list = teams.data ?? []
  const current = list.find((t) => String(t.id) === params.get('team')) ?? list[0]
  const byKpi = (members.data ?? [])
    .filter((m) => current && m.team?.id === current.id)
    .sort((a, b) => b.kpi.percent - a.kpi.percent || a.user.full_name.localeCompare(b.user.full_name))
  const rows = sortByObjects(byKpi, (m) => m.user.id, counts, sort)

  async function remove(team: Team) {
    if (!window.confirm(`Xoá team ${team.name}? Thành viên vẫn ở lại organization (không thuộc team nào).`)) return
    const ok = await run(() => deleteTeam(orgId, team.id), 'Đã xoá team')
    if (ok !== undefined) {
      setEditingTeam(null)
      setParams({}, { replace: true })
      teams.retry()
      members.retry()
    }
  }

  return (
    <>
      <PageHeader
        title="Team"
        actions={
          canManage && (
            <Button icon={<Plus className="size-4" />} onClick={() => setEditing('new')}>
              Tạo team
            </Button>
          )
        }
      />
      <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
        {list.length > 0 && current ? (
          <div className="flex items-center gap-2">
            <Segmented<string>
              value={String(current.id)}
              onChange={(id) => setParams({ team: id }, { replace: true })}
              options={list.map((t) => ({ value: String(t.id), label: t.name }))}
            />
            {canManage && (
              <Button icon={<Edit05 className="size-4" />} onClick={() => setEditingTeam(current)}>
                Sửa team
              </Button>
            )}
          </div>
        ) : (
          <span />
        )}
        <span className="flex items-center gap-2 text-sm text-[#6B6B6B]">
          {sort ? `Xếp hạng theo object · ${periodLabel(days).toLowerCase()}` : 'Xếp hạng theo % KPI ngày'}
          <PeriodDropdown value={days} onChange={setDays} />
        </span>
      </div>
      <Card bodyClassName="p-5">
        {(teams.isLoading || members.isLoading) && <Loading />}
        {teams.error != null && <ErrorBox message={getErrorMessage(teams.error)} onRetry={teams.retry} />}
        {teams.data &&
          members.data &&
          (list.length === 0 ? (
            <p className="py-10 text-center text-sm text-[#6B6B6B]">Chưa có team. Bấm "Tạo team" để bắt đầu.</p>
          ) : (
            <Table>
              <thead>
                <tr>
                  <Th className="w-16">Hạng</Th>
                  <Th>Nhân sự</Th>
                  <Th>Vị trí đang giữ</Th>
                  <Th>Trạng thái</Th>
                  <Th>Job đang giữ</Th>
                  <SortableTh dir={sort} onClick={() => setSort(nextSort(sort))}>
                    Object · {periodLabel(days).toLowerCase()}
                  </SortableTh>
                  <Th className="w-[24%]">KPI 1 ngày</Th>
                  <Th className="w-12" />
                </tr>
              </thead>
              <tbody>
                {rows.length === 0 && (
                  <EmptyRow colSpan={8}>Team chưa có thành viên. Gán team ở Nhân sự tổ chức → Đổi vị trí.</EmptyRow>
                )}
                {rows.map((m, i) => (
                  <tr
                    key={m.user.id}
                    className="group cursor-pointer hover:bg-[#FAFAFA]"
                    onClick={() => setOpenUser(m.user.id)}>
                    <Td>{i + 1}</Td>
                    <Td>
                      <Person name={m.user.full_name} sub={`@${m.user.username}`} />
                    </Td>
                    <Td>
                      <PositionBadges roles={m.direct_roles} />
                    </Td>
                    <Td>
                      <MemberStatusDot status={m.status} />
                    </Td>
                    <Td>{m.held.total}</Td>
                    <Td className="font-semibold">
                      {counts == null ? (
                        <span className="font-normal text-[#A3A3A3]">…</span>
                      ) : counts.has(m.user.id) ? (
                        formatNumber(counts.get(m.user.id) ?? 0)
                      ) : (
                        <span className="font-normal text-[#A3A3A3]">—</span>
                      )}
                    </Td>
                    <Td>
                      <div className="text-sm">
                        {formatNumber(m.kpi.value)}/{formatNumber(m.kpi.target)} {m.kpi.unit} · {m.kpi.percent}%
                      </div>
                      <Progress
                        className="mt-1.5 max-w-37.5"
                        value={m.kpi.percent}
                        tone={m.kpi.percent >= 100 ? 'green' : 'blue'}
                      />
                    </Td>
                    <Td className="w-12 text-right">
                      {canManage ? (
                        <button
                          type="button"
                          aria-label={`Sửa ${m.user.full_name}`}
                          title="Sửa nhân sự"
                          onClick={(e) => {
                            e.stopPropagation()
                            setMemberDialog({ kind: 'position', member: m })
                          }}
                          className="inline-flex size-9 items-center justify-center rounded-full border border-[#E3E2E3] text-[#3D3D3D] hover:border-[#1570EF] hover:bg-[#EAF2FD] hover:text-[#1570EF]">
                          <Edit05 className="size-4" />
                        </button>
                      ) : (
                        <ChevronRight className="ml-auto size-4 text-[#A3A3A3]" />
                      )}
                    </Td>
                  </tr>
                ))}
              </tbody>
            </Table>
          ))}
      </Card>
      {openUser && !memberDialog && (
        <MemberDrawer
          userId={openUser}
          onClose={() => setOpenUser(null)}
          onChangePosition={(member) => setMemberDialog({ kind: 'position', member })}
          onRemove={(member) => setMemberDialog({ kind: 'remove', member })}
        />
      )}
      {memberDialog?.kind === 'position' && (
        <ChangePositionDialog
          member={memberDialog.member}
          onClose={() => setMemberDialog(null)}
          onDone={() => {
            setMemberDialog(null)
            members.retry()
          }}
          onRemove={openUser ? undefined : () => setMemberDialog({ kind: 'remove', member: memberDialog.member })}
        />
      )}
      {memberDialog?.kind === 'remove' && (
        <RemoveMemberDialog
          members={[memberDialog.member]}
          onClose={() => setMemberDialog(null)}
          onDone={() => {
            setMemberDialog(null)
            setOpenUser(null)
            members.retry()
          }}
        />
      )}
      {editingTeam && members.data && (
        <TeamEditDialog
          team={editingTeam}
          members={members.data}
          onClose={() => setEditingTeam(null)}
          onDelete={() => remove(editingTeam)}
          onSaved={() => {
            setEditingTeam(null)
            teams.retry()
            members.retry()
          }}
        />
      )}
      {editing && (
        <TeamNameDialog
          team={editing === 'new' ? null : editing}
          onClose={() => setEditing(null)}
          onSaved={(team) => {
            setEditing(null)
            teams.retry()
            setParams({ team: String(team.id) }, { replace: true })
          }}
        />
      )}
    </>
  )
}

function TeamNameDialog({
  team,
  onClose,
  onSaved,
}: {
  team: Team | null
  onClose: () => void
  onSaved: (team: Team) => void
}) {
  const { projectId: orgId } = useProject()
  const [name, setName] = useState(team?.name ?? '')
  const [pending, setPending] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function save() {
    if (!name.trim()) return setError('Nhập tên team.')
    setPending(true)
    setError(null)
    try {
      onSaved(
        team ? await updateTeam(orgId, team.id, { name: name.trim() }) : await createTeam(orgId, { name: name.trim() }),
      )
      toast.success(team ? 'Đã lưu team' : 'Đã tạo team', name.trim())
    } catch (e) {
      setError(getErrorMessage(e))
    } finally {
      setPending(false)
    }
  }

  return (
    <Modal
      title={team ? 'Đổi tên team' : 'Tạo team'}
      onClose={onClose}
      width="max-w-110"
      footer={
        <>
          <CancelButton />
          <Button variant="primary" onClick={save} disabled={pending}>
            Lưu
          </Button>
        </>
      }>
      <Field label="Tên team">
        <Input autoFocus value={name} onChange={(e) => setName(e.target.value)} placeholder="VD: Team Alpha" />
      </Field>
      {error && (
        <div className="mt-3">
          <Notice tone="pink">{error}</Notice>
        </div>
      )}
    </Modal>
  )
}
