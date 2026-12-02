// Copyright (C) CVAT.ai Corporation
//
// SPDX-License-Identifier: MIT

import { createAction, ThunkAction } from 'utils/redux';
import { DimensionType, getCore } from 'cvat-core-wrapper';
import { NewIssueSource } from 'reducers';
import { ReviewActionTypes, reviewActions } from 'actions/review-actions';
import { bindIssuePositionToShape, bindIssuePositionToTrack } from './utils/issue-track';
import {
    ADDRESSED_MARKER,
    CONSENSUS_BASIS_TAG,
    CUSTOMER_BASIS_TAG,
    NOT_AN_ISSUE_MARKER,
    PRELABEL_FP_MARKER,
    QC_FIXED_MARKER,
    REOPENED_MARKER,
    UNCLEAR_MARKER,
    isResolutionComment,
} from './utils/issue-resolution';
import { formatFramesTag, formatParamsTag } from './utils/issue-params';

const cvat = getCore();

export const SET_REVIEW_ISSUES = 'cvat_ext/SET_REVIEW_ISSUES';
export const ADD_OPTIMISTIC_3D_ISSUE = 'cvat_ext/ADD_OPTIMISTIC_3D_ISSUE';
export const REMOVE_OPTIMISTIC_3D_ISSUE = 'cvat_ext/REMOVE_OPTIMISTIC_3D_ISSUE';

let nextOptimisticIssueSeq = 1;

type QcTransitionType =
    | 'resolve'
    | 'reopen'
    | 'addressed'
    | 'reject_fix'
    | 'not_an_issue'
    | 'dismiss_prelabel_fp'
    | 'unclear'
    | 'qc_fixed'
    | 'resolve_consensus'
    | 'resolve_customer'
    | 'adjudicate_ruling'
    | 'edit_defect';

interface QcTransitionResponse {
    id: number;
    resolved: boolean;
    frame?: number;
    position?: number[];
    comment: Record<string, any> | null;
    issue_category?: 'prelabel' | 'human_qc';
    issue_source?: 'preqc' | 'preqc_external' | 'auto' | 'manual' | 'clarification';
    defect_code?: string;
    is_dismissed_fp?: boolean;
    dismissed_by?: string | null;
    dismiss_reason?: string;
    dismissed_at?: string | null;
    resolution_basis?: 'consensus' | 'customer' | null;
    ruling_label?: string;
    ruling_attributes?: Record<string, any> | null;
    ruling_note?: string;
    job_returned?: boolean;
    pipeline_step?: string;
}

function applyAtomicTransitionToIssue(
    issue: any,
    data: QcTransitionResponse,
    transition?: QcTransitionType,
): void {
    const internal = Object.getOwnPropertyDescriptor(issue, '__internal')?.get?.();
    if (transition === 'edit_defect') {
        if (internal) {
            internal.resolved = Boolean(data.resolved);
            if (Array.isArray(data.position) && data.position.length > 0) {
                internal.position = [...data.position];
            }
            if (typeof data.frame === 'number') {
                internal.frame = data.frame;
            }
            if (data.comment) {
                if (cvat.classes?.Comment) {
                    const updated = new cvat.classes.Comment(data.comment);
                    if (Array.isArray(internal.comments) && internal.comments.length > 0) {
                        internal.comments[0] = updated;
                    } else {
                        internal.comments = [updated];
                    }
                } else if (Array.isArray(internal.comments) && internal.comments.length > 0) {
                    internal.comments[0].message = data.comment.message;
                }
            }
        } else if (issue && typeof issue === 'object') {
            if (Array.isArray(data.position) && data.position.length > 0) {
                issue.position = [...data.position];
            }
            if (typeof data.frame === 'number') {
                issue.frame = data.frame;
            }
            if (data.comment && Array.isArray(issue.comments)) {
                if (issue.comments.length > 0) {
                    issue.comments[0] = { ...issue.comments[0], ...data.comment };
                } else {
                    issue.comments = [{ ...data.comment }];
                }
            }
        }
    } else if (internal) {
        internal.resolved = Boolean(data.resolved);
        if (data.comment && cvat.classes?.Comment) {
            if (!Array.isArray(internal.comments)) {
                internal.comments = [];
            }
            internal.comments.push(new cvat.classes.Comment(data.comment));
        }
    }
    if (issue && typeof issue === 'object' && data.issue_category) {
        issue.__qcCategoryMeta = {
            category: data.issue_category,
            source: data.issue_source || 'manual',
            defect_code: data.defect_code || '',
            is_dismissed_fp: Boolean(data.is_dismissed_fp),
            dismissed_by: data.dismissed_by ?? null,
            dismiss_reason: data.dismiss_reason ?? '',
            dismissed_at: data.dismissed_at ?? null,
        };
    }
}

async function runAtomicServerTransition(
    issue: any,
    transition: QcTransitionType,
    detail?: string,
    extraPayload?: Record<string, any>,
): Promise<QcTransitionResponse | null> {
    if (typeof issue?.id !== 'number' || issue.id < 0 || !cvat.server?.request) {
        return null;
    }
    const payload: Record<string, any> = { transition, ...(extraPayload || {}) };
    if (detail && detail.trim()) {
        payload.detail = detail.trim();
    }
    const response: any = await cvat.server.request(
        `${cvat.config.backendAPI}/issues/${issue.id}/qc-transition`,
        {
            method: 'POST',
            data: payload,
        },
    );
    const data = response.data as QcTransitionResponse;
    applyAtomicTransitionToIssue(issue, data, transition);
    return data;
}

// Starts an issue in 2D or 3D. 2D positions are reduced to their convex hull.
// 3D positions are cuboid poses ([x, y, z, rx, ry, rz, sx, sy, sz, ...]) kept intact,
// and an issue opened for a saved track or shape binds its serverID in padding slots 10/11.
export const startIssueAsync = (
    position: number[],
    source = NewIssueSource.ISSUE_TOOL,
    trackServerID: number | null = null,
    shapeServerID: number | null = null,
): ThunkAction => async (dispatch, getState) => {
    const dimension = getState().annotation.job.instance?.dimension;

    let issuePosition = position;
    if (dimension !== DimensionType.DIMENSION_3D) {
        issuePosition = cvat.classes.Issue.hull(position);
    } else if (trackServerID !== null) {
        issuePosition = bindIssuePositionToTrack(position, trackServerID);
    } else if (shapeServerID !== null) {
        issuePosition = bindIssuePositionToShape(position, shapeServerID);
    }

    dispatch(createAction(ReviewActionTypes.START_ISSUE, { position: issuePosition, source }));
};

function createIssueTransitionThunk(
    transition: QcTransitionType,
    optimisticAction: (id: number) => any,
    successAction: () => any,
    failedAction: (error: any) => any,
    fallback: (issue: any, user: any, detail?: string) => Promise<void>,
): (id: number, detail?: string) => ThunkAction<Promise<void>> {
    return (id: number, detail?: string): ThunkAction<Promise<void>> => async (dispatch, getState) => {
        const state = getState();
        const { auth: { user }, review: { issues } } = state;
        try {
            dispatch(optimisticAction(id));
            const [issue] = (issues || []).filter((_issue: any): boolean => _issue.id === id);
            if (!issue) {
                throw new Error(`Issue #${id} not found`);
            }
            if (!(await runAtomicServerTransition(issue, transition, detail))) {
                await fallback(issue, user, detail);
            }
            dispatch(successAction());
        } catch (error) {
            dispatch(failedAction(error));
            throw error;
        }
    };
}

export const resolveIssueQCAsync = createIssueTransitionThunk(
    'resolve',
    reviewActions.resolveIssue,
    reviewActions.resolveIssueSuccess,
    reviewActions.resolveIssueFailed,
    async (issue, user, detail) => {
        if (detail && detail.trim()) {
            await issue.comment({ message: `[RESOLVED] ${detail.trim()}`, owner: user });
        }
        await issue.resolve(user);
    },
);

export const reopenIssueQCAsync = createIssueTransitionThunk(
    'reopen',
    reviewActions.reopenIssue,
    reviewActions.reopenIssueSuccess,
    reviewActions.reopenIssueFailed,
    async (issue, user) => {
        if ((issue.comments || []).some((comment: any) => isResolutionComment(comment.message))) {
            await issue.comment({ message: REOPENED_MARKER, owner: user });
        }
        if (issue.resolved) {
            await issue.reopen(user);
        }
    },
);

export const markIssueAddressedAsync = createIssueTransitionThunk(
    'addressed',
    reviewActions.commentIssue,
    reviewActions.commentIssueSuccess,
    reviewActions.commentIssueFailed,
    async (issue, user, detail) => {
        const msg = detail && detail.trim() ? `${ADDRESSED_MARKER} ${detail.trim()}` : ADDRESSED_MARKER;
        await issue.comment({ message: msg, owner: user });
    },
);

export const rejectIssueFixAsync = createIssueTransitionThunk(
    'reject_fix',
    reviewActions.reopenIssue,
    reviewActions.reopenIssueSuccess,
    reviewActions.reopenIssueFailed,
    async (issue, user) => { await issue.comment({ message: REOPENED_MARKER, owner: user }); },
);

export const markNotAnIssueAsync = createIssueTransitionThunk(
    'not_an_issue',
    reviewActions.resolveIssue,
    reviewActions.resolveIssueSuccess,
    reviewActions.resolveIssueFailed,
    async (issue, user) => {
        await issue.comment({ message: NOT_AN_ISSUE_MARKER, owner: user });
        if (!issue.resolved) {
            await issue.resolve(user);
        }
    },
);

export const dismissPrelabelIssueFpAsync = createIssueTransitionThunk(
    'dismiss_prelabel_fp',
    reviewActions.resolveIssue,
    reviewActions.resolveIssueSuccess,
    reviewActions.resolveIssueFailed,
    async (issue, user, detail) => {
        const msg = detail && detail.trim() ? `${PRELABEL_FP_MARKER} ${detail.trim()}` : PRELABEL_FP_MARKER;
        await issue.comment({ message: msg, owner: user });
        if (!issue.resolved) {
            await issue.resolve(user);
        }
    },
);

export const markIssueUnclearAsync = createIssueTransitionThunk(
    'unclear',
    reviewActions.commentIssue,
    reviewActions.commentIssueSuccess,
    reviewActions.commentIssueFailed,
    async (issue, user, detail) => {
        const msg = detail && detail.trim() ? `${UNCLEAR_MARKER} ${detail.trim()}` : UNCLEAR_MARKER;
        await issue.comment({ message: msg, owner: user });
    },
);

export const markIssueQcFixedAsync = createIssueTransitionThunk(
    'qc_fixed',
    reviewActions.resolveIssue,
    reviewActions.resolveIssueSuccess,
    reviewActions.resolveIssueFailed,
    async (issue, user, detail) => {
        const msg = detail && detail.trim() ? `${QC_FIXED_MARKER} ${detail.trim()}` : QC_FIXED_MARKER;
        await issue.comment({ message: msg, owner: user });
        if (!issue.resolved) {
            await issue.resolve(user);
        }
    },
);

export const resolveIssueConsensusAsync = (
    id: number,
    detail?: string,
    confirmNoObject = false,
): ThunkAction<Promise<void>> => async (dispatch, getState) => {
    const state = getState();
    const { auth: { user }, review: { issues } } = state;
    try {
        dispatch(reviewActions.resolveIssue(id));
        const [issue] = issues.filter((_issue: any): boolean => _issue.id === id);
        const extra = confirmNoObject ? { confirm_no_object: true } : undefined;
        if (!(await runAtomicServerTransition(issue, 'resolve_consensus', detail, extra))) {
            const suffix = detail && detail.trim() ? `: ${detail.trim()}` : '';
            await issue.comment({
                message: `[RESOLVED]${CONSENSUS_BASIS_TAG} Estimation accepted with consensus${suffix}`,
                owner: user,
            });
            if (!issue.resolved) {
                await issue.resolve(user);
            }
        }
        dispatch(reviewActions.resolveIssueSuccess());
    } catch (error) {
        dispatch(reviewActions.resolveIssueFailed(error));
        throw error;
    }
};

export const resolveIssueCustomerAsync = (
    id: number,
    detail?: string,
    confirmNoObject = false,
): ThunkAction<Promise<void>> => async (dispatch, getState) => {
    const state = getState();
    const { auth: { user }, review: { issues } } = state;
    try {
        dispatch(reviewActions.resolveIssue(id));
        const [issue] = issues.filter((_issue: any): boolean => _issue.id === id);
        const extra = confirmNoObject ? { confirm_no_object: true } : undefined;
        if (!(await runAtomicServerTransition(issue, 'resolve_customer', detail, extra))) {
            const suffix = detail && detail.trim() ? `: ${detail.trim()}` : '';
            await issue.comment({
                message: `[RESOLVED]${CUSTOMER_BASIS_TAG} Estimation accepted from customer${suffix}`,
                owner: user,
            });
            if (!issue.resolved) {
                await issue.resolve(user);
            }
        }
        dispatch(reviewActions.resolveIssueSuccess());
    } catch (error) {
        dispatch(reviewActions.resolveIssueFailed(error));
        throw error;
    }
};

export const adjudicateIssueRulingAsync = (
    id: number,
    options: {
        rulingLabel: string;
        rulingAttributes?: Record<string, any>;
        detail?: string;
        returnJobToAnnotator?: boolean;
        promoteToPrecedent?: boolean;
        guidelineRule?: string;
        situationTags?: string[];
        beforeAfterExample?: Record<string, any>;
    },
): ThunkAction<Promise<QcTransitionResponse | null>> => async (dispatch, getState) => {
    const state = getState();
    const { auth: { user }, review: { issues } } = state;
    try {
        dispatch(reviewActions.reopenIssue(id));
        const [issue] = issues.filter((_issue: any): boolean => _issue.id === id);
        const extra: Record<string, any> = {
            ruling_label: options.rulingLabel.trim(),
            return_job_to_annotator: Boolean(options.returnJobToAnnotator),
        };
        if (options.rulingAttributes && Object.keys(options.rulingAttributes).length > 0) {
            extra.ruling_attributes = options.rulingAttributes;
        }
        if (options.promoteToPrecedent) {
            extra.promote_to_precedent = true;
        }
        if (options.guidelineRule?.trim()) {
            extra.guideline_rule = options.guidelineRule.trim();
        }
        if (options.situationTags && options.situationTags.length > 0) {
            extra.situation_tags = options.situationTags;
        }
        if (options.beforeAfterExample && Object.keys(options.beforeAfterExample).length > 0) {
            extra.before_after_example = options.beforeAfterExample;
        }
        const res = await runAtomicServerTransition(issue, 'adjudicate_ruling', options.detail, extra);
        if (!res && issue) {
            const suffix = options.detail?.trim() ? ` — ${options.detail.trim()}` : '';
            await issue.comment({
                message: `${REOPENED_MARKER}[RULING:class=${options.rulingLabel.trim()}] Ruling: Set label to "${options.rulingLabel.trim()}"${suffix}`,
                owner: user,
            });
            if (issue.resolved) {
                await issue.reopen(user);
            }
        }
        dispatch(reviewActions.reopenIssueSuccess());
        return res;
    } catch (error) {
        dispatch(reviewActions.reopenIssueFailed(error));
        throw error;
    }
};

export interface Edit3DIssueOptions {
    code: string;
    severity?: 'minor' | 'major' | 'critical' | null;
    message: string;
    params?: Record<string, string>;
    frames?: number[];
    position?: number[];
    frame?: number | null;
}

export const editIssueQCAsync = (
    id: number,
    options: Edit3DIssueOptions,
): ThunkAction<Promise<QcTransitionResponse | null>> => async (dispatch, getState) => {
    const state = getState();
    const {
        review: { issues },
        annotation: {
            job: { instance: jobInstance } = {},
            player: { frame: { number: currentFrame = 0 } = {} } = {},
        } = {},
    } = state as any;
    try {
        dispatch(reviewActions.commentIssue(id));
        const [issue] = (issues || []).filter((_issue: any): boolean => _issue.id === id);
        if (!issue) {
            throw new Error(`Issue #${id} not found`);
        }
        const extra: Record<string, any> = {
            defect_code: options.code,
            message: options.message,
            params: options.params || {},
            frames: Array.isArray(options.frames) ? options.frames : [],
        };
        if (options.severity && ['minor', 'major', 'critical'].includes(options.severity)) {
            extra.severity = options.severity;
        }
        if (Array.isArray(options.position) && options.position.length > 0) {
            extra.position = options.position;
        }
        if (typeof options.frame === 'number' && Number.isInteger(options.frame)) {
            extra.frame = options.frame;
        }
        const res = await runAtomicServerTransition(issue, 'edit_defect', undefined, extra);
        const liveJob = getState()?.annotation?.job?.instance;
        const liveFrame = getState()?.annotation?.player?.frame?.number ?? currentFrame;
        if (liveJob && liveJob.id === jobInstance?.id && typeof liveJob.issues === 'function') {
            try {
                const allIssues = await liveJob.issues();
                if (getState()?.annotation?.job?.instance?.id === liveJob.id && Array.isArray(allIssues)) {
                    dispatch({ type: SET_REVIEW_ISSUES, payload: { issues: allIssues, frame: liveFrame } });
                }
            } catch {
                // Local in-place mutation already applied
            }
        }
        dispatch(reviewActions.commentIssueSuccess());
        return res;
    } catch (error) {
        dispatch(reviewActions.commentIssueFailed(error));
        throw error;
    }
};

// Programmatic 3D issue creation directly from 3D review card
export const create3DIssueAsync = (
    position: number[],
    code: string,
    message: string,
    trackServerID: number | null = null,
    shapeServerID: number | null = null,
    // The code's taxonomy severity. The server keeps the higher of this and the code's default,
    // so hard-coding "major" (as before) made every "minor" defect blocking.
    severity: string | null = null,
    params?: Record<string, string>,
    frames?: number[],
    frameOverride: number | null = null,
): ThunkAction<Promise<any>> => async (dispatch, getState) => {
    const state = getState();
    const {
        annotation: {
            player: {
                frame: { number: frameNumber },
            },
            job: {
                instance: jobInstance,
            },
        },
    } = state;

    if (!jobInstance) {
        return null;
    }

    let issuePosition = position;
    if (trackServerID !== null) {
        issuePosition = bindIssuePositionToTrack(position, trackServerID);
    } else if (shapeServerID !== null) {
        issuePosition = bindIssuePositionToShape(position, shapeServerID);
    }

    const issueFrame = typeof frameOverride === 'number' && Number.isInteger(frameOverride) ?
        frameOverride : frameNumber;

    const sev = severity && ['critical', 'major', 'minor'].includes(severity) ? `[${severity}]` : '';
    const paramsSuffix = formatParamsTag(params);
    const framesSuffix = trackServerID !== null ? '' : formatFramesTag(frames);
    const fullMessage = `[${code}]${sev} ${message}${paramsSuffix}${framesSuffix}`.trim();

    const tempId = -(Date.now() * 100 + (nextOptimisticIssueSeq++ % 100));
    let optimisticInserted = false;
    try {
        if (cvat.classes?.Issue) {
            const optimisticIssue = new cvat.classes.Issue({
                id: tempId,
                job: jobInstance.id,
                frame: issueFrame,
                position: issuePosition,
                resolved: false,
                owner: state.auth?.user,
                comments: [{ id: tempId, message: fullMessage, owner: state.auth?.user }],
            });
            dispatch({
                type: ADD_OPTIMISTIC_3D_ISSUE,
                payload: { issue: optimisticIssue, frame: frameNumber },
            });
            optimisticInserted = true;
        }
    } catch {
        // Headless/stub fallback without full Issue constructor
    }

    try {
        const issue = new cvat.classes.Issue({
            job: jobInstance.id,
            frame: issueFrame,
            position: issuePosition,
        });

        const savedIssue = await jobInstance.openIssue(issue, fullMessage);
        const liveState = getState();
        const liveJobId = liveState.annotation?.job?.instance?.id;
        const liveFrame = liveState.annotation.player.frame.number;
        if (optimisticInserted && liveJobId === jobInstance.id) {
            dispatch({
                type: REMOVE_OPTIMISTIC_3D_ISSUE,
                payload: { tempId, frame: liveFrame },
            });
        }
        if (liveJobId === jobInstance.id) {
            dispatch(reviewActions.finishIssueSuccess(liveFrame, savedIssue));
        }
        return savedIssue;
    } catch (error) {
        const liveState = getState();
        if (optimisticInserted && liveState.annotation?.job?.instance?.id === jobInstance.id) {
            const liveFrame = liveState.annotation.player.frame.number;
            dispatch({
                type: REMOVE_OPTIMISTIC_3D_ISSUE,
                payload: { tempId, frame: liveFrame },
            });
        }
        dispatch(reviewActions.finishIssueFailed(error));
        throw error;
    }
};

export const commentIssueQCAsync = (
    id: number,
    messageText: string,
): ThunkAction<Promise<void>> => async (dispatch, getState) => {
    const trimmed = messageText.trim();
    if (!trimmed) return;
    const state = getState();
    const {
        auth: { user },
        review: { issues },
    } = state;
    try {
        dispatch(reviewActions.commentIssue(id));
        const [issue] = issues.filter((_issue: any): boolean => _issue.id === id);
        if (!issue) {
            throw new Error(`Issue #${id} not found`);
        }
        await issue.comment({ message: trimmed, owner: user });
        dispatch(reviewActions.commentIssueSuccess());
    } catch (error) {
        dispatch(reviewActions.commentIssueFailed(error));
        throw error;
    }
};

export const deleteIssueQCAsync = (
    id: number,
): ThunkAction<Promise<void>> => async (dispatch, getState) => {
    const state = getState();
    const {
        review: { issues },
        annotation: {
            player: {
                frame: { number: frameNumber },
            },
        },
    } = state;
    try {
        const [issue] = issues.filter((_issue: any): boolean => _issue.id === id);
        if (!issue) {
            throw new Error(`Issue #${id} not found`);
        }
        await issue.delete();
        dispatch(reviewActions.removeIssueSuccess(id, frameNumber));
    } catch (error) {
        dispatch(reviewActions.removeIssueFailed(error));
        throw error;
    }
};

export const clearJobIssuesQCAsync = (
    jobId: number,
): ThunkAction<Promise<{ deleted: number }>> => async (dispatch, getState) => {
    const response: any = await cvat.server.request(
        `${cvat.config.backendAPI}/jobs/${jobId}/issues/clear`,
        { method: 'POST' },
    );
    const currentFrame = getState().annotation.player.frame.number;
    dispatch({ type: SET_REVIEW_ISSUES, payload: { issues: [], frame: currentFrame } });
    return { deleted: Number(response.data?.deleted ?? 0) };
};

// Runs automated rule evaluation and syncs keyframe issues
export const runAutoDetect3DDefectsAsync = (
    jobId: number,
    thresholds?: Record<string, any>,
): ThunkAction<Promise<any>> => async (dispatch, getState) => {
    const response: any = await cvat.server.request(
        `${cvat.config.backendAPI}/jobs/${jobId}/auto-detect-defects`,
        {
            method: 'POST',
            data: { thresholds },
        },
    );
    const state = getState();
    const jobInstance = state.annotation.job.instance;
    const currentFrame = state.annotation.player.frame.number;
    if (jobInstance) {
        const issues = await jobInstance.issues();
        dispatch({ type: SET_REVIEW_ISSUES, payload: { issues, frame: currentFrame } });
    }
    return response.data;
};

// Runs Pre-QC S0 baseline capture + FMT-* / rule gate check
export const runPreQcIngestAsync = (
    jobId: number,
    options?: { capture_s0?: boolean; auto_file_issues?: boolean },
): ThunkAction<Promise<any>> => async (dispatch, getState) => {
    const response: any = await cvat.server.request(
        `${cvat.config.backendAPI}/jobs/${jobId}/preqc-ingest`,
        {
            method: 'POST',
            data: {
                capture_s0: options?.capture_s0 ?? true,
                auto_file_issues: options?.auto_file_issues ?? true,
            },
        },
    );
    const state = getState();
    const jobInstance = state.annotation?.job?.instance;
    const currentFrame = state.annotation?.player?.frame?.number ?? 0;
    if (jobInstance && typeof jobInstance.issues === 'function') {
        const issues = await jobInstance.issues();
        dispatch({ type: SET_REVIEW_ISSUES, payload: { issues, frame: currentFrame } });
    }
    return response.data;
};

// Executes a Dept Head registered custom Pre-labelling or Automated QA tool
export const executeCustomJobToolAsync = (
    jobId: number,
    toolId: string,
    params?: Record<string, any>,
): ThunkAction<Promise<any>> => async (dispatch, getState) => {
    const response: any = await cvat.server.request(
        `${cvat.config.backendAPI}/jobs/${jobId}/tools/${encodeURIComponent(toolId)}/execute`,
        {
            method: 'POST',
            data: params ? { params } : {},
        },
    );
    const data = response.data;
    const state = getState();
    const jobInstance = state.annotation?.job?.instance;
    const currentFrame = state.annotation?.player?.frame?.number ?? 0;
    if (jobInstance && jobInstance.id === jobId && data?.status === 'completed') {
        if ((Number(data.imported_tracks) > 0 || Number(data.imported_shapes) > 0) && jobInstance.annotations?.clear) {
            try {
                await jobInstance.annotations.clear({ reload: true });
            } catch {
                // Best-effort cache reload before UI fetchAnnotationsAsync
            }
        }
        if (getState().annotation?.job?.instance?.id === jobId && typeof jobInstance.issues === 'function') {
            const issues = await jobInstance.issues();
            if (getState().annotation?.job?.instance?.id === jobId) {
                dispatch({ type: SET_REVIEW_ISSUES, payload: { issues, frame: getState().annotation?.player?.frame?.number ?? currentFrame } });
            }
        }
    }
    return data;
};

// Performs atomic bulk transitions across filtered or selected job issues
export const bulkTransitionIssuesQCAsync = (
    jobId: number,
    transition: 'resolve' | 'reopen' | 'addressed' | 'not_an_issue' | 'unclear',
    issueIds?: number[],
    filterStatus?: string,
): ThunkAction<Promise<any>> => async (dispatch, getState) => {
    const response: any = await cvat.server.request(
        `${cvat.config.backendAPI}/jobs/${jobId}/issues/bulk-qc-transition`,
        {
            method: 'POST',
            data: {
                transition,
                issue_ids: issueIds,
                filter_status: filterStatus,
            },
        },
    );
    const state = getState();
    const jobInstance = state.annotation.job.instance;
    const currentFrame = state.annotation.player.frame.number;
    if (jobInstance && jobInstance.id === jobId && typeof jobInstance.issues === 'function') {
        const issues = await jobInstance.issues();
        if (getState().annotation?.job?.instance?.id === jobId) {
            dispatch({ type: SET_REVIEW_ISSUES, payload: { issues, frame: getState().annotation.player.frame.number ?? currentFrame } });
        }
    }
    return response.data;
};

// Performs atomic bulk creation of 3D issues (e.g. multi-defect selection from 3D context menu)
export interface BulkCreate3DIssueItem {
    position: number[];
    code: string;
    message: string;
    frame: number;
    severity?: string | null;
    params?: Record<string, string>;
    frames?: number[];
    qc_fixed?: boolean;
    fix_detail?: string;
    metric_delta?: Record<string, any>;
}

export const bulkCreate3DIssuesAsync = (
    jobId: number,
    issues: BulkCreate3DIssueItem[],
): ThunkAction<Promise<any>> => async (dispatch, getState) => {
    const response: any = await cvat.server.request(
        `${cvat.config.backendAPI}/jobs/${jobId}/issues/bulk-create`,
        {
            method: 'POST',
            data: { issues },
        },
    );
    const state = getState();
    const jobInstance = state.annotation.job.instance;
    const currentFrame = state.annotation.player.frame.number;
    if (jobInstance && jobInstance.id === jobId && typeof jobInstance.issues === 'function') {
        const allIssues = await jobInstance.issues();
        if (getState().annotation?.job?.instance?.id === jobId) {
            dispatch({ type: SET_REVIEW_ISSUES, payload: { issues: allIssues, frame: getState().annotation.player.frame.number ?? currentFrame } });
        }
    }
    return response.data;
};

export type QcStageTransitionAction =
    | 'advance'
    | 'reject'
    | 'start_work'
    | 'submit_for_review'
    | 'return_for_rework'
    | 'return_to_annotator'
    | 'recall_from_annotator'
    | 'escalate_l2'
    | 'accept_l1'
    | 'accept_final';

export const transitionJobStageQCAsync = (
    jobId: number,
    action: QcStageTransitionAction,
    reason?: string,
): ThunkAction<Promise<any>> => async (dispatch, getState) => {
    try {
        await cvat.logger?.save?.();
    } catch {
        // Best-effort telemetry flush before server gate evaluation
    }
    const response: any = await cvat.server.request(
        `${cvat.config.backendAPI}/jobs/${jobId}/qc-stage-transition`,
        {
            method: 'POST',
            data: { action, ...(reason ? { reason } : {}) },
        },
    );
    const currentJob = getState()?.annotation?.job?.instance;
    if (currentJob && currentJob.id === jobId) {
        try {
            if (typeof (currentJob as any).reinit === 'function') {
                const nextAssigneeId = response.data?.assignee_id;
                let resolvedAssignee = nextAssigneeId ?
                    (currentJob.assignee?.id === nextAssigneeId ? currentJob.assignee : undefined) :
                    null;
                if (nextAssigneeId && !resolvedAssignee && typeof cvat.jobs?.get === 'function') {
                    try {
                        const [freshForAssignee] = (await cvat.jobs.get({ jobID: jobId })) || [];
                        if (freshForAssignee?.assignee?.id === nextAssigneeId) {
                            resolvedAssignee = freshForAssignee.assignee;
                        }
                    } catch {
                        // Ignore and keep assignee_id fallback
                    }
                }
                if (getState()?.annotation?.job?.instance?.id !== jobId) {
                    return response.data;
                }
                (currentJob as any).reinit({
                    ...response.data,
                    ...(resolvedAssignee !== undefined ? { assignee: resolvedAssignee } : {}),
                    labels: [],
                });
            }
            if (getState()?.annotation?.job?.instance?.id === jobId) {
                dispatch(createAction('UPDATE_JOB_SUCCESS', { job: currentJob }));
                if (typeof currentJob.issues === 'function') {
                    const allIssues = await currentJob.issues();
                    const liveState = getState();
                    if (liveState?.annotation?.job?.instance?.id === jobId) {
                        const currentFrame = liveState?.annotation?.player?.frame?.number ?? 0;
                        dispatch({ type: SET_REVIEW_ISSUES, payload: { issues: allIssues, frame: currentFrame } });
                    }
                }
            }
        } catch {
            // Non-blocking refresh fallback
        }
    } else if (typeof cvat.jobs?.get === 'function') {
        try {
            const jobs = await cvat.jobs.get({ jobID: jobId });
            const [refreshedJob] = jobs || [];
            if (refreshedJob) {
                dispatch(createAction('UPDATE_JOB_SUCCESS', { job: refreshedJob }));
            }
        } catch {
            // Non-blocking refresh fallback
        }
    }
    return response.data;
};
