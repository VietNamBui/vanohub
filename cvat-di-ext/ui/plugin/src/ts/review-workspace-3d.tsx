// Copyright (C) CVAT.ai Corporation
//
// SPDX-License-Identifier: MIT

import React, { useEffect } from 'react';
import { useDispatch, useSelector } from 'react-redux';
import Layout from 'antd/lib/layout';

import { reviewActions } from 'actions/review-actions';
import { DimensionType } from 'cvat-core-wrapper';
import { Canvas3d } from 'cvat-canvas3d-wrapper';
import { CombinedState } from 'reducers';
import CursorControl from 'components/annotation-page/standard-workspace/controls-side-bar/cursor-control';
import CanvasLayout from 'components/annotation-page/canvas/grid-layout/canvas-layout';
import ObjectSideBarComponent from 'components/annotation-page/standard-workspace/objects-side-bar/objects-side-bar';
import ObjectsListContainer from 'containers/annotation-page/standard-workspace/objects-side-bar/objects-list';
import RemoveConfirmComponent from 'components/annotation-page/standard-workspace/remove-confirm';
import { dispatchSelectSidebarTab } from './utils/plugin-di';

// Review workspace for 3D jobs: annotations are locked, there are no drawing tools,
// and QC opens issues by picking E1-E6 in the cuboid or point-cloud context menu.
export default function ReviewWorkspace3DComponent(): JSX.Element {
    const dispatch = useDispatch();
    const {
        canvasInstance, activeControl, cancelShortcut, issuesHidden, jobId,
    } = useSelector((state: CombinedState) => ({
        canvasInstance: state.annotation.canvas.instance as Canvas3d,
        activeControl: state.annotation.canvas.activeControl,
        cancelShortcut: state.shortcuts.normalizedKeyMap.CANCEL,
        issuesHidden: state.review.issuesHidden,
        jobId: state.annotation.job.instance?.id,
    }));

    useEffect(() => {
        if (issuesHidden) {
            dispatch(reviewActions.switchIssuesHiddenFlag(false));
        }
        dispatchSelectSidebarTab('issues', true);
    }, [jobId]);

    return (
        <Layout hasSider className='cvat-review-workspace' style={{ position: 'relative' }}>
            <Layout.Sider className='cvat-canvas-controls-sidebar' theme='light' width={44}>
                <CursorControl
                    cursorShortkey={cancelShortcut}
                    canvasInstance={canvasInstance}
                    activeControl={activeControl}
                />
            </Layout.Sider>
            <CanvasLayout type={DimensionType.DIMENSION_3D} />
            <ObjectSideBarComponent objectsList={<ObjectsListContainer />} />
            <RemoveConfirmComponent />
        </Layout>
    );
}
