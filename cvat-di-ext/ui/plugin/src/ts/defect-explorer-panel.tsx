// Copyright (C) CVAT.ai Corporation
//
// SPDX-License-Identifier: MIT

import React, {
    useCallback, useEffect, useMemo, useState,
} from 'react';
import { useHistory } from 'react-router';
import Alert from 'antd/lib/alert';
import Button from 'antd/lib/button';
import Card from 'antd/lib/card';
import Col from 'antd/lib/col';
import Empty from 'antd/lib/empty';
import Input from 'antd/lib/input';
import Modal from 'antd/lib/modal';
import Progress from 'antd/lib/progress';
import Row from 'antd/lib/row';
import Select from 'antd/lib/select';
import Space from 'antd/lib/space';
import Spin from 'antd/lib/spin';
import Table, { ColumnsType } from 'antd/lib/table';
import Tag from 'antd/lib/tag';
import Typography from 'antd/lib/typography';
import message from 'antd/lib/message';
import {
    ClearOutlined,
    EyeOutlined,
    LockOutlined,
    ReloadOutlined,
    SearchOutlined,
} from '@ant-design/icons';

import { QcRoleType } from './utils/issue-taxonomy';
import {
    buildDefectDeepLink,
    canViewDefectExplorer,
    computeParetoShares,
    computeWilson95Interval,
    DefectAnalyticsPayload,
    DefectExplorerItem,
    DefectExplorerPayload,
    deriveDefectProgressAndSubCodes,
    fetchDefectAnalytics,
    fetchDefectExplorer,
    formatRootCauseLabel,
    getRootCauseColor,
    PRIVACY_MODE_LABEL,
    ROOT_CAUSE_OPTIONS,
    sanitizeExplorerText,
} from './utils/defect-explorer-client';

const { Text } = Typography;

function formatSeverityLabel(s?: string | null): string {
    switch ((s || '').trim().toLowerCase()) {
        case 'critical': return 'Nghiêm trọng';
        case 'minor': return 'Nhẹ';
        case 'major': return 'Nặng';
        default: return s || '—';
    }
}

export interface DefectExplorerTaskOption {
    task_id: number;
    task_name: string;
}

export interface DefectExplorerPanelProps {
    mode: 'explorer' | 'precedents';
    userRole: QcRoleType | string | null | undefined;
    tasks?: DefectExplorerTaskOption[];
    initialTaskId?: number;
    initialCategory?: string;
    lockedTaskId?: number;
    lockedJobId?: number;
    onSelectIssueInSameJob?: (issueId: number, frame: number) => void;
}

export interface DefectSummaryModalProps {
    open: boolean;
    onClose: () => void;
    userRole: QcRoleType | string | null | undefined;
    taskId?: number;
    jobId?: number;
    onSelectIssueInSameJob?: (issueId: number, frame: number) => void;
}

export default function DefectExplorerPanel({
    mode,
    userRole,
    tasks = [],
    initialTaskId,
    initialCategory,
    lockedTaskId,
    lockedJobId,
    onSelectIssueInSameJob,
}: DefectExplorerPanelProps): JSX.Element {
    const history = useHistory();
    const canView = canViewDefectExplorer(userRole);

    const [taskIdFilter, setTaskIdFilter] = useState<number | undefined>(lockedTaskId ?? initialTaskId);
    const [categoryFilter, setCategoryFilter] = useState<string | undefined>(initialCategory);
    const [rootCauseFilter, setRootCauseFilter] = useState<string | undefined>(undefined);
    const [searchText, setSearchText] = useState<string>('');
    const [loading, setLoading] = useState<boolean>(false);
    const [payload, setPayload] = useState<DefectExplorerPayload | null>(null);
    const [analytics, setAnalytics] = useState<DefectAnalyticsPayload | null>(null);

    const load = useCallback(async () => {
        if (!canView) return;
        setLoading(true);
        try {
            const [expResp, anaResp] = await Promise.all([
                fetchDefectExplorer({
                    task_id: lockedTaskId ?? taskIdFilter,
                    job_id: lockedJobId,
                    primary_category: categoryFilter,
                    root_cause: rootCauseFilter,
                    q: searchText.trim() || undefined,
                }),
                fetchDefectAnalytics({
                    task_id: lockedTaskId ?? taskIdFilter,
                    job_id: lockedJobId,
                }),
            ]);
            setPayload(expResp);
            setAnalytics(anaResp);
        } catch (err: any) {
            message.error(`Không thể tải dữ liệu phân tích lỗi: ${err?.message ?? err}`);
        } finally {
            setLoading(false);
        }
    }, [canView, lockedTaskId, lockedJobId, taskIdFilter, categoryFilter, rootCauseFilter, searchText]);

    useEffect(() => {
        void load();
    }, [load]);

    const paretoRows = useMemo(
        () => computeParetoShares(payload?.pareto_by_category || []),
        [payload?.pareto_by_category],
    );
    const derived = useMemo(
        () => deriveDefectProgressAndSubCodes(payload),
        [payload],
    );

    if (!canView) {
        return (
            <Alert
                type='warning'
                showIcon
                icon={<LockOutlined />}
                message='Chỉ dành cho QC Lv1 / QC Lv2 / PM.'
            />
        );
    }

    const items = payload?.items || [];
    const displayRows = mode === 'precedents' ?
        items.filter((it) => Boolean(it.ruling_label)) :
        items;

    const columns: ColumnsType<DefectExplorerItem> = [
        {
            title: 'Mã lỗi',
            width: 115,
            render: (_: any, row) => (
                <Space size={4}>
                    <Tag style={{ fontFamily: 'monospace', margin: 0 }}>{row.defect_code || row.primary_category}</Tag>
                    <Text type='secondary'>{`#${row.issue_id}`}</Text>
                </Space>
            ),
        },
        {
            title: 'Job / Frame',
            width: 125,
            render: (_: any, row) => `J#${row.job_id} · F${row.frame}`,
        },
        {
            title: 'Mức độ',
            dataIndex: 'severity',
            width: 105,
            render: (s: string) => (
                <Tag color={s === 'critical' ? 'red' : s === 'minor' ? 'blue' : 'orange'} style={{ margin: 0 }}>
                    {formatSeverityLabel(s)}
                </Tag>
            ),
        },
        {
            title: 'Tóm tắt lỗi',
            render: (_: any, row) => (
                <div>
                    <div>{sanitizeExplorerText(row.plain_title || row.defect_code)}</div>
                    {row.ruling_label && (
                        <Tag color='purple' style={{ marginTop: 2 }}>{`Phán quyết → ${row.ruling_label}`}</Tag>
                    )}
                </div>
            ),
        },
        {
            title: 'Nguyên nhân gốc',
            dataIndex: 'root_cause',
            width: 155,
            render: (rc: string) => (rc ? (
                <Tag color={getRootCauseColor(rc)} style={{ margin: 0 }}>{formatRootCauseLabel(rc)}</Tag>
            ) : <Text type='secondary'>—</Text>),
        },
        {
            title: 'Thao tác',
            width: 90,
            render: (_: any, row) => (
                <Button
                    size='small'
                    icon={<EyeOutlined />}
                    onClick={() => {
                        if (lockedJobId && row.job_id === lockedJobId && onSelectIssueInSameJob) {
                            onSelectIssueInSameJob(row.issue_id, row.frame);
                            return;
                        }
                        history.push(buildDefectDeepLink({
                            taskId: row.task_id,
                            jobId: row.job_id,
                            frame: row.frame,
                            issueId: row.issue_id,
                        }));
                    }}
                >
                    Mở
                </Button>
            ),
        },
    ];

    return (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
            <Alert type='info' showIcon message={PRIVACY_MODE_LABEL} />

            <Row gutter={[12, 12]}>
                <Col xs={12} sm={6}>
                    <Card size='small'>
                        <Text type='secondary'>Tổng số lỗi</Text>
                        <div style={{ fontSize: 22, fontWeight: 700 }}>{derived.progress.total_issues}</div>
                    </Card>
                </Col>
                <Col xs={12} sm={6}>
                    <Card size='small'>
                        <Text type='secondary'>Đang mở / Sửa lại</Text>
                        <div style={{ fontSize: 22, fontWeight: 700, color: '#dc2626' }}>{derived.progress.open_actionable_count}</div>
                    </Card>
                </Col>
                <Col xs={12} sm={6}>
                    <Card size='small'>
                        <Text type='secondary'>Đã đóng</Text>
                        <div style={{ fontSize: 22, fontWeight: 700, color: '#16a34a' }}>{derived.progress.resolved_count}</div>
                    </Card>
                </Col>
                <Col xs={12} sm={6}>
                    <Card size='small'>
                        <Text type='secondary'>Tỷ lệ Track lỗi</Text>
                        <div style={{ fontSize: 22, fontWeight: 700 }}>
                            {analytics ? `${Math.round((analytics.rates?.track_defect_rate || 0) * 100)}%` : '—'}
                        </div>
                    </Card>
                </Col>
            </Row>

            {paretoRows.length > 0 && (
                <Card size='small' title='Phân bố Pareto theo nhóm lỗi'>
                    <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                        {paretoRows.slice(0, 6).map((p) => {
                            const [, hi] = computeWilson95Interval(p.open, p.total);
                            return (
                                <div key={p.category} style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                                    <Text strong style={{ width: 95 }}>{`${p.category} (${p.total})`}</Text>
                                    <Progress
                                        percent={Math.round(p.sharePct)}
                                        size='small'
                                        style={{ flex: 1, margin: 0 }}
                                        format={(pct) => `${pct}% (mở CI≤${Math.round(hi * 100)}%)`}
                                    />
                                </div>
                            );
                        })}
                    </div>
                </Card>
            )}

            <Card
                size='small'
                title={mode === 'precedents' ? 'Nhật ký phán quyết lỗi' : 'Danh sách bản ghi lỗi'}
                extra={(
                    <Space wrap>
                        {!lockedTaskId && tasks.length > 0 && (
                            <Select
                                size='small'
                                allowClear
                                placeholder='Tất cả Task'
                                style={{ width: 170 }}
                                value={taskIdFilter}
                                onChange={setTaskIdFilter}
                                options={tasks.map((t) => ({ value: t.task_id, label: `#${t.task_id} ${t.task_name}` }))}
                            />
                        )}
                        <Select
                            size='small'
                            allowClear
                            placeholder='Nhóm lỗi'
                            style={{ width: 135 }}
                            value={categoryFilter}
                            onChange={setCategoryFilter}
                            options={[
                                { value: 'E1', label: 'E1 Thiếu/Thừa' },
                                { value: 'E2', label: 'E2 Phân lớp' },
                                { value: 'E3', label: 'E3 Hình học' },
                                { value: 'E5', label: 'E5 Quy tắc' },
                                { value: 'E6', label: 'E6 Theo vết' },
                            ]}
                        />
                        <Select
                            size='small'
                            allowClear
                            placeholder='Nguyên nhân gốc'
                            style={{ width: 165 }}
                            value={rootCauseFilter}
                            onChange={setRootCauseFilter}
                            options={ROOT_CAUSE_OPTIONS.map((o) => ({ value: o.value, label: o.label }))}
                        />
                        <Input
                            size='small'
                            prefix={<SearchOutlined />}
                            placeholder='Tìm nội dung / mã lỗi...'
                            style={{ width: 175 }}
                            value={searchText}
                            onChange={(e) => setSearchText(e.target.value)}
                        />
                        <Button
                            size='small'
                            title='Xóa bộ lọc'
                            icon={<ClearOutlined />}
                            onClick={() => {
                                setCategoryFilter(undefined);
                                setRootCauseFilter(undefined);
                                setSearchText('');
                                if (!lockedTaskId) setTaskIdFilter(undefined);
                            }}
                        />
                        <Button size='small' title='Làm mới' icon={<ReloadOutlined />} loading={loading} onClick={() => { void load(); }} />
                    </Space>
                )}
            >
                {loading && !payload ? <Spin /> : (
                    <Table
                        size='small'
                        rowKey='issue_id'
                        dataSource={displayRows}
                        columns={columns}
                        pagination={{ pageSize: 12 }}
                        locale={{ emptyText: <Empty description='Không có bản ghi lỗi phù hợp.' /> }}
                    />
                )}
            </Card>
        </div>
    );
}

export function DefectSummaryModal({
    open,
    onClose,
    userRole,
    taskId,
    jobId,
    onSelectIssueInSameJob,
}: DefectSummaryModalProps): JSX.Element {
    return (
        <Modal
            open={open}
            title='Phân tích & Tần suất lỗi Job / Task'
            footer={null}
            width={980}
            onCancel={onClose}
        >
            <DefectExplorerPanel
                mode='explorer'
                userRole={userRole}
                lockedTaskId={taskId}
                lockedJobId={jobId}
                onSelectIssueInSameJob={(id, f) => {
                    onSelectIssueInSameJob?.(id, f);
                    onClose();
                }}
            />
        </Modal>
    );
}
