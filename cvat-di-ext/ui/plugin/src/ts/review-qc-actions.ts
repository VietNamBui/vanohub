// Copyright (C) CVAT.ai Corporation
//
// SPDX-License-Identifier: MIT

import { createAction, ThunkAction } from 'utils/redux';
import { DimensionType, getCore } from 'cvat-core-wrapper';
import { NewIssueSource } from 'reducers';
import { ReviewActionTypes, reviewActions } from 'actions/review-actions';
import { bindIssuePositionToShape, bindIssuePositionToTrack } from './utils/issue-track';
import { formatFramesTag, formatParamsTag } from './utils/issue-params';

const cvat = getCore();

export const SET_REVIEW_ISSUES = 'cvat_ext/SET_REVIEW_ISSUES';
export const ADD_OPTIMISTIC_3D_ISSUE = 'cvat_ext/ADD_OPTIMISTIC_3D_ISSUE';
export const REMOVE_OPTIMISTIC_3D_ISSUE = 'cvat_ext/REMOVE_OPTIMISTIC_3D_ISSUE';

let nextOptimisticIssueSeq = 1;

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

// Programmatic 3D issue creation via stock CVAT `job.openIssue` (create-only).
export const create3DIssueAsync = (
    position: number[],
    code: string,
    message: string,
    trackServerID: number | null = null,
    shapeServerID: number | null = null,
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
