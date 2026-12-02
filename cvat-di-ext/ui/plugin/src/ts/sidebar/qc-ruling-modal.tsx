// Copyright (C) CVAT.ai Corporation
//
// SPDX-License-Identifier: MIT

import React, { useEffect, useState } from 'react';
import Checkbox from 'antd/lib/checkbox';
import Input from 'antd/lib/input';
import Modal from 'antd/lib/modal';
import Select from 'antd/lib/select';
import Tag from 'antd/lib/tag';
import Text from 'antd/lib/typography/Text';
import message from 'antd/lib/message';

export const ROOT_CAUSE_OPTIONS: ReadonlyArray<{ value: string; label: string }> = [
    { value: 'annotator_error', label: 'Lỗi gán nhãn' },
    { value: 'prelabel_bias', label: 'Sai lệch tiền nhãn' },
    { value: 'guideline_gap', label: 'Thiếu quy chuẩn' },
    { value: 'sensor_occlusion', label: 'Che khuất cảm biến' },
];

export function formatRootCauseLabel(rootCause: string | null | undefined): string {
    if (!rootCause) return '';
    const found = ROOT_CAUSE_OPTIONS.find((opt) => opt.value === rootCause);
    return found ? found.label : rootCause;
}

export interface QcRulingSubmitPayload {
    issueId: number;
    rulingLabel: string;
    detail: string;
    returnJobToAnnotator: boolean;
    rootCause?: string;
    promoteToPrecedent?: boolean;
    guidelineRule?: string;
    situationTags?: string[];
    beforeAfterExample?: Record<string, any>;
}

export interface QcRulingModalProps {
    open: boolean;
    submitting: boolean;
    issueId: number | null;
    issueTitle: string;
    currentLabelName?: string;
    hasBoundCuboid: boolean;
    canReturnJobNow: boolean;
    availableLabels: string[];
    showRootCause?: boolean;
    initialRootCause?: string;
    needsNewPrecedent?: boolean;
    onSubmit: (payload: QcRulingSubmitPayload) => Promise<void> | void;
    onCancel: () => void;
}

export default function QcRulingModal(props: QcRulingModalProps): JSX.Element {
    const {
        open,
        submitting,
        issueId,
        issueTitle,
        currentLabelName,
        hasBoundCuboid,
        canReturnJobNow,
        availableLabels,
        showRootCause = false,
        initialRootCause = '',
        needsNewPrecedent = false,
        onSubmit,
        onCancel,
    } = props;

    const [selectedLabel, setSelectedLabel] = useState<string>('');
    const [note, setNote] = useState<string>('');
    const [returnToAnnotator, setReturnToAnnotator] = useState<boolean>(false);
    const [rootCause, setRootCause] = useState<string>('');
    const [promoteToPrecedent, setPromoteToPrecedent] = useState<boolean>(false);
    const [guidelineRule, setGuidelineRule] = useState<string>('');
    const [tagsInput, setTagsInput] = useState<string>('');
    const [beforeEx, setBeforeEx] = useState<string>('');
    const [afterEx, setAfterEx] = useState<string>('');

    useEffect(() => {
        if (!open) return;
        const initial = (
            currentLabelName && availableLabels.includes(currentLabelName) ?
                currentLabelName :
                (availableLabels[0] || '')
        );
        setSelectedLabel(initial);
        setNote('');
        setReturnToAnnotator(false);
        setRootCause(showRootCause ? (initialRootCause || '') : '');
        setPromoteToPrecedent(Boolean(needsNewPrecedent));
        setGuidelineRule('');
        setTagsInput('');
        setBeforeEx('');
        setAfterEx('');
    }, [open, issueId, currentLabelName, availableLabels, showRootCause, initialRootCause, needsNewPrecedent]);

    const handleOk = (): void => {
        if (issueId === null) return;
        const trimmedLabel = selectedLabel.trim();
        if (!trimmedLabel) {
            message.warning('Chọn nhãn chốt.');
            return;
        }
        const beforeAfterExample: Record<string, string> = {};
        if (beforeEx.trim()) beforeAfterExample.before = beforeEx.trim();
        if (afterEx.trim()) beforeAfterExample.after = afterEx.trim();
        onSubmit({
            issueId,
            rulingLabel: trimmedLabel,
            detail: note.trim(),
            returnJobToAnnotator: returnToAnnotator,
            rootCause: rootCause || undefined,
            promoteToPrecedent,
            guidelineRule: guidelineRule.trim() || undefined,
            situationTags: tagsInput
                .split(',')
                .map((s) => s.trim())
                .filter(Boolean),
            beforeAfterExample: Object.keys(beforeAfterExample).length > 0 ? beforeAfterExample : undefined,
        });
    };

    return (
        <Modal
            open={open}
            title={`Ban hành phán quyết — Lỗi #${issueId ?? ''}`}
            okText='Ban hành phán quyết'
            cancelText='Hủy'
            okButtonProps={{ loading: submitting }}
            cancelButtonProps={{ disabled: submitting }}
            onOk={handleOk}
            onCancel={onCancel}
        >
            <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
                <Text type='secondary' style={{ fontSize: 12 }}>
                    {issueTitle}
                    {hasBoundCuboid ? '' : ' (chưa gắn hộp 3D)'}
                </Text>

                <div>
                    <Text strong style={{ display: 'block', fontSize: 12, marginBottom: 4 }}>
                        Nhãn chốt
                    </Text>
                    <Select
                        size='small'
                        style={{ width: '100%' }}
                        value={selectedLabel || undefined}
                        onChange={(v) => setSelectedLabel(v)}
                        options={availableLabels.map((lbl) => ({ value: lbl, label: lbl }))}
                    />
                </div>

                {showRootCause && (
                    <div>
                        <Text strong style={{ display: 'block', fontSize: 12, marginBottom: 4 }}>
                            Nguyên nhân gốc
                        </Text>
                        <Select
                            size='small'
                            allowClear
                            style={{ width: '100%' }}
                            placeholder='Chọn nguyên nhân (tùy chọn)'
                            value={rootCause || undefined}
                            onChange={(v) => setRootCause(v || '')}
                            options={ROOT_CAUSE_OPTIONS.map((o) => ({ value: o.value, label: o.label }))}
                        />
                    </div>
                )}

                <div>
                    <Text strong style={{ display: 'block', fontSize: 12, marginBottom: 4 }}>
                        Ghi chú
                    </Text>
                    <Input.TextArea
                        rows={2}
                        size='small'
                        placeholder='Lý do chốt nhãn / thuộc tính...'
                        value={note}
                        onChange={(e) => setNote(e.target.value)}
                    />
                </div>

                <div style={{ padding: 8, background: '#f5f3ff', borderRadius: 6, border: '1px solid #ddd6fe' }}>
                    <Checkbox
                        checked={promoteToPrecedent}
                        onChange={(e) => setPromoteToPrecedent(e.target.checked)}
                    >
                        <strong>Lưu vào Thư viện tiền lệ</strong>
                        {needsNewPrecedent && <Tag color='purple' style={{ marginLeft: 6 }}>Ca mới</Tag>}
                    </Checkbox>
                    {promoteToPrecedent && (
                        <div style={{ display: 'flex', flexDirection: 'column', gap: 6, marginTop: 6 }}>
                            <Input
                                size='small'
                                placeholder='Quy tắc (VD: Rơ-moóc >25 điểm → Vehicle)'
                                value={guidelineRule}
                                onChange={(e) => setGuidelineRule(e.target.value)}
                            />
                            <Input
                                size='small'
                                placeholder='Thẻ ngữ cảnh, cách bằng dấu phẩy'
                                value={tagsInput}
                                onChange={(e) => setTagsInput(e.target.value)}
                            />
                            <Input
                                size='small'
                                placeholder='Trước sửa (tùy chọn)'
                                value={beforeEx}
                                onChange={(e) => setBeforeEx(e.target.value)}
                            />
                            <Input
                                size='small'
                                placeholder='Sau sửa (tùy chọn)'
                                value={afterEx}
                                onChange={(e) => setAfterEx(e.target.value)}
                            />
                        </div>
                    )}
                </div>

                {canReturnJobNow && (
                    <Checkbox
                        checked={returnToAnnotator}
                        onChange={(e) => setReturnToAnnotator(e.target.checked)}
                    >
                        Trả ngay về Annotator
                    </Checkbox>
                )}
            </div>
        </Modal>
    );
}
