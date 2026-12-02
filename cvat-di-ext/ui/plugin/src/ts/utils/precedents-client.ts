// Copyright (C) CVAT.ai Corporation
//
// SPDX-License-Identifier: MIT

import { getCore } from 'cvat-core-wrapper';

export interface RulingPrecedentItem {
    id: number;
    code: string;
    task_id: number | null;
    source_issue_id: number | null;
    defect_code: string;
    object_label: string;
    situation_tags: string[];
    decision: string;
    guideline_rule: string;
    before_after_example?: Record<string, any>;
    decided_by: string | null;
    decided_at: string | null;
    citation_count: number;
    conflict_group?: string;
    is_active: boolean;
    match_score?: number;
    matched_tags?: string[];
    match_reasons?: string[];
}

export interface PrecedentConflictPair {
    reason: string;
    defect_code: string;
    shared_tags: string[];
    precedents: Array<{ id: number; code: string; decision: string }>;
}

export interface PrecedentSummary {
    total_precedents: number;
    cited_issues_count: number;
    uncited_issues_count: number;
    cited_reopen_rate: number | null;
    uncited_reopen_rate: number | null;
    unmatched_escalated_count: number;
    conflicts_count: number;
    conflicts: PrecedentConflictPair[];
    top_cited: Array<RulingPrecedentItem & { observed_issues?: number; reopen_rate?: number | null }>;
    by_defect_code: Array<{
        defect_code: string;
        uncited_count: number;
        cited_count: number;
        uncited_reopen_rate: number | null;
        cited_reopen_rate: number | null;
    }>;
}

export interface PrecedentMatchResponse {
    task_id: number | null;
    extracted_tags: string[];
    matches: RulingPrecedentItem[];
    library: RulingPrecedentItem[];
    conflicts: PrecedentConflictPair[];
    summary: PrecedentSummary | null;
}

export interface ThreeWayDiffCounts {
    total_objects: number;
    unchanged: number;
    good_work: number;
    missed_error: number;
    made_worse_reverted: number;
    disagreement: number;
}

export interface ThreeWayDiffMatrixPayload {
    evaluable?: boolean;
    jobs_evaluated?: number;
    disagreement_jobs?: number;
    counts: ThreeWayDiffCounts;
    qc_diff_total: number;
    qc_diff_rate: number;
    missed_error_rate: number;
    by_axis: Record<
        string,
        {
            good_work: number;
            missed_error: number;
            made_worse_reverted: number;
            disagreement: number;
            qc_diff_total: number;
            qc_diff_rate: number;
        }
    >;
    directional_patterns?: Record<
        string,
        {
            count: number;
            mean: number;
            mean_abs: number;
            directional_consistency: number;
            classification: 'systematic_misunderstanding' | 'scattered_slip';
        }
    >;
    disagreement_candidates?: Array<{
        track_id: string;
        frame: number;
        label: string;
        axes: string[];
    }>;
}

export interface ReviewerConsistencyPayload {
    l1_vs_l2_jobs: number;
    l1_vs_l2_escape_total: number;
    l1_vs_l2_mean_escape_rate: number | null;
    shared_ruling_groups: number;
    agreeing_ruling_groups: number;
    ruling_agreement_rate: number | null;
    disagreeing_groups: Array<{
        group: string;
        calls: number;
        distinct_rulings: string[];
    }>;
}

export interface TeamQualityInsights {
    task_id?: number | null;
    three_way_diff: ThreeWayDiffMatrixPayload;
    precedent_metrics: PrecedentSummary;
    reviewer_consistency: ReviewerConsistencyPayload;
}

const CONTEXT_TAG_RULES: Array<[string, string[]]> = [
    ['occluded', ['occlud', 'blocked', 'hidden', 'partial', 'che khuất', 'khuất']],
    ['sparse_points', ['sparse', 'few points', 'low points', 'weak return', 'thưa điểm', 'ít điểm']],
    ['trailer', ['trailer', 'semi', 'articulated', 'hitch', 'rơ-moóc', 'đầu kéo']],
    ['edge_of_range', ['edge of range', 'far', 'distant', 'long range', 'boundary', 'xa tầm', 'rìa tầm']],
    ['truncated', ['truncat', 'cutoff', 'cut off', 'clipped', 'cắt khuất', 'bị cắt']],
    ['ground_clip', ['ground', 'z-min', 'sunk', 'floating', 'curb', 'mặt đất', 'chìm đất', 'lơ lửng']],
    ['flipped_heading', ['flip', '180', 'reverse', 'backward', 'yaw', 'heading', 'ngược hướng', 'quay ngược']],
];

export function extractContextTags(input: {
    label?: string | null;
    occluded?: boolean | null;
    points?: number[] | null;
    text?: string | null;
}): string[] {
    const out: string[] = [];
    const push = (tag: string): void => {
        const clean = tag.trim().toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_+|_+$/g, '');
        if (clean && !out.includes(clean)) out.push(clean);
    };
    if (input.occluded) push('occluded');
    if (Array.isArray(input.points) && input.points.length >= 2) {
        const dist = Math.hypot(Number(input.points[0]) || 0, Number(input.points[1]) || 0);
        if (dist >= 50) push('edge_of_range');
    }
    if (input.label) push(input.label);
    const hay = String(input.text || '').toLowerCase();
    if (hay) {
        for (const [tag, needles] of CONTEXT_TAG_RULES) {
            if (needles.some((n) => hay.includes(n))) push(tag);
        }
    }
    return out;
}

export function formatPrecedentBadgeText(prec: { code?: string; decision?: string } | null | undefined): string {
    if (!prec?.code) return '';
    const summary = String(prec.decision || '').trim();
    return summary ? `${prec.code} · ${summary.slice(0, 72)}${summary.length > 72 ? '…' : ''}` : prec.code;
}

export async function fetchPrecedentMatches(opts: {
    taskId?: number | null;
    defectCode?: string;
    label?: string;
    tags?: string[];
    q?: string;
    limit?: number;
}): Promise<PrecedentMatchResponse> {
    const core = getCore();
    const params: Record<string, string | number> = {
        limit: opts.limit ?? 3,
    };
    if (typeof opts.taskId === 'number' && opts.taskId > 0) params.task_id = opts.taskId;
    if (opts.defectCode) params.defect_code = opts.defectCode;
    if (opts.label) params.label = opts.label;
    if (opts.tags && opts.tags.length > 0) params.tags = opts.tags.join(',');
    if (opts.q) params.q = opts.q;
    const resp = await core.server.request(
        `${core.config.backendAPI}/server/precedents/`,
        { method: 'GET', params },
    ) as { data: PrecedentMatchResponse };
    return resp.data;
}

export async function createPrecedent(payload: {
    task_id?: number | null;
    source_issue_id?: number | null;
    code?: string;
    defect_code?: string;
    object_label?: string;
    situation_tags?: string[];
    decision: string;
    guideline_rule?: string;
    before_after_example?: Record<string, any>;
    conflict_group?: string;
}): Promise<RulingPrecedentItem> {
    const core = getCore();
    const resp = await core.server.request(
        `${core.config.backendAPI}/server/precedents/`,
        { method: 'POST', data: payload },
    ) as { data: RulingPrecedentItem };
    return resp.data;
}

export async function citePrecedentOnIssue(
    issueId: number,
    payload: { precedent_id?: number; precedent_code?: string; unmatched_escalated?: boolean },
): Promise<any> {
    const core = getCore();
    const resp = await core.server.request(
        `${core.config.backendAPI}/issues/${issueId}/cite-precedent/`,
        { method: 'POST', data: payload },
    ) as { data: any };
    return resp.data;
}

export async function fetchTeamQualityInsights(opts?: { taskId?: number }): Promise<TeamQualityInsights> {
    const core = getCore();
    const params: Record<string, number> = {};
    if (typeof opts?.taskId === 'number') params.task_id = opts.taskId;
    const resp = await core.server.request(
        `${core.config.backendAPI}/server/three-way-analytics/`,
        { method: 'GET', params },
    ) as { data: TeamQualityInsights };
    return resp.data;
}
