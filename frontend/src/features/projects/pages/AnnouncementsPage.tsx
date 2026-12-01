import { getErrorMessage } from '../../../shared/api/errors'
import StateView from '../../../shared/components/StateView'
import { useRequest } from '../../../shared/hooks/useRequest'
import { Badge, Card, Loading } from '../../../shared/ui/primitives'
import { ROLE_LABELS } from '../../../shared/types/roles'
import { formatDateTime } from '../../../shared/utils/format'
import { listAnnouncements } from '../api'
import { useProject } from '../projectContext'

/** Thông báo của organization — chỉ xem lịch sử (phần soạn / gửi thông báo đã bỏ khỏi giao diện). */
export default function AnnouncementsPage() {
  const { projectId } = useProject()
  const { data, error, isLoading, retry } = useRequest(`announcements:${projectId}`, () => listAnnouncements(projectId))

  return (
    <div className="page">
      <div className="page-header">
        <div>
          <h1>Thông báo organization</h1>
          <p>Lịch sử thông báo trong organization.</p>
        </div>
      </div>
      <Card title="Lịch sử thông báo">
        {error != null ? (
          <StateView kind="error" description={getErrorMessage(error)} action={{ label: 'Thử lại', onClick: retry }} />
        ) : isLoading ? (
          <Loading />
        ) : !data || data.length === 0 ? (
          <p className="py-8 text-center text-sm text-[#6B6B6B]">Chưa có thông báo</p>
        ) : (
          <ul className="divide-y divide-[#ECEBEC]">
            {data.map((a) => (
              <li key={a.id} className="py-3.5 first:pt-0 last:pb-0">
                <div className="mb-1 flex flex-wrap items-center gap-2">
                  <span className="text-sm font-semibold text-[#141414]">{a.sender?.full_name}</span>
                  <span className="text-xs text-[#6B6B6B]">{formatDateTime(a.created_at)}</span>
                  {a.target_roles.length === 0 ? (
                    <Badge tone="gray">Mọi vai trò</Badge>
                  ) : (
                    a.target_roles.map((r) => (
                      <Badge key={r} tone="gray">
                        {ROLE_LABELS[r]}
                      </Badge>
                    ))
                  )}
                  {a.target_team_name && <Badge tone="blue">{a.target_team_name}</Badge>}
                </div>
                <p className="whitespace-pre-wrap text-sm text-[#3D3D3D]">{a.content}</p>
              </li>
            ))}
          </ul>
        )}
      </Card>
    </div>
  )
}
