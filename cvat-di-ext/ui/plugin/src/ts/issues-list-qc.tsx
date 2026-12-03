// Copyright (C) CVAT.ai Corporation
//
// SPDX-License-Identifier: MIT

import React, {
    useCallback, useEffect, useMemo, useState,
} from 'react';
import { useDispatch, useSelector } from 'react-redux';
import {
    EyeInvisibleOutlined,
    EyeOutlined,
    PlusOutlined,
    SearchOutlined,
} from '@ant-design/icons';
import Badge from 'antd/lib/badge';
import Button from 'antd/lib/button';
import Empty from 'antd/lib/empty';
import Input from 'antd/lib/input';
import Select from 'antd/lib/select';
import Space from 'antd/lib/space';
import Tag from 'antd/lib/tag';
import Tooltip from 'antd/lib/tooltip';
import Text from 'antd/lib/typography/Text';

import { activateObject, changeFrameAsync } from 'actions/annotation-actions';
import { reviewActions } from 'actions/review-actions';
import { Canvas3d } from 'cvat-canvas3d-wrapper';
import {
    DimensionType, Issue, ObjectState, ObjectType,
} from 'cvat-core-wrapper';
import { CombinedState } from 'reducers';
import { shallowEqual } from 'utils/redux';

import { useCanvas3dBridge } from './canvas3d-bridge-di';
import {
    extractIssueFrameSpan,
    getIssueShapeServerID,
    getIssueTrackServerID,
} from './utils/issue-track';
import {
    ISSUE_STATUS_LABELS,
    IssueStatus,
    formatThreadComment,
    getIssueStatus,
} from './utils/issue-resolution';
import {
    SEVERITY_COLOR,
    SIMPLIFIED_ERROR_CATEGORIES,
    formatIssueFrameLabel,
    formatIssueObjectLabel,
    formatSeverityLabel,
    parseIssueComment,
    plainTitleForIssue,
} from './utils/issue-taxonomy';
import { triggerOpenQuickLogger } from './utils/quick-issue-logger-core';

export interface IssuesListQCProps {
    UpstreamIssuesList?: () => JSX.Element;
}

type StatusFilter = 'all' | 'open' | 'closed';

function statusTagColor(status: IssueStatus): string {
    switch (status) {
        case IssueStatus.ADDRESSED:
            return 'orange';
        case IssueStatus.RESOLVED:
        case IssueStatus.NOT_AN_ISSUE:
        case IssueStatus.PRELABEL_FP:
            return 'default';
        default:
            return 'red';
    }
}

/**
 * Strictly read-only issue list + jump-to-frame / 3D camera focus + `+ Ghi lỗi` trigger.
 * All lifecycle transitions (resolve, reopen, address, dispute, ruling, stage advance) stay in VanoHub.
 */
export default function IssuesListQCComponent({ UpstreamIssuesList }: IssuesListQCProps): JSX.Element {
    const dispatch = useDispatch();
    const {
        jobInstance,
        issues,
        frame,
        objectStates,
        issuesHidden,
        canvasInstance,
    } = useSelector((state: CombinedState) => ({
        jobInstance: state.annotation.job.instance,
        issues: (state.review.issues || []) as Issue[],
        frame: state.annotation.player.frame.number,
        objectStates: (state.annotation.annotations.states || []) as ObjectState[],
        issuesHidden: state.review.issuesHidden,
        canvasInstance: state.annotation.canvas.instance,
    }), shallowEqual);

    const is3D = jobInstance?.dimension === DimensionType.DIMENSION_3D;
    const canvas3dInstance = is3D && canvasInstance instanceof Canvas3d ? canvasInstance : null;
    const canvasBridge = useCanvas3dBridge(canvas3dInstance);

    const [statusFilter, setStatusFilter] = useState<StatusFilter>('all');
    const [categoryFilter, setCategoryFilter] = useState<string>('all');
    const [searchText, setSearchText] = useState<string>('');
    const [focusedIssueId, setFocusedIssueId] = useState<number | null>(null);
    const [expandedThreadIds, setExpandedThreadIds] = useState<Record<number, boolean>>({});

    useEffect(() => {
        setFocusedIssueId(null);
        setExpandedThreadIds({});
    }, [jobInstance?.id]);

    useEffect(() => {
        const onFocusIssue = (event: Event): void => {
            const detail = (event as CustomEvent<{ issueId?: number; frame?: number }>)?.detail;
            if (typeof detail?.issueId === 'number') {
                setFocusedIssueId(detail.issueId);
            }
        };
        window.addEventListener('cvat-ext:focus-issue', onFocusIssue);
        return () => window.removeEventListener('cvat-ext:focus-issue', onFocusIssue);
    }, []);

    const focusIssue = useCallback((issue: Issue) => {
        const issueId = typeof issue.id === 'number' ? issue.id : null;
        if (issueId !== null) {
            setFocusedIssueId(issueId);
        }
        if (typeof issue.frame === 'number' && issue.frame !== frame) {
            dispatch(changeFrameAsync(issue.frame) as any);
        }
        if (!is3D || !canvas3dInstance) {
            return;
        }
        const trackServerID = getIssueTrackServerID(issue.position);
        const shapeServerID = getIssueShapeServerID(issue.position);
        const matched = objectStates.find((st) => (
            (trackServerID !== null && st.objectType === ObjectType.TRACK && st.serverID === trackServerID) ||
            (shapeServerID !== null && st.objectType === ObjectType.SHAPE && st.serverID === shapeServerID)
        ));
        if (matched && typeof matched.clientID === 'number') {
            dispatch(activateObject(matched.clientID, null, null));
            canvas3dInstance.activate(matched.clientID);
            if (Array.isArray(matched.points) && matched.points.length >= 3) {
                canvasBridge.focusPosition(matched.points[0], matched.points[1], matched.points[2], true);
                return;
            }
        }
        if (Array.isArray(issue.position) && issue.position.length >= 3) {
            const [x, y, z] = issue.position;
            if (Number.isFinite(x) && Number.isFinite(y) && Number.isFinite(z)) {
                canvasBridge.focusPosition(x, y, z, true);
            }
        }
    }, [dispatch, frame, is3D, canvas3dInstance, objectStates, canvasBridge]);

    const openCount = useMemo(
        () => issues.filter((iss) => !iss.resolved).length,
        [issues],
    );

    const filteredIssues = useMemo(() => {
        const q = searchText.trim().toLowerCase();
        return [...issues]
            .filter((iss) => {
                if (statusFilter === 'open' && iss.resolved) return false;
                if (statusFilter === 'closed' && !iss.resolved) return false;
                const firstMsg = iss.comments?.[0]?.message || '';
                const parsed = parseIssueComment(firstMsg);
                if (categoryFilter !== 'all' && parsed.categoryCode !== categoryFilter) {
                    return false;
                }
                if (q) {
                    const title = plainTitleForIssue(parsed).toLowerCase();
                    const hay = `#${iss.id} ${parsed.code} ${parsed.categoryCode} ${title} ${parsed.displayNotes} f${iss.frame}`.toLowerCase();
                    if (!hay.includes(q)) return false;
                }
                return true;
            })
            .sort((a, b) => {
                if (Boolean(a.resolved) !== Boolean(b.resolved)) {
                    return a.resolved ? 1 : -1;
                }
                if (a.frame !== b.frame) return a.frame - b.frame;
                return (Number(b.id) || 0) - (Number(a.id) || 0);
            });
    }, [issues, statusFilter, categoryFilter, searchText]);

    const toggleThread = useCallback((id: number, e: React.MouseEvent) => {
        e.stopPropagation();
        setExpandedThreadIds((prev) => ({ ...prev, [id]: !prev[id] }));
    }, []);

    if (!is3D && UpstreamIssuesList) {
        return <UpstreamIssuesList />;
    }

    return (
        <div className='cvat-qc-sidebar-container'>
            <div className='cvat-qc-sidebar-header'>
                <div className='cvat-qc-sidebar-title-row'>
                    <Space size={6}>
                        <Text strong style={{ fontSize: 13 }}>Issues</Text>
                        <Badge
                            count={openCount}
                            showZero
                            style={{ backgroundColor: openCount > 0 ? '#ff4d4f' : '#8c8c8c' }}
                        />
                        <Text type='secondary' style={{ fontSize: 11 }}>{`/ ${issues.length}`}</Text>
                    </Space>
                    <Space size={4}>
                        <Tooltip title={issuesHidden ? 'Hiện đánh dấu lỗi trên canvas' : 'Ẩn đánh dấu lỗi trên canvas'}>
                            <Button
                                size='small'
                                type='text'
                                icon={issuesHidden ? <EyeInvisibleOutlined /> : <EyeOutlined />}
                                onClick={() => dispatch(reviewActions.switchIssuesHiddenFlag(!issuesHidden))}
                            />
                        </Tooltip>
                        <Button
                            size='small'
                            type='primary'
                            icon={<PlusOutlined />}
                            onClick={() => triggerOpenQuickLogger()}
                        >
                            Ghi lỗi
                        </Button>
                    </Space>
                </div>

                <div className='cvat-qc-sidebar-filters'>
                    <Input
                        size='small'
                        allowClear
                        prefix={<SearchOutlined />}
                        placeholder='Tìm mã lỗi, frame, ghi chú...'
                        value={searchText}
                        onChange={(e) => setSearchText(e.target.value)}
                    />
                    <div className='cvat-qc-sidebar-filter-row'>
                        <Select
                            size='small'
                            value={statusFilter}
                            onChange={(val) => setStatusFilter(val)}
                            style={{ flex: 1 }}
                            options={[
                                { value: 'all', label: `Tất cả (${issues.length})` },
                                { value: 'open', label: `Đang mở (${openCount})` },
                                { value: 'closed', label: `Đã đóng (${issues.length - openCount})` },
                            ]}
                        />
                        <Select
                            size='small'
                            value={categoryFilter}
                            onChange={(val) => setCategoryFilter(val)}
                            style={{ flex: 1 }}
                            options={[
                                { value: 'all', label: 'Mọi nhóm' },
                                ...SIMPLIFIED_ERROR_CATEGORIES.map((c) => ({
                                    value: c.code,
                                    label: `${c.code} · ${c.domainTitle || c.name}`,
                                })),
                            ]}
                        />
                    </div>
                </div>
            </div>

            <div className='cvat-qc-sidebar-list'>
                {filteredIssues.length === 0 ? (
                    <Empty
                        image={Empty.PRESENTED_IMAGE_SIMPLE}
                        description='Chưa có issue nào'
                        style={{ marginTop: 28 }}
                    />
                ) : (
                    filteredIssues.map((iss) => {
                        const iid = Number(iss.id);
                        const firstMsg = iss.comments?.[0]?.message || '';
                        const parsed = parseIssueComment(firstMsg);
                        const title = plainTitleForIssue(parsed);
                        const status = getIssueStatus(iss);
                        const span = extractIssueFrameSpan(iss);
                        const trackId = getIssueTrackServerID(iss.position);
                        const shapeId = getIssueShapeServerID(iss.position);
                        const objLabel = formatIssueObjectLabel({ trackId, shapeId });
                        const frameLabel = formatIssueFrameLabel({
                            frameNumber: iss.frame,
                            frameStart: span?.[0] ?? null,
                            frameEnd: span?.[1] ?? null,
                        });
                        const replies = (iss.comments || []).slice(1);
                        const threadOpen = Boolean(expandedThreadIds[iid]);
                        const isFocused = focusedIssueId === iid;

                        return (
                            <div
                                key={iid}
                                role='button'
                                tabIndex={0}
                                className={`cvat-qc-issue-card ${isFocused ? 'focused' : ''} ${iss.resolved ? 'resolved' : ''}`}
                                onClick={() => focusIssue(iss)}
                                onKeyDown={(e) => {
                                    if (e.key === 'Enter' || e.key === ' ') {
                                        e.preventDefault();
                                        focusIssue(iss);
                                    }
                                }}
                            >
                                <div className='cvat-qc-issue-card-top'>
                                    <Space size={4} wrap>
                                        <Text strong style={{ fontSize: 12 }}>{`#${iid}`}</Text>
                                        <Tag
                                            color={SEVERITY_COLOR[parsed.severity] || parsed.color}
                                            style={{ margin: 0, fontSize: 10 }}
                                        >
                                            {parsed.code}
                                        </Tag>
                                        <Tag color={statusTagColor(status)} style={{ margin: 0, fontSize: 10 }}>
                                            {ISSUE_STATUS_LABELS[status]}
                                        </Tag>
                                        {parsed.verdict === 'edge' && (
                                            <Tag color='gold' style={{ margin: 0, fontSize: 10 }}>
                                                Edge
                                            </Tag>
                                        )}
                                    </Space>
                                    <Text type='secondary' style={{ fontSize: 11 }}>
                                        {formatSeverityLabel(parsed.severity)}
                                    </Text>
                                </div>

                                <div className='cvat-qc-issue-card-title'>{title}</div>
                                {parsed.displayNotes && parsed.displayNotes !== title && (
                                    <div className='cvat-qc-issue-card-note'>{parsed.displayNotes}</div>
                                )}

                                <div className='cvat-qc-issue-card-meta'>
                                    <span>{frameLabel}</span>
                                    {objLabel && <span>{`· ${objLabel}`}</span>}
                                    {iss.owner?.username && <span>{`· ${iss.owner.username}`}</span>}
                                </div>

                                {replies.length > 0 && (
                                    <div className='cvat-qc-issue-card-thread'>
                                        <button
                                            type='button'
                                            className='cvat-qc-thread-toggle'
                                            onClick={(e) => toggleThread(iid, e)}
                                        >
                                            {threadOpen ? `Ẩn phản hồi (${replies.length})` : `Xem phản hồi (${replies.length})`}
                                        </button>
                                        {threadOpen && (
                                            <div className='cvat-qc-thread-items'>
                                                {replies.map((comment: any, idx: number) => {
                                                    const formatted = formatThreadComment(comment?.message);
                                                    if (!formatted) return null;
                                                    return (
                                                        <div key={comment?.id ?? idx} className='cvat-qc-thread-item'>
                                                            <strong>{comment?.owner?.username || 'user'}:</strong>{' '}
                                                            <span>{formatted}</span>
                                                        </div>
                                                    );
                                                })}
                                            </div>
                                        )}
                                    </div>
                                )}
                            </div>
                        );
                    })
                )}
            </div>
        </div>
    );
}
