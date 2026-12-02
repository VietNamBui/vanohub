// Copyright (C) CVAT.ai Corporation
//
// SPDX-License-Identifier: MIT

import React, { useCallback, useEffect, useState } from 'react';
import Alert from 'antd/lib/alert';
import Button from 'antd/lib/button';
import Card from 'antd/lib/card';
import Col from 'antd/lib/col';
import Empty from 'antd/lib/empty';
import Input from 'antd/lib/input';
import Modal from 'antd/lib/modal';
import Row from 'antd/lib/row';
import Select from 'antd/lib/select';
import Space from 'antd/lib/space';
import Table, { ColumnsType } from 'antd/lib/table';
import Tag from 'antd/lib/tag';
import Typography from 'antd/lib/typography';
import message from 'antd/lib/message';
import {
    BookOutlined,
    PlusOutlined,
    ReloadOutlined,
    WarningOutlined,
} from '@ant-design/icons';

import {
    createPrecedent,
    fetchPrecedentMatches,
    fetchTeamQualityInsights,
    PrecedentConflictPair,
    PrecedentSummary,
    RulingPrecedentItem,
} from './utils/precedents-client';

const { Text } = Typography;

export interface PrecedentsManagerPanelProps {
    taskId?: number | null;
    canCreate?: boolean;
}

const DEFECT_CODE_OPTIONS = [
    { value: '', label: 'Tất cả loại lỗi' },
    { value: 'GEO-SIZE', label: 'GEO-SIZE · Kích thước hộp 3D' },
    { value: 'GEO-POS', label: 'GEO-POS · Vị trí tâm hộp 3D' },
    { value: 'GEO-YAW', label: 'GEO-YAW · Góc xoay / Hướng đầu xe' },
    { value: 'EXI-MISS', label: 'EXI-MISS · Thiếu đối tượng' },
    { value: 'EXI-FP', label: 'EXI-FP · Hộp thừa / Báo nhầm' },
    { value: 'CLS-LABEL', label: 'CLS-LABEL · Sai nhãn phân lớp' },
    { value: 'CLS-UNCL', label: 'CLS-UNCL · Tình huống mơ hồ' },
    { value: 'CLS-UNK', label: 'CLS-UNK · Đối tượng chưa rõ lớp' },
    { value: 'TRK-SW', label: 'TRK-SW · Đổi nhầm Track ID' },
];

export default function PrecedentsManagerPanel({
    taskId = null,
    canCreate = true,
}: PrecedentsManagerPanelProps): JSX.Element {
    const [loading, setLoading] = useState(false);
    const [precedents, setPrecedents] = useState<RulingPrecedentItem[]>([]);
    const [summary, setSummary] = useState<PrecedentSummary | null>(null);
    const [searchQ, setSearchQ] = useState('');
    const [defectFilter, setDefectFilter] = useState('');

    const [createOpen, setCreateOpen] = useState(false);
    const [saving, setSaving] = useState(false);
    const [formDefectCode, setFormDefectCode] = useState('CLS-UNCL');
    const [formLabel, setFormLabel] = useState('');
    const [formTags, setFormTags] = useState('');
    const [formDecision, setFormDecision] = useState('');
    const [formRule, setFormRule] = useState('');
    const [formBefore, setFormBefore] = useState('');
    const [formAfter, setFormAfter] = useState('');
    const [formConflictGroup, setFormConflictGroup] = useState('');

    const loadData = useCallback(async () => {
        setLoading(true);
        try {
            const [listResp, insightsResp] = await Promise.all([
                fetchPrecedentMatches({
                    taskId,
                    defectCode: defectFilter || undefined,
                    q: searchQ.trim() || undefined,
                    limit: 50,
                }),
                fetchTeamQualityInsights(typeof taskId === 'number' ? { taskId } : undefined),
            ]);
            setPrecedents(listResp.library || listResp.matches || []);
            setSummary(insightsResp.precedent_metrics || null);
        } catch (err: any) {
            message.error(`Không thể tải thư viện tiền lệ: ${err?.message ?? err}`);
        } finally {
            setLoading(false);
        }
    }, [taskId, defectFilter, searchQ]);

    useEffect(() => {
        void loadData();
    }, [loadData]);

    const handleOpenNew = (conflict?: PrecedentConflictPair): void => {
        if (conflict) {
            setFormDefectCode(conflict.defect_code || 'CLS-UNCL');
            setFormTags((conflict.shared_tags || []).join(', '));
            setFormConflictGroup(`settled:${conflict.precedents.map((p) => p.code).join('+')}`);
            setFormDecision('');
            setFormRule(`Giải quyết xung đột (${conflict.reason}): `);
            setFormBefore('');
            setFormAfter('');
        } else {
            setFormDefectCode('CLS-UNCL');
            setFormLabel('');
            setFormTags('');
            setFormDecision('');
            setFormRule('');
            setFormBefore('');
            setFormAfter('');
            setFormConflictGroup('');
        }
        setCreateOpen(true);
    };

    const handleCreateSubmit = async (): Promise<void> => {
        if (!formDecision.trim()) {
            message.warning('Vui lòng nhập quyết định phán quyết cho tiền lệ.');
            return;
        }
        const beforeAfter: Record<string, string> = {};
        if (formBefore.trim()) beforeAfter.before = formBefore.trim();
        if (formAfter.trim()) beforeAfter.after = formAfter.trim();
        setSaving(true);
        try {
            await createPrecedent({
                task_id: taskId,
                defect_code: formDefectCode || undefined,
                object_label: formLabel.trim() || undefined,
                situation_tags: formTags.split(',').map((t) => t.trim()).filter(Boolean),
                decision: formDecision.trim(),
                guideline_rule: formRule.trim() || undefined,
                before_after_example: Object.keys(beforeAfter).length > 0 ? beforeAfter : undefined,
                conflict_group: formConflictGroup.trim() || undefined,
            });
            message.success('Đã lưu tiền lệ phán quyết');
            setCreateOpen(false);
            await loadData();
        } catch (err: any) {
            message.error(`Không thể lưu tiền lệ: ${err?.message ?? err}`);
        } finally {
            setSaving(false);
        }
    };

    const columns: ColumnsType<RulingPrecedentItem> = [
        {
            title: 'Mã tiền lệ',
            dataIndex: 'code',
            width: 115,
            render: (v: string) => <Tag color='blue' style={{ fontFamily: 'monospace', margin: 0 }}>{v}</Tag>,
        },
        {
            title: 'Mã lỗi & Nhãn',
            width: 155,
            render: (_: any, row: RulingPrecedentItem) => (
                <Space size={4} wrap>
                    {row.defect_code && <Tag style={{ margin: 0 }}>{row.defect_code}</Tag>}
                    {row.object_label && <Tag color='geekblue' style={{ margin: 0 }}>{row.object_label}</Tag>}
                </Space>
            ),
        },
        {
            title: 'Phán quyết, Quy chuẩn & Ví dụ',
            render: (_: any, row: RulingPrecedentItem) => {
                const ex = row.before_after_example || {};
                return (
                    <div>
                        <div style={{ fontWeight: 600 }}>{row.decision}</div>
                        {row.guideline_rule && <Text type='secondary' style={{ fontSize: 12 }}>{row.guideline_rule}</Text>}
                        {(ex.before || ex.after) && (
                            <div style={{ fontSize: 11.5, color: '#4338ca', marginTop: 2 }}>
                                {ex.before ? `Trước: ${ex.before}` : ''}
                                {ex.before && ex.after ? ' → ' : ''}
                                {ex.after ? `Sau: ${ex.after}` : ''}
                            </div>
                        )}
                        <div style={{ marginTop: 3 }}>
                            {(row.situation_tags || []).map((t) => (
                                <Tag key={t} style={{ fontSize: 10.5, margin: '0 3px 2px 0' }}>{t}</Tag>
                            ))}
                        </div>
                    </div>
                );
            },
        },
        {
            title: 'Trích dẫn',
            dataIndex: 'citation_count',
            width: 85,
            align: 'center',
            render: (n: number) => <Tag color={n >= 3 ? 'volcano' : n > 0 ? 'green' : 'default'}>{`${n}×`}</Tag>,
        },
        {
            title: 'Người chốt / Ngày',
            width: 145,
            render: (_: any, row: RulingPrecedentItem) => (
                <div style={{ fontSize: 11.5 }}>
                    <div>{row.decided_by || '—'}</div>
                    {row.decided_at && (
                        <Text type='secondary' style={{ fontSize: 10.5 }}>
                            {row.decided_at.slice(0, 10)}
                        </Text>
                    )}
                </div>
            ),
        },
    ];

    const citedReopenPct = summary?.cited_reopen_rate !== null && summary?.cited_reopen_rate !== undefined ?
        `${Math.round(summary.cited_reopen_rate * 100)}%` :
        '—';
    const uncitedReopenPct = summary?.uncited_reopen_rate !== null && summary?.uncited_reopen_rate !== undefined ?
        `${Math.round(summary.uncited_reopen_rate * 100)}%` :
        '—';

    return (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
            <Row gutter={[12, 12]}>
                <Col xs={12} sm={6}>
                    <Card size='small'>
                        <Text type='secondary'>Tiền lệ đang áp dụng</Text>
                        <div style={{ fontSize: 22, fontWeight: 700 }}>{summary?.total_precedents ?? precedents.length}</div>
                    </Card>
                </Col>
                <Col xs={12} sm={6}>
                    <Card size='small'>
                        <Text type='secondary'>Mở lại (Có / Không trích dẫn)</Text>
                        <div style={{ fontSize: 20, fontWeight: 700 }}>
                            {`${citedReopenPct} so với ${uncitedReopenPct}`}
                        </div>
                    </Card>
                </Col>
                <Col xs={12} sm={6}>
                    <Card size='small'>
                        <Text type='secondary'>Ca biên chưa có tiền lệ</Text>
                        <div style={{ fontSize: 22, fontWeight: 700, color: '#7c3aed' }}>
                            {summary?.unmatched_escalated_count ?? 0}
                        </div>
                    </Card>
                </Col>
                <Col xs={12} sm={6}>
                    <Card size='small'>
                        <Text type='secondary'>Xung đột tiền lệ</Text>
                        <div style={{ fontSize: 22, fontWeight: 700, color: (summary?.conflicts_count ?? 0) > 0 ? '#dc2626' : '#16a34a' }}>
                            {summary?.conflicts_count ?? 0}
                        </div>
                    </Card>
                </Col>
            </Row>

            {summary && (summary.conflicts || []).length > 0 && (
                <Card
                    size='small'
                    title={(
                        <Space>
                            <WarningOutlined style={{ color: '#dc2626' }} />
                            <span>Tiền lệ xung đột</span>
                        </Space>
                    )}
                >
                    <Space direction='vertical' style={{ width: '100%' }}>
                        {summary.conflicts.map((conflict, idx) => (
                            <Alert
                                key={`conflict-${idx}`}
                                type='warning'
                                showIcon
                                message={`${conflict.defect_code} · thẻ tình huống: ${(conflict.shared_tags || []).join(', ') || 'không có'}`}
                                description={(
                                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 12 }}>
                                        <span>
                                            {conflict.precedents.map((p) => `${p.code}: "${p.decision}"`).join(' ⚔ ')}
                                        </span>
                                        {canCreate && (
                                            <Button size='small' type='primary' onClick={() => handleOpenNew(conflict)}>
                                                Chốt phán quyết mới
                                            </Button>
                                        )}
                                    </div>
                                )}
                            />
                        ))}
                    </Space>
                </Card>
            )}

            {summary && (summary.top_cited || []).some((p) => p.citation_count >= 3) && (
                <Card size='small' title='Tiền lệ trích dẫn nhiều'>
                    <Space wrap>
                        {summary.top_cited
                            .filter((p) => p.citation_count >= 3)
                            .map((p) => (
                                <Tag key={p.id} color='volcano'>
                                    {`${p.code} (${p.citation_count}× · ${p.defect_code || 'Quy chuẩn'}): ${p.decision}`}
                                </Tag>
                            ))}
                    </Space>
                </Card>
            )}

            {summary && (summary.by_defect_code || []).length > 0 && (
                <Card size='small' title='Tỷ lệ mở lại theo mã lỗi (Có / Không trích dẫn)'>
                    <Table
                        size='small'
                        rowKey='defect_code'
                        pagination={false}
                        dataSource={summary.by_defect_code}
                        columns={[
                            { title: 'Mã lỗi', dataIndex: 'defect_code', width: 130 },
                            { title: 'Không trích dẫn', dataIndex: 'uncited_count', width: 115 },
                            {
                                title: 'Mở lại (Không TD)',
                                dataIndex: 'uncited_reopen_rate',
                                render: (r: number | null) => (r !== null ? `${Math.round(r * 100)}%` : '—'),
                            },
                            { title: 'Có trích dẫn', dataIndex: 'cited_count', width: 105 },
                            {
                                title: 'Mở lại (Có TD)',
                                dataIndex: 'cited_reopen_rate',
                                render: (r: number | null) => (r !== null ? `${Math.round(r * 100)}%` : '—'),
                            },
                        ]}
                    />
                </Card>
            )}

            <Card
                size='small'
                title={(
                    <Space>
                        <BookOutlined />
                        <span>Thư viện tiền lệ phán quyết</span>
                    </Space>
                )}
                extra={(
                    <Space>
                        <Input
                            size='small'
                            allowClear
                            placeholder='Tìm quy chuẩn, thẻ, phán quyết...'
                            style={{ width: 220 }}
                            value={searchQ}
                            onChange={(e) => setSearchQ(e.target.value)}
                        />
                        <Select
                            size='small'
                            style={{ width: 215 }}
                            value={defectFilter}
                            onChange={(v) => setDefectFilter(v)}
                            options={DEFECT_CODE_OPTIONS}
                        />
                        <Button size='small' icon={<ReloadOutlined />} loading={loading} onClick={() => { void loadData(); }}>
                            Làm mới
                        </Button>
                        {canCreate && (
                            <Button size='small' type='primary' icon={<PlusOutlined />} onClick={() => handleOpenNew()}>
                                Tạo tiền lệ mới
                            </Button>
                        )}
                    </Space>
                )}
            >
                <Table
                    size='small'
                    rowKey='id'
                    loading={loading}
                    dataSource={precedents}
                    columns={columns}
                    pagination={{ pageSize: 12 }}
                    locale={{ emptyText: <Empty description='Chưa có tiền lệ phán quyết nào được ghi nhận.' /> }}
                />
            </Card>

            <Modal
                open={createOpen}
                title='Tạo / Phân xử tiền lệ phán quyết'
                okText='Lưu tiền lệ'
                cancelText='Hủy'
                okButtonProps={{ loading: saving }}
                onOk={() => { void handleCreateSubmit(); }}
                onCancel={() => setCreateOpen(false)}
            >
                <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
                    <div>
                        <Text strong>Loại lỗi</Text>
                        <Select
                            size='small'
                            style={{ width: '100%' }}
                            value={formDefectCode}
                            onChange={setFormDefectCode}
                            options={DEFECT_CODE_OPTIONS.filter((o) => o.value !== '')}
                        />
                    </div>
                    <div>
                        <Text strong>Nhãn phân lớp áp dụng (tùy chọn)</Text>
                        <Input
                            size='small'
                            placeholder='VD: Vehicle, Pedestrian, Cyclist'
                            value={formLabel}
                            onChange={(e) => setFormLabel(e.target.value)}
                        />
                    </div>
                    <div>
                        <Text strong>Quyết định chuẩn hóa</Text>
                        <Input
                            size='small'
                            placeholder='VD: Gộp đầu kéo và rơ-moóc gắn liền thành một hộp Vehicle'
                            value={formDecision}
                            onChange={(e) => setFormDecision(e.target.value)}
                        />
                    </div>
                    <div>
                        <Text strong>Quy tắc hướng dẫn</Text>
                        <Input.TextArea
                            rows={2}
                            size='small'
                            placeholder='Quy chuẩn ngắn gọn để đối chiếu khi duyệt QC...'
                            value={formRule}
                            onChange={(e) => setFormRule(e.target.value)}
                        />
                    </div>
                    <div>
                        <Text strong>Thẻ tình huống (phân cách bằng dấu phẩy)</Text>
                        <Input
                            size='small'
                            placeholder='VD: occluded, sparse_points, trailer, edge_of_range'
                            value={formTags}
                            onChange={(e) => setFormTags(e.target.value)}
                        />
                    </div>
                    <div>
                        <Text strong>Ví dụ trước khi sửa (tùy chọn)</Text>
                        <Input
                            size='small'
                            placeholder='VD: Gán nhãn chỉ đóng hộp đầu kéo, bỏ sót rơ-moóc'
                            value={formBefore}
                            onChange={(e) => setFormBefore(e.target.value)}
                        />
                    </div>
                    <div>
                        <Text strong>Ví dụ sau khi sửa (tùy chọn)</Text>
                        <Input
                            size='small'
                            placeholder='VD: Đóng một hộp 3D Vehicle bao trọn đầu kéo + rơ-moóc'
                            value={formAfter}
                            onChange={(e) => setFormAfter(e.target.value)}
                        />
                    </div>
                </div>
            </Modal>
        </div>
    );
}
