// Copyright (C) CVAT.ai Corporation
//
// SPDX-License-Identifier: MIT

import React from 'react';
import {
    CheckOutlined,
    DeleteOutlined,
    DownOutlined,
    EditOutlined,
    MoreOutlined,
    RightOutlined,
    RollbackOutlined,
    StopOutlined,
} from '@ant-design/icons';
import Button from 'antd/lib/button';
import Checkbox from 'antd/lib/checkbox';
import Dropdown from 'antd/lib/dropdown';
import Input from 'antd/lib/input';
import type { MenuProps } from 'antd/lib/menu';
import Popconfirm from 'antd/lib/popconfirm';
import Space from 'antd/lib/space';
import Text from 'antd/lib/typography/Text';
import {
    Issue,
    ObjectState,
} from 'cvat-core-wrapper';

import {
    formatThreadComment,
    getIssueDisputeInfo,
    getIssueResolutionBasis,
    getIssueStatus,
    isIssueQcFixed,
    isIssueReopened,
    IssueStatus,
} from '../utils/issue-resolution';
import {
    deriveIssueCardActions,
    formatSeverityLabel,
    getIssueCategoryInfo,
    isEscalationIssue,
    IssueCategoryInfo,
    IssueTaxonomy,
    parseIssueComment,
    parseRulingFromComments,
    plainTitleForIssue,
    RoleCapabilities,
} from '../utils/issue-taxonomy';
import { Tier1IssuePatchEntry } from '../utils/tier1-patch-client';
import { formatRootCauseLabel } from './qc-ruling-modal';
import {
    describeIssueScope,
    findIssueCuboidState,
    formatVisibilityPill,
    hasIssueBoundCuboid,
} from './qc-types';

export interface ReworkDeltaSummary {
    label: string;
    dPosM: number;
    dDimM: number;
    dYawDeg: number;
    isMicroEdit: boolean;
}

export interface PriorReworkDiff {
    stage: 'S2' | 'S1' | 'S0';
    dPosM: number;
    dDimM: number;
    dYawDeg: number;
    isMicroEdit: boolean;
    priorPoints?: number[];
    /** Human label of what the primary delta compares (e.g. "Since annotator submit"). */
    label?: string;
    /** Additional role-specific deltas (L2: "L1 review" S1->S2, "Since L1 approval" S2->now). */
    extra?: ReworkDeltaSummary[];
}

export function formatReworkDelta(d: { dPosM: number; dYawDeg: number; dDimM: number }): string {
    return `Δpos ${d.dPosM.toFixed(2)}m · Δyaw ${d.dYawDeg.toFixed(1)}° · Δdim ${d.dDimM.toFixed(2)}m`;
}

export interface VisibleCardMeta {
    visibleReworkDiff: PriorReworkDiff | null;
    visibleRootCause: string;
}

export function getVisibleCardMetaForRole(
    isAnnotator: boolean,
    reworkDiff?: PriorReworkDiff | null,
    rootCause?: string,
): VisibleCardMeta {
    if (isAnnotator) {
        return {
            visibleReworkDiff: null,
            visibleRootCause: '',
        };
    }
    return {
        visibleReworkDiff: reworkDiff ?? null,
        visibleRootCause: rootCause || '',
    };
}

export interface QcIssueCardProps {
    issue: Issue;
    states: ObjectState[];
    issueCategoriesMap: Record<string, IssueCategoryInfo> | null;
    taxonomy: IssueTaxonomy | null;
    roleCapabilities: RoleCapabilities;
    pipelineStep?: string;
    canEditAnnotations?: boolean;
    canResolve: boolean;
    availableLabels?: string[];
    selectedIssueId: number | null;
    fetchingIssueId: number | null;
    applyingPatchIssueId?: number | null;
    applyingRulingIssueId?: number | null;
    viewedReworkedIds: ReadonlySet<number>;
    tier1Patches?: Record<string, Tier1IssuePatchEntry>;
    reworkDiff?: PriorReworkDiff | null;
    rootCause?: string;
    expanded: boolean;
    replyDraft: string;
    disputeOpen: boolean;
    disputeDraft: string;
    submittingDispute: boolean;
    dismissFpOpen?: boolean;
    dismissFpDraft?: string;
    submittingDismissFp?: boolean;
    onSelectIssue: (issue: Issue) => void;
    onToggleExpand: (issueId: number, e: React.MouseEvent) => void;
    onChangeReplyDraft: (issueId: number, text: string) => void;
    onSubmitReply: (issueId: number) => void;
    onApplyTier1Patch?: (issue: Issue, patchEntry: Tier1IssuePatchEntry) => void;
    onApplyRulingLabel?: (issue: Issue, boundState: ObjectState, rulingLabel: string) => void;
    onMarkFixedFullTrack: (issueId: number) => void;
    onToggleDisputeOpen: (issueId: number, open: boolean) => void;
    onChangeDisputeDraft: (issueId: number, text: string) => void;
    onSubmitDispute: (issueId: number) => void;
    onToggleDismissFpOpen?: (issueId: number, open: boolean) => void;
    onChangeDismissFpDraft?: (issueId: number, text: string) => void;
    onSubmitDismissFp?: (issueId: number) => void;
    onOpenRulingModal: (issue: Issue, boundState: ObjectState | null, hasBoundCuboid: boolean, plainTitle: string) => void;
    onEscalateDispute: (issueId: number) => void;
    onResolveConsensus: (issueId: number, confirmNoObject?: boolean) => void;
    onResolveCustomer?: (issueId: number, confirmNoObject?: boolean) => void;
    onAcceptIssue: (issueId: number, isDisputed: boolean, rootCause?: string) => void;
    onDismissIssue: (issueId: number, rootCause?: string) => void;
    onRejectIssueFix: (issueId: number, rootCause?: string) => void;
    onReopenResolvedIssue: (issueId: number, rootCause?: string) => void;
    onEditIssue?: (issue: Issue) => void;
    onDeleteIssue: (issueId: number) => void;
    onMarkQcFixed?: (issueId: number) => void;
    selectableForComplete?: boolean;
    checkedForComplete?: boolean;
    onToggleCheckForComplete?: (issueId: number, checked: boolean) => void;
}

function getStatusClass(issue: Issue, status?: string): string {
    if (issue.resolved || status === IssueStatus.RESOLVED) return 'is-resolved';
    if (status === IssueStatus.NOT_AN_ISSUE) return 'is-not-an-issue';
    if (status === IssueStatus.UNCLEAR) return 'is-unclear';
    if (status === IssueStatus.ADDRESSED) return 'is-addressed';
    return 'is-open';
}

export default function QcIssueCard(props: QcIssueCardProps): JSX.Element {
    const {
        issue,
        states,
        issueCategoriesMap,
        taxonomy,
        roleCapabilities,
        pipelineStep,
        canEditAnnotations,
        availableLabels = [],
        selectedIssueId,
        fetchingIssueId,
        applyingRulingIssueId = null,
        viewedReworkedIds,
        reworkDiff = null,
        rootCause,
        expanded,
        replyDraft,
        disputeOpen,
        disputeDraft,
        submittingDispute,
        onSelectIssue,
        onToggleExpand,
        onChangeReplyDraft,
        onSubmitReply,
        onApplyRulingLabel,
        onMarkFixedFullTrack,
        onToggleDisputeOpen,
        onChangeDisputeDraft,
        onSubmitDispute,
        onOpenRulingModal,
        onEscalateDispute,
        onResolveConsensus,
        onResolveCustomer,
        onAcceptIssue,
        onDismissIssue,
        onRejectIssueFix,
        onReopenResolvedIssue,
        onEditIssue,
        onDeleteIssue,
        onMarkQcFixed,
        selectableForComplete = false,
        checkedForComplete = false,
        onToggleCheckForComplete,
    } = props;

    const issueId = typeof issue.id === 'number' ? issue.id : -1;
    const isOptimistic = issueId < 0;
    const comments = issue.comments || [];
    const firstComment = comments[0];
    const parsed = parseIssueComment(firstComment?.message || '');
    const plainTitle = plainTitleForIssue(parsed);
    const status = getIssueStatus(issue);
    const isSelected = selectedIssueId === issueId;
    const isBusy = fetchingIssueId === issueId;
    const isViewed = viewedReworkedIds.has(issueId);
    const catInfo = getIssueCategoryInfo(issue, issueCategoriesMap);
    const isPrelabelIssue = catInfo.category === 'prelabel';
    const qcFixed = isIssueQcFixed(issue);
    const reopened = isIssueReopened(issue);
    const disputeInfo = getIssueDisputeInfo(issue);
    const rulingInfo = parseRulingFromComments(issue);
    const hasRuling = Boolean(rulingInfo);
    const activeRuling = Boolean(rulingInfo && !issue.resolved);
    const boundState = findIssueCuboidState(states, issue.position);
    const hasBoundCuboid = hasIssueBoundCuboid(issue, boundState, parsed);
    const rulingAppliedClassMatch = Boolean(
        activeRuling && rulingInfo && boundState && boundState.label?.name === rulingInfo.rulingLabel,
    );
    const isEscalatedHold = isEscalationIssue(parsed, taxonomy);
    const isPipelineHold = (parsed.code || '').toUpperCase().startsWith('FMT-') || parsed.owner === 'pipeline';
    const effectiveSev: 'minor' | 'major' | 'critical' = (
        parsed.severity === 'minor' || parsed.severity === 'critical' ? parsed.severity : 'major'
    );
    const precedentCode = (parsed.params.precedent_code || catInfo?.cited_precedent_code || '').trim();
    const precedentDecision = (catInfo?.cited_precedent_decision || parsed.params.precedent_decision || '').trim();
    const precedentRule = (catInfo?.cited_precedent_rule || parsed.params.precedent_rule || '').trim();
    const needsNewPrecedent = parsed.params.needs_new_precedent === 'true' ||
        catInfo?.precedent_match_status === 'unmatched_escalated';

    const cardActions = deriveIssueCardActions({
        capabilities: roleCapabilities,
        pipelineStep,
        canEditAnnotations,
        severity: effectiveSev,
        isEscalation: isEscalatedHold || (needsNewPrecedent && !hasRuling),
        resolved: Boolean(issue.resolved),
        status,
        isAddressed: status === IssueStatus.ADDRESSED,
        isDisputed: disputeInfo.isDisputed,
        isPrelabelIssue,
        isPipelineHold,
        hasApplicablePatch: false,
        hasRuling,
        hasBoundCuboid,
    });

    const visibleMeta = getVisibleCardMetaForRole(
        roleCapabilities.isAnnotator,
        reworkDiff,
        rootCause,
    );

    const scopeDesc = describeIssueScope(issue, boundState, parsed);
    const locText = scopeDesc.scopeText || scopeDesc.targetText;
    const visPill = formatVisibilityPill(parsed.params.visibility);
    const resolutionBasis = issue.resolved ? getIssueResolutionBasis(issue) : null;

    let statusText = 'Mở';
    if (issue.resolved && resolutionBasis === 'consensus') statusText = 'Đồng thuận';
    else if (issue.resolved && resolutionBasis === 'customer') statusText = 'Quy tắc KH';
    else if (qcFixed || issue.resolved) statusText = 'Đã đóng';
    else if (activeRuling && rulingInfo) statusText = `Phán quyết: ${rulingInfo.rulingLabel}`;
    else if (status === IssueStatus.UNCLEAR) statusText = 'Chờ QC Lv2';
    else if (disputeInfo.isDisputed) statusText = 'Khiếu nại';
    else if (status === IssueStatus.ADDRESSED) statusText = isViewed ? 'Đã sửa·Đã xem' : 'Đã sửa';
    else if (reopened) statusText = 'Mở lại';

    const menuItems: MenuProps['items'] = [];
    if (!isOptimistic && cardActions.showDismiss) {
        menuItems.push({
            key: 'dismiss',
            icon: <StopOutlined />,
            label: 'Bác bỏ lỗi',
            onClick: () => onDismissIssue(issueId),
        });
    }
    if (!isOptimistic && cardActions.showAcceptConsensus) {
        menuItems.push({
            key: 'accept_consensus',
            icon: <CheckOutlined />,
            label: 'Duyệt đồng thuận',
            onClick: () => onResolveConsensus(issueId, false),
        });
    }
    if (!isOptimistic && cardActions.showAcceptCustomer && onResolveCustomer) {
        menuItems.push({
            key: 'accept_customer',
            icon: <CheckOutlined />,
            label: 'Duyệt quy tắc KH',
            onClick: () => onResolveCustomer(issueId, false),
        });
    }
    if (!isOptimistic && cardActions.showReopenFix) {
        menuItems.push({
            key: 'reject_fix',
            icon: <RollbackOutlined />,
            label: 'Từ chối & Mở lại',
            onClick: () => onRejectIssueFix(issueId),
        });
    }
    if (!isOptimistic && cardActions.showReopenResolved) {
        menuItems.push({
            key: 'reopen_closed',
            icon: <RollbackOutlined />,
            label: 'Mở lại lỗi đã đóng',
            onClick: () => onReopenResolvedIssue(issueId),
        });
    }
    if (!isOptimistic && cardActions.showEdit && onEditIssue) {
        menuItems.push({
            key: 'edit',
            icon: <EditOutlined />,
            label: 'Sửa lỗi',
            onClick: () => onEditIssue(issue),
        });
    }
    if (!isOptimistic && cardActions.showEscalateDispute) {
        menuItems.push({
            key: 'escalate_l2',
            label: 'Chuyển cấp',
            onClick: () => onEscalateDispute(issueId),
        });
    }
    if (!isOptimistic && cardActions.showDelete) {
        menuItems.push({
            key: 'delete',
            danger: true,
            icon: <DeleteOutlined />,
            label: 'Xóa lỗi',
            onClick: () => onDeleteIssue(issueId),
        });
    }

    const sevDotClass = effectiveSev === 'critical' ?
        'sev-critical' :
        effectiveSev === 'minor' ? 'sev-minor' : 'sev-major';

    return (
        <div
            id={`cvat-objects-sidebar-issue-item-${issueId}`}
            className={[
                'cvat-objects-sidebar-issue-item',
                'cvat-simple-issue-card',
                getStatusClass(issue, status),
                isSelected ? 'is-active' : '',
            ].filter(Boolean).join(' ')}
            onClick={() => onSelectIssue(issue)}
        >
            <div className='cvat-qc-issue-row-compact' onClick={(e) => onToggleExpand(issueId, e)}>
                {selectableForComplete && !isOptimistic && (
                    <span className='cvat-simple-issue-select-checkbox' onClick={(e) => e.stopPropagation()}>
                        <Checkbox
                            checked={checkedForComplete}
                            onChange={(e) => onToggleCheckForComplete?.(issueId, e.target.checked)}
                        />
                    </span>
                )}
                <span
                    className={`cvat-qc-sev-dot ${roleCapabilities.isAnnotator ? 'is-major' : sevDotClass}`}
                    title={roleCapabilities.isAnnotator ? undefined : formatSeverityLabel(effectiveSev)}
                />
                {!roleCapabilities.isAnnotator && (
                    <span className='cvat-issue-code-mono-pill'>{parsed.code || 'DEF'}</span>
                )}
                <span className='cvat-qc-row-loc'>{`F${issue.frame}`}</span>
                <span className='cvat-qc-row-summary' title={plainTitle}>
                    {isOptimistic ? `Đang lưu… ${plainTitle}` : `#${issueId} ${plainTitle}`}
                </span>
                <span className='cvat-qc-row-status'>{statusText}</span>
                {expanded ? <DownOutlined style={{ fontSize: 10 }} /> : <RightOutlined style={{ fontSize: 10 }} />}
            </div>

            {expanded && (
                <div className='cvat-qc-issue-expanded' onClick={(e) => e.stopPropagation()}>
                    <div className='cvat-qc-expanded-top'>
                        <div className='cvat-qc-expanded-badges'>
                            {!roleCapabilities.isAnnotator && (
                                <span className={`cvat-issue-severity-pill is-${effectiveSev}`}>
                                    {formatSeverityLabel(effectiveSev)}
                                </span>
                            )}
                            {locText && <span className='cvat-issue-frame-badge'>{locText}</span>}
                            {visPill && <span className='cvat-issue-param-pill'>{visPill}</span>}
                            {isPrelabelIssue && <span className='cvat-issue-source-badge'>Tự động</span>}
                            {visibleMeta.visibleRootCause && (
                                <span className='cvat-qc-root-cause-pill'>
                                    {formatRootCauseLabel(visibleMeta.visibleRootCause)}
                                </span>
                            )}
                        </div>
                    </div>

                    {parsed.displayNotes && (
                        <div className='cvat-qc-expanded-notes'>{parsed.displayNotes}</div>
                    )}

                    {(precedentCode || needsNewPrecedent) && (
                        <div className='cvat-qc-precedent-inline-banner'>
                            {precedentCode ? (
                                <div>
                                    <strong>{`Tiền lệ ${precedentCode}`}</strong>
                                    {precedentDecision ? ` · ${precedentDecision}` : ''}
                                    {precedentRule && (
                                        <div style={{ fontSize: 11, marginTop: 2 }}>
                                            {`Quy tắc: ${precedentRule}`}
                                        </div>
                                    )}
                                </div>
                            ) : 'Chưa có tiền lệ — chờ phán quyết mới'}
                        </div>
                    )}

                    {visibleMeta.visibleReworkDiff && (
                        <div className='cvat-qc-rework-diff-row'>
                            <span className='cvat-qc-rework-diff-pill' title={`So với bản chụp ${visibleMeta.visibleReworkDiff.stage}`}>
                                {`${visibleMeta.visibleReworkDiff.label || visibleMeta.visibleReworkDiff.stage}: ${formatReworkDelta(visibleMeta.visibleReworkDiff)}`}
                            </span>
                            {(visibleMeta.visibleReworkDiff.extra || []).map((x) => (
                                <span
                                    key={x.label}
                                    className={`cvat-qc-rework-diff-pill is-extra${x.isMicroEdit ? ' is-zero' : ''}`}
                                >
                                    {`${x.label}: ${x.isMicroEdit ? 'không đổi' : formatReworkDelta(x)}`}
                                </span>
                            ))}
                            {visibleMeta.visibleReworkDiff.isMicroEdit && (
                                <span className='cvat-qc-micro-edit-badge'>Sửa vi mô</span>
                            )}
                        </div>
                    )}

                    {rulingInfo && (
                        <div className='cvat-simple-issue-ruling-banner'>
                            <strong>{`Phán quyết → ${rulingInfo.rulingLabel}`}</strong>
                            {rulingInfo.rulingNote ? `: ${rulingInfo.rulingNote}` : ''}
                        </div>
                    )}

                    {disputeInfo.isDisputed && (
                        <div className='cvat-simple-issue-dispute-banner'>
                            {`Khiếu nại: ${disputeInfo.comment || 'Gán nhãn khiếu nại lỗi này'}`}
                        </div>
                    )}

                    {comments.length > 1 && (
                        <div className='cvat-simple-issue-thread'>
                            {comments.slice(1).map((c, idx) => (
                                <div key={`${issueId}-c-${idx}`} className='cvat-simple-issue-comment'>
                                    <strong>{c.owner?.username || 'người dùng'}: </strong>
                                    {formatThreadComment(c.message)}
                                </div>
                            ))}
                        </div>
                    )}

                    {disputeOpen && !isOptimistic && (
                        <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                            <Input.TextArea
                                rows={2}
                                size='small'
                                placeholder='Lý do khiếu nại...'
                                value={disputeDraft}
                                onChange={(e) => onChangeDisputeDraft(issueId, e.target.value)}
                            />
                            <Space size={4}>
                                <Button
                                    size='small'
                                    type='primary'
                                    loading={submittingDispute}
                                    onClick={() => onSubmitDispute(issueId)}
                                >
                                    Gửi khiếu nại
                                </Button>
                                <Button size='small' onClick={() => onToggleDisputeOpen(issueId, false)}>
                                    Hủy
                                </Button>
                            </Space>
                        </div>
                    )}

                    {!issue.resolved && !isOptimistic && (
                        <div style={{ display: 'flex', gap: 4 }}>
                            <Input
                                size='small'
                                placeholder='Phản hồi...'
                                value={replyDraft}
                                onChange={(e) => onChangeReplyDraft(issueId, e.target.value)}
                                onPressEnter={() => onSubmitReply(issueId)}
                            />
                            <Button size='small' loading={isBusy} onClick={() => onSubmitReply(issueId)}>
                                Gửi
                            </Button>
                        </div>
                    )}

                    <div className='cvat-qc-expanded-footer'>
                        <div className='cvat-qc-action-cluster'>
                            {!isOptimistic && cardActions.showAnnotatorActions && (
                                <>
                                    <Button
                                        size='small'
                                        type='primary'
                                        loading={isBusy}
                                        icon={<CheckOutlined />}
                                        onClick={() => onMarkFixedFullTrack(issueId)}
                                    >
                                        Đã sửa
                                    </Button>
                                    {!rulingInfo && (
                                        <Button
                                            size='small'
                                            onClick={() => onToggleDisputeOpen(issueId, !disputeOpen)}
                                        >
                                            Khiếu nại
                                        </Button>
                                    )}
                                </>
                            )}

                            {!isOptimistic && activeRuling && rulingInfo && boundState && onApplyRulingLabel &&
                                !rulingAppliedClassMatch && availableLabels.includes(rulingInfo.rulingLabel) && (
                                <Button
                                    size='small'
                                    type='primary'
                                    loading={applyingRulingIssueId === issueId}
                                    onClick={() => onApplyRulingLabel(issue, boundState, rulingInfo.rulingLabel)}
                                >
                                    {`Áp dụng ${rulingInfo.rulingLabel}`}
                                </Button>
                            )}

                            {!isOptimistic && cardActions.showAccept && (
                                <Button
                                    size='small'
                                    type='primary'
                                    icon={<CheckOutlined />}
                                    loading={isBusy}
                                    onClick={() => onAcceptIssue(issueId, !isEscalatedHold && !hasRuling && disputeInfo.isDisputed)}
                                >
                                    {disputeInfo.isDisputed && !hasRuling && !isEscalatedHold ? 'Bác bỏ lỗi' : 'Xác nhận đạt'}
                                </Button>
                            )}

                            {!isOptimistic && cardActions.showQcFixed && onMarkQcFixed && (
                                <Button
                                    size='small'
                                    loading={isBusy}
                                    onClick={() => onMarkQcFixed(issueId)}
                                >
                                    QC tự sửa
                                </Button>
                            )}

                            {!isOptimistic && cardActions.showProvideRuling && (
                                <Button
                                    size='small'
                                    type='primary'
                                    onClick={() => onOpenRulingModal(issue, boundState, hasBoundCuboid, plainTitle)}
                                >
                                    Ban hành phán quyết
                                </Button>
                            )}

                            {!isOptimistic && cardActions.showAcceptConsensus && (
                                <Popconfirm
                                    title='Chốt hộp hiện tại theo đồng thuận?'
                                    okText='Xác nhận'
                                    cancelText='Hủy'
                                    onConfirm={() => onResolveConsensus(issueId, false)}
                                >
                                    <Button size='small' loading={isBusy}>Chốt hộp</Button>
                                </Popconfirm>
                            )}

                            {!isOptimistic && cardActions.showDismissNoObject && (
                                <Button
                                    size='small'
                                    loading={isBusy}
                                    onClick={() => onDismissIssue(issueId)}
                                >
                                    Bác bỏ lỗi
                                </Button>
                            )}
                        </div>

                        {menuItems.length > 0 && (
                            <Dropdown menu={{ items: menuItems }} trigger={['click']} placement='bottomRight'>
                                <Button size='small' icon={<MoreOutlined />} />
                            </Dropdown>
                        )}
                    </div>
                </div>
            )}
        </div>
    );
}
