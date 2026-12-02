// Copyright (C) CVAT.ai Corporation
//
// SPDX-License-Identifier: MIT

import React, {
    useCallback, useEffect, useRef, useState,
} from 'react';
import { useSelector } from 'react-redux';
import Tag from 'antd/lib/tag';
import Tooltip from 'antd/lib/tooltip';
import { CombinedState } from 'reducers';
import { DimensionType, Job } from 'cvat-core-wrapper';

import {
    fetchTaskQcSummaryCached,
    invalidateTaskQcSummaryCache,
    isJobSummaryRowComplete,
    isSupervisorQcRole,
    TaskJobQcSummaryRow,
} from './task-qc-dashboard';
import QcPipelineStepper from './sidebar/qc-pipeline-stepper';

export function shouldShowSupervisorJobSampling(userRole: string | null | undefined): boolean {
    return isSupervisorQcRole(userRole);
}

const ROLE_LABELS: Record<string, string> = {
    annotator: 'Annotator',
    l1_qc: 'QC Lv1',
    l2_qc: 'QC Lv2',
    dept_head: 'PM',
};

export default function JobQcStatusBadge({
    targetProps,
}: {
    targetProps?: {
        job?: Job;
        variant?: 'card' | 'item';
    };
}): JSX.Element | null {
    const job = targetProps?.job;
    const variant = targetProps?.variant || 'item';
    const is3D = job?.dimension === DimensionType.DIMENSION_3D || String(job?.dimension || '').toLowerCase() === '3d';
    const taskId = job?.taskId;
    const jobId = job?.id;

    const authUserId = useSelector((s: CombinedState) => (s as any)?.auth?.user?.id as number | undefined);
    const [row, setRow] = useState<TaskJobQcSummaryRow | null>(null);

    const load = useCallback(async (force = false) => {
        if (!is3D || typeof taskId !== 'number' || typeof jobId !== 'number') return;
        try {
            const summary = await fetchTaskQcSummaryCached(taskId, force, authUserId ?? null);
            const found = (summary?.jobs || []).find((j) => j.job_id === jobId) || null;
            setRow(found);
        } catch {
            // Non-blocking if summary is unavailable
        }
    }, [is3D, taskId, jobId, authUserId]);

    useEffect(() => {
        void load(false);
        const onTransitioned = (): void => {
            if (typeof taskId === 'number') {
                invalidateTaskQcSummaryCache(taskId);
            }
            void load(true);
        };
        window.addEventListener('cvat-ext:qc-job-transitioned', onTransitioned);
        return () => window.removeEventListener('cvat-ext:qc-job-transitioned', onTransitioned);
    }, [load, taskId]);

    if (!is3D || !row || !row.user_role) {
        return null;
    }

    const l2Required = row.sampling.l2_required !== false;
    const roleLabel = ROLE_LABELS[row.user_role] || row.user_role;
    const isSupervisor = shouldShowSupervisorJobSampling(row.user_role);
    const isCompact = variant === 'card';
    const isRowComplete = isJobSummaryRowComplete(row);
    const isReturned = row.work_state === 'rejected' && !isRowComplete;

    return (
        <div
            className='cvat-ext-job-qc-status-strip'
            style={{
                display: 'flex',
                flexWrap: 'wrap',
                alignItems: 'center',
                gap: 4,
                marginTop: isCompact ? 4 : 8,
                paddingTop: isCompact ? 4 : 6,
                borderTop: '1px dashed #f0f0f0',
                fontSize: 11,
            }}
            onClick={(e) => e.stopPropagation()}
        >
            <QcPipelineStepper
                pipelineStep={row.pipeline_step}
                workState={isReturned ? row.work_state : (row.work_state === 'rejected' ? 'in progress' : row.work_state)}
                l2Required={l2Required}
                compact={isCompact}
            />
            {isReturned ? (
                <Tag color='red' style={{ margin: 0, fontSize: 11, lineHeight: '16px', padding: '0 5px' }}>
                    Làm lại
                </Tag>
            ) : (
                <Tag
                    color={row.work_state === 'completed' ? 'green' : 'processing'}
                    style={{ margin: 0, fontSize: 11, lineHeight: '16px', padding: '0 5px' }}
                >
                    {row.work_state === 'completed' ? 'Hoàn tất' : row.work_state === 'new' ? 'Mới' : 'Đang làm'}
                </Tag>
            )}
            {isSupervisor && (
                <Tooltip
                    title={`Vòng ${row.review_round}: đã duyệt ${row.sampling.inspected_cuboids}/${row.sampling.total_cuboids} hộp`}
                >
                    <Tag
                        color={row.sampling.target_met ? 'success' : 'default'}
                        style={{ margin: 0, fontSize: 10, lineHeight: '16px', padding: '0 5px' }}
                    >
                        {`Đã duyệt ${row.sampling.inspected_cuboids}/${row.sampling.total_cuboids}`}
                    </Tag>
                </Tooltip>
            )}
            {(isSupervisor || row.pipeline_step === 'annotator') && row.counts.open_issues > 0 && (
                <Tag color='error' style={{ margin: 0, fontSize: 10, lineHeight: '16px', padding: '0 5px' }}>
                    {`${row.counts.open_issues} Mở`}
                </Tag>
            )}
            {isSupervisor && (row.counts.escalations > 0 || row.counts.disputes > 0) && (
                <Tag color='gold' style={{ margin: 0, fontSize: 10, lineHeight: '16px', padding: '0 5px' }}>
                    {`${row.counts.escalations + row.counts.disputes} Cần xử`}
                </Tag>
            )}
            {!isCompact && roleLabel && (
                <Tag style={{ margin: 0, fontSize: 10, lineHeight: '16px', padding: '0 5px' }}>
                    {`Vai trò: ${roleLabel}`}
                </Tag>
            )}
        </div>
    );
}

// Pipeline position of the open job, shown in the annotation page top bar.
export function JobPipelineHeaderStatus({ job }: { job?: Job }): JSX.Element | null {
    const authUserId = useSelector((s: CombinedState) => (s as any)?.auth?.user?.id as number | undefined);
    const taskId = job?.taskId;
    const jobId = job?.id;
    // Rows and live state are tagged with their job id so data of a previously opened job is never shown
    const [rowState, setRowState] = useState<{ jobId: number; row: TaskJobQcSummaryRow | null } | null>(null);
    const [live, setLive] = useState<{ jobId: number; pipelineStep: string; workState: string } | null>(null);
    const requestSeq = useRef(0);

    const load = useCallback(async (force = false) => {
        if (typeof taskId !== 'number' || typeof jobId !== 'number') return;
        requestSeq.current += 1;
        const seq = requestSeq.current;
        try {
            const summary = await fetchTaskQcSummaryCached(taskId, force, authUserId ?? null);
            if (seq !== requestSeq.current) return;
            setRowState({ jobId, row: (summary?.jobs || []).find((j) => j.job_id === jobId) || null });
        } catch {
            // Non-blocking if summary is unavailable
        }
    }, [taskId, jobId, authUserId]);

    useEffect(() => {
        void load(false);
        const onTransitioned = (): void => {
            if (typeof taskId === 'number') {
                invalidateTaskQcSummaryCache(taskId);
            }
            void load(true);
        };
        window.addEventListener('cvat-ext:qc-job-transitioned', onTransitioned);
        return () => {
            // Drop responses that resolve after unmount or after the job changed
            requestSeq.current += 1;
            window.removeEventListener('cvat-ext:qc-job-transitioned', onTransitioned);
        };
    }, [load, taskId]);

    // Transitions made from the annotation sidebar do not fire 'cvat-ext:qc-job-transitioned';
    // the sidebar publishes the authoritative step/state of the open job through the job context instead.
    useEffect(() => {
        const sync = (): void => {
            const ctx = (window as any).__cvat3DQcJobContext;
            if (ctx && ctx.roleResolved && typeof jobId === 'number' && ctx.jobId === jobId && ctx.pipelineStep) {
                const pipelineStep = String(ctx.pipelineStep);
                const workState = String(ctx.workState || '');
                setLive((prev) => (
                    prev && prev.jobId === jobId && prev.pipelineStep === pipelineStep && prev.workState === workState ?
                        prev : { jobId, pipelineStep, workState }
                ));
            } else {
                setLive(null);
            }
        };
        sync();
        window.addEventListener('cvat-ext:job-context-updated', sync);
        return () => window.removeEventListener('cvat-ext:job-context-updated', sync);
    }, [jobId]);

    const row = rowState && rowState.jobId === jobId ? rowState.row : null;
    const liveState = live && live.jobId === jobId ? live : null;
    const pipelineStep = liveState?.pipelineStep || row?.pipeline_step;
    const liveStep = liveState?.pipelineStep;
    const rowStep = row?.pipeline_step;

    // The cached summary row lags behind after a sidebar transition: refresh it once per live step change
    // (keeps the L2 sampling flag and the job-list badges in sync).
    useEffect(() => {
        if (liveStep && rowStep && liveStep !== rowStep) {
            if (typeof taskId === 'number') {
                invalidateTaskQcSummaryCache(taskId);
            }
            void load(true);
        }
    // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [liveStep]);

    if (!pipelineStep) {
        return null;
    }

    return (
        <div className='cvat-qc-header-pipeline-status'>
            <QcPipelineStepper
                pipelineStep={pipelineStep}
                workState={liveState ? liveState.workState : row?.work_state}
                l2Required={row ? row.sampling?.l2_required !== false : undefined}
                compact
            />
        </div>
    );
}
