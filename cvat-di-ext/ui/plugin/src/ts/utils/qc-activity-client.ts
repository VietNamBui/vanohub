// Copyright (C) CVAT.ai Corporation
//
// SPDX-License-Identifier: MIT

import { getCore } from 'cvat-core-wrapper';
import type { TeamQualityInsights } from './precedents-client';

export interface QcActivityTotals {
    qc_events: number;
    stock_events: number;
    working_time_ms: number;
    active_users: number;
    submissions: number;
    rework_returns: number;
}

export interface QcActivityUserRow {
    user_id: number;
    username: string | null;
    qc_role: string | null;
    working_time_ms: number;
    qc_events: number;
    issues_raised: number;
    last_activity: string | null;
}

export interface QcActivityTaskRow {
    task_id: number;
    working_time_ms: number;
    qc_events: number;
    submissions: number;
    rework_returns: number;
    active_users: number;
}

export interface QcActivityPayload {
    available: boolean;
    reason: string | null;
    window_days: number;
    task_id: number | null;
    totals: QcActivityTotals;
    qc_events_by_type: { event_type: string; count: number }[];
    timeline: { date: string; qc_events: number; working_time_ms: number }[];
    users: QcActivityUserRow[];
    tasks: QcActivityTaskRow[];
    defect_codes: { code: string; count: number }[];
    grafana: { home_url: string; all_events_url: string };
    insights?: TeamQualityInsights;
}

export async function fetchQcActivity(opts: { days: number; taskId?: number }): Promise<QcActivityPayload> {
    const core = getCore();
    const params: Record<string, number> = { days: opts.days };
    if (typeof opts.taskId === 'number') params.task_id = opts.taskId;
    const resp = await core.server.request(
        `${core.config.backendAPI}/server/qc-activity-analytics`,
        { method: 'GET', params },
    ) as { data: QcActivityPayload };
    return resp.data;
}

export function formatWorkingTime(ms: number | null | undefined): string {
    const total = Math.max(0, Math.round((Number(ms) || 0) / 1000));
    if (total < 60) return `${total}s`;
    const hours = Math.floor(total / 3600);
    const minutes = Math.floor((total % 3600) / 60);
    return hours > 0 ? `${hours}h ${String(minutes).padStart(2, '0')}m` : `${minutes}m`;
}

const QC_EVENT_TYPE_LABELS: Record<string, string> = {
    job_returned_for_rework: 'Trả Job về sửa lại',
    job_recalled_from_annotator: 'Thu hồi Job từ Annotator',
    job_escalated_to_l2: 'Chuyển cấp lên QC Lv2',
    job_released_pre_qc: 'Phát hành từ Tiền QC',
    job_submitted: 'Nộp Job lên QC',
    job_accepted_l1: 'QC Lv1 duyệt đạt',
    job_accepted_l2: 'QC Lv2 duyệt đạt',
    job_completed_l2: 'Nghiệm thu hoàn tất',
    qc_frame_dwell: 'Duyệt dừng xem Frame',
    qc_cuboid_inspect: 'Kiểm định hộp 3D',
    qc_cuboid_inspected: 'Kiểm định hộp 3D',
    issue_created: 'Gắn cờ lỗi mới',
    issue_resolved: 'Đóng lỗi',
    issue_reopened: 'Mở lại lỗi',
    issue_addressed: 'Đánh dấu đã sửa lỗi',
    issue_disputed: 'Khiếu nại lỗi',
    issue_ruling: 'Ra phán quyết lỗi',
    issue_qc_fixed: 'QC sửa trực tiếp',
    issue_dismissed_fp: 'Bác bỏ lỗi báo nhầm (FP)',
    snapshot_captured: 'Chụp mốc dữ liệu',
    auto_check_run: 'Chạy kiểm tra tự động 3D',
};

export function humanizeQcEventType(eventType: string): string {
    const rawKey = String(eventType || '').trim().toLowerCase().replace(/^client_/, '');
    if (rawKey && QC_EVENT_TYPE_LABELS[rawKey]) {
        return QC_EVENT_TYPE_LABELS[rawKey];
    }
    const text = rawKey.replace(/_/g, ' ').trim();
    return text ? text.charAt(0).toUpperCase() + text.slice(1) : 'Không rõ';
}

// Grafana "All events" dashboard, pre-filtered to the same window and task as the panel.
export function buildGrafanaEventsUrl(baseUrl: string, opts: { days: number; taskId?: number }): string {
    const sp = new URLSearchParams();
    sp.set('from', `now-${Math.max(1, Math.round(opts.days))}d`);
    sp.set('to', 'now');
    if (typeof opts.taskId === 'number') sp.set('var-tasks', String(opts.taskId));
    return `${baseUrl}?${sp.toString()}`;
}

const sleep = (ms: number): Promise<void> => new Promise((resolve) => { setTimeout(resolve, ms); });

// Runs CVAT's stock events export (POST /api/events/export, then /api/requests/<rq_id>)
// and resolves with the CSV download URL.
export async function exportEventsCsv(
    opts: { days: number; taskId?: number },
    timing: { pollMs?: number; maxPolls?: number } = {},
): Promise<string> {
    const core = getCore();
    const { backendAPI } = core.config;
    const from = new Date(Date.now() - Math.max(1, opts.days) * 24 * 3600 * 1000).toISOString();
    const params: Record<string, string | number> = { from };
    if (typeof opts.taskId === 'number') params.task_id = opts.taskId;

    const started = await core.server.request(
        `${backendAPI}/events/export`,
        { method: 'POST', params },
    ) as { data: { rq_id?: string } };
    const rqId = started.data?.rq_id;
    if (!rqId) throw new Error('Xuất sự kiện không trả về mã yêu cầu');

    const pollMs = timing.pollMs ?? 2000;
    const maxPolls = timing.maxPolls ?? 150;
    for (let attempt = 0; attempt < maxPolls; attempt++) {
        // eslint-disable-next-line no-await-in-loop
        const check = await core.server.request(
            `${backendAPI}/requests/${encodeURIComponent(rqId)}`,
            { method: 'GET' },
        ) as { data: { status?: string; result_url?: string | null; message?: string } };
        const status = String(check.data?.status || '').toLowerCase();
        if (status === 'finished') {
            if (!check.data.result_url) throw new Error('Xuất sự kiện hoàn tất nhưng thiếu liên kết tải về');
            return check.data.result_url;
        }
        if (status === 'failed') {
            throw new Error(check.data?.message || 'Xuất sự kiện thất bại');
        }
        // eslint-disable-next-line no-await-in-loop
        await sleep(pollMs);
    }
    throw new Error('Hết thời gian chờ xuất sự kiện');
}
