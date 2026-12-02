// Copyright (C) CVAT.ai Corporation
//
// SPDX-License-Identifier: MIT

import { useEffect, useState } from 'react';
import { useSelector } from 'react-redux';

import { CombinedState } from 'reducers';
import { Canvas3d } from 'cvat-canvas3d-wrapper';
import { Issue, ObjectState, ObjectType } from 'cvat-core-wrapper';
import { filter3DFrameIssues, getIssueShapeServerID, getIssueTrackServerID } from './utils/issue-track';
import { IssueStatus, getIssueStatus } from './utils/issue-resolution';
import { useCanvas3dBridge } from './canvas3d-bridge-di';
import { shallowEqual } from 'utils/redux';

export interface IssueMarker {
    id: number;
    position: [number, number, number];
    height: number;
    resolved: boolean;
    addressed: boolean;
    detached: boolean;
    selected?: boolean;
    ghostPoints?: number[];
}

export interface IssueGhostContext {
    jobId: number | null;
    canRenderGhost: boolean;
    selectedIssueId: number | null;
    ghostPointsByIssueId: Record<number, number[]>;
}

const ISSUE_GHOST_EVENT = 'cvat-ext:issue-ghost-context-updated';
let currentGhostContext: IssueGhostContext | null = null;

export function setIssueGhostContext(context: IssueGhostContext | null): void {
    if (!context || !context.canRenderGhost || context.jobId == null) {
        currentGhostContext = null;
    } else {
        currentGhostContext = {
            jobId: context.jobId,
            canRenderGhost: true,
            selectedIssueId: context.selectedIssueId ?? null,
            ghostPointsByIssueId: context.ghostPointsByIssueId || {},
        };
    }
    if (typeof window !== 'undefined' && typeof window.dispatchEvent === 'function') {
        window.dispatchEvent(new Event(ISSUE_GHOST_EVENT));
    }
}

export function getIssueGhostContext(): IssueGhostContext | null {
    return currentGhostContext;
}

function findBoundObjectForIssue(issue: Issue, states: ObjectState[]): ObjectState | undefined {
    const trackServerID = getIssueTrackServerID(issue.position);
    const shapeServerID = getIssueShapeServerID(issue.position);
    if (trackServerID !== null) {
        return states.find((state) => (
            state.objectType === ObjectType.TRACK && state.serverID === trackServerID
        ));
    }
    if (shapeServerID !== null) {
        return states.find((state) => (
            state.objectType === ObjectType.SHAPE && state.serverID === shapeServerID
        ));
    }
    return undefined;
}

function hasFiniteCoords(coords: unknown, minLen: number): boolean {
    if (!Array.isArray(coords) || coords.length < minLen) {
        return false;
    }
    for (let i = 0; i < minLen; i++) {
        if (typeof coords[i] !== 'number' || !Number.isFinite(coords[i])) {
            return false;
        }
    }
    return true;
}

export function makeMarker(
    issue: Issue,
    states: ObjectState[],
    ghostOptions?: { selected?: boolean; ghostPoints?: number[] },
): IssueMarker {
    // An issue of a track follows the track; if the track was deleted & redrawn, fall back to static pose
    const trackServerID = getIssueTrackServerID(issue.position);
    const matchedObject = findBoundObjectForIssue(issue, states);
    const points = (
        hasFiniteCoords(matchedObject?.points, 3) ? matchedObject!.points : issue.position
    ) as number[];
    const status = getIssueStatus(issue);
    const hasGhost = Boolean(
        ghostOptions?.selected &&
        Array.isArray(ghostOptions.ghostPoints) &&
        ghostOptions.ghostPoints.length >= 9,
    );

    const px = Number(points?.[0]);
    const py = Number(points?.[1]);
    const pz = Number(points?.[2]);
    const heightRaw = Number(points?.[8]);
    return {
        id: issue.id as number,
        position: [
            Number.isFinite(px) ? px : 0,
            Number.isFinite(py) ? py : 0,
            Number.isFinite(pz) ? pz : 0,
        ],
        height: Number.isFinite(heightRaw) ? heightRaw : 0,
        resolved: !!issue.resolved,
        addressed: status === IssueStatus.ADDRESSED,
        detached: trackServerID !== null && !matchedObject,
        selected: Boolean(ghostOptions?.selected),
        ghostPoints: hasGhost ? ghostOptions!.ghostPoints!.slice(0, 9) : undefined,
    };
}

export function build3DIssueMarkers(
    issues: Issue[],
    frame: number,
    states: ObjectState[],
    options?: {
        issuesHidden?: boolean;
        issuesResolvedHidden?: boolean;
        ghostContext?: IssueGhostContext | null;
        jobId?: number | null;
    },
): IssueMarker[] {
    if (options?.issuesHidden) {
        return [];
    }
    const ctx = options?.ghostContext ?? null;
    const allowGhost = Boolean(
        ctx &&
        ctx.canRenderGhost &&
        ctx.jobId != null &&
        options?.jobId != null &&
        ctx.jobId === options.jobId,
    );

    const selectedId = allowGhost ? ctx!.selectedIssueId : null;
    return filter3DFrameIssues(issues, frame, states)
        // "Hide closed issues" never hides the issue the reviewer has explicitly opened: L2 audits
        // closed issues, and their marker + QA/QC ghost box must still be drawn.
        .filter((issue: Issue) => !options?.issuesResolvedHidden || !issue.resolved || issue.id === selectedId)
        .filter((issue: Issue) => {
            const matchedObject = findBoundObjectForIssue(issue, states);
            if (hasFiniteCoords(matchedObject?.points, 3)) {
                return true;
            }
            const pos = issue.position;
            if (hasFiniteCoords(pos, 3)) {
                return true;
            }
            // Allow valid 2-element finite fallback coordinates (e.g. frame-level 3D issues) to render at z=0
            // while still rejecting non-finite (NaN/Infinity) or empty coordinate arrays.
            return Array.isArray(pos) && pos.length === 2 && hasFiniteCoords(pos, 2);
        })
        .map((issue: Issue) => {
            const issueId = issue.id as number;
            const isSelected = Boolean(allowGhost && ctx!.selectedIssueId === issueId);
            const ghostPoints = isSelected ? ctx!.ghostPointsByIssueId[issueId] : undefined;
            return makeMarker(issue, states, { selected: isSelected, ghostPoints });
        });
}

// Shows the issues of the current frame as pointers in the 3D canvas
export default function IssueMarkers3D(): null {
    const {
        canvasInstance, ready, issues, frame, states, issuesHidden, issuesResolvedHidden, jobID,
    } = useSelector((state: CombinedState) => ({
        canvasInstance: state.annotation.canvas.instance,
        ready: state.annotation.canvas.ready,
        issues: state.review.issues,
        frame: state.annotation.player.frame.number,
        states: state.annotation.annotations.states,
        issuesHidden: state.review.issuesHidden,
        issuesResolvedHidden: state.review.issuesResolvedHidden,
        jobID: state.annotation.job.instance?.id as number | undefined,
    }), shallowEqual);
    const [ghostVersion, setGhostVersion] = useState(0);
    const canvas3dInstance = canvasInstance instanceof Canvas3d ? canvasInstance : null;
    const canvasBridge = useCanvas3dBridge(canvas3dInstance);

    useEffect(() => {
        if (typeof window === 'undefined') {
            return undefined;
        }
        const onUpdate = (): void => setGhostVersion((v) => v + 1);
        window.addEventListener(ISSUE_GHOST_EVENT, onUpdate);
        return () => window.removeEventListener(ISSUE_GHOST_EVENT, onUpdate);
    }, []);

    useEffect(() => {
        if (!canvas3dInstance) {
            return;
        }

        const markers = build3DIssueMarkers(issues, frame, states, {
            issuesHidden,
            issuesResolvedHidden,
            ghostContext: currentGhostContext,
            jobId: jobID ?? null,
        });
        canvasBridge.setupIssueMarkers(markers);
    }, [canvas3dInstance, canvasBridge, ready, issues, frame, states, issuesHidden, issuesResolvedHidden, jobID, ghostVersion]);

    useEffect(() => () => {
        if (canvas3dInstance) {
            canvasBridge.clear();
        }
    }, [canvas3dInstance, canvasBridge]);

    return null;
}
