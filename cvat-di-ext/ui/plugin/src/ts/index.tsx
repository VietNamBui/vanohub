// Copyright (C) CVAT.ai Corporation
//
// SPDX-License-Identifier: MIT

import './plugin-styles.scss';
import React from 'react';
import { AnyAction } from 'redux';
import Axios from 'axios';
import Button from 'antd/lib/button';
import Input from 'antd/lib/input';
import Modal from 'antd/lib/modal';
import message from 'antd/lib/message';
import notification from 'antd/lib/notification';
import { MenuProps } from 'antd/lib/menu';

import { APIWrapperEnterOptions, ComponentBuilder, PluginEntryPoint } from 'components/plugins-entrypoint';
import { DimensionType, Job, JobStage } from 'cvat-core-wrapper';
import { CombinedState, Workspace } from 'reducers';
import createRootReducer from 'reducers/root-reducer';
import { AnnotationActionTypes } from 'actions/annotation-actions';
import { BoundariesActionTypes } from 'actions/boundaries-actions';
import { jobsActions } from 'actions/jobs-actions';
import { rebindDetached3DIssuesAfterSave } from './utils/issue-track';
import { plainTitleForIssue } from './utils/issue-taxonomy';
import {
    ADD_OPTIMISTIC_3D_ISSUE,
    REMOVE_OPTIMISTIC_3D_ISSUE,
    SET_REVIEW_ISSUES,
} from './review-qc-actions';
import IssueMarkers3D from './issue-markers-3d';
import DefectContextMenu3D from './defect-context-menu-3d';
import ReviewWorkspace3DComponent from './review-workspace-3d';
import IssuesListQCComponent from './issues-list-qc';
import TaskQcDashboard, { getCachedTaskJobQcRow, isJobSummaryRowComplete } from './task-qc-dashboard';
import JobQcStatusBadge, { JobPipelineHeaderStatus } from './job-qc-status-badge';
import HeaderQcNavItem from './header-qc-nav-item';
import ExecutiveQcDashboard from './executive-qc-dashboard';
import QuickIssueLoggerHost from './quick-issue-logger-host';
import Review3dDiHost from './review-3d-di-host';
import { triggerOpenQuickLogger } from './utils/quick-issue-logger-core';
import { hasPluginPath } from './utils/plugin-di';
import {
    buildAllowedJobQcMenuActions,
    sanitizeUserFacingText,
} from './sidebar/qc-types';
import { Route } from 'react-router';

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
        if (typeof window !== 'undefined') {
            delete (window as any).__cvat3DQcJobContext;
            window.dispatchEvent(new CustomEvent('cvat-ext:job-context-updated'));
        }
    }, [jobInstance?.id]);

    if (!is3D) {
        return null;
    }

    return (
        <>
            <JobPipelineHeaderStatus job={jobInstance} />
            <IssueMarkers3D />
            <DefectContextMenu3D />
        </>
    );
}

const builder: ComponentBuilder = ({
    dispatch,
    actionCreators,
    core,
    store,
}) => {
    const pluginName = 'CVAT 3D QC & Issue Gate Extension';

    const refreshCurrentJobIssues = async (): Promise<void> => {
        const st = store.getState();
        const activeJob = st.annotation?.job?.instance as Job | undefined;
        if (!activeJob || typeof activeJob.issues !== 'function') return;
        try {
            const refreshed = await activeJob.issues();
            const currentFrame = st.annotation?.player?.frame?.number ?? 0;
            store.dispatch({
                type: SET_REVIEW_ISSUES,
                payload: { issues: refreshed, frame: currentFrame },
            });
        } catch {
            // Non-blocking refresh
        }
    };

    // 1. Global Axios response error interceptor for Blocking-Issues & Lot-Rejection Modals
    const interceptorId = Axios.interceptors.response.use(
        undefined,
        (error) => {
            const respData = error?.response?.data;
            const gateData = respData?.issue_gate;
            const blockingList = gateData?.blocking_issues || gateData?.blocking;
            if (gateData && Array.isArray(blockingList) && blockingList.length > 0) {
                refreshCurrentJobIssues();
                const targetTaskId = gateData.task_id;
                const targetJobId = gateData.job_id;
                const targetPath = `/tasks/${targetTaskId}/jobs/${targetJobId}`;
                const isSubmission = gateData.gate === 'submission';
                const modal = Modal.warning({
                    title: isSubmission ?
                        'Còn lỗi mở chưa sửa' :
                        'Còn lỗi chưa xác minh',
                    okText: 'Đóng',
                    width: 540,
                    className: 'cvat-issue-gate-blocking-modal',
                    content: (
                        <div>
                            {blockingList.map((item: {
                                id: number;
                                frame: number;
                                code: string | null;
                                reason: string;
                            }) => {
                                const title = plainTitleForIssue({
                                    code: item.code || 'E5',
                                    categoryCode: item.code || 'E5',
                                    defectTitle: item.code || 'Lỗi',
                                });
                                return (
                                    <div
                                        key={item.id}
                                        style={{
                                            display: 'flex',
                                            justifyContent: 'space-between',
                                            alignItems: 'center',
                                            padding: '5px 0',
                                            borderBottom: '1px solid #f0f0f0',
                                        }}
                                    >
                                        <span>
                                            <strong>{`#${item.id}`}</strong>
                                            {` · ${title} (${item.reason})`}
                                        </span>
                                        <Button
                                            size='small'
                                            type='link'
                                            onClick={() => {
                                                if (window.location.pathname === targetPath) {
                                                    store.dispatch(actionCreators.changeFrameAsync(item.frame) as any);
                                                    window.dispatchEvent(new CustomEvent('cvat-ext:focus-issue', {
                                                        detail: { issueId: item.id, frame: item.frame },
                                                    }));
                                                } else if (targetTaskId && targetJobId) {
                                                    const ws = isSubmission ? 'Standard 3D' : 'Review';
                                                    window.history.pushState(
                                                        {},
                                                        '',
                                                        `${targetPath}?frame=${item.frame}&defaultWorkspace=${encodeURIComponent(ws)}`,
                                                    );
                                                    window.dispatchEvent(new PopStateEvent('popstate', { state: {} }));
                                                }
                                                modal.destroy();
                                            }}
                                        >
                                            {`Kiểm tra từ F${item.frame}`}
                                        </Button>
                                    </div>
                                );
                            })}
                        </div>
                    ),
                });
            } else if (respData?.code === 'rubber_stamp_blocked') {
                Modal.warning({
                    title: 'Chưa sửa hộp 3D',
                    okText: 'Đã hiểu',
                    width: 480,
                    content: respData.detail || (
                        'Hộp/track chưa đổi so với mốc chuẩn. Hãy sửa nhãn 3D hoặc gửi Khiếu nại.'
                    ),
                });
            } else if (respData?.qc_sampling) {
                const sampling = respData.qc_sampling;
                const nonField = Array.isArray(respData.non_field_errors) ? respData.non_field_errors[0] : '';
                Modal.warning({
                    title: sampling.lot_rejected ?
                        'Mẫu kiểm tra không đạt' :
                        'Chưa kiểm tra đủ mẫu',
                    okText: 'Đã hiểu',
                    width: 480,
                    content: nonField || (
                        `Đã kiểm tra ${sampling.inspected_frames}/${sampling.required_frames} frame bắt buộc.`
                    ),
                });
            }
            return Promise.reject(error);
        },
    );

    // 2. Core SDK PluginRegistry hooks for telemetry flush & detached 3D track rebinding
    //    (1-frame Edit-to-Rework auto-resolve is intentionally omitted so annotators must
    //    explicitly confirm they checked and fixed the ENTIRE track.)
    const ensureJobFramesMeta = async function (this: Job): Promise<void> {
        if (typeof this?.id === 'number') {
            await core.frames.getMeta('job', this.id);
        }
    };

    const promptRejectionReasonModal = (title: string): Promise<string | null> => (
        new Promise((resolve) => {
            let reasonDraft = '';
            Modal.confirm({
                title,
                width: 460,
                okText: 'Trả làm lại',
                okButtonProps: { danger: true },
                cancelText: 'Hủy',
                content: (
                    <div style={{ marginTop: 8 }}>
                        <div style={{ marginBottom: 6, fontSize: 12, color: '#595959' }}>
                            Lý do trả lại:
                        </div>
                        <Input.TextArea
                            rows={3}
                            autoFocus
                            placeholder='Nội dung cần sửa...'
                            onChange={(e) => {
                                reasonDraft = e.target.value;
                            }}
                        />
                    </div>
                ),
                onOk: () => {
                    const trimmed = reasonDraft.trim();
                    if (!trimmed) {
                        message.error('Vui lòng nhập lý do trả lại.');
                        return Promise.reject(new Error('Reason required'));
                    }
                    resolve(trimmed);
                    return Promise.resolve();
                },
                onCancel: () => {
                    resolve(null);
                },
            });
        })
    );

    const extractApiErrorText = (err: any): string => {
        const data = err?.response?.data;
        let raw = 'Chuyển bước QC thất bại';
        if (typeof data === 'string' && data.trim()) {
            raw = data.trim();
        } else if (Array.isArray(data) && data.length > 0) {
            raw = String(data[0]);
        } else if (data && typeof data === 'object') {
            if (typeof data.detail === 'string') {
                raw = data.detail;
            } else if (Array.isArray(data.non_field_errors) && data.non_field_errors.length > 0) {
                raw = String(data.non_field_errors[0]);
            } else {
                const firstVal = Object.values(data)[0];
                if (Array.isArray(firstVal) && firstVal.length > 0) raw = String(firstVal[0]);
                else if (typeof firstVal === 'string') raw = firstVal;
            }
        } else if (err instanceof Error && err.message) {
            raw = err.message;
        }
        return sanitizeUserFacingText(raw) || 'Chuyển bước QC thất bại';
    };

    const executeQcStageTransition = async (
        jobObj: Job,
        action: string,
        reason?: string,
    ): Promise<Job> => {
        const body: Record<string, string> = { action };
        if (reason) body.reason = reason;
        const resp: any = await core.server.request(
            `${core.config.backendAPI}/jobs/${jobObj.id}/qc-stage-transition`,
            {
                method: 'POST',
                data: JSON.stringify(body),
                headers: { 'Content-Type': 'application/json' },
            },
        );
        if (Array.isArray(resp?.data?.warnings) && resp.data.warnings.length > 0) {
            message.warning(String(resp.data.warnings[0]), 5);
        }
        const fetched = await core.jobs.get({ jobID: jobObj.id });
        const freshJob: Job = Array.isArray(fetched) && fetched[0] ? fetched[0] : jobObj;
        const nextAssigneeId = resp?.data?.assignee_id;
        if (typeof (jobObj as any).reinit === 'function') {
            (jobObj as any).reinit({
                ...(resp?.data || {}),
                assignee: nextAssigneeId ?
                    (freshJob?.assignee?.id === nextAssigneeId ? freshJob.assignee : (jobObj.assignee?.id === nextAssigneeId ? jobObj.assignee : undefined)) :
                    null,
                labels: [],
            });
            store.dispatch(jobsActions.updateJobSuccess(jobObj));
        } else {
            store.dispatch(jobsActions.updateJobSuccess(freshJob));
        }
        window.dispatchEvent(new CustomEvent('cvat-ext:qc-job-transitioned', {
            detail: { jobId: jobObj.id, taskId: jobObj.taskId },
        }));
        return typeof (jobObj as any).reinit === 'function' ? jobObj : freshJob;
    };

    const runMenuQcTransition = async (
        jobObj: Job,
        action: string,
        label: string,
        needsReason = false,
    ): Promise<void> => {
        let reason: string | undefined;
        if (needsReason) {
            const entered = await promptRejectionReasonModal(`${label} — Job #${jobObj.id}`);
            if (!entered) return;
            reason = entered;
        }
        try {
            await executeQcStageTransition(jobObj, action, reason);
            message.success(`Job #${jobObj.id}: ${label}`);
        } catch (err: any) {
            const respData = err?.response?.data;
            if (!respData?.issue_gate && !respData?.qc_sampling) {
                notification.error({
                    message: `Không thể cập nhật Job #${jobObj.id}`,
                    description: extractApiErrorText(err),
                });
            }
        }
    };

    const Job3DQcMenuItem = ({
        targetProps,
    }: {
        key?: React.Key;
        targetProps?: { jobInstance?: Job };
    }): NonNullable<MenuProps['items']>[0] | null => {
        const jobObj = targetProps?.jobInstance;
        if (!jobObj || jobObj.dimension !== DimensionType.DIMENSION_3D) {
            return null;
        }
        const currentUserId = (store.getState() as CombinedState)?.auth?.user?.id as number | undefined;
        const row = getCachedTaskJobQcRow(jobObj.taskId, jobObj.id, currentUserId ?? null);
        if (!row || !row.user_role) {
            return null;
        }
        const activeIssuesCount = (row.counts.open_issues || 0) +
            (row.counts.addressed || 0) +
            (row.counts.escalations || 0) +
            (row.counts.disputes || 0);
        const allowedActions = buildAllowedJobQcMenuActions(
            row.user_role,
            row.pipeline_step,
            row.work_state,
            {
                reworkCount: row.rework_count ?? (row.review_round > 1 ? 1 : 0),
                maxReworkCount: row.max_rework_count ?? 1,
                isJobComplete: isJobSummaryRowComplete(row),
                hasOpenIssues: activeIssuesCount > 0,
            },
        );
        if (allowedActions.length === 0) {
            return null;
        }
        const children: NonNullable<MenuProps['items']> = allowedActions.map((item) => ({
            key: `qc-3d:${item.key}:${jobObj.id}`,
            label: item.label,
            onClick: () => {
                void runMenuQcTransition(jobObj, item.action, item.label, Boolean(item.needsReason));
            },
        }));

        return {
            key: `qc-3d-pipeline:${jobObj.id}`,
            label: 'Quy trình QC',
            children,
        };
    };

    core.plugins.register({
        name: pluginName,
        description: 'Flushes telemetry before job transitions and rebinds redrawn 3D tracks on save',
        cvat: {
            classes: {
                Job: {
                    prototype: {
                        save: {
                            async enter(
                                this: Job,
                                _plugin: unknown,
                                fields: Record<string, any> = {},
                            ): Promise<APIWrapperEnterOptions | void> {
                                if (fields && ('stage' in fields || 'state' in fields)) {
                                    try {
                                        await core.logger.save();
                                    } catch {
                                        // Best-effort telemetry flush before server gate evaluation
                                    }
                                }

                                if (this?.dimension === DimensionType.DIMENSION_3D && fields) {
                                    const oldStage = String(this.stage || '');
                                    const oldState = String(this.state || '');
                                    const newStage = fields.stage !== undefined ? String(fields.stage) : oldStage;
                                    const newState = fields.state !== undefined ? String(fields.state) : (
                                        newStage !== oldStage ? 'new' : oldState
                                    );
                                    const stageChanged = newStage !== oldStage;
                                    const startingWork = !stageChanged && oldState !== 'in progress' && newState === 'in progress';
                                    const completingJob = newState === 'completed' && oldState !== 'completed';
                                    const rejectingJob = newState === 'rejected' && oldState !== 'rejected';

                                    if (stageChanged || startingWork || completingJob || rejectingJob) {
                                        let qcAction: string | null = null;
                                        let needsReason = false;

                                        if (startingWork) {
                                            qcAction = 'start_work';
                                        } else if (!stageChanged && completingJob) {
                                            qcAction = oldStage === 'acceptance' ? 'accept_final' : 'advance';
                                        } else if (
                                            (oldStage === 'annotation' && newStage === 'validation') ||
                                            (oldStage === 'validation' && (newStage === 'l2_qc' || newStage === 'acceptance')) ||
                                            (oldStage === 'l2_qc' && newStage === 'acceptance')
                                        ) {
                                            qcAction = 'advance';
                                        } else if (
                                            (oldStage === 'acceptance' || oldStage === 'l2_qc') &&
                                            newStage === 'annotation'
                                        ) {
                                            qcAction = 'return_to_annotator';
                                            needsReason = true;
                                        } else if (
                                            rejectingJob ||
                                            (oldStage === 'acceptance' && newStage === 'l2_qc') ||
                                            (oldStage === 'l2_qc' && newStage === 'validation') ||
                                            (oldStage === 'validation' && newStage === 'annotation')
                                        ) {
                                            qcAction = 'reject';
                                            needsReason = true;
                                        } else {
                                            throw new Error('Chuyển bước theo đúng thứ tự quy trình.');
                                        }

                                        let reason: string | undefined;
                                        if (needsReason) {
                                            const entered = await promptRejectionReasonModal(
                                                `Trả lại Job #${this.id} (${qcAction === 'return_to_annotator' ? 'về Gán nhãn' : 'về bước trước'})`,
                                            );
                                            if (!entered) {
                                                return { preventMethodCallWithReturn: this };
                                            }
                                            reason = entered;
                                        }

                                        try {
                                            const freshJob = await executeQcStageTransition(this, qcAction, reason);
                                            return { preventMethodCallWithReturn: freshJob };
                                        } catch (err: any) {
                                            throw new Error(extractApiErrorText(err));
                                        }
                                    }
                                }
                                return undefined;
                            },
                        },
                        frames: {
                            get: {
                                enter: ensureJobFramesMeta,
                            },
                        },
                        annotations: {
                            get: {
                                enter: ensureJobFramesMeta,
                            },
                            clear: {
                                enter: ensureJobFramesMeta,
                            },
                            statistics: {
                                enter: ensureJobFramesMeta,
                            },
                            search: {
                                enter: ensureJobFramesMeta,
                            },
                            save: {
                                async leave(
                                    this: Job,
                                    _plugin: unknown,
                                    result: unknown,
                                ): Promise<unknown> {
                                    if (this?.dimension === DimensionType.DIMENSION_3D) {
                                        const currentState = store.getState();
                                        const { issues } = currentState.review;
                                        await rebindDetached3DIssuesAfterSave(this, issues);
                                    }
                                    return result;
                                },
                            },
                        },
                    },
                },
            },
        },
    });

    // 3. Composable root-reducer post-processor chain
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

    const review3DWorkspaceEnhancer: ReducerPostProcessor = (nextState, action) => {
        if (
            action.type === AnnotationActionTypes.GET_JOB_SUCCESS ||
            action.type === BoundariesActionTypes.RESET_AFTER_ERROR
        ) {
            const job = action.payload?.job;
            const initialWorkspace = action.payload?.queryParameters?.initialWorkspace;
            if (job?.dimension === DimensionType.DIMENSION_3D) {
                let targetWorkspace: Workspace | null = null;
                if (initialWorkspace && [Workspace.STANDARD3D, Workspace.REVIEW].includes(initialWorkspace)) {
                    targetWorkspace = initialWorkspace;
                } else if (
                    job.stage === JobStage.VALIDATION ||
                    String(job.stage) === 'l2_qc' ||
                    job.stage === JobStage.ACCEPTANCE
                ) {
                    targetWorkspace = Workspace.REVIEW;
                } else {
                    targetWorkspace = Workspace.STANDARD3D;
                }
                const nextWorkspace = targetWorkspace && nextState.annotation.workspace !== targetWorkspace ?
                    targetWorkspace : nextState.annotation.workspace;
                return {
                    ...nextState,
                    annotation: {
                        ...nextState.annotation,
                        workspace: nextWorkspace,
                        appearanceCollapsed: nextWorkspace === Workspace.REVIEW ?
                            true : nextState.annotation.appearanceCollapsed,
                    },
                    review: {
                        ...nextState.review,
                        issuesHidden: false,
                        issuesResolvedHidden: true,
                    },
                };
            }
        }
        if (action.type === AnnotationActionTypes.CHANGE_WORKSPACE) {
            if (action.payload?.workspace === Workspace.REVIEW) {
                return {
                    ...nextState,
                    annotation: {
                        ...nextState.annotation,
                        appearanceCollapsed: true,
                    },
                    review: {
                        ...nextState.review,
                        issuesHidden: false,
                    },
                };
            }
        }
        return nextState;
    };
    composableStore.__cvatReducerEnhancers.add(review3DWorkspaceEnhancer);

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
        label: 'Ghi lỗi / Yêu cầu làm rõ (QC)',
        onClick: () => {
            triggerOpenQuickLogger();
        },
    });
    const shouldRenderQuickIssueMenu = (props?: object): boolean => {
        const jobInst = (props as { jobInstance?: Job } | undefined)?.jobInstance;
        return jobInst?.mediaType !== 'audio';
    };

    // 4. Register UI component slots & overrides (path-guarded so plugin never crashes on stock cvat-base)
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
    safeAddUIComponent(
        'taskPage.jobList.items',
        TaskQcDashboard,
    );
    safeAddUIComponent(
        'jobItem.items',
        JobQcStatusBadge,
        {
            shouldBeRendered: (props?: { job?: Job }) => (
                props?.job?.dimension === DimensionType.DIMENSION_3D
            ),
        },
    );
    safeAddUIComponent(
        'header.navigation.items',
        HeaderQcNavItem,
        {
            weight: 20,
            shouldBeRendered: () => true,
        },
    );
    const renderExecutiveDashboard = (): JSX.Element => (
        <Route
            exact
            path='/qc-dashboard'
            key='qc-dashboard'
            component={ExecutiveQcDashboard}
        />
    );
    safeAddUIComponent(
        'router',
        renderExecutiveDashboard,
        {
            // The app also mounts plugin routes for logged-out visitors, so only register the
            // dashboard for an authenticated, verified user; others fall through to /auth/login.
            shouldBeRendered: (props?: { user?: { id?: number; isVerified?: boolean } | null }) => (
                Boolean(props?.user?.id && props.user.isVerified)
            ),
        },
    );
    safeAddUIComponent(
        'jobActions.items',
        Job3DQcMenuItem as unknown as React.ComponentType<any>,
        {
            weight: 95,
            shouldBeRendered: (props?: { jobInstance?: Job }) => (
                props?.jobInstance?.dimension === DimensionType.DIMENSION_3D
            ),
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
            Axios.interceptors.response.eject(interceptorId);
            cleanupRegistrations.forEach((fn) => fn());
            composableStore.__cvatReducerEnhancers?.delete(review3DWorkspaceEnhancer);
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
