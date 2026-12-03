// Copyright (C) CVAT.ai Corporation
//
// SPDX-License-Identifier: MIT

import React, {
    useCallback, useEffect, useMemo, useRef, useState,
} from 'react';
import { useDispatch, useSelector } from 'react-redux';
import Alert from 'antd/lib/alert';
import Badge from 'antd/lib/badge';
import Button from 'antd/lib/button';
import Form from 'antd/lib/form';
import Input from 'antd/lib/input';
import InputNumber from 'antd/lib/input-number';
import message from 'antd/lib/message';
import Modal from 'antd/lib/modal';
import Radio from 'antd/lib/radio';
import Select from 'antd/lib/select';
import Space from 'antd/lib/space';
import Tag from 'antd/lib/tag';
import Tooltip from 'antd/lib/tooltip';
import Text from 'antd/lib/typography/Text';
import { FlagOutlined } from '@ant-design/icons';

import { reviewActions } from 'actions/review-actions';
import type { Issue, Job, ObjectState } from 'cvat-core-wrapper';
import type { CombinedState } from 'reducers';

import { useQuickIssueLoggerGateway } from './quick-issue-logger-di';
import {
    QUICK_CLARIFICATION_OPTIONS,
    QUICK_DEFECT_OPTIONS,
    QUICK_PRIMARY_CATEGORIES,
    QUICK_SEVERITY_LEVELS,
    QUICK_SEVERITY_RANK,
    buildQuickIssuePayload,
    clampQuickSeverity,
    formatQuickSubmissionError,
    getQuickSeverityFloor,
    resolveBoundObjectForQuickLogger,
    shouldBlockReadonlyEditKey,
    shouldLockAnnotationsForStage,
    shouldShowQuickIssueSliderTrigger,
    subscribeOpenQuickLogger,
    summarizeQuickIssues,
    type QuickIssueLoggerGateway,
    type QuickIssueMode,
    type QuickIssueVerdict,
    type QuickSeverityLevel,
} from './utils/quick-issue-logger-core';

export interface PlayerSliderTargetProps {
    startFrame?: number;
    stopFrame?: number;
    frameNumber?: number;
    switchNavigationBlocked?: (blocked: boolean) => void;
}

export interface QuickIssueLoggerHostProps {
    targetProps?: PlayerSliderTargetProps;
    gateway?: Partial<QuickIssueLoggerGateway>;
}

export default function QuickIssueLoggerHost({
    targetProps,
    gateway: gatewayOverride,
}: QuickIssueLoggerHostProps): JSX.Element | null {
    const dispatch = useDispatch();
    const gateway = useQuickIssueLoggerGateway(gatewayOverride);

    const jobInstance = useSelector(
        (state: CombinedState) => state.annotation.job.instance,
    ) as Job | null | undefined;
    const frameNumber = useSelector(
        (state: CombinedState) => state.annotation.player.frame.number,
    );
    const frameData = useSelector(
        (state: CombinedState) => state.annotation.player.frame.data,
    ) as { width?: number; height?: number } | null | undefined;
    const activatedStateID = useSelector(
        (state: CombinedState) => state.annotation.annotations.activatedStateID,
    );
    const annotations = useSelector(
        (state: CombinedState) => state.annotation.annotations.states,
    ) as ObjectState[] | undefined;
    const reviewIssues = useSelector(
        (state: CombinedState) => state.review.issues,
    ) as Issue[] | undefined;

    const [modalOpen, setModalOpen] = useState<boolean>(false);
    const [mode, setMode] = useState<QuickIssueMode>('defect');
    const [code, setCode] = useState<string>(QUICK_DEFECT_OPTIONS[0].code);
    const [clarificationCode, setClarificationCode] = useState<string>(QUICK_CLARIFICATION_OPTIONS[0].code);
    const [unclearAspect, setUnclearAspect] = useState<'class' | 'attribute' | 'both'>('both');
    const [severity, setSeverity] = useState<QuickSeverityLevel>('major');
    const [verdict, setVerdict] = useState<QuickIssueVerdict>('fail');
    const [frameStart, setFrameStart] = useState<number | null>(null);
    const [frameEnd, setFrameEnd] = useState<number | null>(null);
    const [description, setDescription] = useState<string>('');
    const [submitting, setSubmitting] = useState<boolean>(false);
    const [submitError, setSubmitError] = useState<string | null>(null);

    const mountedRef = useRef<boolean>(true);
    const navBlockedRef = useRef<boolean>(false);
    const targetPropsRef = useRef<PlayerSliderTargetProps | undefined>(targetProps);
    targetPropsRef.current = targetProps;

    const isStageReadonly = shouldLockAnnotationsForStage((jobInstance as { stage?: string } | null | undefined)?.stage);

    useEffect(() => {
        if (typeof document === 'undefined' || typeof window === 'undefined') {
            return undefined;
        }
        if (isStageReadonly) {
            document.body.dataset.qcReadonlyAnnotations = 'true';
        } else {
            delete document.body.dataset.qcReadonlyAnnotations;
        }
        window.dispatchEvent(new CustomEvent('cvat-ext:readonly-review-changed', {
            detail: { readonly: isStageReadonly },
        }));
        const onKeyDown = (event: KeyboardEvent): void => {
            if (isStageReadonly && shouldBlockReadonlyEditKey(event as any)) {
                event.preventDefault();
                event.stopPropagation();
            }
        };
        if (isStageReadonly) {
            window.addEventListener('keydown', onKeyDown, true);
        }
        return () => {
            window.removeEventListener('keydown', onKeyDown, true);
            delete document.body.dataset.qcReadonlyAnnotations;
            window.dispatchEvent(new CustomEvent('cvat-ext:readonly-review-changed', {
                detail: { readonly: false },
            }));
        };
    }, [isStageReadonly, jobInstance?.id]);

    useEffect(() => {
        mountedRef.current = true;
        return () => {
            mountedRef.current = false;
            if (navBlockedRef.current) {
                navBlockedRef.current = false;
                targetPropsRef.current?.switchNavigationBlocked?.(false);
            }
        };
    }, []);

    const boundObject = useMemo(
        () => resolveBoundObjectForQuickLogger(activatedStateID, annotations, jobInstance?.dimension),
        [activatedStateID, annotations, jobInstance?.dimension],
    );

    const availableDefectOptions = useMemo(
        () => QUICK_DEFECT_OPTIONS.filter((opt) => !opt.trackOnly || boundObject.isTrack),
        [boundObject.isTrack],
    );

    const openModal = useCallback(() => {
        const preferredCode = boundObject.isBound ? 'CLS-WRG' : 'EXI-MISS';
        const firstDefect = availableDefectOptions.find((opt) => opt.code === preferredCode)?.code ||
            availableDefectOptions[0]?.code ||
            QUICK_DEFECT_OPTIONS[0].code;
        setMode('defect');
        setCode(firstDefect);
        setClarificationCode(QUICK_CLARIFICATION_OPTIONS[0].code);
        setUnclearAspect('both');
        setSeverity(getQuickSeverityFloor(firstDefect));
        setVerdict('fail');
        setFrameStart(null);
        setFrameEnd(null);
        setDescription('');
        setSubmitError(null);
        setSubmitting(false);
        setModalOpen(true);
        if (!navBlockedRef.current) {
            navBlockedRef.current = true;
            targetPropsRef.current?.switchNavigationBlocked?.(true);
        }
    }, [availableDefectOptions, boundObject.isBound]);

    const closeModal = useCallback(() => {
        setModalOpen(false);
        setSubmitError(null);
        if (navBlockedRef.current) {
            navBlockedRef.current = false;
            targetPropsRef.current?.switchNavigationBlocked?.(false);
        }
    }, []);

    useEffect(() => subscribeOpenQuickLogger(openModal), [openModal]);

    const effectiveCode = mode === 'clarification' ? clarificationCode : code;
    const severityFloor = getQuickSeverityFloor(effectiveCode);
    const effectiveSeverity = clampQuickSeverity(severity, severityFloor);
    const canSelectVerdict = mode === 'defect' && effectiveCode !== 'EXI-MISS';

    const handleModeChange = useCallback((nextMode: QuickIssueMode) => {
        setMode(nextMode);
        const nextCode = nextMode === 'clarification' ? clarificationCode : code;
        setSeverity((prev) => clampQuickSeverity(prev, getQuickSeverityFloor(nextCode)));
        if (nextMode !== 'defect') {
            setVerdict('fail');
        }
        setSubmitError(null);
    }, [clarificationCode, code]);

    const handleCodeChange = useCallback((nextCode: string) => {
        if (mode === 'clarification') {
            setClarificationCode(nextCode);
        } else {
            setCode(nextCode);
            if (nextCode === 'EXI-MISS') {
                setVerdict('fail');
            }
        }
        setSeverity((prev) => clampQuickSeverity(prev, getQuickSeverityFloor(nextCode)));
        setSubmitError(null);
    }, [mode]);

    const startFrame = typeof targetProps?.startFrame === 'number' ?
        targetProps.startFrame :
        (jobInstance?.startFrame ?? 0);
    const stopFrame = typeof targetProps?.stopFrame === 'number' ?
        targetProps.stopFrame :
        (jobInstance?.stopFrame ?? 0);

    const frameRangeError = useMemo(() => {
        const hasStart = frameStart !== null && typeof frameStart !== 'undefined';
        const hasEnd = frameEnd !== null && typeof frameEnd !== 'undefined';
        if (!hasStart && !hasEnd) return null;
        if (hasStart !== hasEnd) {
            return 'Nhập cả Frame bắt đầu và Frame kết thúc, hoặc để trống cả hai.';
        }
        if (!Number.isInteger(frameStart) || !Number.isInteger(frameEnd)) {
            return 'Khoảng frame phải là số nguyên.';
        }
        if ((frameStart as number) < startFrame || (frameEnd as number) > stopFrame) {
            return `Khoảng frame phải nằm trong phạm vi job (${startFrame}..${stopFrame}).`;
        }
        if ((frameStart as number) > (frameEnd as number)) {
            return 'Frame bắt đầu phải nhỏ hơn hoặc bằng Frame kết thúc.';
        }
        return null;
    }, [frameStart, frameEnd, startFrame, stopFrame]);

    const summary = useMemo(
        () => summarizeQuickIssues(reviewIssues || [], frameNumber, null),
        [reviewIssues, frameNumber],
    );

    const handleSubmit = useCallback(async () => {
        if (!jobInstance || submitting) return;
        if (frameRangeError) {
            setSubmitError(frameRangeError);
            return;
        }
        setSubmitting(true);
        setSubmitError(null);
        try {
            const payload = buildQuickIssuePayload({
                dimension: jobInstance.dimension,
                frameNumber,
                frameWidth: frameData?.width ?? null,
                frameHeight: frameData?.height ?? null,
                boundObject,
                mode,
                code: effectiveCode,
                severity: effectiveSeverity,
                verdict: canSelectVerdict ? verdict : 'fail',
                description,
                frameStart: frameStart !== null && frameEnd !== null ? frameStart : null,
                frameEnd: frameStart !== null && frameEnd !== null ? frameEnd : null,
                unclearAspect,
            });
            const savedIssue = await gateway.openIssue(jobInstance, {
                frame: payload.frame,
                position: payload.position,
                message: payload.message,
            });
            if (Array.isArray(savedIssue?.comments) && savedIssue.comments.length > 0) {
                dispatch(reviewActions.finishIssueSuccess(frameNumber, savedIssue));
            }
            gateway.onIssueCreated?.(frameNumber, savedIssue);
            message.success(`Đã ghi ${payload.code} (${payload.severity}) tại frame #${frameNumber}`);
            if (mountedRef.current) {
                closeModal();
            }
        } catch (error) {
            const errMsg = formatQuickSubmissionError(error);
            if (mountedRef.current) {
                setSubmitError(errMsg);
            }
            message.error(errMsg);
        } finally {
            if (mountedRef.current) {
                setSubmitting(false);
            }
        }
    }, [
        jobInstance,
        submitting,
        frameRangeError,
        frameNumber,
        frameData?.width,
        frameData?.height,
        boundObject,
        mode,
        effectiveCode,
        effectiveSeverity,
        canSelectVerdict,
        verdict,
        description,
        frameStart,
        frameEnd,
        unclearAspect,
        gateway,
        dispatch,
        closeModal,
    ]);

    if (!jobInstance || jobInstance.mediaType === 'audio') {
        return null;
    }

    const showSliderTrigger = shouldShowQuickIssueSliderTrigger(jobInstance.dimension);
    const tooltipTitle = summary.openCount > 0 ?
        `Ghi lỗi / hỏi làm rõ (${summary.frameOpenCount} mở tại frame #${frameNumber}, ${summary.openCount} mở toàn job)` :
        'Ghi lỗi / hỏi làm rõ nhanh (2D / 3D)';
    const effectiveObjectTag = effectiveCode === 'EXI-MISS' ?
        'Toàn khung — Thiếu đối tượng (EXI-MISS)' :
        boundObject.labelText;

    return (
        <>
            {showSliderTrigger && (
                <div
                    style={{
                        position: 'absolute',
                        top: '-15px',
                        right: 0,
                        pointerEvents: 'none',
                        zIndex: 20,
                    }}
                >
                    <Tooltip title={tooltipTitle} placement='top'>
                        <Badge count={summary.frameOpenCount} size='small' offset={[-2, 0]}>
                            <Button
                                size='small'
                                type='default'
                                icon={<FlagOutlined />}
                                data-testid='cvat-ext-quick-issue-trigger'
                                onClick={openModal}
                                style={{
                                    pointerEvents: 'auto',
                                    height: '16px',
                                    padding: '0 6px',
                                    fontSize: '10px',
                                    lineHeight: '14px',
                                    borderRadius: '999px',
                                    display: 'inline-flex',
                                    alignItems: 'center',
                                    gap: '3px',
                                }}
                            >
                                + Issue
                            </Button>
                        </Badge>
                    </Tooltip>
                </div>
            )}

            <Modal
                title='Ghi lỗi / Hỏi làm rõ (E1–E6)'
                open={modalOpen}
                destroyOnClose
                onCancel={closeModal}
                width={540}
                footer={[
                    <Button key='cancel' onClick={closeModal} disabled={submitting}>
                        Hủy
                    </Button>,
                    <Button
                        key='submit'
                        type='primary'
                        loading={submitting}
                        disabled={submitting || !description.trim() || Boolean(frameRangeError)}
                        data-testid='cvat-ext-quick-issue-submit'
                        onClick={() => { void handleSubmit(); }}
                    >
                        Ghi nhận
                    </Button>,
                ]}
            >
                <Form layout='vertical' size='small'>
                    <Space wrap size={6} style={{ marginBottom: 12 }}>
                        <Tag>{`Frame #${frameNumber}`}</Tag>
                        <Tag color={boundObject.isBound && effectiveCode !== 'EXI-MISS' ? 'geekblue' : 'default'}>
                            {effectiveObjectTag}
                        </Tag>
                        <Tag>{String(jobInstance.dimension || '2d').toUpperCase()}</Tag>
                    </Space>

                    {boundObject.unsavedClientId !== null && effectiveCode !== 'EXI-MISS' && (
                        <Alert
                            type='warning'
                            showIcon
                            style={{ marginBottom: 12 }}
                            message={`Đối tượng đang chọn (client #${boundObject.unsavedClientId}) chưa được lưu. Hãy lưu nhãn trước để gắn server ID; nếu tiếp tục sẽ ghi ở mức khung hình.`}
                        />
                    )}

                    <Form.Item label='Chế độ' style={{ marginBottom: 12 }}>
                        <Radio.Group
                            value={mode}
                            onChange={(event) => handleModeChange(event.target.value as QuickIssueMode)}
                            optionType='button'
                            buttonStyle='solid'
                        >
                            <Radio.Button value='defect' data-testid='cvat-ext-quick-mode-defect'>
                                Báo lỗi (E1–E6)
                            </Radio.Button>
                            <Radio.Button value='clarification' data-testid='cvat-ext-quick-mode-clarification'>
                                Hỏi làm rõ (CLS-UNK)
                            </Radio.Button>
                        </Radio.Group>
                    </Form.Item>

                    <Form.Item label='Mã phân loại' style={{ marginBottom: 12 }}>
                        {mode === 'clarification' ? (
                            <Select
                                value={clarificationCode}
                                onChange={(val) => handleCodeChange(val)}
                                options={QUICK_CLARIFICATION_OPTIONS.map((item) => ({
                                    value: item.code,
                                    label: `${item.code} — ${item.label} (${item.category})`,
                                }))}
                            />
                        ) : (
                            <Select
                                value={code}
                                showSearch
                                optionFilterProp='label'
                                onChange={(val) => handleCodeChange(val)}
                                options={availableDefectOptions.map((item) => ({
                                    value: item.code,
                                    label: `${item.code} — ${item.label} (${item.category}: ${QUICK_PRIMARY_CATEGORIES[item.category]})`,
                                }))}
                            />
                        )}
                    </Form.Item>

                    {mode === 'clarification' && clarificationCode === 'CLS-UNCL' && (
                        <Form.Item label='Khía cạnh chưa rõ' style={{ marginBottom: 12 }}>
                            <Radio.Group
                                value={unclearAspect}
                                onChange={(event) => setUnclearAspect(event.target.value)}
                                optionType='button'
                            >
                                <Radio.Button value='class'>Lớp (Class)</Radio.Button>
                                <Radio.Button value='attribute'>Thuộc tính</Radio.Button>
                                <Radio.Button value='both'>Cả hai</Radio.Button>
                            </Radio.Group>
                        </Form.Item>
                    )}

                    <Form.Item
                        label={`Mức độ (tối thiểu: ${severityFloor})`}
                        style={{ marginBottom: 12 }}
                    >
                        <Select
                            value={effectiveSeverity}
                            onChange={(val) => setSeverity(clampQuickSeverity(val, severityFloor))}
                            options={QUICK_SEVERITY_LEVELS.map((level) => {
                                const belowFloor = QUICK_SEVERITY_RANK[level] < QUICK_SEVERITY_RANK[severityFloor];
                                return {
                                    value: level,
                                    disabled: belowFloor,
                                    label: belowFloor ? `${level} (thấp hơn sàn ${severityFloor})` : level,
                                };
                            })}
                        />
                    </Form.Item>

                    {canSelectVerdict && (
                        <Form.Item label='Phân loại tính FPY' style={{ marginBottom: 12 }}>
                            <Radio.Group
                                value={verdict}
                                onChange={(event) => setVerdict(event.target.value as QuickIssueVerdict)}
                                optionType='button'
                            >
                                <Radio.Button value='fail' data-testid='cvat-ext-quick-verdict-fail'>
                                    Lỗi sai (Fail)
                                </Radio.Button>
                                <Radio.Button value='edge' data-testid='cvat-ext-quick-verdict-edge'>
                                    Lệch biên (Edge Deviance)
                                </Radio.Button>
                            </Radio.Group>
                        </Form.Item>
                    )}

                    <Form.Item
                        label='Khoảng frame (tuỳ chọn)'
                        validateStatus={frameRangeError ? 'error' : undefined}
                        help={frameRangeError ?? `Phạm vi hợp lệ: ${startFrame}..${stopFrame}`}
                        style={{ marginBottom: 12 }}
                    >
                        <Space>
                            <InputNumber
                                min={startFrame}
                                max={stopFrame}
                                precision={0}
                                placeholder='Từ frame'
                                value={frameStart}
                                onChange={(val) => setFrameStart(typeof val === 'number' ? val : null)}
                            />
                            <Text type='secondary'>đến</Text>
                            <InputNumber
                                min={startFrame}
                                max={stopFrame}
                                precision={0}
                                placeholder='Đến frame'
                                value={frameEnd}
                                onChange={(val) => setFrameEnd(typeof val === 'number' ? val : null)}
                            />
                            <Button
                                size='small'
                                type='link'
                                onClick={() => {
                                    setFrameStart(frameNumber);
                                    setFrameEnd(frameNumber);
                                }}
                            >
                                Frame hiện tại
                            </Button>
                        </Space>
                    </Form.Item>

                    <Form.Item
                        label='Mô tả'
                        required
                        style={{ marginBottom: submitError ? 12 : 0 }}
                    >
                        <Input.TextArea
                            rows={3}
                            value={description}
                            data-testid='cvat-ext-quick-issue-description'
                            onChange={(event) => {
                                setDescription(event.target.value);
                                if (submitError) setSubmitError(null);
                            }}
                            placeholder='Mô tả ngắn gọn lỗi hoặc điểm cần làm rõ...'
                            autoFocus
                        />
                    </Form.Item>

                    {submitError && (
                        <Alert type='error' showIcon message={submitError} />
                    )}
                </Form>
            </Modal>
        </>
    );
}
