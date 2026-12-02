// Copyright (C) CVAT.ai Corporation
//
// SPDX-License-Identifier: MIT

import { getCore } from 'cvat-core-wrapper';
import { parseParamsTag, stripParamsTag } from './issue-params';
import { getPrelabelFpDismissalFromComments } from './issue-resolution';

// Error codes that type issues (see cvat/apps/engine/issue_gate.py). The server adds the severity of
// the code when an issue is created, so the UI only sends "[CODE] text".
export interface IssueTaxonomyCode {
    code: string;
    name: string;
    category: string;
    owner: string;
    severity: string;
    targetScope?: string;
}

export const CLS_UNK_DEFAULT_METADATA: IssueTaxonomyCode = {
    code: 'CLS-UNK',
    name: 'unknown_model',
    category: 'CLS',
    owner: 'escalation',
    severity: 'major',
    targetScope: 'point_cloud',
};

export const CLS_UNCL_DEFAULT_METADATA: IssueTaxonomyCode = {
    code: 'CLS-UNCL',
    name: 'unclear_class_or_attribute',
    category: 'CLS',
    owner: 'escalation',
    severity: 'major',
    targetScope: 'point_cloud',
};

export type QcRoleType = 'annotator' | 'l1_qc' | 'l2_qc' | 'dept_head';

export const VALID_QC_ROLES: readonly QcRoleType[] = [
    'annotator',
    'l1_qc',
    'l2_qc',
    'dept_head',
];

const VANOHUB_ROLE_ALIASES: Readonly<Record<string, QcRoleType>> = Object.freeze({
    annotator: 'annotator',
    anno: 'annotator',
    l1_qc: 'l1_qc',
    qc1: 'l1_qc',
    qc_lv1: 'l1_qc',
    l2_qc: 'l2_qc',
    qc2: 'l2_qc',
    qc_lv2: 'l2_qc',
    dept_head: 'dept_head',
    pm: 'dept_head',
    project_manager: 'dept_head',
});

export function normalizeQcRole(role?: string | null): QcRoleType | null {
    if (typeof role !== 'string') return null;
    return VANOHUB_ROLE_ALIASES[role.trim().toLowerCase()] ?? null;
}

export function isValidQcRole(role?: string | null): role is QcRoleType {
    if (typeof role !== 'string') return false;
    return (VALID_QC_ROLES as readonly string[]).includes(role.trim().toLowerCase());
}

export function formatSeverityLabel(sev?: string | null): string {
    const norm = (sev || '').trim().toLowerCase();
    if (norm === 'minor') return 'nhẹ';
    if (norm === 'critical') return 'nghiêm trọng';
    return 'nặng';
}

export function getRoleBadgeDisplay(role?: QcRoleType | string | null): {
    role: QcRoleType | null;
    badgeText: string;
    shortLabel: string;
    color: string;
} {
    const norm = (role || '').trim().toLowerCase();
    const canonical = norm === 'team_lead' ? 'l1_qc' : normalizeQcRole(norm);
    switch (canonical) {
        case 'annotator':
            return { role: 'annotator', badgeText: 'Vai trò: Annotator', shortLabel: 'Annotator', color: 'blue' };
        case 'l1_qc':
            return { role: 'l1_qc', badgeText: 'Vai trò: QC Lv1', shortLabel: 'QC Lv1', color: 'cyan' };
        case 'l2_qc':
            return { role: 'l2_qc', badgeText: 'Vai trò: QC Lv2', shortLabel: 'QC Lv2', color: 'geekblue' };
        case 'dept_head':
            return { role: 'dept_head', badgeText: 'Vai trò: PM', shortLabel: 'PM', color: 'gold' };
        default:
            return { role: null, badgeText: 'Chưa phân công', shortLabel: 'Chưa phân công', color: 'red' };
    }
}

export interface IssueTaxonomy {
    codes: IssueTaxonomyCode[];
    canFlag: boolean; // whether the user may open issues (defects or CLS-UNK escalations) in the job
    userRole?: QcRoleType | null;
    canFlagDefects: boolean;
    canResolve: boolean;
    canAdjudicateEscalation: boolean;
    canReviewWorkspace: boolean;
    canMutateAnnotations: boolean;
}

export interface RoleCapabilities {
    userRole: QcRoleType | null;
    isAnnotator: boolean;
    canFlag: boolean;
    canFlagDefects: boolean;
    canResolve: boolean;
    canAdjudicateEscalation: boolean;
    canReviewWorkspace: boolean;
    canMutateAnnotations: boolean;
}

const DENIED_ROLE_CAPABILITIES: RoleCapabilities = {
    userRole: null,
    isAnnotator: false,
    canFlag: false,
    canFlagDefects: false,
    canResolve: false,
    canAdjudicateEscalation: false,
    canReviewWorkspace: false,
    canMutateAnnotations: false,
};

export function deriveRoleCapabilities(
    role?: string | null,
    taxonomy?: Partial<IssueTaxonomy> | null,
): RoleCapabilities {
    const explicitRoleRaw = typeof role === 'string' ? role.trim().toLowerCase() : '';
    const taxonomyRoleRaw = typeof taxonomy?.userRole === 'string' ? taxonomy.userRole.trim().toLowerCase() : '';
    const normalizedExplicit = normalizeQcRole(explicitRoleRaw);
    const normalizedTaxonomy = normalizeQcRole(taxonomyRoleRaw);

    let effectiveRole: QcRoleType | null = null;
    let roleMatchesTaxonomy = false;

    if (explicitRoleRaw !== '') {
        if (!normalizedExplicit) {
            return { ...DENIED_ROLE_CAPABILITIES };
        }
        effectiveRole = normalizedExplicit;
        roleMatchesTaxonomy = (
            !taxonomy ||
            (normalizedTaxonomy !== null ? effectiveRole === normalizedTaxonomy : !('codes' in taxonomy))
        );
    } else if (taxonomyRoleRaw !== '') {
        if (!normalizedTaxonomy) {
            return { ...DENIED_ROLE_CAPABILITIES };
        }
        effectiveRole = normalizedTaxonomy;
        roleMatchesTaxonomy = true;
    } else if (taxonomy?.canFlag === true) {
        effectiveRole = 'l1_qc';
        roleMatchesTaxonomy = true;
    } else {
        return { ...DENIED_ROLE_CAPABILITIES };
    }

    const tax = roleMatchesTaxonomy ? taxonomy : null;

    const canFlag = tax?.canFlag ?? ['annotator', 'l1_qc', 'l2_qc', 'dept_head'].includes(effectiveRole);
    const canFlagDefects = tax?.canFlagDefects ?? ['l1_qc', 'l2_qc', 'dept_head'].includes(effectiveRole);
    const canResolve = tax?.canResolve ?? ['l1_qc', 'l2_qc', 'dept_head'].includes(effectiveRole);
    const canAdjudicateEscalation = tax?.canAdjudicateEscalation ?? (
        ['l1_qc', 'l2_qc', 'dept_head'].includes(effectiveRole)
    );
    const canReviewWorkspace = tax?.canReviewWorkspace ?? (
        ['l1_qc', 'l2_qc', 'dept_head'].includes(effectiveRole)
    );
    const canMutateAnnotations = tax?.canMutateAnnotations ?? (effectiveRole === 'annotator');

    return {
        userRole: effectiveRole,
        isAnnotator: effectiveRole === 'annotator',
        canFlag,
        canFlagDefects,
        canResolve,
        canAdjudicateEscalation,
        canReviewWorkspace,
        canMutateAnnotations,
    };
}

export const RULING_MARKER = '[RULING]';

export interface ParsedIssueRuling {
    rulingLabel: string;
    rulingNote: string;
    raw: string;
    rulingAttributes?: Record<string, any>;
}

const RULING_TAG_REGEX = /\[RULING(?::([^\]]*))?\]/i;

function normalizeCommentsArray(commentsOrText: any): Array<{ message?: string | null }> {
    if (!commentsOrText) return [];
    if (typeof commentsOrText === 'string') {
        return [{ message: commentsOrText }];
    }
    if (Array.isArray(commentsOrText)) {
        return commentsOrText.map((item) => (
            typeof item === 'string' ? { message: item } : (item || {})
        ));
    }
    if (typeof commentsOrText === 'object' && Array.isArray(commentsOrText.comments)) {
        return commentsOrText.comments.map((item: any) => (
            typeof item === 'string' ? { message: item } : (item || {})
        ));
    }
    return [];
}

export function hasRulingMarker(commentsOrText: any): boolean {
    if (typeof commentsOrText === 'string') {
        return RULING_TAG_REGEX.test(commentsOrText);
    }
    const items = normalizeCommentsArray(commentsOrText);
    for (let idx = items.length - 1; idx >= 0; idx -= 1) {
        const msg = (items[idx]?.message || '').trimStart();
        if (!msg) continue;
        if (RULING_TAG_REGEX.test(msg)) {
            return true;
        }
        if (msg.startsWith('[UNCLEAR]')) {
            return false;
        }
    }
    return false;
}

export function parseRulingFromComments(commentsOrIssue: any): ParsedIssueRuling | null {
    const items = normalizeCommentsArray(commentsOrIssue);
    for (let idx = items.length - 1; idx >= 0; idx -= 1) {
        const rawMsg = typeof items[idx]?.message === 'string' ? items[idx].message! : '';
        const trimmed = rawMsg.trim();
        if (!trimmed) continue;

        const match = RULING_TAG_REGEX.exec(trimmed);
        if (!match) {
            if (trimmed.startsWith('[UNCLEAR]')) {
                return null;
            }
            continue;
        }

        const tagInner = (match[1] || '').trim();
        let rulingLabel = '';
        let rulingAttributes: Record<string, any> | undefined;

        if (tagInner) {
            const classMatch = /(?:^|;)\s*class\s*=\s*([^;]+)/i.exec(tagInner);
            if (classMatch) {
                rulingLabel = classMatch[1].trim();
            } else if (!tagInner.includes('=')) {
                rulingLabel = tagInner;
            }

            const attrsMatch = /(?:^|;)\s*attrs\s*=\s*(.+)$/i.exec(tagInner);
            if (attrsMatch) {
                const rawAttrs = attrsMatch[1].trim();
                if (rawAttrs.startsWith('{')) {
                    try {
                        const parsedJson = JSON.parse(rawAttrs);
                        if (parsedJson && typeof parsedJson === 'object' && !Array.isArray(parsedJson)) {
                            rulingAttributes = parsedJson;
                        }
                    } catch {
                        rulingAttributes = { raw: rawAttrs };
                    }
                } else if (rawAttrs) {
                    const kvMap: Record<string, string> = {};
                    for (const pair of rawAttrs.split(',')) {
                        const eqIdx = pair.indexOf('=');
                        if (eqIdx > 0) {
                            kvMap[pair.slice(0, eqIdx).trim()] = pair.slice(eqIdx + 1).trim();
                        }
                    }
                    if (Object.keys(kvMap).length > 0) {
                        rulingAttributes = kvMap;
                    }
                }
            }
        }

        if (!rulingLabel) {
            const fallbackLabelMatch = /(?:Set\s+label\s+to|Đặt\s+nhãn(?:\s+thành)?)\s+["']([^"']+)["']/i.exec(trimmed);
            if (fallbackLabelMatch) {
                rulingLabel = fallbackLabelMatch[1].trim();
            }
        }

        if (!rulingLabel) {
            continue;
        }

        let note = trimmed
            .replace(/^\[(?:REOPENED|ADDRESSED|RESOLVED|QC-FIXED)\]\s*/i, '')
            .replace(RULING_TAG_REGEX, '')
            .trim();
        note = note
            .replace(/^(?:Ruling|Phán quyết)(?:\s*\([^)]*\))?:\s*(?:Set\s+label\s+to|Đặt\s+nhãn(?:\s+thành)?)\s+["'][^"']+["']\.?\s*/i, '')
            .replace(/^(?:—|--|-|:)\s*/, '')
            .trim();

        const result: ParsedIssueRuling = {
            rulingLabel,
            rulingNote: note,
            raw: trimmed,
        };
        if (rulingAttributes) {
            result.rulingAttributes = rulingAttributes;
        }
        return result;
    }
    return null;
}

export function isIssueAdjudicatedRuling(
    issue: { resolved?: boolean; comments?: Array<{ message?: string | null }> } | null | undefined,
): boolean {
    if (!issue || issue.resolved) return false;
    const ruling = parseRulingFromComments(issue);
    if (!ruling) return false;

    const items = normalizeCommentsArray(issue);
    for (let idx = items.length - 1; idx >= 0; idx -= 1) {
        const msg = (items[idx]?.message || '').trimStart();
        if (!msg) continue;
        if (msg.startsWith('[ADDRESSED]') || msg.startsWith('[UNCLEAR]')) {
            return false;
        }
        if (msg.startsWith('[REOPENED]') || RULING_TAG_REGEX.test(msg)) {
            return true;
        }
    }
    return true;
}

export function canQcActAtStep(
    role: string | null | undefined,
    pipelineStep: string | null | undefined,
): boolean {
    const r = typeof role === 'string' ? role.trim().toLowerCase() : '';
    const rawStep = typeof pipelineStep === 'string' ? pipelineStep.trim().toLowerCase() : '';
    const stepNorm = rawStep === 'team_lead' ? 'l1_qc' : rawStep;
    if (!stepNorm || stepNorm === 'completed') return false;
    if (r === 'l1_qc') return stepNorm === 'pre_qc' || stepNorm === 'annotator' || stepNorm === 'l1_qc';
    if (r === 'l2_qc') {
        return stepNorm === 'pre_qc' || stepNorm === 'annotator' || stepNorm === 'l1_qc' || stepNorm === 'l2_qc';
    }
    if (r === 'dept_head') {
        return (
            stepNorm === 'pre_qc' ||
            stepNorm === 'annotator' ||
            stepNorm === 'l1_qc' ||
            stepNorm === 'l2_qc' ||
            stepNorm === 'dept_head'
        );
    }
    return false;
}

export function canQcMutateAtStep(
    role: string | null | undefined,
    pipelineStep: string | null | undefined,
): boolean {
    const r = typeof role === 'string' ? role.trim().toLowerCase() : '';
    const rawStep = typeof pipelineStep === 'string' ? pipelineStep.trim().toLowerCase() : '';
    const stepNorm = rawStep === 'team_lead' ? 'l1_qc' : rawStep;
    if (!stepNorm || stepNorm === 'completed') return false;
    if (r === 'l1_qc') return stepNorm === 'pre_qc' || stepNorm === 'l1_qc';
    if (r === 'l2_qc') return stepNorm === 'pre_qc' || stepNorm === 'l1_qc' || stepNorm === 'l2_qc';
    if (r === 'dept_head') {
        return stepNorm === 'pre_qc' || stepNorm === 'l1_qc' || stepNorm === 'l2_qc' || stepNorm === 'dept_head';
    }
    return false;
}

export interface IssueCardActionInput {
    role?: string | null;
    taxonomy?: Partial<IssueTaxonomy> | null;
    capabilities?: RoleCapabilities;
    pipelineStep?: string | null;
    canEditAnnotations?: boolean;
    severity?: string | null;
    isEscalation: boolean;
    resolved: boolean;
    status?: string;
    isAddressed?: boolean;
    isDisputed?: boolean;
    isPrelabelIssue?: boolean;
    isPipelineHold?: boolean;
    hasApplicablePatch?: boolean;
    hasRuling?: boolean;
    hasBoundCuboid?: boolean;
}

export interface IssueCardActionPermissions {
    showAnnotatorActions: boolean;
    showApplyFix: boolean;
    showFixedFullTrack: boolean;
    showDismissPrelabelFp: boolean;
    showDispute: boolean;
    showEscalatedBadge: boolean;
    showEscalateDispute: boolean;
    showProvideRuling: boolean;
    showAcceptConsensus: boolean;
    showAcceptCustomer: boolean;
    showDismissNoObject: boolean;
    showAccept: boolean;
    showQcFixed: boolean;
    showDismiss: boolean;
    showReopenFix: boolean;
    showReopenResolved: boolean;
    showEdit: boolean;
    showDelete: boolean;
}

export function deriveIssueCardActions(input: IssueCardActionInput): IssueCardActionPermissions {
    const caps = input.capabilities ?? deriveRoleCapabilities(input.role, input.taxonomy);
    const {
        pipelineStep,
        isEscalation,
        resolved,
        status = '',
        isAddressed = false,
        isDisputed = false,
        isPrelabelIssue = false,
        isPipelineHold = false,
        hasApplicablePatch = false,
        hasRuling = false,
        hasBoundCuboid = true,
        severity = 'major',
    } = input;

    const effectiveUnruledEscalation = isEscalation && !hasRuling;
    const rawStepNorm = typeof pipelineStep === 'string' && pipelineStep.trim() ?
        pipelineStep.trim().toLowerCase() :
        null;
    const stepNorm = rawStepNorm === 'team_lead' ? 'l1_qc' : rawStepNorm;

    if (stepNorm !== null) {
        const isActiveStepActor = (
            (stepNorm === 'annotator' && caps.userRole === 'annotator' && caps.canMutateAnnotations) ||
            canQcActAtStep(caps.userRole, stepNorm)
        );
        if (!isActiveStepActor) {
            return {
                showAnnotatorActions: false,
                showApplyFix: false,
                showFixedFullTrack: false,
                showDismissPrelabelFp: false,
                showDispute: false,
                showEscalatedBadge: !resolved && effectiveUnruledEscalation,
                showEscalateDispute: false,
                showProvideRuling: false,
                showAcceptConsensus: false,
                showAcceptCustomer: false,
                showDismissNoObject: false,
                showAccept: false,
                showQcFixed: false,
                showDismiss: false,
                showReopenFix: false,
                showReopenResolved: false,
                showEdit: false,
                showDelete: false,
            };
        }
    }

    const sevNorm = typeof severity === 'string' && severity.trim() ? severity.trim().toLowerCase() : 'major';
    const isMinorAnnotatorDefect = !isEscalation && !isPipelineHold && sevNorm === 'minor';
    const canDirectMutateAtStep = input.canEditAnnotations !== undefined ?
        Boolean(input.canEditAnnotations) :
        (stepNorm === null ? caps.canMutateAnnotations : canQcMutateAtStep(caps.userRole, stepNorm));

    const statusNorm = status.trim().toLowerCase();
    const canAdjudicateThis = !resolved && (isDisputed || isEscalation) && caps.canAdjudicateEscalation;
    const showEscalateDispute = !resolved && isDisputed && statusNorm !== 'unclear' && caps.userRole === 'l1_qc';
    const showProvideRuling = canAdjudicateThis && (!hasRuling || isDisputed);
    const showAcceptConsensus = !resolved && (isDisputed || effectiveUnruledEscalation) && caps.canAdjudicateEscalation;
    const showAcceptCustomer = !resolved && (isDisputed || effectiveUnruledEscalation) && caps.canAdjudicateEscalation;
    const showDismissNoObject = (
        !resolved &&
        effectiveUnruledEscalation &&
        !hasBoundCuboid &&
        caps.canAdjudicateEscalation
    );
    const canDeleteAtStep = caps.canResolve && stepNorm !== 'completed';
    const canEditAtStep = !resolved && !isPipelineHold && caps.canResolve && stepNorm !== 'completed';

    if (effectiveUnruledEscalation) {
        return {
            showAnnotatorActions: false,
            showApplyFix: false,
            showFixedFullTrack: false,
            showDismissPrelabelFp: false,
            showDispute: false,
            showEscalatedBadge: !resolved && !caps.canAdjudicateEscalation,
            showEscalateDispute: false,
            showProvideRuling,
            showAcceptConsensus,
            showAcceptCustomer,
            showDismissNoObject,
            showAccept: !resolved && caps.canAdjudicateEscalation,
            showQcFixed: false,
            showDismiss: !resolved && caps.canAdjudicateEscalation,
            showReopenFix: false,
            showReopenResolved: resolved && caps.canAdjudicateEscalation,
            showEdit: canEditAtStep,
            showDelete: canDeleteAtStep,
        };
    }

    const showAnnotatorActions = !resolved && caps.isAnnotator && caps.canMutateAnnotations;
    const canVerifyOrReopen = caps.canResolve || (hasRuling && caps.canAdjudicateEscalation);
    return {
        showAnnotatorActions,
        showApplyFix: showAnnotatorActions && hasApplicablePatch,
        showFixedFullTrack: showAnnotatorActions && (!isAddressed || isDisputed),
        showDismissPrelabelFp: showAnnotatorActions && isPrelabelIssue && !hasRuling,
        showDispute: showAnnotatorActions && !isPrelabelIssue && !isDisputed,
        showEscalatedBadge: false,
        showEscalateDispute,
        showProvideRuling,
        showAcceptConsensus,
        showAcceptCustomer,
        showDismissNoObject: false,
        showAccept: !resolved && canVerifyOrReopen && (!isMinorAnnotatorDefect || isAddressed || isDisputed),
        showQcFixed: (
            !resolved &&
            !caps.isAnnotator &&
            caps.canResolve &&
            canDirectMutateAtStep &&
            !isMinorAnnotatorDefect &&
            !isPipelineHold
        ),
        showDismiss: !resolved && caps.canResolve && !isDisputed,
        showReopenFix: !resolved && canVerifyOrReopen && (isAddressed || isDisputed),
        showReopenResolved: resolved && (caps.canResolve || (isEscalation && caps.canAdjudicateEscalation)) && stepNorm !== 'completed',
        showEdit: canEditAtStep,
        showDelete: canDeleteAtStep,
    };
}

export interface PipelineStepPermissions {
    isStepActor: boolean;
    canEditAnnotations: boolean;
    canReleasePreQc: boolean;
    canSubmitAnnotation: boolean;
    canActL1Qc: boolean;
    canEscalateL2: boolean;
    canActL2Qc: boolean;
    canActDeptHead: boolean;
    canReturnToAnnotator: boolean;
    canRecallFromAnnotator: boolean;
    canAutoCheck: boolean;
    canExecuteTools: boolean;
    canManageIntegrations: boolean;
}

export function derivePipelineStepPermissions(
    userRole: string | null | undefined,
    pipelineStep: string,
    taxonomy?: Partial<IssueTaxonomy> | null,
): PipelineStepPermissions {
    const caps = deriveRoleCapabilities(userRole, taxonomy);
    const r = caps.userRole;
    if (!r) {
        return {
            isStepActor: false,
            canEditAnnotations: false,
            canReleasePreQc: false,
            canSubmitAnnotation: false,
            canActL1Qc: false,
            canEscalateL2: false,
            canActL2Qc: false,
            canActDeptHead: false,
            canReturnToAnnotator: false,
            canRecallFromAnnotator: false,
            canAutoCheck: false,
            canExecuteTools: false,
            canManageIntegrations: false,
        };
    }
    const normStep = pipelineStep === 'team_lead' ? 'l1_qc' : pipelineStep;
    const canReleasePreQc = normStep === 'pre_qc' && caps.canReviewWorkspace;
    const canSubmitAnnotation = normStep === 'annotator' && caps.isAnnotator;
    const canActL1Qc = normStep === 'l1_qc' && (r === 'l1_qc' || r === 'l2_qc' || r === 'dept_head');
    const canActL2Qc = normStep === 'l2_qc' && (r === 'l2_qc' || r === 'dept_head');
    const canActDeptHead = normStep === 'dept_head' && r === 'dept_head';
    const canExecuteTools = r === 'l1_qc' || r === 'l2_qc' || r === 'dept_head';
    const canEditAnnotations = (
        (normStep === 'annotator' && r === 'annotator' && caps.canMutateAnnotations) ||
        canQcMutateAtStep(r, normStep)
    );
    const canRecallFromAnnotator = normStep === 'annotator' && (r === 'l1_qc' || r === 'l2_qc' || r === 'dept_head');

    const isStepActor = (
        canReleasePreQc ||
        canSubmitAnnotation ||
        canActL1Qc ||
        canActL2Qc ||
        canActDeptHead
    );

    return {
        isStepActor,
        canEditAnnotations,
        canReleasePreQc,
        canSubmitAnnotation,
        canActL1Qc,
        canEscalateL2: canActL1Qc,
        canActL2Qc,
        canActDeptHead,
        canReturnToAnnotator: canActL1Qc || canActL2Qc || canActDeptHead,
        canRecallFromAnnotator,
        canAutoCheck: canExecuteTools,
        canExecuteTools,
        canManageIntegrations: r === 'dept_head',
    };
}

export interface DefectChoice {
    code: string;
    text: string; // readable name of the error, e.g. "heading flipped"
    severity: string;
    category: string;
}

export interface DefectGroup {
    title: string;
    choices: DefectChoice[];
}

const CATEGORY_TITLES: Record<string, string> = {
    EXI: 'Tồn tại',
    CLS: 'Phân lớp',
    GEO: 'Hình học',
    TRK: 'Theo vết',
    LOG: 'Logic',
};

export interface SimplifiedErrorCategory {
    code: string;
    name: string;
    description: string;
    domainTitle?: string;
    icon?: string;
    color?: string;
    inspectionView?: string;
}

export interface SubDefectChoice {
    code: string;
    label: string;
    name: string;
    description: string;
    inspectionView: string;
    severity: 'major' | 'minor' | 'critical';
    trackOnly?: boolean;
}

export interface DomainDefectCategory {
    id: string;
    primaryCode: string;
    name: string;
    icon: string;
    color: string;
    inspectionViews: string;
    description: string;
    defects: SubDefectChoice[];
}

export const CVAT_PALETTE = {
    primary: '#1890ff',
    info: '#0074d9',
    issue: '#ff7300',
    danger: '#ff4136',
    conflict: '#e10602',
    ok: '#61c200',
    neutral: '#979797',
    annotation: '#c1c1c1',
    text: '#303030',
    background1: '#ffffff',
    background2: '#f1f1f1',
    activeBg: '#d8ecff',
    notificationBg: '#d9ecff',
} as const;

export const SEVERITY_COLOR: Record<string, string> = {
    critical: CVAT_PALETTE.danger,
    major: CVAT_PALETTE.issue,
    minor: CVAT_PALETTE.neutral,
};

export const DOMAIN_DEFECT_CATEGORIES: DomainDefectCategory[] = [
    {
        id: 'GEOMETRY',
        primaryCode: 'E3',
        name: 'Hình học',
        icon: '📐',
        color: CVAT_PALETTE.issue,
        inspectionViews: 'Trên · Cạnh · Trước',
        description: '7 tham số: tâm XYZ, kích thước Dài-Rộng-Cao, hướng đầu xe, chạm đất Z',
        defects: [
            {
                code: 'GEO-HDG',
                label: 'Ngược hướng đầu xe 180°',
                name: 'Ngược hướng đầu xe 180°',
                description: 'Mũi tên ngược 180° so với hướng đầu xe',
                inspectionView: 'Chiếu bằng',
                severity: 'major',
            },
            {
                code: 'GEO-POS',
                label: 'Lệch tâm hộp (XYZ)',
                name: 'Lệch tâm hộp (XYZ)',
                description: 'Tâm hộp lệch khỏi tâm cụm điểm vật thể',
                inspectionView: 'Chiếu bằng / Cạnh',
                severity: 'major',
            },
            {
                code: 'GEO-SIZE',
                label: 'Sai kích thước (Dài-Rộng-Cao)',
                name: 'Sai kích thước (Dài-Rộng-Cao)',
                description: 'Kích thước hộp quá to hoặc quá nhỏ so với vật thể',
                inspectionView: 'Chiếu bằng / Cạnh / Trước',
                severity: 'major',
            },
            {
                code: 'GEO-GND',
                label: 'Chạm mặt đất (Z)',
                name: 'Chạm mặt đất (Z)',
                description: 'Đáy hộp không chạm đất: vật thể lơ lửng hoặc xuyên mặt đường',
                inspectionView: 'Chiếu cạnh / Trước',
                severity: 'major',
            },
            {
                code: 'GEO-YAW',
                label: 'Lệch góc hướng (Yaw)',
                name: 'Lệch góc hướng (Yaw)',
                description: 'Hướng quay lệch góc nhỏ so với cụm điểm vật thể',
                inspectionView: 'Chiếu bằng',
                severity: 'minor',
            },
            {
                code: 'GEO-TILT',
                label: 'Nghiêng Pitch / Roll',
                name: 'Nghiêng Pitch / Roll',
                description: 'Hộp nghiêng quá góc mặt đường cho phép (Pitch / Roll)',
                inspectionView: 'Chiếu cạnh / Trước',
                severity: 'minor',
            },
            {
                code: 'GEO-FIT',
                label: 'Độ ôm sát cụm điểm',
                name: 'Độ ôm sát cụm điểm',
                description: 'Đường bao không ôm sát cụm điểm vật thể',
                inspectionView: 'Mọi góc nhìn',
                severity: 'minor',
            },
        ],
    },
    {
        id: 'TRACKING',
        primaryCode: 'E6',
        name: 'Theo vết',
        icon: '🔗',
        color: CVAT_PALETTE.primary,
        inspectionViews: 'Toàn chuỗi frame',
        description: 'Lỗi theo vết qua thời gian: tráo ID, đứt đoạn track, nhảy vị trí, co giãn kích thước',
        defects: [
            {
                code: 'TRK-IDSW',
                label: 'Tráo đổi ID (ID Switch)',
                name: 'Tráo đổi ID',
                description: 'Hai track cắt nhau hoặc đổi ID cho nhau khi đi sát',
                inspectionView: 'Chuỗi frame',
                severity: 'major',
                trackOnly: true,
            },
            {
                code: 'TRK-FRAG',
                label: 'Đứt đoạn track',
                name: 'Đứt đoạn track',
                description: 'Cùng một xe bị gán 2 ID nối tiếp sau đoạn bị che khuất',
                inspectionView: 'Chuỗi frame',
                severity: 'major',
                trackOnly: true,
            },
            {
                code: 'TRK-JUMP',
                label: 'Nhảy vị trí / vận tốc',
                name: 'Nhảy vị trí / vận tốc',
                description: 'Vị trí nhảy vọt, vận tốc tức thời không hợp lý giữa 2 frame',
                inspectionView: 'Chuỗi frame',
                severity: 'major',
                trackOnly: true,
            },
            {
                code: 'TRK-SIZE',
                label: 'Trôi kích thước dọc track',
                name: 'Trôi kích thước dọc track',
                description: 'Dài, Rộng, Cao thay đổi dần qua các frame dù là vật rắn',
                inspectionView: 'Chuỗi frame',
                severity: 'minor',
                trackOnly: true,
            },
            {
                code: 'TRK-CLS',
                label: 'Đổi phân lớp giữa track',
                name: 'Đổi phân lớp giữa track',
                description: 'Phân lớp bị thay đổi giữa các frame của cùng 1 track',
                inspectionView: 'Chuỗi frame',
                severity: 'major',
                trackOnly: true,
            },
        ],
    },
    {
        id: 'EXISTENCE',
        primaryCode: 'E1',
        name: 'Tồn tại',
        icon: '📦',
        color: CVAT_PALETTE.conflict,
        inspectionViews: 'Mọi góc nhìn · Chiếu bằng',
        description: 'Bỏ sót vật thể, hộp ma / vẽ thừa, hoặc hai hộp trùng lặp',
        defects: [
            {
                code: 'EXI-EXTRA',
                label: 'Hộp ma / Vẽ thừa',
                name: 'Hộp ma / Vẽ thừa',
                description: 'Vẽ hộp 3D trên nhiễu hoặc không có vật thể thực',
                inspectionView: 'Mọi góc nhìn',
                severity: 'major',
            },
            {
                code: 'EXI-DUP',
                label: 'Hộp trùng lặp / Gộp nhầm',
                name: 'Hộp trùng lặp / Gộp nhầm',
                description: 'Hai hộp đè lên cùng 1 vật hoặc 2 vật bị gộp vào 1 hộp',
                inspectionView: 'Mọi góc nhìn',
                severity: 'major',
            },
            {
                code: 'EXI-MISS',
                label: 'Thiếu hộp 3D (Bỏ sót)',
                name: 'Bỏ sót vật thể',
                description: 'Cụm điểm trên đám mây điểm bị bỏ sót chưa gán hộp',
                inspectionView: 'Chiếu bằng',
                severity: 'major',
            },
        ],
    },
    {
        id: 'CLASS',
        primaryCode: 'E2',
        name: 'Phân lớp & Thuộc tính',
        icon: '🏷️',
        color: CVAT_PALETTE.info,
        inspectionViews: 'Camera + LiDAR',
        description: '5 lớp Robotaxi (Vehicle, Two-wheels, Pedestrian, Animal, Obstacle) & thuộc tính',
        defects: [
            {
                code: 'CLS-LABEL',
                label: 'Sai phân lớp',
                name: 'Sai phân lớp',
                description: 'Nhầm lẫn giữa 5 lớp chuẩn Robotaxi',
                inspectionView: 'Camera + LiDAR',
                severity: 'major',
            },
            {
                code: 'CLS-ATTR',
                label: 'Sai thuộc tính',
                name: 'Sai thuộc tính',
                description: 'Sai trạng thái chuyển động hoặc thuộc tính đặc thù',
                inspectionView: 'Ảnh Camera',
                severity: 'minor',
            },
        ],
    },
    {
        id: 'LOGIC',
        primaryCode: 'E5',
        name: 'Quy tắc & Logic',
        icon: '⚠️',
        color: CVAT_PALETTE.danger,
        inspectionViews: 'Ngữ cảnh 3D',
        description: 'Ràng buộc vật lý, va chạm, hoặc vi phạm ngữ cảnh giao thông',
        defects: [
            {
                code: 'LOG-REL',
                label: 'Va chạm / Xuyên thấu hộp',
                name: 'Xuyên thấu / Va chạm',
                description: 'Vật thể xuyên thấu nhau hoặc vi phạm không gian vật lý',
                inspectionView: 'Cảnh 3D',
                severity: 'major',
            },
            {
                code: 'LOG-RULE',
                label: 'Vi phạm quy tắc ngữ cảnh',
                name: 'Vi phạm quy tắc',
                description: 'Sai quy tắc giao thông hoặc quan hệ vật lý',
                inspectionView: 'Cảnh 3D',
                severity: 'major',
            },
        ],
    },
];

export const SIMPLIFIED_ERROR_CATEGORIES: SimplifiedErrorCategory[] = [
    {
        code: 'E1',
        name: 'Thiếu / Thừa đối tượng',
        description: 'Bỏ sót, trùng lặp hoặc hộp ma',
        domainTitle: 'Tồn tại',
        icon: '📦',
        color: CVAT_PALETTE.conflict,
        inspectionView: 'Mọi góc nhìn · Chiếu bằng',
    },
    {
        code: 'E2',
        name: 'Sai phân lớp',
        description: 'Sai lớp hoặc phân lớp con của đối tượng',
        domainTitle: 'Phân lớp',
        icon: '🏷️',
        color: CVAT_PALETTE.info,
        inspectionView: 'Camera + LiDAR',
    },
    {
        code: 'E3',
        name: 'Sai hình học 3D',
        description: 'Vị trí XYZ, kích thước Dài-Rộng-Cao, hướng Yaw, chạm đất, độ nghiêng',
        domainTitle: 'Hình học',
        icon: '📐',
        color: CVAT_PALETTE.issue,
        inspectionView: 'Trên · Cạnh · Trước',
    },
    {
        code: 'E4',
        name: 'Sai thuộc tính',
        description: 'Thiếu hoặc sai giá trị thuộc tính đối tượng',
        domainTitle: 'Thuộc tính',
        icon: '⚙️',
        color: CVAT_PALETTE.info,
        inspectionView: 'Ảnh Camera',
    },
    {
        code: 'E5',
        name: 'Vi phạm logic / quy tắc',
        description: 'Mâu thuẫn giữa phân lớp, kích thước, thuộc tính hoặc ngữ cảnh',
        domainTitle: 'Logic',
        icon: '⚠️',
        color: CVAT_PALETTE.danger,
        inspectionView: 'Ngữ cảnh 3D',
    },
    {
        code: 'E6',
        name: 'Lỗi theo vết (Tracking)',
        description: 'Sai ID, tráo ID, nhảy vị trí hoặc kích thước không nhất quán dọc track',
        domainTitle: 'Theo vết',
        icon: '🔗',
        color: CVAT_PALETTE.primary,
        inspectionView: 'Toàn chuỗi frame',
    },
];

export interface DefectBadgeInfo {
    code: string;
    categoryCode: string;
    categoryTitle: string;
    defectTitle: string;
    icon: string;
    color: string;
    severity?: string;
    owner?: string;
    targetScope?: string;
    inspectionView?: string;
}

export function getDefectBadgeInfo(rawCodeOrCategory: string): DefectBadgeInfo {
    const norm = (rawCodeOrCategory || '').trim().toUpperCase();

    if (norm === 'CLS-UNK') {
        return {
            code: CLS_UNK_DEFAULT_METADATA.code,
            categoryCode: 'E2',
            categoryTitle: 'Phân lớp',
            defectTitle: 'Đối tượng chưa biết',
            icon: '🏷️',
            color: CVAT_PALETTE.issue,
            severity: CLS_UNK_DEFAULT_METADATA.severity,
            owner: CLS_UNK_DEFAULT_METADATA.owner,
            targetScope: CLS_UNK_DEFAULT_METADATA.targetScope,
            inspectionView: 'Camera + LiDAR',
        };
    }

    if (norm === 'CLS-UNCL') {
        return {
            code: CLS_UNCL_DEFAULT_METADATA.code,
            categoryCode: 'E2',
            categoryTitle: 'Phân lớp / Thuộc tính',
            defectTitle: 'Chưa rõ lớp / thuộc tính',
            icon: '❓',
            color: CVAT_PALETTE.info,
            severity: CLS_UNCL_DEFAULT_METADATA.severity,
            owner: CLS_UNCL_DEFAULT_METADATA.owner,
            targetScope: CLS_UNCL_DEFAULT_METADATA.targetScope,
            inspectionView: 'Camera + LiDAR',
        };
    }

    // Check specific subdefects across domain categories (including VanoHub aliases)
    const canonicalNorm = VANOHUB_CODE_ALIASES[norm] || norm;
    for (const cat of DOMAIN_DEFECT_CATEGORIES) {
        for (const def of cat.defects) {
            if (def.code.toUpperCase() === norm || def.code.toUpperCase() === canonicalNorm) {
                const mappedPrimary = def.code.toUpperCase() === 'CLS-ATTR' ? 'E4' : cat.primaryCode;
                const targetScope = def.code.toUpperCase() === 'EXI-MISS' ?
                    'point_cloud' :
                    (def.trackOnly || cat.id === 'TRACKING' ? 'track' : 'object');
                return {
                    code: norm,
                    categoryCode: mappedPrimary,
                    categoryTitle: mappedPrimary === 'E4' ? 'Thuộc tính' : cat.name.split(' (')[0],
                    defectTitle: def.label,
                    icon: cat.icon,
                    color: cat.color,
                    severity: def.severity,
                    owner: 'annotator',
                    targetScope,
                    inspectionView: def.inspectionView,
                };
            }
        }
    }

    if (norm.startsWith('FMT-')) {
        return {
            code: norm,
            categoryCode: 'E5',
            categoryTitle: 'Hệ thống',
            defectTitle: 'Tạm giữ dữ liệu quy trình',
            icon: '⚠️',
            color: CVAT_PALETTE.danger,
            owner: 'pipeline',
            targetScope: 'object',
        };
    }

    // Check primary code E1..E6 or alias
    const primary = mapToPrimaryCategory(norm);
    const catObj = SIMPLIFIED_ERROR_CATEGORIES.find((c) => c.code === primary);
    if (catObj) {
        return {
            code: norm || primary,
            categoryCode: primary,
            categoryTitle: catObj.domainTitle || catObj.name,
            defectTitle: catObj.name,
            icon: catObj.icon || '⚠️',
            color: catObj.color || CVAT_PALETTE.issue,
            owner: 'annotator',
            targetScope: primary === 'E6' ? 'track' : 'object',
            inspectionView: catObj.inspectionView,
        };
    }

    return {
        code: norm,
        categoryCode: 'E5',
        categoryTitle: 'Quy tắc & Logic',
        defectTitle: norm || 'Lỗi gán nhãn',
        icon: '⚠️',
        color: CVAT_PALETTE.danger,
        owner: 'annotator',
        targetScope: 'object',
    };
}

export interface ParsedIssueMessage {
    code: string;
    categoryCode: string;
    severity: string;
    ref: string | null;
    defectTitle: string;
    categoryTitle: string;
    icon: string;
    color: string;
    displayNotes: string;
    params: Record<string, string>;
    owner?: string;
    targetScope?: string;
    inspectionView?: string;
    // Frame span written by the server as `[FRAMES:a-b]`.
    frameSpan?: [number, number];
}

function escapeRegExp(text: string): string {
    return text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

export function parseIssueComment(message: string): ParsedIssueMessage {
    const msg = (message || '').trim();
    const match = msg.match(/^\[([A-Z0-9_-]+)\](?:\[([a-zA-Z]+)\])?(?:\[REF:([^\]]+)\])?\s*(.*)$/i);
    if (!match) {
        const badge = getDefectBadgeInfo('E5');
        const params = parseParamsTag(msg);
        return {
            code: 'E5',
            categoryCode: 'E5',
            severity: 'major',
            ref: null,
            defectTitle: 'Lỗi gán nhãn',
            categoryTitle: badge.categoryTitle,
            icon: badge.icon,
            color: badge.color,
            displayNotes: stripParamsTag(msg),
            params,
        };
    }

    const code = match[1].toUpperCase();
    const severity = (match[2] || 'major').toLowerCase();
    const ref = match[3] || null;
    let rest = match[4] || '';

    const params = parseParamsTag(rest);
    rest = stripParamsTag(rest);

    let frameSpan: [number, number] | undefined;
    const spanMatch = rest.match(/\s*\[FRAMES:(\d+)-(\d+)\]/);
    if (spanMatch) {
        frameSpan = [Number(spanMatch[1]), Number(spanMatch[2])];
        rest = rest.replace(spanMatch[0], '').trim();
    }

    // Strip legacy inline screenshots if present in old comments so base64 doesn't pollute notes
    rest = rest.replace(/\[SCREENSHOT:[^\]]+\]/g, '').trim();

    const effectiveCode = (params.sub_code || code).trim().toUpperCase();
    const badge = getDefectBadgeInfo(effectiveCode);

    // Strip redundant leading title prefix only when followed by explicit punctuation (':' / '—' / ' - ') or end-of-line
    const sep = '(?:\\s*[:—]|\\s+-\\s+|$)\\s*';
    const prefixPatterns = [
        new RegExp(`^${escapeRegExp(badge.defectTitle)}${sep}`, 'i'),
        new RegExp(`^${escapeRegExp(badge.categoryTitle)}${sep}`, 'i'),
        new RegExp(`^Missing \\/ Extra Object${sep}`, 'i'),
        new RegExp(`^Incorrect Geometry${sep}`, 'i'),
        new RegExp(`^Tracking Error${sep}`, 'i'),
        new RegExp(`^Incorrect Class${sep}`, 'i'),
        new RegExp(`^Incorrect Attribute \\/ Parameter${sep}`, 'i'),
        new RegExp(`^Rule \\/ Logic Violation${sep}`, 'i'),
        new RegExp(`^Collision \\/ Overlap${sep}`, 'i'),
    ];
    for (const pat of prefixPatterns) {
        rest = rest.replace(pat, '').trim();
    }

    return {
        code: effectiveCode,
        categoryCode: badge.categoryCode,
        severity,
        ref,
        defectTitle: badge.defectTitle,
        categoryTitle: badge.categoryTitle,
        icon: badge.icon,
        color: badge.color,
        displayNotes: rest || badge.defectTitle,
        params,
        owner: badge.owner,
        targetScope: badge.targetScope,
        inspectionView: badge.inspectionView,
        frameSpan,
    };
}

export function isEscalationIssue(
    parsed: ParsedIssueMessage,
    taxonomy?: IssueTaxonomy | null,
): boolean {
    const codeUpper = (parsed?.code || '').trim().toUpperCase();
    const subUpper = (parsed?.params?.sub_code || '').trim().toUpperCase();
    if (
        codeUpper === 'CLS-UNK' ||
        subUpper === 'CLS-UNK' ||
        codeUpper === 'CLS-UNCL' ||
        subUpper === 'CLS-UNCL'
    ) {
        return true;
    }
    const codes = taxonomy?.codes || [];
    if (codes.length > 0) {
        const entry = codes.find((c) => {
            const cUpper = (c.code || '').trim().toUpperCase();
            return cUpper === codeUpper || (subUpper !== '' && cUpper === subUpper);
        });
        if (entry && entry.owner === 'escalation') {
            return true;
        }
    }
    return parsed?.owner === 'escalation';
}

export function subDefectsForCategory(primaryCode: string, isTrack: boolean): SubDefectChoice[] {
    const upper = (primaryCode || '').trim().toUpperCase();
    const out: SubDefectChoice[] = [];
    for (const cat of DOMAIN_DEFECT_CATEGORIES) {
        for (const def of cat.defects) {
            if (def.code === 'EXI-MISS') continue;
            if (def.trackOnly && !isTrack) continue;
            const mapped = def.code === 'CLS-ATTR' ? 'E4' : cat.primaryCode;
            if (mapped === upper) {
                out.push(def);
            }
        }
    }
    return out;
}

export const VANOHUB_CODE_ALIASES: Readonly<Record<string, string>> = Object.freeze({
    'EXI-FP': 'EXI-EXTRA',
    'CLS-WRG': 'CLS-LABEL',
    'POS-SHIFT': 'GEO-POS',
    'DIM-SIZE': 'GEO-SIZE',
    'ROT-YAW': 'GEO-YAW',
    'BND-DRIFT': 'GEO-FIT',
    'ATR-WRG': 'CLS-ATTR',
    'OCC-WRG': 'CLS-ATTR',
    'TRK-BRK': 'TRK-FRAG',
});

export function mapToPrimaryCategory(code: string): string {
    const upper = (code || '').toUpperCase().trim();
    if (/^E[1-6]$/.test(upper)) return upper;
    const mapping: Record<string, string> = {
        'EXI-MISS': 'E1',
        'EXI-EXTRA': 'E1',
        'EXI-EXTR': 'E1',
        'EXI-FP': 'E1',
        'EXI-DUP': 'E1',
        'EXI-DUPL': 'E1',
        'CLS-LABEL': 'E2',
        'CLS-WRG': 'E2',
        'CLS-UNK': 'E2',
        'CLS-UNCL': 'E2',
        'CLS-WRNG': 'E2',
        'CLS-SUB': 'E2',
        'CLS-ATTR': 'E4',
        'ATR-WRG': 'E4',
        'OCC-WRG': 'E4',
        'GEO-POS': 'E3',
        'POS-SHIFT': 'E3',
        'GEO-HDG': 'E3',
        'GEO-HEAD': 'E3',
        'GEO-SIZE': 'E3',
        'DIM-SIZE': 'E3',
        'GEO-GND': 'E3',
        'GEO-YAW': 'E3',
        'ROT-YAW': 'E3',
        'GEO-TILT': 'E3',
        'GEO-FIT': 'E3',
        'BND-DRIFT': 'E3',
        'ATT-MISS': 'E4',
        'ATT-VAL': 'E4',
        'LOG-REL': 'E5',
        'LOG-RULE': 'E5',
        'TRK-IDSW': 'E6',
        'TRK-SWCH': 'E6',
        'TRK-FRAG': 'E6',
        'TRK-BRK': 'E6',
        'TRK-SIZE': 'E6',
        'TRK-SCALE': 'E6',
        'TRK-YAW': 'E6',
        'TRK-JUMP': 'E6',
        'TRK-CLS': 'E6',
        'TRK-ATTR': 'E6',
    };
    if (mapping[upper]) return mapping[upper];
    if (upper.startsWith('EXI-') || upper.startsWith('BDD_MISSED') || upper.startsWith('BDD_DUPLICATE')) return 'E1';
    if (upper.startsWith('CLS-ATTR') || upper.startsWith('ATR-') || upper.startsWith('OCC-') || upper.startsWith('DMS_OCC')) return 'E4';
    if (upper.startsWith('CLS-') || upper.startsWith('BDD_INVALID_TAXONOMY')) return 'E2';
    if (
        upper.startsWith('GEO-') ||
        upper.startsWith('POS-') ||
        upper.startsWith('DIM-') ||
        upper.startsWith('ROT-') ||
        upper.startsWith('BND-') ||
        upper.startsWith('BDD_BOX') ||
        /^DMS_0(?:03|04|05|07|08|10)/.test(upper)
    ) {
        return 'E3';
    }
    if (upper.startsWith('TRK-') || /^DMS_00[126]/.test(upper)) return 'E6';
    return 'E5';
}

const requests: Record<string, Promise<IssueTaxonomy>> = {};

export function clearIssueTaxonomyCache(jobID?: number): void {
    if (typeof jobID === 'number') {
        const suffix = `:${jobID}`;
        for (const k of Object.keys(requests)) {
            if (k === String(jobID) || k.endsWith(suffix)) {
                delete requests[k];
            }
        }
    } else {
        for (const k of Object.keys(requests)) {
            delete requests[k];
        }
    }
}

export function invalidateIssueTaxonomyCache(jobId?: number): void {
    clearIssueTaxonomyCache(jobId);
}

if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
    window.addEventListener('cvat-ext:taxonomy-updated', () => {
        invalidateIssueTaxonomyCache();
    });
}

export function fetchIssueTaxonomy(
    jobID: number,
    userKey?: number | string | null,
): Promise<IssueTaxonomy> {
    const normalizedUserKey = (
        userKey !== undefined && userKey !== null && String(userKey).trim() !== ''
    ) ?
        String(userKey).trim() :
        'default';
    const cacheKey = `${normalizedUserKey}:${jobID}`;
    if (!(cacheKey in requests)) {
        const core = getCore();
        requests[cacheKey] = (core.server.request(`${core.config.backendAPI}/server/issue-taxonomy`, {
            method: 'GET',
            params: { job_id: jobID },
        }) as Promise<{
            data: {
                codes: Array<IssueTaxonomyCode & { target_scope?: string }>;
                can_flag: boolean;
                user_role?: string | null;
                can_flag_defects?: boolean;
                can_resolve?: boolean;
                can_adjudicate_escalation?: boolean;
                can_review_workspace?: boolean;
                can_mutate_annotations?: boolean;
            };
        }>)
            .then((response) => {
                const rawRole = typeof response.data.user_role === 'string' ?
                    response.data.user_role.trim().toLowerCase() :
                    '';
                const validRole: QcRoleType | null = isValidQcRole(rawRole) ? rawRole : null;
                const derived = deriveRoleCapabilities(
                    rawRole === '' ? null : rawRole,
                    {
                        userRole: validRole,
                        canFlag: Boolean(response.data.can_flag),
                        canFlagDefects: response.data.can_flag_defects,
                        canResolve: response.data.can_resolve,
                        canAdjudicateEscalation: response.data.can_adjudicate_escalation,
                        canReviewWorkspace: response.data.can_review_workspace,
                        canMutateAnnotations: response.data.can_mutate_annotations,
                    },
                );

                return {
                    codes: (response.data.codes || []).map((c) => {
                        const codeUpper = (c.code || '').trim().toUpperCase();
                        const inferredScope = (
                            codeUpper === 'EXI-MISS' ||
                            codeUpper === 'CLS-UNK' ||
                            codeUpper === 'CLS-UNCL'
                        ) ?
                            'point_cloud' :
                            (c.category === 'TRK' ? 'track' : 'object');
                        return {
                            ...c,
                            owner: c.owner || (
                                codeUpper === 'CLS-UNK' ?
                                    CLS_UNK_DEFAULT_METADATA.owner :
                                    codeUpper === 'CLS-UNCL' ?
                                        CLS_UNCL_DEFAULT_METADATA.owner :
                                        'annotator'
                            ),
                            targetScope: c.targetScope || c.target_scope || inferredScope,
                        };
                    }),
                    canFlag: derived.canFlag,
                    userRole: derived.userRole,
                    canFlagDefects: derived.canFlagDefects,
                    canResolve: derived.canResolve,
                    canAdjudicateEscalation: derived.canAdjudicateEscalation,
                    canReviewWorkspace: derived.canReviewWorkspace,
                    canMutateAnnotations: derived.canMutateAnnotations,
                };
            })
            .catch(() => {
                delete requests[cacheKey];
                return {
                    codes: [CLS_UNK_DEFAULT_METADATA, CLS_UNCL_DEFAULT_METADATA],
                    userRole: null,
                    canFlag: false,
                    canFlagDefects: false,
                    canResolve: false,
                    canAdjudicateEscalation: false,
                    canReviewWorkspace: false,
                    canMutateAnnotations: false,
                };
            });
    }

    return requests[cacheKey];
}

// Codes a reviewer can pick for an existing object: annotator errors only (pipeline errors are not
// fixed by annotators), no "missing object" (there is no object to click), and track errors only on tracks
export function defectChoicesForObject(
    codes: IssueTaxonomyCode[],
    { isTrack }: { isTrack: boolean },
): DefectChoice[] {
    return codes
        .filter((code) => code.owner === 'annotator')
        .filter((code) => code.code !== 'EXI-MISS')
        .filter((code) => isTrack || code.category !== 'TRK')
        .map((code) => ({
            code: code.code,
            text: code.name.replace(/_/g, ' '),
            severity: code.severity,
            category: code.category,
        }));
}

// Codes a reviewer can pick when right-clicking empty LiDAR point cloud space: missing cuboid only
export function defectChoicesForPointCloud(codes: IssueTaxonomyCode[]): DefectChoice[] {
    return codes
        .filter((code) => code.owner === 'annotator' && code.code === 'EXI-MISS')
        .map((code) => ({
            code: code.code,
            text: code.name.replace(/_/g, ' '),
            severity: code.severity,
            category: code.category,
        }));
}

// Groups choices by category, keeping the order of the taxonomy
export function groupDefectChoices(choices: DefectChoice[]): DefectGroup[] {
    const groups: DefectGroup[] = [];
    for (const choice of choices) {
        const title = CATEGORY_TITLES[choice.category] ?? choice.category;
        let group = groups.find((g) => g.title === title);
        if (!group) {
            group = { title, choices: [] };
            groups.push(group);
        }
        group.choices.push(choice);
    }
    return groups;
}

export function defectIssueMessage(choice: DefectChoice): string {
    return `[${choice.code}] ${choice.text}`;
}

export interface PlainCuboidDefectAction {
    id: string;
    label: string;
    preferredCode: string;
    fallbackCode: string;
    defaultSeverity: 'minor' | 'major' | 'critical';
    trackOnly?: boolean;
    defaultNote: string;
}

export const PLAIN_CUBOID_DEFECT_ACTIONS: PlainCuboidDefectAction[] = [
    {
        id: 'extra_box',
        label: 'Hộp ma / Vẽ thừa',
        preferredCode: 'EXI-EXTRA',
        fallbackCode: 'E1',
        defaultSeverity: 'major',
        defaultNote: 'Hộp ma hoặc vẽ thừa — kiểm tra & xóa trên toàn track',
    },
    {
        id: 'wrong_class',
        label: 'Sai phân lớp',
        preferredCode: 'CLS-LABEL',
        fallbackCode: 'E2',
        defaultSeverity: 'major',
        defaultNote: 'Sai phân lớp đối tượng — kiểm tra & sửa trên toàn track',
    },
    {
        id: 'bad_fit',
        label: 'Sai kích thước / Độ ôm hộp',
        preferredCode: 'GEO-SIZE',
        fallbackCode: 'E3',
        defaultSeverity: 'major',
        defaultNote: 'Sai độ ôm hộp, kích thước hoặc cao độ mặt đất — kiểm tra toàn bộ keyframe',
    },
    {
        id: 'wrong_heading',
        label: 'Ngược / Lệch hướng đầu xe',
        preferredCode: 'GEO-HDG',
        fallbackCode: 'E3',
        defaultSeverity: 'major',
        defaultNote: 'Sai hướng đầu xe / góc quay — kiểm tra toàn bộ keyframe',
    },
    {
        id: 'attr_error',
        label: 'Sai thuộc tính',
        preferredCode: 'CLS-ATTR',
        fallbackCode: 'E4',
        defaultSeverity: 'major',
        defaultNote: 'Sai thuộc tính đối tượng — kiểm tra & sửa trên toàn track',
    },
    {
        id: 'wrong_track',
        label: 'Sai Track / Tráo ID',
        preferredCode: 'TRK-IDSW',
        fallbackCode: 'E6',
        defaultSeverity: 'major',
        trackOnly: true,
        defaultNote: 'Tráo ID, đứt đoạn track hoặc thiếu keyframe — sửa trên toàn track',
    },
];

export function resolveServerDefectCode(
    preferredCode: string,
    fallbackCode: string,
    taxonomy: IssueTaxonomy | null,
): { code: string; severity: 'minor' | 'major' | 'critical' } {
    const pref = preferredCode.trim().toUpperCase();
    const fb = fallbackCode.trim().toUpperCase();
    const codes = taxonomy?.codes || [];
    if (codes.length === 0) {
        return { code: pref, severity: 'major' };
    }
    const exact = codes.find((c) => c.code.trim().toUpperCase() === pref);
    if (exact) {
        const sev = exact.severity === 'minor' || exact.severity === 'critical' ? exact.severity : 'major';
        return { code: exact.code, severity: sev };
    }
    const primary = codes.find((c) => c.code.trim().toUpperCase() === fb);
    if (primary) {
        const sev = primary.severity === 'minor' || primary.severity === 'critical' ? primary.severity : 'major';
        return { code: primary.code, severity: sev };
    }
    const sameCategory = codes.find((c) => (
        mapToPrimaryCategory(c.code) === fb &&
        c.owner !== 'pipeline' &&
        (pref === 'CLS-UNK' || pref === 'CLS-UNCL' || c.owner !== 'escalation')
    ));
    if (sameCategory) {
        const sev = sameCategory.severity === 'minor' || sameCategory.severity === 'critical' ? sameCategory.severity : 'major';
        return { code: sameCategory.code, severity: sev };
    }
    return { code: pref, severity: 'major' };
}

export const PLAIN_TITLES_BY_CODE: Record<string, string> = {
    'EXI-MISS': 'Thiếu đối tượng',
    'EXI-EXTRA': 'Hộp ma / Vẽ thừa',
    'EXI-EXTR': 'Hộp ma / Vẽ thừa',
    'EXI-DUP': 'Hộp trùng lặp / Gộp nhầm',
    'EXI-DUPL': 'Hộp trùng lặp / Gộp nhầm',
    'CLS-LABEL': 'Sai phân lớp',
    'CLS-UNK': 'Đối tượng chưa biết',
    'CLS-UNCL': 'Chưa rõ lớp / thuộc tính',
    'CLS-WRNG': 'Sai phân lớp',
    'CLS-SUB': 'Sai phân lớp',
    'CLS-ATTR': 'Sai thuộc tính',
    'ATT-MISS': 'Thiếu thuộc tính',
    'ATT-VAL': 'Sai thuộc tính',
    'GEO-SIZE': 'Sai kích thước (Dài-Rộng-Cao)',
    'GEO-FIT': 'Độ ôm sát cụm điểm',
    'GEO-POS': 'Lệch tâm hộp (XYZ)',
    'GEO-GND': 'Chạm mặt đất (Z)',
    'GEO-HDG': 'Ngược hướng đầu xe 180°',
    'GEO-HEAD': 'Ngược hướng đầu xe 180°',
    'GEO-YAW': 'Lệch góc hướng (Yaw)',
    'GEO-TILT': 'Nghiêng Pitch / Roll',
    'TRK-IDSW': 'Tráo đổi ID (ID Switch)',
    'TRK-SWCH': 'Tráo đổi ID (ID Switch)',
    'TRK-FRAG': 'Đứt đoạn track',
    'TRK-JUMP': 'Nhảy vị trí / vận tốc',
    'TRK-SIZE': 'Trôi kích thước dọc track',
    'TRK-SCALE': 'Trôi kích thước dọc track',
    'TRK-CLS': 'Đổi phân lớp giữa track',
    'TRK-YAW': 'Lệch góc hướng dọc track',
    'TRK-ATTR': 'Sai thuộc tính dọc track',
    'LOG-REL': 'Va chạm / Xuyên thấu hộp',
    'LOG-RULE': 'Vi phạm quy tắc ngữ cảnh',
    E1: 'Thiếu / Thừa hộp 3D',
    E2: 'Sai phân lớp',
    E3: 'Sai hình học / hướng hộp',
    E4: 'Sai thuộc tính',
    E5: 'Vi phạm quy tắc / xuyên thấu',
    E6: 'Lỗi theo vết / ID',
};

export function plainTitleForIssue(
    parsed: Pick<ParsedIssueMessage, 'code' | 'categoryCode' | 'defectTitle'> & {
        params?: Record<string, string>;
    },
): string {
    const upper = (parsed.code || '').trim().toUpperCase();
    const subUpper = (parsed.params?.sub_code || '').trim().toUpperCase();
    const effectiveCode = subUpper === 'CLS-UNCL' || subUpper === 'EXI-MISS' ? subUpper : upper;

    if (effectiveCode.startsWith('FMT-')) {
        return 'Tạm giữ dữ liệu quy trình';
    }
    if (effectiveCode === 'CLS-UNCL') {
        const aspect = (parsed.params?.unclear_aspect || '').trim().toLowerCase();
        if (aspect === 'class') {
            return 'Chưa rõ phân lớp';
        }
        if (aspect === 'attribute') {
            return 'Chưa rõ thuộc tính';
        }
        return 'Chưa rõ lớp / thuộc tính';
    }
    if (effectiveCode === 'EXI-MISS') {
        const vis = (parsed.params?.visibility || '').trim().toLowerCase();
        if (vis === 'context_image') {
            return 'Thiếu đối tượng (Ảnh ngữ cảnh)';
        }
        if (vis === 'lidar') {
            return 'Thiếu đối tượng (LiDAR)';
        }
        if (vis === 'both') {
            return 'Thiếu đối tượng (Ảnh + LiDAR)';
        }
        return 'Thiếu đối tượng';
    }
    if (PLAIN_TITLES_BY_CODE[effectiveCode]) {
        return PLAIN_TITLES_BY_CODE[effectiveCode];
    }
    const catUpper = (parsed.categoryCode || '').trim().toUpperCase();
    if (PLAIN_TITLES_BY_CODE[catUpper]) {
        return PLAIN_TITLES_BY_CODE[catUpper];
    }
    return parsed.defectTitle || 'Lỗi gán nhãn';
}

export type IssueCategoryType = 'prelabel' | 'human_qc';
export type IssueSourceType = 'preqc' | 'preqc_external' | 'auto' | 'manual' | 'clarification';

export interface IssueCategoryInfo {
    category: IssueCategoryType;
    source: IssueSourceType;
    defect_code?: string;
    ref_key?: string;
    cited_precedent_id?: number | null;
    cited_precedent_code?: string;
    cited_precedent_decision?: string;
    cited_precedent_rule?: string;
    precedent_match_status?: string;
    is_dismissed_fp: boolean;
    dismissed_by_id?: number | null;
    dismissed_by?: string | null;
    dismiss_reason?: string;
    dismissed_at?: string | null;
    root_cause?: string;
}

export function getIssueCategoryInfo(
    issue: any,
    rosterCategories?: Record<string, IssueCategoryInfo> | null,
): IssueCategoryInfo {
    if (issue && typeof issue === 'object' && issue.__qcCategoryMeta) {
        return issue.__qcCategoryMeta as IssueCategoryInfo;
    }

    const idKey = issue && typeof issue.id === 'number' ? String(issue.id) : null;
    if (idKey && rosterCategories && rosterCategories[idKey]) {
        return rosterCategories[idKey];
    }

    if (issue && typeof issue === 'object' && (issue.issue_category === 'prelabel' || issue.issue_category === 'human_qc')) {
        return {
            category: issue.issue_category,
            source: issue.issue_source || (issue.issue_category === 'prelabel' ? 'preqc' : 'manual'),
            defect_code: issue.defect_code || '',
            ref_key: issue.ref_key || '',
            is_dismissed_fp: Boolean(issue.is_dismissed_fp),
            dismissed_by_id: issue.dismissed_by_id ?? null,
            dismissed_by: issue.dismissed_by ?? null,
            dismiss_reason: issue.dismiss_reason ?? '',
            dismissed_at: issue.dismissed_at ?? null,
        };
    }

    const firstMsg = issue?.comments?.[0]?.message || '';
    const parsed = parseIssueComment(firstMsg);
    const ref = (parsed.ref || '').trim();
    const codeUpper = (parsed.code || '').trim().toUpperCase();

    let category: IssueCategoryType = 'human_qc';
    let source: IssueSourceType = 'manual';
    if (ref.startsWith('preqc_external:')) {
        category = 'prelabel';
        source = 'preqc_external';
    } else if (ref.startsWith('preqc:')) {
        category = 'prelabel';
        source = 'preqc';
    } else if (ref.startsWith('auto:')) {
        category = 'prelabel';
        source = 'auto';
    } else if (ref && parsed.params?.tool) {
        category = 'prelabel';
        source = 'preqc_external';
    } else if (codeUpper === 'CLS-UNK' || codeUpper === 'CLS-UNCL') {
        category = 'human_qc';
        source = 'clarification';
    }

    const fpFromComments = getPrelabelFpDismissalFromComments({
        resolved: Boolean(issue?.resolved),
        comments: Array.isArray(issue?.comments) ? issue.comments : [],
    });

    return {
        category: fpFromComments.isDismissedFp ? 'prelabel' : category,
        source,
        defect_code: codeUpper,
        ref_key: ref,
        is_dismissed_fp: fpFromComments.isDismissedFp,
        dismissed_by_id: null,
        dismissed_by: fpFromComments.dismissedBy,
        dismiss_reason: fpFromComments.reason,
        dismissed_at: null,
    };
}

export type PipelineStepType =
    | 'pre_qc'
    | 'annotator'
    | 'l1_qc'
    | 'l2_qc'
    | 'dept_head'
    | 'completed';

export type JobWorkStateType = 'new' | 'in progress' | 'rejected' | 'completed';

export interface JobRosterData {
    job_id: number;
    task_id?: number | null;
    stage?: string;
    state?: string;
    work_state?: JobWorkStateType;
    assignee_id?: number | null;
    roster: {
        annotator_id?: number | null;
        l1_qc_id?: number | null;
        l2_qc_id?: number | null;
        dept_head_id?: number | null;
    };
    effective_roster: {
        annotator_id?: number | null;
        l1_qc_id?: number | null;
        l2_qc_id?: number | null;
        dept_head_id?: number | null;
    };
    usernames?: Record<string, string>;
    user_role?: QcRoleType | null;
    pipeline_step: PipelineStepType;
    rejection_note?: {
        note: string;
        author: string;
        timestamp: string;
        from_step: string;
    } | null;
    rework_count?: number;
    max_rework_count?: number;
    can_request_rework?: boolean;
    can_manage_roster?: boolean;
    can_manage_senior_roster?: boolean;
    can_reopen_dismissed_fp?: boolean;
    can_flag_defects?: boolean;
    can_resolve?: boolean;
    can_adjudicate_escalation?: boolean;
    can_review_workspace?: boolean;
    can_mutate_annotations?: boolean;
    can_execute_tools?: boolean;
    can_manage_integrations?: boolean;
    capabilities?: Record<string, any>;
    candidate_users?: Array<{ id: number; username: string }>;
    issue_categories?: Record<string, IssueCategoryInfo>;
    qc_round_status?: QcSamplingStatus | null;
}

export async function fetchJobRoster(jobID: number): Promise<JobRosterData | null> {
    const core = getCore();
    try {
        const response = await core.server.request(`${core.config.backendAPI}/jobs/${jobID}/qc-roster`, {
            method: 'GET',
        }) as { data: JobRosterData };
        return response.data;
    } catch {
        return null;
    }
}

export async function saveJobRoster(
    jobID: number,
    slots: {
        annotator_id?: number | null;
        l1_qc_id?: number | null;
        l2_qc_id?: number | null;
        dept_head_id?: number | null;
        apply_to_task?: boolean;
        reset?: boolean;
    },
): Promise<JobRosterData> {
    const core = getCore();
    const response = await core.server.request(`${core.config.backendAPI}/jobs/${jobID}/qc-roster`, {
        method: 'POST',
        data: slots,
    }) as { data: JobRosterData };
    return response.data;
}

export type QcRoundPolicy = 'warn' | 'block' | 'off';

export const DEFAULT_ANNOTATOR_CUBOID_RATE = 1.00;
export const DEFAULT_QC_ROUND_RATES: readonly number[] = [1.00, 1.00, 1.00];
export const DEFAULT_L2_QC_ROUND_RATES: readonly number[] = [1.00, 1.00];
export const DEFAULT_L2_QC_JOB_SAMPLE_RATE = 0.50;
export const DEFAULT_DEPT_HEAD_CUBOID_RATE = 1.00;

export function normalizeStageCuboidRate(raw?: number | string | null, fallback = 1.00): number {
    if (raw === null || raw === undefined || raw === '') {
        return fallback;
    }
    const num = Number(raw);
    if (!Number.isFinite(num) || num < 0) {
        return fallback;
    }
    const fraction = num > 1.0 ? num / 100.0 : num;
    return Math.round(Math.min(1.0, Math.max(0.0, fraction)) * 10000) / 10000;
}

export function normalizeQcRoundPolicy(policy?: string | null): QcRoundPolicy {
    if (typeof policy === 'string') {
        const cleaned = policy.trim().toLowerCase();
        if (cleaned === 'warn' || cleaned === 'block' || cleaned === 'off') {
            return cleaned;
        }
    }
    return 'warn';
}

export function normalizeQcRoundRates(raw?: readonly number[] | string | null): number[] {
    let items: unknown[] = [];
    if (Array.isArray(raw)) {
        items = raw;
    } else if (typeof raw === 'string') {
        items = raw.split(',').map((s) => s.trim()).filter(Boolean);
    }

    const parsed: number[] = [];
    for (const entry of items) {
        const num = Number(entry);
        if (!Number.isFinite(num) || num <= 0) continue;
        const fraction = num > 1.0 ? num / 100.0 : num;
        const clamped = Math.min(1.0, Math.max(0.01, fraction));
        parsed.push(Math.round(clamped * 10000) / 10000);
    }

    return parsed.length > 0 ? parsed : [...DEFAULT_QC_ROUND_RATES];
}

export function normalizeL2QcRoundRates(raw?: readonly number[] | string | null): number[] {
    let items: unknown[] = [];
    if (Array.isArray(raw)) {
        items = raw;
    } else if (typeof raw === 'string') {
        items = raw.split(',').map((s) => s.trim()).filter(Boolean);
    }

    const parsed: number[] = [];
    for (const entry of items) {
        const num = Number(entry);
        if (!Number.isFinite(num) || num <= 0) continue;
        const fraction = num > 1.0 ? num / 100.0 : num;
        const clamped = Math.min(1.0, Math.max(0.01, fraction));
        parsed.push(Math.round(clamped * 10000) / 10000);
    }

    return parsed.length > 0 ? parsed : [...DEFAULT_L2_QC_ROUND_RATES];
}

export function normalizeQcJobSampleRate(raw?: number | string | null): number {
    if (raw === null || raw === undefined || raw === '') {
        return DEFAULT_L2_QC_JOB_SAMPLE_RATE;
    }
    const num = Number(raw);
    if (!Number.isFinite(num) || num < 0) {
        return DEFAULT_L2_QC_JOB_SAMPLE_RATE;
    }
    const fraction = num > 1.0 ? num / 100.0 : num;
    return Math.round(Math.min(1.0, Math.max(0.0, fraction)) * 10000) / 10000;
}

export interface RoundCuboidTarget {
    reviewRound: number;
    policy: QcRoundPolicy;
    rates: number[];
    targetRate: number;
    targetPct: number;
    totalCuboids: number;
    requiredCuboids: number;
    cuboidPoolScope: 'prelabeled' | 'all_cuboids';
    enabled: boolean;
}

export function computeRoundCuboidTarget(
    reviewRound: number,
    rates?: number[],
    totalCuboids = 0,
    policy?: string,
): RoundCuboidTarget {
    const normalizedRound = Math.max(1, Math.floor(Number(reviewRound) || 1));
    const normalizedRates = normalizeQcRoundRates(rates);
    const normalizedPolicy = normalizeQcRoundPolicy(policy);
    const idx = Math.min(normalizedRound - 1, normalizedRates.length - 1);
    const targetRate = normalizedRates[idx];
    const targetPct = Math.round(targetRate * 10000) / 100;
    const safeTotal = Math.max(0, Math.floor(Number(totalCuboids) || 0));
    const enabled = normalizedPolicy !== 'off';
    const requiredCuboids = enabled && safeTotal > 0 ? Math.ceil(safeTotal * targetRate) : 0;
    const cuboidPoolScope: 'prelabeled' | 'all_cuboids' = (
        normalizedRound === 1 && targetRate < 1.0 ? 'prelabeled' : 'all_cuboids'
    );

    return {
        reviewRound: normalizedRound,
        policy: normalizedPolicy,
        rates: normalizedRates,
        targetRate,
        targetPct,
        totalCuboids: safeTotal,
        requiredCuboids,
        cuboidPoolScope,
        enabled,
    };
}

export interface FaultyTrackCheckStatus {
    track_id: number;
    label?: string;
    total_frames: number;
    checked_frames: number;
    missing_frames: number[];
    complete: boolean;
}

export interface QcSamplingStatus {
    job_id: number | null;
    dimension: string;
    policy: string;
    qc_tier?: 'annotator' | 'l1_qc' | 'l2_qc' | 'dept_head';
    review_round: number;
    total_frames: number;
    required_frames: number;
    target_sample_frames: number[];
    inspected_frames: number;
    inspected_sample_frames?: number;
    inspected_frame_numbers: number[];
    defective_sampled_frames: number;
    sample_defect_rate: number;
    max_defective_sample_rate: number;
    min_dwell_ms: number;
    rework_count?: number;
    max_rework_count?: number;
    can_request_rework?: boolean;
    rework_recommended: boolean;
    lot_rejected: boolean;
    passed: boolean;
    cuboid_pool_scope?: 'prelabeled' | 'all_cuboids';
    round_rates?: number[];
    l1_round_rates?: number[];
    l2_round_rates?: number[];
    l2_job_sample_rate?: number;
    l2_job_sampled?: boolean;
    l2_required?: boolean;
    task_l2_sampled_jobs?: number;
    task_total_jobs?: number;
    target_cuboid_rate?: number;
    annotator_cuboid_rate?: number;
    annotator_required_cuboids?: number;
    annotator_threshold_met?: boolean;
    dept_head_cuboid_rate?: number;
    total_cuboids?: number;
    required_cuboids?: number;
    inspected_cuboids?: number;
    inspected_cuboid_rate?: number;
    threshold_met?: boolean;
    warning_active?: boolean;
    annotator_inspected_cuboids?: number;
    annotator_coverage_pct?: number;
    faulty_track_checks?: FaultyTrackCheckStatus[];
    faulty_track_frames_complete?: boolean;
    frame_threshold_met?: boolean;
    require_all_track_frames?: boolean;
    require_all_job_frames?: boolean;
    l1_configurable?: boolean;
    uninspected_target_cuboids?: Array<{
        key: string;
        kind: 'track' | 'shape';
        object_id: number;
        frame: number;
        label?: string;
    }>;
}

export async function fetchQcSamplingStatus(jobID: number): Promise<QcSamplingStatus | null> {
    const core = getCore();
    try {
        const response = await core.server.request(`${core.config.backendAPI}/jobs/${jobID}/qc-sampling-status`, {
            method: 'GET',
        }) as { data: QcSamplingStatus };
        return response?.data ?? null;
    } catch {
        return null;
    }
}

export interface JobDefectThresholds {
    annotator_cuboid_rate?: number;
    annotator_policy?: QcRoundPolicy;
    annotator_require_all_track_frames?: boolean;
    qc_round_cuboid_rates?: number[];
    l1_qc_policy?: QcRoundPolicy | null;
    l1_qc_require_all_track_frames?: boolean;
    l1_qc_require_all_job_frames?: boolean;
    l2_qc_round_cuboid_rates?: number[];
    l2_qc_job_sample_rate?: number;
    l2_qc_policy?: QcRoundPolicy | null;
    dept_head_cuboid_rate?: number;
    dept_head_policy?: QcRoundPolicy | null;
    qc_round_policy?: QcRoundPolicy;
    qc_min_dwell_ms?: number;
    max_rework_count?: number;
    l1_configurable?: boolean;
    [key: string]: any;
}

export async function fetchJobDefectThresholds(jobID: number): Promise<JobDefectThresholds | null> {
    const core = getCore();
    try {
        const response = await core.server.request(
            `${core.config.backendAPI}/jobs/${jobID}/defect-matrix/thresholds`,
            { method: 'GET' },
        ) as { data: { thresholds?: JobDefectThresholds; l1_configurable?: boolean } & JobDefectThresholds };
        if (!response?.data) return null;
        if (response.data.thresholds && typeof response.data.thresholds === 'object') {
            return {
                ...response.data.thresholds,
                l1_configurable: response.data.l1_configurable ?? response.data.thresholds.l1_configurable,
            };
        }
        return response.data;
    } catch {
        return null;
    }
}

export async function saveJobDefectThresholds(
    jobID: number,
    payload: {
        annotator_cuboid_rate?: number;
        qc_round_cuboid_rates?: number[];
        l2_qc_round_cuboid_rates?: number[];
        l2_qc_job_sample_rate?: number;
        dept_head_cuboid_rate?: number;
        qc_round_policy?: QcRoundPolicy;
        qc_min_dwell_ms?: number;
        apply_to_task?: boolean;
    },
): Promise<JobDefectThresholds> {
    const core = getCore();
    const response = await core.server.request(
        `${core.config.backendAPI}/jobs/${jobID}/defect-matrix/thresholds`,
        {
            method: 'PUT',
            data: payload,
        },
    ) as { data: { thresholds?: JobDefectThresholds } & JobDefectThresholds };
    if (response?.data?.thresholds && typeof response.data.thresholds === 'object') {
        return response.data.thresholds;
    }
    return response.data;
}

export function formatIssueFrameLabel(input: {
    frameNumber: number;
    frameStart?: number | null;
    frameEnd?: number | null;
}): string {
    if (input.frameStart != null && input.frameEnd != null) {
        if (input.frameStart === input.frameEnd) return `Frame #${input.frameStart}`;
        return `Frame #${input.frameStart}–${input.frameEnd} (tại #${input.frameNumber})`;
    }
    return `Frame #${input.frameNumber}`;
}

export function formatIssueObjectLabel(input: {
    trackId?: number | null;
    shapeId?: number | null;
}): string | null {
    if (input.trackId != null) return `Track #${input.trackId}`;
    if (input.shapeId != null) return `Shape #${input.shapeId}`;
    return null;
}

export function formatRulingAttributes(attrs: Record<string, unknown> | null | undefined): string {
    if (!attrs) return '';
    return Object.entries(attrs)
        .map(([k, v]) => `${k}=${v == null ? '' : String(v)}`)
        .join('\n');
}

export function parseRulingAttributes(raw: string): {
    valid: boolean;
    error: string | null;
    value: Record<string, string | number | boolean | null>;
} {
    const result: Record<string, string | number | boolean | null> = {};
    const lines = (raw || '')
        .split('\n')
        .map((line) => line.trim())
        .filter(Boolean);

    if (lines.length > 32) {
        return { valid: false, error: 'Tối đa 32 thuộc tính phán quyết.', value: {} };
    }

    for (const line of lines) {
        const eqIdx = line.indexOf('=');
        if (eqIdx <= 0) {
            return { valid: false, error: `Mỗi dòng phải theo định dạng key=value (lỗi ở "${line}").`, value: {} };
        }
        const key = line.slice(0, eqIdx).trim();
        const rawVal = line.slice(eqIdx + 1).trim();
        if (!key || key.length > 64) {
            return { valid: false, error: `Tên thuộc tính không hợp lệ ("${key}").`, value: {} };
        }
        if (rawVal.length > 255) {
            return { valid: false, error: `Giá trị thuộc tính "${key}" tối đa 255 ký tự.`, value: {} };
        }
        if (rawVal === '') {
            result[key] = null;
        } else if (rawVal === 'true') {
            result[key] = true;
        } else if (rawVal === 'false') {
            result[key] = false;
        } else if (/^-?\d+(?:\.\d+)?$/.test(rawVal) && Number.isFinite(Number(rawVal))) {
            result[key] = Number(rawVal);
        } else {
            result[key] = rawVal;
        }
    }

    return { valid: true, error: null, value: result };
}
