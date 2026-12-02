// Copyright (C) CVAT.ai Corporation
//
// SPDX-License-Identifier: MIT

import React, { useEffect, useMemo, useState } from 'react';
import { WarningOutlined } from '@ant-design/icons';
import Button from 'antd/lib/button';
import Checkbox from 'antd/lib/checkbox';
import Input from 'antd/lib/input';
import Modal from 'antd/lib/modal';
import Radio from 'antd/lib/radio';
import Select from 'antd/lib/select';
import Tag from 'antd/lib/tag';
import Text from 'antd/lib/typography/Text';
import { Issue, ObjectState, ObjectType } from 'cvat-core-wrapper';

import {
    formatSeverityLabel,
    IssueTaxonomy,
} from '../utils/issue-taxonomy';
import { openIssuesForObject } from '../utils/defect-menu';
import { QcRole } from './qc-types';
import {
    extractContextTags,
    fetchPrecedentMatches,
    RulingPrecedentItem,
} from '../utils/precedents-client';
import {
    AnnotatorEscalationKind,
    buildCreateDefectPayload,
    buildFrameCuboidOptions,
    buildModalDefectCategories,
    canOpenCreateDefectModal,
    collectOpenCodesForObject,
    CreateDefectModalMode,
    CreateDefectSubmitPayload,
    DefectScopeType,
    DefectTargetType,
    definitionSeverity,
    deriveInitialEditModalState,
    ModalDefectCategory,
    resolveDefaultCuboidClientId,
    resolveDefaultPointCoords,
    SensorVisibilityType,
    UnclearAspectChoice,
} from '../utils/create-defect-helpers';

export * from '../utils/create-defect-helpers';

export interface QcCreateDefectModalProps {
    open: boolean;
    mode: CreateDefectModalMode;
    editingIssue?: Issue | null;
    taskId?: number | null;
    userRole: QcRole | null;
    frame: number;
    states: ObjectState[];
    activatedStateID: number | null;
    issues: Issue[];
    taxonomy: IssueTaxonomy | null;
    availableLabels: string[];
    submitting?: boolean;
    onSubmit: (payload: CreateDefectSubmitPayload) => Promise<void> | void;
    onCancel: () => void;
}

function getSeverityColor(sev?: string): string {
    if (sev === 'critical') return 'red';
    if (sev === 'minor') return 'blue';
    return 'orange';
}

export default function QcCreateDefectModal(props: QcCreateDefectModalProps): JSX.Element | null {
    const {
        open,
        mode,
        editingIssue = null,
        taskId = null,
        userRole,
        frame,
        states,
        activatedStateID,
        issues,
        taxonomy,
        availableLabels,
        submitting = false,
        onSubmit,
        onCancel,
    } = props;

    const authorized = canOpenCreateDefectModal(mode, userRole);
    const frameCuboidOptions = useMemo(() => buildFrameCuboidOptions(states), [states]);
    const editInitState = useMemo(
        () => (editingIssue ? deriveInitialEditModalState(editingIssue, frameCuboidOptions) : null),
        [editingIssue, frameCuboidOptions],
    );
    const cuboidOptions = useMemo(
        () => (editInitState?.syntheticCuboidOption ?
            [editInitState.syntheticCuboidOption, ...frameCuboidOptions] :
            frameCuboidOptions),
        [editInitState, frameCuboidOptions],
    );

    const [targetType, setTargetType] = useState<DefectTargetType>('cuboid');
    const [selectedCuboidId, setSelectedCuboidId] = useState<number | null>(null);
    const [selectedCategory, setSelectedCategory] = useState<ModalDefectCategory['code']>('E3');
    const [selectedDefectCode, setSelectedDefectCode] = useState<string>('GEO-SIZE');
    const [scope, setScope] = useState<DefectScopeType>('track');
    const [expectedClass, setExpectedClass] = useState<string>('');
    const [coordX, setCoordX] = useState<string>('10');
    const [coordY, setCoordY] = useState<string>('0');
    const [coordZ, setCoordZ] = useState<string>('0');
    const [visibility, setVisibility] = useState<SensorVisibilityType>('both');
    const [escalationKind, setEscalationKind] = useState<AnnotatorEscalationKind>('unclear');
    const [unclearAspect, setUnclearAspect] = useState<UnclearAspectChoice>('class');
    const [note, setNote] = useState<string>('');
    const [validationError, setValidationError] = useState<string | null>(null);
    const [suggestedPrecedents, setSuggestedPrecedents] = useState<RulingPrecedentItem[]>([]);
    const [loadingPrecedents, setLoadingPrecedents] = useState<boolean>(false);
    const [selectedPrecedent, setSelectedPrecedent] = useState<RulingPrecedentItem | null>(null);
    const [escalateUnmatched, setEscalateUnmatched] = useState<boolean>(false);

    useEffect(() => {
        if (!open) return;
        if (editingIssue && editInitState) {
            setTargetType(editInitState.targetType);
            setSelectedCuboidId(editInitState.selectedCuboidId);
            setSelectedCategory(editInitState.selectedCategory);
            setSelectedDefectCode(editInitState.selectedDefectCode);
            setScope(editInitState.scope);
            setExpectedClass(editInitState.expectedClass);
            setCoordX(String(editInitState.coords[0]));
            setCoordY(String(editInitState.coords[1]));
            setCoordZ(String(editInitState.coords[2]));
            setVisibility(editInitState.visibility);
            setEscalationKind('unclear');
            setUnclearAspect('class');
            setNote(editInitState.note);
            setValidationError(null);
            setSelectedPrecedent(null);
            setEscalateUnmatched(false);
            return;
        }
        const defaultClientId = resolveDefaultCuboidClientId(frameCuboidOptions, activatedStateID);
        const defaultCuboid = frameCuboidOptions.find((o) => o.clientID === defaultClientId) ?? null;
        const [dx, dy, dz] = resolveDefaultPointCoords(defaultCuboid);

        setTargetType(defaultClientId !== null ? 'cuboid' : 'point');
        setSelectedCuboidId(defaultClientId);
        setSelectedCategory('E3');
        setSelectedDefectCode('GEO-SIZE');
        setScope(defaultCuboid && !defaultCuboid.isTrack ? 'frame' : 'track');
        setExpectedClass('');
        setCoordX(String(dx));
        setCoordY(String(dy));
        setCoordZ(String(dz));
        setVisibility('both');
        setEscalationKind('unclear');
        setUnclearAspect('class');
        setNote('');
        setValidationError(null);
        setSelectedPrecedent(null);
        setEscalateUnmatched(false);
    }, [open, mode, editingIssue?.id]);

    const selectedCuboid = useMemo(
        () => cuboidOptions.find((opt) => opt.clientID === selectedCuboidId) ?? null,
        [cuboidOptions, selectedCuboidId],
    );

    const effCodeForMatch = targetType === 'point' ? 'EXI-MISS' : selectedDefectCode;
    const effLabelForMatch = (expectedClass || selectedCuboid?.labelName || '').trim();

    useEffect(() => {
        if (!open || mode !== 'qc_defect') {
            setSuggestedPrecedents([]);
            return undefined;
        }
        let cancelled = false;
        const timer = setTimeout(async () => {
            setLoadingPrecedents(true);
            try {
                const tags = extractContextTags({
                    label: effLabelForMatch,
                    text: `${visibility} ${note}`,
                });
                const res = await fetchPrecedentMatches({
                    defectCode: effCodeForMatch,
                    label: effLabelForMatch,
                    tags,
                    taskId,
                    limit: 3,
                });
                if (!cancelled) {
                    setSuggestedPrecedents(res.matches || []);
                }
            } catch {
                if (!cancelled) setSuggestedPrecedents([]);
            } finally {
                if (!cancelled) setLoadingPrecedents(false);
            }
        }, 200);
        return () => {
            cancelled = true;
            clearTimeout(timer);
        };
    }, [open, mode, effCodeForMatch, effLabelForMatch, visibility, note, taskId]);

    const categories = useMemo(
        () => buildModalDefectCategories(taxonomy, Boolean(selectedCuboid?.isTrack)),
        [taxonomy, selectedCuboid?.isTrack],
    );
    const activeCatObj = useMemo(
        () => categories.find((c) => c.code === selectedCategory) || categories[0],
        [categories, selectedCategory],
    );
    const activeSubDefect = useMemo(
        () => activeCatObj?.defects.find((d) => d.code === selectedDefectCode) || activeCatObj?.defects[0] || null,
        [activeCatObj, selectedDefectCode],
    );
    const definitionSev = targetType === 'point' ?
        definitionSeverity('EXI-MISS', taxonomy, 'major') :
        definitionSeverity(activeSubDefect?.code || '', taxonomy, activeSubDefect?.severity);

    const selectedStateObj = useMemo(
        () => states.find((s) => s.clientID === selectedCuboidId) ?? null,
        [states, selectedCuboidId],
    );
    const selectedTrackSid = (
        selectedStateObj?.objectType === ObjectType.TRACK && typeof selectedStateObj.serverID === 'number' ?
            selectedStateObj.serverID :
            null
    );
    const selectedShapeSid = (
        selectedStateObj?.objectType === ObjectType.SHAPE && typeof selectedStateObj.serverID === 'number' ?
            selectedStateObj.serverID :
            null
    );
    const existingObjectIssues = useMemo(
        () => (selectedStateObj ? openIssuesForObject(issues, selectedTrackSid, selectedShapeSid) : []),
        [issues, selectedStateObj, selectedTrackSid, selectedShapeSid],
    );
    const openCodeMap = useMemo(
        () => collectOpenCodesForObject(issues, selectedTrackSid, selectedShapeSid, editingIssue?.id ?? null),
        [issues, selectedTrackSid, selectedShapeSid, editingIssue?.id],
    );

    if (!authorized) return null;

    const handleSubmit = async (): Promise<void> => {
        const res = buildCreateDefectPayload({
            mode,
            editingIssueId: editingIssue?.id ?? null,
            userRole,
            frame,
            targetType,
            selectedCuboid,
            selectedCategoryCode: activeCatObj?.code,
            selectedDefect: activeSubDefect,
            scope,
            expectedClass,
            coords: [Number(coordX), Number(coordY), Number(coordZ)],
            visibility,
            escalationKind,
            unclearAspect,
            note,
            taxonomy,
            openCodeMap,
        });
        if (!res.ok || !res.payload) {
            setValidationError(res.error || 'Kiểm tra thông tin bắt buộc.');
            return;
        }
        setValidationError(null);

        const payload = { ...res.payload };
        if (selectedPrecedent) {
            payload.precedentId = selectedPrecedent.id;
            payload.precedentCode = selectedPrecedent.code;
            payload.params = {
                ...(payload.params || {}),
                precedent_code: selectedPrecedent.code,
                precedent_rule: selectedPrecedent.guideline_rule,
            };
        } else if (escalateUnmatched) {
            payload.escalateUnmatchedPrecedent = true;
            payload.params = {
                ...(payload.params || {}),
                needs_new_precedent: 'true',
            };
        }
        await onSubmit(payload);
    };

    const isEditing = Boolean(editingIssue);

    return (
        <Modal
            className='cvat-qc-create-defect-modal'
            open={open}
            width={620}
            title={
                mode === 'annotator_escalation' ?
                    `Báo chưa rõ (F${frame})` :
                    isEditing ? `Sửa lỗi #${editingIssue?.id} (F${frame})` : `Báo lỗi 3D (F${frame})`
            }
            okText={
                mode === 'annotator_escalation' ? 'Gửi' : isEditing ? 'Lưu' : 'Tạo lỗi'
            }
            cancelText='Hủy'
            okButtonProps={{ loading: submitting }}
            cancelButtonProps={{ disabled: submitting }}
            onOk={handleSubmit}
            onCancel={onCancel}
        >
            <div className='cvat-qc-create-defect-body'>
                <div className='cvat-qc-modal-field'>
                    <div className='cvat-qc-modal-field-head'>
                        <span>Đối tượng</span>
                        <Radio.Group
                            size='small'
                            value={targetType}
                            disabled={isEditing}
                            onChange={(e) => setTargetType(e.target.value as DefectTargetType)}
                        >
                            <Radio value='cuboid'>Hộp 3D</Radio>
                            <Radio value='point'>Điểm 3D (Bỏ sót)</Radio>
                        </Radio.Group>
                    </div>
                    {targetType === 'cuboid' ? (
                        <Select
                            size='small'
                            placeholder='Chọn hộp 3D đã lưu...'
                            value={selectedCuboidId ?? undefined}
                            disabled={isEditing}
                            onChange={(v) => setSelectedCuboidId(v)}
                            options={cuboidOptions.map((opt) => ({
                                value: opt.clientID,
                                label: `${opt.displayLabel}${opt.saved ? '' : ' (chưa lưu)'}`,
                                disabled: !opt.saved,
                            }))}
                        />
                    ) : (
                        <div className='cvat-qc-modal-coords-row'>
                            <Input size='small' prefix='X' value={coordX} onChange={(e) => setCoordX(e.target.value)} />
                            <Input size='small' prefix='Y' value={coordY} onChange={(e) => setCoordY(e.target.value)} />
                            <Input size='small' prefix='Z' value={coordZ} onChange={(e) => setCoordZ(e.target.value)} />
                        </div>
                    )}
                </div>

                {mode === 'qc_defect' && targetType === 'cuboid' && (
                    <>
                        <div className='cvat-qc-modal-field'>
                            <div className='cvat-qc-modal-field-head'>
                                <span>Nhóm &amp; Loại lỗi</span>
                                <Select
                                    size='small'
                                    value={scope}
                                    style={{ width: 130 }}
                                    onChange={(v) => setScope(v)}
                                    options={[
                                        { value: 'track', label: 'Toàn track', disabled: !selectedCuboid?.isTrack },
                                        { value: 'frame', label: 'Frame hiện tại' },
                                    ]}
                                />
                            </div>
                            <div className='cvat-qc-modal-category-tabs'>
                                {categories.map((cat) => (
                                    <Button
                                        key={cat.code}
                                        size='small'
                                        type={activeCatObj?.code === cat.code ? 'primary' : 'default'}
                                        onClick={() => {
                                            setSelectedCategory(cat.code);
                                            const first = cat.defects[0];
                                            if (first) setSelectedDefectCode(first.code);
                                        }}
                                    >
                                        {cat.title}
                                    </Button>
                                ))}
                            </div>
                            <div className='cvat-qc-modal-subdefect-list'>
                                {(activeCatObj?.defects || []).map((def) => {
                                    const isSel = activeSubDefect?.code === def.code;
                                    const itemSev = definitionSeverity(def.code, taxonomy, def.severity);
                                    return (
                                        <button
                                            key={def.code}
                                            type='button'
                                            className={`cvat-qc-modal-subdefect-item ${isSel ? 'selected' : ''}`}
                                            onClick={() => setSelectedDefectCode(def.code)}
                                        >
                                            <span className='cvat-qc-modal-subdefect-main'>
                                                <Text strong>{def.label}</Text>
                                                <Tag style={{ margin: 0 }}>{def.code}</Tag>
                                            </span>
                                            <span className='cvat-qc-modal-subdefect-badges'>
                                                <Tag
                                                    color={getSeverityColor(itemSev)}
                                                    style={{ margin: 0 }}
                                                >
                                                    {formatSeverityLabel(itemSev)}
                                                </Tag>
                                            </span>
                                        </button>
                                    );
                                })}
                            </div>
                        </div>

                        <div className='cvat-qc-precedent-suggest-box'>
                            <div className='cvat-qc-modal-field-head'>
                                <span>{`Tiền lệ khớp tự động (${loadingPrecedents ? 'đang tìm…' : suggestedPrecedents.length})`}</span>
                                <Checkbox
                                    checked={escalateUnmatched}
                                    onChange={(e) => {
                                        setEscalateUnmatched(e.target.checked);
                                        if (e.target.checked) setSelectedPrecedent(null);
                                    }}
                                >
                                    Không khớp → Báo ca mới
                                </Checkbox>
                            </div>
                            {suggestedPrecedents.length === 0 ? (
                                <Text type='secondary' style={{ fontSize: 11.5 }}>
                                    Chưa có tiền lệ khớp. Tích &ldquo;Không khớp → Báo ca mới&rdquo; để chuyển cấp.
                                </Text>
                            ) : (
                                suggestedPrecedents.map((prec) => {
                                    const active = selectedPrecedent?.id === prec.id;
                                    return (
                                        <div
                                            key={prec.id}
                                            className={`cvat-qc-precedent-suggest-card ${active ? 'selected' : ''}`}
                                            onClick={() => {
                                                setSelectedPrecedent(active ? null : prec);
                                                if (!active) setEscalateUnmatched(false);
                                            }}
                                        >
                                            <div style={{ minWidth: 0 }}>
                                                <div style={{ fontWeight: 600, fontSize: 12 }}>
                                                    {`${prec.code} · ${prec.decision} (${prec.object_label || 'mọi lớp'})`}
                                                </div>
                                                <div style={{ fontSize: 11, color: '#4b5563' }}>
                                                    {prec.guideline_rule}
                                                </div>
                                            </div>
                                            <Tag color={active ? 'green' : 'default'} style={{ margin: 0 }}>
                                                {active ? 'Đã đính kèm' : `Đã dẫn ${prec.citation_count}×`}
                                            </Tag>
                                        </div>
                                    );
                                })
                            )}
                        </div>
                    </>
                )}

                {mode === 'qc_defect' && (targetType === 'point' || activeCatObj?.code === 'E2' || activeSubDefect?.code === 'CLS-LABEL' || activeSubDefect?.code === 'EXI-MISS') && (
                    <div className='cvat-qc-modal-field'>
                        <div className='cvat-qc-modal-field-head'>
                            <span>{targetType === 'point' ? 'Lớp kỳ vọng' : 'Lớp đúng (tùy chọn)'}</span>
                        </div>
                        <Select
                            size='small'
                            allowClear
                            showSearch
                            placeholder='Chọn lớp...'
                            value={expectedClass || undefined}
                            onChange={(v) => setExpectedClass(v || '')}
                            options={availableLabels.map((lbl) => ({ value: lbl, label: lbl }))}
                        />
                    </div>
                )}

                {mode === 'annotator_escalation' && (
                    <div className='cvat-qc-modal-field'>
                        <div className='cvat-qc-modal-field-head'>
                            <span>Lý do</span>
                            <Radio.Group
                                size='small'
                                value={escalationKind}
                                onChange={(e) => setEscalationKind(e.target.value as AnnotatorEscalationKind)}
                            >
                                <Radio value='unclear'>Chưa rõ lớp / thuộc tính</Radio>
                                <Radio value='unknown'>Đối tượng lạ</Radio>
                            </Radio.Group>
                        </div>
                        {escalationKind === 'unclear' && (
                            <Radio.Group
                                size='small'
                                value={unclearAspect}
                                onChange={(e) => setUnclearAspect(e.target.value as UnclearAspectChoice)}
                            >
                                <Radio value='class'>Chưa rõ phân lớp</Radio>
                                <Radio value='attribute'>Chưa rõ thuộc tính</Radio>
                                <Radio value='both'>Cả hai</Radio>
                            </Radio.Group>
                        )}
                    </div>
                )}

                <div className='cvat-qc-modal-field' style={{ flexDirection: 'row', gap: 12 }}>
                    <div style={{ flex: 1 }}>
                        <Text strong style={{ fontSize: 11.5 }}>Quan sát</Text>
                        <Select
                            size='small'
                            style={{ width: '100%' }}
                            value={visibility}
                            onChange={(v) => setVisibility(v)}
                            options={[
                                { value: 'both', label: 'LiDAR + Camera' },
                                { value: 'lidar', label: 'Chỉ LiDAR' },
                                { value: 'context_image', label: 'Chỉ Camera' },
                            ]}
                        />
                    </div>
                    {mode === 'qc_defect' && (
                        <div style={{ width: 120 }}>
                            <Text strong style={{ fontSize: 11.5 }}>Mức độ</Text>
                            <div>
                                <Tag
                                    className='cvat-qc-modal-severity-readonly'
                                    color={getSeverityColor(definitionSev)}
                                    title='Cố định theo mã lỗi'
                                    style={{ margin: 0 }}
                                >
                                    {formatSeverityLabel(definitionSev)}
                                </Tag>
                            </div>
                        </div>
                    )}
                </div>

                <div className='cvat-qc-modal-field'>
                    <Text strong style={{ fontSize: 11.5 }}>Ghi chú</Text>
                    <Input.TextArea
                        rows={2}
                        size='small'
                        placeholder='Hướng dẫn sửa ngắn gọn...'
                        value={note}
                        onChange={(e) => setNote(e.target.value)}
                    />
                </div>

                {validationError && (
                    <div className='cvat-qc-modal-warn-banner'>
                        <WarningOutlined /> {validationError}
                    </div>
                )}
            </div>
        </Modal>
    );
}
