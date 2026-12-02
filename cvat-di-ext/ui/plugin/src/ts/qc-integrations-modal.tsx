// Copyright (C) CVAT.ai Corporation
//
// SPDX-License-Identifier: MIT

import React, {
    useCallback, useEffect, useState,
} from 'react';
import Alert from 'antd/lib/alert';
import Button from 'antd/lib/button';
import Checkbox from 'antd/lib/checkbox';
import Input from 'antd/lib/input';
import Modal from 'antd/lib/modal';
import Popconfirm from 'antd/lib/popconfirm';
import Radio from 'antd/lib/radio';
import Select from 'antd/lib/select';
import Spin from 'antd/lib/spin';
import Tag from 'antd/lib/tag';
import Text from 'antd/lib/typography/Text';
import message from 'antd/lib/message';

import {
    CustomToolConfig,
    CustomToolRunResult,
    CustomToolType,
    IntegrationScope,
    QcIntegrationsPayload,
    STAGE_WEBHOOK_EVENT_OPTIONS,
    StageWebhookEvent,
    WebhookConfig,
    deleteCustomToolConfig,
    deleteWebhookConfig,
    fetchQcIntegrations,
    pingWebhookConfig,
    saveCustomToolConfig,
    saveWebhookConfig,
} from './utils/qc-integrations';

type AutomationTabKey = 'execute' | 'tools' | 'webhooks';

export interface QcAutomationPanelProps {
    active?: boolean;
    jobId?: number | undefined;
    taskId?: number | null;
    pipelineStep?: string;
    canExecuteTools: boolean;
    canManageIntegrations: boolean;
    initialTab?: AutomationTabKey;
    compact?: boolean;
    onRunAutoCheck?: () => Promise<void>;
    onRunPreQcIngest?: () => Promise<void>;
    onReleasePreQc?: () => void;
    onExecuteCustomTool?: (tool: CustomToolConfig, params?: Record<string, any>) => Promise<CustomToolRunResult | null | void>;
    onOpenThresholds?: () => void;
    extraFooter?: React.ReactNode;
}

interface QcIntegrationsModalProps {
    open: boolean;
    jobId: number | undefined;
    taskId?: number | null;
    pipelineStep?: string;
    canExecuteTools: boolean;
    canManageIntegrations: boolean;
    initialTab?: AutomationTabKey;
    onClose: () => void;
    onRunAutoCheck: () => Promise<void>;
    onRunPreQcIngest: () => Promise<void>;
    onReleasePreQc?: () => void;
    onExecuteCustomTool: (tool: CustomToolConfig, params?: Record<string, any>) => Promise<CustomToolRunResult | null | void>;
    onOpenThresholds?: () => void;
    extraFooter?: React.ReactNode;
}

const DEFAULT_EVENTS: StageWebhookEvent[] = STAGE_WEBHOOK_EVENT_OPTIONS.map((opt) => opt.value);

function formatToolTypeLabel(t: CustomToolType | string): string {
    switch (t) {
        case 'qa': return 'Kiểm tra QA';
        case 'prelabel': return 'Nhãn tự động';
        case 'both': return 'Cả hai';
        default: return t;
    }
}

export function QcAutomationPanel({
    active = true,
    jobId,
    taskId = null,
    pipelineStep,
    canExecuteTools,
    canManageIntegrations,
    initialTab = 'execute',
    onRunAutoCheck,
    onRunPreQcIngest,
    onReleasePreQc,
    onExecuteCustomTool,
    onOpenThresholds,
    extraFooter,
}: QcAutomationPanelProps): JSX.Element {
    const [tab, setTab] = useState<AutomationTabKey>(initialTab);
    const [loading, setLoading] = useState(false);
    const [data, setData] = useState<QcIntegrationsPayload | null>(null);
    const [runningId, setRunningId] = useState<string | null>(null);

    const [toolName, setToolName] = useState('');
    const [toolType, setToolType] = useState<CustomToolType>('qa');
    const [toolUrl, setToolUrl] = useState('');
    const [toolScope, setToolScope] = useState<IntegrationScope>('global');
    const [toolSaving, setToolSaving] = useState(false);

    const [whName, setWhName] = useState('');
    const [whUrl, setWhUrl] = useState('');
    const [whEvents, setWhEvents] = useState<StageWebhookEvent[]>(DEFAULT_EVENTS);
    const [whSaving, setWhSaving] = useState(false);

    const load = useCallback(async () => {
        if (!active) return;
        setLoading(true);
        try {
            const payload = await fetchQcIntegrations(jobId, { taskId, includeAll: true });
            setData(payload);
        } finally {
            setLoading(false);
        }
    }, [active, jobId, taskId]);

    useEffect(() => {
        void load();
    }, [load]);

    const handleRunTool = async (tool: CustomToolConfig): Promise<void> => {
        if (!onExecuteCustomTool) return;
        setRunningId(tool.id);
        try {
            await onExecuteCustomTool(tool);
            await load();
        } finally {
            setRunningId(null);
        }
    };

    const handleSaveTool = async (): Promise<void> => {
        if (!toolName.trim() || !toolUrl.trim()) {
            message.warning('Vui lòng nhập tên công cụ và URL đích.');
            return;
        }
        setToolSaving(true);
        try {
            await saveCustomToolConfig({
                name: toolName.trim(),
                tool_type: toolType,
                endpoint_url: toolUrl.trim(),
                scope: toolScope,
                task_ids: toolScope === 'task' && typeof taskId === 'number' ? [taskId] : [],
                enabled: true,
            }, { jobId, taskId });
            setToolName('');
            setToolUrl('');
            message.success('Đã lưu công cụ');
            await load();
        } catch (err: any) {
            message.error(`Không thể lưu công cụ: ${err?.message ?? err}`);
        } finally {
            setToolSaving(false);
        }
    };

    const handleSaveWebhook = async (): Promise<void> => {
        if (!whName.trim() || !whUrl.trim()) {
            message.warning('Vui lòng nhập tên Webhook và URL nhận.');
            return;
        }
        setWhSaving(true);
        try {
            await saveWebhookConfig({
                name: whName.trim(),
                target_url: whUrl.trim(),
                events: whEvents,
                scope: taskId ? 'task' : 'global',
                task_ids: taskId ? [taskId] : [],
                enabled: true,
            }, { jobId, taskId });
            setWhName('');
            setWhUrl('');
            message.success('Đã lưu Webhook');
            await load();
        } catch (err: any) {
            message.error(`Không thể lưu Webhook: ${err?.message ?? err}`);
        } finally {
            setWhSaving(false);
        }
    };

    const tools = data?.tools || [];
    const webhooks = data?.webhooks || [];

    return (
        <div className='cvat-qc-automation-panel'>
            <Radio.Group
                size='small'
                optionType='button'
                buttonStyle='solid'
                value={tab}
                onChange={(e) => setTab(e.target.value as AutomationTabKey)}
            >
                <Radio.Button value='execute'>Chạy kiểm tra</Radio.Button>
                <Radio.Button value='tools'>{`Công cụ (${tools.length})`}</Radio.Button>
                <Radio.Button value='webhooks'>{`Webhook (${webhooks.length})`}</Radio.Button>
            </Radio.Group>

            {loading && !data ? <Spin size='small' /> : null}

            {tab === 'execute' && (
                <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                    {pipelineStep === 'pre_qc' && onRunPreQcIngest && (
                        <Button
                            size='small'
                            loading={runningId === 'preqc'}
                            disabled={!canExecuteTools}
                            onClick={async () => {
                                setRunningId('preqc');
                                try {
                                    await onRunPreQcIngest();
                                } finally {
                                    setRunningId(null);
                                }
                            }}
                        >
                            Chạy Tiền QC
                        </Button>
                    )}
                    {pipelineStep === 'pre_qc' && onReleasePreQc && (
                        <Button size='small' type='primary' onClick={onReleasePreQc}>
                            Giao Annotator
                        </Button>
                    )}
                    {onRunAutoCheck && (
                        <Button
                            size='small'
                            type='primary'
                            loading={runningId === 'autocheck'}
                            disabled={!canExecuteTools}
                            onClick={async () => {
                                setRunningId('autocheck');
                                try {
                                    await onRunAutoCheck();
                                } finally {
                                    setRunningId(null);
                                }
                            }}
                        >
                            Kiểm tra tự động 3D
                        </Button>
                    )}
                    {onOpenThresholds && (
                        <Button size='small' onClick={onOpenThresholds}>
                            Ngưỡng kiểm tra
                        </Button>
                    )}

                    {tools.length > 0 && (
                        <div style={{ display: 'flex', flexDirection: 'column', gap: 6, marginTop: 4 }}>
                            <Text strong style={{ fontSize: 11.5 }}>Công cụ ngoài</Text>
                            {tools.map((t) => (
                                <div
                                    key={t.id}
                                    style={{
                                        display: 'flex',
                                        alignItems: 'center',
                                        justifyContent: 'space-between',
                                        padding: '6px 8px',
                                        border: '1px solid #e5e7eb',
                                        borderRadius: 5,
                                    }}
                                >
                                    <div>
                                        <div style={{ fontWeight: 600, fontSize: 12 }}>{t.name}</div>
                                        <Tag style={{ margin: 0 }}>{formatToolTypeLabel(t.tool_type)}</Tag>
                                    </div>
                                    <Button
                                        size='small'
                                        loading={runningId === t.id}
                                        disabled={!canExecuteTools || !onExecuteCustomTool || !t.effective_enabled}
                                        onClick={() => { void handleRunTool(t); }}
                                    >
                                        Chạy
                                    </Button>
                                </div>
                            ))}
                        </div>
                    )}
                    {extraFooter}
                </div>
            )}

            {tab === 'tools' && (
                <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                    {!canManageIntegrations && (
                        <Alert type='info' showIcon message='Chỉ QC Lv2 / PM được sửa công cụ.' />
                    )}
                    {canManageIntegrations && (
                        <div style={{ display: 'flex', flexDirection: 'column', gap: 6, padding: 8, background: '#fafafa', borderRadius: 6, border: '1px solid #e5e7eb' }}>
                            <Input size='small' placeholder='Tên công cụ' value={toolName} onChange={(e) => setToolName(e.target.value)} />
                            <Input size='small' placeholder='URL dịch vụ (https://...)' value={toolUrl} onChange={(e) => setToolUrl(e.target.value)} />
                            <div style={{ display: 'flex', gap: 6 }}>
                                <Select
                                    size='small'
                                    value={toolType}
                                    onChange={(v) => setToolType(v)}
                                    style={{ flex: 1 }}
                                    options={[
                                        { value: 'qa', label: 'Kiểm tra QA' },
                                        { value: 'prelabel', label: 'Nhãn tự động' },
                                        { value: 'both', label: 'Cả hai' },
                                    ]}
                                />
                                <Select
                                    size='small'
                                    value={toolScope}
                                    onChange={(v) => setToolScope(v)}
                                    style={{ width: 110 }}
                                    options={[
                                        { value: 'global', label: 'Toàn cục' },
                                        ...(taskId ? [{ value: 'task', label: 'Theo Task' }] : []),
                                    ]}
                                />
                                <Button size='small' type='primary' loading={toolSaving} onClick={() => { void handleSaveTool(); }}>
                                    Thêm
                                </Button>
                            </div>
                        </div>
                    )}
                    {tools.map((t) => (
                        <div key={t.id} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', padding: 6, border: '1px solid #e5e7eb', borderRadius: 5 }}>
                            <div>
                                <div style={{ fontWeight: 600, fontSize: 12 }}>{t.name}</div>
                                <Text type='secondary' style={{ fontSize: 11 }}>{t.endpoint_url}</Text>
                            </div>
                            {canManageIntegrations && (
                                <Popconfirm
                                    title={`Xóa công cụ "${t.name}"?`}
                                    okText='Xóa'
                                    cancelText='Hủy'
                                    onConfirm={async () => {
                                        await deleteCustomToolConfig(t.id, { jobId, taskId });
                                        await load();
                                    }}
                                >
                                    <Button size='small' danger>Xóa</Button>
                                </Popconfirm>
                            )}
                        </div>
                    ))}
                </div>
            )}

            {tab === 'webhooks' && (
                <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                    {!canManageIntegrations && (
                        <Alert type='info' showIcon message='Chỉ QC Lv2 / PM được sửa Webhook.' />
                    )}
                    {canManageIntegrations && (
                        <div style={{ display: 'flex', flexDirection: 'column', gap: 6, padding: 8, background: '#fafafa', borderRadius: 6, border: '1px solid #e5e7eb' }}>
                            <Input size='small' placeholder='Tên Webhook' value={whName} onChange={(e) => setWhName(e.target.value)} />
                            <Input size='small' placeholder='URL nhận sự kiện (https://...)' value={whUrl} onChange={(e) => setWhUrl(e.target.value)} />
                            <Checkbox.Group
                                value={whEvents}
                                onChange={(vals) => setWhEvents(vals as StageWebhookEvent[])}
                                options={STAGE_WEBHOOK_EVENT_OPTIONS.map((o) => ({ label: o.label, value: o.value }))}
                            />
                            <Button size='small' type='primary' loading={whSaving} onClick={() => { void handleSaveWebhook(); }}>
                                Lưu Webhook
                            </Button>
                        </div>
                    )}
                    {webhooks.map((w: WebhookConfig) => (
                        <div key={w.id} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', padding: 6, border: '1px solid #e5e7eb', borderRadius: 5 }}>
                            <div>
                                <div style={{ fontWeight: 600, fontSize: 12 }}>{w.name}</div>
                                <Text type='secondary' style={{ fontSize: 11 }}>{w.target_url}</Text>
                            </div>
                            <div style={{ display: 'flex', gap: 4 }}>
                                <Button
                                    size='small'
                                    onClick={async () => {
                                        const res = await pingWebhookConfig(w.id, { jobId, taskId });
                                        if (res.ping?.ok) message.success(`Kết nối OK (${res.ping.status_code})`);
                                        else message.error(res.ping?.error || 'Kiểm tra kết nối thất bại');
                                    }}
                                >
                                    Kiểm tra
                                </Button>
                                {canManageIntegrations && (
                                    <Popconfirm
                                        title={`Xóa Webhook "${w.name}"?`}
                                        okText='Xóa'
                                        cancelText='Hủy'
                                        onConfirm={async () => {
                                            await deleteWebhookConfig(w.id, { jobId, taskId });
                                            await load();
                                        }}
                                    >
                                        <Button size='small' danger>Xóa</Button>
                                    </Popconfirm>
                                )}
                            </div>
                        </div>
                    ))}
                </div>
            )}
        </div>
    );
}

export default function QcIntegrationsModal(props: QcIntegrationsModalProps): JSX.Element {
    const { open, onClose, ...rest } = props;
    return (
        <Modal
            open={open}
            title='Tự động hóa & Công cụ QC 3D'
            footer={null}
            width={600}
            onCancel={onClose}
        >
            <QcAutomationPanel active={open} {...rest} />
        </Modal>
    );
}
