// Copyright (C) CVAT.ai Corporation
//
// SPDX-License-Identifier: MIT

import React, {
    useCallback, useEffect, useMemo, useRef, useState,
} from 'react';
import { useDispatch, useSelector } from 'react-redux';
import dayjs from 'dayjs';
import relativeTime from 'dayjs/plugin/relativeTime';
import { FilterOutlined, WarningOutlined } from '@ant-design/icons';
import Button from 'antd/lib/button';
import Drawer from 'antd/lib/drawer';
import Input from 'antd/lib/input';
import Modal from 'antd/lib/modal';
import Select from 'antd/lib/select';
import Text from 'antd/lib/typography/Text';
import message from 'antd/lib/message';
import CVATTooltip from 'components/common/cvat-tooltip';

import { shallowEqual } from 'utils/redux';
import {
    activateObject,
    changeFrameAsync,
    changeWorkspace,
    collapseAppearance,
    collapseSidebar,
    fetchAnnotationsAsync,
    highlightConflict,
    resetCanvas,
    saveAnnotationsAsync,
} from 'actions/annotation-actions';
import { reviewActions } from 'actions/review-actions';
import { ActiveControl, CombinedState, Workspace } from 'reducers';
import { Canvas3d } from 'cvat-canvas3d-wrapper';
import {
    ConflictSeverity,
    DimensionType,
    Issue,
    ObjectState,
    ObjectType,
    QualityConflict,
    ShapeType,
    getCore,
} from 'cvat-core-wrapper';

import {
    adjudicateIssueRulingAsync,
    clearJobIssuesQCAsync,
    commentIssueQCAsync,
    create3DIssueAsync,
    deleteIssueQCAsync,
    editIssueQCAsync,
    executeCustomJobToolAsync,
    markIssueAddressedAsync,
    markIssueQcFixedAsync,
    markIssueUnclearAsync,
    markNotAnIssueAsync,
    rejectIssueFixAsync,
    reopenIssueQCAsync,
    resolveIssueConsensusAsync,
    resolveIssueQCAsync,
    runAutoDetect3DDefectsAsync,
    runPreQcIngestAsync,
    SET_REVIEW_ISSUES,
    transitionJobStageQCAsync,
} from './review-qc-actions';
import {
    filter3DFrameIssues,
    getIssueShapeServerID,
    getIssueTrackServerID,
} from './utils/issue-track';
import { inferPipelineStepFromJobStage } from './utils/defect-menu';
import {
    canQcActAtStep,
    clearIssueTaxonomyCache,
    computeRoundCuboidTarget,
    DEFAULT_ANNOTATOR_CUBOID_RATE,
    DEFAULT_DEPT_HEAD_CUBOID_RATE,
    derivePipelineStepPermissions,
    deriveRoleCapabilities,
    fetchIssueTaxonomy,
    fetchJobDefectThresholds,
    fetchJobRoster,
    fetchQcSamplingStatus,
    getIssueCategoryInfo,
    invalidateIssueTaxonomyCache,
    isEscalationIssue,
    isIssueAdjudicatedRuling,
    IssueCategoryType,
    IssueTaxonomy,
    JobRosterData,
    normalizeL2QcRoundRates,
    normalizeQcJobSampleRate,
    normalizeQcRoundPolicy,
    normalizeQcRoundRates,
    normalizeStageCuboidRate,
    parseIssueComment,
    QcRoundPolicy,
    QcSamplingStatus,
    resolveServerDefectCode,
    saveJobDefectThresholds,
    saveJobRoster,
} from './utils/issue-taxonomy';
import { logQcAuditEvent } from './utils/qc-audit-logger';
import {
    CuboidSampleTarget,
    focusSampleCuboidOnCanvas,
    postCuboidInspection,
    resolveActivatedCuboidRef,
} from './utils/qc-cuboid-inspector';
import {
    getIssueDisputeInfo,
    getIssueStatus,
    IssueStatus,
} from './utils/issue-resolution';
import { citePrecedentOnIssue } from './utils/precedents-client';
import { CustomToolConfig, CustomToolRunResult } from './utils/qc-integrations';
import { dispatchSelectSidebarTab } from './utils/plugin-di';
import { useCanvas3dBridge } from './canvas3d-bridge-di';
import { setIssueGhostContext } from './issue-markers-3d';
import QcOutcomesModal from './qc-outcomes-modal';
import QcRosterModal, { RosterDraft } from './qc-roster-modal';
import QcDismissedFpDrawer from './qc-dismissed-fp-drawer';
import { QcAutomationPanel } from './qc-integrations-modal';
import QcRoleHeader from './sidebar/qc-role-header';
import AnnotatorReworkPanel from './sidebar/annotator-rework-panel';
import QcReviewerPanel from './sidebar/qc-reviewer-panel';
import QcIssueCard, { PriorReworkDiff } from './sidebar/qc-issue-card';
import QcRulingModal, { QcRulingSubmitPayload } from './sidebar/qc-ruling-modal';
import QcThresholdsModal from './sidebar/qc-thresholds-modal';
import QcCreateDefectModal, {
    CreateDefectModalMode,
    CreateDefectSubmitPayload,
    deriveFlagTriggerState,
    FlagTriggerState,
    FlagTriggerStateInput,
} from './sidebar/qc-create-defect-modal';
import {
    Active3DQcJobContext,
    computeAnnotatorActionableCounts,
    computeReviewerQuickCounts,
    computeSamplingDerivedMetrics,
    derivePrimaryMenuTransitionLabel,
    describeIssueScope,
    findIssueCuboidState,
    getPipelineLabel,
    isInAdjudicationQueue,
    ReviewerQuickFilter,
    toPosition16,
} from './sidebar/qc-types';
import {
    computeJobDefectProgress,
    computePriorReworkDiff,
    filterAndSortQcIssues,
    getCategoryFilterOptions,
    groupQcIssuesByTrack,
    PosesByStage,
    PriorPoseMap,
    QcIssueSortBy,
    QcTrackGroup,
    resolveIssuePriorReworkDiff,
    sanitizePrecedentRow,
    shouldShowGhostBox,
    TaskPrecedentRow,
} from './utils/sidebar-helpers';

export {
    computeJobDefectProgress,
    computePriorReworkDiff,
    deriveFlagTriggerState,
    filterAndSortQcIssues,
    getCategoryFilterOptions,
    groupQcIssuesByTrack,
    resolveIssuePriorReworkDiff,
    sanitizePrecedentRow,
    shouldShowGhostBox,
};
export type {
    FlagTriggerState,
    FlagTriggerStateInput,
    PosesByStage,
    PriorPoseMap,
    QcIssueSortBy,
    QcTrackGroup,
    TaskPrecedentRow,
};

dayjs.extend(relativeTime);

const REWORK_DWELL_MS = 600;
const CUBOID_FOCUS_DWELL_MS = 350;

interface IssuesListQCProps {
    UpstreamIssuesList: () => JSX.Element;
}

interface RulingModalTarget {
    issueId: number;
    issueTitle: string;
    currentLabelName?: string;
    hasBoundCuboid: boolean;
}

function IssuesList3DComponent(): JSX.Element {
    const dispatch = useDispatch();
    const {
        frame,
        frameConflicts,
        showGroundTruth,
        issues,
        conflicts,
        issuesHidden,
        issuesResolvedHidden,
        highlightedConflict,
        workspace,
        ready,
        activeControl,
        canvasInstance,
        states,
        activatedStateID,
        fetchingIssueId,
        jobID,
        jobInstance,
        authUserId,
        sidebarCollapsed,
        appearanceCollapsed,
    } = useSelector((state: CombinedState) => ({
        frame: state.annotation.player.frame.number,
        frameConflicts: state.review.frameConflicts,
        showGroundTruth: state.settings.shapes.showGroundTruth,
        issues: state.review.issues,
        conflicts: state.review.conflicts,
        issuesHidden: state.review.issuesHidden,
        issuesResolvedHidden: state.review.issuesResolvedHidden,
        highlightedConflict: state.annotation.annotations.highlightedConflict,
        workspace: state.annotation.workspace,
        ready: state.annotation.canvas.ready,
        activeControl: state.annotation.canvas.activeControl,
        canvasInstance: state.annotation.canvas.instance,
        states: state.annotation.annotations.states,
        activatedStateID: state.annotation.annotations.activatedStateID,
        fetchingIssueId: state.review.fetching.issueId,
        jobID: state.annotation.job.instance?.id as number | undefined,
        jobInstance: state.annotation.job.instance,
        authUserId: (state.auth?.user?.id as number | undefined) ?? null,
        sidebarCollapsed: state.annotation.sidebarCollapsed,
        appearanceCollapsed: state.annotation.appearanceCollapsed,
    }), shallowEqual);

    const canvasBridge = useCanvas3dBridge(canvasInstance instanceof Canvas3d ? canvasInstance : null);

    useEffect(() => {
        if (!appearanceCollapsed) {
            dispatch(collapseAppearance());
        }
    }, []);

    const [taxonomyLoaded, setTaxonomyLoaded] = useState<boolean>(false);
    const [taxonomy, setTaxonomy] = useState<IssueTaxonomy | null>(null);
    const [rosterData, setRosterData] = useState<JobRosterData | null>(null);
    const [rosterModalOpen, setRosterModalOpen] = useState<boolean>(false);
    const [rosterDraft, setRosterDraft] = useState<RosterDraft>({});
    const [rosterSaving, setRosterSaving] = useState<boolean>(false);
    const [outcomesModalOpen, setOutcomesModalOpen] = useState<boolean>(false);
    const [automationDrawerOpen, setAutomationDrawerOpen] = useState<boolean>(false);
    const [rulingModalTarget, setRulingModalTarget] = useState<RulingModalTarget | null>(null);
    const [submittingRuling, setSubmittingRuling] = useState<boolean>(false);
    const [rejectionModalOpen, setRejectionModalOpen] = useState<boolean>(false);
    const [rejectionAction, setRejectionAction] = useState<'reject' | 'return_to_annotator'>('reject');
    const [rejectionReason, setRejectionReason] = useState<string>('');
    const [viewMode, setViewMode] = useState<'frame' | 'all'>('all');
    const [categoryFilter, setCategoryFilter] = useState<'all' | IssueCategoryType>('all');
    const [quickFilter, setQuickFilter] = useState<ReviewerQuickFilter>('all');
    const [selectedIssueId, setSelectedIssueId] = useState<number | null>(null);
    const [expandedIds, setExpandedIds] = useState<Record<number, boolean>>({});
    const [replyDrafts, setReplyDrafts] = useState<Record<number, string>>({});
    const [disputeOpenId, setDisputeOpenId] = useState<number | null>(null);
    const [disputeDrafts, setDisputeDrafts] = useState<Record<number, string>>({});
    const [submittingDisputeId, setSubmittingDisputeId] = useState<number | null>(null);
    const [auditFpExpanded, setAuditFpExpanded] = useState<boolean>(false);
    const [viewedReworkedIds, setViewedReworkedIds] = useState<Set<number>>(() => new Set());
    const [pendingFocus, setPendingFocus] = useState<{ issue: Issue; targetFrame: number } | null>(null);
    const [bulkBusy, setBulkBusy] = useState<boolean>(false);
    const [workflowBusy, setWorkflowBusy] = useState<boolean>(false);
    const [samplingStatus, setSamplingStatus] = useState<QcSamplingStatus | null>(null);
    const [l1Configurable, setL1Configurable] = useState<boolean>(false);
    const [localInspectedFrames, setLocalInspectedFrames] = useState<Set<number>>(() => new Set());
    const [localInspectedCuboidKeys, setLocalInspectedCuboidKeys] = useState<Set<string>>(() => new Set());
    const [thresholdsModalOpen, setThresholdsModalOpen] = useState<boolean>(false);
    const [thresholdsLoading, setThresholdsLoading] = useState<boolean>(false);
    const [thresholdsSaving, setThresholdsSaving] = useState<boolean>(false);
    const [annotatorRatePct, setAnnotatorRatePct] = useState<number>(100);
    const [thresholdScheduleInput, setThresholdScheduleInput] = useState<string>('100, 100, 100');
    const [l2ThresholdScheduleInput, setL2ThresholdScheduleInput] = useState<string>('100, 100');
    const [l2JobSamplePct, setL2JobSamplePct] = useState<number>(50);
    const [deptHeadRatePct, setDeptHeadRatePct] = useState<number>(100);
    const [thresholdPolicyDraft, setThresholdPolicyDraft] = useState<QcRoundPolicy>('warn');
    const [applyThresholdsToTask, setApplyThresholdsToTask] = useState<boolean>(false);
    const [cuboidEscalateMode, setCuboidEscalateMode] = useState<'unclear' | 'unknown' | null>(null);
    const [cuboidUnclearClass, setCuboidUnclearClass] = useState<boolean>(true);
    const [cuboidUnclearAttr, setCuboidUnclearAttr] = useState<boolean>(false);
    const [cuboidEscalateNote, setCuboidEscalateNote] = useState<string>('');
    const [cuboidEscalating, setCuboidEscalating] = useState<boolean>(false);
    const [searchQuery, setSearchQuery] = useState<string>('');
    const [defectCategoryFilter, setDefectCategoryFilter] = useState<string>('all');
    const [sortBy, setSortBy] = useState<QcIssueSortBy>('priority');
    const [groupByTrack, setGroupByTrack] = useState<boolean>(false);
    const [filtersExpanded, setFiltersExpanded] = useState<boolean>(false);
    const [collapsedTrackGroups, setCollapsedTrackGroups] = useState<Record<string, boolean>>({});
    const [posesByStage, setPosesByStage] = useState<PosesByStage | null>(null);
    const [createDefectModalOpen, setCreateDefectModalOpen] = useState<boolean>(false);
    const [createDefectModalMode, setCreateDefectModalMode] = useState<CreateDefectModalMode>('qc_defect');
    const [editingIssue, setEditingIssue] = useState<Issue | null>(null);
    const [creatingDefect, setCreatingDefect] = useState<boolean>(false);

    const deepLinkedRef = useRef<string | null>(null);
    const activeJobIdRef = useRef<number | undefined>(jobID);
    activeJobIdRef.current = jobID;
    const statesRef = useRef<ObjectState[]>(states);
    statesRef.current = states;
    const dwelledFrameRoundRef = useRef<Set<string>>(new Set());
    const focusedCuboidRoundRef = useRef<Set<string>>(new Set());
    const dwellRefreshTimerRef = useRef<number | null>(null);
    const reviewerDefaultWsKeyRef = useRef<string | null>(null);
    const autoFocusedTabKeyRef = useRef<string | null>(null);
    const autoOpenedSidebarJobRef = useRef<number | undefined | null>(null);
    const prevIssueCountForTabRef = useRef<{ jobId: number | undefined; count: number }>({
        jobId: undefined,
        count: 0,
    });

    useEffect(() => {
        setCuboidEscalateMode(null);
        setCuboidEscalateNote('');
    }, [activatedStateID]);

    const refreshSamplingStatus = useCallback(async (): Promise<QcSamplingStatus | null> => {
        const reqJobId = jobID;
        if (reqJobId === undefined) return null;
        const status = await fetchQcSamplingStatus(reqJobId);
        if (activeJobIdRef.current !== reqJobId) return null;
        if (status) {
            setSamplingStatus(status);
            if (typeof status.l1_configurable === 'boolean') {
                setL1Configurable(status.l1_configurable);
            }
        }
        return status;
    }, [jobID]);

    const scheduleSamplingRefresh = useCallback((delayMs = 350): void => {
        if (dwellRefreshTimerRef.current !== null) {
            window.clearTimeout(dwellRefreshTimerRef.current);
        }
        dwellRefreshTimerRef.current = window.setTimeout(() => {
            dwellRefreshTimerRef.current = null;
            void refreshSamplingStatus();
        }, delayMs);
    }, [refreshSamplingStatus]);

    const loadRoster = useCallback(async (): Promise<void> => {
        const reqJobId = jobID;
        if (reqJobId === undefined) return;
        const data = await fetchJobRoster(reqJobId);
        if (activeJobIdRef.current !== reqJobId) return;
        if (data) {
            setRosterData(data);
            setRosterDraft(data.roster || {});
            if (data.qc_round_status) {
                setSamplingStatus(data.qc_round_status);
                if (typeof data.qc_round_status.l1_configurable === 'boolean') {
                    setL1Configurable(data.qc_round_status.l1_configurable);
                }
            } else if (data.user_role) {
                void refreshSamplingStatus();
            }
        }
    }, [jobID, refreshSamplingStatus]);

    useEffect(() => {
        setRosterData(null);
        setRosterDraft({});
        setTaxonomy(null);
        setTaxonomyLoaded(false);
        setSelectedIssueId(null);
        setExpandedIds({});
        setDisputeOpenId(null);
        setRulingModalTarget(null);
        setRejectionModalOpen(false);
        setRosterModalOpen(false);
        setThresholdsModalOpen(false);
        setL1Configurable(false);
        setSamplingStatus(null);
        setLocalInspectedFrames(new Set());
        setLocalInspectedCuboidKeys(new Set());
        setQuickFilter('all');
        setCategoryFilter('all');
        setDefectCategoryFilter('all');
        setSearchQuery('');
        setFiltersExpanded(false);
        setCollapsedTrackGroups({});
        setPosesByStage(null);
        setCreateDefectModalOpen(false);
        setEditingIssue(null);
        setAutomationDrawerOpen(false);
        deepLinkedRef.current = null;
        reviewerDefaultWsKeyRef.current = null;
        autoFocusedTabKeyRef.current = null;
        autoOpenedSidebarJobRef.current = null;
        prevIssueCountForTabRef.current = { jobId: jobID, count: issues.length };
        dwelledFrameRoundRef.current.clear();
        focusedCuboidRoundRef.current.clear();
    }, [jobID]);

    useEffect(() => {
        void loadRoster();
    }, [loadRoster]);

    useEffect(() => {
        const reqJobId = jobID;
        if (reqJobId === undefined) return undefined;
        let cancelled = false;
        setTaxonomyLoaded(false);
        fetchIssueTaxonomy(reqJobId, authUserId).then((loaded) => {
            if (cancelled || activeJobIdRef.current !== reqJobId) return;
            setTaxonomy(loaded);
            setTaxonomyLoaded(true);
        });
        return () => {
            cancelled = true;
        };
    }, [jobID, authUserId]);

    useEffect(() => {
        if (jobID === undefined) return undefined;
        const onTaxonomyUpdated = (event: Event): void => {
            const detail = (event as CustomEvent)?.detail;
            const eventJobId = detail?.jobId;
            const eventTaskId = detail?.taskId;
            const currentTaskId = (jobInstance as any)?.taskId;
            if (
                eventJobId !== undefined &&
                eventJobId !== null &&
                eventJobId !== jobID &&
                !(eventTaskId && currentTaskId && eventTaskId === currentTaskId)
            ) {
                return;
            }
            const reqJobId = jobID;
            invalidateIssueTaxonomyCache(reqJobId);
            fetchIssueTaxonomy(reqJobId, authUserId).then((loaded) => {
                if (activeJobIdRef.current !== reqJobId) return;
                setTaxonomy(loaded);
                setTaxonomyLoaded(true);
            });
        };
        window.addEventListener('cvat-ext:taxonomy-updated', onTaxonomyUpdated);
        return () => window.removeEventListener('cvat-ext:taxonomy-updated', onTaxonomyUpdated);
    }, [jobID, authUserId, jobInstance]);

    const roleCapabilities = useMemo(
        () => deriveRoleCapabilities(rosterData?.user_role || taxonomy?.userRole, taxonomy),
        [rosterData?.user_role, taxonomy],
    );
    const {
        userRole,
        isAnnotator,
        canFlagDefects,
        canResolve,
        canAdjudicateEscalation,
        canReviewWorkspace,
    } = roleCapabilities;
    const roleResolved = taxonomyLoaded || Boolean(rosterData?.user_role);

    useEffect(() => {
        if (jobID !== undefined && roleResolved && userRole) {
            void refreshSamplingStatus();
        }
    }, [jobID, roleResolved, userRole, issues.length, refreshSamplingStatus]);

    const activeReviewRound = samplingStatus?.review_round ?? (rosterData as any)?.review_round ?? 1;
    useEffect(() => {
        setLocalInspectedFrames(new Set());
        setLocalInspectedCuboidKeys(new Set());
        dwelledFrameRoundRef.current.clear();
        focusedCuboidRoundRef.current.clear();
    }, [activeReviewRound]);

    const unresolvedCount = useMemo(
        () => issues.filter((iss) => !iss.resolved).length,
        [issues],
    );

    const rawPipelineStep = rosterData?.pipeline_step ||
        inferPipelineStepFromJobStage(
            jobInstance?.stage as string | undefined,
            jobInstance?.state as string | undefined,
        ) ||
        (canReviewWorkspace ? 'l1_qc' : 'annotator');
    const pipelineStep = rawPipelineStep === ('team_lead' as string) ? 'l1_qc' : rawPipelineStep;
    const workState = rosterData?.work_state || (jobInstance?.state as string) || 'new';
    const issueCategoriesMap = rosterData?.issue_categories || null;
    const rejectionNote = rosterData?.rejection_note || null;
    const canManageRoster = Boolean(
        userRole && (rosterData?.can_manage_roster ?? (
            userRole === 'l1_qc' || userRole === 'l2_qc' || userRole === 'dept_head'
        )),
    );
    const canManageSeniorRoster = Boolean(
        userRole && (rosterData?.can_manage_senior_roster ?? (userRole === 'dept_head')),
    );
    const canReopenDismissedFp = Boolean(
        userRole && (rosterData?.can_reopen_dismissed_fp ?? (userRole === 'l1_qc')),
    );
    const canConfigureThresholds = Boolean(userRole === 'l2_qc' || userRole === 'dept_head');
    const canViewOutcomes = canReviewWorkspace;
    const stepPermissions = useMemo(
        () => derivePipelineStepPermissions(userRole, pipelineStep, taxonomy),
        [userRole, pipelineStep, taxonomy],
    );
    const { isStepActor } = stepPermissions;
    const canEditAnnotations = Boolean(roleResolved && stepPermissions.canEditAnnotations);
    const canExecuteTools = Boolean(
        userRole && (rosterData?.can_execute_tools ?? stepPermissions.canExecuteTools),
    );
    const canManageIntegrations = Boolean(
        userRole && (rosterData?.can_manage_integrations ?? stepPermissions.canManageIntegrations),
    );
    const canStartWork = isStepActor && (workState === 'new' || workState === 'rejected');
    const canExportDataset = Boolean(
        (userRole === 'l2_qc' || userRole === 'dept_head') && pipelineStep === 'completed',
    );
    const primaryTransitionLabel = useMemo(
        () => derivePrimaryMenuTransitionLabel(userRole, pipelineStep),
        [userRole, pipelineStep],
    );

    const activateIssuesSidebarTab = useCallback((): void => {
        dispatchSelectSidebarTab('issues', true);
        if (typeof document === 'undefined') return;
        const clickTab = (): void => {
            const byKey = document.querySelector<HTMLElement>(
                '.cvat-objects-sidebar-tabs [data-node-key="issues"]',
            );
            if (byKey) {
                if (!byKey.classList.contains('ant-tabs-tab-active')) {
                    byKey.click();
                }
                return;
            }
            const tabs = document.querySelectorAll<HTMLElement>('.cvat-objects-sidebar-tabs .ant-tabs-tab');
            for (const tab of Array.from(tabs)) {
                const txt = (tab.textContent || '').trim();
                if (txt.startsWith('Issues') || txt.startsWith('Lỗi')) {
                    if (!tab.classList.contains('ant-tabs-tab-active')) {
                        tab.click();
                    }
                    break;
                }
            }
        };
        clickTab();
        window.requestAnimationFrame(clickTab);
    }, []);

    useEffect(() => {
        if (!roleResolved) return;
        if (!canEditAnnotations && workspace === Workspace.STANDARD3D) {
            if (activeControl !== ActiveControl.CURSOR) {
                dispatch(resetCanvas());
            }
            dispatch(changeWorkspace(Workspace.REVIEW));
            return;
        }
        if (canEditAnnotations && canReviewWorkspace) {
            const wsKey = `${jobID ?? 'x'}:${pipelineStep}`;
            if (reviewerDefaultWsKeyRef.current !== wsKey) {
                reviewerDefaultWsKeyRef.current = wsKey;
                if (workspace !== Workspace.STANDARD3D) {
                    if (activeControl !== ActiveControl.CURSOR && workspace !== Workspace.SINGLE_SHAPE) {
                        dispatch(resetCanvas());
                    }
                    dispatch(changeWorkspace(Workspace.STANDARD3D));
                }
            }
        }
    }, [roleResolved, canEditAnnotations, canReviewWorkspace, jobID, pipelineStep, workspace, activeControl, dispatch]);

    useEffect(() => {
        if (jobID === undefined || !roleResolved) return;
        const isReviewerOrReadonly = canReviewWorkspace || !canEditAnnotations;
        if (isReviewerOrReadonly && sidebarCollapsed && autoOpenedSidebarJobRef.current !== jobID) {
            autoOpenedSidebarJobRef.current = jobID;
            dispatch(collapseSidebar());
        }
        if (!canEditAnnotations && workspace !== Workspace.REVIEW) return;
        if (canEditAnnotations && !canReviewWorkspace && workspace !== Workspace.STANDARD3D) return;
        const shouldAutoFocus = isReviewerOrReadonly || workState === 'rejected' || unresolvedCount > 0;
        if (!shouldAutoFocus) return;
        const focusKey = `${jobID}:${workspace}`;
        if (autoFocusedTabKeyRef.current === focusKey) return;
        autoFocusedTabKeyRef.current = focusKey;
        activateIssuesSidebarTab();
    }, [
        jobID, roleResolved, canEditAnnotations, canReviewWorkspace, workState,
        unresolvedCount, workspace, sidebarCollapsed, dispatch, activateIssuesSidebarTab,
    ]);

    useEffect(() => {
        const onOptimistic = (): void => activateIssuesSidebarTab();
        window.addEventListener('cvat-ext:optimistic-3d-issue', onOptimistic);
        return () => window.removeEventListener('cvat-ext:optimistic-3d-issue', onOptimistic);
    }, [activateIssuesSidebarTab]);

    useEffect(() => {
        const prev = prevIssueCountForTabRef.current;
        if (prev.jobId === jobID && issues.length > prev.count && prev.count > 0) {
            activateIssuesSidebarTab();
        }
        prevIssueCountForTabRef.current = { jobId: jobID, count: issues.length };
    }, [jobID, issues.length, activateIssuesSidebarTab]);

    useEffect(() => {
        if (jobID === undefined) return;
        const readonlyAnnotations = !roleResolved || !canEditAnnotations;
        if (typeof document !== 'undefined' && document.body?.dataset) {
            document.body.dataset.qcReadonlyAnnotations = readonlyAnnotations ? 'true' : 'false';
        }
    }, [jobID, roleResolved, canEditAnnotations]);

    const availableLabels = useMemo<string[]>(() => {
        const rawLabels = Array.isArray(jobInstance?.labels) ? jobInstance.labels : [];
        const names: string[] = [];
        for (const lbl of rawLabels) {
            const name = typeof lbl?.name === 'string' ? lbl.name.trim() : '';
            if (name && !names.includes(name)) names.push(name);
        }
        return names;
    }, [jobInstance]);

    useEffect(() => {
        const currentReworked = new Set<number>();
        for (const iss of issues) {
            if (typeof iss.id === 'number' && getIssueStatus(iss) === IssueStatus.ADDRESSED) {
                currentReworked.add(iss.id);
            }
        }
        setViewedReworkedIds((prev) => {
            let changed = false;
            const next = new Set<number>();
            prev.forEach((id) => {
                if (currentReworked.has(id)) next.add(id);
                else changed = true;
            });
            return changed ? next : prev;
        });
    }, [issues]);

    useEffect(() => {
        if (!canResolve || issuesHidden || !ready) return undefined;
        const reworkedOnFrame = filter3DFrameIssues(issues, frame, states)
            .filter((iss) => typeof iss.id === 'number' && getIssueStatus(iss) === IssueStatus.ADDRESSED);
        if (!reworkedOnFrame.length) return undefined;

        const timer = window.setTimeout(() => {
            setViewedReworkedIds((prev) => {
                let added = false;
                const next = new Set(prev);
                for (const iss of reworkedOnFrame) {
                    const id = iss.id as number;
                    if (!next.has(id)) {
                        next.add(id);
                        added = true;
                    }
                }
                return added ? next : prev;
            });
        }, REWORK_DWELL_MS);
        return () => window.clearTimeout(timer);
    }, [canResolve, issuesHidden, ready, frame, issues, states]);

    useEffect(() => {
        if (!userRole || !ready || jobID === undefined || activatedStateID === null) return undefined;
        const timer = window.setTimeout(() => {
            const ref = resolveActivatedCuboidRef(statesRef.current, activatedStateID);
            if (!ref) return;
            const focusKey = `${jobID}:r${activeReviewRound}:${userRole}:${ref.key}:f${frame}`;
            setLocalInspectedCuboidKeys((prev) => {
                if (prev.has(ref.key)) return prev;
                const next = new Set(prev);
                next.add(ref.key);
                return next;
            });
            if (focusedCuboidRoundRef.current.has(focusKey)) return;
            focusedCuboidRoundRef.current.add(focusKey);
            void postCuboidInspection(jobID, {
                frame,
                focused_track_ids: ref.kind === 'track' ? [ref.objectId] : undefined,
                focused_shape_ids: ref.kind === 'shape' ? [ref.objectId] : undefined,
                inspection_mode: 'cuboid_focus',
                dwell_ms: CUBOID_FOCUS_DWELL_MS,
            }).then(() => scheduleSamplingRefresh(300)).catch(() => {});
        }, CUBOID_FOCUS_DWELL_MS);
        return () => window.clearTimeout(timer);
    }, [userRole, ready, jobID, frame, activatedStateID, activeReviewRound, scheduleSamplingRefresh]);

    const minDwellMs = Math.max(100, samplingStatus?.min_dwell_ms || REWORK_DWELL_MS);
    useEffect(() => {
        if (!userRole || !ready || jobID === undefined) return undefined;
        const timer = window.setTimeout(() => {
            setLocalInspectedFrames((prev) => {
                if (prev.has(frame)) return prev;
                const next = new Set(prev);
                next.add(frame);
                return next;
            });
            const dwellKey = `${jobID}:r${activeReviewRound}:${userRole}:f${frame}`;
            if (!dwelledFrameRoundRef.current.has(dwellKey)) {
                dwelledFrameRoundRef.current.add(dwellKey);
                const activeFrameTrackIds: number[] = [];
                const activeFrameShapeIds: number[] = [];
                for (const st of statesRef.current) {
                    if (!st || st.outside || st.shapeType !== ShapeType.CUBOID) continue;
                    if (typeof st.serverID !== 'number' || st.serverID <= 0) continue;
                    if (st.objectType === ObjectType.TRACK) activeFrameTrackIds.push(st.serverID);
                    else if (st.objectType === ObjectType.SHAPE) activeFrameShapeIds.push(st.serverID);
                }
                const totalVisible = activeFrameTrackIds.length + activeFrameShapeIds.length;
                if (canResolve) {
                    logQcAuditEvent({
                        job_id: jobID,
                        event_type: 'qc_frame_dwell',
                        frame,
                        params: {
                            dwell_ms: minDwellMs,
                            cuboid_count_on_frame: totalVisible,
                            ...(totalVisible <= 1 ? {
                                track_ids: activeFrameTrackIds,
                                shape_ids: activeFrameShapeIds,
                            } : {}),
                        },
                    });
                }
                if (totalVisible === 1) {
                    const singleKey = activeFrameTrackIds.length === 1 ?
                        `t:${activeFrameTrackIds[0]}` :
                        `s:${activeFrameShapeIds[0]}`;
                    setLocalInspectedCuboidKeys((prev) => {
                        if (prev.has(singleKey)) return prev;
                        const next = new Set(prev);
                        next.add(singleKey);
                        return next;
                    });
                    void postCuboidInspection(jobID, {
                        frame,
                        focused_track_ids: activeFrameTrackIds.length ? activeFrameTrackIds : undefined,
                        focused_shape_ids: activeFrameShapeIds.length ? activeFrameShapeIds : undefined,
                        inspection_mode: 'single_object_frame',
                        dwell_ms: minDwellMs,
                    }).catch(() => {});
                }
                scheduleSamplingRefresh(450);
            }
        }, minDwellMs);
        return () => window.clearTimeout(timer);
    }, [userRole, canResolve, ready, jobID, frame, activeReviewRound, minDwellMs, scheduleSamplingRefresh]);

    useEffect(() => () => {
        if (dwellRefreshTimerRef.current !== null) {
            window.clearTimeout(dwellRefreshTimerRef.current);
        }
    }, []);

    const focusCuboidOnCurrentFrame = useCallback((issue: Issue): void => {
        const bound = findIssueCuboidState(states, issue.position);
        const clientID = bound && typeof bound.clientID === 'number' ? bound.clientID : null;
        if (clientID !== null) {
            dispatch(activateObject(clientID, null, null));
            if (canvasInstance instanceof Canvas3d) {
                canvasInstance.activate(null);
                canvasInstance.activate(clientID);
                canvasInstance.focus(clientID);
            }
        } else {
            dispatch(activateObject(null, null, null));
            if (canvasInstance instanceof Canvas3d) {
                canvasInstance.activate(null);
                if (issue.position && issue.position.length >= 3) {
                    canvasBridge.focusPosition(issue.position[0], issue.position[1], issue.position[2]);
                }
            }
        }
    }, [states, canvasInstance, canvasBridge, dispatch]);

    useEffect(() => {
        if (!pendingFocus || !ready || frame !== pendingFocus.targetFrame) return;
        focusCuboidOnCurrentFrame(pendingFocus.issue);
        setPendingFocus(null);
    }, [frame, ready, states, pendingFocus, focusCuboidOnCurrentFrame]);

    const selectAndFocusIssue = useCallback((issue: Issue, markViewed = true): void => {
        const destFrame = issue.frame;
        if (roleResolved && canEditAnnotations && !canReviewWorkspace && workspace === Workspace.REVIEW) {
            dispatch(changeWorkspace(Workspace.STANDARD3D));
        }
        if (typeof issue.id === 'number') {
            setSelectedIssueId(issue.id);
            if (markViewed && canResolve && !issuesHidden && getIssueStatus(issue) === IssueStatus.ADDRESSED) {
                setViewedReworkedIds((prev) => {
                    if (prev.has(issue.id as number)) return prev;
                    const next = new Set(prev);
                    next.add(issue.id as number);
                    return next;
                });
            }
        }
        if (frame !== destFrame) {
            setPendingFocus({ issue, targetFrame: destFrame });
            dispatch(changeFrameAsync(destFrame) as any);
        } else if (ready) {
            focusCuboidOnCurrentFrame(issue);
        }
    }, [
        frame, ready, roleResolved, canEditAnnotations, canReviewWorkspace,
        canResolve, workspace, issuesHidden, dispatch, focusCuboidOnCurrentFrame,
    ]);

    useEffect(() => {
        const onGateFocus = (event: Event): void => {
            const issueId = (event as CustomEvent)?.detail?.issueId;
            if (typeof issueId !== 'number') return;
            const target = issues.find((iss) => iss.id === issueId);
            if (target) {
                if (issuesHidden) dispatch(reviewActions.switchIssuesHiddenFlag(false));
                if (target.resolved && issuesResolvedHidden) {
                    dispatch(reviewActions.switchIssuesHiddenResolvedFlag(false));
                }
                activateIssuesSidebarTab();
                selectAndFocusIssue(target);
            }
        };
        window.addEventListener('cvat-ext:focus-issue', onGateFocus);
        return () => window.removeEventListener('cvat-ext:focus-issue', onGateFocus);
    }, [issues, issuesHidden, issuesResolvedHidden, dispatch, activateIssuesSidebarTab, selectAndFocusIssue]);

    const dismissedPrelabelFpIssues = useMemo(
        () => issues
            .filter((iss: Issue) => iss.resolved && getIssueCategoryInfo(iss, issueCategoriesMap).is_dismissed_fp)
            .sort((a, b) => (a.frame !== b.frame ? a.frame - b.frame : (a.id ?? 0) - (b.id ?? 0))),
        [issues, issueCategoriesMap],
    );

    const visibleAllIssues = useMemo(
        () => issues.filter((iss: Issue) => {
            if (iss.resolved && getIssueCategoryInfo(iss, issueCategoriesMap).is_dismissed_fp) return false;
            return !issuesResolvedHidden || !iss.resolved;
        }),
        [issues, issuesResolvedHidden, issueCategoriesMap],
    );

    const visibleFrameIssues = useMemo(
        () => filter3DFrameIssues(issues, frame, states).filter((iss: Issue) => {
            if (iss.resolved && getIssueCategoryInfo(iss, issueCategoriesMap).is_dismissed_fp) return false;
            return !issuesResolvedHidden || !iss.resolved;
        }),
        [issues, frame, states, issuesResolvedHidden, issueCategoriesMap],
    );

    // Closed issues stay reachable for QC via the "Closed" quick filter regardless of the
    // "Hide Closed Issues" toggle, so reviewers can always open and reopen them.
    const closedScopedIssues = useMemo(
        () => (viewMode === 'frame' ? filter3DFrameIssues(issues, frame, states) : issues).filter(
            (iss: Issue) => iss.resolved && !getIssueCategoryInfo(iss, issueCategoriesMap).is_dismissed_fp,
        ),
        [viewMode, issues, frame, states, issueCategoriesMap],
    );
    const baseScopedIssues = !isAnnotator && quickFilter === 'closed' ?
        closedScopedIssues :
        (viewMode === 'frame' ? visibleFrameIssues : visibleAllIssues);
    const quickCounts = useMemo(() => ({
        ...computeReviewerQuickCounts(viewMode === 'frame' ? visibleFrameIssues : visibleAllIssues, taxonomy),
        closed: closedScopedIssues.length,
    }), [viewMode, visibleFrameIssues, visibleAllIssues, closedScopedIssues, taxonomy]);

    const displayedIssues = useMemo(
        () => filterAndSortQcIssues(baseScopedIssues, {
            categoryFilter,
            quickFilter,
            defectCategoryFilter,
            searchQuery,
            sortBy,
            isAnnotator,
            taxonomy,
            issueCategoriesMap,
        }),
        [
            baseScopedIssues, categoryFilter, quickFilter, defectCategoryFilter,
            searchQuery, sortBy, isAnnotator, taxonomy, issueCategoriesMap,
        ],
    );

    const groupedDisplayedIssues = useMemo(
        () => (groupByTrack ? groupQcIssuesByTrack(displayedIssues) : []),
        [groupByTrack, displayedIssues],
    );

    useEffect(() => {
        if (jobID === undefined || !roleResolved || !canReviewWorkspace || isAnnotator) {
            setPosesByStage(null);
            return undefined;
        }
        let cancelled = false;
        const core = getCore();
        core.server.request(`${core.config.backendAPI}/jobs/${jobID}/snapshots?include_boxes=1`, { method: 'GET' })
            .then((response: any) => {
                const data = response?.data ?? response;
                if (!cancelled && data?.poses_by_stage) {
                    setPosesByStage(data.poses_by_stage as PosesByStage);
                }
            })
            .catch(() => {
                if (!cancelled) setPosesByStage(null);
            });
        return () => { cancelled = true; };
    }, [jobID, roleResolved, canReviewWorkspace, isAnnotator, pipelineStep]);

    const reworkDiffByIssueId = useMemo(() => {
        const result: Record<number, PriorReworkDiff> = {};
        if (!canReviewWorkspace || isAnnotator || !posesByStage) return result;
        for (const iss of issues) {
            if (typeof iss.id !== 'number' || iss.frame !== frame) continue;
            const diff = resolveIssuePriorReworkDiff(
                iss, states, posesByStage, canReviewWorkspace, isAnnotator, userRole,
            );
            if (diff) result[iss.id] = diff;
        }
        return result;
    }, [issues, frame, states, posesByStage, canReviewWorkspace, isAnnotator, userRole]);

    useEffect(() => {
        if (!canReviewWorkspace || isAnnotator || jobID === undefined) {
            setIssueGhostContext(null);
            return;
        }
        const ghostPointsByIssueId: Record<number, number[]> = {};
        if (selectedIssueId !== null) {
            const diff = reworkDiffByIssueId[selectedIssueId];
            if (shouldShowGhostBox(diff, canReviewWorkspace, isAnnotator) && diff?.priorPoints) {
                ghostPointsByIssueId[selectedIssueId] = diff.priorPoints;
            }
        }
        setIssueGhostContext({
            jobId: jobID,
            canRenderGhost: true,
            selectedIssueId,
            ghostPointsByIssueId,
        });
    }, [jobID, canReviewWorkspace, isAnnotator, selectedIssueId, reworkDiffByIssueId]);

    useEffect(() => () => setIssueGhostContext(null), []);

    useEffect(() => {
        if (!ready || jobID === undefined || issues.length === 0 || typeof window === 'undefined') return;
        const rawIssueId = new URLSearchParams(window.location.search || '').get('issueId');
        const targetId = rawIssueId ? Number(rawIssueId) : NaN;
        if (!Number.isInteger(targetId) || targetId <= 0) return;
        const linkKey = `${jobID}:${targetId}`;
        if (deepLinkedRef.current === linkKey) return;
        const targetIssue = issues.find((iss) => iss.id === targetId);
        if (!targetIssue) return;
        deepLinkedRef.current = linkKey;
        if (issuesHidden) dispatch(reviewActions.switchIssuesHiddenFlag(false));
        if (targetIssue.resolved && issuesResolvedHidden) {
            dispatch(reviewActions.switchIssuesHiddenResolvedFlag(false));
        }
        setViewMode('all');
        setCategoryFilter('all');
        setQuickFilter('all');
        setDefectCategoryFilter('all');
        setSearchQuery('');
        setFiltersExpanded(false);
        setExpandedIds((prev) => ({ ...prev, [targetId]: true }));
        selectAndFocusIssue(targetIssue, false);
    }, [ready, jobID, issues, issuesHidden, issuesResolvedHidden, dispatch, selectAndFocusIssue]);

    const flagTrigger = useMemo(
        () => deriveFlagTriggerState({ userRole, pipelineStep, canEditAnnotations, canFlagDefects }),
        [userRole, pipelineStep, canEditAnnotations, canFlagDefects],
    );

    const handleOpenEditDefectModal = useCallback((issue: Issue): void => {
        if (!canQcActAtStep(userRole, pipelineStep) || flagTrigger.kind !== 'qc_defect') return;
        if (typeof issue.frame === 'number' && issue.frame !== frame) {
            dispatch(changeFrameAsync(issue.frame));
        }
        setEditingIssue(issue);
        setCreateDefectModalMode('qc_defect');
        setCreateDefectModalOpen(true);
    }, [userRole, pipelineStep, flagTrigger.kind, frame, dispatch]);

    useEffect(() => {
        const onOpenEditModal = (event: Event): void => {
            const detail = (event as CustomEvent)?.detail;
            const targetId = detail?.issueId;
            if (typeof targetId !== 'number') return;
            const found = issues.find((iss) => iss.id === targetId);
            if (found) handleOpenEditDefectModal(found);
        };
        window.addEventListener('cvat-ext:open-edit-defect-modal', onOpenEditModal);
        return () => window.removeEventListener('cvat-ext:open-edit-defect-modal', onOpenEditModal);
    }, [issues, handleOpenEditDefectModal]);

    const onSubmitCreateDefect = useCallback(async (payload: CreateDefectSubmitPayload): Promise<void> => {
        if (creatingDefect) return;
        setCreatingDefect(true);
        try {
            if (payload.mode === 'qc_defect' && !canEditAnnotations && workspace !== Workspace.REVIEW) {
                dispatch(changeWorkspace(Workspace.REVIEW));
            }
            if (issuesHidden) dispatch(reviewActions.switchIssuesHiddenFlag(false));

            if (typeof payload.editingIssueId === 'number' && payload.editingIssueId > 0) {
                await (dispatch(
                    editIssueQCAsync(payload.editingIssueId, {
                        code: payload.code,
                        severity: payload.severity,
                        message: payload.message,
                        params: payload.params,
                        frames: payload.frames ?? [],
                        position: payload.position16,
                        frame: payload.frameOverride ?? frame,
                    }) as any,
                ) as Promise<any>);
                setCreateDefectModalOpen(false);
                setEditingIssue(null);
                await loadRoster();
                void refreshSamplingStatus();
                message.success(`Đã cập nhật lỗi #${payload.editingIssueId}`, 1.5);
                return;
            }

            window.dispatchEvent(new CustomEvent('cvat-ext:optimistic-3d-issue'));
            const saved = await (dispatch(
                create3DIssueAsync(
                    payload.position16,
                    payload.code,
                    payload.message,
                    payload.trackServerID,
                    payload.shapeServerID,
                    payload.severity,
                    payload.params,
                    payload.frames,
                    payload.frameOverride ?? null,
                ) as any,
            ) as Promise<any>);

            if (typeof saved?.id === 'number' && (payload.precedentId || payload.precedentCode || payload.escalateUnmatchedPrecedent)) {
                try {
                    await citePrecedentOnIssue(saved.id, {
                        precedent_id: payload.precedentId ?? undefined,
                        precedent_code: payload.precedentCode,
                        unmatched_escalated: Boolean(payload.escalateUnmatchedPrecedent),
                    });
                } catch {
                    // Best-effort citation
                }
            }
            if (jobInstance && typeof jobInstance.issues === 'function') {
                try {
                    const refreshed = await jobInstance.issues();
                    if (Array.isArray(refreshed)) {
                        dispatch({ type: SET_REVIEW_ISSUES, payload: { issues: refreshed, frame } });
                    }
                } catch {
                    // Already applied
                }
            }
            if (jobID !== undefined) {
                logQcAuditEvent({
                    job_id: jobID,
                    event_type: 'issue_created',
                    issue_id: typeof saved?.id === 'number' ? saved.id : null,
                    track_id: payload.trackServerID,
                    frame: payload.frameOverride ?? frame,
                    code: payload.code,
                    severity: payload.severity,
                    status: 'open',
                }, { sendToServer: false });
            }
            setCreateDefectModalOpen(false);
            setEditingIssue(null);
            await loadRoster();
            void refreshSamplingStatus();
            message.success(payload.toastMessage, 1.5);
        } catch (err: any) {
            message.error(`Không thể gửi báo lỗi: ${err?.message ?? err}`);
        } finally {
            setCreatingDefect(false);
        }
    }, [
        creatingDefect, canEditAnnotations, workspace, issuesHidden, dispatch, frame,
        loadRoster, refreshSamplingStatus, jobInstance, jobID,
    ]);

    const reworkedIssues = useMemo(
        () => issues
            .filter((iss) => !iss.resolved && getIssueStatus(iss) === IssueStatus.ADDRESSED)
            .sort((a, b) => (a.frame !== b.frame ? a.frame - b.frame : (a.id ?? 0) - (b.id ?? 0))),
        [issues],
    );
    const unviewedReworked = useMemo(
        () => reworkedIssues.filter((iss) => typeof iss.id === 'number' && !viewedReworkedIds.has(iss.id)),
        [reworkedIssues, viewedReworkedIds],
    );
    const unfixedIssues = useMemo(
        () => issues
            .filter((iss) => !iss.resolved && getIssueStatus(iss) !== IssueStatus.ADDRESSED)
            .sort((a, b) => (a.frame !== b.frame ? a.frame - b.frame : (a.id ?? 0) - (b.id ?? 0))),
        [issues],
    );
    const fixableUnfixedIssues = useMemo(
        () => unfixedIssues.filter(
            (iss) => isIssueAdjudicatedRuling(iss) || (
                !isEscalationIssue(parseIssueComment(iss.comments?.[0]?.message || ''), taxonomy) &&
                getIssueStatus(iss) !== IssueStatus.UNCLEAR
            ),
        ),
        [unfixedIssues, taxonomy],
    );
    const unresolvedIssues = useMemo(() => issues.filter((iss) => !iss.resolved), [issues]);
    const annotatorCounts = useMemo(() => computeAnnotatorActionableCounts(issues, taxonomy), [issues, taxonomy]);
    const adjudicationIssues = useMemo(
        () => issues.filter((iss) => isInAdjudicationQueue(iss, taxonomy)),
        [issues, taxonomy],
    );
    const liveCuboidsOnFrameCount = useMemo(
        () => states.filter((st) => st && !st.outside && st.shapeType === ShapeType.CUBOID).length,
        [states],
    );
    const samplingMetrics = useMemo(
        () => computeSamplingDerivedMetrics(
            samplingStatus, localInspectedCuboidKeys, localInspectedFrames, userRole, liveCuboidsOnFrameCount,
        ),
        [samplingStatus, localInspectedCuboidKeys, localInspectedFrames, userRole, liveCuboidsOnFrameCount],
    );

    const stepNextReworked = useCallback((): void => {
        if (issuesHidden) dispatch(reviewActions.switchIssuesHiddenFlag(false));
        const target = unviewedReworked[0] || reworkedIssues[0];
        if (target) selectAndFocusIssue(target, true);
    }, [issuesHidden, unviewedReworked, reworkedIssues, dispatch, selectAndFocusIssue]);

    const stepNextUnfixed = useCallback((): void => {
        if (issuesHidden) dispatch(reviewActions.switchIssuesHiddenFlag(false));
        const target = fixableUnfixedIssues[0] || unfixedIssues[0];
        if (target) selectAndFocusIssue(target, true);
    }, [issuesHidden, fixableUnfixedIssues, unfixedIssues, dispatch, selectAndFocusIssue]);

    const stepNextAdjudication = useCallback((): void => {
        activateIssuesSidebarTab();
        if (issuesHidden) dispatch(reviewActions.switchIssuesHiddenFlag(false));
        if (adjudicationIssues.length === 0) return;
        const currentIdx = adjudicationIssues.findIndex((i) => i.id === selectedIssueId);
        const target = adjudicationIssues[currentIdx >= 0 ? (currentIdx + 1) % adjudicationIssues.length : 0];
        if (!target) return;
        if (quickFilter !== 'all' && quickFilter !== 'escalations') setQuickFilter('escalations');
        if (categoryFilter !== 'all') setCategoryFilter('all');
        selectAndFocusIssue(target, true);
    }, [
        activateIssuesSidebarTab, issuesHidden, adjudicationIssues, selectedIssueId,
        quickFilter, categoryFilter, dispatch, selectAndFocusIssue,
    ]);

    const stepNextSampleCuboid = useCallback(async (): Promise<void> => {
        if (jobID === undefined) return;
        activateIssuesSidebarTab();
        const targets: CuboidSampleTarget[] = samplingMetrics?.uninspectedTargets || [];
        let chosen: CuboidSampleTarget | null = targets.length > 0 ?
            (targets.find((t) => t.frame >= frame) ?? targets[0]) :
            null;
        if (!chosen) {
            let firstLive: CuboidSampleTarget | null = null;
            for (const st of statesRef.current) {
                if (!st || st.outside || st.shapeType !== ShapeType.CUBOID) continue;
                if (typeof st.serverID !== 'number' || st.serverID <= 0) continue;
                const kind: 'track' | 'shape' = st.objectType === ObjectType.TRACK ? 'track' : 'shape';
                const key = `${kind === 'track' ? 't:' : 's:'}${st.serverID}`;
                const candidate: CuboidSampleTarget = {
                    key, kind, object_id: st.serverID, frame, label: st.label?.name,
                };
                if (!firstLive) firstLive = candidate;
                if (!localInspectedCuboidKeys.has(key)) {
                    chosen = candidate;
                    break;
                }
            }
            if (!chosen && firstLive && !samplingMetrics?.sampleFrames?.length) chosen = firstLive;
        }
        if (chosen) {
            const focused = await focusSampleCuboidOnCanvas({
                target: chosen,
                currentFrame: frame,
                getStates: () => statesRef.current,
                canvasInstance,
                changeFrame: (nextFrame: number) => dispatch(changeFrameAsync(nextFrame) as any),
                activateObject: (cid: number | null) => {
                    dispatch(activateObject(cid, null, null));
                    if (canvasInstance instanceof Canvas3d) {
                        canvasInstance.activate(null);
                        if (cid !== null) canvasInstance.activate(cid);
                    }
                },
            });
            const effectiveKey = focused?.key || chosen.key;
            setLocalInspectedCuboidKeys((prev) => new Set(prev).add(effectiveKey));
            void postCuboidInspection(jobID, {
                frame: chosen.frame,
                focused_track_ids: chosen.kind === 'track' ? [chosen.object_id] : undefined,
                focused_shape_ids: chosen.kind === 'shape' ? [chosen.object_id] : undefined,
                inspection_mode: 'sample_step',
                dwell_ms: CUBOID_FOCUS_DWELL_MS,
            }).then(() => scheduleSamplingRefresh(250)).catch(() => {});
            return;
        }
        if (samplingMetrics && samplingMetrics.sampleFrames.length > 0) {
            const pool = samplingMetrics.uninspectedSampleFrames.length > 0 ?
                samplingMetrics.uninspectedSampleFrames :
                samplingMetrics.sampleFrames;
            const sorted = [...pool].sort((a, b) => a - b);
            const next = sorted.find((f) => f > frame) ?? sorted[0];
            if (typeof next === 'number' && next !== frame) dispatch(changeFrameAsync(next) as any);
        }
    }, [jobID, activateIssuesSidebarTab, samplingMetrics, frame, localInspectedCuboidKeys, canvasInstance, dispatch, scheduleSamplingRefresh]);

    const stepNextFaultyTrackFrame = useCallback(async (): Promise<void> => {
        if (jobID === undefined) return;
        const incomplete = (samplingMetrics?.faultyTrackChecks || []).filter(
            (tc) => !tc.complete && Array.isArray(tc.missing_frames) && tc.missing_frames.length > 0,
        );
        if (!incomplete.length) {
            await stepNextSampleCuboid();
            return;
        }
        const firstTrack = incomplete[0];
        const nextFrame = firstTrack.missing_frames.find((f) => f > frame) ?? firstTrack.missing_frames[0];
        const target: CuboidSampleTarget = {
            key: `t:${firstTrack.track_id}`,
            kind: 'track',
            object_id: firstTrack.track_id,
            frame: nextFrame,
            label: firstTrack.label,
        };
        await focusSampleCuboidOnCanvas({
            target,
            currentFrame: frame,
            getStates: () => statesRef.current,
            canvasInstance,
            changeFrame: (nextF: number) => dispatch(changeFrameAsync(nextF) as any),
            activateObject: (cid: number | null) => {
                dispatch(activateObject(cid, null, null));
                if (canvasInstance instanceof Canvas3d) {
                    canvasInstance.activate(null);
                    if (cid !== null) canvasInstance.activate(cid);
                }
            },
        });
        void postCuboidInspection(jobID, {
            frame: nextFrame,
            focused_track_ids: [firstTrack.track_id],
            inspection_mode: 'faulty_track_frame_step',
            dwell_ms: CUBOID_FOCUS_DWELL_MS,
        }).then(() => scheduleSamplingRefresh(250)).catch(() => {});
    }, [jobID, samplingMetrics, frame, stepNextSampleCuboid, canvasInstance, dispatch, scheduleSamplingRefresh]);

    const flushUnsavedAnnotationsIfNeeded = useCallback(async (): Promise<void> => {
        if (!jobInstance) return;
        let hasUnsaved = false;
        try {
            hasUnsaved = Boolean((jobInstance as any)?.annotations?.hasUnsavedChanges?.());
        } catch {
            hasUnsaved = false;
        }
        if (hasUnsaved) await dispatch(saveAnnotationsAsync() as any);
        try {
            await (getCore() as any)?.logger?.save?.();
        } catch {
            // Non-blocking audit flush
        }
    }, [jobInstance, dispatch]);

    const handleMarkFixedFullTrack = useCallback(async (issueId: number): Promise<void> => {
        try {
            await flushUnsavedAnnotationsIfNeeded();
            await dispatch(markIssueAddressedAsync(issueId, 'Đã kiểm tra & sửa toàn track') as any);
            void refreshSamplingStatus();
            message.success(`Đã đánh dấu sửa toàn track cho lỗi #${issueId}`);
        } catch (err: any) {
            void refreshSamplingStatus();
            const errMsg = err?.response?.data?.non_field_errors?.[0] || err?.response?.data?.detail || err?.message || err;
            message.error(`Không thể đánh dấu đã sửa: ${errMsg}`);
        }
    }, [flushUnsavedAnnotationsIfNeeded, dispatch, refreshSamplingStatus]);

    const handleDisputeSubmit = useCallback(async (issueId: number): Promise<void> => {
        const comment = (disputeDrafts[issueId] || '').trim();
        if (!comment) {
            message.warning('Vui lòng nhập lý do khiếu nại lỗi này');
            return;
        }
        setSubmittingDisputeId(issueId);
        try {
            await dispatch(markIssueAddressedAsync(issueId, `Dispute: ${comment}`) as any);
            setDisputeOpenId(null);
            setDisputeDrafts((prev) => ({ ...prev, [issueId]: '' }));
            await loadRoster();
            message.info(`Đã gửi khiếu nại cho lỗi #${issueId}`);
        } catch (err: any) {
            message.error(`Gửi khiếu nại thất bại: ${err?.message ?? err}`);
        } finally {
            setSubmittingDisputeId(null);
        }
    }, [disputeDrafts, dispatch, loadRoster]);

    const handleClearAll = useCallback(async (): Promise<void> => {
        if (jobID === undefined || bulkBusy) return;
        setBulkBusy(true);
        try {
            const res = await (dispatch(clearJobIssuesQCAsync(jobID) as any) as Promise<{ deleted: number }>);
            setSelectedIssueId(null);
            setExpandedIds({});
            setViewedReworkedIds(new Set());
            message.success(`Đã xóa ${res?.deleted ?? 0} lỗi`);
        } catch (err: any) {
            message.error(`Xóa lỗi thất bại: ${err?.message ?? err}`);
        } finally {
            setBulkBusy(false);
        }
    }, [jobID, bulkBusy, dispatch]);

    const handleAutoCheckJob = useCallback(async (): Promise<void> => {
        if (jobID === undefined || bulkBusy) return;
        setBulkBusy(true);
        try {
            await flushUnsavedAnnotationsIfNeeded();
            const res = await (dispatch(runAutoDetect3DDefectsAsync(jobID) as any) as Promise<any>);
            await loadRoster();
            message.success(
                `Tự động kiểm tra: +${Number(res?.created_count ?? 0)} lỗi mới, ${Number(res?.reopened_count ?? 0)} mở lại, ${Number(res?.resolved_count ?? 0)} đạt`,
            );
        } catch (err: any) {
            message.error(`Tự động kiểm tra thất bại: ${err?.message ?? err}`);
        } finally {
            setBulkBusy(false);
        }
    }, [jobID, bulkBusy, flushUnsavedAnnotationsIfNeeded, dispatch, loadRoster]);

    const activeSavedCuboidState = useMemo<ObjectState | null>(() => {
        if (!isAnnotator || workspace !== Workspace.STANDARD3D || activatedStateID === null) return null;
        const found = states.find((st: ObjectState) => st && st.clientID === activatedStateID) || null;
        if (!found || found.shapeType !== ShapeType.CUBOID || typeof found.serverID !== 'number') return null;
        return found;
    }, [isAnnotator, workspace, activatedStateID, states]);

    const toggleCuboidUnclearClass = useCallback((checked: boolean): void => {
        if (!checked && !cuboidUnclearAttr) return;
        setCuboidUnclearClass(checked);
    }, [cuboidUnclearAttr]);

    const toggleCuboidUnclearAttr = useCallback((checked: boolean): void => {
        if (!checked && !cuboidUnclearClass) return;
        setCuboidUnclearAttr(checked);
    }, [cuboidUnclearClass]);

    const handleSubmitCuboidEscalation = useCallback(async (mode: 'unclear' | 'unknown'): Promise<void> => {
        if (!activeSavedCuboidState || typeof activeSavedCuboidState.serverID !== 'number' || cuboidEscalating) return;
        const isTrack = activeSavedCuboidState.objectType === ObjectType.TRACK;
        const trackServerID = isTrack ? activeSavedCuboidState.serverID : null;
        const shapeServerID = !isTrack ? activeSavedCuboidState.serverID : null;
        const pos16 = toPosition16(activeSavedCuboidState.points as number[] | undefined);
        const trimmedNote = cuboidEscalateNote.trim();
        const unclearAspect: 'class' | 'attribute' | 'both' = (
            cuboidUnclearClass && cuboidUnclearAttr ? 'both' : (cuboidUnclearClass ? 'class' : 'attribute')
        );
        const aspectLabel = unclearAspect === 'both' ?
            'phân lớp + thuộc tính' :
            (unclearAspect === 'class' ? 'phân lớp' : 'thuộc tính');
        const preferredCode = mode === 'unclear' ? 'CLS-UNCL' : 'CLS-UNK';
        const { code, severity } = resolveServerDefectCode(preferredCode, 'E2', taxonomy);
        const baseMsg = mode === 'unclear' ?
            `Chưa rõ ${aspectLabel} — cần xác minh ${aspectLabel} trên ${isTrack ? 'toàn track' : 'hộp đơn'}` :
            `Đối tượng chưa biết — cần xác minh phân lớp trên ${isTrack ? 'toàn track' : 'hộp đơn'}`;
        const fullMsg = trimmedNote ? `${baseMsg}: ${trimmedNote}` : baseMsg;
        const params: Record<string, string> = mode === 'unclear' ?
            { sub_code: 'CLS-UNCL', unclear_aspect: unclearAspect } :
            { sub_code: 'CLS-UNK' };

        setCuboidEscalating(true);
        try {
            const saved = await (dispatch(
                create3DIssueAsync(pos16, code, fullMsg, trackServerID, shapeServerID, severity, params) as any,
            ) as Promise<any>);
            if (jobID !== undefined) {
                logQcAuditEvent({
                    job_id: jobID,
                    event_type: 'issue_created',
                    issue_id: typeof saved?.id === 'number' ? saved.id : null,
                    track_id: trackServerID,
                    frame,
                    code,
                    severity,
                    status: 'open',
                }, { sendToServer: false });
            }
            setCuboidEscalateMode(null);
            setCuboidEscalateNote('');
            message.success(`Đã gửi báo cáo cho #${activeSavedCuboidState.clientID}`);
        } catch (err: any) {
            message.error(`Không thể gửi báo cáo: ${err?.message ?? err}`);
        } finally {
            setCuboidEscalating(false);
        }
    }, [
        activeSavedCuboidState, cuboidEscalating, cuboidEscalateNote, cuboidUnclearClass,
        cuboidUnclearAttr, taxonomy, dispatch, jobID, frame,
    ]);

    const transitionIssueWithRootCause = useCallback(async (
        issueId: number,
        transition: string,
        extra: Record<string, unknown> = {},
    ): Promise<any> => {
        const core = getCore();
        const res = await core.server.request(
            `${core.config.backendAPI}/issues/${issueId}/qc-transition`,
            { method: 'POST', data: { transition, ...extra } },
        );
        if (jobInstance && typeof jobInstance.issues === 'function') {
            const refreshed = await jobInstance.issues();
            dispatch({ type: SET_REVIEW_ISSUES, payload: { issues: refreshed, frame } });
        }
        await loadRoster();
        void refreshSamplingStatus();
        return res;
    }, [jobInstance, dispatch, frame, loadRoster, refreshSamplingStatus]);

    const handleAcceptIssue = useCallback(async (
        issueId: number,
        isDisputed: boolean,
        rootCause?: string,
    ): Promise<void> => {
        try {
            if (!isAnnotator && rootCause) {
                await transitionIssueWithRootCause(issueId, isDisputed ? 'not_an_issue' : 'resolve', { root_cause: rootCause });
            } else {
                await dispatch((isDisputed ? markNotAnIssueAsync(issueId) : resolveIssueQCAsync(issueId)) as any);
                void refreshSamplingStatus();
            }
        } catch (err: any) {
            message.error(`Không thể xác nhận lỗi: ${err?.message ?? err}`);
        }
    }, [dispatch, isAnnotator, refreshSamplingStatus, transitionIssueWithRootCause]);

    const handleMarkQcFixed = useCallback(async (issueId: number): Promise<void> => {
        try {
            await flushUnsavedAnnotationsIfNeeded();
            await dispatch(markIssueQcFixedAsync(issueId, 'QC trực tiếp sửa') as any);
            await loadRoster();
            void refreshSamplingStatus();
            message.success(`QC đã trực tiếp sửa và đóng lỗi #${issueId}`);
        } catch (err: any) {
            message.error(`Không thể đánh dấu QC tự sửa: ${err?.response?.data?.detail || err?.message || err}`);
        }
    }, [flushUnsavedAnnotationsIfNeeded, dispatch, loadRoster, refreshSamplingStatus]);

    const handleOpenRulingModal = useCallback((
        issue: Issue,
        boundState: ObjectState | null,
        hasBoundCuboid: boolean,
        plainTitle: string,
    ): void => {
        if (typeof issue.id !== 'number') return;
        setRulingModalTarget({
            issueId: issue.id,
            issueTitle: `#${issue.id} · ${plainTitle}`,
            currentLabelName: boundState?.label?.name,
            hasBoundCuboid,
        });
    }, []);

    const handleSubmitRuling = useCallback(async (payload: QcRulingSubmitPayload): Promise<void> => {
        setSubmittingRuling(true);
        try {
            let res: any;
            if (!isAnnotator && payload.rootCause) {
                res = await transitionIssueWithRootCause(payload.issueId, 'adjudicate_ruling', {
                    ruling_label: payload.rulingLabel,
                    detail: payload.detail || undefined,
                    return_job_to_annotator: payload.returnJobToAnnotator,
                    root_cause: payload.rootCause,
                    promote_to_precedent: payload.promoteToPrecedent,
                    guideline_rule: payload.guidelineRule,
                    situation_tags: payload.situationTags,
                    before_after_example: payload.beforeAfterExample,
                });
            } else {
                res = await (dispatch(
                    adjudicateIssueRulingAsync(payload.issueId, {
                        rulingLabel: payload.rulingLabel,
                        detail: payload.detail,
                        returnJobToAnnotator: payload.returnJobToAnnotator,
                        promoteToPrecedent: payload.promoteToPrecedent,
                        guidelineRule: payload.guidelineRule,
                        situationTags: payload.situationTags,
                        beforeAfterExample: payload.beforeAfterExample,
                    }) as any,
                ) as Promise<any>);
                await loadRoster();
                void refreshSamplingStatus();
            }
            setRulingModalTarget(null);
            message.success(
                res?.job_returned ?
                    `Đã ban hành phán quyết ("${payload.rulingLabel}") và trả job về Gán nhãn` :
                    `Đã ban hành phán quyết: "${payload.rulingLabel}"`,
            );
        } catch (err: any) {
            message.error(`Không thể gửi phán quyết: ${err?.response?.data?.detail || err?.message || err}`);
        } finally {
            setSubmittingRuling(false);
        }
    }, [dispatch, isAnnotator, loadRoster, refreshSamplingStatus, transitionIssueWithRootCause]);

    const handleEscalateDispute = useCallback(async (issueId: number): Promise<void> => {
        try {
            await dispatch(markIssueUnclearAsync(issueId, 'Chuyển cấp khiếu nại lên QC Lv2 phán quyết') as any);
            await loadRoster();
            message.info(`Đã chuyển cấp lỗi #${issueId}`);
        } catch (err: any) {
            message.error(`Không thể chuyển cấp khiếu nại: ${err?.message ?? err}`);
        }
    }, [dispatch, loadRoster]);

    const handleResolveConsensus = useCallback(async (issueId: number, confirmNoObject = false): Promise<void> => {
        try {
            await dispatch(resolveIssueConsensusAsync(issueId, undefined, confirmNoObject) as any);
            await loadRoster();
            void refreshSamplingStatus();
            message.success(confirmNoObject ? `Đã bác bỏ lỗi #${issueId}` : `Đã chốt hộp theo đồng thuận cho #${issueId}`);
        } catch (err: any) {
            message.error(`Không thể xử lý lỗi: ${err?.response?.data?.detail || err?.message || err}`);
        }
    }, [dispatch, loadRoster, refreshSamplingStatus]);

    const handleDismissIssue = useCallback(async (issueId: number, rootCause?: string): Promise<void> => {
        try {
            if (!isAnnotator && rootCause) {
                await transitionIssueWithRootCause(issueId, 'not_an_issue', { root_cause: rootCause });
            } else {
                await dispatch(markNotAnIssueAsync(issueId) as any);
                await loadRoster();
            }
            message.info(`Đã bác bỏ lỗi #${issueId}`);
        } catch (err: any) {
            message.error(`Không thể bác bỏ lỗi: ${err?.message ?? err}`);
        }
    }, [dispatch, isAnnotator, loadRoster, transitionIssueWithRootCause]);

    const handleRejectIssueFix = useCallback(async (issueId: number, rootCause?: string): Promise<void> => {
        try {
            if (!isAnnotator && rootCause) {
                await transitionIssueWithRootCause(issueId, 'reject_fix', { root_cause: rootCause });
            } else {
                await dispatch(rejectIssueFixAsync(issueId) as any);
                void refreshSamplingStatus();
            }
            message.info(`Đã mở lại lỗi #${issueId}`);
        } catch (err: any) {
            message.error(`Không thể mở lại lỗi: ${err?.message ?? err}`);
        }
    }, [dispatch, isAnnotator, refreshSamplingStatus, transitionIssueWithRootCause]);

    const handleReopenResolvedIssue = useCallback(async (issueId: number, rootCause?: string): Promise<void> => {
        try {
            if (!isAnnotator && rootCause) {
                await transitionIssueWithRootCause(issueId, 'reopen', { root_cause: rootCause });
            } else {
                await dispatch(reopenIssueQCAsync(issueId) as any);
                await loadRoster();
            }
            message.info(`Đã mở lại lỗi #${issueId}`);
        } catch (err: any) {
            message.error(`Không thể mở lại lỗi: ${err?.message ?? err}`);
        }
    }, [dispatch, isAnnotator, loadRoster, transitionIssueWithRootCause]);

    const handleStartWork = useCallback(async (): Promise<void> => {
        if (!jobInstance || jobID === undefined || workflowBusy) return;
        setWorkflowBusy(true);
        try {
            await dispatch(transitionJobStageQCAsync(jobID, 'start_work') as any);
            await loadRoster();
            message.success('Đã chuyển trạng thái sang Đang làm');
        } catch (err: any) {
            message.error(`Không thể bắt đầu làm việc: ${err?.message ?? err}`);
        } finally {
            setWorkflowBusy(false);
        }
    }, [jobInstance, jobID, workflowBusy, dispatch, loadRoster]);

    const handleDeleteIssue = useCallback(async (issueId: number): Promise<void> => {
        try {
            await dispatch(deleteIssueQCAsync(issueId) as any);
        } catch (err: any) {
            message.error(`Không thể xóa lỗi: ${err?.message ?? err}`);
        }
    }, [dispatch]);

    const flushReviewerChangesOrLogs = useCallback(async (): Promise<void> => {
        if (!jobInstance) return;
        let hasUnsaved = false;
        if (canEditAnnotations) {
            try {
                hasUnsaved = Boolean((jobInstance as any).annotations?.hasUnsavedChanges?.());
            } catch {
                hasUnsaved = false;
            }
        }
        if (canEditAnnotations && hasUnsaved) {
            await dispatch(saveAnnotationsAsync() as any);
        } else {
            try {
                await getCore().logger?.save?.();
            } catch {
                // Best-effort flush
            }
        }
    }, [jobInstance, canEditAnnotations, dispatch]);

    const handlePreQcIngest = useCallback(async (): Promise<void> => {
        if (jobID === undefined || bulkBusy) return;
        setBulkBusy(true);
        try {
            await flushReviewerChangesOrLogs();
            const res = await (dispatch(runPreQcIngestAsync(jobID) as any) as Promise<any>);
            await loadRoster();
            message.success(
                `Tiền QC hoàn tất: +${Number(res?.created_count ?? 0)} lỗi mới, ${Number(res?.reopened_count ?? 0)} mở lại`,
            );
        } catch (err: any) {
            message.error(`Tiền QC thất bại: ${err?.message ?? err}`);
        } finally {
            setBulkBusy(false);
        }
    }, [jobID, bulkBusy, flushReviewerChangesOrLogs, dispatch, loadRoster]);

    const handleExecuteCustomTool = useCallback(async (
        tool: CustomToolConfig,
        params?: Record<string, any>,
    ): Promise<CustomToolRunResult | null> => {
        if (jobID === undefined) return null;
        await flushReviewerChangesOrLogs();
        const res = await (
            dispatch(executeCustomJobToolAsync(jobID, tool.id, params) as any) as Promise<CustomToolRunResult>
        );
        if (res?.status === 'accepted') {
            message.info(`Đã xếp hàng công cụ "${tool.name}"`);
            return res;
        }
        if (Number(res?.imported_tracks ?? 0) > 0 || Number(res?.imported_shapes ?? 0) > 0) {
            await dispatch(fetchAnnotationsAsync() as any);
        }
        await loadRoster();
        message.success(`Công cụ "${tool.name}" đã chạy xong`);
        return res;
    }, [jobID, flushReviewerChangesOrLogs, dispatch, loadRoster]);

    const handleStageTransition = useCallback(async (
        action: 'advance' | 'escalate_l2' | 'recall_from_annotator',
        msgPrefix: string,
    ): Promise<void> => {
        if (!jobInstance || jobID === undefined || workflowBusy) return;
        setWorkflowBusy(true);
        try {
            await flushReviewerChangesOrLogs();
            const res = await dispatch(transitionJobStageQCAsync(jobID, action) as any);
            if (res?.pipeline_step) {
                setRosterData((prev) => (prev ? {
                    ...prev,
                    pipeline_step: res.pipeline_step,
                    work_state: res.work_state ?? prev.work_state,
                    stage: res.stage ?? prev.stage,
                    state: res.state ?? prev.state,
                } : prev));
            }
            const next = res?.pipeline_step || 'bước tiếp theo';
            message.success(`${msgPrefix} ✓ (${getPipelineLabel(next)})`);
            await loadRoster();
            invalidateIssueTaxonomyCache(jobID);
            fetchIssueTaxonomy(jobID, authUserId).then(setTaxonomy);
            void refreshSamplingStatus();
        } catch (err: any) {
            message.error(`Chuyển bước bị chặn: ${err?.message ?? err}`);
        } finally {
            setWorkflowBusy(false);
        }
    }, [jobInstance, jobID, authUserId, workflowBusy, flushReviewerChangesOrLogs, dispatch, loadRoster, refreshSamplingStatus]);

    const handleAdvance = useCallback(
        (msgPrefix: string): Promise<void> => handleStageTransition('advance', msgPrefix),
        [handleStageTransition],
    );

    const handleAnnotatorSubmitToL1 = useCallback(async (): Promise<void> => {
        if (annotatorCounts.totalActionableBlockers > 0) {
            message.warning(`Cần sửa hết ${annotatorCounts.totalActionableBlockers} lỗi đang mở trước khi gửi.`);
            return;
        }
        let currentStatus = samplingStatus;
        if (jobID !== undefined && currentStatus && (
            (currentStatus.policy !== 'off' && !currentStatus.threshold_met) ||
            currentStatus.faulty_track_frames_complete === false
        )) {
            currentStatus = (await refreshSamplingStatus()) || currentStatus;
        }
        const incompleteTrack = (currentStatus?.faulty_track_checks || []).find((tc) => !tc.complete);
        if (incompleteTrack) {
            message.error(
                `Track #${incompleteTrack.track_id} mới duyệt ${incompleteTrack.checked_frames}/${incompleteTrack.total_frames} frame. Vui lòng kiểm tra đủ mọi frame trước khi gửi.`,
            );
            return;
        }
        const rawPolicy = normalizeQcRoundPolicy(currentStatus?.policy ?? samplingMetrics?.policy);
        const effectiveL1Config = Boolean(currentStatus?.l1_configurable ?? l1Configurable ?? samplingMetrics?.l1Configurable);
        const policy = rawPolicy === 'off' ? 'off' : (effectiveL1Config ? rawPolicy : 'block');
        const tRate = effectiveL1Config ? (currentStatus?.annotator_cuboid_rate ?? samplingMetrics?.annotatorTargetRate ?? DEFAULT_ANNOTATOR_CUBOID_RATE) : 1.0;
        const totCuboids = currentStatus?.total_cuboids ?? samplingMetrics?.totalCuboids ?? 0;
        const reqCuboids = policy === 'off' ? 0 : (effectiveL1Config ? (currentStatus?.annotator_required_cuboids ?? samplingMetrics?.annotatorRequiredCuboids ?? 0) : totCuboids);
        const inspCuboids = Math.max(currentStatus?.inspected_cuboids ?? 0, samplingMetrics?.inspectedCuboids ?? 0);
        const met = policy === 'off' || totCuboids === 0 || (currentStatus?.annotator_threshold_met ?? (inspCuboids >= reqCuboids));

        if (policy === 'block' && !met) {
            message.error(`Chưa đạt chỉ tiêu tự kiểm tra: ${inspCuboids}/${reqCuboids} hộp 3D (${Math.round(tRate * 100)}%, bắt buộc 100%).`);
            return;
        }
        if (effectiveL1Config && policy === 'warn' && !met) {
            Modal.confirm({
                title: 'Cảnh báo ngưỡng tự kiểm tra',
                content: `Đã kiểm tra ${inspCuboids}/${totCuboids} hộp (mục tiêu ${Math.round(tRate * 100)}%). Vẫn gửi sang QC Lv1?`,
                okText: 'Vẫn gửi',
                cancelText: 'Kiểm tra tiếp',
                onOk: () => handleAdvance('Gửi QC Lv1'),
            });
            return;
        }
        await handleAdvance('Gửi QC Lv1');
    }, [annotatorCounts.totalActionableBlockers, jobID, l1Configurable, samplingStatus, samplingMetrics, refreshSamplingStatus, handleAdvance]);

    const openRejectionModal = useCallback((action: 'reject' | 'return_to_annotator'): void => {
        setRejectionAction(action);
        setRejectionModalOpen(true);
    }, []);

    const handleReject = useCallback(async (): Promise<void> => {
        if (!jobInstance || jobID === undefined || workflowBusy) return;
        if (!rejectionReason.trim()) {
            message.warning('Vui lòng nhập lý do trả lại');
            return;
        }
        setWorkflowBusy(true);
        try {
            await flushReviewerChangesOrLogs();
            const res = await dispatch(
                transitionJobStageQCAsync(jobID, rejectionAction as any, rejectionReason.trim()) as any,
            );
            message.info(`Đã trả job về ${getPipelineLabel(res?.pipeline_step || 'bước trước')}`);
            setRejectionModalOpen(false);
            setRejectionReason('');
            await loadRoster();
            invalidateIssueTaxonomyCache(jobID);
            fetchIssueTaxonomy(jobID, authUserId).then(setTaxonomy);
            void refreshSamplingStatus();
        } catch (err: any) {
            message.error(`Không thể trả lại job: ${err?.message ?? err}`);
        } finally {
            setWorkflowBusy(false);
        }
    }, [jobInstance, jobID, authUserId, workflowBusy, rejectionAction, rejectionReason, flushReviewerChangesOrLogs, dispatch, loadRoster, refreshSamplingStatus]);

    const handleSaveRoster = useCallback(async (): Promise<void> => {
        if (jobID === undefined) return;
        setRosterSaving(true);
        try {
            const payload: Parameters<typeof saveJobRoster>[1] = { ...rosterDraft };
            if (!canManageSeniorRoster) {
                delete payload.l2_qc_id;
                delete payload.dept_head_id;
                delete payload.reset;
            }
            const updated = await saveJobRoster(jobID, payload);
            setRosterData(updated);
            setRosterDraft(updated.roster || {});
            clearIssueTaxonomyCache(jobID);
            fetchIssueTaxonomy(jobID, authUserId).then(setTaxonomy);
            message.success('Đã lưu phân công nhân sự ✓');
            setRosterModalOpen(false);
        } catch (err: any) {
            message.error(`Không thể lưu phân công: ${err?.message ?? err}`);
        } finally {
            setRosterSaving(false);
        }
    }, [jobID, authUserId, rosterDraft, canManageSeniorRoster]);

    const handleQcApprove = useCallback(async (msgPrefix: string): Promise<void> => {
        let currentStatus = samplingStatus;
        if (jobID !== undefined && currentStatus && currentStatus.policy !== 'off' && currentStatus.threshold_met === false) {
            currentStatus = (await refreshSamplingStatus()) || currentStatus;
        }
        if (currentStatus) {
            const rawPolicy = normalizeQcRoundPolicy(currentStatus.policy);
            const effectiveL1Config = Boolean(currentStatus.l1_configurable ?? l1Configurable ?? samplingMetrics?.l1Configurable);
            const isForcedL1 = rawPolicy !== 'off' && pipelineStep === 'l1_qc' && !effectiveL1Config;
            const policy = isForcedL1 ? 'block' : rawPolicy;
            const rRound = Math.max(1, currentStatus.review_round || 1);
            const fb = computeRoundCuboidTarget(rRound, currentStatus.round_rates, currentStatus.total_cuboids ?? 0, policy);
            const totCuboids = currentStatus.total_cuboids ?? fb.totalCuboids;
            const reqCuboids = policy === 'off' ? 0 : (isForcedL1 ? totCuboids : (currentStatus.required_cuboids ?? fb.requiredCuboids));
            const inspCuboids = Math.max(currentStatus.inspected_cuboids ?? 0, samplingMetrics?.inspectedCuboids ?? 0);
            const reqFrames = policy === 'off' ? 0 : (currentStatus.required_frames ?? currentStatus.total_frames ?? 0);
            const inspFrames = Math.max(currentStatus.inspected_frames ?? 0, samplingMetrics?.inspectedFrames ?? 0);
            const frameMet = !isForcedL1 ? (currentStatus.frame_threshold_met ?? true) : (reqFrames === 0 || inspFrames >= reqFrames);
            const cuboidMet = totCuboids === 0 || inspCuboids >= reqCuboids;
            const met = policy === 'off' || ((currentStatus.threshold_met ?? (cuboidMet && frameMet)) && frameMet);
            if ((policy === 'block' || isForcedL1) && !met) {
                const detailMsg = isForcedL1 ?
                    `Chưa đạt chỉ tiêu QC Lv1: ${inspCuboids}/${reqCuboids} hộp 3D · ${inspFrames}/${reqFrames} frame (bắt buộc 100%).` :
                    `Chưa đạt chỉ tiêu lấy mẫu: ${inspCuboids}/${reqCuboids}.`;
                message.error(detailMsg);
                return;
            }
            if (policy === 'warn' && !met) {
                Modal.confirm({
                    title: 'Cảnh báo ngưỡng lấy mẫu hộp 3D',
                    content: `Đã kiểm duyệt ${inspCuboids}/${totCuboids} hộp (yêu cầu ${reqCuboids}). Vẫn duyệt?`,
                    okText: 'Vẫn duyệt',
                    cancelText: 'Kiểm duyệt tiếp',
                    onOk: () => handleAdvance(msgPrefix),
                });
                return;
            }
        }
        await handleAdvance(msgPrefix);
    }, [jobID, pipelineStep, l1Configurable, samplingStatus, samplingMetrics, refreshSamplingStatus, handleAdvance]);

    const acceptLocked = unresolvedIssues.length > 0;
    const acceptLockReason = acceptLocked ? `Còn ${unresolvedIssues.length} lỗi mở` : 'Duyệt bước này';
    const isQcSamplingStep = pipelineStep === 'l1_qc' || pipelineStep === 'l2_qc' || pipelineStep === 'dept_head';
    const samplingBlockLocked = Boolean(
        isQcSamplingStep && samplingMetrics && samplingMetrics.policy === 'block' && !samplingMetrics.thresholdMet,
    );
    const qcApproveLocked = acceptLocked || samplingBlockLocked;
    const qcApproveLockReason = acceptLocked ?
        acceptLockReason :
        samplingBlockLocked && samplingMetrics ?
            (!samplingMetrics.frameThresholdMet ?
                `Chưa đủ mẫu (${samplingMetrics.inspectedCuboids}/${samplingMetrics.requiredCuboids} hộp · ${samplingMetrics.inspectedFrames}/${samplingMetrics.requiredFrames}F)` :
                `Chưa đủ mẫu (${samplingMetrics.inspectedCuboids}/${samplingMetrics.requiredCuboids})`) :
            'Duyệt bước này';

    const firstIncompleteTrack = (samplingMetrics?.faultyTrackChecks || []).find((tc) => !tc.complete) || null;
    const annotatorSamplingBlockLocked = Boolean(
        pipelineStep === 'annotator' &&
        userRole === 'annotator' &&
        samplingMetrics &&
        samplingMetrics.policy !== 'off' &&
        (samplingMetrics.policy === 'block' || !samplingMetrics.l1Configurable) &&
        !samplingMetrics.thresholdMet,
    );
    const annotatorSubmitLocked = annotatorCounts.totalActionableBlockers > 0 ||
        Boolean(firstIncompleteTrack) ||
        annotatorSamplingBlockLocked;
    const annotatorSubmitLockReason = annotatorCounts.totalActionableBlockers > 0 ?
        `Cần sửa ${annotatorCounts.totalActionableBlockers} lỗi mở` :
        firstIncompleteTrack ?
            `Duyệt track #${firstIncompleteTrack.track_id} (${firstIncompleteTrack.checked_frames}/${firstIncompleteTrack.total_frames})` :
            annotatorSamplingBlockLocked && samplingMetrics ?
                `Cần duyệt ${samplingMetrics.inspectedCuboids}/${samplingMetrics.requiredCuboids} hộp` :
                undefined;

    const reworkCount = rosterData?.rework_count ??
        samplingStatus?.rework_count ??
        samplingMetrics?.reworkCount ??
        (activeReviewRound > 1 ? 1 : 0);
    const maxReworkCount = rosterData?.max_rework_count ??
        samplingStatus?.max_rework_count ??
        samplingMetrics?.maxReworkCount ??
        1;
    const canRequestAnnotatorRework = (
        rosterData?.can_request_rework ??
        samplingStatus?.can_request_rework ??
        (reworkCount < maxReworkCount)
    );
    const hasOpenIssues = unresolvedIssues.length > 0;
    const isCurrentStepComplete = pipelineStep === 'completed' || (
        samplingStatus !== null &&
        samplingMetrics !== null &&
        (isAnnotator ? !annotatorSubmitLocked : !qcApproveLocked)
    );
    const effectiveRejectionNote = isCurrentStepComplete ? null : rejectionNote;
    const effectiveHeaderWorkState = (workState === 'rejected' && isCurrentStepComplete) ? 'in progress' : workState;

    useEffect(() => {
        if (jobID === undefined) return;
        const ctx: Active3DQcJobContext = {
            jobId: jobID,
            roleResolved,
            userRole: userRole || null,
            pipelineStep,
            workState: effectiveHeaderWorkState,
            canEditAnnotations,
            canFlagDefects,
            canReviewWorkspace,
            canExportDataset,
            isStepActor,
            primaryTransitionLabel,
            isWorkspaceAllowed: (ws: string) => (
                ws === Workspace.REVIEW ||
                (ws === Workspace.STANDARD3D && (!roleResolved || canEditAnnotations))
            ),
        };
        if (typeof window !== 'undefined') {
            (window as any).__cvat3DQcJobContext = ctx;
            window.dispatchEvent(new CustomEvent('cvat-ext:job-context-updated', { detail: ctx }));
        }
    }, [
        jobID, roleResolved, userRole, pipelineStep, effectiveHeaderWorkState, canEditAnnotations,
        canFlagDefects, canReviewWorkspace, canExportDataset, isStepActor, primaryTransitionLabel,
    ]);

    useEffect(() => {
        const onTriggerPrimary = (): void => {
            if (!userRole) {
                message.warning('Chưa phân công vai trò QC.');
                return;
            }
            if (workflowBusy || bulkBusy) return;
            if (pipelineStep === 'pre_qc' && stepPermissions.canReleasePreQc) void handleAdvance('Giao Annotator');
            else if (pipelineStep === 'annotator' && stepPermissions.canSubmitAnnotation && !annotatorSubmitLocked) void handleAnnotatorSubmitToL1();
            else if (pipelineStep === 'l1_qc' && stepPermissions.canActL1Qc && !qcApproveLocked) void handleQcApprove('Duyệt → QC Lv2');
            else if (pipelineStep === 'l2_qc' && stepPermissions.canActL2Qc && !qcApproveLocked) void handleQcApprove('Duyệt → PM');
            else if (pipelineStep === 'dept_head' && stepPermissions.canActDeptHead && !qcApproveLocked) void handleQcApprove('Nghiệm thu cuối');
            else message.info(`Job đang ở bước ${getPipelineLabel(pipelineStep)}`);
        };
        window.addEventListener('cvat-ext:trigger-primary-transition', onTriggerPrimary);
        return () => window.removeEventListener('cvat-ext:trigger-primary-transition', onTriggerPrimary);
    }, [userRole, workflowBusy, bulkBusy, pipelineStep, stepPermissions, annotatorSubmitLocked, qcApproveLocked, handleAdvance, handleAnnotatorSubmitToL1, handleQcApprove]);

    useEffect(() => {
        const onKeyDown = (event: KeyboardEvent): void => {
            if (!userRole || !event.altKey || workflowBusy || bulkBusy) return;
            const target = event.target as HTMLElement | null;
            const tag = target?.tagName;
            if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || target?.isContentEditable) return;
            if (document.querySelector('.cvat-qc-simple-context-menu')) return;
            const openModals = Array.from(document.querySelectorAll('.ant-modal-wrap'));
            if (openModals.some((m) => (m as HTMLElement).style.display !== 'none')) return;

            if (event.key === ']' || event.code === 'BracketRight') {
                event.preventDefault();
                if (canResolve && unviewedReworked.length > 0) { stepNextReworked(); return; }
                if (isAnnotator && fixableUnfixedIssues.length > 0) { stepNextUnfixed(); return; }
                if (!displayedIssues.length) return;
                const idx = displayedIssues.findIndex((i) => i.id === selectedIssueId);
                selectAndFocusIssue(displayedIssues[(idx + 1) % displayedIssues.length]);
            } else if (event.key === '[' || event.code === 'BracketLeft') {
                event.preventDefault();
                if (!displayedIssues.length) return;
                const idx = displayedIssues.findIndex((i) => i.id === selectedIssueId);
                selectAndFocusIssue(displayedIssues[idx <= 0 ? displayedIssues.length - 1 : idx - 1]);
            } else if (event.key === 'Enter') {
                const current = issues.find((i) => i.id === selectedIssueId);
                if (!current || typeof current.id !== 'number' || current.id <= 0) return;
                event.preventDefault();
                const st = getIssueStatus(current);
                const isEsc = isEscalationIssue(parseIssueComment(current.comments?.[0]?.message || ''), taxonomy) && !isIssueAdjudicatedRuling(current);
                if (isAnnotator && st !== IssueStatus.ADDRESSED && !current.resolved && !isEsc) {
                    void handleMarkFixedFullTrack(current.id);
                } else if (isEsc && canAdjudicateEscalation && !current.resolved) {
                    void handleAcceptIssue(current.id, false);
                } else if (!isEsc && canResolve && !current.resolved) {
                    void handleAcceptIssue(current.id, getIssueDisputeInfo(current).isDisputed);
                }
            }
        };
        window.addEventListener('keydown', onKeyDown);
        return () => window.removeEventListener('keydown', onKeyDown);
    }, [
        userRole, workflowBusy, bulkBusy, isAnnotator, canResolve, canAdjudicateEscalation, unviewedReworked,
        fixableUnfixedIssues, displayedIssues, selectedIssueId, issues, taxonomy,
        stepNextReworked, stepNextUnfixed, selectAndFocusIssue, handleMarkFixedFullTrack, handleAcceptIssue,
    ]);

    const navFrames = useMemo(() => {
        let frames = visibleAllIssues.map((iss) => iss.frame);
        if (showGroundTruth) {
            frames = [...frames, ...conflicts.map((c) => c.frame!).filter((f) => Number.isInteger(f))];
        }
        return Array.from(new Set(frames)).sort((a, b) => a - b);
    }, [visibleAllIssues, showGroundTruth, conflicts]);
    const nearestLeft = [...navFrames].reverse().find((f) => f < frame);
    const nearestRight = navFrames.find((f) => f > frame);

    const submitReply = useCallback(async (issueId: number): Promise<void> => {
        const draft = (replyDrafts[issueId] || '').trim();
        if (!draft) return;
        try {
            await dispatch(commentIssueQCAsync(issueId, draft) as any);
            setReplyDrafts((prev) => ({ ...prev, [issueId]: '' }));
            void refreshSamplingStatus();
        } catch (err: any) {
            message.error(`Gửi phản hồi thất bại: ${err?.message ?? err}`);
        }
    }, [replyDrafts, dispatch, refreshSamplingStatus]);

    // Opening (expanding) an issue card also selects it: jumps to its frame, focuses the bound
    // cuboid, draws the QA/QC ghost box and marks reworked issues as viewed. The row stops
    // propagation, so without this, clicking an issue never selected it.
    const toggleExpand = useCallback((issueId: number, e: React.MouseEvent): void => {
        e.stopPropagation();
        const willExpand = !expandedIds[issueId];
        setExpandedIds((prev) => ({ ...prev, [issueId]: !prev[issueId] }));
        if (willExpand) {
            const target = issues.find((iss: Issue) => iss.id === issueId);
            if (target) selectAndFocusIssue(target);
        }
    }, [expandedIds, issues, selectAndFocusIssue]);

    const openThresholdsModal = useCallback(async (): Promise<void> => {
        if (jobID === undefined) return;
        setThresholdsModalOpen(true);
        setThresholdsLoading(true);
        try {
            const loaded = await fetchJobDefectThresholds(jobID);
            if (loaded && activeJobIdRef.current === jobID) {
                const cfgEnabled = Boolean(loaded.l1_configurable);
                setL1Configurable(cfgEnabled);
                setAnnotatorRatePct(
                    cfgEnabled ?
                        Math.round(normalizeStageCuboidRate(loaded.annotator_cuboid_rate, DEFAULT_ANNOTATOR_CUBOID_RATE) * 10000) / 100 :
                        100,
                );
                setThresholdScheduleInput(
                    cfgEnabled ?
                        normalizeQcRoundRates(loaded.qc_round_cuboid_rates).map((r) => String(Math.round(r * 10000) / 100)).join(', ') :
                        '100, 100, 100',
                );
                setL2ThresholdScheduleInput(normalizeL2QcRoundRates(loaded.l2_qc_round_cuboid_rates).map((r) => String(Math.round(r * 10000) / 100)).join(', '));
                setL2JobSamplePct(Math.round(normalizeQcJobSampleRate(loaded.l2_qc_job_sample_rate) * 100));
                setDeptHeadRatePct(Math.round(normalizeStageCuboidRate(loaded.dept_head_cuboid_rate, DEFAULT_DEPT_HEAD_CUBOID_RATE) * 10000) / 100);
                setThresholdPolicyDraft(normalizeQcRoundPolicy(loaded.qc_round_policy));
            }
        } finally {
            setThresholdsLoading(false);
        }
    }, [jobID]);

    const parsedDraftRoundPcts = useMemo(() => {
        const pcts = normalizeQcRoundRates(thresholdScheduleInput).map((r) => Math.round(r * 10000) / 100);
        while (pcts.length < 3) pcts.push(pcts[pcts.length - 1] ?? 100);
        return pcts;
    }, [thresholdScheduleInput]);

    const parsedL2DraftRoundPcts = useMemo(() => {
        const pcts = normalizeL2QcRoundRates(l2ThresholdScheduleInput).map((r) => Math.round(r * 10000) / 100);
        while (pcts.length < 2) pcts.push(pcts[pcts.length - 1] ?? 100);
        return pcts;
    }, [l2ThresholdScheduleInput]);

    const updateSingleRoundPct = useCallback((idx: number, raw: string): void => {
        const base = [...parsedDraftRoundPcts];
        const num = Number(raw);
        if (Number.isFinite(num) && num > 0) {
            base[idx] = Math.min(100, Math.max(1, num));
            setThresholdScheduleInput(base.join(', '));
        }
    }, [parsedDraftRoundPcts]);

    const updateSingleL2RoundPct = useCallback((idx: number, raw: string): void => {
        const base = [...parsedL2DraftRoundPcts];
        const num = Number(raw);
        if (Number.isFinite(num) && num > 0) {
            base[idx] = Math.min(100, Math.max(1, num));
            setL2ThresholdScheduleInput(base.join(', '));
        }
    }, [parsedL2DraftRoundPcts]);

    const handleSaveThresholds = useCallback(async (): Promise<void> => {
        if (jobID === undefined || thresholdsSaving) return;
        setThresholdsSaving(true);
        try {
            await saveJobDefectThresholds(jobID, {
                ...(l1Configurable ? {
                    annotator_cuboid_rate: normalizeStageCuboidRate(annotatorRatePct, DEFAULT_ANNOTATOR_CUBOID_RATE),
                    qc_round_cuboid_rates: normalizeQcRoundRates(thresholdScheduleInput),
                } : {}),
                l2_qc_round_cuboid_rates: normalizeL2QcRoundRates(l2ThresholdScheduleInput),
                l2_qc_job_sample_rate: normalizeQcJobSampleRate(l2JobSamplePct),
                dept_head_cuboid_rate: normalizeStageCuboidRate(deptHeadRatePct, DEFAULT_DEPT_HEAD_CUBOID_RATE),
                qc_round_policy: thresholdPolicyDraft,
                apply_to_task: applyThresholdsToTask,
            });
            await refreshSamplingStatus();
            message.success('Đã lưu ngưỡng lấy mẫu ✓');
            setThresholdsModalOpen(false);
        } catch (err: any) {
            message.error(`Không thể lưu ngưỡng QC: ${err?.message ?? err}`);
        } finally {
            setThresholdsSaving(false);
        }
    }, [
        jobID, thresholdsSaving, l1Configurable, annotatorRatePct, thresholdScheduleInput, l2ThresholdScheduleInput,
        l2JobSamplePct, deptHeadRatePct, thresholdPolicyDraft, applyThresholdsToTask, refreshSamplingStatus,
    ]);

    if (taxonomyLoaded && !userRole) {
        return (
            <div className='cvat-qc-sidebar-container'>
                <div style={{ background: '#fffbe6', border: '1px solid #ffe58f', borderRadius: 4, padding: 10, margin: 8 }}>
                    <WarningOutlined style={{ color: '#faad14', marginRight: 6 }} />
                    <Text strong style={{ fontSize: 12 }}>Giới hạn truy cập</Text>
                    <div style={{ marginTop: 4, color: '#595959', fontSize: 12 }}>
                        Tài khoản chưa được phân công vai trò QC trên job này.
                    </div>
                </div>
            </div>
        );
    }

    const renderIssueCard = (issue: Issue): JSX.Element => {
        const issueId = issue.id as number;
        return (
            <QcIssueCard
                key={issueId}
                issue={issue}
                states={states}
                issueCategoriesMap={issueCategoriesMap}
                taxonomy={taxonomy}
                roleCapabilities={roleCapabilities}
                pipelineStep={pipelineStep}
                canEditAnnotations={canEditAnnotations}
                canResolve={canResolve}
                availableLabels={availableLabels}
                selectedIssueId={selectedIssueId}
                fetchingIssueId={fetchingIssueId}
                viewedReworkedIds={viewedReworkedIds}
                reworkDiff={reworkDiffByIssueId[issueId] || null}
                rootCause={!isAnnotator ? issueCategoriesMap?.[String(issueId)]?.root_cause : undefined}
                expanded={Boolean(expandedIds[issueId])}
                replyDraft={replyDrafts[issueId] || ''}
                disputeOpen={disputeOpenId === issueId}
                disputeDraft={disputeDrafts[issueId] || ''}
                submittingDispute={submittingDisputeId === issueId}
                onSelectIssue={selectAndFocusIssue}
                onToggleExpand={toggleExpand}
                onChangeReplyDraft={(id, text) => setReplyDrafts((prev) => ({ ...prev, [id]: text }))}
                onSubmitReply={(id) => { void submitReply(id); }}
                onMarkFixedFullTrack={(id) => { void handleMarkFixedFullTrack(id); }}
                onToggleDisputeOpen={(id, open) => setDisputeOpenId(open ? id : null)}
                onChangeDisputeDraft={(id, text) => setDisputeDrafts((prev) => ({ ...prev, [id]: text }))}
                onSubmitDispute={(id) => { void handleDisputeSubmit(id); }}
                onOpenRulingModal={handleOpenRulingModal}
                onEscalateDispute={(id) => { void handleEscalateDispute(id); }}
                onResolveConsensus={(id, confirmNoObj) => { void handleResolveConsensus(id, confirmNoObj); }}
                onAcceptIssue={(id, disputed, rc) => { void handleAcceptIssue(id, disputed, rc); }}
                onDismissIssue={(id, rc) => { void handleDismissIssue(id, rc); }}
                onRejectIssueFix={(id, rc) => { void handleRejectIssueFix(id, rc); }}
                onReopenResolvedIssue={(id, rc) => { void handleReopenResolvedIssue(id, rc); }}
                onEditIssue={handleOpenEditDefectModal}
                onDeleteIssue={(id) => { void handleDeleteIssue(id); }}
                onMarkQcFixed={(id) => { void handleMarkQcFixed(id); }}
            />
        );
    };

    const showAutomationMenu = roleResolved && !isAnnotator && Boolean(userRole);

    return (
        <div className='cvat-qc-sidebar-container'>
            <QcRoleHeader
                userRole={userRole}
                pipelineStep={pipelineStep}
                workState={effectiveHeaderWorkState}
                l2Required={samplingMetrics?.l2Required}
                reviewRound={samplingMetrics?.reviewRound ?? activeReviewRound}
                rejectionNote={effectiveRejectionNote}
                canStartWork={canStartWork}
                workflowBusy={workflowBusy}
                canConfigureThresholds={canConfigureThresholds}
                canManageRoster={canManageRoster}
                showNavigationControls
                viewMode={viewMode}
                onChangeViewMode={setViewMode}
                visibleFrameCount={visibleFrameIssues.length}
                visibleAllCount={visibleAllIssues.length}
                nearestLeft={nearestLeft}
                nearestRight={nearestRight}
                onJumpFrame={(dest) => dispatch(changeFrameAsync(dest) as any)}
                issuesHidden={issuesHidden}
                onToggleIssuesHidden={(hidden) => dispatch(reviewActions.switchIssuesHiddenFlag(hidden))}
                issuesResolvedHidden={issuesResolvedHidden}
                onToggleResolvedHidden={(hidden) => dispatch(reviewActions.switchIssuesHiddenResolvedFlag(hidden))}
                onStartWork={() => { void handleStartWork(); }}
                onOpenThresholds={() => { void openThresholdsModal(); }}
                onOpenRoster={() => setRosterModalOpen(true)}
                onOpenOutcomes={canViewOutcomes ? () => setOutcomesModalOpen(true) : undefined}
                onOpenAutomationDrawer={showAutomationMenu ? () => setAutomationDrawerOpen(true) : undefined}
            />

            {roleResolved && userRole === 'annotator' && (
                <AnnotatorReworkPanel
                    pipelineStep={pipelineStep}
                    stepPermissions={stepPermissions}
                    samplingMetrics={samplingMetrics}
                    counts={annotatorCounts}
                    workflowBusy={workflowBusy}
                    submitLocked={annotatorSubmitLocked}
                    submitLockReason={annotatorSubmitLockReason}
                    activeSavedCuboidState={activeSavedCuboidState}
                    cuboidEscalateMode={cuboidEscalateMode}
                    onChangeCuboidEscalateMode={(m) => {
                        setCuboidEscalateMode(m);
                        if (m === 'unclear') {
                            setCuboidUnclearClass(true);
                            setCuboidUnclearAttr(false);
                        }
                        setCuboidEscalateNote('');
                    }}
                    cuboidUnclearClass={cuboidUnclearClass}
                    cuboidUnclearAttr={cuboidUnclearAttr}
                    onToggleUnclearClass={toggleCuboidUnclearClass}
                    onToggleUnclearAttr={toggleCuboidUnclearAttr}
                    cuboidEscalateNote={cuboidEscalateNote}
                    onChangeEscalateNote={setCuboidEscalateNote}
                    cuboidEscalating={cuboidEscalating}
                    onSubmitCuboidEscalation={(m) => { void handleSubmitCuboidEscalation(m); }}
                    onStepNextCuboid={() => { void stepNextSampleCuboid(); }}
                    onStepNextFaultyTrackFrame={() => { void stepNextFaultyTrackFrame(); }}
                    onStepNextUnfixed={stepNextUnfixed}
                    onSubmitToL1Qc={() => { void handleAnnotatorSubmitToL1(); }}
                />
            )}

            {roleResolved && !isAnnotator && userRole && (
                <QcReviewerPanel
                    userRole={userRole}
                    pipelineStep={pipelineStep}
                    stepPermissions={stepPermissions}
                    samplingMetrics={samplingMetrics}
                    totalCuboids={liveCuboidsOnFrameCount}
                    inspectedCuboids={localInspectedCuboidKeys.size}
                    quickFilter={quickFilter}
                    onChangeQuickFilter={setQuickFilter}
                    quickCounts={quickCounts}
                    reworkedCount={reworkedIssues.length}
                    unviewedReworkedCount={unviewedReworked.length}
                    adjudicationCount={adjudicationIssues.length}
                    workflowBusy={workflowBusy}
                    acceptLocked={acceptLocked}
                    acceptLockReason={acceptLockReason}
                    qcApproveLocked={qcApproveLocked}
                    qcApproveLockReason={qcApproveLockReason}
                    canRequestAnnotatorRework={canRequestAnnotatorRework}
                    hasOpenIssues={hasOpenIssues}
                    onStepNextSampleCuboid={() => { void stepNextSampleCuboid(); }}
                    onStepNextReworked={stepNextReworked}
                    onStepNextAdjudication={stepNextAdjudication}
                    onAdvance={(lbl) => { void handleAdvance(lbl); }}
                    onQcApprove={(lbl) => { void handleQcApprove(lbl); }}
                    onEscalateL2={() => { void handleStageTransition('escalate_l2', 'Chuyển → QC Lv2'); }}
                    onRecallFromAnnotator={() => { void handleStageTransition('recall_from_annotator', 'Thu hồi về QC Lv1'); }}
                    onOpenRejectionModal={openRejectionModal}
                />
            )}

            <div className='cvat-qc-triage-toolbar'>
                <div className='cvat-qc-triage-search-row'>
                    <Input
                        size='small'
                        allowClear
                        className='cvat-qc-triage-search'
                        placeholder='Tìm #id, Track, nội dung...'
                        value={searchQuery}
                        onChange={(e) => setSearchQuery(e.target.value)}
                    />
                    <CVATTooltip title='Lọc, sắp xếp & nhóm'>
                        <Button
                            size='small'
                            type={filtersExpanded ? 'primary' : 'default'}
                            className={[
                                'cvat-qc-triage-filter-toggle',
                                defectCategoryFilter !== 'all' || sortBy !== 'priority' || groupByTrack ? 'has-active' : '',
                            ].filter(Boolean).join(' ')}
                            icon={<FilterOutlined />}
                            onClick={() => setFiltersExpanded((prev) => !prev)}
                        />
                    </CVATTooltip>
                    {roleResolved && flagTrigger.visible && (
                        <CVATTooltip title={flagTrigger.tooltip}>
                            <span className='cvat-qc-flag-btn-wrap'>
                                <Button
                                    size='small'
                                    type={flagTrigger.kind === 'qc_defect' ? 'primary' : 'default'}
                                    className={flagTrigger.className}
                                    disabled={!flagTrigger.enabled}
                                    onClick={() => {
                                        if (!flagTrigger.enabled) return;
                                        setEditingIssue(null);
                                        setCreateDefectModalMode(
                                            flagTrigger.kind === 'qc_defect' ? 'qc_defect' : 'annotator_escalation',
                                        );
                                        setCreateDefectModalOpen(true);
                                    }}
                                >
                                    {flagTrigger.label}
                                </Button>
                            </span>
                        </CVATTooltip>
                    )}
                </div>
                {filtersExpanded && (
                    <div className='cvat-qc-triage-controls'>
                        <Select
                            size='small'
                            className='cvat-qc-triage-category'
                            value={defectCategoryFilter}
                            onChange={(val: string) => setDefectCategoryFilter(val)}
                            options={getCategoryFilterOptions(isAnnotator)}
                        />
                        <Select
                            size='small'
                            className='cvat-qc-triage-sort'
                            value={sortBy}
                            onChange={(val: QcIssueSortBy) => setSortBy(val)}
                            options={[
                                { value: 'priority', label: 'Ưu tiên' },
                                { value: 'frame', label: 'Frame ↑' },
                                { value: 'track', label: 'Track #' },
                            ]}
                        />
                        <Button
                            size='small'
                            type={groupByTrack ? 'primary' : 'default'}
                            className='cvat-qc-triage-group-btn'
                            onClick={() => setGroupByTrack((prev) => !prev)}
                        >
                            Theo Track
                        </Button>
                    </div>
                )}
            </div>

            <div className='cvat-objects-sidebar-issues-list'>
                {displayedIssues.length === 0 && (!showGroundTruth || frameConflicts.length === 0) && (
                    <div className='cvat-qc-empty-state'>
                        {searchQuery.trim() || defectCategoryFilter !== 'all' ?
                            'Không có lỗi khớp bộ lọc.' :
                            quickFilter !== 'closed' && quickCounts.closed > 0 ?
                                'Đã xử lý hết lỗi đang mở — chọn Đã đóng để xem lại.' :
                                canFlagDefects ?
                                    'Chưa có lỗi nào. Bấm "+ Báo lỗi" hoặc chuột phải vào hộp 3D.' :
                                    'Chưa có lỗi nào trên job này.'}
                    </div>
                )}

                {groupByTrack ? groupedDisplayedIssues.map((group) => {
                    const isCollapsed = Boolean(collapsedTrackGroups[group.key]);
                    return (
                        <div key={group.key} className='cvat-qc-track-group'>
                            <div
                                className='cvat-qc-track-group-header'
                                onClick={() => setCollapsedTrackGroups((prev) => ({
                                    ...prev,
                                    [group.key]: !prev[group.key],
                                }))}
                            >
                                <span className='cvat-qc-track-group-left'>
                                    <span className='cvat-qc-track-group-title'>
                                        {`${isCollapsed ? '▸' : '▾'} ${group.title}`}
                                    </span>
                                </span>
                                <span className='cvat-qc-track-group-count'>{group.issues.length}</span>
                            </div>
                            {!isCollapsed && (
                                <div className='cvat-qc-track-group-body'>
                                    {group.issues.map(renderIssueCard)}
                                </div>
                            )}
                        </div>
                    );
                }) : displayedIssues.map(renderIssueCard)}

                {showGroundTruth && frameConflicts.map((frameConflict: QualityConflict) => (
                    <div
                        key={frameConflict.id}
                        id={`cvat-objects-sidebar-conflict-item-${frameConflict.id}`}
                        className={[
                            frameConflict.severity === ConflictSeverity.WARNING ?
                                'cvat-objects-sidebar-warning-item' : 'cvat-objects-sidebar-conflict-item',
                            frameConflict.id === highlightedConflict?.id ? 'cvat-objects-sidebar-item-active' : '',
                        ].filter(Boolean).join(' ')}
                        onMouseEnter={() => {
                            if (ready && activeControl === ActiveControl.CURSOR) dispatch(highlightConflict(frameConflict));
                        }}
                        onMouseLeave={() => {
                            if (ready && activeControl === ActiveControl.CURSOR) dispatch(highlightConflict(null));
                        }}
                    >
                        <Text strong style={{ display: 'block', fontSize: 12 }}>
                            {`#${frameConflict.id} · ${frameConflict.severity === ConflictSeverity.WARNING ? 'Cảnh báo' : 'Xung đột'}`}
                        </Text>
                        <Text style={{ fontSize: 12 }}>{frameConflict.description}</Text>
                    </div>
                ))}
            </div>

            <Drawer
                open={automationDrawerOpen}
                onClose={() => setAutomationDrawerOpen(false)}
                title='Công cụ & Lỗi tự động đã bác bỏ'
                width={420}
            >
                {showAutomationMenu && (
                    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
                        <QcAutomationPanel
                            active={automationDrawerOpen}
                            jobId={jobID}
                            taskId={(jobInstance as any)?.taskId ?? null}
                            pipelineStep={pipelineStep}
                            canExecuteTools={canExecuteTools}
                            canManageIntegrations={canManageIntegrations}
                            compact
                            onRunAutoCheck={stepPermissions.canAutoCheck ? handleAutoCheckJob : undefined}
                            onRunPreQcIngest={pipelineStep === 'pre_qc' && stepPermissions.canReleasePreQc ? handlePreQcIngest : undefined}
                            onReleasePreQc={pipelineStep === 'pre_qc' && stepPermissions.canReleasePreQc ?
                                () => { void handleAdvance('Giao Gán nhãn'); } : undefined}
                            onExecuteCustomTool={handleExecuteCustomTool}
                            onOpenThresholds={canConfigureThresholds ? () => { void openThresholdsModal(); } : undefined}
                            extraFooter={issues.length > 0 && userRole === 'dept_head' && pipelineStep !== 'completed' ? (
                                <Button
                                    size='small'
                                    danger
                                    loading={bulkBusy}
                                    onClick={() => Modal.confirm({
                                        title: `Xóa toàn bộ ${issues.length} lỗi?`,
                                        okText: 'Xóa tất cả',
                                        cancelText: 'Hủy',
                                        okButtonProps: { danger: true },
                                        onOk: () => handleClearAll(),
                                    })}
                                >
                                    {`Xóa tất cả lỗi (${issues.length})`}
                                </Button>
                            ) : undefined}
                        />
                        <QcDismissedFpDrawer
                            issues={dismissedPrelabelFpIssues}
                            expanded={auditFpExpanded}
                            onToggleExpanded={() => setAuditFpExpanded((p) => !p)}
                            states={states}
                            issueCategoriesMap={issueCategoriesMap}
                            selectedIssueId={selectedIssueId}
                            fetchingIssueId={fetchingIssueId}
                            canResolve={canResolve}
                            canReopenFp={Boolean(canReopenDismissedFp && pipelineStep === 'l1_qc')}
                            findBoundState={findIssueCuboidState}
                            describeScope={describeIssueScope}
                            onSelectIssue={(fpIssue) => {
                                setAutomationDrawerOpen(false);
                                selectAndFocusIssue(fpIssue, false);
                            }}
                            onReopenToQc={handleReopenResolvedIssue}
                        />
                    </div>
                )}
            </Drawer>

            <QcCreateDefectModal
                open={createDefectModalOpen}
                mode={createDefectModalMode}
                editingIssue={editingIssue}
                taskId={jobInstance?.taskId ?? null}
                userRole={userRole}
                frame={frame}
                states={states}
                activatedStateID={activatedStateID}
                issues={issues}
                taxonomy={taxonomy}
                availableLabels={availableLabels}
                submitting={creatingDefect}
                onSubmit={onSubmitCreateDefect}
                onCancel={() => {
                    setCreateDefectModalOpen(false);
                    setEditingIssue(null);
                }}
            />

            <QcRulingModal
                open={rulingModalTarget !== null}
                submitting={submittingRuling}
                issueId={rulingModalTarget?.issueId ?? null}
                issueTitle={rulingModalTarget?.issueTitle ?? ''}
                currentLabelName={rulingModalTarget?.currentLabelName}
                hasBoundCuboid={rulingModalTarget?.hasBoundCuboid ?? true}
                canReturnJobNow={stepPermissions.canReturnToAnnotator && pipelineStep !== 'annotator' && canRequestAnnotatorRework}
                availableLabels={availableLabels}
                showRootCause={!isAnnotator}
                initialRootCause={!isAnnotator && rulingModalTarget ?
                    (issueCategoriesMap?.[String(rulingModalTarget.issueId)]?.root_cause || '') : ''}
                needsNewPrecedent={Boolean(
                    rulingModalTarget &&
                    issueCategoriesMap?.[String(rulingModalTarget.issueId)]?.precedent_match_status === 'unmatched_escalated',
                )}
                onSubmit={handleSubmitRuling}
                onCancel={() => setRulingModalTarget(null)}
            />

            <Modal
                open={rejectionModalOpen}
                title={rejectionAction === 'return_to_annotator' ? 'Trả Job về làm lại (Gán nhãn)' : 'Trả Job về làm lại'}
                okText='Trả làm lại'
                cancelText='Hủy'
                okButtonProps={{ danger: true, loading: workflowBusy }}
                cancelButtonProps={{ disabled: workflowBusy }}
                onOk={handleReject}
                onCancel={() => {
                    setRejectionModalOpen(false);
                    setRejectionReason('');
                }}
            >
                <Input.TextArea
                    rows={4}
                    placeholder='Lý do trả sửa lại...'
                    value={rejectionReason}
                    onChange={(e) => setRejectionReason(e.target.value)}
                />
            </Modal>

            <QcRosterModal
                open={rosterModalOpen}
                saving={rosterSaving}
                rosterData={rosterData}
                rosterDraft={rosterDraft}
                onChangeDraft={setRosterDraft}
                onSave={handleSaveRoster}
                onCancel={() => setRosterModalOpen(false)}
            />

            <QcOutcomesModal
                jobID={jobID}
                open={outcomesModalOpen}
                canCaptureBaseline={Boolean(canReviewWorkspace && (pipelineStep === 'pre_qc' || pipelineStep === 'annotator'))}
                onClose={() => setOutcomesModalOpen(false)}
                onJumpToIssue={(targetIssueId, targetFrame) => {
                    const found = issues.find((iss) => iss.id === targetIssueId);
                    if (found) selectAndFocusIssue(found, false);
                    else if (frame !== targetFrame) dispatch(changeFrameAsync(targetFrame) as any);
                }}
            />

            <QcThresholdsModal
                open={thresholdsModalOpen}
                loading={thresholdsLoading}
                saving={thresholdsSaving}
                l1Configurable={l1Configurable}
                annotatorRatePct={annotatorRatePct}
                parsedDraftRoundPcts={parsedDraftRoundPcts}
                scheduleInput={thresholdScheduleInput}
                parsedL2DraftRoundPcts={parsedL2DraftRoundPcts}
                l2ScheduleInput={l2ThresholdScheduleInput}
                l2JobSamplePct={l2JobSamplePct}
                deptHeadRatePct={deptHeadRatePct}
                policyDraft={thresholdPolicyDraft}
                applyToTask={applyThresholdsToTask}
                onChangeAnnotatorRatePct={(v) => {
                    const num = Number(v);
                    if (Number.isFinite(num) && num >= 0) setAnnotatorRatePct(Math.min(100, Math.max(0, Math.round(num * 100) / 100)));
                }}
                onUpdateSingleRoundPct={updateSingleRoundPct}
                onChangeScheduleInput={setThresholdScheduleInput}
                onUpdateSingleL2RoundPct={updateSingleL2RoundPct}
                onChangeL2ScheduleInput={setL2ThresholdScheduleInput}
                onChangeL2JobSamplePct={(v) => {
                    const num = Number(v);
                    if (Number.isFinite(num) && num >= 0) setL2JobSamplePct(Math.min(100, Math.max(0, Math.round(num))));
                }}
                onChangeDeptHeadRatePct={(v) => {
                    const num = Number(v);
                    if (Number.isFinite(num) && num >= 0) setDeptHeadRatePct(Math.min(100, Math.max(0, Math.round(num * 100) / 100)));
                }}
                onChangePolicyDraft={setThresholdPolicyDraft}
                onToggleApplyToTask={setApplyThresholdsToTask}
                onSave={() => { void handleSaveThresholds(); }}
                onCancel={() => setThresholdsModalOpen(false)}
            />
        </div>
    );
}

export default function IssuesListQCComponent({ UpstreamIssuesList }: IssuesListQCProps): JSX.Element {
    const is3D = useSelector(
        (state: CombinedState) => state.annotation.job.instance?.dimension === DimensionType.DIMENSION_3D,
    );
    if (!is3D) {
        return <UpstreamIssuesList />;
    }
    return <IssuesList3DComponent />;
}
