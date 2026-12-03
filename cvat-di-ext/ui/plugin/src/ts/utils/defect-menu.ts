// Copyright (C) CVAT.ai Corporation
//
// SPDX-License-Identifier: MIT

// Pure logic behind the 3D right-click defect menu (no React), so it can be unit-tested.

import { Issue } from 'cvat-core-wrapper';
import {
    DOMAIN_DEFECT_CATEGORIES, DomainDefectCategory, IssueTaxonomy,
    PLAIN_TITLES_BY_CODE, SubDefectChoice, parseIssueComment,
} from './issue-taxonomy';
import { getIssueShapeServerID, getIssueTrackServerID } from './issue-track';
import { IssueStatus, getIssueStatus } from './issue-resolution';

export interface MenuCategory extends Omit<DomainDefectCategory, 'defects'> {
    defects: SubDefectChoice[];
}

const PREFIX_TO_CATEGORY: Record<string, string> = {
    GEO: 'GEOMETRY',
    POS: 'GEOMETRY',
    DIM: 'GEOMETRY',
    ROT: 'GEOMETRY',
    BND: 'GEOMETRY',
    TRK: 'TRACKING',
    EXI: 'FALSE_POSITIVE',
    CLS: 'CLASS',
    ATR: 'ATTRIBUTE',
    OCC: 'ATTRIBUTE',
    LOG: 'ATTRIBUTE',
};

const SEVERITIES = new Set(['critical', 'major', 'minor']);

/**
 * Reconciles the built-in defect catalog with an optional custom taxonomy.
 * Without a custom taxonomy, returns the built-in E1-E6 catalog unchanged.
 */
export function buildMenuCatalog(
    taxonomy: IssueTaxonomy | null,
    catalog: DomainDefectCategory[] = DOMAIN_DEFECT_CATEGORIES,
): MenuCategory[] {
    if (!taxonomy || !taxonomy.codes.length) {
        return catalog.map((c) => ({ ...c, defects: [...c.defects] }));
    }
    const server = new Map(taxonomy.codes.map((c) => [c.code, c]));
    const seen = new Set<string>();
    const out: MenuCategory[] = catalog.map((cat) => {
        const defects = cat.defects
            .filter((d) => server.has(d.code))
            .map((d) => {
                seen.add(d.code);
                const sev = server.get(d.code)?.severity;
                return SEVERITIES.has(sev ?? '') ? { ...d, severity: sev as SubDefectChoice['severity'] } : d;
            });
        return { ...cat, defects };
    });

    for (const entry of taxonomy.codes) {
        if (seen.has(entry.code)) continue;
        const catId = PREFIX_TO_CATEGORY[entry.code.split('-')[0]];
        const cat = out.find((c) => c.id === catId);
        if (!cat) continue;
        const codeUpper = entry.code.trim().toUpperCase();
        const readable = (entry.name || entry.code).replace(/_/g, ' ');
        const localizedLabel = PLAIN_TITLES_BY_CODE[codeUpper] || (readable.charAt(0).toUpperCase() + readable.slice(1));
        cat.defects.push({
            code: entry.code,
            label: localizedLabel,
            name: localizedLabel,
            description: localizedLabel,
            inspectionView: 'Mọi góc nhìn',
            severity: (SEVERITIES.has(entry.severity) ? entry.severity : 'major') as SubDefectChoice['severity'],
            trackOnly: entry.code.startsWith('TRK-'),
        });
    }
    return out.filter((c) => c.defects.length > 0);
}

export interface ObjectIssue {
    issue: Issue;
    status: IssueStatus;
    code: string;
}

const UNRESOLVED = new Set([IssueStatus.OPEN, IssueStatus.UNCLEAR, IssueStatus.ADDRESSED]);

/** Unresolved issues bound to this saved track or shape (via the position slots). */
export function openIssuesForObject(
    issues: Issue[],
    trackServerID: number | null,
    shapeServerID: number | null,
): ObjectIssue[] {
    if (trackServerID === null && shapeServerID === null) return [];
    const out: ObjectIssue[] = [];
    for (const issue of issues || []) {
        const tid = getIssueTrackServerID(issue.position);
        const sid = getIssueShapeServerID(issue.position);
        const bound = (trackServerID !== null && tid === trackServerID) ||
            (shapeServerID !== null && sid === shapeServerID);
        if (!bound) continue;
        const status = getIssueStatus(issue);
        if (!UNRESOLVED.has(status)) continue;
        out.push({ issue, status, code: parseIssueComment(issue.comments?.[0]?.message || '').code });
    }
    return out;
}

/** Codes already open on the object: offering them again would file a duplicate. */
export function openCodes(objectIssues: ObjectIssue[]): Map<string, number> {
    const m = new Map<string, number>();
    for (const { issue, code } of objectIssues) {
        if (!m.has(code) && typeof issue.id === 'number') m.set(code, issue.id);
    }
    return m;
}

/** Unresolved missed-object issues on this frame within `radius` metres (duplicate warning). */
export function nearbyMissingIssues(
    issues: Issue[],
    frame: number,
    position: number[],
    radius = 2.0,
): Issue[] {
    if (!position || position.length < 3) return [];
    return (issues || []).filter((issue) => {
        if (issue.frame !== frame) return false;
        if (!UNRESOLVED.has(getIssueStatus(issue))) return false;
        const { code, ref } = parseIssueComment(issue.comments?.[0]?.message || '');
        const isUnboundPin = (code === 'E1' || code === 'CLS-UNK') &&
            getIssueTrackServerID(issue.position) === null &&
            getIssueShapeServerID(issue.position) === null;
        const isMissing = code === 'EXI-MISS' ||
            isUnboundPin ||
            (!!ref && (ref.endsWith(':exi_miss') || ref.endsWith(':cls_unk')));
        if (!isMissing) return false;
        const p = issue.position;
        if (!p || p.length < 3) return false;
        return Math.hypot(p[0] - position[0], p[1] - position[1]) <= radius;
    });
}

export interface DefectContextMenuAccessInput {
    is3D: boolean;
    workspace?: string | null;
    readonlyReview?: boolean;
}

export interface DefectContextMenuAccessResult {
    shapeMenuAllowed: boolean;
    pointMenuAllowed: boolean;
}

/**
 * Pure UI-only access guard for 3D right-click issue logging:
 * - In `Review` workspace (or standalone DI `readonlyReview` mode): right-click on any cuboid
 *   or point-cloud opens the defect logger menu.
 * - In `Standard 3D` workspace: right-click on empty point-cloud opens point-cloud issue logging,
 *   while cuboid right-click stays untouched so native CVAT cuboid editing actions remain usable.
 * Stock CVAT OPA enforces `POST /api/issues` authorization; VanoHub enforces role/four-eyes on import.
 */
export function deriveDefectContextMenuAccess(
    input: DefectContextMenuAccessInput,
): DefectContextMenuAccessResult {
    const { is3D, workspace, readonlyReview } = input;
    const isReviewWs = workspace === 'Review' || Boolean(readonlyReview);
    const isStandard3DWs = workspace === 'Standard 3D';
    return {
        shapeMenuAllowed: Boolean(is3D && isReviewWs),
        pointMenuAllowed: Boolean(is3D && (isReviewWs || isStandard3DWs)),
    };
}
