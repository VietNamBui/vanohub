// Copyright (C) CVAT.ai Corporation
//
// SPDX-License-Identifier: MIT

import React, { useCallback, useEffect, useState } from 'react';
import dayjs from 'dayjs';
import Button from 'antd/lib/button';
import Modal from 'antd/lib/modal';
import Spin from 'antd/lib/spin';
import Tag from 'antd/lib/tag';
import Text from 'antd/lib/typography/Text';
import message from 'antd/lib/message';
import { getCore } from 'cvat-core-wrapper';
import { formatOutcomeTooltip, sanitizeUserFacingText } from './sidebar/qc-types';
import type { ThreeWayDiffMatrixPayload } from './utils/precedents-client';

export interface SnapshotStageMeta {
    stage: string;
    captured_at?: string;
    trigger?: string;
    user?: string | null;
    n_tracks?: number;
    n_shapes?: number;
}

export interface IssueOutcomeRow {
    issue_id: number;
    frame: number;
    source: string;
    lifecycle: string;
    resolution_basis?: string | null;
    qc_fixed?: boolean;
    baseline: string | null;
    change: {
        status: string;
        frame?: number;
        center_shift_m?: number;
        yaw_deg?: number;
        note?: string;
    } | null;
    verdict: string;
    message: string;
}

export interface JobOutcomesPayload {
    job_id: number;
    snapshots: string[];
    snapshot_meta?: Record<string, SnapshotStageMeta>;
    summary?: Record<
        string,
        {
            total?: number;
            decided?: number;
            tp?: number;
            fp?: number;
            counts?: Record<string, number>;
            accepted_consensus?: number;
            accepted_customer?: number;
            precision: number | null;
            rubber_stamp_suspects: number;
            qc_fixed_count?: number;
            by_verdict?: Record<string, number>;
        }
    >;
    prelabel_edits?: {
        stage_pair: string;
        touched_rate: number | null;
        source_box_touch_rate?: number | null;
        added: number;
        deleted: number;
        modified_boxes: number;
        unchanged: number;
        rubber_stamping?: boolean;
    } | null;
    reviewer_drift?: {
        qa_modified_boxes: number;
        mean_dL_m: number;
        mean_dW_m: number;
        mean_dH_m: number;
        mean_center_shift_m: number;
        mean_abs_yaw_deg: number;
        drift_warning: boolean;
        qa_user?: string | null;
    };
    s2_to_s3?: {
        stage_pair: string;
        l2_modified_boxes: number;
        l2_added_boxes: number;
        l2_deleted_boxes: number;
        l1_escape_count: number;
        l1_escape_rate: number;
        l1_user?: string | null;
        l2_user?: string | null;
    } | null;
    annotator_tax?: {
        annotator_touch_rate: number;
        qa_rework_rate?: number;
        qa_override_rate?: number;
        annotator_utility_score: number;
        over_edit_warning?: boolean;
        retrain_recommended?: boolean;
    };
    three_way_diff?: ThreeWayDiffMatrixPayload | null;
    outcomes: IssueOutcomeRow[];
    notes?: string[];
}

interface QcOutcomesModalProps {
    jobID: number | undefined;
    open: boolean;
    canCaptureBaseline?: boolean;
    onClose: () => void;
    onJumpToIssue: (issueId: number, frame: number) => void;
}

const SNAPSHOT_STAGES: Array<{ key: string; title: string }> = [
    { key: 'S0', title: 'Nhãn tự động' },
    { key: 'S1', title: 'Nộp lần đầu' },
    { key: 'S2', title: 'QC Lv1 duyệt' },
    { key: 'S3', title: 'Nghiệm thu cuối' },
];

function formatPct(val: number | null | undefined): string {
    if (typeof val !== 'number' || !Number.isFinite(val)) return '—';
    return `${(val * 100).toFixed(1)}%`;
}

function formatOutcomeSource(raw?: string | null): string {
    const norm = (raw || '').trim().toLowerCase();
    if (!norm) return '—';
    if (norm === 'auto' || norm === 'prelabel') return 'Tự động';
    if (norm === 'manual' || norm === 'human_qc') return 'Thủ công';
    if (norm.startsWith('ext:')) return `Công cụ (${raw!.slice(4)})`;
    return sanitizeUserFacingText(raw || '') || '—';
}

function formatOutcomeLifecycle(raw?: string | null): string {
    const norm = (raw || '').trim().toLowerCase();
    if (!norm) return '—';
    switch (norm) {
        case 'open': return 'Đang mở';
        case 'reopened': return 'Mở lại';
        case 'addressed': return 'Đã sửa';
        case 'disputed': return 'Khiếu nại';
        case 'unclear':
        case 'escalation': return 'Cần phán quyết';
        case 'resolved': return 'Đã đóng';
        case 'qc_fixed':
        case 'qc-fixed': return 'QC tự sửa';
        case 'not-an-issue':
        case 'prelabel-fp':
        case 'dismissed_fp': return 'Bác bỏ (FP)';
        default: return sanitizeUserFacingText(raw || '') || '—';
    }
}

function formatOutcomeChangeStatus(raw?: string | null): string {
    const norm = (raw || '').trim().toLowerCase();
    if (!norm) return '—';
    switch (norm) {
        case 'changed': return 'đã đổi';
        case 'unchanged': return 'không đổi';
        case 'added': return 'thêm mới';
        case 'deleted': return 'đã xóa';
        case 'still_missing': return 'vẫn thiếu';
        case 'no_object': return 'không tìm thấy';
        default: return sanitizeUserFacingText(raw || '') || '—';
    }
}

function renderVerdictTag(verdict: string): JSX.Element {
    switch (verdict) {
        case 'tp':
            return <Tag color='green' style={{ margin: 0 }}>Đúng (TP)</Tag>;
        case 'fp':
            return <Tag color='default' style={{ margin: 0 }}>Báo nhầm (FP)</Tag>;
        case 'accepted_consensus':
            return <Tag color='cyan' style={{ margin: 0 }}>Đồng thuận</Tag>;
        case 'accepted_customer':
            return <Tag color='geekblue' style={{ margin: 0 }}>Quy tắc KH</Tag>;
        case 'rubber_stamp_suspect':
            return <Tag color='red' style={{ margin: 0 }}>Nghi vấn duyệt ẩu</Tag>;
        case 'fixed_pending_qc':
            return <Tag color='blue' style={{ margin: 0 }}>Đã sửa · Chờ QC</Tag>;
        case 'resolved_unchanged':
            return <Tag color='orange' style={{ margin: 0 }}>Đóng · Chưa đổi hộp</Tag>;
        case 'changed_unmarked':
            return <Tag color='cyan' style={{ margin: 0 }}>Đã sửa hộp · Chưa báo</Tag>;
        case 'no_baseline':
            return <Tag style={{ margin: 0 }}>Chưa có mốc</Tag>;
        case 'unmatched':
            return <Tag style={{ margin: 0 }}>Không khớp hộp</Tag>;
        default:
            return <Tag color='gold' style={{ margin: 0 }}>Đang chờ</Tag>;
    }
}

export default function QcOutcomesModal({
    jobID,
    open,
    canCaptureBaseline = false,
    onClose,
    onJumpToIssue,
}: QcOutcomesModalProps): JSX.Element {
    const [loading, setLoading] = useState<boolean>(false);
    const [capturingS0, setCapturingS0] = useState<boolean>(false);
    const [data, setData] = useState<JobOutcomesPayload | null>(null);
    const [errorText, setErrorText] = useState<string | null>(null);

    const loadOutcomes = useCallback(async (): Promise<void> => {
        if (jobID === undefined) return;
        setLoading(true);
        setErrorText(null);
        try {
            const core = getCore();
            const res = await (core.server.request(
                `${core.config.backendAPI}/jobs/${jobID}/issue-outcomes`,
                { method: 'GET' },
            ) as Promise<{ data: JobOutcomesPayload }>);
            setData(res.data);
        } catch (err: any) {
            setErrorText(err?.message || 'Không thể tải kết quả đối chiếu QC');
        } finally {
            setLoading(false);
        }
    }, [jobID]);

    useEffect(() => {
        if (open && jobID !== undefined) {
            void loadOutcomes();
        }
    }, [open, jobID, loadOutcomes]);

    const handleCaptureS0 = useCallback(async (): Promise<void> => {
        if (jobID === undefined || capturingS0) return;
        setCapturingS0(true);
        try {
            const core = getCore();
            await core.server.request(
                `${core.config.backendAPI}/jobs/${jobID}/snapshots`,
                {
                    method: 'POST',
                    data: JSON.stringify({ stage: 'S0' }),
                    headers: { 'Content-Type': 'application/json' },
                },
            );
            message.success('Đã chụp mốc nhãn tự động S0');
            await loadOutcomes();
        } catch (err: any) {
            message.error(`Không thể chụp mốc S0: ${err?.message ?? err}`);
        } finally {
            setCapturingS0(false);
        }
    }, [jobID, capturingS0, loadOutcomes]);

    const allStats = data?.summary?.all;
    const tpCount = allStats?.counts?.tp ?? allStats?.tp ?? 0;
    const fpCount = allStats?.counts?.fp ?? allStats?.fp ?? 0;
    const decidedCount = allStats?.decided ?? allStats?.total ?? (tpCount + fpCount);
    const totalIssueCount = data?.outcomes?.length ?? decidedCount;
    const hasS0 = Boolean(data?.snapshots?.includes('S0'));
    const drift = data?.reviewer_drift;
    const esc = data?.s2_to_s3;
    const tax = data?.annotator_tax;
    const pre = data?.prelabel_edits;

    return (
        <Modal
            open={open}
            title={`Kết quả & Dòng đời QC${jobID !== undefined ? ` · Job #${jobID}` : ''}`}
            onCancel={onClose}
            width={820}
            centered
            footer={(
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                    <div>
                        {data && !hasS0 && canCaptureBaseline && (
                            <Button
                                size='small'
                                loading={capturingS0}
                                onClick={handleCaptureS0}
                            >
                                Chụp mốc S0 ngay
                            </Button>
                        )}
                    </div>
                    <div style={{ display: 'flex', gap: 8 }}>
                        <Button size='small' loading={loading} onClick={loadOutcomes}>
                            Làm mới
                        </Button>
                        <Button size='small' type='primary' onClick={onClose}>
                            Đóng
                        </Button>
                    </div>
                </div>
            )}
        >
            {loading && !data ? (
                <div style={{ padding: '32px 0', textAlign: 'center' }}>
                    <Spin />
                </div>
            ) : errorText ? (
                <div style={{ padding: 12, color: '#ff4d4f', fontSize: 12 }}>{errorText}</div>
            ) : data ? (
                <div className='cvat-qc-outcomes-body'>
                    {/* S0 -> S1 -> S2 -> S3 Snapshot Lineage Strip */}
                    <div className='cvat-qc-outcomes-lineage'>
                        {SNAPSHOT_STAGES.map(({ key, title }) => {
                            const captured = data.snapshots.includes(key);
                            const meta = data.snapshot_meta?.[key];
                            const when = meta?.captured_at && dayjs(meta.captured_at).isValid() ?
                                dayjs(meta.captured_at).format('MM-DD HH:mm') :
                                '';
                            return (
                                <div
                                    key={key}
                                    className={`cvat-qc-lineage-step ${captured ? 'captured' : 'missing'}`}
                                >
                                    <div className='cvat-qc-lineage-step-top'>
                                        <Tag color={captured ? 'green' : 'default'} style={{ margin: 0, fontWeight: 600 }}>
                                            {key}
                                        </Tag>
                                        <Text strong style={{ fontSize: 11 }}>{title}</Text>
                                    </div>
                                    <div className='cvat-qc-lineage-step-meta'>
                                        {captured ? (
                                            <>
                                                <span>
                                                    {`${meta?.n_tracks ?? 0} track · ${meta?.n_shapes ?? 0} hộp`}
                                                </span>
                                                {meta?.user && <span>{` · @${meta.user}`}</span>}
                                                {when && <span>{` · ${when}`}</span>}
                                            </>
                                        ) : (
                                            <span>Chưa ghi nhận</span>
                                        )}
                                    </div>
                                </div>
                            );
                        })}
                    </div>

                    {/* 6 Pillar Metrics Grid */}
                    <div className='cvat-qc-outcomes-kpis'>
                        <div className='cvat-qc-kpi-card'>
                            <div className='cvat-qc-kpi-label'>Độ chính xác lỗi</div>
                            <div className='cvat-qc-kpi-value'>
                                {formatPct(allStats?.precision)}
                            </div>
                            <div className='cvat-qc-kpi-sub'>
                                {`${tpCount} Đúng · ${fpCount} Báo nhầm · ${decidedCount} đã chốt (${totalIssueCount} lỗi)`}
                            </div>
                        </div>

                        <div className={`cvat-qc-kpi-card ${(allStats?.rubber_stamp_suspects ?? 0) > 0 ? 'alert' : ''}`}>
                            <div className='cvat-qc-kpi-label'>Nghi vấn duyệt ẩu</div>
                            <div className='cvat-qc-kpi-value'>
                                {allStats?.rubber_stamp_suspects ?? 0}
                            </div>
                            <div className='cvat-qc-kpi-sub'>
                                Báo sửa nhưng hộp không đổi
                            </div>
                        </div>

                        <div className='cvat-qc-kpi-card'>
                            <div className='cvat-qc-kpi-label'>
                                {`Chỉnh sửa Prelabel (${pre?.stage_pair || 'S0→S1'})`}
                            </div>
                            <div className='cvat-qc-kpi-value'>
                                {pre ? formatPct(pre.source_box_touch_rate ?? pre.touched_rate) : '—'}
                            </div>
                            <div className='cvat-qc-kpi-sub'>
                                {pre ?
                                    `${formatPct(pre.touched_rate)} track · ~${pre.modified_boxes} hộp-frame (+${pre.added}/-${pre.deleted})` :
                                    'Cần mốc S0'}
                            </div>
                        </div>

                        <div className={`cvat-qc-kpi-card ${drift?.drift_warning ? 'alert' : ''}`}>
                            <div className='cvat-qc-kpi-label'>Tác động sửa QC (S1→Cuối)</div>
                            <div className='cvat-qc-kpi-value'>
                                {drift ? `${drift.qa_modified_boxes} hộp` : '—'}
                            </div>
                            <div className='cvat-qc-kpi-sub'>
                                {drift ?
                                    `Δtâm ${drift.mean_center_shift_m.toFixed(2)}m · Δyaw ${drift.mean_abs_yaw_deg.toFixed(1)}°` :
                                    'Chờ mốc S1'}
                            </div>
                        </div>

                        <div className={`cvat-qc-kpi-card ${(esc?.l1_escape_count ?? 0) > 0 ? 'alert' : ''}`}>
                            <div className='cvat-qc-kpi-label'>Lọt lưới L1→L2</div>
                            <div className='cvat-qc-kpi-value'>
                                {esc ? formatPct(esc.l1_escape_rate) : '—'}
                            </div>
                            <div className='cvat-qc-kpi-sub'>
                                {esc ?
                                    `${esc.l1_escape_count} hộp phát hiện sau L1` :
                                    'Chờ mốc S2 & S3'}
                            </div>
                        </div>

                        <div className={`cvat-qc-kpi-card ${(tax?.over_edit_warning ?? tax?.retrain_recommended) ? 'alert' : ''}`}>
                            <div className='cvat-qc-kpi-label'>Hiệu suất Gán nhãn</div>
                            <div className='cvat-qc-kpi-value'>
                                {tax ? formatPct(tax.annotator_utility_score) : '—'}
                            </div>
                            <div className='cvat-qc-kpi-sub'>
                                {tax ?
                                    `Chạm ${formatPct(tax.annotator_touch_rate)} · QC sửa lại ${formatPct(tax.qa_rework_rate ?? tax.qa_override_rate ?? 0)}` :
                                    '—'}
                            </div>
                        </div>
                    </div>

                    {/* Three-Way S0 -> S1 -> S2 Diff Matrix */}
                    {data.three_way_diff && data.three_way_diff.evaluable ? (
                        <div
                            style={{
                                margin: '10px 0 12px',
                                padding: '8px 10px',
                                border: '1px solid #f0f0f0',
                                borderRadius: 6,
                                background: '#fafafa',
                            }}
                        >
                            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
                                <Text strong style={{ fontSize: 11 }}>
                                    Đối chiếu 3 mốc (S0 → S1 → S2/Cuối)
                                </Text>
                                <Text type='secondary' style={{ fontSize: 11 }}>
                                    {`${data.three_way_diff.counts.total_objects} hộp-frame · Lệch QC ${formatPct(data.three_way_diff.qc_diff_rate)} · Bỏ sót ${formatPct(data.three_way_diff.missed_error_rate)}`}
                                </Text>
                            </div>
                            <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
                                <Tag style={{ margin: 0 }}>{`Giữ nguyên: ${data.three_way_diff.counts.unchanged}`}</Tag>
                                <Tag color='green' style={{ margin: 0 }}>{`Làm tốt: ${data.three_way_diff.counts.good_work}`}</Tag>
                                <Tag color={data.three_way_diff.counts.missed_error > 0 ? 'orange' : 'default'} style={{ margin: 0 }}>
                                    {`Bỏ sót lỗi: ${data.three_way_diff.counts.missed_error}`}
                                </Tag>
                                <Tag color={data.three_way_diff.counts.made_worse_reverted > 0 ? 'red' : 'default'} style={{ margin: 0 }}>
                                    {`Sửa làm hỏng: ${data.three_way_diff.counts.made_worse_reverted}`}
                                </Tag>
                                <Tag color={data.three_way_diff.counts.disagreement > 0 ? 'purple' : 'default'} style={{ margin: 0 }}>
                                    {`Bất đồng: ${data.three_way_diff.counts.disagreement}`}
                                </Tag>
                            </div>
                            {data.three_way_diff.directional_patterns &&
                                Object.entries(data.three_way_diff.directional_patterns)
                                    .filter(([, p]) => p.classification === 'systematic_misunderstanding')
                                    .length > 0 && (
                                <div style={{ marginTop: 6, fontSize: 11, color: '#cf1322' }}>
                                    {Object.entries(data.three_way_diff.directional_patterns)
                                        .filter(([, p]) => p.classification === 'systematic_misunderstanding')
                                        .slice(0, 3)
                                        .map(([axis, pat]) => (
                                            <div key={axis}>
                                                {`Thiên lệch hệ thống trục ${axis} (trung bình ${pat.mean >= 0 ? '+' : ''}${pat.mean}, đồng nhất ${(pat.directional_consistency * 100).toFixed(0)}% trên ${pat.count} hộp)`}
                                            </div>
                                        ))}
                                </div>
                            )}
                        </div>
                    ) : null}

                    {/* Per-Issue Verdicts Table */}
                    <div className='cvat-qc-outcomes-table-wrap'>
                        {data.outcomes.length === 0 ? (
                            <div style={{ padding: '16px 8px', textAlign: 'center', fontSize: 12, color: '#8c8c8c' }}>
                                Chưa ghi nhận lỗi nào trên Job này.
                            </div>
                        ) : (
                            <table className='cvat-qc-outcomes-table'>
                                <thead>
                                    <tr>
                                        <th>Lỗi</th>
                                        <th>Frame</th>
                                        <th>Nguồn</th>
                                        <th>Mốc gốc</th>
                                        <th>Trạng thái</th>
                                        <th>Thay đổi hộp 3D</th>
                                        <th>Kết luận</th>
                                    </tr>
                                </thead>
                                <tbody>
                                    {data.outcomes.map((row) => (
                                        <tr
                                            key={row.issue_id}
                                            className={row.verdict === 'rubber_stamp_suspect' ? 'suspect-row' : ''}
                                            onClick={() => {
                                                onJumpToIssue(row.issue_id, row.frame);
                                                onClose();
                                            }}
                                            title={formatOutcomeTooltip(row.message)}
                                        >
                                            <td><Text strong style={{ fontSize: 11 }}>{`#${row.issue_id}`}</Text></td>
                                            <td>
                                                <span className='cvat-issue-frame-badge'>{`F${row.frame}`}</span>
                                            </td>
                                            <td>{formatOutcomeSource(row.source)}</td>
                                            <td>{row.baseline || '—'}</td>
                                            <td>{formatOutcomeLifecycle(row.lifecycle)}</td>
                                            <td>{formatOutcomeChangeStatus(row.change?.status)}</td>
                                            <td>{renderVerdictTag(row.verdict)}</td>
                                        </tr>
                                    ))}
                                </tbody>
                            </table>
                        )}
                    </div>
                </div>
            ) : null}
        </Modal>
    );
}
