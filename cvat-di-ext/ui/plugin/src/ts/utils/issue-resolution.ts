// Copyright (C) CVAT.ai Corporation
//
// SPDX-License-Identifier: MIT

import { Issue } from 'cvat-core-wrapper';

// Comments that record lifecycle transitions (see cvat/apps/engine/issue_gate.py).
// - ADDRESSED: written by the annotator when a fix is ready for QC verification (resolved=false).
// - UNCLEAR: written by QC when holding an issue for review/escalation (resolved=false).
// - NOT_AN_ISSUE: written by QC when closing a false alarm (resolved=true).
// - REOPENED: written by QC when rejecting a fix or reopening a closed issue.
export const ADDRESSED_MARKER = '[ADDRESSED]';
export const UNCLEAR_MARKER = '[UNCLEAR]';
export const NOT_AN_ISSUE_MARKER = '[NOT-AN-ISSUE]';
export const PRELABEL_FP_MARKER = '[PRELABEL-FP]';
export const REOPENED_MARKER = '[REOPENED]';
export const QC_FIXED_MARKER = '[QC-FIXED]';
export const CONSENSUS_BASIS_TAG = '[BASIS:consensus]';
export const CUSTOMER_BASIS_TAG = '[BASIS:customer]';

export type IssueResolutionBasis = 'consensus' | 'customer';

export enum IssueStatus {
    OPEN = 'open',
    ADDRESSED = 'addressed',
    UNCLEAR = 'unclear',
    RESOLVED = 'resolved',
    NOT_AN_ISSUE = 'not-an-issue',
    PRELABEL_FP = 'prelabel-fp',
}

export const ISSUE_STATUS_LABELS: Record<IssueStatus, string> = {
    [IssueStatus.OPEN]: 'Mở',
    [IssueStatus.ADDRESSED]: 'Đã sửa',
    [IssueStatus.UNCLEAR]: 'Mở',
    [IssueStatus.RESOLVED]: 'Đã đóng',
    [IssueStatus.NOT_AN_ISSUE]: 'Đã đóng',
    [IssueStatus.PRELABEL_FP]: 'Bác bỏ tiền nhãn',
};

export function isResolutionComment(message: string | undefined): boolean {
    if (!message) return false;
    const trimmed = message.trimStart();
    return (
        trimmed.startsWith(ADDRESSED_MARKER) ||
        trimmed.startsWith(UNCLEAR_MARKER) ||
        trimmed.startsWith(NOT_AN_ISSUE_MARKER) ||
        trimmed.startsWith(PRELABEL_FP_MARKER) ||
        trimmed.startsWith(REOPENED_MARKER) ||
        trimmed.startsWith(QC_FIXED_MARKER)
    );
}

export function isIssueQcFixed(issue: Pick<Issue, 'resolved' | 'comments'>): boolean {
    if (!issue.resolved) return false;
    const lastMarker = [...(issue.comments || [])].reverse().find((comment) => {
        const trimmed = comment.message?.trimStart() ?? '';
        return (
            trimmed.startsWith(QC_FIXED_MARKER) ||
            trimmed.startsWith(NOT_AN_ISSUE_MARKER) ||
            trimmed.startsWith(PRELABEL_FP_MARKER) ||
            trimmed.startsWith(REOPENED_MARKER)
        );
    });
    return Boolean(lastMarker?.message?.trimStart().startsWith(QC_FIXED_MARKER));
}

export function getIssueStatus(issue: Pick<Issue, 'resolved' | 'comments'>): IssueStatus {
    const comments = issue.comments || [];
    if (!issue.resolved) {
        const lastOpenMarker = [...comments].reverse().find((comment) => {
            const trimmed = comment.message?.trimStart() ?? '';
            return (
                trimmed.startsWith(ADDRESSED_MARKER) ||
                trimmed.startsWith(UNCLEAR_MARKER) ||
                trimmed.startsWith(REOPENED_MARKER)
            );
        });
        const msg = lastOpenMarker?.message?.trimStart() ?? '';
        if (msg.startsWith(ADDRESSED_MARKER)) {
            return IssueStatus.ADDRESSED;
        }
        if (msg.startsWith(UNCLEAR_MARKER)) {
            return IssueStatus.UNCLEAR;
        }
        return IssueStatus.OPEN;
    }

    const lastClosedMarker = [...comments].reverse().find((comment) => {
        const trimmed = comment.message?.trimStart() ?? '';
        return (
            trimmed.startsWith(PRELABEL_FP_MARKER) ||
            trimmed.startsWith(NOT_AN_ISSUE_MARKER) ||
            trimmed.startsWith(REOPENED_MARKER)
        );
    });
    const closedMsg = lastClosedMarker?.message?.trimStart() ?? '';
    if (closedMsg.startsWith(PRELABEL_FP_MARKER)) {
        return IssueStatus.PRELABEL_FP;
    }
    return closedMsg.startsWith(NOT_AN_ISSUE_MARKER) ?
        IssueStatus.NOT_AN_ISSUE : IssueStatus.RESOLVED;
}

export function getPrelabelFpDismissalFromComments(
    issue: Pick<Issue, 'resolved' | 'comments'>,
): { isDismissedFp: boolean; reason: string; dismissedBy: string | null } {
    if (!issue.resolved) {
        return { isDismissedFp: false, reason: '', dismissedBy: null };
    }
    const lastClosedMarker = [...(issue.comments || [])].reverse().find((comment) => {
        const trimmed = comment.message?.trimStart() ?? '';
        return (
            trimmed.startsWith(PRELABEL_FP_MARKER) ||
            trimmed.startsWith(NOT_AN_ISSUE_MARKER) ||
            trimmed.startsWith(QC_FIXED_MARKER) ||
            trimmed.startsWith('[RESOLVED]') ||
            trimmed.startsWith(REOPENED_MARKER)
        );
    });
    const msg = lastClosedMarker?.message?.trimStart() ?? '';
    if (msg.startsWith(PRELABEL_FP_MARKER)) {
        return {
            isDismissedFp: true,
            reason: msg.slice(PRELABEL_FP_MARKER.length).trim(),
            dismissedBy: (lastClosedMarker as any)?.owner?.username || null,
        };
    }
    return { isDismissedFp: false, reason: '', dismissedBy: null };
}

export function isIssueReopened(issue: Pick<Issue, 'resolved' | 'comments'>): boolean {
    if (issue.resolved) return false;
    const lastOpenMarker = [...(issue.comments || [])].reverse().find((comment) => {
        const trimmed = comment.message?.trimStart() ?? '';
        return (
            trimmed.startsWith(ADDRESSED_MARKER) ||
            trimmed.startsWith(UNCLEAR_MARKER) ||
            trimmed.startsWith(REOPENED_MARKER)
        );
    });
    return Boolean(lastOpenMarker?.message?.trimStart().startsWith(REOPENED_MARKER));
}

export function getIssueDisputeInfo(issue: Pick<Issue, 'resolved' | 'comments'>): { isDisputed: boolean; comment: string } {
    if (issue.resolved) return { isDisputed: false, comment: '' };
    // Keep [ADDRESSED] Dispute: <reason> active even if L1 QC escalates via [UNCLEAR];
    // cleared only by [REOPENED] or a subsequent non-dispute [ADDRESSED] or closing.
    const lastDisputeOrReset = [...(issue.comments || [])].reverse().find((comment) => {
        const trimmed = comment.message?.trimStart() ?? '';
        return (
            trimmed.startsWith(ADDRESSED_MARKER) ||
            trimmed.startsWith(REOPENED_MARKER)
        );
    });
    const msg = lastDisputeOrReset?.message?.trimStart() ?? '';
    if (msg.startsWith(ADDRESSED_MARKER)) {
        const rest = msg.slice(ADDRESSED_MARKER.length).trim();
        const disputeMatch = /^(?:\[?DISPUTE\]?|Khiếu nại):?\s*(.*)$/i.exec(rest);
        if (disputeMatch) {
            return { isDisputed: true, comment: disputeMatch[1].trim() };
        }
    }
    return { isDisputed: false, comment: '' };
}

export function getIssueResolutionBasis(
    issue: Pick<Issue, 'resolved' | 'comments'>,
): IssueResolutionBasis | null {
    if (!issue.resolved) return null;
    const lastClosingOrReopen = [...(issue.comments || [])].reverse().find((comment) => {
        const trimmed = comment.message?.trimStart() ?? '';
        return (
            trimmed.startsWith('[RESOLVED]') ||
            trimmed.startsWith(PRELABEL_FP_MARKER) ||
            trimmed.startsWith(NOT_AN_ISSUE_MARKER) ||
            trimmed.startsWith(QC_FIXED_MARKER) ||
            trimmed.startsWith(REOPENED_MARKER)
        );
    });
    const msg = lastClosingOrReopen?.message?.trimStart() ?? '';
    if (!msg.startsWith('[RESOLVED]')) {
        return null;
    }
    const lower = msg.toLowerCase();
    if (lower.includes(CONSENSUS_BASIS_TAG.toLowerCase())) {
        return 'consensus';
    }
    if (lower.includes(CUSTOMER_BASIS_TAG.toLowerCase())) {
        return 'customer';
    }
    return null;
}

const THREAD_MARKER_LABELS: Array<[string, string]> = [
    ['[ADDRESSED]', 'Đã sửa'],
    ['[REOPENED]', 'Mở lại'],
    ['[UNCLEAR]', 'Chuyển cấp'],
    ['[NOT-AN-ISSUE]', 'Bác bỏ lỗi'],
    ['[QC-FIXED]', 'QC tự sửa'],
    ['[RESOLVED]', 'Chấp nhận'],
    ['[PRELABEL-FP]', 'Bác bỏ lỗi tiền nhãn'],
    ['[DISPUTE]', 'Khiếu nại'],
];
// Any remaining machine tag: [RULING:class=Vehicle], [BASIS:consensus], [PARAMS:..], [REF:..], [FRAMES:..]
const MACHINE_TAG_RE = /\[[A-Z][A-Z0-9_-]*(?::[^\]]*)?\]/g;

/**
 * Human-readable rendering of an issue-thread comment: lifecycle markers become plain labels
 * and storage tags are removed, so raw `[ADDRESSED]` / `[REOPENED]` / `[PARAMS:...]` never leak
 * into the UI.
 */
export function formatThreadComment(message: string | undefined | null): string {
    let rest = (message || '').trim();
    const labels: string[] = [];
    let matched = true;
    while (matched) {
        matched = false;
        for (const [marker, label] of THREAD_MARKER_LABELS) {
            if (rest.toUpperCase().startsWith(marker)) {
                if (!labels.includes(label)) labels.push(label);
                rest = rest.slice(marker.length).trimStart();
                matched = true;
            }
        }
    }
    const inlineDisputeMatch = /^(?:dispute|khiếu nại)\s*:\s*(.*)$/i.exec(rest);
    if (inlineDisputeMatch && labels.includes('Đã sửa')) {
        if (!labels.includes('Khiếu nại')) labels.push('Khiếu nại');
        rest = inlineDisputeMatch[1];
    }
    // A dispute is posted as `[ADDRESSED] dispute: ...`; show it as a dispute, not as a fix.
    const shown = labels.includes('Khiếu nại') ? labels.filter((l) => l !== 'Đã sửa') : labels;
    const body = rest.replace(MACHINE_TAG_RE, ' ').replace(/\s{2,}/g, ' ').replace(/^[\s:—-]+/, '').trim();
    if (!shown.length) return body;
    return body ? `${shown.join(' · ')}: ${body}` : shown.join(' · ');
}
