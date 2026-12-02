// Copyright (C) CVAT.ai Corporation
//
// SPDX-License-Identifier: MIT

import React, {
    useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState,
} from 'react';
import ReactDOM from 'react-dom';
import { useDispatch, useSelector } from 'react-redux';
import Button from 'antd/lib/button';
import Checkbox from 'antd/lib/checkbox';
import Input from 'antd/lib/input';
import Tag from 'antd/lib/tag';
import Typography from 'antd/lib/typography';
import message from 'antd/lib/message';
import { CheckOutlined, EditOutlined, ReloadOutlined, WarningOutlined } from '@ant-design/icons';

import { CombinedState, ContextMenuType } from 'reducers';
import { shallowEqual } from 'utils/redux';
import { activateObject, updateCanvasContextMenu } from 'actions/annotation-actions';
import { Canvas3d } from 'cvat-canvas3d-wrapper';
import { DimensionType, ObjectState, ObjectType } from 'cvat-core-wrapper';
import { useCanvas3dBridge } from './canvas3d-bridge-di';
import {
    fetchIssueTaxonomy,
    formatSeverityLabel,
    invalidateIssueTaxonomyCache,
    isEscalationIssue,
    IssueTaxonomy,
    mapToPrimaryCategory,
    parseIssueComment,
    PLAIN_CUBOID_DEFECT_ACTIONS,
    plainTitleForIssue,
    resolveServerDefectCode,
} from './utils/issue-taxonomy';
import { getIssueStatus, IssueStatus } from './utils/issue-resolution';
import { logQcAuditEvent } from './utils/qc-audit-logger';
import {
    deriveDefectContextMenuAccess,
    nearbyMissingIssues,
    openIssuesForObject,
} from './utils/defect-menu';
import {
    citePrecedentOnIssue,
    extractContextTags,
    fetchPrecedentMatches,
    RulingPrecedentItem,
} from './utils/precedents-client';
import {
    create3DIssueAsync,
    markNotAnIssueAsync,
    rejectIssueFixAsync,
    resolveIssueQCAsync,
} from './review-qc-actions';

const { Text } = Typography;

type PointMenuMode = 'missing' | 'unclear' | 'unknown';
type UnclearAspectType = 'class' | 'attribute' | 'both';
type MissingVisibilityType = 'context_image' | 'lidar' | 'both';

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
    description?: string;
    defaultNote?: string;
    severity?: 'minor' | 'major' | 'critical';
    trackOnly?: boolean;
}

const FALLBACK_CLASSES = ['Vehicle', 'Pedestrian', 'Two-wheels', 'Animal', 'Obstacle'];
const UNKNOWN_MODEL_SENTINEL = '__UNKNOWN_MODEL__';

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
        jobID,
        jobInstance,
        authUserId,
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
        jobID: (state.annotation.job.instance?.id as number | undefined) ?? null,
        jobInstance: state.annotation.job.instance,
        authUserId: (state.auth?.user?.id as number | undefined) ?? null,
        workspace: state.annotation.workspace,
        canvasInstance: state.annotation.canvas.instance,
        ready: state.annotation.canvas.ready,
    }), shallowEqual);

    const is3D = jobInstance?.dimension === DimensionType.DIMENSION_3D;
    const canvas3dInstance = is3D && canvasInstance instanceof Canvas3d ? canvasInstance : null;
    const canvasBridge = useCanvas3dBridge(canvas3dInstance);

    const menuRef = useRef<HTMLDivElement | null>(null);
    const [taxonomy, setTaxonomy] = useState<IssueTaxonomy | null>(null);
    const [pointMenu, setPointMenu] = useState<PointMenuState | null>(null);
    const [pointMode, setPointMode] = useState<PointMenuMode>('missing');
    const [selectedItemId, setSelectedItemId] = useState<string>('bad_fit');
    const [annotatorCuboidMode, setAnnotatorCuboidMode] = useState<'unclear' | 'unknown'>('unclear');
    const [unclearClassChecked, setUnclearClassChecked] = useState(true);
    const [unclearAttrChecked, setUnclearAttrChecked] = useState(false);
    const [visContextImage, setVisContextImage] = useState(true);
    const [visLidar, setVisLidar] = useState(true);
    const [missingClass, setMissingClass] = useState('');
    const [targetClass, setTargetClass] = useState('');
    const [note, setNote] = useState('');
    const [clampedPos, setClampedPos] = useState<{ left: number; top: number }>({ left: 0, top: 0 });
    const [topPrecedent, setTopPrecedent] = useState<RulingPrecedentItem | null>(null);
    const [attachPrecedent, setAttachPrecedent] = useState<boolean>(false);

    useEffect(() => {
        if (!is3D || jobID === null) {
            setTaxonomy(null);
            return;
        }
        fetchIssueTaxonomy(jobID, authUserId).then(setTaxonomy);
    }, [is3D, jobID, authUserId]);

    const [, setJobCtxRevision] = useState(0);
    useEffect(() => {
        const onCtxUpdated = (): void => {
            setJobCtxRevision((v) => v + 1);
            if (is3D && jobID !== null) {
                const ctx = (window as any).__cvat3DQcJobContext;
                if (ctx?.jobId === jobID && ctx.roleResolved && ctx.userRole !== taxonomy?.userRole) {
                    fetchIssueTaxonomy(jobID, authUserId).then(setTaxonomy);
                }
            }
        };
        window.addEventListener('cvat-ext:job-context-updated', onCtxUpdated);
        return () => window.removeEventListener('cvat-ext:job-context-updated', onCtxUpdated);
    }, [is3D, jobID, authUserId, taxonomy?.userRole]);

    useEffect(() => {
        if (!is3D || jobID === null) return undefined;
        const onTaxUpdated = (): void => {
            invalidateIssueTaxonomyCache(jobID);
            fetchIssueTaxonomy(jobID, authUserId).then(setTaxonomy);
        };
        window.addEventListener('cvat-ext:taxonomy-updated', onTaxUpdated);
        return () => window.removeEventListener('cvat-ext:taxonomy-updated', onTaxUpdated);
    }, [is3D, jobID, authUserId]);

    const activeJobCtx = (typeof window !== 'undefined' && (window as any).__cvat3DQcJobContext?.jobId === jobID) ?
        (window as any).__cvat3DQcJobContext : null;

    const {
        isQcReviewer,
        isAnnotator,
        shapeMenuAllowed,
        pointMenuAllowed,
    } = deriveDefectContextMenuAccess({
        is3D,
        taxonomyLoaded: taxonomy !== null,
        taxonomy,
        activeJobCtx,
        jobStage: (jobInstance?.stage as string | undefined) ?? null,
        jobState: (jobInstance?.state as string | undefined) ?? null,
        workspace,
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
                id: 'CLS-UNCL',
                code: 'CLS-UNCL',
                primaryCategory: 'E2',
                label: 'Chưa rõ (Lớp / Thuộc tính)',
                defaultNote: 'Chưa rõ phân lớp hoặc thuộc tính — cần xác minh dọc track',
                severity: 'major',
            },
            {
                id: 'CLS-UNK',
                code: 'CLS-UNK',
                primaryCategory: 'E2',
                label: 'Đối tượng chưa biết',
                defaultNote: 'Đối tượng chưa biết — cần xác minh phân lớp',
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
            setSelectedItemId('bad_fit');
            setAnnotatorCuboidMode('unclear');
            setUnclearClassChecked(true);
            setUnclearAttrChecked(false);
            setVisContextImage(true);
            setVisLidar(true);
            setTargetClass('');
            setNote('');
            setAttachPrecedent(false);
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
                setPointMode(isAnnotator ? 'unclear' : 'missing');
                setUnclearClassChecked(true);
                setUnclearAttrChecked(false);
                setVisContextImage(true);
                setVisLidar(true);
                setAttachPrecedent(false);
                setPointMenu({ position: toPosition16(position), left: clientX, top: clientY });
                setClampedPos({ left: clientX, top: clientY });
            } : undefined,
        });
    }, [canvas3dInstance, canvasBridge, shapeMenuAllowed, pointMenuAllowed, isAnnotator, visible, dispatch]);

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

    const effectiveDefectCode = shapeMenuVisible ? (selectedItem?.code || 'GEO-SIZE') : (pointMode === 'missing' ? 'EXI-MISS' : 'CLS-UNCL');
    const definitionSeverity = resolveServerDefectCode(
        effectiveDefectCode,
        mapToPrimaryCategory(effectiveDefectCode) || 'E3',
        taxonomy,
    ).severity;
    const effectiveLabel = shapeMenuVisible ? (targetClass || shapeState?.label?.name || '') : missingClass;

    useEffect(() => {
        if (!anyVisible || !isQcReviewer) {
            setTopPrecedent(null);
            return undefined;
        }
        let cancelled = false;
        fetchPrecedentMatches({
            taskId: (jobInstance as any)?.taskId ?? null,
            defectCode: effectiveDefectCode,
            label: effectiveLabel || undefined,
            tags: extractContextTags({ label: effectiveLabel, text: note }),
            limit: 1,
        }).then((resp) => {
            if (!cancelled) setTopPrecedent((resp.matches || [])[0] || null);
        }).catch(() => {
            if (!cancelled) setTopPrecedent(null);
        });
        return () => { cancelled = true; };
    }, [anyVisible, isQcReviewer, effectiveDefectCode, effectiveLabel, note, jobInstance]);

    const unclearAspect: UnclearAspectType = unclearClassChecked && unclearAttrChecked ?
        'both' : unclearClassChecked ? 'class' : 'attribute';
    const unclearAspectLabel = unclearAspect === 'both' ? 'phân lớp + thuộc tính' : unclearAspect === 'class' ? 'phân lớp' : 'thuộc tính';
    const missingVisibility: MissingVisibilityType = visContextImage && visLidar ?
        'both' : visContextImage ? 'context_image' : 'lidar';
    const effectivePointMode: PointMenuMode = isAnnotator && pointMode === 'missing' ? 'unclear' : pointMode;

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

    const submitPointIssue = useCallback(async (opts?: { classOverride?: string; modeOverride?: PointMenuMode }): Promise<void> => {
        if (!pointMenu) return;
        const chosenClass = opts?.classOverride ?? missingClass;
        const targetMode: PointMenuMode = opts?.modeOverride || (chosenClass === UNKNOWN_MODEL_SENTINEL ? 'unknown' : effectivePointMode);
        const pos = pointMenu.position;
        const [px = 0, py = 0, pz = 0] = pos;
        const trimmedNote = note.trim();
        const params: Record<string, string> = {};
        let resolved: { code: string; severity: 'minor' | 'major' | 'critical' };
        let baseMsg: string;

        if (targetMode === 'unclear') {
            resolved = resolveServerDefectCode('CLS-UNCL', 'E2', taxonomy);
            params.sub_code = 'CLS-UNCL';
            params.unclear_aspect = unclearAspect;
            baseMsg = `Chưa rõ ${unclearAspectLabel} tại (${px.toFixed(1)}, ${py.toFixed(1)}, ${pz.toFixed(1)})m`;
        } else if (targetMode === 'unknown') {
            resolved = resolveServerDefectCode('CLS-UNK', 'E2', taxonomy);
            params.sub_code = 'CLS-UNK';
            baseMsg = `Đối tượng chưa biết tại (${px.toFixed(1)}, ${py.toFixed(1)}, ${pz.toFixed(1)})m`;
        } else {
            resolved = resolveServerDefectCode('EXI-MISS', 'E1', taxonomy);
            params.sub_code = 'EXI-MISS';
            params.visibility = missingVisibility;
            if (chosenClass) params.expected_class = chosenClass;
            baseMsg = `Thiếu đối tượng${chosenClass ? ` (${chosenClass})` : ''} tại (${px.toFixed(1)}, ${py.toFixed(1)}, ${pz.toFixed(1)})m`;
        }

        // Severity comes from the defect definition (server re-derives it authoritatively).
        const sev = resolved.severity;
        const fullMsg = trimmedNote ? `${baseMsg}: ${trimmedNote}` : baseMsg;
        closeMenu();
        window.dispatchEvent(new CustomEvent('cvat-ext:optimistic-3d-issue'));

        try {
            const saved = await (dispatch(create3DIssueAsync(pos, resolved.code, fullMsg, null, null, sev, params) as any) as Promise<any>);
            if (typeof saved?.id === 'number' && attachPrecedent && topPrecedent) {
                await citePrecedentOnIssue(saved.id, { precedent_id: topPrecedent.id }).catch(() => {});
            }
            if (jobID !== null) {
                logQcAuditEvent({
                    job_id: jobID, event_type: 'issue_created', issue_id: saved?.id ?? null, frame, code: resolved.code, severity: sev, status: 'open',
                }, { sendToServer: false });
            }
            message.success('Đã báo lỗi 3D', 1.2);
        } catch (err: any) {
            message.error(`Không thể báo lỗi: ${err?.message ?? err}`);
        }
    }, [pointMenu, missingClass, effectivePointMode, note, taxonomy, unclearAspect, unclearAspectLabel, missingVisibility, attachPrecedent, topPrecedent, closeMenu, dispatch, jobID, frame]);

    const submitCuboidIssue = useCallback(async (opts?: { itemOverride?: DefectMenuItem; classOverride?: string }): Promise<void> => {
        if (!shapeState) return;
        if (trackServerID === null && shapeServerID === null) {
            message.warning('Lưu nhãn trước khi báo lỗi');
            return;
        }
        const item = opts?.itemOverride ?? selectedItem;
        if (!item) return;

        const chosenClass = opts?.classOverride ?? targetClass;
        const isUnclear = item.code === 'CLS-UNCL' || (isAnnotator && annotatorCuboidMode === 'unclear');
        const isUnknown = !isUnclear && (item.code === 'CLS-UNK' || chosenClass === UNKNOWN_MODEL_SENTINEL || (isAnnotator && annotatorCuboidMode === 'unknown'));
        const preferred = isUnclear ? 'CLS-UNCL' : isUnknown ? 'CLS-UNK' : item.code;
        const resolved = resolveServerDefectCode(preferred, isUnclear || isUnknown ? 'E2' : item.primaryCategory, taxonomy);
        const params: Record<string, string> = { sub_code: preferred };
        if (isUnclear) params.unclear_aspect = unclearAspect;
        if (chosenClass && preferred === 'CLS-LABEL') params.expected_class = chosenClass;
        if (preferred === 'EXI-MISS') params.visibility = missingVisibility;

        const baseMsg = isUnclear ?
            `Chưa rõ ${unclearAspectLabel} — cần xác minh trên ${isTrack ? 'toàn track' : 'hộp đơn'}` :
            isUnknown ? 'Đối tượng chưa biết — cần xác minh phân lớp' :
                chosenClass && preferred === 'CLS-LABEL' ? `Sai phân lớp (đúng là ${chosenClass})` : (item.defaultNote || item.label);
        const fullMsg = note.trim() ? `${baseMsg}: ${note.trim()}` : baseMsg;
        // Severity comes from the defect definition (server re-derives it authoritatively).
        const sev = resolved.severity;
        const pos16 = toPosition16(shapeState.points as number[] | undefined);

        closeMenu();
        window.dispatchEvent(new CustomEvent('cvat-ext:optimistic-3d-issue'));

        try {
            const saved = await (dispatch(
                create3DIssueAsync(pos16, resolved.code, fullMsg, trackServerID, shapeServerID, sev, params) as any,
            ) as Promise<any>);
            if (typeof saved?.id === 'number' && attachPrecedent && topPrecedent) {
                await citePrecedentOnIssue(saved.id, { precedent_id: topPrecedent.id }).catch(() => {});
            }
            if (jobID !== null) {
                logQcAuditEvent({
                    job_id: jobID, event_type: 'issue_created', issue_id: saved?.id ?? null, track_id: trackServerID, frame, code: resolved.code, severity: sev, status: 'open',
                }, { sendToServer: false });
            }
            message.success(`Đã báo lỗi: ${item.label}`, 1.2);
        } catch (err: any) {
            message.error(`Không thể báo lỗi: ${err?.message ?? err}`);
        }
    }, [
        shapeState, trackServerID, shapeServerID, selectedItem, targetClass, isAnnotator,
        annotatorCuboidMode, taxonomy, unclearAspect, unclearAspectLabel, missingVisibility,
        isTrack, note, attachPrecedent, topPrecedent, closeMenu, dispatch, jobID, frame,
    ]);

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
                                <div key={iid} className='cvat-qc-simple-existing-row'>
                                    <Text ellipsis style={{ fontSize: 11, maxWidth: 180 }} title={title}>
                                        {`#${iid} ${title}`}
                                    </Text>
                                    {isQcReviewer && !iss.resolved && (
                                        <span style={{ display: 'inline-flex', gap: 3 }}>
                                            <Button
                                                size='small'
                                                type='link'
                                                title='Xác nhận đạt'
                                                icon={<CheckOutlined />}
                                                onClick={() => {
                                                    void dispatch(resolveIssueQCAsync(iid) as any);
                                                    closeMenu();
                                                }}
                                            />
                                            {getIssueStatus(iss) === IssueStatus.ADDRESSED && (
                                                <Button
                                                    size='small'
                                                    type='link'
                                                    title='Từ chối & Mở lại'
                                                    icon={<ReloadOutlined />}
                                                    onClick={() => {
                                                        void dispatch(rejectIssueFixAsync(iid) as any);
                                                        closeMenu();
                                                    }}
                                                />
                                            )}
                                            <Button
                                                size='small'
                                                type='link'
                                                title='Sửa lỗi'
                                                icon={<EditOutlined />}
                                                onClick={() => {
                                                    closeMenu();
                                                    window.dispatchEvent(new CustomEvent('cvat-ext:open-edit-defect-modal', { detail: { issueId: iid } }));
                                                }}
                                            />
                                        </span>
                                    )}
                                </div>
                            );
                        })}
                    </div>
                )}

                {isAnnotator ? (
                    <div className='cvat-qc-tab-chips'>
                        <button
                            type='button'
                            className={`cvat-qc-tab-chip ${(shapeMenuVisible ? annotatorCuboidMode : effectivePointMode) === 'unclear' ? 'active' : ''}`}
                            onClick={() => (shapeMenuVisible ? setAnnotatorCuboidMode('unclear') : setPointMode('unclear'))}
                        >
                            Báo chưa rõ
                        </button>
                        <button
                            type='button'
                            className={`cvat-qc-tab-chip ${(shapeMenuVisible ? annotatorCuboidMode : effectivePointMode) === 'unknown' ? 'active' : ''}`}
                            onClick={() => (shapeMenuVisible ? setAnnotatorCuboidMode('unknown') : setPointMode('unknown'))}
                        >
                            Báo chưa biết
                        </button>
                    </div>
                ) : shapeMenuVisible ? (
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
                            className={`cvat-qc-tab-chip ${effectivePointMode === 'missing' ? 'active' : ''}`}
                            onClick={() => setPointMode('missing')}
                        >
                            Thiếu đối tượng
                        </button>
                        <button
                            type='button'
                            className={`cvat-qc-tab-chip ${effectivePointMode === 'unclear' ? 'active' : ''}`}
                            onClick={() => setPointMode('unclear')}
                        >
                            Chưa rõ
                        </button>
                        <button
                            type='button'
                            className={`cvat-qc-tab-chip ${effectivePointMode === 'unknown' ? 'active' : ''}`}
                            onClick={() => setPointMode('unknown')}
                        >
                            Chưa biết
                        </button>
                    </div>
                )}

                {isQcReviewer && ((shapeMenuVisible && selectedItem?.code === 'CLS-LABEL') || (pointMenuVisible && effectivePointMode === 'missing')) && (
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

                {topPrecedent && isQcReviewer && (
                    <div style={{ padding: '4px 7px', borderRadius: 4, background: '#f0fdf4', border: '1px solid #bbf7d0', fontSize: 11 }}>
                        <Checkbox checked={attachPrecedent} onChange={(e) => setAttachPrecedent(e.target.checked)}>
                            <strong>{topPrecedent.code}</strong>: {topPrecedent.decision}
                        </Checkbox>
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
                {isQcReviewer ? (
                    <span
                        className={`cvat-qc-severity-readonly sev-${definitionSeverity}`}
                        title='Cố định theo mã lỗi'
                    >
                        {formatSeverityLabel(definitionSeverity)}
                    </span>
                ) : (
                    <span style={{ fontSize: 11, color: '#6b7280' }}>
                        <WarningOutlined /> Chuyển cấp QC
                    </span>
                )}
                <Button
                    size='small'
                    type='primary'
                    onClick={() => { void (shapeMenuVisible ? submitCuboidIssue() : submitPointIssue()); }}
                >
                    {isAnnotator ? 'Gửi' : 'Báo lỗi'}
                </Button>
            </div>
        </div>,
        document.body,
    );
}

// Keep unused imports guard happy while preserving semantic clarity
export { isEscalationIssue, markNotAnIssueAsync };
