// Copyright (C) CVAT.ai Corporation
//
// SPDX-License-Identifier: MIT

import React, {
    useCallback, useEffect, useMemo, useState,
} from 'react';
import Alert from 'antd/lib/alert';
import Button from 'antd/lib/button';
import Card from 'antd/lib/card';
import Checkbox from 'antd/lib/checkbox';
import Input from 'antd/lib/input';
import Modal from 'antd/lib/modal';
import Select from 'antd/lib/select';
import Space from 'antd/lib/space';
import Switch from 'antd/lib/switch';
import Table, { ColumnsType } from 'antd/lib/table';
import Tag from 'antd/lib/tag';
import Typography from 'antd/lib/typography';
import message from 'antd/lib/message';
import {
    LockOutlined,
    PlusOutlined,
    ReloadOutlined,
    RollbackOutlined,
    SaveOutlined,
    SearchOutlined,
} from '@ant-design/icons';

import { QcRoleType } from './utils/issue-taxonomy';
import {
    canEditDefectTaxonomy,
    canViewDefectExplorer,
    fetchManagedTaxonomy,
    inferPrimaryCategoryFromCode,
    ManagedTaxonomyCodeRow,
    ManagedTaxonomyPayload,
    sanitizeExplorerText,
    saveManagedTaxonomy,
} from './utils/defect-explorer-client';

const { Text } = Typography;

export interface TaxonomyTaskOption {
    task_id: number;
    task_name: string;
}

export interface TaxonomyJobOption {
    job_id: number;
    task_id?: number;
    start_frame?: number;
    stop_frame?: number;
}

export interface QcTaxonomyManagerProps {
    userRole: QcRoleType | string | null | undefined;
    tasks?: TaxonomyTaskOption[];
    jobs?: TaxonomyJobOption[];
    initialTaskId?: number;
    initialJobId?: number;
    lockedTaskId?: number;
    lockedJobId?: number;
    onSaved?: (payload: ManagedTaxonomyPayload) => void;
}

export interface QcTaxonomyModalProps extends QcTaxonomyManagerProps {
    open: boolean;
    onClose: () => void;
    taskId?: number;
    jobId?: number;
}

export type TaxonomyPrefixKey = 'GEO' | 'EXI' | 'CLS' | 'LOG' | 'TRK';

export const TAXONOMY_PREFIX_OPTIONS: ReadonlyArray<{
    prefix: TaxonomyPrefixKey;
    primaryCategory: string;
    label: string;
}> = [
    { prefix: 'GEO', primaryCategory: 'E3', label: 'GEO → E3 · Sai hình học hộp 3D' },
    { prefix: 'EXI', primaryCategory: 'E1', label: 'EXI → E1 · Thiếu / Thừa đối tượng' },
    { prefix: 'CLS', primaryCategory: 'E2', label: 'CLS → E2 · Sai nhãn phân lớp' },
    { prefix: 'LOG', primaryCategory: 'E5', label: 'LOG → E5 · Vi phạm quy tắc / logic' },
    { prefix: 'TRK', primaryCategory: 'E6', label: 'TRK → E6 · Lỗi theo vết (Tracking)' },
];

function formatSeverityLabel(s?: string | null): string {
    switch ((s || '').trim().toLowerCase()) {
        case 'critical': return 'Nghiêm trọng';
        case 'minor': return 'Nhẹ';
        case 'major': return 'Nặng';
        default: return s || 'Nặng';
    }
}

export function QcTaxonomyManager({
    userRole,
    tasks = [],
    initialTaskId,
    initialJobId,
    lockedTaskId,
    lockedJobId,
    onSaved,
}: QcTaxonomyManagerProps): JSX.Element {
    const canView = canViewDefectExplorer(userRole);
    const canEdit = canEditDefectTaxonomy(userRole);

    const [selectedTaskId, setSelectedTaskId] = useState<number | undefined>(lockedTaskId ?? initialTaskId);
    const [selectedJobId, setSelectedJobId] = useState<number | undefined>(lockedJobId ?? initialJobId);
    const [loading, setLoading] = useState(false);
    const [saving, setSaving] = useState(false);
    const [codes, setCodes] = useState<ManagedTaxonomyCodeRow[]>([]);
    const [searchQ, setSearchQ] = useState('');
    const [applyToTask, setApplyToTask] = useState(false);

    const [newPrefix, setNewPrefix] = useState<TaxonomyPrefixKey>('GEO');
    const [newCode, setNewCode] = useState('');
    const [newName, setNewName] = useState('');
    const [newSeverity, setNewSeverity] = useState<'minor' | 'major' | 'critical'>('major');

    useEffect(() => {
        if (lockedTaskId !== undefined) setSelectedTaskId(lockedTaskId);
        if (lockedJobId !== undefined) setSelectedJobId(lockedJobId);
    }, [lockedTaskId, lockedJobId]);

    const load = useCallback(async () => {
        if (!canView) return;
        setLoading(true);
        try {
            const payload = await fetchManagedTaxonomy({
                jobId: selectedJobId,
                taskId: selectedTaskId,
                includeDisabled: true,
            });
            setCodes(payload.codes || []);
        } catch (err: any) {
            message.error(`Không thể tải danh mục mã lỗi: ${err?.message ?? err}`);
        } finally {
            setLoading(false);
        }
    }, [canView, selectedJobId, selectedTaskId]);

    useEffect(() => {
        void load();
    }, [load]);

    const filteredCodes = useMemo(() => {
        const needle = searchQ.trim().toLowerCase();
        if (!needle) return codes;
        return codes.filter((c) => (
            c.code.toLowerCase().includes(needle) ||
            c.name.toLowerCase().includes(needle) ||
            (c.category || '').toLowerCase().includes(needle)
        ));
    }, [codes, searchQ]);

    const handleAddRow = (): void => {
        const rawCode = (newCode.trim() || `${newPrefix}-CUSTOM`).toUpperCase();
        if (!newName.trim()) {
            message.warning('Vui lòng nhập tên / mô tả lỗi.');
            return;
        }
        if (codes.some((c) => c.code.toUpperCase() === rawCode)) {
            message.warning(`Mã lỗi ${rawCode} đã tồn tại.`);
            return;
        }
        const prefixOpt = TAXONOMY_PREFIX_OPTIONS.find((p) => p.prefix === newPrefix);
        setCodes((prev) => [
            ...prev,
            {
                code: rawCode,
                name: sanitizeExplorerText(newName.trim()),
                category: prefixOpt?.primaryCategory || inferPrimaryCategoryFromCode(rawCode) || 'E3',
                owner: 'annotator',
                severity: newSeverity,
                enabled: true,
            },
        ]);
        setNewCode('');
        setNewName('');
    };

    const handleSave = async (): Promise<void> => {
        if (!canEdit) return;
        setSaving(true);
        try {
            const payload = await saveManagedTaxonomy({
                jobId: selectedJobId,
                taskId: selectedTaskId,
                applyToTask,
                codes,
            });
            setCodes(payload.codes || []);
            window.dispatchEvent(new CustomEvent('cvat-ext:taxonomy-updated', {
                detail: { taskId: selectedTaskId, jobId: selectedJobId },
            }));
            onSaved?.(payload);
            message.success('Đã lưu danh mục mã lỗi');
        } catch (err: any) {
            message.error(`Lưu thất bại: ${err?.message ?? err}`);
        } finally {
            setSaving(false);
        }
    };

    const handleReset = async (): Promise<void> => {
        if (!canEdit) return;
        setSaving(true);
        try {
            const payload = await saveManagedTaxonomy({
                jobId: selectedJobId,
                taskId: selectedTaskId,
                applyToTask,
                reset: true,
            });
            setCodes(payload.codes || []);
            window.dispatchEvent(new CustomEvent('cvat-ext:taxonomy-updated', {
                detail: { taskId: selectedTaskId, jobId: selectedJobId },
            }));
            message.info('Đã khôi phục danh mục mã lỗi mặc định');
        } catch (err: any) {
            message.error(`Khôi phục thất bại: ${err?.message ?? err}`);
        } finally {
            setSaving(false);
        }
    };

    if (!canView) {
        return <Alert type='warning' showIcon message='Cần vai trò giám sát QC để xem danh mục mã lỗi.' />;
    }

    const columns: ColumnsType<ManagedTaxonomyCodeRow> = [
        {
            title: 'Mã lỗi',
            dataIndex: 'code',
            width: 120,
            render: (v: string) => <Tag style={{ fontFamily: 'monospace', margin: 0 }}>{v}</Tag>,
        },
        {
            title: 'Nhóm',
            dataIndex: 'category',
            width: 90,
            render: (v: string, row) => <Tag color='blue' style={{ margin: 0 }}>{v || inferPrimaryCategoryFromCode(row.code)}</Tag>,
        },
        {
            title: 'Tên lỗi / Mô tả',
            dataIndex: 'name',
            render: (v: string, row) => (canEdit ? (
                <Input
                    size='small'
                    value={v}
                    onChange={(e) => setCodes((prev) => prev.map((c) => (
                        c.code === row.code ? { ...c, name: e.target.value } : c
                    )))}
                />
            ) : <span>{sanitizeExplorerText(v)}</span>),
        },
        {
            title: 'Mức độ',
            dataIndex: 'severity',
            width: 130,
            render: (v: string, row) => (canEdit ? (
                <Select
                    size='small'
                    value={v}
                    style={{ width: 112 }}
                    options={[
                        { value: 'minor', label: 'Nhẹ' },
                        { value: 'major', label: 'Nặng' },
                        { value: 'critical', label: 'Nghiêm trọng' },
                    ]}
                    onChange={(val) => setCodes((prev) => prev.map((c) => (
                        c.code === row.code ? { ...c, severity: val } : c
                    )))}
                />
            ) : <Tag>{formatSeverityLabel(v)}</Tag>),
        },
        {
            title: 'Bật',
            dataIndex: 'enabled',
            width: 80,
            align: 'center',
            render: (v: boolean, row) => (
                <Switch
                    size='small'
                    checked={v}
                    disabled={!canEdit}
                    onChange={(checked) => setCodes((prev) => prev.map((c) => (
                        c.code === row.code ? { ...c, enabled: checked } : c
                    )))}
                />
            ),
        },
    ];

    return (
        <div className='cvat-qc-taxonomy-manager'>
            <Card
                size='small'
                title={(
                    <Space>
                        <span>Danh mục mã lỗi QC</span>
                        {!canEdit && (
                            <Tag icon={<LockOutlined />} color='default'>
                                Chỉ xem (QC Lv2 / PM được sửa)
                            </Tag>
                        )}
                    </Space>
                )}
                extra={(
                    <Space wrap>
                        {!lockedTaskId && tasks.length > 0 && (
                            <Select
                                size='small'
                                allowClear
                                placeholder='Toàn cục / Tất cả Task'
                                style={{ width: 185 }}
                                value={selectedTaskId}
                                onChange={(v) => setSelectedTaskId(v)}
                                options={tasks.map((t) => ({ value: t.task_id, label: `#${t.task_id} ${t.task_name}` }))}
                            />
                        )}
                        <Input
                            size='small'
                            prefix={<SearchOutlined />}
                            placeholder='Lọc mã lỗi...'
                            style={{ width: 160 }}
                            value={searchQ}
                            onChange={(e) => setSearchQ(e.target.value)}
                        />
                        <Button size='small' icon={<ReloadOutlined />} loading={loading} onClick={() => { void load(); }} />
                        {canEdit && (
                            <>
                                <Checkbox checked={applyToTask} onChange={(e) => setApplyToTask(e.target.checked)}>
                                    Áp dụng cho cả Task
                                </Checkbox>
                                <Button size='small' icon={<RollbackOutlined />} loading={saving} onClick={() => { void handleReset(); }}>
                                    Mặc định
                                </Button>
                                <Button size='small' type='primary' icon={<SaveOutlined />} loading={saving} onClick={() => { void handleSave(); }}>
                                    Lưu
                                </Button>
                            </>
                        )}
                    </Space>
                )}
            >
                {canEdit && (
                    <div style={{ display: 'flex', gap: 6, marginBottom: 10, flexWrap: 'wrap' }}>
                        <Select
                            size='small'
                            value={newPrefix}
                            style={{ width: 230 }}
                            onChange={setNewPrefix}
                            options={TAXONOMY_PREFIX_OPTIONS.map((o) => ({ value: o.prefix, label: o.label }))}
                        />
                        <Input
                            size='small'
                            placeholder='Mã phụ (VD: GEO-ROOF)'
                            style={{ width: 155 }}
                            value={newCode}
                            onChange={(e) => setNewCode(e.target.value)}
                        />
                        <Input
                            size='small'
                            placeholder='Mô tả lỗi...'
                            style={{ flex: 1, minWidth: 180 }}
                            value={newName}
                            onChange={(e) => setNewName(e.target.value)}
                        />
                        <Select
                            size='small'
                            value={newSeverity}
                            style={{ width: 115 }}
                            onChange={setNewSeverity}
                            options={[
                                { value: 'minor', label: 'Nhẹ' },
                                { value: 'major', label: 'Nặng' },
                                { value: 'critical', label: 'Nghiêm trọng' },
                            ]}
                        />
                        <Button size='small' type='dashed' icon={<PlusOutlined />} onClick={handleAddRow}>
                            Thêm mã
                        </Button>
                    </div>
                )}

                <Table
                    size='small'
                    rowKey='code'
                    loading={loading}
                    dataSource={filteredCodes}
                    columns={columns}
                    pagination={{ pageSize: 15 }}
                />
            </Card>
        </div>
    );
}

export function QcTaxonomyModal({
    open,
    onClose,
    taskId,
    jobId,
    ...rest
}: QcTaxonomyModalProps): JSX.Element {
    return (
        <Modal
            open={open}
            title='Tra cứu Danh mục mã lỗi'
            footer={null}
            width={920}
            onCancel={onClose}
        >
            <QcTaxonomyManager
                lockedTaskId={taskId}
                lockedJobId={jobId}
                {...rest}
            />
        </Modal>
    );
}

export default QcTaxonomyManager;
