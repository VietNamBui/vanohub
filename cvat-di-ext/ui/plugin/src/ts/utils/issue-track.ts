// Copyright (C) CVAT.ai Corporation
//
// SPDX-License-Identifier: MIT

import {
    getCore, Issue, Job, ObjectState, ObjectType, ShapeType,
} from 'cvat-core-wrapper';
import { getIssueStatus, IssueStatus } from './issue-resolution';

// A 3D issue stores the pose of the cuboid it was opened for:
// [x, y, z, rx, ry, rz, sx, sy, sz, 0, trackID+1, shapeID+1, 0, 0, 0, 0].
// The padding is never read as geometry, so slots 10 and 11 keep the server ID + 1
// of the track or single-frame shape the issue belongs to (0 means "unbound").
// Positions MUST stay in JS number[] (IEEE-754 float64, exact up to 2^53 - 1) and
// NEVER pass through Float32Array (which corrupts IDs > 2^24 = 16,777,216).
const TRACK_ID_SLOT = 10;
const SHAPE_ID_SLOT = 11;
// Slots 12-15 are reserved padding, always 0 in a 3D cuboid position.
// A 2D polygon with the same length would have non-zero vertex coordinates there.
const PADDING_START = 12;

function assertFloat64ArrayOnly(position: unknown): asserts position is number[] {
    if (ArrayBuffer.isView(position)) {
        throw new TypeError('3D issue position must be a plain number[] (float64), never a TypedArray');
    }
    if (!Array.isArray(position)) {
        throw new TypeError('3D issue position must be an array of numbers');
    }
}

function validateServerIDForEncoding(serverID: number): number {
    if (!Number.isSafeInteger(serverID) || serverID < 0 || serverID >= Number.MAX_SAFE_INTEGER) {
        throw new RangeError(`Object serverID must be a safe non-negative integer, got ${serverID}`);
    }
    return serverID + 1;
}

function bindSlot(position: number[], targetSlot: number, clearSlot: number, serverID: number): number[] {
    assertFloat64ArrayOnly(position);
    const encoded = validateServerIDForEncoding(serverID);
    if (position.length <= targetSlot) {
        return position;
    }

    const bound = [...position];
    bound[targetSlot] = encoded;
    if (bound.length > clearSlot) {
        bound[clearSlot] = 0;
    }
    return bound;
}

export function bindIssuePositionToTrack(position: number[], trackServerID: number): number[] {
    return bindSlot(position, TRACK_ID_SLOT, SHAPE_ID_SLOT, trackServerID);
}

export function bindIssuePositionToShape(position: number[], shapeServerID: number): number[] {
    return bindSlot(position, SHAPE_ID_SLOT, TRACK_ID_SLOT, shapeServerID);
}

export function is3DCuboidPosition(position: unknown): position is number[] {
    if (ArrayBuffer.isView(position) || !Array.isArray(position) || position.length !== 16) {
        return false;
    }
    for (let i = PADDING_START; i < 16; i++) {
        if (position[i] !== 0) return false;
    }
    return true;
}

function getSlotServerID(position: number[] | undefined, slot: number): number | null {
    if (!is3DCuboidPosition(position)) return null;
    const otherSlot = slot === TRACK_ID_SLOT ? SHAPE_ID_SLOT : TRACK_ID_SLOT;
    const otherVal = position[otherSlot];
    if (typeof otherVal === 'number' && otherVal >= 1 && Number.isSafeInteger(otherVal)) {
        return null;
    }
    const value = position[slot];
    return typeof value === 'number' && value >= 1 && Number.isSafeInteger(value) ? value - 1 : null;
}

export function getIssueTrackServerID(position: number[] | undefined): number | null {
    return getSlotServerID(position, TRACK_ID_SLOT);
}

export function getIssueShapeServerID(position: number[] | undefined): number | null {
    return getSlotServerID(position, SHAPE_ID_SLOT);
}

function rotatePoint2d(x: number, y: number, angle = 0, cx = 0, cy = 0): [number, number] {
    if (!angle) {
        return [x, y];
    }
    const rad = (angle * Math.PI) / 180;
    const sin = Math.sin(rad);
    const cos = Math.cos(rad);
    return [
        (x - cx) * cos - (y - cy) * sin + cx,
        (y - cy) * cos + (x - cx) * sin + cy,
    ];
}

function boundingBoxCorners2d(coords: number[]): number[] | null {
    let minX = Infinity;
    let minY = Infinity;
    let maxX = -Infinity;
    let maxY = -Infinity;
    for (let i = 0; i + 1 < coords.length; i += 2) {
        const x = coords[i];
        const y = coords[i + 1];
        if (x < minX) minX = x;
        if (y < minY) minY = y;
        if (x > maxX) maxX = x;
        if (y > maxY) maxY = y;
    }
    if (!Number.isFinite(minX)) {
        return null;
    }
    return [minX, minY, maxX, minY, maxX, maxY, minX, maxY];
}

/**
 * Encodes CVAT 2D issue spatial position from an active ObjectState (polygon/rotated-bbox/ellipse/mask)
 * or falls back to frame center / [24, 24] when frame-level.
 * Collapses 16-element 2D polygons to 8-element bbox corners so they never resemble 3D 16-float vectors.
 */
export function encode2dPosition(options: {
    shapeType?: string | null;
    points?: number[] | null;
    rotation?: number;
    frameWidth?: number | null;
    frameHeight?: number | null;
} = {}): number[] {
    const {
        shapeType = null,
        points = null,
        rotation = 0,
        frameWidth = null,
        frameHeight = null,
    } = options;
    const cleanPoints = Array.isArray(points) ?
        points.filter((v) => typeof v === 'number' && Number.isFinite(v)) :
        [];
    const safeRotation = typeof rotation === 'number' && Number.isFinite(rotation) ? rotation : 0;

    let resolved: number[] | null = null;
    const type = typeof shapeType === 'string' ? shapeType.toLowerCase() : '';
    if (type === 'mask' && cleanPoints.length >= 4) {
        const [x1, y1, x2, y2] = cleanPoints.slice(-4);
        resolved = [x1, y1, x2, y1, x2, y2, x1, y2];
    } else if (cleanPoints.length >= 2 && cleanPoints.length % 2 === 0) {
        if (type === 'rectangle' && cleanPoints.length >= 4) {
            const [x1, y1, x2, y2] = cleanPoints;
            const cx = (x1 + x2) / 2;
            const cy = (y1 + y2) / 2;
            resolved = [
                ...rotatePoint2d(x1, y1, safeRotation, cx, cy),
                ...rotatePoint2d(x2, y1, safeRotation, cx, cy),
                ...rotatePoint2d(x2, y2, safeRotation, cx, cy),
                ...rotatePoint2d(x1, y2, safeRotation, cx, cy),
            ];
        } else if (type === 'ellipse' && cleanPoints.length >= 4) {
            const [cx, cy, rightX, topY] = cleanPoints;
            const rx = rightX - cx;
            const ry = cy - topY;
            const x1 = cx - rx;
            const y1 = cy - ry;
            const x2 = cx + rx;
            const y2 = cy + ry;
            resolved = [
                ...rotatePoint2d(x1, y1, safeRotation, cx, cy),
                ...rotatePoint2d(x2, y1, safeRotation, cx, cy),
                ...rotatePoint2d(x2, y2, safeRotation, cx, cy),
                ...rotatePoint2d(x1, y2, safeRotation, cx, cy),
            ];
        } else if (cleanPoints.length === 16) {
            resolved = boundingBoxCorners2d(cleanPoints);
        } else {
            resolved = cleanPoints;
        }
    }

    if (resolved && resolved.length >= 2) {
        return resolved;
    }

    if (
        typeof frameWidth === 'number' && Number.isFinite(frameWidth) && frameWidth > 0 &&
        typeof frameHeight === 'number' && Number.isFinite(frameHeight) && frameHeight > 0
    ) {
        return [Math.round(frameWidth / 2), Math.round(frameHeight / 2)];
    }
    return [24, 24];
}

/**
 * Encodes a 16-element 3D issue position with mutually exclusive trackId (slot 10) or shapeId (slot 11)
 * and optional 9-DoF cuboid pose, or returns [0, 0] for non-3D fallback.
 */
export function encode3dPositionSimple(options: {
    dimension?: string | null;
    trackId?: number | null;
    shapeId?: number | null;
    pose?: number[] | null;
} = {}): number[] {
    const {
        dimension = null,
        trackId = null,
        shapeId = null,
        pose = null,
    } = options;
    const is3d = typeof dimension === 'string' && dimension.trim().toLowerCase() === '3d';
    if (!is3d) {
        return [0, 0];
    }
    const pos = [0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0];
    if (Array.isArray(pose)) {
        for (let i = 0; i < Math.min(9, pose.length); i++) {
            const v = pose[i];
            if (typeof v === 'number' && Number.isFinite(v)) {
                pos[i] = v;
            }
        }
    }
    if (typeof trackId === 'number' && Number.isSafeInteger(trackId) && trackId >= 0 && trackId < Number.MAX_SAFE_INTEGER) {
        pos[TRACK_ID_SLOT] = trackId + 1;
    } else if (typeof shapeId === 'number' && Number.isSafeInteger(shapeId) && shapeId >= 0 && shapeId < Number.MAX_SAFE_INTEGER) {
        pos[SHAPE_ID_SLOT] = shapeId + 1;
    }
    return pos;
}

const FRAMES_TAG_RE = /\s*\[FRAMES:(\d+)-(\d+)\]/;
export const MISSING_PIN_SPAWN_RADIUS_M = 2.5;
const MAX_SIGNATURE_SAMPLE_FRAMES = 65;

export function extractIssueFrameSpan(
    issue: Pick<Issue, 'comments'> & { frames_span?: [number, number] | number[] | null },
): [number, number] | null {
    const rawSpan = issue?.frames_span;
    if (Array.isArray(rawSpan) && rawSpan.length === 2) {
        const s0 = Number(rawSpan[0]);
        const s1 = Number(rawSpan[1]);
        if (Number.isInteger(s0) && Number.isInteger(s1)) {
            return [Math.min(s0, s1), Math.max(s0, s1)];
        }
    }
    const firstMsg = issue.comments?.[0]?.message || '';
    const match = firstMsg.match(FRAMES_TAG_RE);
    if (!match) return null;
    const a = Number(match[1]);
    const b = Number(match[2]);
    if (!Number.isInteger(a) || !Number.isInteger(b)) return null;
    return [Math.min(a, b), Math.max(a, b)];
}

// In 3D, any defect bound to a Track (`trackServerID !== null`) marks the entire 3D track
// across all its frames as defective; `[FRAMES:start-end]` applies only to unbound point pins.
export function filter3DFrameIssues(issues: Issue[], frame: number, states: ObjectState[]): Issue[] {
    const visibleTrackServerIDs = new Set(states
        .filter((state) => state.objectType === ObjectType.TRACK && !state.outside)
        .map((state) => state.serverID));
    const anyTrackServerIDs = new Set(states
        .filter((state) => state.objectType === ObjectType.TRACK)
        .map((state) => state.serverID));

    return issues.filter((issue: Issue) => {
        const span = extractIssueFrameSpan(issue);
        const trackServerID = getIssueTrackServerID(issue.position);
        const shapeServerID = getIssueShapeServerID(issue.position);
        if (trackServerID !== null) {
            const firstComment = String(issue.comments?.[0]?.message || '');
            const isGapOrOutsideIssue = /\[(TRK-FRAG|EXI-MISS)\]/i.test(firstComment) ||
                /\b(outside|gap|missing|truncat)\b/i.test(firstComment);
            if (isGapOrOutsideIssue) {
                return (
                    issue.frame === frame ||
                    anyTrackServerIDs.has(trackServerID) ||
                    (span !== null && frame >= span[0] && frame <= span[1]) ||
                    states.length === 0
                );
            }
            return issue.frame === frame || visibleTrackServerIDs.has(trackServerID);
        }
        if (span !== null) {
            if (frame < span[0] || frame > span[1]) return false;
            if (shapeServerID === null) {
                return true;
            }
            return issue.frame === frame;
        }
        return issue.frame === frame;
    });
}

function roundGeom(values: number[] | undefined): string {
    if (!Array.isArray(values)) return '';
    return values.slice(0, 9).map((v) => (Number.isFinite(v) ? Number(v).toFixed(3) : '0')).join(',');
}

function serializeAttributes(attrs: Record<string | number, unknown> | undefined): string {
    if (!attrs || typeof attrs !== 'object') return '';
    return Object.keys(attrs)
        .sort()
        .map((k) => `${k}=${String(attrs[k] ?? '')}`)
        .join('&');
}

export function buildIssueObjectFrameDigest(
    issue: Pick<Issue, 'position'>,
    states: ObjectState[],
): string {
    const trackServerID = getIssueTrackServerID(issue.position);
    const shapeServerID = getIssueShapeServerID(issue.position);
    if (trackServerID !== null || shapeServerID !== null) {
        const matched = (states || []).find((st) => (
            trackServerID !== null ?
                (st.objectType === ObjectType.TRACK && st.serverID === trackServerID) :
                (st.objectType === ObjectType.SHAPE && st.serverID === shapeServerID)
        ));
        if (!matched) return 'absent';
        const labelId = (matched.label as any)?.id ?? matched.label?.name ?? '';
        return [
            matched.objectType,
            String(matched.serverID ?? ''),
            `lbl=${labelId}`,
            `out=${Boolean(matched.outside)}`,
            `pts=${roundGeom(matched.points as number[] | undefined)}`,
            `attr=${serializeAttributes((matched as any).attributes)}`,
        ].join('|');
    }

    const pos = issue.position;
    if (!Array.isArray(pos) || pos.length < 3) return 'unbound:none';
    const [ix, iy, iz] = pos;
    const nearby = (states || [])
        .filter((st) => (
            st.shapeType === ShapeType.CUBOID &&
            !st.outside &&
            Array.isArray(st.points) &&
            st.points.length >= 3 &&
            Math.hypot(st.points[0] - ix, st.points[1] - iy, st.points[2] - iz) <= MISSING_PIN_SPAWN_RADIUS_M
        ))
        .map((st) => {
            const labelId = (st.label as any)?.id ?? st.label?.name ?? '';
            return `${labelId}@${roundGeom(st.points as number[])}`;
        })
        .sort();
    return `nearby:${nearby.join(';')}`;
}

export function framesToInspectForIssue(
    issue: Pick<Issue, 'frame' | 'position' | 'comments'>,
    startFrame: number,
    stopFrame: number,
): number[] {
    const lo = Number.isInteger(startFrame) ? startFrame : 0;
    const hi = Number.isInteger(stopFrame) && stopFrame >= lo ? stopFrame : Math.max(lo, issue.frame || 0);
    const span = extractIssueFrameSpan(issue);
    const isTrack = getIssueTrackServerID(issue.position) !== null;

    let rangeStart = issue.frame;
    let rangeEnd = issue.frame;
    if (isTrack) {
        rangeStart = lo;
        rangeEnd = hi;
    } else if (span !== null) {
        rangeStart = Math.max(lo, span[0]);
        rangeEnd = Math.min(hi, Math.max(rangeStart, span[1]));
    }

    const total = rangeEnd - rangeStart + 1;
    if (total <= 1) return [rangeStart];
    if (total <= MAX_SIGNATURE_SAMPLE_FRAMES) {
        const out: number[] = [];
        for (let f = rangeStart; f <= rangeEnd; f++) out.push(f);
        return out;
    }

    const sampled = new Set<number>([rangeStart, rangeEnd]);
    if (issue.frame >= rangeStart && issue.frame <= rangeEnd) {
        sampled.add(issue.frame);
    }
    const slots = MAX_SIGNATURE_SAMPLE_FRAMES - 2;
    for (let i = 1; i <= slots; i++) {
        sampled.add(Math.round(rangeStart + ((rangeEnd - rangeStart) * i) / (slots + 1)));
    }
    return Array.from(sampled).sort((a, b) => a - b);
}

export async function computeIssueTargetSignature(
    jobInstance: Job,
    issue: Issue,
): Promise<string> {
    const startFrame = typeof (jobInstance as any)?.startFrame === 'number' ?
        (jobInstance as any).startFrame : 0;
    const stopFrame = typeof (jobInstance as any)?.stopFrame === 'number' ?
        (jobInstance as any).stopFrame : Math.max(startFrame, issue.frame || 0);
    const frames = framesToInspectForIssue(issue, startFrame, stopFrame);
    const parts: string[] = [];
    for (const f of frames) {
        let states: ObjectState[] = [];
        try {
            states = await jobInstance.annotations.get(f, true, []);
        } catch {
            states = [];
        }
        parts.push(`${f}:${buildIssueObjectFrameDigest(issue, states)}`);
    }
    return parts.join('#');
}

export async function syncOpenIssueBaselines(
    jobInstance: Job,
    issues: Issue[],
    baselineMap: Map<number, string>,
): Promise<void> {
    const activeOpenIds = new Set<number>();
    for (const issue of issues || []) {
        if (typeof issue.id !== 'number' || issue.id < 0) continue;
        if (getIssueStatus(issue) === IssueStatus.OPEN) {
            activeOpenIds.add(issue.id);
        }
    }
    for (const existingId of Array.from(baselineMap.keys())) {
        if (!activeOpenIds.has(existingId)) {
            baselineMap.delete(existingId);
        }
    }
    for (const issue of issues || []) {
        if (typeof issue.id !== 'number' || issue.id < 0) continue;
        if (!activeOpenIds.has(issue.id) || baselineMap.has(issue.id)) continue;
        const sig = await computeIssueTargetSignature(jobInstance, issue);
        baselineMap.set(issue.id, sig);
    }
}

export async function detectReworkedIssueIdsAfterSave(
    jobInstance: Job,
    issues: Issue[],
    baselineMap: Map<number, string>,
): Promise<number[]> {
    const reworkedIds: number[] = [];
    for (const issue of issues || []) {
        if (typeof issue.id !== 'number' || issue.id < 0) continue;
        if (getIssueStatus(issue) !== IssueStatus.OPEN) continue;
        const prevSig = baselineMap.get(issue.id);
        if (prevSig === undefined) continue;
        const nextSig = await computeIssueTargetSignature(jobInstance, issue);
        if (nextSig !== prevSig) {
            reworkedIds.push(issue.id);
            baselineMap.delete(issue.id);
        }
    }
    return reworkedIds;
}

// Syncs server-side atomic 3D issue rebindings into memory after `annotations.save`
// (and falls back to client-side PATCH only if any open bound issue remained detached).
export async function rebindDetached3DIssuesAfterSave(jobInstance: Job, issues: Issue[]): Promise<void> {
    if (!issues.length) return;
    const boundOpenIssues = issues.filter(
        (iss) => !iss.resolved &&
            (getIssueTrackServerID(iss.position) !== null || getIssueShapeServerID(iss.position) !== null),
    );
    if (!boundOpenIssues.length) return;

    const core = getCore();

    // 1. Pull positions already rebound atomically by the server during PUT/PATCH /annotations
    if (Number.isInteger(jobInstance?.id) && core.server?.request) {
        try {
            const res: any = await core.server.request(
                `${core.config.backendAPI}/issues?job_id=${jobInstance.id}&page_size=1000`,
                { method: 'GET' },
            );
            const results: Array<{ id?: number; position?: number[] }> = res.data?.results ?? [];
            const posById = new Map<number, number[]>();
            for (const item of results) {
                if (typeof item.id === 'number' && Array.isArray(item.position)) {
                    posById.set(item.id, item.position);
                }
            }
            for (const issue of boundOpenIssues) {
                const serverPos = typeof issue.id === 'number' ? posById.get(issue.id) : undefined;
                if (serverPos && Array.isArray(issue.position) && serverPos.length === issue.position.length) {
                    issue.position.splice(0, issue.position.length, ...serverPos);
                }
            }
        } catch {
            // Fall through to client check if GET /issues fails
        }
    }

    // 2. Fallback check if any track issue is still detached locally
    const candidatesByFrame = new Map<number, Issue[]>();
    for (const issue of boundOpenIssues) {
        if (getIssueTrackServerID(issue.position) !== null) {
            const list = candidatesByFrame.get(issue.frame) ?? [];
            list.push(issue);
            candidatesByFrame.set(issue.frame, list);
        }
    }
    for (const [frameNum, frameIssues] of candidatesByFrame.entries()) {
        let states: ObjectState[] = [];
        try {
            states = await jobInstance.annotations.get(frameNum, true, []);
        } catch {
            continue;
        }
        const trackStates = states.filter(
            (s) => s.objectType === ObjectType.TRACK && !s.outside && Number.isInteger(s.serverID),
        );
        const activeTrackIDs = new Set(trackStates.map((s) => s.serverID as number));
        for (const issue of frameIssues) {
            const oldTrackID = getIssueTrackServerID(issue.position);
            if (oldTrackID === null || activeTrackIDs.has(oldTrackID)) {
                continue;
            }
            const [ix, iy, iz] = issue.position;
            let bestTrackID: number | null = null;
            let bestDist = 1.0;
            for (const st of trackStates) {
                if (Array.isArray(st.points) && st.points.length >= 3) {
                    const dist = Math.hypot(st.points[0] - ix, st.points[1] - iy, st.points[2] - iz);
                    if (dist <= bestDist) {
                        bestDist = dist;
                        bestTrackID = st.serverID as number;
                    }
                }
            }
            if (bestTrackID !== null && Number.isInteger(issue.id) && issue.position && core.server?.request) {
                const newPos = bindIssuePositionToTrack(issue.position, bestTrackID);
                try {
                    await core.server.request(`${core.config.backendAPI}/issues/${issue.id}`, {
                        method: 'PATCH',
                        data: { position: newPos },
                    });
                    issue.position.splice(0, issue.position.length, ...newPos);
                } catch {
                    // Server-side rebind already guards persistent integrity
                }
            }
        }
    }
}
