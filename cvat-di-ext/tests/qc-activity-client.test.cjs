const assert = require('node:assert/strict');
const path = require('node:path');
const test = require('node:test');

const buildDir = path.join(__dirname, '.build');
const { getCore } = require('./stubs/cvat-core-wrapper.cjs');
const {
    buildGrafanaEventsUrl,
    exportEventsCsv,
    fetchQcActivity,
    formatWorkingTime,
    humanizeQcEventType,
} = require(path.join(buildDir, 'utils/qc-activity-client.cjs'));

function withCore(request, fn) {
    const core = getCore();
    const prev = { config: core.config, server: core.server };
    core.config = { backendAPI: '/api' };
    core.server = { request };
    return Promise.resolve(fn()).finally(() => {
        core.config = prev.config;
        core.server = prev.server;
    });
}

test('formatWorkingTime and humanizeQcEventType render compact labels', () => {
    assert.equal(formatWorkingTime(0), '0s');
    assert.equal(formatWorkingTime(null), '0s');
    assert.equal(formatWorkingTime(59_400), '59s');
    assert.equal(formatWorkingTime(5 * 60_000), '5m');
    assert.equal(formatWorkingTime(3_600_000 + 5 * 60_000), '1h 05m');
    assert.equal(humanizeQcEventType('job_returned_for_rework'), 'Trả Job về sửa lại');
    assert.equal(humanizeQcEventType('client_qc_frame_dwell'), 'Duyệt dừng xem Frame');
});

test('buildGrafanaEventsUrl carries the window and task filter', () => {
    assert.equal(
        buildGrafanaEventsUrl('/analytics/d/x/all-events', { days: 7 }),
        '/analytics/d/x/all-events?from=now-7d&to=now',
    );
    assert.equal(
        buildGrafanaEventsUrl('/analytics/d/x/all-events', { days: 30, taskId: 14 }),
        '/analytics/d/x/all-events?from=now-30d&to=now&var-tasks=14',
    );
});

test('fetchQcActivity requests the scoped analytics endpoint', async () => {
    const calls = [];
    await withCore(async (url, opts) => {
        calls.push({ url, opts });
        return { data: { available: true, totals: { qc_events: 3 } } };
    }, async () => {
        const data = await fetchQcActivity({ days: 30, taskId: 14 });
        assert.equal(data.totals.qc_events, 3);
    });
    assert.deepEqual(calls, [{
        url: '/api/server/qc-activity-analytics',
        opts: { method: 'GET', params: { days: 30, task_id: 14 } },
    }]);
});

test('exportEventsCsv starts the stock export and polls until the file is ready', async () => {
    const calls = [];
    const statuses = ['queued', 'started', 'finished'];
    await withCore(async (url, opts) => {
        calls.push({ url, method: opts.method, params: opts.params });
        if (opts.method === 'POST') return { data: { rq_id: 'action=export&target=events&id=abc' } };
        const status = statuses.shift();
        return { data: { status, result_url: status === 'finished' ? '/api/events/download?rq_id=abc' : null } };
    }, async () => {
        const url = await exportEventsCsv({ days: 7, taskId: 14 }, { pollMs: 1 });
        assert.equal(url, '/api/events/download?rq_id=abc');
    });
    assert.equal(calls[0].url, '/api/events/export');
    assert.equal(calls[0].params.task_id, 14);
    assert.ok(!Number.isNaN(Date.parse(calls[0].params.from)));
    assert.equal(calls.length, 4);
    assert.equal(calls[1].url, `/api/requests/${encodeURIComponent('action=export&target=events&id=abc')}`);
});

test('exportEventsCsv surfaces a failed export', async () => {
    await withCore(async (url, opts) => (
        opts.method === 'POST' ?
            { data: { rq_id: 'r1' } } :
            { data: { status: 'failed', message: 'boom' } }
    ), async () => {
        await assert.rejects(exportEventsCsv({ days: 1 }, { pollMs: 1 }), /boom/);
    });
});
