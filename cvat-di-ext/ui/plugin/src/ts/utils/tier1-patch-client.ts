// Copyright (C) CVAT.ai Corporation
//
// SPDX-License-Identifier: MIT

import {
    ObjectState,
    ObjectType,
    getCore,
} from 'cvat-core-wrapper';

export interface Tier1SetPointsOp {
    op: 'set_points';
    frame: number;
    before: number[];
    after: number[];
}

export interface Tier1AddOutsideOp {
    op: 'add_outside';
    frame: number;
    points: number[];
}

export type Tier1PatchOp = Tier1SetPointsOp | Tier1AddOutsideOp;

export interface Tier1PatchPayload {
    action: string;
    applicable: boolean;
    ops: Tier1PatchOp[];
    notes: string[];
}

export interface Tier1IssuePatchEntry {
    issue_id: number;
    track_id: number | null;
    shape_id: number | null;
    code: string;
    rule_id?: string | null;
    finding_type?: string | null;
    patch: Tier1PatchPayload;
}

export interface JobTier1PatchesResponse {
    job_id: number;
    patches: Record<string, Tier1IssuePatchEntry>;
    applicable_count: number;
}

const ACTION_LABELS: Record<string, string> = {
    SNAP_TO_GROUND: 'Hạ chạm mặt đất',
    LEVEL_PITCH_ROLL: 'Cân bằng Pitch/Roll',
    ZERO_ROLL_PITCH: 'Cân bằng Pitch/Roll',
    INVERT_HEADING_180: 'Đảo hướng 180°',
    SWAP_LENGTH_WIDTH_AND_TURN_90: 'Đổi Dài/Rộng & Xoay 90°',
    LOCK_MEDIAN_DIMS: 'Khóa kích thước trung vị',
    CLOSE_WITH_OUTSIDE: 'Đóng track (Outside)',
    ALIGN_YAW_LSHAPE: 'Căn góc Yaw chữ L',
    EXPAND_FACE_MARGIN: 'Mở rộng biên hộp',
};

export function formatTier1ActionLabel(action: string): string {
    const clean = (action || '').trim().toUpperCase();
    return ACTION_LABELS[clean] || clean.replace(/_/g, ' ') || 'Gợi ý sửa nhanh';
}

export async function fetchJobTier1Patches(jobID: number): Promise<Record<string, Tier1IssuePatchEntry>> {
    const core = getCore();
    try {
        const response = await (core.server.request(
            `${core.config.backendAPI}/jobs/${jobID}/tier1-patches`,
            { method: 'GET' },
        ) as Promise<{ data?: JobTier1PatchesResponse }>);
        return response?.data?.patches ?? {};
    } catch {
        return {};
    }
}

export function shortestAngleDelta(a: number, b: number): number {
    return Math.atan2(Math.sin(a - b), Math.cos(a - b));
}

export function verifyBeforeGuard(
    livePoints: number[],
    expectedBefore: number[],
    tolerance = 0.02,
): boolean {
    if (!Array.isArray(livePoints) || !Array.isArray(expectedBefore)) {
        return false;
    }
    if (livePoints.length < 9 || expectedBefore.length < 9) {
        return false;
    }
    for (let i = 0; i < 9; i += 1) {
        const liveVal = Number(livePoints[i]);
        const expVal = Number(expectedBefore[i]);
        if (!Number.isFinite(liveVal) || !Number.isFinite(expVal)) {
            return false;
        }
        const diff = (i >= 3 && i <= 5) ?
            Math.abs(shortestAngleDelta(liveVal, expVal)) :
            Math.abs(liveVal - expVal);
        if (diff > tolerance) {
            return false;
        }
    }
    return true;
}

function findMatchingObjectState(
    states: ObjectState[],
    trackId: number | null,
    shapeId: number | null,
): ObjectState | null {
    if (typeof trackId === 'number') {
        return states.find(
            (st) => st.objectType === ObjectType.TRACK && st.serverID === trackId,
        ) ?? null;
    }
    if (typeof shapeId === 'number') {
        return states.find(
            (st) => st.objectType === ObjectType.SHAPE && st.serverID === shapeId,
        ) ?? null;
    }
    return null;
}

export async function prepareTier1PatchStates(
    jobInstance: any,
    entry: Tier1IssuePatchEntry,
    tolerance = 0.02,
): Promise<{ statesToSave: ObjectState[]; firstFrame: number; summary: string }> {
    const { patch } = entry;
    if (!patch?.applicable || !Array.isArray(patch.ops) || patch.ops.length === 0) {
        throw new Error('Không có bản vá tự động');
    }
    if (entry.track_id === null && entry.shape_id === null) {
        throw new Error('Lỗi chưa gắn hộp 3D');
    }

    const statesToSave: ObjectState[] = [];
    for (const op of patch.ops) {
        const frameStates: ObjectState[] = await jobInstance.annotations.get(op.frame, true, []);
        const target = findMatchingObjectState(frameStates, entry.track_id, entry.shape_id);
        if (!target) {
            throw new Error(`Không thấy hộp 3D trên F${op.frame} — hãy lưu hoặc kiểm tra lại`);
        }
        if (target.lock) {
            throw new Error(`Hộp #${target.clientID ?? ''} đang khóa trên F${op.frame}`);
        }

        const existingTail = Array.isArray(target.points) ? target.points.slice(9) : [];
        if (op.op === 'set_points') {
            if (!verifyBeforeGuard(target.points || [], op.before, tolerance)) {
                throw new Error(`Keyframe F${op.frame} đã bị chỉnh sửa. Hãy lưu & kiểm tra lại.`);
            }
            target.points = [...op.after.slice(0, 9), ...existingTail];
            if (target.objectType === ObjectType.TRACK) {
                target.keyframe = true;
            }
            statesToSave.push(target);
        } else if (op.op === 'add_outside') {
            target.points = [...op.points.slice(0, 9), ...existingTail];
            target.outside = true;
            if (target.objectType === ObjectType.TRACK) {
                target.keyframe = true;
            }
            statesToSave.push(target);
        }
    }

    const label = formatTier1ActionLabel(patch.action);
    const nFrames = statesToSave.length;
    const firstFrame = patch.ops[0].frame;
    return {
        statesToSave,
        firstFrame,
        summary: `Đã áp dụng "${label}" trên ${nFrames} keyframe (Ctrl+Z để hoàn tác)`,
    };
}
