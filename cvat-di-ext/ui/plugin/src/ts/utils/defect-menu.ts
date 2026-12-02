// Copyright (C) CVAT.ai Corporation
//
// SPDX-License-Identifier: MIT

// Pure logic behind the 3D right-click defect menu (no React), so it can be unit-tested.

import { Issue } from 'cvat-core-wrapper';
import {
    DOMAIN_DEFECT_CATEGORIES, DomainDefectCategory, isValidQcRole, IssueTaxonomy,
    PLAIN_TITLES_BY_CODE, SubDefectChoice, parseIssueComment,
} from './issue-taxonomy';
import { getIssueShapeServerID, getIssueTrackServerID } from './issue-track';
import { IssueStatus, getIssueStatus } from './issue-resolution';

export interface MenuCategory extends Omit<DomainDefectCategory, 'defects'> {
    defects: SubDefectChoice[];
}

// Taxonomy code prefix -> menu category id
const PREFIX_TO_CATEGORY: Record<string, string> = {
    GEO: 'GEOMETRY',
    TRK: 'TRACKING',
    EXI: 'EXISTENCE',
    CLS: 'CLASS',
    LOG: 'LOGIC',
};

const SEVERITIES = new Set(['critical', 'major', 'minor']);

/**
 * The menu's defect catalog, reconciled with the server taxonomy for this job:
 *  - only codes the server accepts are offered (an unknown code is rejected on save);
 *  - the severity shown is the server's (the menu used to show "minor" but file "major");
 *  - server codes the catalog does not describe are still offered, under their category.
 * Without a taxonomy (gate off / not loaded) the built-in catalog is returned unchanged.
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
        if (!cat) continue; // pipeline-only codes (FMT-*) are not flagged by hand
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
        // Manual issues carry EXI-MISS; auto-filed ones use the broad category code (E1 also
        // covers duplicates/ghosts), so they are recognised by their `exi_miss` ref instead.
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

export function normalizePipelineStep(rawStep?: string | null): string | null {
    if (typeof rawStep !== 'string') return null;
    const trimmed = rawStep.trim().toLowerCase();
    if (!trimmed) return null;
    return trimmed === 'team_lead' ? 'l1_qc' : trimmed;
}

export function inferPipelineStepFromJobStage(
    stage?: string | null,
    state?: string | null,
): string | null {
    const normStage = typeof stage === 'string' ? stage.trim().toLowerCase() : '';
    const normState = typeof state === 'string' ? state.trim().toLowerCase() : '';
    if (normStage === 'validation') return 'l1_qc';
    if (normStage === 'l2_qc') return 'l2_qc';
    if (normStage === 'acceptance') {
        return normState === 'completed' ? 'completed' : 'dept_head';
    }
    if (normStage === 'annotation') return 'annotator';
    return null;
}

export interface DefectContextMenuAccessInput {
    is3D: boolean;
    taxonomyLoaded: boolean;
    taxonomy?: Partial<IssueTaxonomy> | null;
    activeJobCtx?: {
        roleResolved?: boolean;
        userRole?: string | null;
        pipelineStep?: string | null;
        canEditAnnotations?: boolean;
        canFlagDefects?: boolean;
    } | null;
    jobStage?: string | null;
    jobState?: string | null;
    workspace?: string | null;
}

export interface DefectContextMenuAccessResult {
    userRole: string | null;
    activePipelineStep: string | null;
    isQcReviewer: boolean;
    isAnnotator: boolean;
    canAdjudicateEscalation: boolean;
    shapeMenuAllowed: boolean;
    pointMenuAllowed: boolean;
}

export function deriveDefectContextMenuAccess(
    input: DefectContextMenuAccessInput,
): DefectContextMenuAccessResult {
    const {
        is3D,
        taxonomyLoaded,
        taxonomy,
        activeJobCtx,
        jobStage,
        jobState,
        workspace,
    } = input;

    const rawRole = activeJobCtx?.userRole ||
        (taxonomy ? (taxonomy.userRole || (taxonomy.canFlag ? 'l1_qc' : null)) : null);
    const normRoleRaw = typeof rawRole === 'string' ? rawRole.trim().toLowerCase() : '';
    const userRole = isValidQcRole(normRoleRaw) ? normRoleRaw : null;

    const activePipelineStep = normalizePipelineStep(activeJobCtx?.pipelineStep) ??
        inferPipelineStepFromJobStage(jobStage, jobState);

    const canFlagDefects = Boolean(
        (activeJobCtx?.roleResolved && typeof activeJobCtx.canFlagDefects === 'boolean') ?
            activeJobCtx.canFlagDefects :
            (taxonomy?.canFlagDefects ?? ['l1_qc', 'l2_qc', 'dept_head'].includes(userRole || '')),
    );

    const isQcReviewer = Boolean(
        taxonomyLoaded &&
        (userRole === 'l1_qc' || userRole === 'l2_qc' || userRole === 'dept_head') &&
        canFlagDefects &&
        (!activePipelineStep || (
            activePipelineStep !== 'completed' && (
                (userRole === 'l1_qc' && (
                    activePipelineStep === 'pre_qc' ||
                    activePipelineStep === 'annotator' ||
                    activePipelineStep === 'l1_qc'
                )) ||
                (userRole === 'l2_qc' && (
                    activePipelineStep === 'pre_qc' ||
                    activePipelineStep === 'annotator' ||
                    activePipelineStep === 'l1_qc' ||
                    activePipelineStep === 'l2_qc'
                )) ||
                (userRole === 'dept_head')
            )
        )),
    );

    const isAnnotator = Boolean(
        taxonomyLoaded &&
        userRole === 'annotator' &&
        Boolean(activeJobCtx ? activeJobCtx.canEditAnnotations : taxonomy?.canMutateAnnotations) &&
        (!activePipelineStep || activePipelineStep === 'annotator'),
    );

    const canAdjudicateEscalation = Boolean(
        taxonomyLoaded &&
        userRole &&
        (
            (taxonomy as any)?.canAdjudicateEscalation ??
            ['l1_qc', 'l2_qc', 'dept_head'].includes(userRole)
        ),
    );

    const isReviewWs = workspace === 'Review';
    const isStandard3DWs = workspace === 'Standard 3D';
    const in3DWorkspace = isReviewWs || isStandard3DWs;

    const shapeMenuAllowed = Boolean(
        is3D &&
        taxonomyLoaded &&
        userRole &&
        (
            (isQcReviewer && in3DWorkspace) ||
            (isAnnotator && isReviewWs)
        ),
    );

    const pointMenuAllowed = Boolean(
        is3D &&
        taxonomyLoaded &&
        userRole &&
        in3DWorkspace &&
        (isQcReviewer || isAnnotator),
    );

    return {
        userRole,
        activePipelineStep,
        isQcReviewer,
        isAnnotator,
        canAdjudicateEscalation,
        shapeMenuAllowed,
        pointMenuAllowed,
    };
}
