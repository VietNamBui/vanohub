// Copyright (C) CVAT.ai Corporation
//
// SPDX-License-Identifier: MIT

import {
    Issue, ObjectState, ObjectType,
} from 'cvat-core-wrapper';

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
// across all its frames; `[FRAMES:start-end]` applies to unbound point pins.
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
            const isGapOrOutsideIssue = /\[(TRK-BRK|TRK-FRAG|EXI-MISS)\]/i.test(firstComment) ||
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
