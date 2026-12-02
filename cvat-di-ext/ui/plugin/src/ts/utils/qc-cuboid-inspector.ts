// Copyright (C) CVAT.ai Corporation
//
// SPDX-License-Identifier: MIT

import Axios from 'axios';

export interface CuboidSampleTarget {
    key: string;
    kind: 'track' | 'shape';
    object_id: number;
    frame: number;
    label?: string;
}

export interface ActivatedCuboidRef {
    key: string;
    kind: 'track' | 'shape';
    objectId: number;
    clientID: number;
}

export function resolveActivatedCuboidRef(
    states: any[],
    activatedStateID: number | null,
): ActivatedCuboidRef | null {
    if (typeof activatedStateID !== 'number' || !Array.isArray(states)) {
        return null;
    }

    const matched = states.find((state) => state && state.clientID === activatedStateID);
    if (!matched || matched.objectType === 'tag') {
        return null;
    }

    const serverID = matched.serverID;
    if (typeof serverID !== 'number' || !Number.isFinite(serverID) || serverID <= 0) {
        return null;
    }

    const kind: 'track' | 'shape' = matched.objectType === 'track' ? 'track' : 'shape';
    const objectId = serverID;
    const key = `${kind === 'track' ? 't:' : 's:'}${objectId}`;

    return {
        key,
        kind,
        objectId,
        clientID: matched.clientID,
    };
}

export async function postCuboidInspection(
    jobId: number,
    payload: {
        frame: number;
        focused_track_ids?: number[];
        focused_shape_ids?: number[];
        inspection_mode: 'cuboid_focus' | 'single_object_frame' | 'sample_step' | 'faulty_track_frame_step';
        dwell_ms: number;
    },
): Promise<void> {
    await Axios.post(`/api/jobs/${jobId}/qc-events`, {
        event_type: 'qc_cuboid_inspect',
        ...payload,
    });
}

export async function focusSampleCuboidOnCanvas(params: {
    target: CuboidSampleTarget;
    currentFrame: number;
    getStates: () => any[];
    canvasInstance: any;
    changeFrame: (frame: number) => Promise<any> | any;
    activateObject: (clientID: number | null) => any;
}): Promise<ActivatedCuboidRef | null> {
    const {
        target,
        currentFrame,
        getStates,
        canvasInstance,
        changeFrame,
        activateObject,
    } = params;

    if (
        !target ||
        typeof target.object_id !== 'number' ||
        !Number.isFinite(target.object_id) ||
        target.object_id <= 0
    ) {
        return null;
    }

    if (currentFrame !== target.frame) {
        await changeFrame(target.frame);
        await new Promise<void>((resolve) => {
            setTimeout(resolve, 0);
        });
    }

    const rawStates = typeof getStates === 'function' ? getStates() : [];
    const states = Array.isArray(rawStates) ? rawStates : [];
    const wantTrack = target.kind === 'track' || (!target.kind && String(target.key || '').startsWith('t:'));

    const matches = states.filter((st) => {
        if (!st || st.objectType === 'tag') return false;
        if (typeof st.clientID !== 'number') return false;
        if (st.serverID !== target.object_id) return false;
        return wantTrack ? st.objectType === 'track' : st.objectType !== 'track';
    });

    const state = matches.find((st) => !st.outside) || matches[0];
    if (!state) {
        return null;
    }

    activateObject(state.clientID);
    canvasInstance?.focus?.(state.clientID);

    const kind: 'track' | 'shape' = state.objectType === 'track' ? 'track' : 'shape';
    const objectId = state.serverID;
    return {
        key: `${kind === 'track' ? 't:' : 's:'}${objectId}`,
        kind,
        objectId,
        clientID: state.clientID,
    };
}
