// Copyright (C) CVAT.ai Corporation
//
// SPDX-License-Identifier: MIT

import { getCore } from 'cvat-core-wrapper';
import { QcRoleType } from './issue-taxonomy';

export type CustomToolType = 'qa' | 'prelabel' | 'both';
export type IntegrationScope = 'global' | 'task';

export type StageWebhookEvent =
    | 'stage.released'
    | 'stage.submitted'
    | 'stage.approved'
    | 'stage.rejected'
    | 'stage.returned'
    | 'stage.escalated'
    | 'stage.completed'
    | 'stage.*';

export const STAGE_WEBHOOK_EVENT_OPTIONS: ReadonlyArray<{
    value: StageWebhookEvent;
    label: string;
}> = [
    { value: 'stage.released', label: 'Tiền QC → Annotator (Phát hành)' },
    { value: 'stage.submitted', label: 'Annotator → QC Lv1 (Nộp bài)' },
    { value: 'stage.approved', label: 'Duyệt bước QC (QC Lv1 → QC Lv2 → PM)' },
    { value: 'stage.rejected', label: 'Từ chối bước (Trả về 1 cấp)' },
    { value: 'stage.returned', label: 'Trả thẳng về Annotator' },
    { value: 'stage.escalated', label: 'Chuyển cấp lên QC Lv2' },
    { value: 'stage.completed', label: 'Nghiệm thu cuối (Hoàn thành)' },
];

export interface CustomToolConfig {
    id: string;
    name: string;
    slug: string;
    description: string;
    tool_type: CustomToolType;
    endpoint_url: string;
    scope: IntegrationScope;
    task_ids: number[];
    timeout_sec: number;
    replace_annotations: boolean;
    capture_s0: boolean;
    enabled: boolean;
    task_disabled: boolean;
    effective_enabled: boolean;
    has_secret: boolean;
    has_bearer_token: boolean;
    headers: Record<string, string>;
    created_by?: string | null;
    updated_at?: string | null;
    last_run_at?: string | null;
    last_run_status?: string | null;
    last_run_summary?: string | null;
}

export interface WebhookConfig {
    id: string;
    name: string;
    target_url: string;
    events: StageWebhookEvent[];
    scope: IntegrationScope;
    task_ids: number[];
    timeout_sec: number;
    enabled: boolean;
    task_disabled: boolean;
    effective_enabled: boolean;
    has_secret: boolean;
    headers: Record<string, string>;
    created_by?: string | null;
    updated_at?: string | null;
    last_delivered_at?: string | null;
    last_status_code?: number | null;
    last_error?: string | null;
    delivery_count: number;
}

export interface TaskIntegrationOverrides {
    disabled_tool_ids: string[];
    disabled_webhook_ids: string[];
}

export interface QcIntegrationsPayload {
    task_id: number | null;
    user_role?: QcRoleType | null;
    can_execute_tools: boolean;
    can_manage_integrations: boolean;
    tools: CustomToolConfig[];
    webhooks: WebhookConfig[];
    task_overrides: TaskIntegrationOverrides;
    available_events: StageWebhookEvent[];
}

export interface CustomToolUpsertInput {
    id?: string;
    name: string;
    slug?: string;
    description?: string;
    tool_type: CustomToolType;
    endpoint_url: string;
    scope: IntegrationScope;
    task_ids?: number[];
    timeout_sec?: number;
    replace_annotations?: boolean;
    capture_s0?: boolean;
    enabled?: boolean;
    secret?: string;
    clear_secret?: boolean;
    bearer_token?: string;
    clear_bearer_token?: boolean;
    headers?: Record<string, string>;
}

export interface WebhookUpsertInput {
    id?: string;
    name: string;
    target_url: string;
    events?: StageWebhookEvent[];
    scope: IntegrationScope;
    task_ids?: number[];
    timeout_sec?: number;
    enabled?: boolean;
    secret?: string;
    clear_secret?: boolean;
    headers?: Record<string, string>;
}

export interface CustomToolRunResult {
    status: 'completed' | 'accepted' | 'failed';
    run_id: string;
    job_id: number;
    tool_id: string;
    tool_slug: string;
    tool_type?: CustomToolType;
    imported_tracks?: number;
    imported_shapes?: number;
    s0_captured?: boolean;
    findings_count?: number;
    created_count?: number;
    reopened_count?: number;
    resolved_count?: number;
    gate_status?: 'PASS' | 'REWORK' | 'PIPELINE_HOLD';
    pipeline_hold_reasons?: string[];
    callback_url?: string;
    duration_ms?: number;
    error?: string;
}

export interface WebhookPingResult {
    ok: boolean;
    webhook_id: string;
    event: string;
    status_code: number | null;
    duration_ms: number;
    error: string | null;
}

export async function fetchQcIntegrations(
    jobID?: number,
    options?: { taskId?: number | null; includeAll?: boolean },
): Promise<QcIntegrationsPayload | null> {
    const core = getCore();
    const params: Record<string, any> = {};
    if (typeof jobID === 'number' && jobID > 0) {
        params.job_id = jobID;
    }
    if (typeof options?.taskId === 'number' && options.taskId > 0) {
        params.task_id = options.taskId;
    }
    if (options?.includeAll) {
        params.all = '1';
    }
    try {
        const response = await core.server.request(
            `${core.config.backendAPI}/server/qc-integrations`,
            {
                method: 'GET',
                params,
            },
        ) as { data: QcIntegrationsPayload };
        return response?.data ?? null;
    } catch {
        return null;
    }
}

export async function saveCustomToolConfig(
    tool: CustomToolUpsertInput,
    ctx?: { jobId?: number; taskId?: number | null },
): Promise<{ tool: CustomToolConfig } & QcIntegrationsPayload> {
    const core = getCore();
    const params: Record<string, any> = {};
    if (typeof ctx?.jobId === 'number' && ctx.jobId > 0) {
        params.job_id = ctx.jobId;
    }
    if (typeof ctx?.taskId === 'number' && ctx.taskId > 0) {
        params.task_id = ctx.taskId;
    }
    const response = await core.server.request(
        `${core.config.backendAPI}/server/qc-integrations`,
        {
            method: 'POST',
            params,
            data: {
                kind: 'tool',
                job_id: ctx?.jobId,
                task_id: ctx?.taskId ?? undefined,
                tool,
            },
        },
    ) as { data: { tool: CustomToolConfig } & QcIntegrationsPayload };
    return response.data;
}

export async function deleteCustomToolConfig(
    toolId: string,
    ctx?: { jobId?: number; taskId?: number | null },
): Promise<{ deleted: boolean } & QcIntegrationsPayload> {
    const core = getCore();
    const params: Record<string, any> = {
        kind: 'tool',
        id: toolId,
    };
    if (typeof ctx?.jobId === 'number' && ctx.jobId > 0) {
        params.job_id = ctx.jobId;
    }
    if (typeof ctx?.taskId === 'number' && ctx.taskId > 0) {
        params.task_id = ctx.taskId;
    }
    const response = await core.server.request(
        `${core.config.backendAPI}/server/qc-integrations`,
        {
            method: 'DELETE',
            params,
        },
    ) as { data: { deleted: boolean } & QcIntegrationsPayload };
    return response.data;
}

export async function saveWebhookConfig(
    webhook: WebhookUpsertInput,
    ctx?: { jobId?: number; taskId?: number | null },
): Promise<{ webhook: WebhookConfig } & QcIntegrationsPayload> {
    const core = getCore();
    const params: Record<string, any> = {};
    if (typeof ctx?.jobId === 'number' && ctx.jobId > 0) {
        params.job_id = ctx.jobId;
    }
    if (typeof ctx?.taskId === 'number' && ctx.taskId > 0) {
        params.task_id = ctx.taskId;
    }
    const response = await core.server.request(
        `${core.config.backendAPI}/server/qc-integrations`,
        {
            method: 'POST',
            params,
            data: {
                kind: 'webhook',
                job_id: ctx?.jobId,
                task_id: ctx?.taskId ?? undefined,
                webhook,
            },
        },
    ) as { data: { webhook: WebhookConfig } & QcIntegrationsPayload };
    return response.data;
}

export async function deleteWebhookConfig(
    webhookId: string,
    ctx?: { jobId?: number; taskId?: number | null },
): Promise<{ deleted: boolean } & QcIntegrationsPayload> {
    const core = getCore();
    const params: Record<string, any> = {
        kind: 'webhook',
        id: webhookId,
    };
    if (typeof ctx?.jobId === 'number' && ctx.jobId > 0) {
        params.job_id = ctx.jobId;
    }
    if (typeof ctx?.taskId === 'number' && ctx.taskId > 0) {
        params.task_id = ctx.taskId;
    }
    const response = await core.server.request(
        `${core.config.backendAPI}/server/qc-integrations`,
        {
            method: 'DELETE',
            params,
        },
    ) as { data: { deleted: boolean } & QcIntegrationsPayload };
    return response.data;
}

export async function saveTaskIntegrationOverridesConfig(
    taskId: number,
    overrides: Partial<TaskIntegrationOverrides>,
    jobId?: number,
): Promise<QcIntegrationsPayload> {
    const core = getCore();
    const params: Record<string, any> = { task_id: taskId };
    if (typeof jobId === 'number' && jobId > 0) {
        params.job_id = jobId;
    }
    const response = await core.server.request(
        `${core.config.backendAPI}/server/qc-integrations`,
        {
            method: 'POST',
            params,
            data: {
                kind: 'task_overrides',
                job_id: jobId,
                task_id: taskId,
                ...overrides,
            },
        },
    ) as { data: QcIntegrationsPayload };
    return response.data;
}

export async function pingWebhookConfig(
    webhookId: string,
    ctx?: { jobId?: number; taskId?: number | null },
): Promise<{ ping: WebhookPingResult } & QcIntegrationsPayload> {
    const core = getCore();
    const params: Record<string, any> = {};
    if (typeof ctx?.jobId === 'number' && ctx.jobId > 0) {
        params.job_id = ctx.jobId;
    }
    if (typeof ctx?.taskId === 'number' && ctx.taskId > 0) {
        params.task_id = ctx.taskId;
    }
    const response = await core.server.request(
        `${core.config.backendAPI}/server/qc-integrations`,
        {
            method: 'POST',
            params,
            data: {
                kind: 'ping_webhook',
                webhook_id: webhookId,
                job_id: ctx?.jobId,
                task_id: ctx?.taskId ?? undefined,
            },
        },
    ) as { data: { ping: WebhookPingResult } & QcIntegrationsPayload };
    return response.data;
}
