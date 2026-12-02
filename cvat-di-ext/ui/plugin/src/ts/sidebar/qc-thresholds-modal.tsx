// Copyright (C) CVAT.ai Corporation
//
// SPDX-License-Identifier: MIT

import React from 'react';
import Checkbox from 'antd/lib/checkbox';
import Input from 'antd/lib/input';
import Modal from 'antd/lib/modal';
import Radio from 'antd/lib/radio';
import Text from 'antd/lib/typography/Text';
import { QcRoundPolicy } from '../utils/issue-taxonomy';

export interface QcThresholdsModalProps {
    open: boolean;
    loading: boolean;
    saving: boolean;
    l1Configurable?: boolean;
    annotatorRatePct: number;
    parsedDraftRoundPcts: number[];
    scheduleInput: string;
    parsedL2DraftRoundPcts: number[];
    l2ScheduleInput: string;
    l2JobSamplePct: number;
    deptHeadRatePct: number;
    policyDraft: QcRoundPolicy;
    applyToTask: boolean;
    onChangeAnnotatorRatePct: (rawVal: string) => void;
    onUpdateSingleRoundPct: (roundIdx: number, rawVal: string) => void;
    onChangeScheduleInput: (val: string) => void;
    onUpdateSingleL2RoundPct: (roundIdx: number, rawVal: string) => void;
    onChangeL2ScheduleInput: (val: string) => void;
    onChangeL2JobSamplePct: (rawVal: string) => void;
    onChangeDeptHeadRatePct: (rawVal: string) => void;
    onChangePolicyDraft: (policy: QcRoundPolicy) => void;
    onToggleApplyToTask: (checked: boolean) => void;
    onSave: () => void;
    onCancel: () => void;
}

export default function QcThresholdsModal(props: QcThresholdsModalProps): JSX.Element {
    const {
        open,
        loading,
        saving,
        l1Configurable = false,
        annotatorRatePct,
        parsedDraftRoundPcts,
        scheduleInput,
        parsedL2DraftRoundPcts,
        l2ScheduleInput,
        l2JobSamplePct,
        deptHeadRatePct,
        policyDraft,
        applyToTask,
        onChangeAnnotatorRatePct,
        onUpdateSingleRoundPct,
        onChangeScheduleInput,
        onUpdateSingleL2RoundPct,
        onChangeL2ScheduleInput,
        onChangeL2JobSamplePct,
        onChangeDeptHeadRatePct,
        onChangePolicyDraft,
        onToggleApplyToTask,
        onSave,
        onCancel,
    } = props;

    return (
        <Modal
            open={open}
            title='Ngưỡng kiểm tra QC'
            okText='Lưu ngưỡng'
            cancelText='Hủy'
            okButtonProps={{ loading: saving, disabled: loading }}
            cancelButtonProps={{ disabled: saving }}
            onOk={onSave}
            onCancel={onCancel}
        >
            <div style={{ display: 'flex', flexDirection: 'column', gap: 10, fontSize: 12 }}>
                <Text type='secondary'>
                    {l1Configurable ?
                        'Tỷ lệ % hộp 3D cần kiểm tra mỗi bước (0–100%).' :
                        'Annotator & QC Lv1 cố định 100%; chỉ tùy chỉnh QC Lv2 & PM.'}
                </Text>

                <div>
                    <Text strong>1. Annotator (%)</Text>
                    <Input
                        size='small'
                        type='number'
                        min={0}
                        max={100}
                        value={l1Configurable ? annotatorRatePct : 100}
                        disabled={loading || saving || !l1Configurable}
                        onChange={(e) => onChangeAnnotatorRatePct(e.target.value)}
                    />
                    {!l1Configurable && (
                        <Text type='secondary' style={{ fontSize: 11 }}>
                            Cố định 100% hộp 3D &amp; frame track.
                        </Text>
                    )}
                </div>

                <div>
                    <Text strong>2. QC Lv1 (% mỗi vòng)</Text>
                    <div style={{ display: 'flex', gap: 6, margin: '4px 0', flexWrap: 'wrap' }}>
                        {(l1Configurable ? parsedDraftRoundPcts : [100, 100, 100]).map((pct, idx) => (
                            <Input
                                key={`l1-r-${idx}`}
                                size='small'
                                type='number'
                                style={{ width: 90 }}
                                prefix={`R${idx + 1}:`}
                                value={pct}
                                disabled={loading || saving || !l1Configurable}
                                onChange={(e) => onUpdateSingleRoundPct(idx, e.target.value)}
                            />
                        ))}
                    </div>
                    <Input
                        size='small'
                        placeholder='VD: 100, 100, 100'
                        value={l1Configurable ? scheduleInput : '100, 100, 100'}
                        disabled={loading || saving || !l1Configurable}
                        onChange={(e) => onChangeScheduleInput(e.target.value)}
                    />
                    {!l1Configurable && (
                        <Text type='secondary' style={{ fontSize: 11 }}>
                            Cố định 100% hộp 3D &amp; frame (hỗ trợ mở cấu hình về sau).
                        </Text>
                    )}
                </div>

                <div>
                    <Text strong>3. QC Lv2 (% Job &amp; hộp)</Text>
                    <Input
                        size='small'
                        type='number'
                        prefix='Job %:'
                        value={l2JobSamplePct}
                        disabled={loading || saving}
                        onChange={(e) => onChangeL2JobSamplePct(e.target.value)}
                        style={{ marginBottom: 4 }}
                    />
                    <div style={{ display: 'flex', gap: 6, margin: '4px 0', flexWrap: 'wrap' }}>
                        {parsedL2DraftRoundPcts.map((pct, idx) => (
                            <Input
                                key={`l2-r-${idx}`}
                                size='small'
                                type='number'
                                style={{ width: 90 }}
                                prefix={`R${idx + 1}:`}
                                value={pct}
                                disabled={loading || saving}
                                onChange={(e) => onUpdateSingleL2RoundPct(idx, e.target.value)}
                            />
                        ))}
                    </div>
                    <Input
                        size='small'
                        placeholder='VD: 100, 100'
                        value={l2ScheduleInput}
                        disabled={loading || saving}
                        onChange={(e) => onChangeL2ScheduleInput(e.target.value)}
                    />
                </div>

                <div>
                    <Text strong>4. PM (%)</Text>
                    <Input
                        size='small'
                        type='number'
                        min={0}
                        max={100}
                        value={deptHeadRatePct}
                        disabled={loading || saving}
                        onChange={(e) => onChangeDeptHeadRatePct(e.target.value)}
                    />
                </div>

                <div>
                    <Text strong style={{ display: 'block', marginBottom: 4 }}>
                        {l1Configurable ? 'Chính sách ngưỡng' : 'Chính sách ngưỡng (QC Lv2 & PM)'}
                    </Text>
                    <Radio.Group
                        size='small'
                        value={policyDraft}
                        disabled={loading || saving}
                        onChange={(e) => onChangePolicyDraft(e.target.value as QcRoundPolicy)}
                    >
                        <Radio value='block'>Chặn (bắt buộc)</Radio>
                        <Radio value='warn'>Cảnh báo</Radio>
                        <Radio value='off'>Tắt</Radio>
                    </Radio.Group>
                </div>

                <Checkbox
                    checked={applyToTask}
                    onChange={(e) => onToggleApplyToTask(e.target.checked)}
                >
                    Áp dụng cho cả Task
                </Checkbox>
            </div>
        </Modal>
    );
}
