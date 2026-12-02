// Copyright (C) CVAT.ai Corporation
//
// SPDX-License-Identifier: MIT

import React, {
    useCallback, useEffect, useMemo, useState,
} from 'react';
import { useSelector } from 'react-redux';
import { useHistory } from 'react-router';
import Button from 'antd/lib/button';
import Card from 'antd/lib/card';
import Progress from 'antd/lib/progress';
import Radio from 'antd/lib/radio';
import Space from 'antd/lib/space';
import Table, { ColumnsType } from 'antd/lib/table';
import Tag from 'antd/lib/tag';
import Text from 'antd/lib/typography/Text';
import message from 'antd/lib/message';
import {
    AuditOutlined,
    ReloadOutlined,
    TeamOutlined,
} from '@ant-design/icons';

import { CombinedState } from 'reducers';
import { DimensionType, getCore, Task } from 'cvat-core-wrapper';
import { QcAutomationPanel } from './qc-integrations-modal';
import QcRosterModal, { RosterDraft } from './qc-roster-modal';
import {
    fetchJobRoster,
    JobRosterData,
    QcRoleType,
    saveJobRoster,
} from './utils/issue-taxonomy';

interface RosterSlotEntry {
    id: number | null;
    username: string | null;
}

export interface TaskJobQcSummaryRow {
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
        qc_tier?: 'l1_qc' | 'l2_qc';
        inspected_cuboids: number;
        required_cuboids: number;
        total_cuboids: number;
        required_rate: number;
        target_met: boolean;
        policy: string;
        annotator_inspected_cuboids: number;
        annotator_coverage_pct: number;
        l2_job_sample_rate?: number;
        l2_job_sampled?: boolean;
        l2_required?: boolean;
    };
}

export interface TaskQcSummaryPayload {
    task_id: number;
    task_name: string;
    dimension: string;
    user_task_role: QcRoleType | null;
    task_roster: Record<string, RosterSlotEntry>;
    l2_job_sample_rate?: number;
    l2_sampled_jobs_count?: number;
    total_jobs_count?: number;
    l2_sampled_job_ids?: number[];
    jobs: TaskJobQcSummaryRow[];
}

const SUMMARY_CACHE_TTL_MS = 4000;
const taskSummaryCache = new Map<string, { ts: number; data: TaskQcSummaryPayload }>();
const taskSummaryInFlight = new Map<string, Promise<TaskQcSummaryPayload>>();
let cachedSelfUserKey: string | null = null;
let selfUserPromise: Promise<string> | null = null;

async function resolveCacheUserKey(explicitUserId?: number | null): Promise<string> {
    if (typeof explicitUserId === 'number' && Number.isFinite(explicitUserId)) {
        const nextKey = String(explicitUserId);
        if (cachedSelfUserKey && cachedSelfUserKey !== nextKey) {
            taskSummaryCache.clear();
            taskSummaryInFlight.clear();
        }
        cachedSelfUserKey = nextKey;
        return nextKey;
    }
    if (cachedSelfUserKey) {
        return cachedSelfUserKey;
    }
    if (!selfUserPromise) {
        selfUserPromise = (async () => {
            try {
                const users = await getCore().users.get({ self: true });
                const uid = Array.isArray(users) && typeof users[0]?.id === 'number' ? String(users[0].id) : 'anon';
                cachedSelfUserKey = uid;
                return uid;
            } catch {
                return 'anon';
            } finally {
                selfUserPromise = null;
            }
        })();
    }
    return selfUserPromise;
}

export function invalidateTaskQcSummaryCache(taskId?: number): void {
    if (typeof taskId === 'number') {
        const suffix = `:${taskId}`;
        for (const k of Array.from(taskSummaryCache.keys())) {
            if (k.endsWith(suffix)) taskSummaryCache.delete(k);
        }
        for (const k of Array.from(taskSummaryInFlight.keys())) {
            if (k.endsWith(suffix)) taskSummaryInFlight.delete(k);
        }
    } else {
        taskSummaryCache.clear();
        taskSummaryInFlight.clear();
    }
}

export async function fetchTaskQcSummaryCached(
    taskId: number,
    force = false,
    userId?: number | null,
): Promise<TaskQcSummaryPayload> {
    const userKey = await resolveCacheUserKey(userId);
    const cacheKey = `${userKey}:${taskId}`;
    if (!force) {
        const cached = taskSummaryCache.get(cacheKey);
        if (cached && Date.now() - cached.ts < SUMMARY_CACHE_TTL_MS) return cached.data;
        const inFlight = taskSummaryInFlight.get(cacheKey);
        if (inFlight) return inFlight;
    }
    const core = getCore();
    const promise = (
        core.server.request(`${core.config.backendAPI}/tasks/${taskId}/qc-jobs-summary`, { method: 'GET' }) as Promise<{
            data: TaskQcSummaryPayload;
        }>
    ).then((resp) => {
        const payload = resp.data;
        taskSummaryCache.set(cacheKey, { ts: Date.now(), data: payload });
        taskSummaryInFlight.delete(cacheKey);
        return payload;
    }).catch((err) => {
        taskSummaryInFlight.delete(cacheKey);
        throw err;
    });
    taskSummaryInFlight.set(cacheKey, promise);
    return promise;
}

export function getCachedTaskJobQcRow(
    taskId: number | null | undefined,
    jobId: number | null | undefined,
    userId?: number | null,
): TaskJobQcSummaryRow | null {
    if (typeof taskId !== 'number' || typeof jobId !== 'number') return null;
    const effUserKey = typeof userId === 'number' && Number.isFinite(userId) ?
        String(userId) :
        (cachedSelfUserKey || 'anon');
    if (typeof userId === 'number' && cachedSelfUserKey && cachedSelfUserKey !== effUserKey) {
        taskSummaryCache.clear();
        taskSummaryInFlight.clear();
        cachedSelfUserKey = effUserKey;
    }
    const cacheKey = `${effUserKey}:${taskId}`;
    const cached = taskSummaryCache.get(cacheKey);
    if (!cached || Date.now() - cached.ts >= SUMMARY_CACHE_TTL_MS) {
        void fetchTaskQcSummaryCached(taskId, false, userId).catch(() => {});
    }
    if (!cached) return null;
    return (cached.data.jobs || []).find((j) => j.job_id === jobId) || null;
}

export function isSupervisorQcRole(role: string | null | undefined): boolean {
    return role === 'l1_qc' || role === 'l2_qc' || role === 'dept_head';
}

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

export type TaskQueueFilter = 'my_action' | 'all' | 'escalations' | 'rework' | 'completed';
export type TaskDashboardViewMode = 'queue' | 'automation';

export function isJobSummaryRowComplete(row: {
    pipeline_step: string;
    counts: {
        open_issues: number;
        addressed: number;
        escalations: number;
        disputes: number;
    };
    sampling: {
        target_met: boolean;
        annotator_coverage_pct?: number;
    };
}): boolean {
    if (row.pipeline_step === 'completed') return true;
    const activeIssues = (row.counts.open_issues || 0) +
        (row.counts.addressed || 0) +
        (row.counts.escalations || 0) +
        (row.counts.disputes || 0);
    if (activeIssues > 0) return false;
    if (row.pipeline_step === 'annotator') {
        return (row.sampling.annotator_coverage_pct ?? 0) >= 100 && Boolean(row.sampling.target_met);
    }
    return Boolean(row.sampling.target_met);
}

export function jobNeedsMyAction(job: TaskJobQcSummaryRow): boolean {
    const role = job.user_role;
    if (!role || job.pipeline_step === 'completed') return false;
    if (job.pipeline_step === role) return true;
    if (role === 'l1_qc' && job.pipeline_step === 'pre_qc') return true;
    if (['l1_qc', 'l2_qc', 'dept_head'].includes(role)) {
        if ((job.counts.escalations || 0) > 0 || (job.counts.disputes || 0) > 0) return true;
    }
    return false;
}

export function filterTaskQcJobs(jobs: TaskJobQcSummaryRow[], filter: TaskQueueFilter): TaskJobQcSummaryRow[] {
    switch (filter) {
        case 'my_action': return jobs.filter(jobNeedsMyAction);
        case 'escalations': return jobs.filter((j) => (j.counts.escalations || 0) > 0 || (j.counts.disputes || 0) > 0);
        case 'rework': return jobs.filter((j) => j.pipeline_step === 'annotator' && j.work_state === 'rejected' && !isJobSummaryRowComplete(j));
        case 'completed': return jobs.filter((j) => j.pipeline_step === 'completed');
        default: return jobs;
    }
}

export default function TaskQcDashboard({
    targetProps,
}: {
    targetProps: { task: Task | null };
}): JSX.Element | null {
    const task = targetProps?.task;
    const authUserId = useSelector((s: CombinedState) => (s as any)?.auth?.user?.id as number | undefined);
    const history = useHistory();
    const [summary, setSummary] = useState<TaskQcSummaryPayload | null>(null);
    const [loading, setLoading] = useState(false);
    const [queueFilter, setQueueFilter] = useState<TaskQueueFilter>('all');
    const [viewMode, setViewMode] = useState<TaskDashboardViewMode>('queue');

    const [rosterOpen, setRosterOpen] = useState(false);
    const [rosterSaving, setRosterSaving] = useState(false);
    const [activeRosterJobId, setActiveRosterJobId] = useState<number | null>(null);
    const [rosterData, setRosterData] = useState<JobRosterData | null>(null);
    const [rosterDraft, setRosterDraft] = useState<RosterDraft>({});

    const is3D = task?.dimension === DimensionType.DIMENSION_3D || String(task?.dimension || '').toLowerCase() === '3d';

    const loadSummary = useCallback(async (force = false) => {
        if (!task?.id || !is3D) return;
        setLoading(true);
        try {
            const payload = await fetchTaskQcSummaryCached(task.id, force, authUserId ?? null);
            setSummary(payload);
        } catch {
            // Keep task page usable even if user has no QC role
        } finally {
            setLoading(false);
        }
    }, [task?.id, is3D, authUserId]);

    useEffect(() => {
        setSummary(null);
        void loadSummary(false);
        const onRefresh = (): void => {
            invalidateTaskQcSummaryCache(task?.id);
            void loadSummary(true);
        };
        window.addEventListener('cvat-ext:qc-job-transitioned', onRefresh);
        return () => window.removeEventListener('cvat-ext:qc-job-transitioned', onRefresh);
    }, [loadSummary, task?.id]);

    const filteredJobs = useMemo(
        () => filterTaskQcJobs(summary?.jobs || [], queueFilter),
        [summary?.jobs, queueFilter],
    );

    if (!task || !is3D || !summary) return null;

    const canSeeAutomation = Boolean(summary.user_task_role && summary.user_task_role !== 'annotator');
    const canManageRoster = isSupervisorQcRole(summary.user_task_role);

    const openRosterForJob = async (jobId: number): Promise<void> => {
        setActiveRosterJobId(jobId);
        const data = await fetchJobRoster(jobId);
        if (data) {
            setRosterData(data);
            setRosterDraft(data.roster || {});
            setRosterOpen(true);
        }
    };

    const columns: ColumnsType<TaskJobQcSummaryRow> = [
        {
            title: 'Job',
            dataIndex: 'job_id',
            width: 90,
            render: (id: number) => <Text strong>{`Job #${id}`}</Text>,
        },
        {
            title: 'Bước & Trạng thái',
            width: 175,
            render: (_: any, row) => (
                <Space size={4}>
                    <Tag color='blue' style={{ margin: 0 }}>{formatPipelineStepLabel(row.pipeline_step)}</Tag>
                    {row.work_state === 'rejected' && !isJobSummaryRowComplete(row) && (
                        <Tag color='red' style={{ margin: 0 }}>Sửa lại</Tag>
                    )}
                </Space>
            ),
        },
        {
            title: 'Mở / Đã sửa / PQ',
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
            title: 'Tiến độ lấy mẫu',
            width: 180,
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
            width: 190,
            render: (_: any, row) => (
                <Space size={6}>
                    <Button
                        size='small'
                        type='primary'
                        icon={<AuditOutlined />}
                        onClick={() => history.push(`/tasks/${summary.task_id}/jobs/${row.job_id}`)}
                    >
                        Kiểm định 3D
                    </Button>
                    {canManageRoster && (
                        <Button
                            size='small'
                            title='Phân công nhân sự'
                            icon={<TeamOutlined />}
                            onClick={() => { void openRosterForJob(row.job_id); }}
                        />
                    )}
                </Space>
            ),
        },
    ];

    return (
        <Card
            size='small'
            className='cvat-task-qc-dashboard-card'
            title={(
                <Space>
                    <span>Kiểm định QC 3D</span>
                    <Tag color='cyan'>{`${summary.jobs.length} Job`}</Tag>
                </Space>
            )}
            extra={(
                <Space>
                    {canSeeAutomation && (
                        <Radio.Group
                            size='small'
                            optionType='button'
                            buttonStyle='solid'
                            value={viewMode}
                            onChange={(e) => setViewMode(e.target.value as TaskDashboardViewMode)}
                        >
                            <Radio.Button value='queue'>Hàng đợi &amp; Tiến độ</Radio.Button>
                            <Radio.Button value='automation'>Tự động hóa &amp; Công cụ</Radio.Button>
                        </Radio.Group>
                    )}
                    <Button size='small' title='Làm mới' icon={<ReloadOutlined />} loading={loading} onClick={() => { void loadSummary(true); }} />
                </Space>
            )}
        >
            {viewMode === 'automation' && canSeeAutomation ? (
                <QcAutomationPanel
                    active
                    taskId={summary.task_id}
                    canExecuteTools
                    canManageIntegrations={summary.user_task_role === 'l2_qc' || summary.user_task_role === 'dept_head'}
                />
            ) : (
                <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
                    <Radio.Group
                        size='small'
                        value={queueFilter}
                        onChange={(e) => setQueueFilter(e.target.value as TaskQueueFilter)}
                    >
                        <Radio.Button value='all'>Tất cả Job</Radio.Button>
                        <Radio.Button value='my_action'>Cần tôi xử lý</Radio.Button>
                        <Radio.Button value='rework'>Trả sửa lại</Radio.Button>
                        <Radio.Button value='escalations'>Cần phán quyết</Radio.Button>
                        <Radio.Button value='completed'>Hoàn thành</Radio.Button>
                    </Radio.Group>
                    <Table
                        size='small'
                        rowKey='job_id'
                        dataSource={filteredJobs}
                        columns={columns}
                        pagination={false}
                        locale={{ emptyText: 'Không có Job nào trong bộ lọc này.' }}
                    />
                </div>
            )}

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
                        invalidateTaskQcSummaryCache(summary.task_id);
                        await loadSummary(true);
                        message.success('Đã cập nhật phân công nhân sự');
                    } catch (err: any) {
                        message.error(`Không thể cập nhật phân công: ${err?.message ?? err}`);
                    } finally {
                        setRosterSaving(false);
                    }
                }}
            />
        </Card>
    );
}
