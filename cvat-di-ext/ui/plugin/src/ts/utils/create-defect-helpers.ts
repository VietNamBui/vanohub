// Copyright (C) CVAT.ai Corporation
//
// SPDX-License-Identifier: MIT

import { Issue, ObjectState, ObjectType, ShapeType } from 'cvat-core-wrapper';

import {
    buildMenuCatalog,
    openIssuesForObject,
} from './defect-menu';
import {
    canQcActAtStep,
    IssueTaxonomy,
    mapToPrimaryCategory,
    ParsedIssueMessage,
    parseIssueComment,
    PLAIN_TITLES_BY_CODE,
    resolveServerDefectCode,
    SubDefectChoice,
} from './issue-taxonomy';
import {
    getIssueShapeServerID,
    getIssueTrackServerID,
} from './issue-track';
import {
    getPipelineLabel,
    QcRole,
    toPosition16,
} from '../sidebar/qc-types';

export type CreateDefectModalMode = 'qc_defect' | 'annotator_escalation';
export type DefectTargetType = 'cuboid' | 'point';
export type DefectScopeType = 'track' | 'frame';
export type SensorVisibilityType = 'both' | 'lidar' | 'context_image';
export type UnclearAspectChoice = 'class' | 'attribute' | 'both';
export type AnnotatorEscalationKind = 'unclear' | 'unknown';
export type SeverityLevel = 'minor' | 'major' | 'critical';

export interface FlagTriggerStateInput {
    userRole: QcRole | null;
    pipelineStep: string;
    canEditAnnotations?: boolean;
    canFlagDefects?: boolean;
}

export interface FlagTriggerState {
    kind: 'qc_defect' | 'annotator_escalation' | 'none';
    visible: boolean;
    enabled: boolean;
    label: string;
    className: string;
    tooltip: string;
}

export interface FrameCuboidOption {
    clientID: number;
    serverID: number | null;
    isTrack: boolean;
    labelName: string;
    displayLabel: string;
    points: number[];
    saved: boolean;
}

export interface ModalDefectCategory {
    code: 'E3' | 'E1' | 'E2' | 'E4' | 'E5' | 'E6';
    title: string;
    trackOnly?: boolean;
    defects: SubDefectChoice[];
}

export interface CreateDefectSubmitPayload {
    mode: CreateDefectModalMode;
    editingIssueId?: number | null;
    position16: number[];
    code: string;
    message: string;
    trackServerID: number | null;
    shapeServerID: number | null;
    severity: SeverityLevel;
    params?: Record<string, string>;
    frames?: number[];
    frameOverride?: number | null;
    toastMessage: string;
    precedentId?: number | null;
    precedentCode?: string;
    escalateUnmatchedPrecedent?: boolean;
}

export interface BuildCreateDefectInput {
    mode: CreateDefectModalMode;
    editingIssueId?: number | null;
    existingFrameSpan?: [number, number];
    userRole: QcRole | null;
    frame: number;
    targetType: DefectTargetType;
    selectedCuboid: FrameCuboidOption | null;
    selectedCategoryCode?: string;
    selectedDefect?: SubDefectChoice | null;
    scope?: DefectScopeType;
    expectedClass?: string;
    coords?: [number, number, number];
    visibility?: SensorVisibilityType;
    escalationKind?: AnnotatorEscalationKind;
    unclearAspect?: UnclearAspectChoice;
    note?: string;
    taxonomy: IssueTaxonomy | null;
    openCodeMap?: Map<string, number>;
}

export interface BuildCreateDefectResult {
    ok: boolean;
    error?: string;
    payload?: CreateDefectSubmitPayload;
}

export interface InitialEditModalState {
    targetType: DefectTargetType;
    selectedCuboidId: number | null;
    syntheticCuboidOption: FrameCuboidOption | null;
    selectedCategory: ModalDefectCategory['code'];
    selectedDefectCode: string;
    severity: SeverityLevel;
    scope: DefectScopeType;
    expectedClass: string;
    coords: [number, number, number];
    visibility: SensorVisibilityType;
    note: string;
    existingFrameSpan?: [number, number];
    issueFrame: number;
}

export const FALLBACK_LABELS = ['Vehicle', 'Pedestrian', 'Two-wheels', 'Animal', 'Obstacle'];

const ORDERED_CATEGORY_META: Array<{
    code: ModalDefectCategory['code'];
    title: string;
    trackOnly?: boolean;
}> = [
    { code: 'E3', title: 'E3 Hình học' },
    { code: 'E1', title: 'E1 Tồn tại' },
    { code: 'E2', title: 'E2 Phân lớp' },
    { code: 'E4', title: 'E4 Thuộc tính' },
    { code: 'E5', title: 'E5 Logic' },
    { code: 'E6', title: 'E6 Theo vết', trackOnly: true },
];

export function canOpenCreateDefectModal(
    mode: CreateDefectModalMode,
    userRole: QcRole | null,
): boolean {
    if (mode === 'qc_defect') {
        return userRole === 'l1_qc' || userRole === 'l2_qc' || userRole === 'dept_head';
    }
    if (mode === 'annotator_escalation') {
        return userRole === 'annotator';
    }
    return false;
}

function getRoleStageName(role: QcRole): string {
    if (role === 'l2_qc') return 'QC Lv2';
    if (role === 'dept_head') return 'PM';
    if (role === 'l1_qc') return 'QC Lv1';
    return 'Gán nhãn';
}

export function deriveFlagTriggerState(input: FlagTriggerStateInput): FlagTriggerState {
    const {
        userRole,
        pipelineStep,
        canEditAnnotations = false,
        canFlagDefects,
    } = input;

    const normStep = (pipelineStep as string) === 'team_lead' ? 'l1_qc' : (pipelineStep || 'annotator');
    const stepLabel = getPipelineLabel(normStep);

    if (userRole === 'l1_qc' || userRole === 'l2_qc' || userRole === 'dept_head') {
        const stepAllowed = canQcActAtStep(userRole, normStep);
        const enabled = Boolean(stepAllowed && canFlagDefects !== false);
        const tooltip = enabled ?
            'Tạo lỗi 3D trên hộp/track hoặc báo thiếu đối tượng tại frame hiện tại' :
            (normStep === 'completed' ?
                'Job đã Hoàn tất — đã khóa báo lỗi' :
                `Đang ở bước ${stepLabel} — chỉ báo lỗi ở bước ${getRoleStageName(userRole)}`);

        return {
            kind: 'qc_defect',
            visible: true,
            enabled,
            label: '+ Báo lỗi',
            className: 'cvat-qc-create-defect-btn',
            tooltip,
        };
    }

    if (userRole === 'annotator') {
        const enabled = Boolean(normStep === 'annotator' && canEditAnnotations);
        const tooltip = enabled ?
            'Báo ca chưa rõ hoặc đối tượng lạ lên QC' :
            `Đang ở bước ${stepLabel} — chỉ mở ở bước Gán nhãn`;
        return {
            kind: 'annotator_escalation',
            visible: true,
            enabled,
            label: '+ Báo chưa rõ',
            className: 'cvat-qc-create-escalation-btn',
            tooltip,
        };
    }

    return {
        kind: 'none',
        visible: false,
        enabled: false,
        label: '',
        className: '',
        tooltip: '',
    };
}

export function buildFrameCuboidOptions(states: ObjectState[]): FrameCuboidOption[] {
    if (!Array.isArray(states)) return [];
    const out: FrameCuboidOption[] = [];

    for (const st of states) {
        if (!st || st.outside) continue;
        const isCuboid = st.shapeType === ShapeType.CUBOID || (st.shapeType as string) === 'cuboid';
        if (!isCuboid || typeof st.clientID !== 'number') continue;

        const isTrack = st.objectType === ObjectType.TRACK || (st.objectType as string) === 'track';
        const serverID = typeof st.serverID === 'number' && st.serverID > 0 ? st.serverID : null;
        const saved = serverID !== null;
        const labelName = (typeof st.label?.name === 'string' && st.label.name.trim()) ?
            st.label.name.trim() :
            'Hộp 3D';
        const points = Array.isArray(st.points) ? st.points.map((v) => Number(v)) : [];
        const prefix = isTrack ? 'Track' : 'Hộp';
        const displayLabel = saved ?
            `${prefix} #${serverID} · ${labelName} (client #${st.clientID})` :
            `Chưa lưu ${prefix} · ${labelName} (client #${st.clientID} — cần lưu trước)`;

        out.push({
            clientID: st.clientID,
            serverID,
            isTrack,
            labelName,
            displayLabel,
            points,
            saved,
        });
    }

    return out.sort((a, b) => {
        if (a.saved !== b.saved) return a.saved ? -1 : 1;
        if (a.isTrack !== b.isTrack) return a.isTrack ? -1 : 1;
        return (a.serverID ?? a.clientID) - (b.serverID ?? b.clientID);
    });
}

export function resolveDefaultCuboidClientId(
    options: FrameCuboidOption[],
    activatedStateID: number | null,
): number | null {
    if (activatedStateID !== null) {
        const activeSaved = options.find((opt) => opt.saved && opt.clientID === activatedStateID);
        if (activeSaved) return activeSaved.clientID;
    }
    const firstSaved = options.find((opt) => opt.saved);
    return firstSaved ? firstSaved.clientID : null;
}

export function resolveDefaultPointCoords(
    selectedCuboid: FrameCuboidOption | null,
): [number, number, number] {
    if (selectedCuboid && Array.isArray(selectedCuboid.points) && selectedCuboid.points.length >= 3) {
        const [px, py, pz] = selectedCuboid.points;
        if (Number.isFinite(px) && Number.isFinite(py) && Number.isFinite(pz)) {
            return [Number(px.toFixed(2)), Number(py.toFixed(2)), Number(pz.toFixed(2))];
        }
    }
    return [10, 0, 0];
}

function resolveCategoryBucketCode(
    codeUpper: string,
    rawCategory?: string,
    fallbackPrimary?: string,
): ModalDefectCategory['code'] {
    const catNorm = (rawCategory || '').trim().toUpperCase();
    if (
        codeUpper === 'CLS-ATTR' || codeUpper.startsWith('ATT-') ||
        codeUpper === 'E4' || codeUpper.startsWith('E4-') ||
        catNorm === 'ATT' || catNorm === 'E4'
    ) return 'E4';
    if (codeUpper.startsWith('GEO-') || catNorm === 'GEO' || catNorm === 'E3' || fallbackPrimary === 'E3') return 'E3';
    if (codeUpper.startsWith('EXI-') || catNorm === 'EXI' || catNorm === 'E1' || fallbackPrimary === 'E1') return 'E1';
    if (codeUpper.startsWith('CLS-') || catNorm === 'CLS' || catNorm === 'E2' || fallbackPrimary === 'E2') return 'E2';
    if (codeUpper.startsWith('LOG-') || catNorm === 'LOG' || catNorm === 'E5' || fallbackPrimary === 'E5') return 'E5';
    if (codeUpper.startsWith('TRK-') || catNorm === 'TRK' || catNorm === 'E6' || fallbackPrimary === 'E6') return 'E6';
    const mapped = mapToPrimaryCategory(codeUpper);
    if (mapped === 'E1' || mapped === 'E2' || mapped === 'E3' || mapped === 'E4' || mapped === 'E5' || mapped === 'E6') {
        return mapped;
    }
    return 'E5';
}

export function buildModalDefectCategories(
    taxonomy: IssueTaxonomy | null,
    isTrack: boolean,
): ModalDefectCategory[] {
    const rawServerCodes = Array.isArray(taxonomy?.codes) ? taxonomy!.codes : [];
    const activeAnnotatorSubCodes = rawServerCodes.filter((c) => {
        const cu = (c.code || '').trim().toUpperCase();
        if (!cu || cu === 'EXI-MISS' || cu === 'CLS-UNK' || cu === 'CLS-UNCL' || cu.startsWith('FMT-')) return false;
        if (c.owner === 'pipeline' || c.owner === 'escalation') return false;
        if ((c as any).is_active === false || (c as any).enabled === false) return false;
        return cu.includes('-');
    });

    const filteredTaxonomy: IssueTaxonomy | null = activeAnnotatorSubCodes.length > 0 && taxonomy ? {
        ...taxonomy,
        codes: rawServerCodes.filter((c) => (c as any).is_active !== false && (c as any).enabled !== false),
    } : null;

    const menuCatalog = buildMenuCatalog(filteredTaxonomy);
    const buckets = new Map<ModalDefectCategory['code'], ModalDefectCategory>(
        ORDERED_CATEGORY_META.map((meta) => [
            meta.code,
            { code: meta.code, title: meta.title, trackOnly: meta.trackOnly, defects: [] },
        ]),
    );
    const seen = new Set<string>();

    for (const cat of menuCatalog) {
        for (const def of cat.defects) {
            const codeUpper = (def.code || '').trim().toUpperCase();
            if (!codeUpper || seen.has(codeUpper)) continue;
            if (codeUpper === 'EXI-MISS' || codeUpper === 'CLS-UNK' || codeUpper === 'CLS-UNCL' || codeUpper.startsWith('FMT-')) {
                continue;
            }
            const bucketCode = resolveCategoryBucketCode(codeUpper, undefined, cat.primaryCode);
            const isTrackOnly = Boolean(def.trackOnly || bucketCode === 'E6' || codeUpper.startsWith('TRK-'));
            if (!isTrack && isTrackOnly) continue;

            const bucket = buckets.get(bucketCode);
            if (bucket) {
                bucket.defects.push({ ...def, trackOnly: isTrackOnly });
                seen.add(codeUpper);
            }
        }
    }

    for (const entry of rawServerCodes) {
        const codeUpper = (entry.code || '').trim().toUpperCase();
        if (!codeUpper || seen.has(codeUpper)) continue;
        if ((entry as any).is_active === false || (entry as any).enabled === false) continue;
        if (entry.owner === 'pipeline' || entry.owner === 'escalation') continue;
        if (codeUpper === 'EXI-MISS' || codeUpper === 'CLS-UNK' || codeUpper === 'CLS-UNCL' || codeUpper.startsWith('FMT-')) {
            continue;
        }
        const bucketCode = resolveCategoryBucketCode(codeUpper, entry.category);
        const bucket = buckets.get(bucketCode);
        if (!bucket) continue;
        if (/^E[1-6]$/.test(codeUpper) && bucket.defects.length > 0) continue;

        const isTrackOnly = Boolean(bucketCode === 'E6' || codeUpper.startsWith('TRK-') || entry.targetScope === 'track');
        if (!isTrack && isTrackOnly) continue;

        const readable = (entry.name || entry.code).replace(/_/g, ' ').trim();
        const fallbackLabel = readable ? readable.charAt(0).toUpperCase() + readable.slice(1) : entry.code;
        const label = PLAIN_TITLES_BY_CODE[codeUpper] || fallbackLabel;
        const severity: SubDefectChoice['severity'] = (
            entry.severity === 'critical' || entry.severity === 'minor' ? entry.severity : 'major'
        );
        bucket.defects.push({
            code: entry.code,
            label,
            name: label,
            description: (entry as any).description || label,
            inspectionView: 'Mọi góc nhìn',
            severity,
            trackOnly: isTrackOnly,
        });
        seen.add(codeUpper);
    }

    return ORDERED_CATEGORY_META
        .filter((meta) => isTrack || !meta.trackOnly)
        .map((meta) => buckets.get(meta.code)!)
        .filter((b) => b.defects.length > 0);
}

function normSeverity(sev: string | null | undefined): SeverityLevel {
    return sev === 'minor' || sev === 'critical' ? sev : 'major';
}

/**
 * Severity is owned by the defect definition, never chosen by the reporter.
 * Prefers the live taxonomy entry for the code; falls back to the static catalog severity.
 * The server re-derives it authoritatively on save.
 */
export function definitionSeverity(
    code: string,
    taxonomy: IssueTaxonomy | null | undefined,
    catalogSeverity?: string | null,
): SeverityLevel {
    const upper = code.trim().toUpperCase();
    const entry = (taxonomy?.codes || []).find((c) => c.code.trim().toUpperCase() === upper);
    if (entry) return normSeverity(entry.severity);
    return normSeverity(catalogSeverity);
}

export function extractEditableNoteFromMessage(
    firstCommentMessage: string,
    preParsed?: ParsedIssueMessage,
): string {
    const parsed = preParsed ?? parseIssueComment(firstCommentMessage);
    const raw = (parsed.displayNotes || '').trim();
    if (!raw || raw.toLowerCase() === (parsed.defectTitle || '').trim().toLowerCase()) return '';
    const templates = [
        /^.+?\s*—\s*(?:check\s*&\s*fix|fix)\s+across\s+(?:full track|shape|frame F\d+(?:-\d+)? only)(?::\s*(.*))?$/i,
        /^Missing object(?:\s*\([^)]*\))?\s+at\s+\([^)]+\)m(?:\s*\[seen\/estimated:[^\]]+\])?\s*—\s*track across all visible frames(?::\s*(.*))?$/i,
        /^Unclear\s+.+?\s*—\s*verify\s+.+?(?::\s*(.*))?$/i,
        /^Unknown\s+(?:object model|model\s+at\s+\([^)]+\)m)\s*—\s*verify\s+.+?(?::\s*(.*))?$/i,
        /^.+?\s*—\s*(?:kiểm tra\s*&\s*sửa|sửa)\s+trên\s+(?:toàn track|hộp đơn|frame F\d+(?:-\d+)?)(?::\s*(.*))?$/i,
        /^Thiếu đối tượng(?:\s*\([^)]*\))?\s+tại\s+\([^)]+\)m(?:\s*\[quan sát:[^\]]+\])?\s*—\s*gán track trên mọi frame hiển thị(?::\s*(.*))?$/i,
        /^Chưa rõ\s+.+?\s*—\s*cần xác minh\s+.+?(?::\s*(.*))?$/i,
        /^Đối tượng chưa biết(?:\s+tại\s+\([^)]+\)m)?\s*—\s*cần xác minh\s+.+?(?::\s*(.*))?$/i,
    ];
    for (const pat of templates) {
        const m = raw.match(pat);
        if (m) return (m[1] || '').trim();
    }
    return raw;
}

export function deriveInitialEditModalState(
    editingIssue: Issue,
    cuboidOptions: FrameCuboidOption[],
): InitialEditModalState {
    const rawMsg = editingIssue.comments?.[0]?.message || '';
    const parsed = parseIssueComment(rawMsg);
    const pos = Array.isArray(editingIssue.position) ? editingIssue.position : [];
    const boundTrackID = getIssueTrackServerID(pos);
    const boundShapeID = getIssueShapeServerID(pos);
    const isBoundCuboid = boundTrackID !== null || boundShapeID !== null;

    let selectedCuboidId: number | null = null;
    let syntheticCuboidOption: FrameCuboidOption | null = null;
    if (isBoundCuboid) {
        const match = cuboidOptions.find((opt) => opt.saved && (
            (boundTrackID !== null && opt.isTrack && opt.serverID === boundTrackID) ||
            (boundShapeID !== null && !opt.isTrack && opt.serverID === boundShapeID)
        ));
        if (match) {
            selectedCuboidId = match.clientID;
        } else {
            const boundServerID = (boundTrackID ?? boundShapeID) as number;
            const kindLabel = boundTrackID !== null ? 'Track' : 'Hộp';
            const synthClientID = -100000 - boundServerID;
            syntheticCuboidOption = {
                clientID: synthClientID,
                serverID: boundServerID,
                isTrack: boundTrackID !== null,
                labelName: 'Hộp 3D',
                displayLabel: `${kindLabel} #${boundServerID} (gắn tại Frame #${editingIssue.frame})`,
                points: pos.slice(0, 9).map((v) => Number(v)),
                saved: true,
            };
            selectedCuboidId = synthClientID;
        }
    }

    const effCodeUpper = (parsed.params?.sub_code || parsed.code || 'E3').trim().toUpperCase();
    const targetType: DefectTargetType = (!isBoundCuboid || effCodeUpper === 'EXI-MISS') ? 'point' : 'cuboid';
    const selectedCategory = resolveCategoryBucketCode(effCodeUpper, parsed.categoryCode, parsed.categoryCode);
    const sevNorm = (parsed.severity || '').trim().toLowerCase();
    const severity: SeverityLevel = (sevNorm === 'minor' || sevNorm === 'critical' ? sevNorm : 'major');
    const scope: DefectScopeType = boundShapeID !== null ? 'frame' : 'track';
    const visRaw = (parsed.params?.visibility || '').trim().toLowerCase();
    const visibility: SensorVisibilityType = (visRaw === 'lidar' || visRaw === 'context_image' ? visRaw : 'both');
    const coords: [number, number, number] = pos.length >= 3 && pos.slice(0, 3).every((n) => Number.isFinite(Number(n))) ?
        [Number(Number(pos[0]).toFixed(2)), Number(Number(pos[1]).toFixed(2)), Number(Number(pos[2]).toFixed(2))] :
        [10, 0, 0];

    return {
        targetType,
        selectedCuboidId,
        syntheticCuboidOption,
        selectedCategory,
        selectedDefectCode: effCodeUpper,
        severity,
        scope,
        expectedClass: (parsed.params?.expected_class || '').trim(),
        coords,
        visibility,
        note: extractEditableNoteFromMessage(rawMsg, parsed),
        existingFrameSpan: parsed.frameSpan,
        issueFrame: typeof editingIssue.frame === 'number' ? editingIssue.frame : 0,
    };
}

export function collectOpenCodesForObject(
    issues: Issue[],
    trackServerID: number | null,
    shapeServerID: number | null,
    excludeIssueId: number | null = null,
): Map<string, number> {
    const objIssues = openIssuesForObject(issues, trackServerID, shapeServerID);
    const map = new Map<string, number>();
    for (const item of objIssues) {
        if (typeof item.issue.id !== 'number') continue;
        if (excludeIssueId !== null && item.issue.id === excludeIssueId) continue;
        const parsed = parseIssueComment(item.issue.comments?.[0]?.message || '');
        const subUpper = (parsed.params?.sub_code || '').trim().toUpperCase();
        if (subUpper && !map.has(subUpper)) map.set(subUpper, item.issue.id);
        const codeUpper = (item.code || '').trim().toUpperCase();
        if (codeUpper && !map.has(codeUpper)) map.set(codeUpper, item.issue.id);
    }
    return map;
}

export function buildCreateDefectPayload(input: BuildCreateDefectInput): BuildCreateDefectResult {
    const {
        mode,
        editingIssueId = null,
        userRole,
        frame,
        targetType,
        selectedCuboid,
        selectedCategoryCode = 'E3',
        selectedDefect = null,
        expectedClass = '',
        coords = [10, 0, 0],
        visibility = 'both',
        escalationKind = 'unclear',
        unclearAspect = 'class',
        note = '',
        taxonomy,
        openCodeMap,
    } = input;

    if (!canOpenCreateDefectModal(mode, userRole)) {
        return { ok: false, error: 'Không có quyền thao tác.' };
    }

    const trimmedNote = note.trim();
    const trimmedClass = expectedClass.trim();

    if (mode === 'qc_defect') {
        if (targetType === 'cuboid') {
            if (!selectedCuboid || !selectedCuboid.saved || selectedCuboid.serverID === null) {
                return { ok: false, error: 'Chọn hộp 3D đã lưu trên frame này.' };
            }
            if (!selectedDefect) {
                return { ok: false, error: 'Chọn mã lỗi.' };
            }
            const defectCodeUpper = selectedDefect.code.trim().toUpperCase();
            if (openCodeMap && openCodeMap.has(defectCodeUpper)) {
                const dupId = openCodeMap.get(defectCodeUpper);
                if (editingIssueId === null || dupId !== editingIssueId) {
                    return { ok: false, error: `Lỗi ${selectedDefect.code} đã mở trên hộp này (#${dupId}).` };
                }
            }

            const pos16 = toPosition16(selectedCuboid.points);
            const trackServerID = selectedCuboid.isTrack ? selectedCuboid.serverID : null;
            const shapeServerID = !selectedCuboid.isTrack ? selectedCuboid.serverID : null;
            const primaryCat = resolveCategoryBucketCode(defectCodeUpper, undefined, selectedCategoryCode);
            const resolved = resolveServerDefectCode(selectedDefect.code, primaryCat, taxonomy);
            const appliedSeverity = definitionSeverity(selectedDefect.code, taxonomy, selectedDefect.severity || resolved.severity);

            const params: Record<string, string> = { sub_code: selectedDefect.code };
            if (trimmedClass && defectCodeUpper.startsWith('CLS-')) {
                params.expected_class = trimmedClass;
            }
            const scopePhrase = selectedCuboid.isTrack ? 'toàn track' : 'hộp đơn';
            let baseMsg: string;
            if (defectCodeUpper === 'CLS-LABEL' && trimmedClass) {
                baseMsg = `Sai phân lớp (đúng là ${trimmedClass}) — sửa trên ${scopePhrase}`;
            } else if (trimmedClass && defectCodeUpper.startsWith('CLS-')) {
                baseMsg = `${selectedDefect.label} (đúng là ${trimmedClass}) — kiểm tra & sửa trên ${scopePhrase}`;
            } else {
                baseMsg = `${selectedDefect.label} (${selectedDefect.code}) — kiểm tra & sửa trên ${scopePhrase}`;
            }

            return {
                ok: true,
                payload: {
                    mode: 'qc_defect',
                    editingIssueId,
                    position16: pos16,
                    code: resolved.code,
                    message: trimmedNote ? `${baseMsg}: ${trimmedNote}` : baseMsg,
                    trackServerID,
                    shapeServerID,
                    severity: appliedSeverity,
                    params,
                    frames: editingIssueId !== null ? [] : undefined,
                    frameOverride: frame,
                    toastMessage: editingIssueId !== null ?
                        `Đã cập nhật lỗi #${editingIssueId} (${selectedDefect.code})` :
                        `Đã báo lỗi: ${selectedDefect.label} (${selectedDefect.code})`,
                },
            };
        }

        const [px, py, pz] = coords;
        if (!Number.isFinite(px) || !Number.isFinite(py) || !Number.isFinite(pz)) {
            return { ok: false, error: 'Nhập tọa độ X, Y, Z hợp lệ.' };
        }
        const pos16 = toPosition16([px, py, pz]);
        const resolved = resolveServerDefectCode('EXI-MISS', 'E1', taxonomy);
        const appliedSeverity = definitionSeverity('EXI-MISS', taxonomy, resolved.severity);
        const visLabel = visibility === 'both' ?
            'Ảnh + LiDAR' :
            (visibility === 'context_image' ? 'Ảnh ngữ cảnh' : 'LiDAR');
        const clsPart = trimmedClass ? ` (${trimmedClass})` : '';
        const baseMsg = `Thiếu đối tượng${clsPart} tại (${px.toFixed(1)}, ${py.toFixed(1)}, ${pz.toFixed(1)})m [quan sát: ${visLabel}] — gán track trên mọi frame hiển thị`;
        const params: Record<string, string> = { sub_code: 'EXI-MISS', visibility };
        if (trimmedClass) params.expected_class = trimmedClass;

        return {
            ok: true,
            payload: {
                mode: 'qc_defect',
                editingIssueId,
                position16: pos16,
                code: resolved.code,
                message: trimmedNote ? `${baseMsg}: ${trimmedNote}` : baseMsg,
                trackServerID: null,
                shapeServerID: null,
                severity: appliedSeverity,
                params,
                frames: editingIssueId !== null ? [] : undefined,
                frameOverride: frame,
                toastMessage: editingIssueId !== null ?
                    `Đã cập nhật lỗi thiếu đối tượng #${editingIssueId}` :
                    'Đã báo thiếu đối tượng (cần gán toàn bộ frame hiển thị)',
            },
        };
    }

    let pos16: number[];
    let trackServerID: number | null = null;
    let shapeServerID: number | null = null;
    let isTrackTarget = true;

    if (targetType === 'cuboid') {
        if (!selectedCuboid || !selectedCuboid.saved || selectedCuboid.serverID === null) {
            return { ok: false, error: 'Chọn hộp 3D đã lưu hoặc chuyển sang điểm 3D.' };
        }
        pos16 = toPosition16(selectedCuboid.points);
        isTrackTarget = selectedCuboid.isTrack;
        trackServerID = selectedCuboid.isTrack ? selectedCuboid.serverID : null;
        shapeServerID = !selectedCuboid.isTrack ? selectedCuboid.serverID : null;
    } else {
        const [px, py, pz] = coords;
        if (!Number.isFinite(px) || !Number.isFinite(py) || !Number.isFinite(pz)) {
            return { ok: false, error: 'Nhập tọa độ X, Y, Z hợp lệ.' };
        }
        pos16 = toPosition16([px, py, pz]);
    }

    const preferredCode = escalationKind === 'unknown' ? 'CLS-UNK' : 'CLS-UNCL';
    const resolved = resolveServerDefectCode(preferredCode, 'E2', taxonomy);
    const aspectLabel = unclearAspect === 'both' ?
        'phân lớp + thuộc tính' :
        (unclearAspect === 'class' ? 'phân lớp' : 'thuộc tính');
    const params: Record<string, string> = { sub_code: preferredCode, visibility };
    let baseMsg: string;
    if (escalationKind === 'unclear') {
        params.unclear_aspect = unclearAspect;
        baseMsg = targetType === 'cuboid' ?
            `Chưa rõ ${aspectLabel} — cần xác minh ${aspectLabel} trên ${isTrackTarget ? 'toàn track' : 'hộp đơn'}` :
            `Chưa rõ ${aspectLabel} tại (${pos16[0].toFixed(1)}, ${pos16[1].toFixed(1)}, ${pos16[2].toFixed(1)})m — cần xác minh ${aspectLabel} trên các frame hiển thị`;
    } else {
        baseMsg = targetType === 'cuboid' ?
            `Đối tượng chưa biết — cần xác minh phân lớp trên ${isTrackTarget ? 'toàn track' : 'hộp đơn'}` :
            `Đối tượng chưa biết tại (${pos16[0].toFixed(1)}, ${pos16[1].toFixed(1)}, ${pos16[2].toFixed(1)})m — cần xác minh phân lớp trên các frame hiển thị`;
    }

    return {
        ok: true,
        payload: {
            mode: 'annotator_escalation',
            position16: pos16,
            code: resolved.code,
            message: trimmedNote ? `${baseMsg}: ${trimmedNote}` : baseMsg,
            trackServerID,
            shapeServerID,
            severity: resolved.severity,
            params,
            frameOverride: frame,
            toastMessage: escalationKind === 'unclear' ? `Đã gửi báo chưa rõ (${aspectLabel})` : 'Đã gửi báo đối tượng chưa biết',
        },
    };
}
