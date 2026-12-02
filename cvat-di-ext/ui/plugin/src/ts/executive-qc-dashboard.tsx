// Copyright (C) CVAT.ai Corporation
//
// SPDX-License-Identifier: MIT

import React, {
    useCallback, useEffect, useMemo, useState,
} from 'react';
import { useHistory, useLocation } from 'react-router';
import Button from 'antd/lib/button';
import Card from 'antd/lib/card';
import Col from 'antd/lib/col';
import Progress from 'antd/lib/progress';
import Radio from 'antd/lib/radio';
import Row from 'antd/lib/row';
import Space from 'antd/lib/space';
import Spin from 'antd/lib/spin';
import Table, { ColumnsType } from 'antd/lib/table';
import Tabs from 'antd/lib/tabs';
import Tag from 'antd/lib/tag';
import Typography from 'antd/lib/typography';
import message from 'antd/lib/message';
import {
    AuditOutlined,
    BookOutlined,
    LineChartOutlined,
    ReloadOutlined,
    SettingOutlined,
    TeamOutlined,
} from '@ant-design/icons';

import { getCore } from 'cvat-core-wrapper';
import DefectExplorerPanel from './defect-explorer-panel';
import PrecedentsManagerPanel from './precedents-manager-panel';
import QcActivityAnalyticsPanel from './qc-activity-analytics-panel';
import { QcAutomationPanel } from './qc-integrations-modal';
import QcRosterModal, { RosterDraft } from './qc-roster-modal';
import { QcTaxonomyManager } from './qc-taxonomy-modal';
import {
    fetchJobRoster,
    JobRosterData,
    QcRoleType,
    saveJobRoster,
} from './utils/issue-taxonomy';

const { Title, Text } = Typography;

function formatPipelineStepLabel(step?: string | null): string {
    switch ((step || '').trim().toLowerCase()) {
        case 'pre_qc': return 'Tiền QC';
        case 'annotator': return 'Annotator';
        case 'l1_qc':
        case 'team_lead': return 'QC Lv1';
        case 'l2_qc': return 'QC Lv2';
        case 'dept_head': return 'PM';
        case 'completed': return 'Hoàn thành';
        default: return step || '—';
    }
}

interface RosterSlotEntry {
    id: number | null;
    username: string | null;
}

export interface ExecutiveJobSummaryRow {
    task_id: number;
    task_name: string;
    project_name: string | null;
    job_id: number;
    stage: string;
    state: string;
    start_frame: number;
    stop_frame: number;
    frame_count: number;
    pipeline_step: string;
    work_state: string;
    review_round: number;
    rework_count?: number;
    max_rework_count?: number;
    can_request_rework?: boolean;
    user_role: QcRoleType | null;
    needs_my_action: boolean;
    roster: Record<string, RosterSlotEntry>;
    counts: {
        open_issues: number;
        addressed: number;
        escalations: number;
        disputes: number;
        rulings?: number;
        resolved: number;
    };
    sampling: {
        inspected_cuboids: number;
        required_cuboids: number;
        total_cuboids: number;
        required_rate: number;
        target_met: boolean;
        policy: string;
    };
}

export interface ExecutiveTaskSummaryRow {
    task_id: number;
    task_name: string;
    project_name: string | null;
    dimension: string;
    user_task_role: QcRoleType | null;
    jobs_count: number;
    completed_jobs: number;
    needs_action_jobs: number;
    escalations_count: number;
    disputes_count: number;
    sampling: {
        inspected_cuboids: number;
        required_cuboids: number;
        total_cuboids: number;
        target_met: boolean;
    };
    task_roster: Record<string, RosterSlotEntry>;
}

export interface ExecutiveOverviewCounts {
    total_tasks: number;
    total_jobs: number;
    my_action_jobs: number;
    pending_dept_head_signoff: number;
    total_escalations: number;
    total_disputes: number;
    total_rework: number;
    total_completed: number;
}

export interface ExecutiveQcSummaryPayload {
    user_role: QcRoleType | null;
    overview: ExecutiveOverviewCounts;
    tasks: ExecutiveTaskSummaryRow[];
    actionable_jobs: ExecutiveJobSummaryRow[];
}

export type ExecutiveQueueFilter =
    | 'my_action'
    | 'pending_dept_head'
    | 'escalations'
    | 'rework'
    | 'all_jobs'
    | 'tasks_view';

export type ExecutiveDashboardTabKey =
    | 'pipeline'
    | 'precedents'
    | 'explorer'
    | 'taxonomy'
    | 'activity'
    | 'automation';

export default function ExecutiveQcDashboard(): JSX.Element {
    const history = useHistory();
    const location = useLocation();
    const [summary, setSummary] = useState<ExecutiveQcSummaryPayload | null>(null);
    const [loading, setLoading] = useState(false);
    const [queueFilter, setQueueFilter] = useState<ExecutiveQueueFilter>('my_action');
    const [filterInitialized, setFilterInitialized] = useState(false);
    const [activeTab, setActiveTab] = useState<ExecutiveDashboardTabKey>('pipeline');

    const urlTaskId = useMemo(() => {
        const raw = new URLSearchParams(location?.search || '').get('taskId');
        return raw && /^\d+$/.test(raw) ? Number(raw) : undefined;
    }, [location?.search]);

    const [rosterOpen, setRosterOpen] = useState(false);
    const [rosterSaving, setRosterSaving] = useState(false);
    const [activeRosterJobId, setActiveRosterJobId] = useState<number | null>(null);
    const [rosterData, setRosterData] = useState<JobRosterData | null>(null);
    const [rosterDraft, setRosterDraft] = useState<RosterDraft>({});

    const loadSummary = useCallback(async () => {
        setLoading(true);
        try {
            const core = getCore();
            const resp = await core.server.request(
                `${core.config.backendAPI}/server/qc-dashboard-summary`,
                { method: 'GET' },
            ) as { data: ExecutiveQcSummaryPayload };
            const payload = resp.data;
            setSummary(payload);
            if (!filterInitialized && payload?.overview) {
                setQueueFilter(payload.overview.my_action_jobs > 0 ? 'my_action' : 'all_jobs');
                setFilterInitialized(true);
            }
        } catch (err: any) {
            message.error(`Không thể tải bảng điều khiển QC: ${err?.message ?? err}`);
        } finally {
            setLoading(false);
        }
    }, [filterInitialized]);

    useEffect(() => {
        void loadSummary();
    }, [loadSummary]);

    const filteredJobs = useMemo(() => {
        const rows = summary?.actionable_jobs || [];
        switch (queueFilter) {
            case 'my_action': return rows.filter((j) => j.needs_my_action);
            case 'pending_dept_head': return rows.filter((j) => j.pipeline_step === 'dept_head');
            case 'escalations': return rows.filter((j) => (j.counts.escalations || 0) > 0 || (j.counts.disputes || 0) > 0);
            case 'rework': return rows.filter((j) => (
                j.pipeline_step === 'annotator' &&
                j.work_state === 'rejected' &&
                ((j.counts.open_issues + j.counts.addressed + j.counts.escalations + j.counts.disputes) > 0 || !j.sampling.target_met)
            ));
            default: return rows;
        }
    }, [summary?.actionable_jobs, queueFilter]);

    const overview = summary?.overview;
    const taskOptions = useMemo(
        () => (summary?.tasks || []).map((t) => ({ task_id: t.task_id, task_name: t.task_name })),
        [summary?.tasks],
    );

    const openRoster = async (jobId: number): Promise<void> => {
        setActiveRosterJobId(jobId);
        const data = await fetchJobRoster(jobId);
        if (data) {
            setRosterData(data);
            setRosterDraft(data.roster || {});
            setRosterOpen(true);
        }
    };

    const jobColumns: ColumnsType<ExecutiveJobSummaryRow> = [
        {
            title: 'Task / Job',
            render: (_: any, row) => (
                <div>
                    <Text strong>{`Job #${row.job_id}`}</Text>
                    <Text type='secondary' style={{ marginLeft: 8 }}>{row.task_name}</Text>
                </div>
            ),
        },
        {
            title: 'Bước quy trình',
            width: 175,
            render: (_: any, row) => {
                const isRowDone = row.pipeline_step === 'completed' || (
                    (row.counts.open_issues + row.counts.addressed + row.counts.escalations + row.counts.disputes) === 0 &&
                    Boolean(row.sampling.target_met)
                );
                return (
                    <Space size={4}>
                        <Tag color='blue' style={{ margin: 0 }}>{formatPipelineStepLabel(row.pipeline_step)}</Tag>
                        {row.work_state === 'rejected' && !isRowDone && <Tag color='red' style={{ margin: 0 }}>Sửa lại</Tag>}
                    </Space>
                );
            },
        },
        {
            title: 'Lỗi tồn đọng',
            width: 185,
            render: (_: any, row) => (
                <Space size={4}>
                    <Tag color={row.counts.open_issues > 0 ? 'red' : 'default'} style={{ margin: 0 }}>{`Mở:${row.counts.open_issues}`}</Tag>
                    <Tag color='gold' style={{ margin: 0 }}>{`Sửa:${row.counts.addressed}`}</Tag>
                    <Tag color='purple' style={{ margin: 0 }}>{`PQ:${row.counts.escalations}`}</Tag>
                </Space>
            ),
        },
        {
            title: 'Chỉ tiêu kiểm định',
            width: 175,
            render: (_: any, row) => {
                const pct = row.sampling.required_cuboids > 0 ?
                    Math.min(100, Math.round((row.sampling.inspected_cuboids / row.sampling.required_cuboids) * 100)) :
                    100;
                return (
                    <Progress
                        percent={pct}
                        size='small'
                        format={() => `${row.sampling.inspected_cuboids}/${row.sampling.required_cuboids}`}
                    />
                );
            },
        },
        {
            title: 'Thao tác',
            width: 185,
            render: (_: any, row) => (
                <Space size={6}>
                    <Button
                        size='small'
                        type='primary'
                        icon={<AuditOutlined />}
                        onClick={() => history.push(`/tasks/${row.task_id}/jobs/${row.job_id}`)}
                    >
                        Kiểm định
                    </Button>
                    <Button
                        size='small'
                        title='Phân công nhân sự'
                        icon={<TeamOutlined />}
                        onClick={() => { void openRoster(row.job_id); }}
                    />
                </Space>
            ),
        },
    ];

    const canEditAdmin = summary?.user_role === 'l2_qc' || summary?.user_role === 'dept_head';

    return (
        <div className='cvat-qc-dashboard-shell'>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 16 }}>
                <div>
                    <Title level={4} style={{ margin: 0 }}>Trung tâm Quản lý QC 3D</Title>
                    <Text type='secondary'>
                        Hàng đợi kiểm duyệt, tiền lệ, thống kê lỗi &amp; công cụ tự động
                    </Text>
                </div>
                <Button icon={<ReloadOutlined />} loading={loading} onClick={() => { void loadSummary(); }}>
                    Làm mới
                </Button>
            </div>

            {overview && (
                <Row gutter={[12, 12]} style={{ marginBottom: 16 }}>
                    <Col xs={12} sm={6}>
                        <Card size='small'>
                            <Text type='secondary'>Cần tôi xử lý</Text>
                            <div style={{ fontSize: 22, fontWeight: 700, color: '#1677ff' }}>{overview.my_action_jobs}</div>
                        </Card>
                    </Col>
                    <Col xs={12} sm={6}>
                        <Card size='small'>
                            <Text type='secondary'>Cần phán quyết / Khiếu nại</Text>
                            <div style={{ fontSize: 22, fontWeight: 700, color: '#7c3aed' }}>
                                {overview.total_escalations + overview.total_disputes}
                            </div>
                        </Card>
                    </Col>
                    <Col xs={12} sm={6}>
                        <Card size='small'>
                            <Text type='secondary'>Đang sửa lại</Text>
                            <div style={{ fontSize: 22, fontWeight: 700, color: '#dc2626' }}>{overview.total_rework}</div>
                        </Card>
                    </Col>
                    <Col xs={12} sm={6}>
                        <Card size='small'>
                            <Text type='secondary'>Job hoàn thành</Text>
                            <div style={{ fontSize: 22, fontWeight: 700, color: '#16a34a' }}>{overview.total_completed}</div>
                        </Card>
                    </Col>
                </Row>
            )}

            <Tabs
                activeKey={activeTab}
                onChange={(k) => setActiveTab(k as ExecutiveDashboardTabKey)}
                items={[
                    {
                        key: 'pipeline',
                        label: (
                            <span><AuditOutlined /> Hàng đợi &amp; Tiến độ</span>
                        ),
                        children: (
                            <Card size='small'>
                                <Space style={{ marginBottom: 12 }}>
                                    <Radio.Group
                                        size='small'
                                        value={queueFilter}
                                        onChange={(e) => setQueueFilter(e.target.value as ExecutiveQueueFilter)}
                                    >
                                        <Radio.Button value='my_action'>Cần tôi xử lý</Radio.Button>
                                        <Radio.Button value='pending_dept_head'>Chờ PM duyệt</Radio.Button>
                                        <Radio.Button value='escalations'>Cần phán quyết</Radio.Button>
                                        <Radio.Button value='rework'>Trả sửa lại</Radio.Button>
                                        <Radio.Button value='all_jobs'>Tất cả Job</Radio.Button>
                                    </Radio.Group>
                                </Space>
                                {loading && !summary ? <Spin /> : (
                                    <Table
                                        size='small'
                                        rowKey='job_id'
                                        dataSource={filteredJobs}
                                        columns={jobColumns}
                                        pagination={{ pageSize: 15 }}
                                        locale={{ emptyText: 'Không có Job nào trong bộ lọc này.' }}
                                    />
                                )}
                            </Card>
                        ),
                    },
                    {
                        key: 'precedents',
                        label: (
                            <span><BookOutlined /> Thư viện tiền lệ</span>
                        ),
                        children: <PrecedentsManagerPanel taskId={urlTaskId ?? null} canCreate={canEditAdmin} />,
                    },
                    {
                        key: 'explorer',
                        label: 'Phân tích & Tần suất lỗi',
                        children: (
                            <DefectExplorerPanel
                                mode='explorer'
                                userRole={summary?.user_role}
                                tasks={taskOptions}
                                initialTaskId={urlTaskId}
                            />
                        ),
                    },
                    {
                        key: 'taxonomy',
                        label: 'Danh mục mã lỗi',
                        children: (
                            <QcTaxonomyManager
                                userRole={summary?.user_role}
                                tasks={taskOptions}
                                initialTaskId={urlTaskId}
                            />
                        ),
                    },
                    {
                        key: 'activity',
                        label: (
                            <span><LineChartOutlined /> Hoạt động &amp; Thời gian</span>
                        ),
                        children: <QcActivityAnalyticsPanel tasks={taskOptions} />,
                    },
                    {
                        key: 'automation',
                        label: (
                            <span><SettingOutlined /> Tự động hóa &amp; Công cụ</span>
                        ),
                        children: (
                            <Card size='small'>
                                <QcAutomationPanel
                                    active={activeTab === 'automation'}
                                    canExecuteTools
                                    canManageIntegrations={canEditAdmin}
                                />
                            </Card>
                        ),
                    },
                ]}
            />

            <QcRosterModal
                open={rosterOpen}
                saving={rosterSaving}
                rosterData={rosterData}
                rosterDraft={rosterDraft}
                onChangeDraft={setRosterDraft}
                onCancel={() => setRosterOpen(false)}
                onSave={async () => {
                    if (activeRosterJobId === null) return;
                    setRosterSaving(true);
                    try {
                        await saveJobRoster(activeRosterJobId, rosterDraft);
                        setRosterOpen(false);
                        await loadSummary();
                        message.success('Đã cập nhật phân công nhân sự');
                    } catch (err: any) {
                        message.error(`Không thể lưu phân công: ${err?.message ?? err}`);
                    } finally {
                        setRosterSaving(false);
                    }
                }}
            />
        </div>
    );
}
