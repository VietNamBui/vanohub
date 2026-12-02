// Copyright (C) CVAT.ai Corporation
//
// SPDX-License-Identifier: MIT

import './plugin-styles.scss';
import React from 'react';
import { AnyAction } from 'redux';

import { ComponentBuilder, PluginEntryPoint } from 'components/plugins-entrypoint';
import { DimensionType, Job } from 'cvat-core-wrapper';
import { CombinedState } from 'reducers';
import createRootReducer from 'reducers/root-reducer';
import {
    ADD_OPTIMISTIC_3D_ISSUE,
    REMOVE_OPTIMISTIC_3D_ISSUE,
    SET_REVIEW_ISSUES,
} from './review-qc-actions';
import IssueMarkers3D from './issue-markers-3d';
import DefectContextMenu3D from './defect-context-menu-3d';
import ReviewWorkspace3DComponent from './review-workspace-3d';
import IssuesListQCComponent from './issues-list-qc';
import QuickIssueLoggerHost from './quick-issue-logger-host';
import Review3dDiHost from './review-3d-di-host';
import { triggerOpenQuickLogger } from './utils/quick-issue-logger-core';
import { hasPluginPath } from './utils/plugin-di';

interface Header3DPluginProps {
    targetProps: {
        jobInstance: Job;
    };
}

type ReducerPostProcessor = (nextState: CombinedState, action: AnyAction) => CombinedState;

interface ComposableReducerStore {
    __cvatBaseReducer?: ReturnType<typeof createRootReducer>;
    __cvatReducerEnhancers?: Set<ReducerPostProcessor>;
}

function Header3DPluginItem({ targetProps }: Header3DPluginProps): JSX.Element | null {
    const { jobInstance } = targetProps;
    const is3D = jobInstance?.dimension === DimensionType.DIMENSION_3D;

    React.useEffect(() => () => {
        if (typeof document !== 'undefined' && document.body?.dataset) {
            delete document.body.dataset.qcReadonlyAnnotations;
        }
    }, [jobInstance?.id]);

    if (!is3D) {
        return null;
    }

    return (
        <>
            <IssueMarkers3D />
            <DefectContextMenu3D />
        </>
    );
}

const builder: ComponentBuilder = ({
    dispatch,
    actionCreators,
    store,
}) => {
    const pluginName = 'CVAT 2D/3D Issue Logger Extension';

    // 1. Composable root-reducer post-processor for optimistic 3D issue markers
    const composableStore = store as typeof store & ComposableReducerStore;
    if (!composableStore.__cvatReducerEnhancers) {
        const baseReducer = createRootReducer();
        const enhancers = new Set<ReducerPostProcessor>();
        composableStore.__cvatBaseReducer = baseReducer;
        composableStore.__cvatReducerEnhancers = enhancers;
        store.replaceReducer(((state: CombinedState | undefined, action: AnyAction): CombinedState => {
            let nextState = baseReducer(state, action) as CombinedState;
            enhancers.forEach((enhancer) => {
                nextState = enhancer(nextState, action);
            });
            return nextState;
        }) as any);
    }

    const reviewIssuesEnhancer: ReducerPostProcessor = (nextState, action) => {
        if (action.type === SET_REVIEW_ISSUES) {
            const { issues, frame } = action.payload;
            return {
                ...nextState,
                review: {
                    ...nextState.review,
                    issues: [...issues],
                    frameIssues: issues.filter((iss: any) => iss.frame === frame),
                },
            };
        }
        if (action.type === ADD_OPTIMISTIC_3D_ISSUE) {
            const { issue, frame } = action.payload;
            const issues = [...nextState.review.issues, issue];
            return {
                ...nextState,
                review: {
                    ...nextState.review,
                    issues,
                    frameIssues: issues.filter((iss: any) => iss.frame === frame),
                },
            };
        }
        if (action.type === REMOVE_OPTIMISTIC_3D_ISSUE) {
            const { tempId, frame } = action.payload;
            const issues = nextState.review.issues.filter((iss: any) => iss.id !== tempId);
            return {
                ...nextState,
                review: {
                    ...nextState.review,
                    issues,
                    frameIssues: issues.filter((iss: any) => iss.frame === frame),
                },
            };
        }
        return nextState;
    };
    composableStore.__cvatReducerEnhancers.add(reviewIssuesEnhancer);

    // CRITICAL (annotation-menu.tsx:186): invoked as a plain JS function, NOT JSX; must NOT call React hooks.
    const QuickIssueMenuAction = (): {
        key: string;
        label: string;
        onClick: () => void;
    } => ({
        key: 'cvat-ext-quick-log-issue',
        label: 'Ghi lỗi / Yêu cầu làm rõ',
        onClick: () => {
            triggerOpenQuickLogger();
        },
    });
    const shouldRenderQuickIssueMenu = (props?: object): boolean => {
        const jobInst = (props as { jobInstance?: Job } | undefined)?.jobInstance;
        return jobInst?.mediaType !== 'audio';
    };

    // 2. Register strictly issue-logging UI slots (path-guarded so plugin never crashes on stock cvat-base)
    const cleanupRegistrations: Array<() => void> = [];
    const safeAddUIComponent = (
        slotPath: string,
        component: React.ComponentType<any>,
        data?: { shouldBeRendered?: (props?: any, state?: any) => boolean; weight?: number },
    ): void => {
        if (!hasPluginPath(store.getState().plugins as any, 'components', slotPath)) {
            return;
        }
        dispatch(actionCreators.addUIComponent(slotPath, component, data));
        cleanupRegistrations.push(() => {
            dispatch(actionCreators.removeUIComponent(slotPath, component));
        });
    };
    const safeOverrideUIComponent = (
        slotPath: string,
        component: React.ComponentType<any>,
    ): void => {
        if (!hasPluginPath(store.getState().plugins as any, 'overridableComponents', slotPath)) {
            return;
        }
        dispatch(actionCreators.updateUIComponent(slotPath, component));
        cleanupRegistrations.push(() => {
            dispatch(actionCreators.revokeUIComponent(slotPath, component));
        });
    };

    safeAddUIComponent(
        'annotationPage.header.rightGroup.items',
        Header3DPluginItem,
    );
    safeAddUIComponent(
        'annotationPage.menuActions.items',
        QuickIssueMenuAction as unknown as React.ComponentType<any>,
        {
            weight: 80,
            shouldBeRendered: shouldRenderQuickIssueMenu,
        },
    );
    safeAddUIComponent(
        'annotationPage.player.slider',
        QuickIssueLoggerHost as React.ComponentType<any>,
        {
            weight: 80,
        },
    );
    safeAddUIComponent(
        'annotationPage.player.slider',
        Review3dDiHost as React.ComponentType<any>,
        {
            weight: 81,
        },
    );
    safeOverrideUIComponent(
        'annotationPage.reviewWorkspace3D',
        ReviewWorkspace3DComponent,
    );
    safeOverrideUIComponent(
        'annotationPage.issuesList',
        IssuesListQCComponent,
    );

    return {
        name: pluginName,
        destructor: () => {
            cleanupRegistrations.forEach((fn) => fn());
            composableStore.__cvatReducerEnhancers?.delete(reviewIssuesEnhancer);
        },
    };
};

function register(): void {
    if (Object.prototype.hasOwnProperty.call(window, 'cvatUI')) {
        (window as unknown as { cvatUI: { registerComponent: PluginEntryPoint } })
            .cvatUI.registerComponent(builder);
    }
}

if (Object.prototype.hasOwnProperty.call(window, 'cvatUI')) {
    register();
} else {
    window.addEventListener('plugins.ready', register, { once: true });
}
