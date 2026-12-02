// Copyright (C) CVAT.ai Corporation
//
// SPDX-License-Identifier: MIT

import React, {
    createContext, useContext, useMemo, type ReactNode,
} from 'react';

import {
    createCanvas3dIssueBridge,
    type Canvas3dIssueBridge,
} from './utils/canvas3d-issue-bridge';

export type Canvas3dBridgeFactory = (canvasInstance: any) => Canvas3dIssueBridge;

const Canvas3dBridgeFactoryContext = typeof createContext === 'function' ?
    createContext<Canvas3dBridgeFactory>(createCanvas3dIssueBridge) :
    null;

/**
 * React Context DI provider allowing hosts and tests to inject a custom `Canvas3dIssueBridge`
 * factory without hard-coupling UI components to `cvat-canvas3d` patches.
 */
export function Canvas3dBridgeProvider({
    factory,
    children,
}: {
    factory?: Canvas3dBridgeFactory;
    children: ReactNode;
}): JSX.Element {
    const parentFactory = Canvas3dBridgeFactoryContext && typeof useContext === 'function' ?
        useContext(Canvas3dBridgeFactoryContext) :
        createCanvas3dIssueBridge;
    const activeFactory = factory ?? parentFactory;
    if (!Canvas3dBridgeFactoryContext) {
        return <>{children}</>;
    }
    return (
        <Canvas3dBridgeFactoryContext.Provider value={activeFactory}>
            {children}
        </Canvas3dBridgeFactoryContext.Provider>
    );
}

/**
 * Resolves a memoized `Canvas3dIssueBridge` for the active `canvasInstance` via DI context
 * (with optional local factory override).
 */
export function useCanvas3dBridge(
    canvasInstance: any,
    factoryOverride?: Canvas3dBridgeFactory,
): Canvas3dIssueBridge {
    const ctxFactory = Canvas3dBridgeFactoryContext && typeof useContext === 'function' ?
        useContext(Canvas3dBridgeFactoryContext) :
        createCanvas3dIssueBridge;
    const factory = factoryOverride ?? ctxFactory;
    return useMemo(
        () => factory(canvasInstance),
        [factory, canvasInstance],
    );
}
