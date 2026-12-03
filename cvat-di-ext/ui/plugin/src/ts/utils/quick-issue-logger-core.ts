// Copyright (C) CVAT.ai Corporation
//
// SPDX-License-Identifier: MIT

import {
    Issue, Job, ObjectState, ObjectType,
} from 'cvat-core-wrapper';

import { formatParamsTag } from './issue-params';
import {
    encode2dPosition,
    encode3dPositionSimple,
    getIssueShapeServerID,
    getIssueTrackServerID,
} from './issue-track';
import { getIssueDisputeInfo, getIssueStatus, IssueStatus } from './issue-resolution';
import {
    IssueTaxonomy,
    VANOHUB_CODE_ALIASES,
    isEscalationIssue,
    parseIssueComment,
} from './issue-taxonomy';

export type QuickIssueMode = 'defect' | 'clarification';
export type QuickSeverityLevel = 'critical' | 'major' | 'minor';
export type QuickIssueVerdict = 'fail' | 'edge';

export interface QuickIssueOption {
    code: string;
    label: string;
    category: 'E1' | 'E2' | 'E3' | 'E4' | 'E5' | 'E6';
    floor: QuickSeverityLevel;
    mode: QuickIssueMode;
    trackOnly?: boolean;
}

export const QUICK_PRIMARY_CATEGORIES: Readonly<Record<'E1' | 'E2' | 'E3' | 'E4' | 'E5' | 'E6', string>> = Object.freeze({
    E1: 'Thiếu đối tượng (Missing Object)',
    E2: 'Sai nhãn & đối tượng mơ hồ (Wrong Class / Ambiguous)',
    E3: 'Sai hình học & hướng hộp 3D (3D Geometry & Heading)',
    E4: 'Gán thừa đối tượng (False Positive / Extra Box)',
    E5: 'Sai thuộc tính & che khuất (Attribute & Occlusion)',
    E6: 'Lỗi nối track qua các frame (Tracking Error)',
});

export const QUICK_SEVERITY_LEVELS: readonly QuickSeverityLevel[] = Object.freeze([
    'critical',
    'major',
    'minor',
]);

export const QUICK_SEVERITY_RANK: Readonly<Record<QuickSeverityLevel, number>> = Object.freeze({
    minor: 1,
    major: 2,
    critical: 3,
});

// Aligned strictly with VanoHub E1..E6 taxonomy & minimum severity floors (items 87, 90–95)
export const QUICK_DEFECT_OPTIONS: readonly QuickIssueOption[] = Object.freeze([
    Object.freeze({ code: 'EXI-MISS', label: 'Thiếu đối tượng (Missing object)', category: 'E1', floor: 'major', mode: 'defect' }),
    Object.freeze({ code: 'CLS-WRG', label: 'Sai nhãn đối tượng (Wrong class)', category: 'E2', floor: 'major', mode: 'defect' }),
    Object.freeze({ code: 'GEO-HDG', label: 'Sai hướng đầu (Heading error)', category: 'E3', floor: 'major', mode: 'defect' }),
    Object.freeze({ code: 'POS-SHIFT', label: 'Lệch vị trí hộp (Position shift)', category: 'E3', floor: 'major', mode: 'defect' }),
    Object.freeze({ code: 'DIM-SIZE', label: 'Sai kích thước hộp (Dimension error)', category: 'E3', floor: 'major', mode: 'defect' }),
    Object.freeze({ code: 'ROT-YAW', label: 'Sai góc xoay (Yaw / rotation error)', category: 'E3', floor: 'major', mode: 'defect' }),
    Object.freeze({ code: 'BND-DRIFT', label: 'Lệch biên / khung không khít (Boundary drift)', category: 'E3', floor: 'major', mode: 'defect' }),
    Object.freeze({ code: 'EXI-FP', label: 'Gán thừa đối tượng / hộp dư (False positive)', category: 'E4', floor: 'minor', mode: 'defect' }),
    Object.freeze({ code: 'ATR-WRG', label: 'Sai thuộc tính (Wrong attribute)', category: 'E5', floor: 'major', mode: 'defect' }),
    Object.freeze({ code: 'OCC-WRG', label: 'Sai cờ che khuất (Wrong occlusion)', category: 'E5', floor: 'minor', mode: 'defect' }),
    Object.freeze({ code: 'TRK-IDSW', label: 'Tráo ID track qua các frame (Track ID switch)', category: 'E6', floor: 'major', mode: 'defect', trackOnly: true }),
    Object.freeze({ code: 'TRK-BRK', label: 'Đứt track thành nhiều đoạn rời (Broken track)', category: 'E6', floor: 'major', mode: 'defect', trackOnly: true }),
]);

export const QUICK_CLARIFICATION_OPTIONS: readonly QuickIssueOption[] = Object.freeze([
    Object.freeze({ code: 'CLS-UNK', label: 'Đối tượng mơ hồ / chưa biết (Unknown / ambiguous object)', category: 'E2', floor: 'major', mode: 'clarification' }),
    Object.freeze({ code: 'CLS-UNCL', label: 'Chưa rõ lớp / thuộc tính (Unclear class or attribute)', category: 'E2', floor: 'major', mode: 'clarification' }),
]);

export const ALL_QUICK_ISSUE_OPTIONS: readonly QuickIssueOption[] = Object.freeze([
    ...QUICK_DEFECT_OPTIONS,
    ...QUICK_CLARIFICATION_OPTIONS,
]);

export function getQuickOption(code: string): QuickIssueOption | null {
    const norm = (code || '').trim().toUpperCase();
    const canonical = VANOHUB_CODE_ALIASES[norm] || norm;
    return ALL_QUICK_ISSUE_OPTIONS.find((opt) => opt.code === norm || opt.code === canonical) || null;
}

export function getQuickSeverityFloor(code: string): QuickSeverityLevel {
    return getQuickOption(code)?.floor || 'major';
}

export function clampQuickSeverity(
    severity: string | null | undefined,
    floor: QuickSeverityLevel = 'major',
): QuickSeverityLevel {
    const validFloor: QuickSeverityLevel = floor in QUICK_SEVERITY_RANK ? floor : 'major';
    const norm = typeof severity === 'string' ? severity.trim().toLowerCase() : '';
    if (norm === 'minor' || norm === 'major' || norm === 'critical') {
        return QUICK_SEVERITY_RANK[norm] >= QUICK_SEVERITY_RANK[validFloor] ? norm : validFloor;
    }
    return validFloor;
}

export interface BoundObjectInfo {
    isBound: boolean;
    isTrack: boolean;
    trackId: number | null;
    shapeId: number | null;
    shapeType: string | null;
    points: number[] | null;
    rotation: number;
    labelText: string;
    unsavedClientId: number | null;
}

function isValidServerId(value: unknown): value is number {
    return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0 && value < Number.MAX_SAFE_INTEGER;
}

export function resolveBoundObjectForQuickLogger(
    activatedStateID: number | null,
    states: readonly ObjectState[] | undefined,
    dimension?: string | null,
): BoundObjectInfo {
    const empty: BoundObjectInfo = {
        isBound: false,
        isTrack: false,
        trackId: null,
        shapeId: null,
        shapeType: null,
        points: null,
        rotation: 0,
        labelText: 'Toàn khung (Frame-level)',
        unsavedClientId: null,
    };
    if (activatedStateID === null || !Array.isArray(states)) {
        return empty;
    }
    const activeState = states.find((st) => st?.clientID === activatedStateID);
    if (!activeState) {
        return empty;
    }

    const is3d = typeof dimension === 'string' && dimension.trim().toLowerCase() === '3d';
    const {
        objectType, serverID, clientID, shapeType, points, rotation,
    } = activeState;
    const isTrack = objectType === ObjectType.TRACK || String(objectType) === 'track';
    const isShape = objectType === ObjectType.SHAPE || String(objectType) === 'shape';
    if (!isTrack && !isShape) {
        return empty;
    }

    const safePoints = Array.isArray(points) ?
        points.filter((v): v is number => typeof v === 'number' && Number.isFinite(v)) :
        null;
    const safeRotation = typeof rotation === 'number' && Number.isFinite(rotation) ? rotation : 0;

    if (!is3d) {
        const prefix = isTrack ? 'Track' : 'Shape';
        const labelText = isValidServerId(serverID) ? `${prefix} #${serverID}` : `${prefix} (chưa lưu)`;
        return {
            isBound: Boolean(safePoints && safePoints.length >= 2),
            isTrack,
            trackId: null,
            shapeId: null,
            shapeType: shapeType ? String(shapeType) : null,
            points: safePoints,
            rotation: safeRotation,
            labelText,
            unsavedClientId: null,
        };
    }

    if (isTrack) {
        if (isValidServerId(serverID)) {
            return {
                ...empty,
                isBound: true,
                isTrack: true,
                trackId: serverID,
                points: safePoints,
                labelText: `Track #${serverID}`,
            };
        }
        return {
            ...empty,
            isTrack: true,
            points: safePoints,
            unsavedClientId: clientID ?? activatedStateID,
        };
    }

    if (isValidServerId(serverID)) {
        return {
            ...empty,
            isBound: true,
            isTrack: false,
            shapeId: serverID,
            points: safePoints,
            labelText: `Shape #${serverID}`,
        };
    }
    return {
        ...empty,
        isTrack: false,
        points: safePoints,
        unsavedClientId: clientID ?? activatedStateID,
    };
}

export interface BuildQuickIssuePayloadInput {
    dimension?: string | null;
    frameNumber: number;
    frameWidth?: number | null;
    frameHeight?: number | null;
    boundObject: BoundObjectInfo;
    mode: QuickIssueMode;
    code: string;
    severity?: string | null;
    verdict?: QuickIssueVerdict | null;
    description: string;
    frameStart?: number | null;
    frameEnd?: number | null;
    unclearAspect?: 'class' | 'attribute' | 'both' | null;
}

export interface QuickIssueSubmissionPayload {
    frame: number;
    position: number[];
    message: string;
    code: string;
    severity: QuickSeverityLevel;
    verdict: QuickIssueVerdict;
}

export function buildQuickIssuePayload(
    input: BuildQuickIssuePayloadInput,
): QuickIssueSubmissionPayload {
    const trimmed = (input.description || '').trim();
    if (!trimmed) {
        throw new Error('Vui lòng nhập mô tả lỗi / yêu cầu làm rõ.');
    }

    const opt = getQuickOption(input.code);
    const effectiveMode: QuickIssueMode = input.mode === 'clarification' ? 'clarification' : 'defect';
    let effectiveCode: string;
    if (effectiveMode === 'clarification') {
        effectiveCode = opt && opt.mode === 'clarification' ? opt.code : 'CLS-UNK';
    } else {
        if (!opt || opt.mode !== 'defect') {
            throw new Error(`Mã lỗi không hợp lệ: ${String(input.code)}`);
        }
        effectiveCode = opt.code;
    }

    const floor = getQuickSeverityFloor(effectiveCode);
    const effectiveSeverity = clampQuickSeverity(input.severity, floor);
    const isMissingObject = effectiveCode === 'EXI-MISS';
    const effectiveVerdict: QuickIssueVerdict =
        effectiveMode === 'defect' && !isMissingObject && input.verdict === 'edge' ?
            'edge' :
            'fail';
    const is3d = typeof input.dimension === 'string' && input.dimension.trim().toLowerCase() === '3d';

    const position = is3d ?
        encode3dPositionSimple({
            dimension: input.dimension,
            trackId: isMissingObject ? null : input.boundObject.trackId,
            shapeId: isMissingObject ? null : input.boundObject.shapeId,
            pose: isMissingObject ? null : input.boundObject.points,
        }) :
        encode2dPosition({
            shapeType: isMissingObject ? null : input.boundObject.shapeType,
            points: isMissingObject ? null : input.boundObject.points,
            rotation: isMissingObject ? 0 : input.boundObject.rotation,
            frameWidth: input.frameWidth ?? null,
            frameHeight: input.frameHeight ?? null,
        });

    const params: Record<string, string> = {};
    if (effectiveCode === 'CLS-UNCL') {
        const aspect = input.unclearAspect && ['class', 'attribute', 'both'].includes(input.unclearAspect) ?
            input.unclearAspect :
            'both';
        params.sub_code = 'CLS-UNCL';
        params.unclear_aspect = aspect;
    }
    if (effectiveVerdict === 'edge') {
        params.verdict = 'edge';
    }
    const paramsSuffix = formatParamsTag(params);

    let frameSuffix = '';
    if (
        typeof input.frameStart === 'number' &&
        typeof input.frameEnd === 'number' &&
        Number.isInteger(input.frameStart) &&
        Number.isInteger(input.frameEnd) &&
        input.frameStart >= 0 &&
        input.frameStart <= input.frameEnd
    ) {
        frameSuffix = ` [FRAMES:${input.frameStart}-${input.frameEnd}]`;
    }

    const message = `[${effectiveCode}][${effectiveSeverity}] ${trimmed}${paramsSuffix}${frameSuffix}`;
    return {
        frame: input.frameNumber,
        position,
        message,
        code: effectiveCode,
        severity: effectiveSeverity,
        verdict: effectiveVerdict,
    };
}

export function formatQuickSubmissionError(error: unknown): string {
    const respData = (error as { response?: { data?: any } } | null)?.response?.data;
    const rawDetail = typeof respData === 'string' ?
        respData :
        (respData?.detail ||
            (Array.isArray(respData?.non_field_errors) ? respData.non_field_errors[0] : null) ||
            (error instanceof Error ? error.message : String(error || 'Unknown error')));
    const statusCode = (error as { code?: unknown; response?: { status?: unknown } } | null)?.code ??
        (error as { response?: { status?: unknown } } | null)?.response?.status;
    if (statusCode === 403 || /\b403\b|forbidden|permission/i.test(String(rawDetail))) {
        return `Không đủ quyền ghi lỗi trên CVAT (403): hãy kiểm tra tài khoản CVAT đã được giao (assignee) vào job này và job đang ở bước cho phép ghi issue chưa. Chi tiết: ${rawDetail}`;
    }
    return `Không thể ghi lỗi: ${rawDetail}`;
}

export function groupIssuesByFrame<T extends { frame: number }>(
    issues: readonly T[],
): Map<number, T[]> {
    const grouped = new Map<number, T[]>();
    for (const issue of issues) {
        const list = grouped.get(issue.frame);
        if (list) list.push(issue);
        else grouped.set(issue.frame, [issue]);
    }
    return grouped;
}

export interface QuickIssuesSummary {
    total: number;
    openCount: number;
    frameOpenCount: number;
    escalationCount: number;
    disputedCount: number;
    bound3dCount: number;
}

export function summarizeQuickIssues(
    issues: readonly (Pick<Issue, 'frame' | 'resolved' | 'comments'> & { position?: number[] })[],
    currentFrame?: number | null,
    taxonomy?: IssueTaxonomy | null,
): QuickIssuesSummary {
    let openCount = 0;
    let frameOpenCount = 0;
    let escalationCount = 0;
    let disputedCount = 0;
    let bound3dCount = 0;

    for (const issue of issues) {
        const status = getIssueStatus(issue as Issue);
        const isOpen = (
            status === IssueStatus.OPEN ||
            status === IssueStatus.ADDRESSED ||
            status === IssueStatus.UNCLEAR
        );
        if (isOpen) {
            openCount += 1;
            if (typeof currentFrame === 'number' && issue.frame === currentFrame) {
                frameOpenCount += 1;
            }
            const firstMsg = issue.comments?.[0]?.message || '';
            const parsed = parseIssueComment(firstMsg);
            if (isEscalationIssue(parsed, taxonomy)) {
                escalationCount += 1;
            }
            if (getIssueDisputeInfo(issue as Issue).isDisputed) {
                disputedCount += 1;
            }
        }
        if (
            getIssueTrackServerID(issue.position) !== null ||
            getIssueShapeServerID(issue.position) !== null
        ) {
            bound3dCount += 1;
        }
    }

    return {
        total: issues.length,
        openCount,
        frameOpenCount,
        escalationCount,
        disputedCount,
        bound3dCount,
    };
}

/** Injectable gateway contract for QuickIssueLoggerHost (React Context DI pattern). */
export interface QuickIssueLoggerGateway {
    openIssue: (
        job: Job,
        payload: { frame: number; position: number[]; message: string },
    ) => Promise<Issue>;
    onIssueCreated?: (frame: number, savedIssue: Issue) => void;
    jumpToFrame?: (frame: number) => void;
}

export function shouldShowQuickIssueSliderTrigger(dimension?: string | null): boolean {
    return String(dimension || '').trim().toLowerCase() !== 'audio';
}

/**
 * Invariant: PM, QC1, and QC2 must never edit annotations on behalf of Annotator.
 * Whenever a CVAT job is outside the `annotation` stage (`validation` or `acceptance`),
 * annotations are locked strictly read-only across both 2D and 3D workspaces.
 */
export function shouldLockAnnotationsForStage(stage: string | null | undefined): boolean {
    const norm = String(stage || '').trim().toLowerCase();
    return Boolean(norm && norm !== 'annotation');
}

export function shouldBlockReadonlyEditKey(event: {
    key?: string;
    ctrlKey?: boolean;
    metaKey?: boolean;
    target?: { tagName?: string; isContentEditable?: boolean; closest?: (sel: string) => unknown } | null;
}): boolean {
    const target = event?.target;
    const tag = String(target?.tagName || '').toUpperCase();
    if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || target?.isContentEditable) {
        return false;
    }
    if (typeof target?.closest === 'function' && target.closest('.ant-modal, .ant-select-dropdown')) {
        return false;
    }
    const key = String(event?.key || '');
    const lower = key.toLowerCase();
    if ((event?.ctrlKey || event?.metaKey) && (lower === 's' || lower === 'z' || lower === 'y' || lower === 'v')) {
        return true;
    }
    return key === 'Delete' || key === 'Backspace';
}

// Pub-sub modal bus so plain menu factory (no React hooks) can open QuickIssueLoggerHost.
type OpenListener = () => void;
const listeners = new Set<OpenListener>();

export function subscribeOpenQuickLogger(listener: OpenListener): () => void {
    listeners.add(listener);
    return () => {
        listeners.delete(listener);
    };
}

export function triggerOpenQuickLogger(): void {
    listeners.forEach((listener) => {
        try {
            listener();
        } catch {
            // Isolate listener errors
        }
    });
}
