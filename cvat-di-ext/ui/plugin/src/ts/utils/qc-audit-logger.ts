// Copyright (C) CVAT.ai Corporation
//
// SPDX-License-Identifier: MIT

import { getCore } from 'cvat-core-wrapper';

export interface NineDofDelta {
    before_9dof: number[];
    after_9dof: number[];
    dx_m: number;
    dy_m: number;
    dz_m: number;
    dl_m: number;
    dw_m: number;
    dh_m: number;
    dyaw_deg: number;
    droll_deg: number;
    dpitch_deg: number;
}

export interface QcAuditEventRecord {
    ts: string;
    job_id: number;
    event_type: string;
    issue_id?: number | null;
    track_id?: number | null;
    frame?: number | null;
    frames?: number[] | null;
    code?: string | null;
    severity?: string | null;
    params?: Record<string, unknown> | null;
    status?: string | null;
    metric_delta?: NineDofDelta | Record<string, unknown> | null;
}

const MAX_RING_BUFFER = 500;
const auditRingBuffer: QcAuditEventRecord[] = [];

function wrapRadToDeg(radDiff: number): number {
    let d = radDiff % (2 * Math.PI);
    if (d > Math.PI) d -= 2 * Math.PI;
    if (d <= -Math.PI) d += 2 * Math.PI;
    return (d * 180) / Math.PI;
}

function round4(val: number): number {
    return Number.isFinite(val) ? Math.round(val * 10000) / 10000 : 0;
}

export function compute9DofDelta(beforePts: number[], afterPts: number[]): NineDofDelta {
    const b = Array.isArray(beforePts) ? beforePts.slice(0, 9).map((v) => Number(v) || 0) : [0, 0, 0, 0, 0, 0, 0, 0, 0];
    const a = Array.isArray(afterPts) ? afterPts.slice(0, 9).map((v) => Number(v) || 0) : [0, 0, 0, 0, 0, 0, 0, 0, 0];
    while (b.length < 9) b.push(0);
    while (a.length < 9) a.push(0);

    return {
        before_9dof: b.map(round4),
        after_9dof: a.map(round4),
        dx_m: round4(a[0] - b[0]),
        dy_m: round4(a[1] - b[1]),
        dz_m: round4(a[2] - b[2]),
        droll_deg: round4(wrapRadToDeg(a[3] - b[3])),
        dpitch_deg: round4(wrapRadToDeg(a[4] - b[4])),
        dyaw_deg: round4(wrapRadToDeg(a[5] - b[5])),
        dl_m: round4(a[6] - b[6]),
        dw_m: round4(a[7] - b[7]),
        dh_m: round4(a[8] - b[8]),
    };
}

export function formatParamsDeltaTag(
    actionName: string,
    delta: NineDofDelta,
    extra?: Record<string, string | number>,
): Record<string, string | number> {
    const out: Record<string, string | number> = {
        fix: actionName,
    };
    const [bx, by, bz, , , byaw, bl, bw, bh] = delta.before_9dof;
    const [ax, ay, az, , , ayaw, al, aw, ah] = delta.after_9dof;
    if (Math.abs(delta.dyaw_deg) >= 0.05) {
        out.yaw_deg = `${((byaw * 180) / Math.PI).toFixed(1)}->${((ayaw * 180) / Math.PI).toFixed(1)}`;
    }
    if (Math.abs(delta.dz_m) >= 0.005) {
        out.z_m = `${bz.toFixed(2)}->${az.toFixed(2)}`;
    }
    if (Math.abs(delta.dx_m) >= 0.005 || Math.abs(delta.dy_m) >= 0.005) {
        out.xy_m = `${bx.toFixed(2)},${by.toFixed(2)}->${ax.toFixed(2)},${ay.toFixed(2)}`;
    }
    if (Math.abs(delta.dl_m) >= 0.005 || Math.abs(delta.dw_m) >= 0.005 || Math.abs(delta.dh_m) >= 0.005) {
        out.lwh_m = `${bl.toFixed(2)}x${bw.toFixed(2)}x${bh.toFixed(2)}->${al.toFixed(2)}x${aw.toFixed(2)}x${ah.toFixed(2)}`;
    }
    if (Math.abs(delta.droll_deg) >= 0.05 || Math.abs(delta.dpitch_deg) >= 0.05) {
        out.tilt_deg = `${delta.droll_deg.toFixed(1)},${delta.dpitch_deg.toFixed(1)}`;
    }
    if (extra) {
        Object.assign(out, extra);
    }
    return out;
}

export function getRecentQcAuditEvents(): QcAuditEventRecord[] {
    return [...auditRingBuffer];
}

export function logQcAuditEvent(
    event: Omit<QcAuditEventRecord, 'ts'>,
    options?: { sendToServer?: boolean },
): QcAuditEventRecord {
    const record: QcAuditEventRecord = {
        ts: new Date().toISOString(),
        ...event,
    };
    auditRingBuffer.push(record);
    if (auditRingBuffer.length > MAX_RING_BUFFER) {
        auditRingBuffer.splice(0, auditRingBuffer.length - MAX_RING_BUFFER);
    }

    if (options?.sendToServer !== false && record.job_id > 0) {
        try {
            const core = getCore();
            if (core?.server?.request) {
                core.server.request(`/api/jobs/${record.job_id}/qc-events`, {
                    method: 'POST',
                    data: JSON.stringify(record),
                    headers: { 'Content-Type': 'application/json' },
                }).catch(() => {
                    // Non-blocking telemetry
                });
            }
        } catch {
            // Ignore in headless/unit test environments without cvat-core initialized
        }
    }
    return record;
}
