// Copyright (C) CVAT.ai Corporation
//
// SPDX-License-Identifier: MIT

import React, {
    useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState,
} from 'react';
import ReactDOM from 'react-dom';
import { useDispatch, useSelector } from 'react-redux';
import Button from 'antd/lib/button';
import Input from 'antd/lib/input';
import Tag from 'antd/lib/tag';
import Typography from 'antd/lib/typography';
import message from 'antd/lib/message';

import { CombinedState, ContextMenuType } from 'reducers';
import { shallowEqual } from 'utils/redux';
import { activateObject, updateCanvasContextMenu } from 'actions/annotation-actions';
import { Canvas3d } from 'cvat-canvas3d-wrapper';
import { DimensionType, ObjectState, ObjectType } from 'cvat-core-wrapper';
import { useCanvas3dBridge } from './canvas3d-bridge-di';
import {
    formatSeverityLabel,
    mapToPrimaryCategory,
    parseIssueComment,
    PLAIN_CUBOID_DEFECT_ACTIONS,
    plainTitleForIssue,
    resolveServerDefectCode,
} from './utils/issue-taxonomy';
import {
    deriveDefectContextMenuAccess,
    nearbyMissingIssues,
    openIssuesForObject,
} from './utils/defect-menu';
import { formatQuickSubmissionError, type QuickIssueVerdict } from './utils/quick-issue-logger-core';
import { create3DIssueAsync } from './review-qc-actions';
import { dispatchSelectSidebarTab } from './utils/plugin-di';

const { Text } = Typography;

type PointMenuMode = 'missing' | 'unknown' | 'unclear';

interface PointMenuState {
    position: number[];
    left: number;
    top: number;
}

export interface DefectMenuItem {
    id: string;
    code: string;
    primaryCategory: string;
    label: string;
    defaultNote?: string;
    severity?: 'minor' | 'major' | 'critical';
    trackOnly?: boolean;
}

const FALLBACK_CLASSES = ['Vehicle', 'Pedestrian', 'Two-wheels', 'Animal', 'Obstacle'];

function toPosition16(raw?: number[]): number[] {
    const out = new Array<number>(16).fill(0);
    if (!Array.isArray(raw)) return out;
    for (let i = 0; i < Math.min(9, raw.length); i++) {
        const v = Number(raw[i]);
        out[i] = Number.isFinite(v) ? v : 0;
    }
    return out;
}

export default function DefectContextMenu3D(): JSX.Element | null {
    const dispatch = useDispatch();
    const {
        visible,
        left: reduxLeft,
        top: reduxTop,
        clientID,
        type,
        objectStates,
        issues,
        frame,
        jobInstance,
        workspace,
        canvasInstance,
        ready,
    } = useSelector((state: CombinedState) => ({
        visible: state.annotation.canvas.contextMenu.visible,
        left: state.annotation.canvas.contextMenu.left,
        top: state.annotation.canvas.contextMenu.top,
        clientID: state.annotation.canvas.contextMenu.clientID,
        type: state.annotation.canvas.contextMenu.type,
        objectStates: state.annotation.annotations.states,
        issues: state.review.issues,
        frame: state.annotation.player.frame.number,
        jobInstance: state.annotation.job.instance,
        workspace: state.annotation.workspace,
        canvasInstance: state.annotation.canvas.instance,
        ready: state.annotation.canvas.ready,
    }), shallowEqual);

    const is3D = jobInstance?.dimension === DimensionType.DIMENSION_3D;
    const canvas3dInstance = is3D && canvasInstance instanceof Canvas3d ? canvasInstance : null;
    const canvasBridge = useCanvas3dBridge(canvas3dInstance);

    const menuRef = useRef<HTMLDivElement | null>(null);
    const [pointMenu, setPointMenu] = useState<PointMenuState | null>(null);
    const [pointMode, setPointMode] = useState<PointMenuMode>('missing');
    const [selectedItemId, setSelectedItemId] = useState<string>('dim_size');
    const [verdict, setVerdict] = useState<QuickIssueVerdict>('fail');
    const [missingClass, setMissingClass] = useState('');
    const [targetClass, setTargetClass] = useState('');
    const [note, setNote] = useState('');
    const [clampedPos, setClampedPos] = useState<{ left: number; top: number }>({ left: 0, top: 0 });
    const [readonlyReview, setReadonlyReview] = useState<boolean>(
        () => typeof document !== 'undefined' && document.body?.dataset?.qcReadonlyAnnotations === 'true',
    );

    useEffect(() => {
        if (typeof window === 'undefined') return undefined;
        const syncReadonly = (event: Event): void => {
            const detail = (event as CustomEvent<{ readonly?: boolean }>)?.detail;
            if (typeof detail?.readonly === 'boolean') {
                setReadonlyReview(detail.readonly);
            } else if (typeof document !== 'undefined') {
                setReadonlyReview(document.body?.dataset?.qcReadonlyAnnotations === 'true');
            }
        };
        window.addEventListener('cvat-ext:readonly-review-changed', syncReadonly);
        return () => window.removeEventListener('cvat-ext:readonly-review-changed', syncReadonly);
    }, []);

    const { shapeMenuAllowed, pointMenuAllowed } = deriveDefectContextMenuAccess({
        is3D,
        workspace,
        readonlyReview,
    });

    const jobLabels = useMemo<string[]>(() => {
        const raw = (jobInstance as any)?.labels;
        return Array.isArray(raw) && raw.length > 0 ?
            raw.map((l: any) => String(l.name || '')).filter(Boolean) :
            FALLBACK_CLASSES;
    }, [jobInstance]);

    const shapeState = clientID !== null ?
        objectStates.find((s: ObjectState) => s.clientID === clientID) ?? null : null;
    const isTrack = shapeState?.objectType === ObjectType.TRACK;

    const availableItems = useMemo<DefectMenuItem[]>(() => {
        const items: DefectMenuItem[] = PLAIN_CUBOID_DEFECT_ACTIONS
            .filter((act) => isTrack || !act.trackOnly)
            .map((act) => ({
                id: act.id,
                code: act.preferredCode,
                primaryCategory: act.fallbackCode,
                label: act.label,
                defaultNote: act.defaultNote,
                severity: act.defaultSeverity,
                trackOnly: act.trackOnly,
            }));
        items.push(
            {
                id: 'CLS-UNK',
                code: 'CLS-UNK',
                primaryCategory: 'E2',
                label: 'Hỏi làm rõ — Đối tượng mơ hồ (CLS-UNK)',
                defaultNote: 'Đối tượng mơ hồ / chưa biết — cần xác nhận nhãn',
                severity: 'major',
            },
            {
                id: 'CLS-UNCL',
                code: 'CLS-UNCL',
                primaryCategory: 'E2',
                label: 'Hỏi làm rõ — Lớp / thuộc tính (CLS-UNCL)',
                defaultNote: 'Chưa rõ nhãn lớp hoặc thuộc tính — cần xác nhận',
                severity: 'major',
            },
        );
        return items;
    }, [isTrack]);

    const selectedItem = useMemo<DefectMenuItem | null>(
        () => availableItems.find((it) => it.id === selectedItemId) ?? availableItems[0] ?? null,
        [availableItems, selectedItemId],
    );

    const shapeMenuVisible = shapeMenuAllowed && visible && ready && type === ContextMenuType.CANVAS_SHAPE && !!shapeState;
    const pointMenuVisible = pointMenuAllowed && !shapeMenuVisible && !(visible && type === ContextMenuType.CANVAS_SHAPE) && !!pointMenu;
    const anyVisible = shapeMenuVisible || pointMenuVisible;
    const isClarificationSelected = selectedItem?.code === 'CLS-UNK' || selectedItem?.code === 'CLS-UNCL';

    useEffect(() => {
        document.body.dataset.qcDefectMenuActive = shapeMenuVisible ? 'true' : 'false';
        return () => { delete document.body.dataset.qcDefectMenuActive; };
    }, [shapeMenuVisible]);

    const closeMenu = useCallback((): void => {
        setPointMenu(null);
        if (visible && shapeMenuAllowed) {
            dispatch(updateCanvasContextMenu(false, 0, 0));
        }
    }, [visible, shapeMenuAllowed, dispatch]);

    useEffect(() => {
        if (shapeMenuVisible) {
            setPointMenu(null);
            setSelectedItemId('dim_size');
            setVerdict('fail');
            setTargetClass('');
            setNote('');
            setClampedPos({ left: reduxLeft, top: reduxTop });
        }
    }, [shapeMenuVisible, reduxLeft, reduxTop, clientID, frame]);

    useEffect(() => {
        if (!canvas3dInstance || (!pointMenuAllowed && !shapeMenuAllowed)) return undefined;
        return canvasBridge.attachContextMenuListeners({
            onShapeContextMenu: shapeMenuAllowed ? ({ clientID: hitClientID, clientX, clientY }) => {
                setPointMenu(null);
                dispatch(activateObject(hitClientID, null, null));
                canvas3dInstance.activate(hitClientID);
                dispatch(updateCanvasContextMenu(true, clientX, clientY, null, ContextMenuType.CANVAS_SHAPE));
            } : undefined,
            onClearSelection: () => {
                dispatch(activateObject(null, null, null));
                canvas3dInstance.activate(null);
            },
            onPointContextMenu: pointMenuAllowed ? ({ clientX, clientY, position }) => {
                if (visible) dispatch(updateCanvasContextMenu(false, 0, 0, null, ContextMenuType.CANVAS_SHAPE));
                setNote('');
                setMissingClass('');
                setPointMode('missing');
                setPointMenu({ position: toPosition16(position), left: clientX, top: clientY });
                setClampedPos({ left: clientX, top: clientY });
            } : undefined,
        });
    }, [canvas3dInstance, canvasBridge, shapeMenuAllowed, pointMenuAllowed, visible, dispatch]);

    useEffect(() => {
        if (!anyVisible) return undefined;
        const onWindowMouseDown = (event: MouseEvent): void => {
            if (event.button === 0 && menuRef.current && !menuRef.current.contains(event.target as HTMLElement)) {
                closeMenu();
            }
        };
        window.addEventListener('mousedown', onWindowMouseDown, true);
        return () => window.removeEventListener('mousedown', onWindowMouseDown, true);
    }, [anyVisible, closeMenu]);

    const clampToViewport = useCallback((): void => {
        const el = menuRef.current;
        if (!el) return;
        const margin = 12;
        setClampedPos((prev) => ({
            top: Math.max(margin, Math.min(prev.top, window.innerHeight - el.clientHeight - margin)),
            left: Math.max(margin, Math.min(prev.left, window.innerWidth - el.clientWidth - margin)),
        }));
    }, []);

    useLayoutEffect(() => {
        if (!anyVisible || !menuRef.current) return undefined;
        clampToViewport();
        const obs = new ResizeObserver(clampToViewport);
        obs.observe(menuRef.current);
        return () => obs.disconnect();
    }, [anyVisible, clientID, pointMenu, pointMode, selectedItemId, clampToViewport]);

    const effectiveDefectCode = shapeMenuVisible ?
        (selectedItem?.code || 'DIM-SIZE') :
        (pointMode === 'missing' ? 'EXI-MISS' : pointMode === 'unknown' ? 'CLS-UNK' : 'CLS-UNCL');
    const definitionSeverity = resolveServerDefectCode(
        effectiveDefectCode,
        mapToPrimaryCategory(effectiveDefectCode) || 'E3',
        null,
    ).severity;

    const trackServerID = isTrack && typeof shapeState?.serverID === 'number' ? shapeState.serverID : null;
    const shapeServerID = !isTrack && typeof shapeState?.serverID === 'number' ? shapeState.serverID : null;
    const existingObjectIssues = useMemo(
        () => openIssuesForObject(issues, trackServerID, shapeServerID),
        [issues, trackServerID, shapeServerID],
    );
    const nearbyMissing = useMemo(
        () => (pointMenu ? nearbyMissingIssues(issues, frame, pointMenu.position) : []),
        [issues, frame, pointMenu],
    );

    const submitPointIssue = useCallback(async (): Promise<void> => {
        if (!pointMenu) return;
        const pos = pointMenu.position;
        const [px = 0, py = 0, pz = 0] = pos;
        const trimmedNote = note.trim();
        const params: Record<string, string> = {};
        let resolved: { code: string; severity: 'minor' | 'major' | 'critical' };
        let baseMsg: string;

        if (pointMode === 'unclear') {
            resolved = resolveServerDefectCode('CLS-UNCL', 'E2', null);
            params.sub_code = 'CLS-UNCL';
            params.unclear_aspect = 'both';
            baseMsg = `Chưa rõ lớp / thuộc tính tại (${px.toFixed(1)}, ${py.toFixed(1)}, ${pz.toFixed(1)})m`;
        } else if (pointMode === 'unknown') {
            resolved = resolveServerDefectCode('CLS-UNK', 'E2', null);
            params.sub_code = 'CLS-UNK';
            baseMsg = `Đối tượng mơ hồ / chưa biết tại (${px.toFixed(1)}, ${py.toFixed(1)}, ${pz.toFixed(1)})m`;
        } else {
            resolved = resolveServerDefectCode('EXI-MISS', 'E1', null);
            params.sub_code = 'EXI-MISS';
            if (missingClass) params.expected_class = missingClass;
            baseMsg = `Thiếu đối tượng${missingClass ? ` (${missingClass})` : ''} tại (${px.toFixed(1)}, ${py.toFixed(1)}, ${pz.toFixed(1)})m`;
        }

        const fullMsg = trimmedNote ? `${baseMsg}: ${trimmedNote}` : baseMsg;
        closeMenu();

        try {
            await (dispatch(create3DIssueAsync(pos, resolved.code, fullMsg, null, null, resolved.severity, params) as any) as Promise<any>);
            message.success('Đã ghi nhận issue 3D', 1.2);
        } catch (err: unknown) {
            message.error(formatQuickSubmissionError(err));
        }
    }, [pointMenu, pointMode, missingClass, note, closeMenu, dispatch]);

    const submitCuboidIssue = useCallback(async (): Promise<void> => {
        if (!shapeState) return;
        if (trackServerID === null && shapeServerID === null) {
            message.warning('Lưu nhãn trước khi ghi lỗi đối tượng 3D');
            return;
        }
        const item = selectedItem;
        if (!item) return;

        const isUnclear = item.code === 'CLS-UNCL';
        const isUnknown = item.code === 'CLS-UNK';
        const preferred = item.code;
        const resolved = resolveServerDefectCode(
            preferred,
            isUnclear || isUnknown ? 'E2' : item.primaryCategory,
            null,
        );
        const params: Record<string, string> = { sub_code: preferred };
        if (isUnclear) params.unclear_aspect = 'both';
        if (!isUnclear && !isUnknown && verdict === 'edge') params.verdict = 'edge';
        if (targetClass && preferred === 'CLS-WRG') params.expected_class = targetClass;

        const baseMsg = targetClass && preferred === 'CLS-WRG' ?
            `Sai nhãn đối tượng (đúng là ${targetClass})` :
            (item.defaultNote || item.label);
        const fullMsg = note.trim() ? `${baseMsg}: ${note.trim()}` : baseMsg;
        const pos16 = toPosition16(shapeState.points as number[] | undefined);

        closeMenu();

        try {
            await (dispatch(
                create3DIssueAsync(pos16, resolved.code, fullMsg, trackServerID, shapeServerID, resolved.severity, params) as any,
            ) as Promise<any>);
            message.success(`Đã ghi nhận: ${item.label}`, 1.2);
        } catch (err: unknown) {
            message.error(formatQuickSubmissionError(err));
        }
    }, [shapeState, trackServerID, shapeServerID, selectedItem, verdict, targetClass, note, closeMenu, dispatch]);

    if (!anyVisible) return null;

    const existingList = shapeMenuVisible ? existingObjectIssues.map((o) => o.issue) : nearbyMissing;

    return ReactDOM.createPortal(
        <div
            ref={menuRef}
            className='cvat-qc-simple-context-menu'
            style={{ left: clampedPos.left, top: clampedPos.top }}
            onContextMenu={(e) => e.preventDefault()}
        >
            <div className='cvat-qc-simple-menu-head'>
                <span>
                    {shapeMenuVisible ?
                        `${shapeState?.label?.name || 'Hộp 3D'} #${trackServerID ?? shapeServerID ?? 'chưa lưu'}` :
                        `Ghim điểm 3D (F${frame})`}
                </span>
                <Button size='small' type='text' title='Đóng' onClick={closeMenu}>✕</Button>
            </div>

            <div className='cvat-qc-simple-menu-body'>
                {existingList.length > 0 && (
                    <div className='cvat-qc-simple-existing-list'>
                        {existingList.map((iss) => {
                            const p = parseIssueComment(iss.comments?.[0]?.message || '');
                            const title = plainTitleForIssue(p);
                            const iid = iss.id as number;
                            return (
                                <button
                                    key={iid}
                                    type='button'
                                    className='cvat-qc-simple-existing-row'
                                    title='Xem lỗi trong danh sách'
                                    onClick={() => {
                                        closeMenu();
                                        dispatchSelectSidebarTab('issues', true);
                                        window.dispatchEvent(new CustomEvent('cvat-ext:focus-issue', {
                                            detail: { issueId: iid, frame: iss.frame },
                                        }));
                                    }}
                                >
                                    <Text ellipsis style={{ fontSize: 11, maxWidth: 260 }} title={title}>
                                        {`#${iid} ${title}`}
                                    </Text>
                                    <Tag style={{ margin: 0, fontSize: 10 }}>{p.code}</Tag>
                                </button>
                            );
                        })}
                    </div>
                )}

                {shapeMenuVisible ? (
                    <div className='cvat-qc-simple-defect-list'>
                        {availableItems.map((it) => (
                            <button
                                key={it.id}
                                type='button'
                                className={`cvat-qc-simple-defect-btn ${selectedItem?.id === it.id ? 'selected' : ''}`}
                                onClick={() => setSelectedItemId(it.id)}
                            >
                                <span>{it.label}</span>
                                <Tag style={{ margin: 0 }}>{it.code}</Tag>
                            </button>
                        ))}
                    </div>
                ) : (
                    <div className='cvat-qc-tab-chips'>
                        <button
                            type='button'
                            className={`cvat-qc-tab-chip ${pointMode === 'missing' ? 'active' : ''}`}
                            onClick={() => setPointMode('missing')}
                        >
                            Thiếu đối tượng (EXI-MISS)
                        </button>
                        <button
                            type='button'
                            className={`cvat-qc-tab-chip ${pointMode === 'unknown' ? 'active' : ''}`}
                            onClick={() => setPointMode('unknown')}
                        >
                            Hỏi làm rõ (CLS-UNK)
                        </button>
                        <button
                            type='button'
                            className={`cvat-qc-tab-chip ${pointMode === 'unclear' ? 'active' : ''}`}
                            onClick={() => setPointMode('unclear')}
                        >
                            Chưa rõ (CLS-UNCL)
                        </button>
                    </div>
                )}

                {shapeMenuVisible && !isClarificationSelected && (
                    <div className='cvat-qc-tab-chips'>
                        <button
                            type='button'
                            className={`cvat-qc-tab-chip ${verdict === 'fail' ? 'active' : ''}`}
                            onClick={() => setVerdict('fail')}
                        >
                            Lỗi sai (Fail)
                        </button>
                        <button
                            type='button'
                            className={`cvat-qc-tab-chip ${verdict === 'edge' ? 'active' : ''}`}
                            onClick={() => setVerdict('edge')}
                        >
                            Lệch biên (Edge)
                        </button>
                    </div>
                )}

                {((shapeMenuVisible && selectedItem?.code === 'CLS-WRG') || (pointMenuVisible && pointMode === 'missing')) && (
                    <div className='cvat-qc-simple-chips'>
                        {jobLabels.map((lbl) => {
                            const active = (shapeMenuVisible ? targetClass : missingClass) === lbl;
                            return (
                                <button
                                    key={lbl}
                                    type='button'
                                    className={`cvat-qc-simple-chip ${active ? 'active' : ''}`}
                                    onClick={() => (shapeMenuVisible ? setTargetClass(lbl) : setMissingClass(lbl))}
                                >
                                    {lbl}
                                </button>
                            );
                        })}
                    </div>
                )}

                <Input
                    size='small'
                    placeholder='Ghi chú thêm (tùy chọn)...'
                    value={note}
                    onChange={(e) => setNote(e.target.value)}
                    onPressEnter={() => { void (shapeMenuVisible ? submitCuboidIssue() : submitPointIssue()); }}
                />
            </div>

            <div className='cvat-qc-simple-menu-footer'>
                <span
                    className={`cvat-qc-severity-readonly sev-${definitionSeverity}`}
                    title='Mức độ theo mã lỗi'
                >
                    {formatSeverityLabel(definitionSeverity)}
                </span>
                <Button
                    size='small'
                    type='primary'
                    onClick={() => { void (shapeMenuVisible ? submitCuboidIssue() : submitPointIssue()); }}
                >
                    Ghi nhận
                </Button>
            </div>
        </div>,
        document.body,
    );
}
