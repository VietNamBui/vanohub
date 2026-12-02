// Copyright (C) CVAT.ai Corporation
//
// SPDX-License-Identifier: MIT

import { getCore } from 'cvat-core-wrapper';
import { QcRoleType } from './issue-taxonomy';
import { sanitizeUserFacingText } from '../sidebar/qc-types';

export const PRIVACY_MODE_LABEL = 'Bảo mật: Chỉ lưu metadata & liên kết 3D (không lưu ảnh chụp)';

export type RootCauseCode =
    | 'annotator_error'
    | 'prelabel_bias'
    | 'guideline_gap'
    | 'sensor_occlusion'
    | ''
    | 'unclassified';

export const ROOT_CAUSE_OPTIONS: ReadonlyArray<{
    value: Exclude<RootCauseCode, '' | 'unclassified'>;
    label: string;
    color: string;
}> = [
    { value: 'annotator_error', label: 'Lỗi gán nhãn', color: 'volcano' },
    { value: 'prelabel_bias', label: 'Sai lệch nhãn tự động', color: 'purple' },
    { value: 'guideline_gap', label: 'Thiếu quy chuẩn', color: 'gold' },
    { value: 'sensor_occlusion', label: 'Che khuất cảm biến', color: 'cyan' },
];

const ROOT_CAUSE_LABEL_MAP: Record<string, string> = {
    annotator_error: 'Lỗi gán nhãn',
    prelabel_bias: 'Sai lệch nhãn tự động',
    guideline_gap: 'Thiếu quy chuẩn',
    sensor_occlusion: 'Che khuất cảm biến',
};

const ROOT_CAUSE_COLOR_MAP: Record<string, string> = {
    annotator_error: 'volcano',
    prelabel_bias: 'purple',
    guideline_gap: 'gold',
    sensor_occlusion: 'cyan',
};

const DEFAULT_SUB_CODE_LABELS: Record<string, string> = {
    E1: 'Thiếu / Thừa đối tượng',
    E2: 'Sai nhãn phân lớp',
    E3: 'Sai hình học hộp 3D',
    E4: 'Sai thuộc tính / tham số',
    E5: 'Vi phạm quy tắc / logic',
    E6: 'Lỗi theo vết (Tracking)',
    'EXI-MISS': 'Thiếu hộp 3D',
    'EXI-EXTRA': 'Thừa hộp 3D / Hộp ảo',
    'EXI-DUP': 'Hộp 3D trùng lặp / chồng lấn',
    'CLS-LABEL': 'Sai nhãn lớp đối tượng',
    'CLS-UNK': 'Đối tượng chưa rõ lớp',
    'CLS-UNCL': 'Chưa rõ lớp / thuộc tính',
    'CLS-ATTR': 'Sai thuộc tính',
    'GEO-POS': 'Lệch tâm hộp 3D',
    'GEO-SIZE': 'Sai kích thước hộp 3D',
    'GEO-YAW': 'Lệch góc xoay (Yaw)',
    'GEO-HDG': 'Ngược hướng đầu xe 180°',
    'GEO-TILT': 'Lệch góc nghiêng (Pitch / Roll)',
    'GEO-GND': 'Lệch cao độ mặt đất',
    'GEO-FIT': 'Hộp 3D rộng / cắt cụm điểm',
    'LOG-REL': 'Va chạm / chồng lấn phi lý',
    'LOG-RULE': 'Vi phạm ngữ cảnh / quy chuẩn',
    'TRK-IDSW': 'Đổi nhầm Track ID',
    'TRK-FRAG': 'Đứt gãy Track',
    'TRK-JUMP': 'Nhảy quỹ đạo Track',
    'TRK-SIZE': 'Trôi kích thước theo Track',
    'TRK-CLS': 'Đổi nhãn lớp giữa Track',
};

const PIPELINE_STEP_KEYS = [
    'pre_qc',
    'annotator',
    'l1_qc',
    'l2_qc',
    'dept_head',
    'completed',
] as const;

export function formatRootCauseLabel(rc?: string | null): string {
    const norm = typeof rc === 'string' ? rc.trim().toLowerCase() : '';
    return ROOT_CAUSE_LABEL_MAP[norm] || 'Chưa phân loại';
}

export function getRootCauseColor(rc?: string | null): string {
    const norm = typeof rc === 'string' ? rc.trim().toLowerCase() : '';
    return ROOT_CAUSE_COLOR_MAP[norm] || 'default';
}

export function canViewDefectExplorer(role?: QcRoleType | string | null): boolean {
    const norm = typeof role === 'string' ? role.trim().toLowerCase() : '';
    return norm === 'l1_qc' || norm === 'l2_qc' || norm === 'dept_head';
}

export function canEditDefectTaxonomy(role?: QcRoleType | string | null): boolean {
    const norm = typeof role === 'string' ? role.trim().toLowerCase() : '';
    return norm === 'l2_qc' || norm === 'dept_head';
}

export function buildDefectDeepLink(opts: {
    taskId: number;
    jobId: number;
    frame?: number | null;
    issueId?: number | null;
    workspace?: string;
}): string {
    const safeFrame = Math.max(0, Math.floor(opts.frame || 0));
    const workspace = opts.workspace || 'Review';
    const issueQuery = opts.issueId ? `&issueId=${opts.issueId}` : '';
    return `/tasks/${opts.taskId}/jobs/${opts.jobId}?frame=${safeFrame}&defaultWorkspace=${encodeURIComponent(workspace)}${issueQuery}`;
}

export function sanitizeExplorerText(raw?: string | null): string {
    if (!raw) return '';
    const strippedProtocol = String(raw)
        .replace(/\[(?:REOPENED|RESOLVED|QC-FIXED|NOT-AN-ISSUE|PRELABEL-FP)\]/gi, '')
        .replace(/\[RULING(?::[^\]]*)?\]/gi, '');
    return sanitizeUserFacingText(strippedProtocol);
}

export interface DefectExplorerQueryParams {
    project_id?: number;
    task_id?: number;
    job_id?: number;
    primary_category?: string;
    defect_code?: string;
    status?: string;
    source_type?: string;
    root_cause?: string;
    annotator?: string;
    q?: string;
    mode?: 'explorer' | 'precedents' | string;
    limit?: number;
    offset?: number;
}

export interface DefectExplorerItem {
    issue_id: number;
    job_id: number;
    task_id: number;
    task_name: string;
    project_name: string | null;
    pipeline_step: string;
    review_round: number;
    frame: number;
    frames_span?: string | null;
    track_id: number | null;
    shape_id: number | null;
    primary_category: string;
    defect_code: string | null;
    sub_code: string | null;
    severity: string | null;
    plain_title: string;
    category: string;
    source: string;
    lifecycle_status: string;
    is_reopened: boolean;
    is_disputed: boolean;
    dispute_reason: string;
    is_escalation: boolean;
    ruling_label: string;
    ruling_note: string;
    root_cause: string;
    annotator_username: string | null;
    owner_username: string | null;
    created_date: string | null;
    updated_date: string | null;
    age_hours: number;
}

export interface DefectParetoCategoryRow {
    category: string;
    label: string;
    total: number;
    open: number;
    reopened: number;
    resolved: number;
    dismissed_fp: number;
    prelabel_count: number;
    human_qc_count: number;
}

export interface DefectParetoCategoryWithShare extends DefectParetoCategoryRow {
    sharePct: number;
}

export interface DefectSubCodeFrequencyRow {
    code: string;
    label: string;
    primary_category: string;
    severity: string;
    total: number;
    share_pct: number;
    open: number;
    reopened: number;
    addressed: number;
    disputed: number;
    resolved: number;
    dismissed_fp: number;
    qc_fixed: number;
    prelabel_count: number;
    human_qc_count: number;
}

export interface DefectProgressSummary {
    total_issues: number;
    resolved_count: number;
    dismissed_fp_count: number;
    qc_fixed_count: number;
    closed_total: number;
    addressed_pending_qc_count: number;
    open_actionable_count: number;
    reopened_count: number;
    disputed_count: number;
    escalation_count: number;
    resolution_pct: number;
    addressed_or_closed_pct: number;
    jobs_total: number;
    jobs_completed: number;
    jobs_in_rework: number;
    sampling_target_met_jobs: number;
    jobs_by_step: Record<string, number>;
}

export interface DefectAvailableJobRow {
    job_id: number;
    task_id: number;
    task_name: string;
    pipeline_step: string;
    work_state: string;
    review_round: number;
    total_issues: number;
    open_issues: number;
}

export interface DefectAnnotatorScorecardRow {
    username: string;
    assigned_jobs: number;
    rework_jobs: number;
    total_defects: number;
    open_defects: number;
    reopened_defects: number;
    disputed_defects: number;
    qc_fixed_defects: number;
    dismissed_fp_count: number;
}

export interface DefectRootCauseCounts {
    annotator_error: number;
    prelabel_bias: number;
    guideline_gap: number;
    sensor_occlusion: number;
    unclassified: number;
}

export interface DefectRulingPrecedentRow {
    issue_id: number;
    job_id: number;
    task_id: number;
    task_name: string;
    frame: number;
    track_id: number | null;
    defect_code: string | null;
    ruling_label: string;
    ruling_attributes?: Record<string, any>;
    ruling_note: string;
    unclear_aspect: string;
    sensor_visibility: string;
    root_cause: string;
    updated_date: string | null;
}

export interface DefectExplorerPayload {
    privacy_mode: string;
    total: number;
    items: DefectExplorerItem[];
    pareto_by_category: DefectParetoCategoryRow[];
    by_defect_code?: DefectSubCodeFrequencyRow[];
    by_annotator: DefectAnnotatorScorecardRow[];
    by_root_cause: DefectRootCauseCounts;
    progress?: DefectProgressSummary;
    available_jobs?: DefectAvailableJobRow[];
    ruling_precedents: DefectRulingPrecedentRow[];
}

export interface DefectAnalyticsQueryParams {
    project_id?: number;
    task_id?: number;
    job_id?: number;
}

export interface DefectAnalyticsCodeRow {
    code: string;
    total: number;
    open: number;
    addressed: number;
    unclear: number;
    resolved: number;
    not_an_issue: number;
    false_positive_rate: number;
    false_positive_wilson_95: [number, number];
}

export interface DefectAnalyticsPayload {
    scope: {
        project_id: number | null;
        task_id: number | null;
        job_id: number | null;
    };
    total_jobs: number;
    total_frames: number;
    total_tracks: number;
    total_cuboid_frames: number;
    total_issues: number;
    detached_track_issues: number;
    rates: {
        track_defect_rate: number;
        defective_tracks: number;
        cuboid_frame_defect_rate: number;
        defective_cuboid_frames: number;
        missing_object_density: number;
        missing_objects: number;
    };
    by_code: DefectAnalyticsCodeRow[];
}

export interface ManagedTaxonomyCodeRow {
    code: string;
    name: string;
    category: string;
    category_title?: string;
    owner: string;
    severity: 'critical' | 'major' | 'minor' | string;
    enabled: boolean;
    short_code?: string;
    target_scope?: string;
}

export interface ManagedTaxonomyPayload {
    job_id?: number | null;
    task_id?: number | null;
    applied_job_ids?: number[];
    codes: ManagedTaxonomyCodeRow[];
    category_titles?: Record<string, string>;
    can_flag?: boolean;
    user_role?: QcRoleType | string | null;
    can_flag_defects?: boolean;
    can_resolve?: boolean;
    can_adjudicate_escalation?: boolean;
    can_review_workspace?: boolean;
    can_mutate_annotations?: boolean;
}

export interface DerivedDefectProgressAndSubCodes {
    progress: DefectProgressSummary;
    subCodes: DefectSubCodeFrequencyRow[];
}

function toSafeCount(val: unknown): number {
    const num = typeof val === 'number' ? val : Number(val);
    if (!Number.isFinite(num) || num < 0) return 0;
    return num;
}

export function inferPrimaryCategoryFromCode(code?: string | null, rawCategory?: string | null): string {
    const catUp = typeof rawCategory === 'string' ? rawCategory.trim().toUpperCase() : '';
    if (/^E[1-6]$/.test(catUp)) return catUp;

    const codeUp = typeof code === 'string' ? code.trim().toUpperCase() : '';
    if (/^E[1-6]$/.test(codeUp)) return codeUp;
    if (codeUp === 'CLS-ATTR') return 'E4';
    if (codeUp.startsWith('EXI-') || catUp === 'EXI') return 'E1';
    if (codeUp.startsWith('CLS-') || catUp === 'CLS') return 'E2';
    if (codeUp.startsWith('GEO-') || catUp === 'GEO') return 'E3';
    if (codeUp.startsWith('ATTR-') || catUp === 'ATTR') return 'E4';
    if (codeUp.startsWith('LOG-') || catUp === 'LOG') return 'E5';
    if (codeUp.startsWith('TRK-') || catUp === 'TRK') return 'E6';
    return '';
}

export function computeWilson95Interval(successes: number, total: number): [number, number] {
    const n = toSafeCount(total);
    if (n <= 0) return [0, 0];
    const k = Math.min(n, toSafeCount(successes));
    const z = 1.959963984540054;
    const z2 = z * z;
    const phat = k / n;
    const denom = 1 + z2 / n;
    const center = (phat + z2 / (2 * n)) / denom;
    const margin = (z * Math.sqrt((phat * (1 - phat) + z2 / (4 * n)) / n)) / denom;
    return [
        Math.max(0, Number((center - margin).toFixed(4))),
        Math.min(1, Number((center + margin).toFixed(4))),
    ];
}

export function computeParetoShares(
    paretoRows: DefectParetoCategoryRow[],
): DefectParetoCategoryWithShare[] {
    if (!Array.isArray(paretoRows) || paretoRows.length === 0) {
        return [];
    }
    const totalSum = paretoRows.reduce((acc, row) => acc + toSafeCount(row?.total), 0);
    return paretoRows.map((row) => {
        const count = toSafeCount(row?.total);
        const sharePct = totalSum > 0 ? Number(((count / totalSum) * 100).toFixed(1)) : 0;
        return {
            ...row,
            label: sanitizeExplorerText(row?.label || row?.category || ''),
            total: count,
            open: toSafeCount(row?.open),
            reopened: toSafeCount(row?.reopened),
            resolved: toSafeCount(row?.resolved),
            dismissed_fp: toSafeCount(row?.dismissed_fp),
            prelabel_count: toSafeCount(row?.prelabel_count),
            human_qc_count: toSafeCount(row?.human_qc_count),
            sharePct,
        };
    });
}

function emptyJobsByStep(): Record<string, number> {
    const map: Record<string, number> = {};
    for (const k of PIPELINE_STEP_KEYS) {
        map[k] = 0;
    }
    return map;
}

export function deriveDefectProgressAndSubCodes(
    payload: Partial<DefectExplorerPayload> | null | undefined,
): DerivedDefectProgressAndSubCodes {
    const items = Array.isArray(payload?.items) ? payload!.items : [];
    const pareto = Array.isArray(payload?.pareto_by_category) ? payload!.pareto_by_category : [];
    const availableJobs = Array.isArray(payload?.available_jobs) ? payload!.available_jobs : [];

    let progress: DefectProgressSummary;
    if (payload?.progress && typeof payload.progress === 'object') {
        const rawProg = payload.progress;
        const stepCounts = emptyJobsByStep();
        if (rawProg.jobs_by_step && typeof rawProg.jobs_by_step === 'object') {
            for (const [step, cnt] of Object.entries(rawProg.jobs_by_step)) {
                stepCounts[step] = toSafeCount(cnt);
            }
        }
        const totalIssues = toSafeCount(rawProg.total_issues);
        const resolvedCount = toSafeCount(rawProg.resolved_count);
        const dismissedFpCount = toSafeCount(rawProg.dismissed_fp_count);
        const qcFixedCount = toSafeCount(rawProg.qc_fixed_count);
        const closedTotal = rawProg.closed_total !== undefined
            ? toSafeCount(rawProg.closed_total)
            : resolvedCount + dismissedFpCount + qcFixedCount;
        const addressedPending = toSafeCount(rawProg.addressed_pending_qc_count);
        const openActionable = rawProg.open_actionable_count !== undefined
            ? toSafeCount(rawProg.open_actionable_count)
            : Math.max(0, totalIssues - closedTotal - addressedPending);
        const resolutionPct = typeof rawProg.resolution_pct === 'number' && Number.isFinite(rawProg.resolution_pct)
            ? Number(rawProg.resolution_pct.toFixed(1))
            : (totalIssues > 0 ? Number(((closedTotal / totalIssues) * 100).toFixed(1)) : 0);
        const addressedOrClosedPct = (
            typeof rawProg.addressed_or_closed_pct === 'number' &&
            Number.isFinite(rawProg.addressed_or_closed_pct)
        )
            ? Number(rawProg.addressed_or_closed_pct.toFixed(1))
            : (totalIssues > 0 ? Number((((closedTotal + addressedPending) / totalIssues) * 100).toFixed(1)) : 0);

        progress = {
            total_issues: totalIssues,
            resolved_count: resolvedCount,
            dismissed_fp_count: dismissedFpCount,
            qc_fixed_count: qcFixedCount,
            closed_total: closedTotal,
            addressed_pending_qc_count: addressedPending,
            open_actionable_count: openActionable,
            reopened_count: toSafeCount(rawProg.reopened_count),
            disputed_count: toSafeCount(rawProg.disputed_count),
            escalation_count: toSafeCount(rawProg.escalation_count),
            resolution_pct: resolutionPct,
            addressed_or_closed_pct: addressedOrClosedPct,
            jobs_total: toSafeCount(rawProg.jobs_total),
            jobs_completed: toSafeCount(rawProg.jobs_completed),
            jobs_in_rework: toSafeCount(rawProg.jobs_in_rework),
            sampling_target_met_jobs: toSafeCount(rawProg.sampling_target_met_jobs),
            jobs_by_step: stepCounts,
        };
    } else {
        let resolvedFromItems = 0;
        let dismissedFromItems = 0;
        let qcFixedFromItems = 0;
        let addressedFromItems = 0;
        let reopenedFromItems = 0;
        let disputedFromItems = 0;
        let escalationFromItems = 0;

        for (const it of items) {
            const st = String(it?.lifecycle_status || '').trim().toLowerCase();
            if (st === 'qc_fixed') {
                qcFixedFromItems += 1;
            } else if (st === 'dismissed_fp' || st === 'not-an-issue' || st === 'prelabel-fp') {
                dismissedFromItems += 1;
            } else if (st === 'resolved') {
                resolvedFromItems += 1;
            } else if (st === 'addressed') {
                addressedFromItems += 1;
            }
            if (it?.is_reopened || st === 'reopened') reopenedFromItems += 1;
            if (it?.is_disputed || st === 'disputed') disputedFromItems += 1;
            if (it?.is_escalation || st === 'escalation') escalationFromItems += 1;
        }

        const paretoTotal = pareto.reduce((s, r) => s + toSafeCount(r?.total), 0);
        const paretoResolved = pareto.reduce((s, r) => s + toSafeCount(r?.resolved), 0);
        const paretoDismissed = pareto.reduce((s, r) => s + toSafeCount(r?.dismissed_fp), 0);
        const paretoReopened = pareto.reduce((s, r) => s + toSafeCount(r?.reopened), 0);

        const totalIssues = paretoTotal > items.length
            ? Math.max(paretoTotal, toSafeCount(payload?.total))
            : (items.length > 0 ? Math.max(items.length, toSafeCount(payload?.total)) : paretoTotal);
        const resolvedCount = Math.max(resolvedFromItems, paretoResolved);
        const dismissedFpCount = Math.max(dismissedFromItems, paretoDismissed);
        const qcFixedCount = qcFixedFromItems;
        const closedTotal = resolvedCount + dismissedFpCount + qcFixedCount;
        const addressedPending = addressedFromItems;
        const openActionable = Math.max(0, totalIssues - closedTotal - addressedPending);
        const reopenedCount = Math.max(reopenedFromItems, paretoReopened);

        const stepCounts = emptyJobsByStep();
        let jobsTotal = 0;
        let jobsCompleted = 0;
        let jobsInRework = 0;

        if (availableJobs.length > 0) {
            jobsTotal = availableJobs.length;
            for (const jb of availableJobs) {
                const st = String(jb?.pipeline_step || 'annotator').trim().toLowerCase();
                stepCounts[st] = (stepCounts[st] || 0) + 1;
                if (st === 'completed') jobsCompleted += 1;
                if (st === 'annotator' && String(jb?.work_state || '').toLowerCase() === 'rejected') {
                    jobsInRework += 1;
                }
            }
        } else {
            const seenJobs = new Map<number, { step: string; round: number }>();
            for (const it of items) {
                if (typeof it?.job_id === 'number' && !seenJobs.has(it.job_id)) {
                    seenJobs.set(it.job_id, {
                        step: String(it.pipeline_step || 'annotator').trim().toLowerCase(),
                        round: toSafeCount(it.review_round),
                    });
                }
            }
            jobsTotal = seenJobs.size;
            for (const info of seenJobs.values()) {
                stepCounts[info.step] = (stepCounts[info.step] || 0) + 1;
                if (info.step === 'completed') jobsCompleted += 1;
                if (info.step === 'annotator' && info.round > 1) jobsInRework += 1;
            }
        }

        progress = {
            total_issues: totalIssues,
            resolved_count: resolvedCount,
            dismissed_fp_count: dismissedFpCount,
            qc_fixed_count: qcFixedCount,
            closed_total: closedTotal,
            addressed_pending_qc_count: addressedPending,
            open_actionable_count: openActionable,
            reopened_count: reopenedCount,
            disputed_count: disputedFromItems,
            escalation_count: escalationFromItems,
            resolution_pct: totalIssues > 0 ? Number(((closedTotal / totalIssues) * 100).toFixed(1)) : 0,
            addressed_or_closed_pct: totalIssues > 0
                ? Number((((closedTotal + addressedPending) / totalIssues) * 100).toFixed(1))
                : 0,
            jobs_total: jobsTotal,
            jobs_completed: jobsCompleted,
            jobs_in_rework: jobsInRework,
            sampling_target_met_jobs: 0,
            jobs_by_step: stepCounts,
        };
    }

    let subCodes: DefectSubCodeFrequencyRow[];
    const hasBackendSubCodes = Array.isArray(payload?.by_defect_code) && (
        payload!.by_defect_code!.length > 0 ||
        (items.length === 0 && pareto.every((r) => toSafeCount(r?.total) === 0))
    );

    if (hasBackendSubCodes) {
        const rawRows = payload!.by_defect_code!;
        const sumTotal = rawRows.reduce((s, r) => s + toSafeCount(r?.total), 0);
        subCodes = rawRows
            .map((row) => {
                const code = String(row?.code || 'UNTYPED').trim().toUpperCase();
                const total = toSafeCount(row?.total);
                const sharePct = typeof row?.share_pct === 'number' && Number.isFinite(row.share_pct)
                    ? Number(row.share_pct.toFixed(1))
                    : (sumTotal > 0 ? Number(((total / sumTotal) * 100).toFixed(1)) : 0);
                return {
                    code,
                    label: sanitizeExplorerText(row?.label || DEFAULT_SUB_CODE_LABELS[code] || code) || code,
                    primary_category: inferPrimaryCategoryFromCode(code, row?.primary_category),
                    severity: String(row?.severity || 'major').trim().toLowerCase() || 'major',
                    total,
                    share_pct: sharePct,
                    open: toSafeCount(row?.open),
                    reopened: toSafeCount(row?.reopened),
                    addressed: toSafeCount(row?.addressed),
                    disputed: toSafeCount(row?.disputed),
                    resolved: toSafeCount(row?.resolved),
                    dismissed_fp: toSafeCount(row?.dismissed_fp),
                    qc_fixed: toSafeCount(row?.qc_fixed),
                    prelabel_count: toSafeCount(row?.prelabel_count),
                    human_qc_count: toSafeCount(row?.human_qc_count),
                };
            })
            .sort((a, b) => (b.total - a.total) || a.code.localeCompare(b.code));
    } else if (items.length > 0) {
        const buckets = new Map<string, DefectSubCodeFrequencyRow>();
        for (const it of items) {
            const sub = String(it?.sub_code || '').trim().toUpperCase();
            const defCode = String(it?.defect_code || '').trim().toUpperCase();
            const prim = String(it?.primary_category || '').trim().toUpperCase();
            const code = sub ||
                (defCode && !/^E[1-6]$/.test(defCode) ? defCode : '') ||
                defCode ||
                prim ||
                'UNTYPED';

            let bucket = buckets.get(code);
            if (!bucket) {
                const label = sanitizeExplorerText(
                    DEFAULT_SUB_CODE_LABELS[code] || it?.plain_title || code,
                ) || code;
                bucket = {
                    code,
                    label,
                    primary_category: inferPrimaryCategoryFromCode(code, prim),
                    severity: String(it?.severity || 'major').trim().toLowerCase() || 'major',
                    total: 0,
                    share_pct: 0,
                    open: 0,
                    reopened: 0,
                    addressed: 0,
                    disputed: 0,
                    resolved: 0,
                    dismissed_fp: 0,
                    qc_fixed: 0,
                    prelabel_count: 0,
                    human_qc_count: 0,
                };
                buckets.set(code, bucket);
            }

            bucket.total += 1;
            const st = String(it?.lifecycle_status || 'open').trim().toLowerCase();
            if (st === 'qc_fixed') {
                bucket.qc_fixed += 1;
            } else if (st === 'dismissed_fp' || st === 'not-an-issue' || st === 'prelabel-fp') {
                bucket.dismissed_fp += 1;
            } else if (st === 'resolved') {
                bucket.resolved += 1;
            } else if (st === 'disputed') {
                bucket.disputed += 1;
            } else if (st === 'addressed') {
                bucket.addressed += 1;
            } else if (st === 'reopened') {
                bucket.reopened += 1;
            } else {
                bucket.open += 1;
            }

            if (String(it?.source || '').toLowerCase() === 'prelabel') {
                bucket.prelabel_count += 1;
            } else {
                bucket.human_qc_count += 1;
            }
        }
        const sumTotal = Array.from(buckets.values()).reduce((s, r) => s + r.total, 0);
        subCodes = Array.from(buckets.values())
            .map((row) => ({
                ...row,
                share_pct: sumTotal > 0 ? Number(((row.total / sumTotal) * 100).toFixed(1)) : 0,
            }))
            .sort((a, b) => (b.total - a.total) || a.code.localeCompare(b.code));
    } else {
        const nonZeroPareto = pareto.filter((r) => toSafeCount(r?.total) > 0);
        const sumTotal = nonZeroPareto.reduce((s, r) => s + toSafeCount(r?.total), 0);
        subCodes = nonZeroPareto
            .map((r) => {
                const code = String(r.category || 'UNTYPED').trim().toUpperCase();
                const total = toSafeCount(r.total);
                return {
                    code,
                    label: sanitizeExplorerText(r.label || DEFAULT_SUB_CODE_LABELS[code] || code) || code,
                    primary_category: inferPrimaryCategoryFromCode(code, r.category),
                    severity: 'major',
                    total,
                    share_pct: sumTotal > 0 ? Number(((total / sumTotal) * 100).toFixed(1)) : 0,
                    open: toSafeCount(r.open),
                    reopened: toSafeCount(r.reopened),
                    addressed: 0,
                    disputed: 0,
                    resolved: toSafeCount(r.resolved),
                    dismissed_fp: toSafeCount(r.dismissed_fp),
                    qc_fixed: 0,
                    prelabel_count: toSafeCount(r.prelabel_count),
                    human_qc_count: toSafeCount(r.human_qc_count),
                };
            })
            .sort((a, b) => (b.total - a.total) || a.code.localeCompare(b.code));
    }

    return { progress, subCodes };
}

export function sanitizeDefectExplorerPayload(
    raw: Partial<DefectExplorerPayload> | null | undefined,
): DefectExplorerPayload {
    const items: DefectExplorerItem[] = Array.isArray(raw?.items)
        ? raw!.items.map((item) => ({
            ...item,
            task_name: sanitizeExplorerText(item.task_name),
            project_name: item.project_name ? sanitizeExplorerText(item.project_name) : null,
            plain_title: sanitizeExplorerText(item.plain_title),
            dispute_reason: sanitizeExplorerText(item.dispute_reason),
            ruling_label: sanitizeExplorerText(item.ruling_label),
            ruling_note: sanitizeExplorerText(item.ruling_note),
        }))
        : [];

    const pareto: DefectParetoCategoryRow[] = Array.isArray(raw?.pareto_by_category)
        ? raw!.pareto_by_category.map((row) => ({
            ...row,
            label: sanitizeExplorerText(row.label),
        }))
        : [];

    const precedents: DefectRulingPrecedentRow[] = Array.isArray(raw?.ruling_precedents)
        ? raw!.ruling_precedents.map((row) => ({
            ...row,
            task_name: sanitizeExplorerText(row.task_name),
            ruling_label: sanitizeExplorerText(row.ruling_label),
            ruling_note: sanitizeExplorerText(row.ruling_note),
            unclear_aspect: sanitizeExplorerText(row.unclear_aspect),
            sensor_visibility: sanitizeExplorerText(row.sensor_visibility),
        }))
        : [];

    const sanitized: DefectExplorerPayload = {
        privacy_mode: raw?.privacy_mode || 'metadata_only_no_screenshots',
        total: typeof raw?.total === 'number' ? raw.total : items.length,
        items,
        pareto_by_category: pareto,
        by_annotator: Array.isArray(raw?.by_annotator) ? raw!.by_annotator : [],
        by_root_cause: raw?.by_root_cause || {
            annotator_error: 0,
            prelabel_bias: 0,
            guideline_gap: 0,
            sensor_occlusion: 0,
            unclassified: 0,
        },
        ruling_precedents: precedents,
    };

    if (Array.isArray(raw?.by_defect_code)) {
        sanitized.by_defect_code = raw!.by_defect_code!.map((row) => ({
            ...row,
            label: sanitizeExplorerText(row.label || row.code),
        }));
    }
    if (raw?.progress && typeof raw.progress === 'object') {
        sanitized.progress = raw.progress;
    }
    if (Array.isArray(raw?.available_jobs)) {
        sanitized.available_jobs = raw!.available_jobs!.map((jb) => ({
            ...jb,
            task_name: sanitizeExplorerText(jb.task_name),
        }));
    }

    return sanitized;
}

function cleanQueryParams(params?: Record<string, unknown>): Record<string, string | number> {
    const cleaned: Record<string, string | number> = {};
    if (!params) return cleaned;
    for (const [k, v] of Object.entries(params)) {
        if (v === undefined || v === null || v === '') continue;
        if (typeof v === 'number' && !Number.isFinite(v)) continue;
        cleaned[k] = typeof v === 'number' ? v : String(v);
    }
    return cleaned;
}

export async function fetchDefectExplorer(
    params?: DefectExplorerQueryParams,
): Promise<DefectExplorerPayload> {
    const core = getCore();
    const normalizedParams: Record<string, unknown> = { ...(params || {}) };
    if (typeof normalizedParams.defect_code === 'string') {
        const trimmedCode = normalizedParams.defect_code.trim();
        normalizedParams.defect_code = (!trimmedCode || trimmedCode.toLowerCase() === 'all')
            ? undefined
            : trimmedCode.toUpperCase();
    }
    const resp = await core.server.request(
        `${core.config.backendAPI}/server/defect-explorer`,
        {
            method: 'GET',
            params: cleanQueryParams(normalizedParams),
        },
    ) as { data: Partial<DefectExplorerPayload> };
    return sanitizeDefectExplorerPayload(resp.data);
}

export async function fetchDefectAnalytics(
    params?: DefectAnalyticsQueryParams,
): Promise<DefectAnalyticsPayload> {
    const core = getCore();
    const resp = await core.server.request(
        `${core.config.backendAPI}/server/defect-analytics`,
        {
            method: 'GET',
            params: cleanQueryParams(params as Record<string, unknown> | undefined),
        },
    ) as { data: DefectAnalyticsPayload };
    return resp.data;
}

export async function fetchManagedTaxonomy(opts?: {
    jobId?: number;
    taskId?: number;
    includeDisabled?: boolean;
}): Promise<ManagedTaxonomyPayload> {
    const core = getCore();
    const includeDisabled = opts?.includeDisabled ?? true;
    const resp = await core.server.request(
        `${core.config.backendAPI}/server/issue-taxonomy`,
        {
            method: 'GET',
            params: cleanQueryParams({
                job_id: opts?.jobId,
                task_id: opts?.taskId,
                include_disabled: includeDisabled ? 1 : undefined,
            }),
        },
    ) as { data: ManagedTaxonomyPayload };
    const data = resp?.data || { codes: [] };
    return {
        ...data,
        codes: Array.isArray(data.codes)
            ? data.codes.map((row) => ({
                ...row,
                name: sanitizeExplorerText(row.name) || row.name,
                category_title: row.category_title ? sanitizeExplorerText(row.category_title) : row.category_title,
            }))
            : [],
    };
}

export async function saveManagedTaxonomy(opts: {
    jobId?: number;
    taskId?: number;
    applyToTask?: boolean;
    codes?: any[];
    reset?: boolean;
}): Promise<ManagedTaxonomyPayload> {
    const core = getCore();
    const body: Record<string, unknown> = {};
    if (typeof opts.jobId === 'number' && Number.isFinite(opts.jobId)) {
        body.job_id = opts.jobId;
    }
    if (typeof opts.taskId === 'number' && Number.isFinite(opts.taskId)) {
        body.task_id = opts.taskId;
    }
    if (typeof opts.applyToTask === 'boolean') {
        body.apply_to_task = opts.applyToTask;
    }
    if (opts.reset) {
        body.reset = true;
    } else if (Array.isArray(opts.codes)) {
        body.codes = opts.codes;
    }

    const resp = await core.server.request(
        `${core.config.backendAPI}/server/issue-taxonomy`,
        {
            method: 'PUT',
            data: body,
        },
    ) as { data: ManagedTaxonomyPayload };

    if (typeof window !== 'undefined' && typeof window.dispatchEvent === 'function' && typeof CustomEvent === 'function') {
        window.dispatchEvent(
            new CustomEvent('cvat-ext:taxonomy-updated', {
                detail: {
                    jobId: opts.jobId,
                    taskId: opts.taskId,
                },
            }),
        );
    }

    return resp.data;
}
