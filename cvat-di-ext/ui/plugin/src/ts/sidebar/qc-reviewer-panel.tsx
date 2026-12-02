// Copyright (C) CVAT.ai Corporation
//
// SPDX-License-Identifier: MIT

import React from 'react';
import { FastForwardOutlined } from '@ant-design/icons';
import Button from 'antd/lib/button';
import Progress from 'antd/lib/progress';
import Space from 'antd/lib/space';
import CVATTooltip from 'components/common/cvat-tooltip';

import { PipelineStepPermissions } from '../utils/issue-taxonomy';
import {
    getPipelineLabel,
    QcRole,
    ReviewerQuickFilter,
    SamplingDerivedMetrics,
} from './qc-types';

export interface ReviewerQuickCounts {
    all: number;
    addressed: number;
    open: number;
    escalations: number;
    closed: number;
}

export interface QcReviewerPanelProps {
    userRole: QcRole;
    pipelineStep: string;
    stepPermissions: PipelineStepPermissions;
    samplingMetrics: SamplingDerivedMetrics | null;
    totalCuboids: number;
    inspectedCuboids: number;
    quickFilter: ReviewerQuickFilter;
    onChangeQuickFilter: (f: ReviewerQuickFilter) => void;
    quickCounts: ReviewerQuickCounts;
    reworkedCount: number;
    unviewedReworkedCount: number;
    adjudicationCount: number;
    workflowBusy: boolean;
    acceptLocked: boolean;
    acceptLockReason: string;
    qcApproveLocked: boolean;
    qcApproveLockReason: string;
    canRequestAnnotatorRework?: boolean;
    hasOpenIssues?: boolean;
    onStepNextSampleCuboid: () => void;
    onStepNextReworked: () => void;
    onStepNextAdjudication: () => void;
    onAdvance: (msgPrefix: string) => void;
    onQcApprove: (msgPrefix: string) => void;
    onEscalateL2: () => void;
    onRecallFromAnnotator: () => void;
    onOpenRejectionModal: (action: 'reject' | 'return_to_annotator') => void;
}

export default function QcReviewerPanel(props: QcReviewerPanelProps): JSX.Element {
    const {
        userRole,
        pipelineStep,
        stepPermissions,
        samplingMetrics,
        totalCuboids,
        inspectedCuboids,
        quickFilter,
        onChangeQuickFilter,
        quickCounts,
        reworkedCount,
        unviewedReworkedCount,
        adjudicationCount,
        workflowBusy,
        acceptLocked,
        acceptLockReason,
        qcApproveLocked,
        qcApproveLockReason,
        canRequestAnnotatorRework = true,
        hasOpenIssues = true,
        onStepNextSampleCuboid,
        onStepNextReworked,
        onStepNextAdjudication,
        onAdvance,
        onQcApprove,
        onEscalateL2,
        onRecallFromAnnotator,
        onOpenRejectionModal,
    } = props;

    const reqCuboids = samplingMetrics?.requiredCuboids ?? totalCuboids;
    const totCuboids = samplingMetrics?.totalCuboids ?? totalCuboids;
    const inspCuboids = samplingMetrics?.inspectedCuboids ?? inspectedCuboids;
    const targetPct = Math.round((samplingMetrics?.targetRate ?? 1) * 100);
    const cuboidRatio = reqCuboids > 0 ? Math.min(1, inspCuboids / reqCuboids) : 1;
    const frameRatio = samplingMetrics?.requireAllJobFrames && samplingMetrics.requiredFrames > 0 ?
        Math.min(1, samplingMetrics.inspectedFrames / samplingMetrics.requiredFrames) :
        1;
    const pct = Math.min(100, Math.round(Math.min(cuboidRatio, frameRatio) * 100));
    const frameSuffix = samplingMetrics?.requireAllJobFrames && samplingMetrics.totalFrames > 0 ?
        ` · ${samplingMetrics.inspectedFrames}/${samplingMetrics.requiredFrames}F` :
        '';

    const filterChips: Array<{
        key: ReviewerQuickFilter;
        label: string;
        count: number;
        alert?: boolean;
        tip?: string;
    }> = [
        { key: 'all', label: 'Tất cả', count: quickCounts.all, tip: 'Lỗi đang mở' },
        { key: 'open', label: 'Mở', count: quickCounts.open, alert: quickCounts.open > 0, tip: 'Chưa sửa' },
        { key: 'addressed', label: 'Đã sửa', count: quickCounts.addressed, tip: 'Chờ xác minh' },
        { key: 'escalations', label: 'Cần xử', count: quickCounts.escalations, alert: quickCounts.escalations > 0, tip: 'Cần phán quyết' },
        { key: 'closed', label: 'Đã đóng', count: quickCounts.closed, tip: 'Đã đóng' },
    ];
    const isAdvisoryTarget = Boolean(
        samplingMetrics && !samplingMetrics.thresholdMet && samplingMetrics.policy === 'warn',
    );

    return (
        <div className='cvat-qc-role-panel cvat-qc-reviewer-panel'>
            <div className='cvat-qc-audit-progress-row'>
                <div className='cvat-qc-audit-progress-main'>
                    <div className='cvat-qc-audit-progress-labels'>
                        <span>
                            {`${getPipelineLabel(pipelineStep)} Kiểm duyệt`}
                            <span className='cvat-qc-audit-progress-numbers'>
                                {isAdvisoryTarget ?
                                    ` ${inspCuboids}/${totCuboids} (${targetPct}% · khuyến nghị)${frameSuffix}` :
                                    ` ${inspCuboids}/${totCuboids} (${targetPct}%)${frameSuffix}`}
                            </span>
                        </span>
                        <span className='cvat-qc-audit-progress-meta'>
                            {userRole === 'l2_qc' && samplingMetrics && (
                                <span className='cvat-qc-sample-badge'>
                                    {samplingMetrics.l2JobSampled ?
                                        `${Math.round(samplingMetrics.l2JobSampleRate * 100)}%` :
                                        'Đột xuất'}
                                </span>
                            )}
                        </span>
                    </div>
                    <Progress
                        percent={pct}
                        size='small'
                        strokeWidth={4}
                        showInfo={false}
                        strokeColor={samplingMetrics?.thresholdMet !== false ? '#16a34a' : '#1677ff'}
                        style={{ margin: 0, lineHeight: 1 }}
                    />
                </div>
            </div>

            <div className='cvat-qc-quick-filter-pills'>
                {filterChips.map((chip) => (
                    <button
                        key={chip.key}
                        type='button'
                        title={chip.tip}
                        className={[
                            'cvat-qc-filter-pill',
                            quickFilter === chip.key ? 'active' : '',
                            chip.alert ? 'has-alert' : '',
                        ].filter(Boolean).join(' ')}
                        onClick={() => onChangeQuickFilter(chip.key)}
                    >
                        <span>{chip.label}</span>
                        <strong>{chip.count}</strong>
                    </button>
                ))}
            </div>

            <div className='cvat-qc-reviewer-tools-bar'>
                <Space size={4} wrap={false} className='cvat-qc-reviewer-step-row'>
                    <Button
                        size='small'
                        icon={<FastForwardOutlined />}
                        onClick={onStepNextSampleCuboid}
                    >
                        Hộp tiếp
                    </Button>
                    {reworkedCount > 0 && (
                        <Button size='small' onClick={onStepNextReworked}>
                            {unviewedReworkedCount > 0 ?
                                `Xác minh (${unviewedReworkedCount})` :
                                `Đã sửa (${reworkedCount})`}
                        </Button>
                    )}
                    {adjudicationCount > 0 && (
                        <Button size='small' onClick={onStepNextAdjudication}>
                            {`Phán quyết (${adjudicationCount})`}
                        </Button>
                    )}
                </Space>

                <div className='cvat-qc-reviewer-actions-row'>
                    {pipelineStep === 'pre_qc' && stepPermissions.canReleasePreQc && (
                        <Button
                            size='small'
                            type='primary'
                            loading={workflowBusy}
                            onClick={() => onAdvance('Giao Annotator')}
                        >
                            Giao Annotator
                        </Button>
                    )}

                    {pipelineStep === 'l1_qc' && stepPermissions.canActL1Qc && (
                        <>
                            <CVATTooltip title={qcApproveLockReason}>
                                <Button
                                    size='small'
                                    type='primary'
                                    loading={workflowBusy}
                                    disabled={qcApproveLocked}
                                    onClick={() => onQcApprove('Duyệt → QC Lv2')}
                                >
                                    Duyệt QC1
                                </Button>
                            </CVATTooltip>
                            {hasOpenIssues && canRequestAnnotatorRework && (
                                <Button
                                    size='small'
                                    danger
                                    loading={workflowBusy}
                                    onClick={() => onOpenRejectionModal('reject')}
                                >
                                    Trả lại
                                </Button>
                            )}
                            <Button
                                size='small'
                                loading={workflowBusy}
                                onClick={onEscalateL2}
                            >
                                Chuyển QC2
                            </Button>
                        </>
                    )}

                    {pipelineStep === 'annotator' && userRole === 'l1_qc' && (
                        <Button size='small' loading={workflowBusy} onClick={onRecallFromAnnotator}>
                            Thu hồi QC1
                        </Button>
                    )}

                    {pipelineStep === 'l2_qc' && stepPermissions.canActL2Qc && (
                        <>
                            <CVATTooltip title={qcApproveLockReason}>
                                <Button
                                    size='small'
                                    type='primary'
                                    loading={workflowBusy}
                                    disabled={qcApproveLocked}
                                    onClick={() => onQcApprove('Duyệt → PM')}
                                >
                                    Duyệt QC2
                                </Button>
                            </CVATTooltip>
                            {hasOpenIssues && canRequestAnnotatorRework && (
                                <Button
                                    size='small'
                                    danger
                                    loading={workflowBusy}
                                    onClick={() => onOpenRejectionModal('return_to_annotator')}
                                >
                                    Trả Anno
                                </Button>
                            )}
                            {hasOpenIssues && (
                                <Button
                                    size='small'
                                    loading={workflowBusy}
                                    onClick={() => onOpenRejectionModal('reject')}
                                >
                                    Trả QC1
                                </Button>
                            )}
                        </>
                    )}

                    {pipelineStep === 'dept_head' && stepPermissions.canActDeptHead && (
                        <>
                            <CVATTooltip title={acceptLockReason}>
                                <Button
                                    size='small'
                                    type='primary'
                                    loading={workflowBusy}
                                    disabled={acceptLocked}
                                    onClick={() => onQcApprove('Nghiệm thu cuối')}
                                >
                                    Nghiệm thu
                                </Button>
                            </CVATTooltip>
                            {hasOpenIssues && (
                                <Button
                                    size='small'
                                    danger
                                    loading={workflowBusy}
                                    onClick={() => onOpenRejectionModal('reject')}
                                >
                                    Trả QC2
                                </Button>
                            )}
                        </>
                    )}
                </div>
            </div>
        </div>
    );
}
