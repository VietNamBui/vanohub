// Copyright (C) CVAT.ai Corporation
//
// SPDX-License-Identifier: MIT

import React, { useEffect, useState } from 'react';
import { useDispatch, useSelector } from 'react-redux';
import Badge from 'antd/lib/badge';
import Button from 'antd/lib/button';
import Drawer from 'antd/lib/drawer';
import Switch from 'antd/lib/switch';
import Tooltip from 'antd/lib/tooltip';
import { EyeOutlined } from '@ant-design/icons';

import { reviewActions } from 'actions/review-actions';
import { DimensionType } from 'cvat-core-wrapper';
import { CombinedState } from 'reducers';
import { shallowEqual } from 'utils/redux';

import IssueMarkers3D from './issue-markers-3d';
import DefectContextMenu3D from './defect-context-menu-3d';
import IssuesListQCComponent from './issues-list-qc';
import {
    hasNative3dReviewSeams,
    SIDEBAR_TAB_SELECT_EVENT,
    type SidebarTabSelectDetail,
} from './utils/plugin-di';

const EmptyUpstreamIssuesList = (): JSX.Element => <></>;

/**
 * Standalone DI host mounted into stock `annotationPage.player.slider`.
 *
 * - When native `cvat-base` DI seams (`reviewWorkspace3D` + `issuesList`) are active, renders
 *   nothing so there is zero duplicate UI.
 * - When loaded via `CLIENT_PLUGINS` on unpatched stock `cvat-base`, mounts `<IssueMarkers3D />`,
 *   `<DefectContextMenu3D />`, and a compact `Review 3D / Issues` toggle opening an AntD Drawer
 *   with the full `<IssuesListQCComponent />` + read-only annotation lock toggle.
 */
export default function Review3dDiHost(): JSX.Element | null {
    const dispatch = useDispatch();
    const {
        is3D,
        jobId,
        hasNativeSeams,
        openIssuesCount,
        issuesHidden,
    } = useSelector((state: CombinedState) => {
        const job = state.annotation.job.instance;
        const issues = state.review.issues || [];
        return {
            is3D: job?.dimension === DimensionType.DIMENSION_3D,
            jobId: (job?.id as number | undefined) ?? null,
            hasNativeSeams: hasNative3dReviewSeams(state.plugins as any),
            openIssuesCount: issues.filter((iss) => !iss.resolved).length,
            issuesHidden: state.review.issuesHidden,
        };
    }, shallowEqual);

    const [drawerOpen, setDrawerOpen] = useState(false);
    const [readonlyReview, setReadonlyReview] = useState(false);

    useEffect(() => {
        if (!is3D || hasNativeSeams) {
            return undefined;
        }
        const onSelectTab = (event: Event): void => {
            const detail = (event as CustomEvent<SidebarTabSelectDetail>)?.detail;
            if (detail?.tab === 'issues') {
                setDrawerOpen(detail.open !== false);
            }
        };
        const onFocusIssue = (): void => {
            setDrawerOpen(true);
        };
        window.addEventListener(SIDEBAR_TAB_SELECT_EVENT, onSelectTab);
        window.addEventListener('cvat-ext:focus-issue', onFocusIssue);
        return () => {
            window.removeEventListener(SIDEBAR_TAB_SELECT_EVENT, onSelectTab);
            window.removeEventListener('cvat-ext:focus-issue', onFocusIssue);
        };
    }, [is3D, hasNativeSeams]);

    useEffect(() => {
        if (!is3D || hasNativeSeams || typeof document === 'undefined') {
            return undefined;
        }
        if (readonlyReview) {
            document.body.dataset.qcReadonlyAnnotations = 'true';
        } else {
            delete document.body.dataset.qcReadonlyAnnotations;
        }
        window.dispatchEvent(new CustomEvent('cvat-ext:readonly-review-changed', {
            detail: { readonly: readonlyReview },
        }));
        return () => {
            delete document.body.dataset.qcReadonlyAnnotations;
            window.dispatchEvent(new CustomEvent('cvat-ext:readonly-review-changed', {
                detail: { readonly: false },
            }));
        };
    }, [is3D, hasNativeSeams, readonlyReview]);

    useEffect(() => {
        setDrawerOpen(false);
        setReadonlyReview(false);
    }, [jobId]);

    if (!is3D || hasNativeSeams) {
        return null;
    }

    const handleToggleDrawer = (): void => {
        setDrawerOpen((prev) => {
            const next = !prev;
            if (next && issuesHidden) {
                dispatch(reviewActions.switchIssuesHiddenFlag(false));
            }
            return next;
        });
    };

    return (
        <>
            <IssueMarkers3D />
            <DefectContextMenu3D />
            <span
                className='cvat-ext-review3d-di-trigger'
                style={{ display: 'inline-flex', alignItems: 'center', marginLeft: 8 }}
            >
                <Tooltip title='Mở bảng Review 3D & danh sách lỗi (DI standalone)'>
                    <Badge count={openIssuesCount} size='small' offset={[-2, 2]}>
                        <Button
                            size='small'
                            type={drawerOpen ? 'primary' : 'default'}
                            icon={<EyeOutlined />}
                            onClick={handleToggleDrawer}
                        >
                            Review 3D
                        </Button>
                    </Badge>
                </Tooltip>
            </span>
            <Drawer
                title={(
                    <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}>
                        <span>Review 3D · Issues</span>
                        <span style={{ fontSize: 12, fontWeight: 400, display: 'inline-flex', alignItems: 'center', gap: 6 }}>
                            <span>Chỉ đọc</span>
                            <Switch
                                size='small'
                                checked={readonlyReview}
                                onChange={setReadonlyReview}
                            />
                        </span>
                    </div>
                )}
                placement='right'
                width={380}
                mask={false}
                open={drawerOpen}
                onClose={() => setDrawerOpen(false)}
                bodyStyle={{ padding: 0, height: '100%', display: 'flex', flexDirection: 'column' }}
            >
                <IssuesListQCComponent UpstreamIssuesList={EmptyUpstreamIssuesList} />
            </Drawer>
        </>
    );
}
