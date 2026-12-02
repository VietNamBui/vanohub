// Copyright (C) CVAT.ai Corporation
//
// SPDX-License-Identifier: MIT

import React from 'react';
import dayjs from 'dayjs';
import { DownOutlined, RightOutlined } from '@ant-design/icons';
import Button from 'antd/lib/button';
import Text from 'antd/lib/typography/Text';
import CVATTooltip from 'components/common/cvat-tooltip';
import { Issue, ObjectState } from 'cvat-core-wrapper';
import {
    getIssueCategoryInfo,
    IssueCategoryInfo,
    parseIssueComment,
    ParsedIssueMessage,
    plainTitleForIssue,
} from './utils/issue-taxonomy';
import { sanitizeUserFacingText } from './sidebar/qc-types';

interface QcDismissedFpDrawerProps {
    issues: Issue[];
    expanded: boolean;
    onToggleExpanded: () => void;
    states: ObjectState[];
    issueCategoriesMap: Record<string, IssueCategoryInfo> | null;
    selectedIssueId: number | null;
    fetchingIssueId: number | null;
    canResolve: boolean;
    canReopenFp?: boolean;
    findBoundState: (states: ObjectState[], position?: number[]) => ObjectState | null;
    describeScope: (
        issue: Issue,
        boundState: ObjectState | null,
        parsed: ParsedIssueMessage,
    ) => { targetText: string; scopeText: string };
    onSelectIssue: (issue: Issue) => void;
    onReopenToQc: (issueId: number) => void;
}

export default function QcDismissedFpDrawer({
    issues,
    expanded,
    onToggleExpanded,
    states,
    issueCategoriesMap,
    selectedIssueId,
    fetchingIssueId,
    canResolve,
    canReopenFp,
    findBoundState,
    describeScope,
    onSelectIssue,
    onReopenToQc,
}: QcDismissedFpDrawerProps): JSX.Element | null {
    if (issues.length === 0) {
        return null;
    }

    return (
        <div className='cvat-qc-fp-audit-section'>
            <button
                type='button'
                className='cvat-qc-fp-audit-toggle'
                onClick={onToggleExpanded}
            >
                <span className='cvat-qc-fp-audit-toggle-left'>
                    {expanded ? <DownOutlined /> : <RightOutlined />}
                    <span>{`Bác bỏ FP (${issues.length})`}</span>
                </span>
                <span className='cvat-qc-fp-audit-hint'>Nhật ký</span>
            </button>

            {expanded && (
                <div className='cvat-qc-fp-audit-list'>
                    {issues.map((fpIssue: Issue) => {
                        const fpId = fpIssue.id as number;
                        const fpFirst = fpIssue.comments?.[0];
                        const fpParsed = parseIssueComment(fpFirst?.message || '');
                        const fpTitle = sanitizeUserFacingText(plainTitleForIssue(fpParsed));
                        const fpBound = findBoundState(states, fpIssue.position);
                        const { targetText: fpTarget } = describeScope(fpIssue, fpBound, fpParsed);
                        const fpCat = getIssueCategoryInfo(fpIssue, issueCategoriesMap);
                        const dismissedAgo = fpCat.dismissed_at && dayjs(fpCat.dismissed_at).isValid() ?
                            dayjs(fpCat.dismissed_at).fromNow() :
                            '';
                        const isSelected = selectedIssueId === fpId;
                        const isBusy = fetchingIssueId === fpId;

                        return (
                            <div
                                key={fpId}
                                id={`cvat-objects-sidebar-fp-audit-item-${fpId}`}
                                className={`cvat-qc-fp-audit-card ${isSelected ? 'selected' : ''}`}
                                onClick={() => onSelectIssue(fpIssue)}
                            >
                                <div className='cvat-qc-fp-audit-card-top'>
                                    <span className='cvat-qc-fp-audit-card-title'>
                                        <Text strong style={{ fontSize: 11 }}>{`#${fpId} · ${fpTitle}`}</Text>
                                        <span className='cvat-issue-frame-badge'>{`F${fpIssue.frame}`}</span>
                                    </span>
                                    {(canReopenFp ?? canResolve) && fpId > 0 && (
                                        <span onClick={(e) => e.stopPropagation()}>
                                            <CVATTooltip title='QC Lv1: Mở lại thành lỗi QC thủ công'>
                                                <Button
                                                    size='small'
                                                    type='link'
                                                    danger
                                                    loading={isBusy}
                                                    className='cvat-issue-inline-wf-btn'
                                                    onClick={() => onReopenToQc(fpId)}
                                                >
                                                    Mở lại → QC
                                                </Button>
                                            </CVATTooltip>
                                        </span>
                                    )}
                                </div>
                                <div className='cvat-qc-fp-audit-card-meta'>
                                    <span>{fpTarget}</span>
                                    <span>
                                        {` · Đã bác bỏ${fpCat.dismissed_by ? ` bởi ${sanitizeUserFacingText(fpCat.dismissed_by)}` : ''}`}
                                        {dismissedAgo ? ` (${dismissedAgo})` : ''}
                                    </span>
                                </div>
                                {fpCat.dismiss_reason && (
                                    <div className='cvat-qc-fp-audit-card-reason'>
                                        {`Lý do: "${sanitizeUserFacingText(fpCat.dismiss_reason)}"`}
                                    </div>
                                )}
                            </div>
                        );
                    })}
                </div>
            )}
        </div>
    );
}
