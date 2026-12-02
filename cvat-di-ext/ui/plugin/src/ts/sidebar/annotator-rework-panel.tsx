// Copyright (C) CVAT.ai Corporation
//
// SPDX-License-Identifier: MIT

import React from 'react';
import {
    FastForwardOutlined,
    QuestionCircleOutlined,
    SendOutlined,
} from '@ant-design/icons';
import Button from 'antd/lib/button';
import Checkbox from 'antd/lib/checkbox';
import Input from 'antd/lib/input';
import Popover from 'antd/lib/popover';
import Progress from 'antd/lib/progress';
import Space from 'antd/lib/space';
import Tag from 'antd/lib/tag';
import Text from 'antd/lib/typography/Text';
import CVATTooltip from 'components/common/cvat-tooltip';
import { ObjectState } from 'cvat-core-wrapper';

import { PipelineStepPermissions } from '../utils/issue-taxonomy';
import {
    AnnotatorActionableCounts,
    SamplingDerivedMetrics,
} from './qc-types';

export interface AnnotatorReworkPanelProps {
    pipelineStep: string;
    stepPermissions: PipelineStepPermissions;
    samplingMetrics: SamplingDerivedMetrics | null;
    counts: AnnotatorActionableCounts;
    workflowBusy: boolean;
    submitLocked: boolean;
    submitLockReason?: string;
    activeSavedCuboidState: ObjectState | null;
    cuboidEscalateMode: 'unclear' | 'unknown' | null;
    onChangeCuboidEscalateMode: (mode: 'unclear' | 'unknown' | null) => void;
    cuboidUnclearClass: boolean;
    cuboidUnclearAttr: boolean;
    onToggleUnclearClass: (checked: boolean) => void;
    onToggleUnclearAttr: (checked: boolean) => void;
    cuboidEscalateNote: string;
    onChangeEscalateNote: (note: string) => void;
    cuboidEscalating: boolean;
    onSubmitCuboidEscalation: (mode: 'unclear' | 'unknown') => void;
    onStepNextCuboid: () => void;
    onStepNextFaultyTrackFrame: () => void;
    onStepNextUnfixed: () => void;
    onSubmitToL1Qc: () => void;
}

export default function AnnotatorReworkPanel(props: AnnotatorReworkPanelProps): JSX.Element {
    const {
        pipelineStep,
        stepPermissions,
        samplingMetrics,
        counts,
        workflowBusy,
        submitLocked,
        submitLockReason,
        activeSavedCuboidState,
        cuboidEscalateMode,
        onChangeCuboidEscalateMode,
        cuboidUnclearClass,
        cuboidUnclearAttr,
        onToggleUnclearClass,
        onToggleUnclearAttr,
        cuboidEscalateNote,
        onChangeEscalateNote,
        cuboidEscalating,
        onSubmitCuboidEscalation,
        onStepNextCuboid,
        onStepNextFaultyTrackFrame,
        onStepNextUnfixed,
        onSubmitToL1Qc,
    } = props;

    const incompleteTracks = (samplingMetrics?.faultyTrackChecks || []).filter((tc) => !tc.complete);
    const incompleteTrackFrames = samplingMetrics?.incompleteFaultyTrackFramesCount ?? 0;

    const totalCuboids = samplingMetrics?.totalCuboids ?? 0;
    const checkedCuboids = samplingMetrics?.annotatorInspectedCuboids ?? samplingMetrics?.inspectedCuboids ?? 0;
    const reqCuboids = samplingMetrics?.annotatorRequiredCuboids ?? totalCuboids;
    const targetPct = Math.round((samplingMetrics?.annotatorTargetRate ?? 1) * 100);
    const checkPct = totalCuboids > 0 ? Math.min(100, Math.round((checkedCuboids / totalCuboids) * 100)) : 100;
    const canSubmitNow = pipelineStep === 'annotator' && stepPermissions.canSubmitAnnotation;

    return (
        <div className='cvat-qc-role-panel cvat-qc-annotator-panel'>
            <div className='cvat-qc-audit-progress-row'>
                <div className='cvat-qc-audit-progress-main'>
                    <div className='cvat-qc-audit-progress-labels'>
                        <span>Tự kiểm tra</span>
                        <span className='cvat-qc-audit-progress-numbers'>
                            {`${checkedCuboids}/${totalCuboids}${reqCuboids < totalCuboids ? ` (yêu cầu ${reqCuboids} · ${targetPct}%)` : ''}`}
                        </span>
                    </div>
                    <Progress
                        percent={checkPct}
                        size='small'
                        showInfo={false}
                        strokeColor={samplingMetrics?.annotatorThresholdMet !== false ? '#16a34a' : '#1677ff'}
                        style={{ margin: 0, lineHeight: 1 }}
                    />
                </div>
                <div className='cvat-qc-annotator-counts-strip'>
                    <Tag color={counts.openDefectsToFix > 0 ? 'red' : 'default'} style={{ margin: 0 }}>
                        {`Cần sửa ${counts.openDefectsToFix}`}
                    </Tag>
                    {counts.rulingsToApply > 0 && (
                        <Tag color='volcano' style={{ margin: 0 }}>
                            {`Phán quyết ${counts.rulingsToApply}`}
                        </Tag>
                    )}
                    {counts.pendingEscalations > 0 && (
                        <Tag color='purple' style={{ margin: 0 }}>
                            {`Đã báo QC ${counts.pendingEscalations}`}
                        </Tag>
                    )}
                    {incompleteTracks.length > 0 && (
                        <CVATTooltip
                            title={incompleteTracks
                                .slice(0, 3)
                                .map((tc) => `#${tc.track_id}: ${tc.checked_frames}/${tc.total_frames} frame`)
                                .join(' · ')}
                        >
                            <Tag color='orange' style={{ margin: 0 }}>
                                {`Duyệt track ${incompleteTracks[0].checked_frames}/${incompleteTracks[0].total_frames}`}
                            </Tag>
                        </CVATTooltip>
                    )}
                </div>
            </div>

            {activeSavedCuboidState && pipelineStep === 'annotator' && (
                <div className='cvat-qc-annotator-escalate-strip'>
                    <Text ellipsis style={{ fontSize: 11, maxWidth: 165 }}>
                        {`Đang chọn: ${activeSavedCuboidState.label?.name || 'Hộp 3D'} #${activeSavedCuboidState.serverID ?? activeSavedCuboidState.clientID}`}
                    </Text>
                    <Space size={4}>
                        <Popover
                            trigger='click'
                            open={cuboidEscalateMode === 'unclear'}
                            onOpenChange={(open) => onChangeCuboidEscalateMode(open ? 'unclear' : null)}
                            title='Báo chưa rõ'
                            content={(
                                <div style={{ width: 240, display: 'flex', flexDirection: 'column', gap: 6 }}>
                                    <Space size={8}>
                                        <Checkbox
                                            checked={cuboidUnclearClass}
                                            onChange={(e) => onToggleUnclearClass(e.target.checked)}
                                        >
                                            Phân lớp
                                        </Checkbox>
                                        <Checkbox
                                            checked={cuboidUnclearAttr}
                                            onChange={(e) => onToggleUnclearAttr(e.target.checked)}
                                        >
                                            Thuộc tính
                                        </Checkbox>
                                    </Space>
                                    <Input.TextArea
                                        rows={2}
                                        size='small'
                                        placeholder='Điểm chưa rõ...'
                                        value={cuboidEscalateNote}
                                        onChange={(e) => onChangeEscalateNote(e.target.value)}
                                    />
                                    <Button
                                        size='small'
                                        type='primary'
                                        loading={cuboidEscalating}
                                        onClick={() => onSubmitCuboidEscalation('unclear')}
                                    >
                                        Gửi
                                    </Button>
                                </div>
                            )}
                        >
                            <Button size='small' icon={<QuestionCircleOutlined />}>Chưa rõ</Button>
                        </Popover>

                        <Popover
                            trigger='click'
                            open={cuboidEscalateMode === 'unknown'}
                            onOpenChange={(open) => onChangeCuboidEscalateMode(open ? 'unknown' : null)}
                            title='Báo đối tượng lạ'
                            content={(
                                <div style={{ width: 240, display: 'flex', flexDirection: 'column', gap: 6 }}>
                                    <Input.TextArea
                                        rows={2}
                                        size='small'
                                        placeholder='Mô tả đối tượng...'
                                        value={cuboidEscalateNote}
                                        onChange={(e) => onChangeEscalateNote(e.target.value)}
                                    />
                                    <Button
                                        size='small'
                                        type='primary'
                                        loading={cuboidEscalating}
                                        onClick={() => onSubmitCuboidEscalation('unknown')}
                                    >
                                        Gửi
                                    </Button>
                                </div>
                            )}
                        >
                            <Button size='small'>Chưa biết</Button>
                        </Popover>
                    </Space>
                </div>
            )}

            <div className='cvat-qc-role-panel-actions'>
                <Space size={4}>
                    {incompleteTrackFrames > 0 ? (
                        <Button size='small' type='default' icon={<FastForwardOutlined />} onClick={onStepNextFaultyTrackFrame}>
                            {`Duyệt frame track (${incompleteTrackFrames})`}
                        </Button>
                    ) : (
                        <Button size='small' icon={<FastForwardOutlined />} onClick={onStepNextCuboid}>
                            Hộp tiếp
                        </Button>
                    )}
                    {counts.totalActionableBlockers > 0 && (
                        <Button size='small' onClick={onStepNextUnfixed}>
                            {`Lỗi tiếp (${counts.totalActionableBlockers})`}
                        </Button>
                    )}
                </Space>
                {canSubmitNow && (
                    <CVATTooltip title={submitLockReason || 'Gửi sang QC Lv1'}>
                        <Button
                            size='small'
                            type='primary'
                            icon={<SendOutlined />}
                            loading={workflowBusy}
                            disabled={submitLocked}
                            onClick={onSubmitToL1Qc}
                        >
                            Gửi QC Lv1
                        </Button>
                    </CVATTooltip>
                )}
            </div>
        </div>
    );
}
