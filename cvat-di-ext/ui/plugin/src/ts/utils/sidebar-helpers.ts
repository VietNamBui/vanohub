// Copyright (C) CVAT.ai Corporation
//
// SPDX-License-Identifier: MIT

import { Issue, ObjectState } from 'cvat-core-wrapper';

import {
    getIssueStatus,
    isIssueReopened,
    IssueStatus,
} from './issue-resolution';
import {
    getIssueCategoryInfo,
    IssueCategoryInfo,
    IssueCategoryType,
    IssueTaxonomy,
    parseIssueComment,
    plainTitleForIssue,
    SIMPLIFIED_ERROR_CATEGORIES,
} from './issue-taxonomy';
import {
    getIssueShapeServerID,
    getIssueTrackServerID,
} from './issue-track';
import type { PriorReworkDiff, ReworkDeltaSummary } from '../sidebar/qc-issue-card';
import {
    findIssueCuboidState,
    isInAdjudicationQueue,
    issueSortRank,
    matchesReviewerQuickFilter,
    ReviewerQuickFilter,
} from '../sidebar/qc-types';

export type PriorPoseMap = Record<string, number[]>;

export interface PosesByStage {
    S0?: PriorPoseMap;
    S1?: PriorPoseMap;
    /** Annotator's most recent submission (S1 keeps the first one across rework rounds). */
    S1_LATEST?: PriorPoseMap;
    S2?: PriorPoseMap;
}

export type QcIssueSortBy = 'priority' | 'frame' | 'track';

export interface QcTrackGroup {
    key: string;
    title: string;
    trackId: number | null;
    issues: Issue[];
}

export interface TaskPrecedentRow {
    issue_id: number;
    job_id: number;
    task_id: number;
    task_name: string;
    frame: number;
    track_id: number | null;
    defect_code: string;
    ruling_label: string;
    ruling_attributes: Record<string, string>;
    ruling_note: string;
    unclear_aspect: string;
    sensor_visibility: string;
    root_cause: string;
    updated_date: string;
}

export interface JobDefectProgressSummary {
    total: number;
    closed: number;
    closedPct: number;
    fixedPct: number;
    open: number;
    fixed: number;
    reopened: number;
    disputedEscalated: number;
    summaryLabel: string;
}

function wrapRadiansPi(rad: number): number {
    const twoPi = 2 * Math.PI;
    return ((((rad + Math.PI) % twoPi) + twoPi) % twoPi) - Math.PI;
}

export function computePriorReworkDiff(
    priorPoints: number[] | null | undefined,
    currentPoints: number[] | null | undefined,
    stage: 'S2' | 'S1' | 'S0' = 'S1',
): PriorReworkDiff | null {
    if (
        !Array.isArray(priorPoints) || priorPoints.length < 9 ||
        !Array.isArray(currentPoints) || currentPoints.length < 9
    ) {
        return null;
    }
    const nums = [...priorPoints.slice(0, 9), ...currentPoints.slice(0, 9)];
    if (nums.some((val) => typeof val !== 'number' || Number.isNaN(val) || !Number.isFinite(val))) {
        return null;
    }
    const dPosM = Math.hypot(
        currentPoints[0] - priorPoints[0],
        currentPoints[1] - priorPoints[1],
        currentPoints[2] - priorPoints[2],
    );
    const dDimM = Math.max(
        Math.abs(currentPoints[6] - priorPoints[6]),
        Math.abs(currentPoints[7] - priorPoints[7]),
        Math.abs(currentPoints[8] - priorPoints[8]),
    );
    const dYawDeg = Math.abs((wrapRadiansPi(currentPoints[5] - priorPoints[5]) * 180) / Math.PI);
    return {
        stage,
        dPosM,
        dDimM,
        dYawDeg,
        isMicroEdit: dPosM < 0.05 && dDimM < 0.05 && dYawDeg < 2.0,
        priorPoints: priorPoints.slice(0, 9),
    };
}

function findStagePose(
    stageMap: PriorPoseMap | undefined,
    candidateKeys: string[],
): number[] | null {
    if (!stageMap) return null;
    for (const key of candidateKeys) {
        const prior = stageMap[key];
        if (Array.isArray(prior) && prior.length >= 9) return prior;
    }
    return null;
}

/**
 * Role-aware QA/QC diff for an issue's bound cuboid.
 *
 * - L1 QC: annotator rework since the first submission (S1 -> now; S0 pre-labels as fallback).
 * - L2 QC / Dept Head (once L1 has approved, i.e. S2 exists):
 *     primary  "vs annotator submit"  latest submission (S1_LATEST, else S1) -> now; the 3D ghost
 *                                     box shows that pose = exactly what L1 received
 *     extra    "L1 edits"             S1_LATEST -> S2: only what L1 itself changed
 *     extra    "Since L1 approval"    S2 -> now, shown only when something moved after approval
 *                                     (e.g. after an L2 -> L1 round trip)
 * Annotators never see QC diffs.
 */
export function resolveIssuePriorReworkDiff(
    issue: Issue,
    states: ObjectState[],
    posesByStage: PosesByStage | null | undefined,
    canReviewWorkspace: boolean,
    isAnnotator: boolean,
    viewerRole?: string | null,
): PriorReworkDiff | null {
    if (!canReviewWorkspace || isAnnotator || !posesByStage) return null;
    const boundState = findIssueCuboidState(states, issue.position);
    const currentPoints = boundState?.points as number[] | undefined;
    if (!Array.isArray(currentPoints) || currentPoints.length < 9) return null;

    const trackServerID = getIssueTrackServerID(issue.position);
    const shapeServerID = getIssueShapeServerID(issue.position);
    const candidateKeys: string[] = [];
    if (trackServerID !== null) {
        candidateKeys.push(`track:${trackServerID}:${issue.frame}`, `track:${trackServerID}`);
    }
    if (shapeServerID !== null) {
        candidateKeys.push(`shape:${shapeServerID}:${issue.frame}`, `shape:${shapeServerID}`);
    }
    if (candidateKeys.length === 0) return null;

    const s0 = findStagePose(posesByStage.S0, candidateKeys);
    const s1 = findStagePose(posesByStage.S1, candidateKeys);
    const s1Latest = findStagePose(posesByStage.S1_LATEST, candidateKeys) || s1;
    const s2 = findStagePose(posesByStage.S2, candidateKeys);

    const isSenior = viewerRole === 'l2_qc' || viewerRole === 'dept_head';
    if (isSenior && s2 && s1Latest) {
        const primary = computePriorReworkDiff(s1Latest, currentPoints, 'S1');
        if (!primary) return null;
        primary.label = 'So với bản Annotator nộp';
        const extra: ReworkDeltaSummary[] = [];
        const l1Edits = computePriorReworkDiff(s1Latest, s2, 'S1');
        if (l1Edits) {
            extra.push({
                label: 'Chỉnh sửa của QC Lv1',
                dPosM: l1Edits.dPosM,
                dDimM: l1Edits.dDimM,
                dYawDeg: l1Edits.dYawDeg,
                isMicroEdit: l1Edits.isMicroEdit,
            });
        }
        const sinceL1 = computePriorReworkDiff(s2, currentPoints, 'S2');
        if (sinceL1 && !sinceL1.isMicroEdit) {
            extra.push({
                label: 'Sau khi QC Lv1 duyệt',
                dPosM: sinceL1.dPosM,
                dDimM: sinceL1.dDimM,
                dYawDeg: sinceL1.dYawDeg,
                isMicroEdit: false,
            });
        }
        primary.extra = extra;
        return primary;
    }

    const baseStage: 'S1' | 'S0' | null = s1 ? 'S1' : (s0 ? 'S0' : null);
    const base = s1 || s0;
    if (!baseStage || !base) return null;
    const primary = computePriorReworkDiff(base, currentPoints, baseStage);
    if (!primary) return null;
    primary.label = baseStage === 'S1' ? 'Đã sửa so với lần nộp 1' : 'So với nhãn tiền xử lý';
    return primary;
}

export function shouldShowGhostBox(
    diff: PriorReworkDiff | null | undefined,
    canReviewWorkspace: boolean,
    isAnnotator: boolean,
): boolean {
    if (!canReviewWorkspace || isAnnotator || !diff) return false;
    return diff.dPosM >= 0.01 || diff.dDimM >= 0.01 || diff.dYawDeg >= 0.5;
}

export function getCategoryFilterOptions(isAnnotator: boolean): Array<{ value: string; label: string }> {
    return [
        { value: 'all', label: 'Tất cả nhóm lỗi' },
        ...SIMPLIFIED_ERROR_CATEGORIES.map((cat) => ({
            value: cat.code,
            label: isAnnotator ? cat.name : `${cat.code} · ${cat.name}`,
        })),
    ];
}

export function filterAndSortQcIssues(
    issues: Issue[],
    options: {
        categoryFilter?: 'all' | IssueCategoryType;
        quickFilter?: ReviewerQuickFilter;
        defectCategoryFilter?: string;
        searchQuery?: string;
        sortBy?: QcIssueSortBy;
        isAnnotator?: boolean;
        taxonomy?: IssueTaxonomy | null;
        issueCategoriesMap?: Record<string, IssueCategoryInfo> | null;
    } = {},
): Issue[] {
    const {
        categoryFilter = 'all',
        quickFilter = 'all',
        defectCategoryFilter = 'all',
        searchQuery = '',
        sortBy = 'priority',
        isAnnotator = false,
        taxonomy = null,
        issueCategoriesMap = null,
    } = options;

    let filtered = categoryFilter === 'all' ?
        issues :
        issues.filter((iss) => getIssueCategoryInfo(iss, issueCategoriesMap).category === categoryFilter);

    if (!isAnnotator && quickFilter !== 'all') {
        filtered = filtered.filter((iss) => matchesReviewerQuickFilter(iss, quickFilter, taxonomy));
    }

    if (defectCategoryFilter && defectCategoryFilter !== 'all') {
        filtered = filtered.filter((iss) => {
            const parsed = parseIssueComment(iss.comments?.[0]?.message || '');
            return parsed.categoryCode === defectCategoryFilter;
        });
    }

    const q = searchQuery.trim().toLowerCase();
    if (q) {
        filtered = filtered.filter((iss) => {
            const parsed = parseIssueComment(iss.comments?.[0]?.message || '');
            const title = plainTitleForIssue(parsed).toLowerCase();
            const trackId = getIssueTrackServerID(iss.position);
            const idText = iss.id !== undefined ? `#${iss.id} ${iss.id}` : '';
            const trackText = trackId !== null ? `track #${trackId} track ${trackId}` : 'point cloud general đám mây điểm chung';
            const frameText = `f${iss.frame} frame ${iss.frame}`;
            const commentText = (iss.comments || []).map((c) => c.message || '').join(' ').toLowerCase();
            const haystack = `${idText} ${trackText} ${frameText} ${title} ${parsed.code || ''} ${commentText}`.toLowerCase();
            return haystack.includes(q);
        });
    }

    return [...filtered].sort((a, b) => {
        if (sortBy === 'frame') {
            if (a.frame !== b.frame) return a.frame - b.frame;
            const rDiff = issueSortRank(a) - issueSortRank(b);
            return rDiff !== 0 ? rDiff : (a.id ?? 0) - (b.id ?? 0);
        }
        if (sortBy === 'track') {
            const ta = getIssueTrackServerID(a.position);
            const tb = getIssueTrackServerID(b.position);
            const na = ta !== null ? ta : Number.MAX_SAFE_INTEGER;
            const nb = tb !== null ? tb : Number.MAX_SAFE_INTEGER;
            if (na !== nb) return na - nb;
            if (a.frame !== b.frame) return a.frame - b.frame;
            return (a.id ?? 0) - (b.id ?? 0);
        }
        const rDiff = issueSortRank(a) - issueSortRank(b);
        if (rDiff !== 0) return rDiff;
        if (a.frame !== b.frame) return a.frame - b.frame;
        return (a.id ?? 0) - (b.id ?? 0);
    });
}

export function groupQcIssuesByTrack(issues: Issue[]): QcTrackGroup[] {
    const groupsMap = new Map<string, QcTrackGroup>();
    const unbound: Issue[] = [];

    for (const iss of issues) {
        const trackId = getIssueTrackServerID(iss.position);
        if (trackId !== null) {
            const key = `track:${trackId}`;
            let existing = groupsMap.get(key);
            if (!existing) {
                existing = { key, title: `Track #${trackId}`, trackId, issues: [] };
                groupsMap.set(key, existing);
            }
            existing.issues.push(iss);
        } else {
            unbound.push(iss);
        }
    }

    const groups = Array.from(groupsMap.values());
    if (unbound.length > 0) {
        groups.push({ key: 'unbound', title: 'Đám mây điểm / Chung', trackId: null, issues: unbound });
    }
    return groups;
}

export function sanitizePrecedentRow(raw: Record<string, any>, isAnnotator: boolean): TaskPrecedentRow {
    const attrsRaw = raw?.ruling_attributes && typeof raw.ruling_attributes === 'object' ? raw.ruling_attributes : {};
    const rulingAttributes: Record<string, string> = {};
    for (const [k, v] of Object.entries(attrsRaw)) {
        if (k && v !== undefined && v !== null) rulingAttributes[String(k)] = String(v);
    }
    return {
        issue_id: Number(raw?.issue_id) || 0,
        job_id: Number(raw?.job_id) || 0,
        task_id: Number(raw?.task_id) || 0,
        task_name: typeof raw?.task_name === 'string' ? raw.task_name : '',
        frame: Number(raw?.frame) || 0,
        track_id: typeof raw?.track_id === 'number' ? raw.track_id : null,
        defect_code: isAnnotator ? '' : (typeof raw?.defect_code === 'string' ? raw.defect_code : ''),
        ruling_label: typeof raw?.ruling_label === 'string' ? raw.ruling_label : '',
        ruling_attributes: rulingAttributes,
        ruling_note: typeof raw?.ruling_note === 'string' ? raw.ruling_note : '',
        unclear_aspect: typeof raw?.unclear_aspect === 'string' ? raw.unclear_aspect : '',
        sensor_visibility: typeof raw?.sensor_visibility === 'string' ? raw.sensor_visibility : '',
        root_cause: isAnnotator ? '' : (typeof raw?.root_cause === 'string' ? raw.root_cause : ''),
        updated_date: typeof raw?.updated_date === 'string' ? raw.updated_date : '',
    };
}

export function computeJobDefectProgress(
    issues: Issue[],
    issueCategoriesMap?: Record<string, IssueCategoryInfo> | null,
    taxonomy?: IssueTaxonomy | null,
): JobDefectProgressSummary {
    let total = 0;
    let closed = 0;
    let open = 0;
    let fixed = 0;
    let reopened = 0;
    let disputedEscalated = 0;

    for (const iss of issues || []) {
        if (!iss) continue;
        if (iss.resolved && getIssueCategoryInfo(iss, issueCategoriesMap).is_dismissed_fp) continue;
        total += 1;
        if (iss.resolved) {
            closed += 1;
            continue;
        }
        if (isInAdjudicationQueue(iss, taxonomy)) {
            disputedEscalated += 1;
        } else if (getIssueStatus(iss) === IssueStatus.ADDRESSED) {
            fixed += 1;
        } else if (isIssueReopened(iss)) {
            reopened += 1;
        } else {
            open += 1;
        }
    }

    const closedPct = total > 0 ? Math.round((closed / total) * 100) : 0;
    const fixedPct = total > 0 ? Math.round((fixed / total) * 100) : 0;
    return {
        total,
        closed,
        closedPct,
        fixedPct,
        open,
        fixed,
        reopened,
        disputedEscalated,
        summaryLabel: `Đã đóng ${closed}/${total} (${closedPct}%)`,
    };
}
