const assert = require('node:assert/strict');
const path = require('node:path');
const test = require('node:test');

const buildDir = path.join(__dirname, '.build');
const { getCore } = require('./stubs/cvat-core-wrapper.cjs');
const {
    citePrecedentOnIssue,
    createPrecedent,
    extractContextTags,
    fetchPrecedentMatches,
    fetchTeamQualityInsights,
    formatPrecedentBadgeText,
} = require(path.join(buildDir, 'utils/precedents-client.cjs'));

test('extractContextTags detects occlusion, distance edge_of_range, label, and text cues', () => {
    const tags = extractContextTags({
        label: 'Truck',
        occluded: true,
        points: [55.0, 10.0, 1.0],
        text: 'Trailer semi rear flipped 180 on sparse points',
    });
    assert.ok(tags.includes('occluded'));
    assert.ok(tags.includes('edge_of_range'));
    assert.ok(tags.includes('truck'));
    assert.ok(tags.includes('trailer'));
    assert.ok(tags.includes('flipped_heading'));
    assert.ok(tags.includes('sparse_points'));
});

test('formatPrecedentBadgeText formats code and truncates long decisions', () => {
    assert.equal(formatPrecedentBadgeText(null), '');
    assert.equal(
        formatPrecedentBadgeText({ code: 'PREC-0001', decision: 'Short call' }),
        'PREC-0001 · Short call',
    );
    const longText = formatPrecedentBadgeText({ code: 'PREC-0002', decision: 'a'.repeat(90) });
    assert.ok(longText.startsWith('PREC-0002 · '));
    assert.ok(longText.endsWith('…'));
});

test('precedents-client endpoints hit /server/precedents, /cite-precedent, and /server/three-way-analytics', async () => {
    const core = getCore();
    const prevConfig = core.config;
    const prevServer = core.server;
    const calls = [];

    try {
        core.config = { backendAPI: '/api' };
        core.server = {
            request: async (url, opts) => {
                calls.push({ url, opts });
                if (url.endsWith('/server/precedents/') && opts.method === 'GET') {
                    return {
                        data: {
                            task_id: 14,
                            extracted_tags: ['occluded'],
                            matches: [{ id: 1, code: 'PREC-0001', decision: 'Keep tight' }],
                            library: [],
                            conflicts: [],
                            summary: null,
                        },
                    };
                }
                if (url.endsWith('/server/precedents/') && opts.method === 'POST') {
                    return { data: { id: 2, code: 'PREC-0002', ...opts.data } };
                }
                if (url.endsWith('/issues/77/cite-precedent/')) {
                    return { data: { issue_id: 77, precedent_match_status: 'matched' } };
                }
                return {
                    data: {
                        three_way_diff: { counts: { total_objects: 6 } },
                        precedent_metrics: { total_precedents: 2 },
                        reviewer_consistency: { shared_ruling_groups: 1 },
                    },
                };
            },
        };

        const matchesResp = await fetchPrecedentMatches({
            taskId: 14,
            defectCode: 'LOC-EXT',
            label: 'Truck',
            tags: ['occluded', 'trailer'],
            q: 'trailer edge',
        });
        assert.equal(matchesResp.matches[0].code, 'PREC-0001');
        assert.equal(calls[0].url, '/api/server/precedents/');
        assert.equal(calls[0].opts.params.tags, 'occluded,trailer');

        const created = await createPrecedent({
            task_id: 14,
            defect_code: 'LOC-EXT',
            decision: 'Keep tight',
        });
        assert.equal(created.code, 'PREC-0002');
        assert.equal(calls[1].opts.method, 'POST');

        const cited = await citePrecedentOnIssue(77, { precedent_id: 2 });
        assert.equal(cited.issue_id, 77);
        assert.equal(calls[2].url, '/api/issues/77/cite-precedent/');

        const insights = await fetchTeamQualityInsights({ taskId: 14 });
        assert.equal(insights.three_way_diff.counts.total_objects, 6);
        assert.equal(calls[3].url, '/api/server/three-way-analytics/');
        assert.deepEqual(calls[3].opts.params, { task_id: 14 });
    } finally {
        core.config = prevConfig;
        core.server = prevServer;
    }
});
