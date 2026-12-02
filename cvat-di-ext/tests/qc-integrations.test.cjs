const assert = require('node:assert/strict');
const path = require('node:path');
const test = require('node:test');

const buildDir = path.join(__dirname, '.build');
const { getCore } = require('./stubs/cvat-core-wrapper.cjs');
const {
    SET_REVIEW_ISSUES,
    executeCustomJobToolAsync,
    runPreQcIngestAsync,
} = require(path.join(buildDir, 'actions/review-qc-actions.cjs'));
const {
    deleteCustomToolConfig,
    deleteWebhookConfig,
    fetchQcIntegrations,
    pingWebhookConfig,
    saveCustomToolConfig,
    saveTaskIntegrationOverridesConfig,
    saveWebhookConfig,
} = require(path.join(buildDir, 'utils/qc-integrations.cjs'));
const {
    getIssueCategoryInfo,
} = require(path.join(buildDir, 'utils/issue-taxonomy.cjs'));

test('qc-integrations client CRUD, task overrides, and ping hit expected /server/qc-integrations endpoints', async () => {
    const core = getCore();
    const prevConfig = core.config;
    const prevServer = core.server;
    const calls = [];

    try {
        core.config = { backendAPI: '/api' };
        core.server = {
            request: async (url, opts) => {
                calls.push({ url, opts });
                if (opts.method === 'GET') {
                    return {
                        data: {
                            task_id: 7,
                            tools: [{ id: 'tool_1', name: 'PointPillars 3D', slug: 'pp_3d', effective_enabled: true }],
                            webhooks: [{ id: 'wh_1', name: 'Slack Stage', effective_enabled: true }],
                            task_overrides: { disabled_tool_ids: [], disabled_webhook_ids: [] },
                            can_execute_tools: true,
                            can_manage_integrations: true,
                            available_events: ['stage.*'],
                        },
                    };
                }
                if (opts.method === 'POST' && opts.data?.kind === 'tool') {
                    return {
                        data: {
                            tool: { id: 'tool_new', ...opts.data.tool },
                            tools: [],
                            webhooks: [],
                            task_overrides: { disabled_tool_ids: [], disabled_webhook_ids: [] },
                            can_execute_tools: true,
                            can_manage_integrations: true,
                            available_events: [],
                            task_id: 7,
                        },
                    };
                }
                if (opts.method === 'POST' && opts.data?.kind === 'webhook') {
                    return {
                        data: {
                            webhook: { id: 'wh_new', ...opts.data.webhook },
                            tools: [],
                            webhooks: [],
                            task_overrides: { disabled_tool_ids: [], disabled_webhook_ids: [] },
                            can_execute_tools: true,
                            can_manage_integrations: true,
                            available_events: [],
                            task_id: null,
                        },
                    };
                }
                if (opts.method === 'POST' && opts.data?.kind === 'task_overrides') {
                    return {
                        data: {
                            task_id: opts.data.task_id,
                            tools: [],
                            webhooks: [],
                            task_overrides: {
                                disabled_tool_ids: opts.data.disabled_tool_ids || [],
                                disabled_webhook_ids: opts.data.disabled_webhook_ids || [],
                            },
                            can_execute_tools: true,
                            can_manage_integrations: true,
                            available_events: [],
                        },
                    };
                }
                if (opts.method === 'POST' && opts.data?.kind === 'ping_webhook') {
                    return {
                        data: {
                            ping: {
                                ok: true,
                                webhook_id: opts.data.webhook_id,
                                status_code: 200,
                                event: 'webhook.ping',
                                duration_ms: 14,
                                error: null,
                            },
                            tools: [],
                            webhooks: [],
                            task_overrides: { disabled_tool_ids: [], disabled_webhook_ids: [] },
                            can_execute_tools: true,
                            can_manage_integrations: true,
                            available_events: [],
                            task_id: 7,
                        },
                    };
                }
                if (opts.method === 'DELETE') {
                    return {
                        data: {
                            deleted: true,
                            tools: [],
                            webhooks: [],
                            task_overrides: { disabled_tool_ids: [], disabled_webhook_ids: [] },
                            can_execute_tools: true,
                            can_manage_integrations: true,
                            available_events: [],
                            task_id: 7,
                        },
                    };
                }
                throw new Error(`Unexpected request: ${url}`);
            },
        };

        const listed = await fetchQcIntegrations(42, { taskId: 7 });
        assert.equal(listed.tools.length, 1);
        assert.equal(calls[0].url, '/api/server/qc-integrations');
        assert.deepEqual(calls[0].opts.params, { job_id: 42, task_id: 7 });

        const createdTool = await saveCustomToolConfig({
            name: 'MMDetection3D Prelabel',
            slug: 'mmdet3d',
            tool_type: 'both',
            endpoint_url: 'http://ml.internal/infer',
            scope: 'global',
        }, { jobId: 42 });
        assert.equal(createdTool.tool.id, 'tool_new');
        assert.equal(calls[1].opts.data.kind, 'tool');

        const createdWh = await saveWebhookConfig({
            name: 'Stage Transition CI',
            target_url: 'https://ci.internal/cvat-stage',
            events: ['stage.submitted', 'stage.completed'],
            scope: 'global',
        });
        assert.equal(createdWh.webhook.id, 'wh_new');
        assert.equal(calls[2].opts.data.kind, 'webhook');

        const overridesRes = await saveTaskIntegrationOverridesConfig(
            7,
            { disabled_tool_ids: ['tool_1'] },
            42,
        );
        assert.deepEqual(overridesRes.task_overrides.disabled_tool_ids, ['tool_1']);

        const pingRes = await pingWebhookConfig('wh_new', { jobId: 42, taskId: 7 });
        assert.equal(pingRes.ping.ok, true);
        assert.equal(pingRes.ping.event, 'webhook.ping');

        await deleteCustomToolConfig('tool_new', { jobId: 42 });
        assert.equal(calls[5].url, '/api/server/qc-integrations');
        assert.equal(calls[5].opts.method, 'DELETE');
        assert.deepEqual(calls[5].opts.params, { kind: 'tool', id: 'tool_new', job_id: 42 });

        await deleteWebhookConfig('wh_new');
        assert.equal(calls[6].url, '/api/server/qc-integrations');
        assert.equal(calls[6].opts.method, 'DELETE');
        assert.deepEqual(calls[6].opts.params, { kind: 'webhook', id: 'wh_new' });
    } finally {
        core.config = prevConfig;
        core.server = prevServer;
    }
});

test('runPreQcIngestAsync and executeCustomJobToolAsync handle sync prelabel+QA reload and async 202 callback runs', async () => {
    const core = getCore();
    const prevConfig = core.config;
    const prevServer = core.server;
    const clearCalls = [];
    const dispatched = [];

    const fakeJobInstance = {
        id: 42,
        issues: async () => [{ id: 501, frame: 2, resolved: false, comments: [] }],
        annotations: {
            clear: async (opts) => {
                clearCalls.push(opts);
            },
        },
    };
    const getState = () => ({
        annotation: {
            job: { instance: fakeJobInstance },
            player: { frame: { number: 2 } },
        },
        review: { issues: [] },
    });
    const dispatch = async (action) => {
        if (typeof action === 'function') {
            return action(dispatch, getState);
        }
        dispatched.push(action);
        return action;
    };

    try {
        core.config = { backendAPI: '/api' };
        core.server = {
            request: async (url, opts) => {
                if (url === '/api/jobs/42/preqc-ingest') {
                    return { data: { gate_status: 'PASS', created_count: 1, reopened_count: 0, resolved_count: 0 } };
                }
                if (url === '/api/jobs/42/tools/tool_sync/execute') {
                    assert.deepEqual(opts.data, { params: { confidence: 0.5 } });
                    return {
                        data: {
                            status: 'completed',
                            imported_tracks: 3,
                            imported_shapes: 0,
                            created_count: 1,
                            reopened_count: 0,
                            resolved_count: 0,
                        },
                    };
                }
                if (url === '/api/jobs/42/tools/tool_async/execute') {
                    return {
                        data: {
                            status: 'accepted',
                            run_id: 'run_abc123',
                        },
                    };
                }
                throw new Error(`Unexpected URL: ${url}`);
            },
        };

        const preqcRes = await dispatch(runPreQcIngestAsync(42));
        assert.equal(preqcRes.gate_status, 'PASS');
        assert.equal(
            dispatched.some((a) => a.type === SET_REVIEW_ISSUES),
            true,
        );

        dispatched.length = 0;
        const syncRes = await dispatch(executeCustomJobToolAsync(42, 'tool_sync', { confidence: 0.5 }));
        assert.equal(syncRes.status, 'completed');
        assert.deepEqual(clearCalls, [{ reload: true }]);
        assert.equal(
            dispatched.some((a) => a.type === SET_REVIEW_ISSUES),
            true,
        );

        dispatched.length = 0;
        clearCalls.length = 0;
        const asyncRes = await dispatch(executeCustomJobToolAsync(42, 'tool_async'));
        assert.equal(asyncRes.status, 'accepted');
        assert.equal(asyncRes.run_id, 'run_abc123');
        assert.equal(clearCalls.length, 0);
        assert.equal(dispatched.length, 0);
    } finally {
        core.config = prevConfig;
        core.server = prevServer;
    }
});

test('getIssueCategoryInfo classifies custom QA tool findings with [PARAMS:...;tool=...] as prelabel / preqc_external', () => {
    const customToolIssue = {
        id: 900,
        frame: 4,
        resolved: false,
        comments: [
            {
                id: 1,
                message: '[GEO-HDG][major][REF:disagree_bot:GEO-HDG:track:15:heading_180] Heading disagrees with ego motion [PARAMS:track_id=15;tool=disagree_bot;tool_name=Disagreement Detector]',
            },
        ],
    };
    const cat = getIssueCategoryInfo(customToolIssue, null);
    assert.equal(cat.category, 'prelabel');
    assert.equal(cat.source, 'preqc_external');
    assert.equal(cat.is_dismissed_fp, false);
});
