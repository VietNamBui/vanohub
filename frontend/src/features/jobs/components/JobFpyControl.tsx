import { useState } from 'react'
import { Badge, Modal, Table, Td, Th } from '../../../shared/ui/primitives'
import { cx } from '../../../utils/cx'
import type { JobFpyDetail, TrackFpyRow } from '../types'

const fmt = (v: number | null | undefined) => (v == null ? '—' : String(v).replace('.', ','))
const fmtPct = (v: number | null | undefined) => (v == null ? '—' : `${fmt(v)}%`)
const fmtEdgePct = (v: number | null | undefined) => (v == null ? '—' : `+${fmt(v)}%`)

function TrackStatusBadge({ status }: { status: TrackFpyRow['status'] }) {
  if (status === 'pass') return <Badge tone="green">Đạt</Badge>
  if (status === 'edge') return <Badge tone="orange">Lệch biên</Badge>
  return <Badge tone="pink">Lỗi</Badge>
}

/** Tóm tắt FPY vòng 0 trên ngăn chi tiết job; bấm mở bảng FPY Cấp 1 theo từng Track / Shape. */
export function JobFpyControl({ code, fpy }: { code: string; fpy?: JobFpyDetail | null }) {
  const [open, setOpen] = useState(false)

  if (!fpy || (!fpy.measured && !fpy.first_qc1_result)) {
    return <span className="text-sm text-[#6B6B6B]">Chưa đo</span>
  }

  if (!fpy.measured) {
    const passed = fpy.first_qc1_result === 'pass'
    return (
      <span className="flex flex-wrap items-center gap-2">
        <Badge tone={passed ? 'green' : 'pink'}>{passed ? 'Đạt QC1 lần đầu' : 'Trả về QC1 lần đầu'}</Badge>
        <span className="text-xs text-[#6B6B6B]">Chưa có snapshot vòng 0</span>
      </span>
    )
  }

  const hasFail = fpy.fail_tracks + fpy.missing_tracks > 0
  const hasEdge = fpy.edge_tracks > 0
  const pillStyle = hasFail
    ? 'border-[#FBCFE8] bg-[#FDF2FA] text-[#C11574] hover:bg-[#FCE7F6]'
    : hasEdge
      ? 'border-[#FEDF89] bg-[#FFFAEB] text-[#B54708] hover:bg-[#FEF0C7]'
      : 'border-[#ABEFC6] bg-[#ECFDF3] text-[#067647] hover:bg-[#DCFAE6]'

  return (
    <>
      <button
        type="button"
        onClick={() => setOpen(true)}
        className={cx(
          'inline-flex flex-wrap items-center gap-1.5 rounded-full border px-3 py-1 text-sm font-semibold transition-colors',
          pillStyle,
        )}>
        <span>FPY {fmtPct(fpy.fpy)}</span>
        {fpy.edge_deviance != null && fpy.edge_deviance > 0 && (
          <span className="font-medium">· {fmtEdgePct(fpy.edge_deviance)} Edge</span>
        )}
        <span className="font-normal">
          ({fpy.passed_tracks}/{fpy.denominator} track)
        </span>
      </button>
      {open && <JobFpyModal code={code} fpy={fpy} onClose={() => setOpen(false)} />}
    </>
  )
}

/** Hộp thoại chi tiết FPY Cấp 1 (từng Track / Shape) & tổng hợp Cấp 2 của một Job từ snapshot QC1 vòng 0. */
export function JobFpyModal({ code, fpy, onClose }: { code: string; fpy: JobFpyDetail; onClose: () => void }) {
  const decisionLabel =
    fpy.first_qc1_result === 'pass' ? 'Đạt QC1 lần đầu' : fpy.first_qc1_result === 'reject' ? 'Trả về QC1 lần đầu' : '—'
  const subtitleParts = [
    decisionLabel,
    `${fpy.total_tracks} đối tượng`,
    fpy.missing_tracks > 0 ? `+ ${fpy.missing_tracks} thiếu (EXI-MISS)` : null,
  ].filter(Boolean)

  return (
    <Modal title={`FPY vòng 0 · ${code}`} subtitle={subtitleParts.join(' · ')} width="max-w-3xl" onClose={onClose}>
      <div className="space-y-4">
        <div className="rounded-2xl border border-[#ECEBEC] bg-[#FAFAFA] px-4 py-3">
          <div
            className="flex h-2 w-full overflow-hidden rounded-full bg-[#ECEBEC]"
            role="img"
            aria-label={`Pass ${fmtPct(fpy.fpy)}, Edge ${fmtPct(fpy.edge_deviance)}, Fail ${fmtPct(fpy.fail_rate)}`}>
            <div className="h-full bg-[#17B26A]" style={{ width: `${fpy.fpy ?? 0}%` }} />
            <div className="h-full bg-[#F79009]" style={{ width: `${fpy.edge_deviance ?? 0}%` }} />
            <div className="h-full bg-[#C11574]" style={{ width: `${fpy.fail_rate ?? 0}%` }} />
          </div>
          <div className="mt-2.5 flex flex-wrap gap-x-4 gap-y-1 text-xs text-[#525252]">
            <span>
              Đạt: <b className="text-[#067647]">{fmtPct(fpy.fpy)}</b> ({fpy.passed_tracks}/{fpy.denominator})
            </span>
            <span>
              Lệch biên (Edge): <b className="text-[#B54708]">{fmtEdgePct(fpy.edge_deviance)}</b> ({fpy.edge_tracks})
            </span>
            <span>
              Lỗi + Thiếu: <b className="text-[#C11574]">{fmtPct(fpy.fail_rate)}</b> (
              {fpy.fail_tracks + fpy.missing_tracks})
            </span>
            {fpy.pass_plus_edge != null && (
              <span>
                Đạt + Edge: <b>{fmtPct(fpy.pass_plus_edge)}</b>
              </span>
            )}
          </div>
          {(fpy.unmapped_issues > 0 || fpy.unlinked_owner_issues > 0 || (fpy.clarification_issues ?? 0) > 0) && (
            <div className="mt-2 flex flex-wrap gap-x-4 gap-y-1 border-t border-[#ECEBEC] pt-2 text-xs text-[#B54708]">
              {(fpy.clarification_issues ?? 0) > 0 && (
                <span className="text-[#1849A9]">
                  Câu hỏi làm rõ (CLS-UNK, không trừ FPY): <b>{fpy.clarification_issues}</b>
                </span>
              )}
              {fpy.unmapped_issues > 0 && (
                <span>
                  Issue chưa neo vào track/shape: <b>{fpy.unmapped_issues}</b>
                </span>
              )}
              {fpy.unlinked_owner_issues > 0 && (
                <span>
                  Issue chưa liên kết tài khoản CVAT: <b>{fpy.unlinked_owner_issues}</b>
                </span>
              )}
            </div>
          )}
        </div>

        {fpy.tracks.length === 0 ? (
          <p className="py-6 text-center text-sm text-[#6B6B6B]">
            Không có track / shape hoạt động trong snapshot vòng 0.
          </p>
        ) : (
          <div className="max-h-96 overflow-y-auto rounded-2xl border border-[#ECEBEC]">
            <Table>
              <thead>
                <tr>
                  <Th>Đối tượng</Th>
                  <Th>Kết quả</Th>
                  <Th className="text-right">Frame đạt / hoạt động</Th>
                  <Th className="text-right">FPY</Th>
                  <Th className="text-right">Edge</Th>
                  <Th className="text-right">Fail</Th>
                </tr>
              </thead>
              <tbody>
                {fpy.tracks.map((row) => (
                  <tr key={`${row.kind}:${row.object_id}`}>
                    <Td className="font-mono text-xs font-semibold text-[#141414]">
                      {row.kind === 'track' ? `Track #${row.object_id}` : `Shape #${row.object_id}`}
                    </Td>
                    <Td>
                      <TrackStatusBadge status={row.status} />
                    </Td>
                    <Td className="text-right text-xs text-[#525252]">
                      <b className="text-[#141414]">{row.pass_frames}</b>/{row.active_frames}
                      {(row.edge_frames > 0 || row.fail_frames > 0) && (
                        <span className="ml-1.5 text-[#6B6B6B]">
                          (
                          {[
                            row.edge_frames > 0 ? `${row.edge_frames} edge` : null,
                            row.fail_frames > 0 ? `${row.fail_frames} lỗi` : null,
                          ]
                            .filter(Boolean)
                            .join(', ')}
                          )
                        </span>
                      )}
                    </Td>
                    <Td className="text-right font-semibold text-[#067647]">{fmtPct(row.fpy)}</Td>
                    <Td className="text-right text-[#B54708]">
                      {row.edge_deviance != null && row.edge_deviance > 0
                        ? fmtEdgePct(row.edge_deviance)
                        : fmtPct(row.edge_deviance)}
                    </Td>
                    <Td className="text-right text-[#C11574]">{fmtPct(row.fail_rate)}</Td>
                  </tr>
                ))}
              </tbody>
            </Table>
          </div>
        )}
      </div>
    </Modal>
  )
}
