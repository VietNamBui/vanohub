// Copyright (C) CVAT.ai Corporation
//
// SPDX-License-Identifier: MIT

import {
    Issue,
    ObjectState,
    ObjectType,
    ShapeType,
} from 'cvat-core-wrapper';
import {
    getIssueShapeServerID,
    getIssueTrackServerID,
} from '../utils/issue-track';
import {
    ADDRESSED_MARKER,
    getIssueDisputeInfo,
    getIssueStatus,
    isIssueReopened,
    IssueStatus,
    NOT_AN_ISSUE_MARKER,
    PRELABEL_FP_MARKER,
    QC_FIXED_MARKER,
    REOPENED_MARKER,
} from '../utils/issue-resolution';
import {
    computeRoundCuboidTarget,
    DEFAULT_ANNOTATOR_CUBOID_RATE,
    DEFAULT_DEPT_HEAD_CUBOID_RATE,
    derivePipelineStepPermissions,
    FaultyTrackCheckStatus,
    formatSeverityLabel,
    isEscalationIssue,
    isIssueAdjudicatedRuling,
    IssueCategoryInfo,
    IssueTaxonomy,
    JobRosterData,
    JobWorkStateType,
    normalizeQcRole,
    normalizeQcRoundPolicy,
    normalizeStageCuboidRate,
    ParsedIssueMessage,
    parseIssueComment,
    parseRulingFromComments,
    PipelineStepType,
    plainTitleForIssue,
    QcRoleType,
    QcRoundPolicy,
    QcSamplingStatus,
} from '../utils/issue-taxonomy';
import { CuboidSampleTarget } from '../utils/qc-cuboid-inspector';

export { formatSeverityLabel };

export type QcRole = QcRoleType;

export interface PipelineStatusPayload extends JobRosterData {
    review_round?: number;
    pipeline_step: PipelineStepType;
    work_state?: JobWorkStateType;
    issue_categories?: Record<string, IssueCategoryInfo>;
}

export interface SamplingStatusPayload extends QcSamplingStatus {
    annotator_inspected_cuboids?: number;
    annotator_coverage_pct?: number;
    uninspected_target_cuboids?: CuboidSampleTarget[];
}

export interface SamplingDerivedMetrics {
    qcTier: 'annotator' | 'l1_qc' | 'l2_qc' | 'dept_head';
    reviewRound: number;
    policy: QcRoundPolicy;
    l1Configurable: boolean;
    totalCuboids: number;
    requiredCuboids: number;
    inspectedCuboids: number;
    targetRate: number;
    inspectedRate: number;
    cuboidPoolScope: 'prelabeled' | 'all_cuboids';
    thresholdMet: boolean;
    frameThresholdMet: boolean;
    totalFrames: number;
    requiredFrames: number;
    inspectedFrames: number;
    requireAllTrackFrames: boolean;
    requireAllJobFrames: boolean;
    l2JobSampleRate: number;
    l2JobSampled: boolean;
    l2Required: boolean;
    annotatorTargetRate: number;
    annotatorRequiredCuboids: number;
    annotatorThresholdMet: boolean;
    deptHeadTargetRate: number;
    annotatorInspectedCuboids: number;
    annotatorCoveragePct: number;
    uninspectedTargets: CuboidSampleTarget[];
    sampleFrames: number[];
    uninspectedSampleFrames: number[];
    faultyTrackChecks: FaultyTrackCheckStatus[];
    faultyTrackFramesComplete: boolean;
    incompleteFaultyTrackFramesCount: number;
    reworkCount: number;
    maxReworkCount: number;
    canRequestRework: boolean;
}

export type ReviewerQuickFilter = 'all' | 'addressed' | 'open' | 'escalations' | 'closed';

export interface RoleBadgeMeta {
    role: QcRole | null;
    badgeText: string;
    shortLabel: string;
    color: string;
}

export interface AnnotatorActionableCounts {
    openDefectsToFix: number;
    rulingsToApply: number;
    pendingEscalations: number;
    totalActionableBlockers: number;
}

export interface AdjudicationQueueCounts {
    unknowns: number;
    unclear: number;
    disputes: number;
    total: number;
}

export function getRoleBadgeMeta(role?: QcRole | string | null): RoleBadgeMeta {
    const raw = (role || '').trim().toLowerCase();
    const canonical = raw === 'team_lead' ? 'l1_qc' : normalizeQcRole(raw);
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

export const getRoleDisplayMeta = getRoleBadgeMeta;

export function getPipelineLabel(step: string): string {
    switch (step) {
        case 'pre_qc': return 'Tiền QC';
        case 'annotator':
        case 'anno': return 'Annotator';
        case 'l1_qc':
        case 'qc1':
        case 'qc_lv1':
        case 'team_lead': return 'QC Lv1';
        case 'l2_qc':
        case 'qc2':
        case 'qc_lv2': return 'QC Lv2';
        case 'dept_head':
        case 'pm':
        case 'project_manager': return 'PM';
        case 'completed': return 'Hoàn tất';
        default: return step;
    }
}

export function getPipelineColor(step: string): string {
    switch (step) {
        case 'pre_qc': return 'cyan';
        case 'annotator': return 'blue';
        case 'l1_qc':
        case 'team_lead': return 'orange';
        case 'l2_qc': return 'purple';
        case 'dept_head': return 'gold';
        case 'completed': return 'green';
        default: return 'default';
    }
}

export function getWorkStateLabel(ws: string): string {
    switch (ws) {
        case 'new': return 'Chưa bắt đầu';
        case 'in progress': return 'Đang làm';
        case 'rejected': return 'Làm lại';
        case 'completed': return 'Hoàn tất';
        default: return ws || 'Chưa bắt đầu';
    }
}

export function getWorkStateColor(ws: string): string {
    switch (ws) {
        case 'new': return 'default';
        case 'in progress': return 'processing';
        case 'rejected': return 'error';
        case 'completed': return 'success';
        default: return 'default';
    }
}

export function getIssueSourceLabel(source: string): string {
    switch (source) {
        case 'preqc': return 'Quy tắc Tiền QC';
        case 'preqc_external': return 'Tiền QC ngoài';
        case 'auto': return 'Tự động kiểm tra';
        case 'clarification': return 'Gán nhãn hỏi lại';
        default: return 'QC thủ công';
    }
}

export function findIssueCuboidState(states: ObjectState[], position?: number[]): ObjectState | null {
    if (!position || position.length < 3) {
        return null;
    }
    const trackServerID = getIssueTrackServerID(position);
    if (trackServerID !== null) {
        return states.find((state) => (
            state.objectType === ObjectType.TRACK && state.serverID === trackServerID
        )) ?? null;
    }

    const shapeServerID = getIssueShapeServerID(position);
    if (shapeServerID !== null) {
        return states.find((state) => (
            state.objectType === ObjectType.SHAPE && state.serverID === shapeServerID
        )) ?? null;
    }

    if (position.length >= 9 && position[6] === 0 && position[7] === 0 && position[8] === 0) {
        return null;
    }

    let best: { state: ObjectState; distance: number } | null = null;
    for (const state of states) {
        const points = state.points as number[] | undefined;
        if (state.shapeType !== ShapeType.CUBOID || !Array.isArray(points) || points.length < 9) continue;
        const distance = Math.hypot(points[0] - position[0], points[1] - position[1], points[2] - position[2]);
        if (distance <= Math.max(points[6], points[7], points[8]) && (!best || distance < best.distance)) {
            best = { state, distance };
        }
    }
    return best ? best.state : null;
}

export function hasIssueBoundCuboid(
    issue: Pick<Issue, 'position' | 'comments'>,
    boundState?: ObjectState | null,
    parsed?: ParsedIssueMessage,
): boolean {
    if (boundState) return true;
    if (getIssueTrackServerID(issue.position) !== null) return true;
    if (getIssueShapeServerID(issue.position) !== null) return true;
    const p = parsed ?? parseIssueComment(issue.comments?.[0]?.message || '');
    const tid = Number(p.params?.tid ?? p.params?.track_id);
    const sid = Number(p.params?.sid ?? p.params?.shape_id);
    return (Number.isFinite(tid) && tid > 0) || (Number.isFinite(sid) && sid > 0);
}

export function describeIssueScope(
    issue: Issue,
    boundState: ObjectState | null,
    parsed: ParsedIssueMessage,
): { targetText: string; scopeText: string } {
    const fallbackCls = parsed.params.class || parsed.params.actual_class || '';
    const trackServerID = getIssueTrackServerID(issue.position);
    if (trackServerID !== null) {
        if (boundState) {
            const cls = boundState.label?.name || fallbackCls || 'Đối tượng';
            return {
                targetText: `Track #${trackServerID} (#${boundState.clientID} ${cls})`,
                scopeText: `Frame F${issue.frame} (Toàn track)`,
            };
        }
        return {
            targetText: `Track #${trackServerID}${fallbackCls ? ` (${fallbackCls})` : ''}`,
            scopeText: `Frame F${issue.frame} (Toàn track)`,
        };
    }

    const shapeServerID = getIssueShapeServerID(issue.position);
    if (shapeServerID !== null) {
        const cls = boundState?.label?.name || fallbackCls || 'Đối tượng';
        const prefix = boundState ? `#${boundState.clientID} ` : '';
        return {
            targetText: `Hộp #${shapeServerID} (${prefix}${cls})`,
            scopeText: `Frame F${issue.frame}`,
        };
    }

    if (isEscalationIssue(parsed)) {
        const isUnclearPin = (
            parsed.code === 'CLS-UNCL' ||
            (parsed.params.sub_code || '').trim().toUpperCase() === 'CLS-UNCL'
        );
        return {
            targetText: isUnclearPin ? 'Ghim chưa rõ' : 'Ghim đối tượng lạ',
            scopeText: `Mọi frame hiển thị (từ F${issue.frame})`,
        };
    }

    const expCls = parsed.params.expected_class;
    return {
        targetText: expCls ? `Thiếu ${expCls}` : 'Ghim thiếu đối tượng',
        scopeText: `Mọi frame hiển thị (từ F${issue.frame})`,
    };
}

export function toPosition16(raw?: number[]): number[] {
    const out = new Array<number>(16).fill(0);
    if (!Array.isArray(raw)) return out;
    const limit = Math.min(9, raw.length);
    for (let i = 0; i < limit; i++) {
        const v = Number(raw[i]);
        out[i] = Number.isFinite(v) ? v : 0;
    }
    return out;
}

export function formatVisibilityPill(visRaw?: string): string | null {
    const v = (visRaw || '').trim().toLowerCase();
    if (v === 'context_image') return 'Ảnh ngữ cảnh';
    if (v === 'lidar') return 'LiDAR';
    if (v === 'both') return 'Ảnh + LiDAR';
    return null;
}

export function formatUnclearAspectPill(aspectRaw?: string): string | null {
    const a = (aspectRaw || '').trim().toLowerCase();
    if (a === 'class') return 'Chưa rõ: Phân lớp';
    if (a === 'attribute') return 'Chưa rõ: Thuộc tính';
    if (a === 'both') return 'Chưa rõ: Lớp + Thuộc tính';
    return null;
}

function stripInlineProtocolTags(text: string): string {
    return (text || '')
        .replace(/\[(?:PARAMS|FRAMES|REF):[^\]]*\]/gi, '')
        .replace(/\[(?:CONSENSUS|CUSTOMER)\]/gi, '')
        .replace(/\s{2,}/g, ' ')
        .trim();
}

export function formatFollowUpComment(raw: string): string {
    const trimmed = stripInlineProtocolTags(raw || '');
    const ruling = parseRulingFromComments(raw || '');
    if (ruling) {
        return ruling.rulingNote ?
            `Phán quyết → ${ruling.rulingLabel}: ${stripInlineProtocolTags(ruling.rulingNote)}` :
            `Phán quyết → Đặt nhãn "${ruling.rulingLabel}"`;
    }
    if (trimmed.startsWith(ADDRESSED_MARKER)) {
        const rest = stripInlineProtocolTags(trimmed.slice(ADDRESSED_MARKER.length));
        const disputeMatch = /^(?:\[?DISPUTE\]?|Khiếu nại):?\s*(.*)$/i.exec(rest);
        if (disputeMatch) {
            return disputeMatch[1].trim() ? `Khiếu nại: ${disputeMatch[1].trim()}` : 'Gán nhãn khiếu nại';
        }
        return rest ? `Đã báo sửa: ${rest}` : 'Đã kiểm tra & sửa toàn track';
    }
    if (trimmed.startsWith(REOPENED_MARKER)) {
        const rest = stripInlineProtocolTags(trimmed.slice(REOPENED_MARKER.length));
        return rest ? `Mở lại: ${rest}` : 'QC mở lại lỗi';
    }
    if (trimmed.startsWith('[RESOLVED]')) {
        const rest = stripInlineProtocolTags(trimmed.slice('[RESOLVED]'.length));
        return rest ? `Chấp nhận: ${rest}` : 'QC chấp nhận';
    }
    if (trimmed.startsWith(QC_FIXED_MARKER)) {
        const rest = stripInlineProtocolTags(trimmed.slice(QC_FIXED_MARKER.length));
        return rest ? `QC tự sửa: ${rest}` : 'QC trực tiếp sửa';
    }
    if (trimmed.startsWith(NOT_AN_ISSUE_MARKER)) {
        const rest = stripInlineProtocolTags(trimmed.slice(NOT_AN_ISSUE_MARKER.length));
        return rest ? `Bác bỏ: ${rest}` : 'Bác bỏ (không phải lỗi)';
    }
    if (trimmed.startsWith(PRELABEL_FP_MARKER)) {
        const rest = stripInlineProtocolTags(trimmed.slice(PRELABEL_FP_MARKER.length));
        return rest ? `Bác bỏ lỗi tiền nhãn: ${rest}` : 'Bác bỏ báo nhầm từ tiền nhãn';
    }
    if (trimmed.startsWith('[UNCLEAR]')) {
        const rest = stripInlineProtocolTags(trimmed.slice('[UNCLEAR]'.length));
        return rest ? `Chuyển cấp: ${rest}` : 'Đã chuyển cấp QC';
    }
    return trimmed;
}

export function issueSortRank(issue: Issue): number {
    if (isIssueAdjudicatedRuling(issue)) {
        return 0;
    }
    const st = getIssueStatus(issue);
    if (st === IssueStatus.OPEN || st === IssueStatus.UNCLEAR) {
        return isIssueReopened(issue) ? 0 : 1;
    }
    if (st === IssueStatus.ADDRESSED) return 2;
    return 3;
}

export function computeSamplingDerivedMetrics(
    samplingStatus: SamplingStatusPayload | null,
    localInspectedKeys: ReadonlySet<string> = new Set(),
    localInspectedFrames: ReadonlySet<number> = new Set(),
    userRole?: QcRole | null,
    liveTotalCuboidsFallback = 0,
): SamplingDerivedMetrics | null {
    if (!samplingStatus && liveTotalCuboidsFallback <= 0) {
        return null;
    }
    const reviewRound = Math.max(1, samplingStatus?.review_round || 1);
    const l1Configurable = Boolean(samplingStatus?.l1_configurable);
    const rawTier = samplingStatus?.qc_tier;
    const qcTier: 'annotator' | 'l1_qc' | 'l2_qc' | 'dept_head' = (
        rawTier === 'annotator' || rawTier === 'l1_qc' || rawTier === 'l2_qc' || rawTier === 'dept_head'
    ) ?
        rawTier :
        (userRole === 'annotator' ? 'annotator' :
            userRole === 'l2_qc' ? 'l2_qc' :
                userRole === 'dept_head' ? 'dept_head' : 'l1_qc');
    const rawPolicy = normalizeQcRoundPolicy(samplingStatus?.policy);
    const forceL1Block = rawPolicy !== 'off' && !l1Configurable && (qcTier === 'annotator' || qcTier === 'l1_qc');
    const policy: QcRoundPolicy = forceL1Block ? 'block' : rawPolicy;
    const baseTotal = samplingStatus?.total_cuboids ?? liveTotalCuboidsFallback;
    const fallback = computeRoundCuboidTarget(
        reviewRound,
        samplingStatus?.round_rates,
        baseTotal,
        policy,
    );

    const totalCuboids = samplingStatus?.total_cuboids ?? fallback.totalCuboids;
    const annotatorTargetRate = !l1Configurable ? 1.0 : normalizeStageCuboidRate(
        samplingStatus?.annotator_cuboid_rate,
        DEFAULT_ANNOTATOR_CUBOID_RATE,
    );
    const deptHeadTargetRate = normalizeStageCuboidRate(
        samplingStatus?.dept_head_cuboid_rate,
        DEFAULT_DEPT_HEAD_CUBOID_RATE,
    );
    const requiredCuboids = policy === 'off' ?
        0 :
        (forceL1Block ?
            totalCuboids :
            (samplingStatus?.required_cuboids ?? (
                qcTier === 'annotator' ?
                    (totalCuboids === 0 || annotatorTargetRate <= 0 ?
                        0 : Math.min(totalCuboids, Math.max(1, Math.ceil(totalCuboids * annotatorTargetRate)))) :
                    qcTier === 'dept_head' ?
                        (totalCuboids === 0 || deptHeadTargetRate <= 0 ?
                            0 : Math.min(totalCuboids, Math.max(1, Math.ceil(totalCuboids * deptHeadTargetRate)))) :
                        fallback.requiredCuboids
            )));
    const serverInspected = samplingStatus?.inspected_cuboids ?? 0;
    const isAnnotatorTier = qcTier === 'annotator' && userRole === 'annotator';
    const isReviewerTier = Boolean(userRole && userRole !== 'annotator' && qcTier !== 'annotator');
    const inspectedCuboids = (isAnnotatorTier || isReviewerTier) ?
        Math.min(Math.max(totalCuboids, serverInspected), Math.max(serverInspected, localInspectedKeys.size)) :
        serverInspected;
    const targetRate = forceL1Block ?
        1.0 :
        (samplingStatus?.target_cuboid_rate ?? (
            qcTier === 'annotator' ? annotatorTargetRate :
                qcTier === 'dept_head' ? deptHeadTargetRate :
                    fallback.targetRate
        ));
    const inspectedRate = samplingStatus?.inspected_cuboid_rate !== undefined && inspectedCuboids === serverInspected ?
        samplingStatus.inspected_cuboid_rate :
        (totalCuboids > 0 ? inspectedCuboids / totalCuboids : 1);
    const cuboidPoolScope = (!l1Configurable && qcTier === 'l1_qc') ?
        'all_cuboids' :
        (samplingStatus?.cuboid_pool_scope ?? (
            (qcTier === 'l1_qc' && reviewRound === 1 && targetRate < 1.0) ? 'prelabeled' : 'all_cuboids'
        ));

    const totalFrames = samplingStatus?.total_frames ?? 0;
    const requireAllTrackFrames = policy === 'off' ?
        false :
        (samplingStatus?.require_all_track_frames ?? forceL1Block);
    const requireAllJobFrames = policy === 'off' ?
        false :
        (samplingStatus?.require_all_job_frames ?? (forceL1Block && qcTier === 'l1_qc'));
    const requiredFrames = policy === 'off' ?
        0 :
        (samplingStatus?.required_frames ?? (requireAllJobFrames ? totalFrames : 0));
    const serverInspectedFrames = samplingStatus?.inspected_frames ?? 0;
    const sampleFrames = Array.isArray(samplingStatus?.target_sample_frames) ?
        samplingStatus!.target_sample_frames :
        [];
    const inspectedFrameSet = new Set<number>([
        ...(Array.isArray(samplingStatus?.inspected_frame_numbers) ? samplingStatus!.inspected_frame_numbers : []),
        ...Array.from(localInspectedFrames),
    ]);
    const uninspectedSampleFrames = sampleFrames.filter((f) => !inspectedFrameSet.has(f));
    const inspectedFrames = Math.max(serverInspectedFrames, inspectedFrameSet.size);
    const frameThresholdMet = (
        policy === 'off' ||
        !requireAllJobFrames ||
        totalFrames === 0 ||
        (samplingStatus?.frame_threshold_met !== undefined && inspectedFrames === serverInspectedFrames ?
            samplingStatus.frame_threshold_met :
            inspectedFrames >= requiredFrames)
    );
    const faultyTrackChecks: FaultyTrackCheckStatus[] = Array.isArray(samplingStatus?.faulty_track_checks) ?
        samplingStatus!.faulty_track_checks! :
        [];
    const incompleteFaultyTrackIds = new Set<number>(
        faultyTrackChecks.filter((tc) => tc && !tc.complete).map((tc) => tc.track_id),
    );
    const faultyTrackFramesComplete = samplingStatus?.faulty_track_frames_complete !== undefined ?
        Boolean(samplingStatus.faulty_track_frames_complete) :
        incompleteFaultyTrackIds.size === 0;
    const incompleteFaultyTrackFramesCount = faultyTrackChecks.reduce(
        (acc, tc) => acc + (tc && !tc.complete ? (tc.missing_frames?.length ?? Math.max(0, tc.total_frames - tc.checked_frames)) : 0),
        0,
    );
    const cuboidMet = (
        policy === 'off' ||
        totalCuboids === 0 ||
        (samplingStatus?.threshold_met !== undefined &&
            inspectedCuboids === serverInspected &&
            inspectedFrames === serverInspectedFrames ?
            samplingStatus.threshold_met :
            inspectedCuboids >= requiredCuboids)
    );
    const thresholdMet = (
        policy === 'off' ||
        (cuboidMet && frameThresholdMet && (!requireAllTrackFrames || faultyTrackFramesComplete))
    );

    const serverAnnotatorInspected = samplingStatus?.annotator_inspected_cuboids ?? 0;
    const annotatorInspectedCuboids = userRole === 'annotator' ?
        Math.min(Math.max(totalCuboids, serverAnnotatorInspected), Math.max(serverAnnotatorInspected, localInspectedKeys.size)) :
        serverAnnotatorInspected;
    const annotatorCoveragePct = samplingStatus?.annotator_coverage_pct !== undefined &&
        (userRole !== 'annotator' || annotatorInspectedCuboids === serverAnnotatorInspected) ?
        Math.round(Number(samplingStatus.annotator_coverage_pct) * 10) / 10 :
        (totalCuboids > 0 ? Math.round((annotatorInspectedCuboids / totalCuboids) * 1000) / 10 : 0);
    const annotatorRequiredCuboids = policy === 'off' ?
        0 :
        (!l1Configurable ?
            totalCuboids :
            (samplingStatus?.annotator_required_cuboids ?? (
                totalCuboids === 0 || annotatorTargetRate <= 0 ?
                    0 : Math.min(totalCuboids, Math.max(1, Math.ceil(totalCuboids * annotatorTargetRate)))
            )));
    const annotatorThresholdMet = (
        policy === 'off' ||
        ((totalCuboids === 0 || (annotatorTargetRate > 0 ? annotatorInspectedCuboids >= annotatorRequiredCuboids : true)) &&
            faultyTrackFramesComplete)
    );

    const rawTargets = Array.isArray(samplingStatus?.uninspected_target_cuboids) ?
        samplingStatus!.uninspected_target_cuboids! :
        [];
    const uninspectedTargets = rawTargets.filter((t) => (
        t && (
            (t.kind === 'track' && incompleteFaultyTrackIds.has(t.object_id)) ||
            !localInspectedKeys.has(t.key)
        )
    ));

    const l2JobSampleRate = typeof samplingStatus?.l2_job_sample_rate === 'number' ?
        samplingStatus.l2_job_sample_rate :
        0.5;
    const l2JobSampled = samplingStatus?.l2_job_sampled !== false;
    const l2Required = samplingStatus?.l2_required !== false;
    const reworkCount = Math.max(0, samplingStatus?.rework_count ?? (reviewRound > 1 ? 1 : 0));
    const maxReworkCount = Math.max(0, samplingStatus?.max_rework_count ?? 1);
    const canRequestRework = samplingStatus?.can_request_rework ?? (reworkCount < maxReworkCount);

    return {
        qcTier,
        reviewRound,
        policy,
        l1Configurable,
        totalCuboids,
        requiredCuboids,
        inspectedCuboids,
        targetRate,
        inspectedRate,
        cuboidPoolScope,
        thresholdMet,
        frameThresholdMet,
        totalFrames,
        requiredFrames,
        inspectedFrames,
        requireAllTrackFrames,
        requireAllJobFrames,
        l2JobSampleRate,
        l2JobSampled,
        l2Required,
        annotatorTargetRate,
        annotatorRequiredCuboids,
        annotatorThresholdMet,
        deptHeadTargetRate,
        annotatorInspectedCuboids,
        annotatorCoveragePct,
        uninspectedTargets,
        sampleFrames,
        uninspectedSampleFrames,
        faultyTrackChecks,
        faultyTrackFramesComplete,
        incompleteFaultyTrackFramesCount,
        reworkCount,
        maxReworkCount,
        canRequestRework,
    };
}

export function computeAnnotatorActionableCounts(
    issues: Issue[],
    taxonomy?: IssueTaxonomy | null,
): AnnotatorActionableCounts {
    let openDefectsToFix = 0;
    let rulingsToApply = 0;
    let pendingEscalations = 0;

    for (const iss of issues) {
        if (!iss || iss.resolved) continue;
        const parsed = parseIssueComment(iss.comments?.[0]?.message || '');
        const isEsc = isEscalationIssue(parsed, taxonomy);
        const hasRuling = Boolean(parseRulingFromComments(iss.comments));
        const status = getIssueStatus(iss);

        if (isIssueAdjudicatedRuling(iss)) {
            rulingsToApply += 1;
        } else if ((isEsc || status === IssueStatus.UNCLEAR) && !hasRuling) {
            pendingEscalations += 1;
        } else if (status !== IssueStatus.ADDRESSED) {
            openDefectsToFix += 1;
        }
    }

    return {
        openDefectsToFix,
        rulingsToApply,
        pendingEscalations,
        totalActionableBlockers: openDefectsToFix + rulingsToApply,
    };
}

export function isIssueCompletableByRole(
    issue: Issue,
    role: QcRole | null,
    pipelineStep: string,
    taxonomy?: IssueTaxonomy | null,
): boolean {
    if (!issue || typeof issue.id !== 'number' || issue.id <= 0 || issue.resolved) {
        return false;
    }
    const parsed = parseIssueComment(issue.comments?.[0]?.message || '');
    const codeUpper = (parsed.code || '').trim().toUpperCase();
    const subUpper = (parsed.params?.sub_code || '').trim().toUpperCase();
    const hasPipelineOwner = (c: string): boolean => Boolean(
        c && taxonomy?.codes?.find((item) => item.code?.toUpperCase() === c)?.owner === 'pipeline',
    );
    if (
        codeUpper.startsWith('FMT-') ||
        subUpper.startsWith('FMT-') ||
        hasPipelineOwner(codeUpper) ||
        hasPipelineOwner(subUpper)
    ) {
        return false;
    }
    const isEsc = isEscalationIssue(parsed, taxonomy);
    const hasRuling = Boolean(parseRulingFromComments(issue.comments));
    const status = getIssueStatus(issue);

    const normStep = pipelineStep === 'team_lead' ? 'l1_qc' : pipelineStep;

    if (role === 'annotator' && normStep === 'annotator') {
        if (status === IssueStatus.ADDRESSED) return false;
        if ((isEsc || status === IssueStatus.UNCLEAR) && !hasRuling) return false;
        return true;
    }
    if (
        (role === 'l1_qc' && (normStep === 'l1_qc' || normStep === 'pre_qc')) ||
        (role === 'l2_qc' && normStep === 'l2_qc') ||
        (role === 'dept_head' && normStep === 'dept_head')
    ) {
        if ((isEsc || status === IssueStatus.UNCLEAR) && !hasRuling) return false;
        return true;
    }
    return false;
}

export function shouldGuardConfirmAllComplete(
    selectedIds: readonly number[],
    allCompletableIds: readonly number[],
    isConfirmAllClick: boolean,
): boolean {
    if (allCompletableIds.length === 0) return false;
    if (isConfirmAllClick) return true;
    return allCompletableIds.length > 1 && selectedIds.length >= allCompletableIds.length;
}

export function isInAdjudicationQueue(
    issue: Issue,
    taxonomy?: IssueTaxonomy | null,
): boolean {
    if (!issue || issue.resolved) return false;
    const dispute = getIssueDisputeInfo(issue);
    if (dispute.isDisputed) return true;
    const hasRuling = Boolean(parseRulingFromComments(issue.comments));
    if (hasRuling) return false;
    const status = getIssueStatus(issue);
    if (status === IssueStatus.UNCLEAR) return true;
    const parsed = parseIssueComment(issue.comments?.[0]?.message || '');
    return isEscalationIssue(parsed, taxonomy);
}

export function computeAdjudicationQueueCounts(
    issues: Issue[],
    taxonomy?: IssueTaxonomy | null,
): AdjudicationQueueCounts {
    let unknowns = 0;
    let unclear = 0;
    let disputes = 0;
    let total = 0;

    for (const iss of issues) {
        if (!isInAdjudicationQueue(iss, taxonomy)) continue;
        total += 1;
        const dispute = getIssueDisputeInfo(iss);
        if (dispute.isDisputed) {
            disputes += 1;
            continue;
        }
        const parsed = parseIssueComment(iss.comments?.[0]?.message || '');
        const codeUpper = (parsed.code || '').trim().toUpperCase();
        const subUpper = (parsed.params?.sub_code || '').trim().toUpperCase();
        if (codeUpper === 'CLS-UNK' || subUpper === 'CLS-UNK') {
            unknowns += 1;
        } else if (
            codeUpper === 'CLS-UNCL' ||
            subUpper === 'CLS-UNCL' ||
            getIssueStatus(iss) === IssueStatus.UNCLEAR ||
            isEscalationIssue(parsed, taxonomy)
        ) {
            unclear += 1;
        }
    }

    return { unknowns, unclear, disputes, total };
}

export function computeReviewerQuickCounts(
    issues: Issue[],
    taxonomy?: IssueTaxonomy | null,
): { all: number; addressed: number; open: number; escalations: number } {
    let addressed = 0;
    let open = 0;
    let escalations = 0;
    for (const iss of issues) {
        if (!iss || iss.resolved) continue;
        const status = getIssueStatus(iss);
        const dispute = getIssueDisputeInfo(iss);
        const parsed = parseIssueComment(iss.comments?.[0]?.message || '');
        const isEsc = isEscalationIssue(parsed, taxonomy);
        if (status === IssueStatus.ADDRESSED) {
            addressed += 1;
        } else {
            open += 1;
        }
        if (isEsc || status === IssueStatus.UNCLEAR || dispute.isDisputed) {
            escalations += 1;
        }
    }
    return {
        all: issues.length,
        addressed,
        open,
        escalations,
    };
}

export function matchesReviewerQuickFilter(
    issue: Issue,
    quickFilter: ReviewerQuickFilter,
    taxonomy?: IssueTaxonomy | null,
): boolean {
    if (quickFilter === 'all') return true;
    if (quickFilter === 'closed') return Boolean(issue.resolved);
    if (issue.resolved) return false;
    const status = getIssueStatus(issue);
    const dispute = getIssueDisputeInfo(issue);
    const parsed = parseIssueComment(issue.comments?.[0]?.message || '');
    const isEsc = isEscalationIssue(parsed, taxonomy);

    if (quickFilter === 'addressed') {
        return status === IssueStatus.ADDRESSED;
    }
    if (quickFilter === 'open') {
        return status !== IssueStatus.ADDRESSED;
    }
    if (quickFilter === 'escalations') {
        return isEsc || status === IssueStatus.UNCLEAR || dispute.isDisputed;
    }
    return true;
}

export interface Active3DQcJobContext {
    jobId: number;
    roleResolved: boolean;
    userRole: QcRoleType | null;
    pipelineStep: string;
    workState: string;
    canEditAnnotations: boolean;
    canFlagDefects?: boolean;
    canReviewWorkspace: boolean;
    canExportDataset: boolean;
    isStepActor: boolean;
    primaryTransitionLabel: string | null;
    isWorkspaceAllowed?: (workspace: string) => boolean;
}

export interface JobQcMenuActionSpec {
    key: string;
    action: string;
    label: string;
    needsReason?: boolean;
}

export function sanitizeUserFacingText(raw: string): string {
    return (raw || '')
        .replace(/\[ADDRESSED\]/gi, 'Đã sửa toàn track')
        .replace(/\[UNCLEAR\]/gi, 'Chưa rõ')
        .replace(/\[(?:PARAMS|FRAMES|REF):[^\]]*\]/gi, '')
        .replace(/\[(?:CONSENSUS|CUSTOMER)\]/gi, '')
        .replace(/\s*\(\/[a-z0-9/_-]+\)/gi, '')
        .replace(/\b5-tier\b/gi, '4 cấp')
        .replace(/\s{2,}/g, ' ')
        .trim();
}

export function formatOutcomeTooltip(rawMessage: string): string {
    const parsed = parseIssueComment(rawMessage || '');
    const title = plainTitleForIssue(parsed);
    const notes = stripInlineProtocolTags(parsed.displayNotes || '');
    return [title, notes].filter(Boolean).join(' — ');
}

export function formatIssueAuditTooltip(opts: {
    categoryLabel: string;
    sourceLabel: string;
    code: string;
    ref?: string | null;
    reporterText?: string;
    isAnnotator: boolean;
}): string {
    const parts: string[] = [
        `Phân loại: ${opts.categoryLabel} (${opts.sourceLabel})`,
    ];
    if (!opts.isAnnotator) {
        if (opts.code) parts.push(`Mã: ${opts.code}`);
        if (opts.ref) parts.push(`Tham chiếu: ${opts.ref}`);
    }
    if (opts.reporterText) {
        parts.push(opts.reporterText);
    }
    return parts.filter(Boolean).join(' • ');
}

export function derivePrimaryMenuTransitionLabel(
    userRole: string | null | undefined,
    pipelineStep: string,
): string | null {
    if (!userRole || pipelineStep === 'completed') return null;
    const normStep = pipelineStep === 'team_lead' ? 'l1_qc' : pipelineStep;
    const perms = derivePipelineStepPermissions(userRole, normStep);
    if (normStep === 'pre_qc' && perms.canReleasePreQc) {
        return 'Chuyển nền → Annotator';
    }
    if (normStep === 'annotator' && perms.canSubmitAnnotation) {
        return 'Gửi QC Lv1';
    }
    if (normStep === 'l1_qc' && perms.canActL1Qc) {
        return 'Duyệt QC Lv1';
    }
    if (normStep === 'l2_qc' && perms.canActL2Qc) {
        return 'Duyệt QC Lv2 → PM';
    }
    if (normStep === 'dept_head' && perms.canActDeptHead) {
        return 'Nghiệm thu cuối';
    }
    return null;
}

export interface JobQcMenuActionOptions {
    reworkCount?: number;
    maxReworkCount?: number;
    isJobComplete?: boolean;
    hasOpenIssues?: boolean;
}

export function buildAllowedJobQcMenuActions(
    userRole: string | null | undefined,
    pipelineStep: string,
    workState: string,
    opts?: JobQcMenuActionOptions,
): JobQcMenuActionSpec[] {
    if (!userRole || pipelineStep === 'completed') {
        return [];
    }
    const normStep = pipelineStep === 'team_lead' ? 'l1_qc' : pipelineStep;
    const primaryLabel = derivePrimaryMenuTransitionLabel(userRole, normStep);
    if (!primaryLabel) {
        return [];
    }
    const perms = derivePipelineStepPermissions(userRole, normStep);

    const actions: JobQcMenuActionSpec[] = [];
    const normState = (workState || '').trim().toLowerCase();
    if (normState === 'new' || normState === 'rejected') {
        actions.push({
            key: 'start',
            action: 'start_work',
            label: 'Bắt đầu làm',
        });
    }

    actions.push({
        key: 'advance',
        action: normStep === 'dept_head' ? 'accept_final' : 'advance',
        label: primaryLabel,
    });

    if (normStep === 'l1_qc' && perms.canEscalateL2) {
        actions.push({
            key: 'escalate-l2',
            action: 'escalate_l2',
            label: 'Chuyển lên QC Lv2',
        });
    }

    const isComplete = opts ? (Boolean(opts.isJobComplete) || opts.hasOpenIssues === false) : false;
    const canRequestAnnotatorRework = opts ?
        ((opts.reworkCount ?? 0) < (opts.maxReworkCount ?? 1)) :
        true;

    if (normStep === 'l1_qc' || normStep === 'l2_qc' || normStep === 'dept_head') {
        const allowReject = normStep === 'l1_qc' ?
            (!isComplete && canRequestAnnotatorRework) :
            !isComplete;
        if (allowReject) {
            actions.push({
                key: 'reject',
                action: 'reject',
                label: normStep === 'l1_qc' ? 'Trả về Annotator…' : 'Trả về bước trước…',
                needsReason: true,
            });
        }
    }

    if (
        (normStep === 'l2_qc' || normStep === 'dept_head') &&
        perms.canReturnToAnnotator &&
        !isComplete &&
        canRequestAnnotatorRework
    ) {
        actions.push({
            key: 'return-annotator',
            action: 'return_to_annotator',
            label: 'Trả thẳng về Annotator…',
            needsReason: true,
        });
    }

    return actions;
}

export function resolveDashboardJobNavigation(opts: {
    userRole: string | null | undefined;
    pipelineStep: string;
    workState?: string;
}): { workspace: 'Standard 3D' | 'Review'; label: string } {
    const isAnnotatorActive = opts.userRole === 'annotator' && opts.pipelineStep === 'annotator';
    if (isAnnotatorActive) {
        return {
            workspace: 'Standard 3D',
            label: opts.workState === 'rejected' ? 'Sửa lại & Hoàn thiện' : 'Gán nhãn 3D',
        };
    }
    if (opts.userRole === 'annotator') {
        return {
            workspace: 'Review',
            label: 'Xem Job đã nộp',
        };
    }
    if (opts.userRole === 'dept_head' && opts.pipelineStep === 'dept_head') {
        return {
            workspace: 'Review',
            label: 'Nghiệm thu & Duyệt',
        };
    }
    return {
        workspace: 'Review',
        label: 'Kiểm duyệt / Phán quyết',
    };
}
