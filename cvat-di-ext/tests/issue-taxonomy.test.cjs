// Which error codes QC can pick in the right-click menu (cvat-ui/src/utils/issue-taxonomy.ts).
// Codes that are not offered can only reach CVAT through the API. Uses the real taxonomy file when
// it exists (TAXONOMY, default: P-004's), and a small built-in one otherwise.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const {
    defectChoicesForObject, defectChoicesForPointCloud, groupDefectChoices, defectIssueMessage,
    mapToPrimaryCategory, parseIssueComment, SIMPLIFIED_ERROR_CATEGORIES, subDefectsForCategory,
    PLAIN_CUBOID_DEFECT_ACTIONS, resolveServerDefectCode, plainTitleForIssue,
    CLS_UNK_DEFAULT_METADATA, getDefectBadgeInfo, isEscalationIssue, getIssueCategoryInfo,
} = require(path.join(__dirname, '.build/utils/issue-taxonomy.cjs'));
const {
    dismissPrelabelIssueFpAsync,
    markIssueUnclearAsync,
    rejectIssueFixAsync,
    transitionJobStageQCAsync,
} = require(path.join(__dirname, '.build/actions/review-qc-actions.cjs'));
const { getCore } = require(path.join(__dirname, 'stubs/cvat-core-wrapper.cjs'));

const REAL = process.env.TAXONOMY || '/media/bang/Work/projects/P-004/configs/3d_error_taxonomy.json';
const toCodes = (errorTypes) => errorTypes.map((e) => ({
    code: e.code, name: e.name, category: e.category, owner: e.owner, severity: e.default_severity,
}));

const BUILT_IN = toCodes([
    { code: 'EXI-MISS', name: 'missing_cuboid', category: 'EXI', owner: 'annotator', default_severity: 'major' },
    { code: 'EXI-EXTRA', name: 'extra_cuboid', category: 'EXI', owner: 'annotator', default_severity: 'major' },
    { code: 'GEO-HDG', name: 'heading_flipped', category: 'GEO', owner: 'annotator', default_severity: 'major' },
    { code: 'TRK-IDSW', name: 'id_switch', category: 'TRK', owner: 'annotator', default_severity: 'major' },
    { code: 'FMT-ROT', name: 'rotation_mismatch', category: 'FMT', owner: 'pipeline', default_severity: 'critical' },
]);

const codesOf = (choices) => choices.map((c) => c.code);

test('a shape is offered annotator codes except missing cuboid and track codes', () => {
    assert.deepEqual(codesOf(defectChoicesForObject(BUILT_IN, { isTrack: false })), ['EXI-EXTRA', 'GEO-HDG']);
});

test('a track is also offered track codes', () => {
    assert.deepEqual(
        codesOf(defectChoicesForObject(BUILT_IN, { isTrack: true })),
        ['EXI-EXTRA', 'GEO-HDG', 'TRK-IDSW'],
    );
});

test('pipeline codes are never offered', () => {
    for (const isTrack of [false, true]) {
        assert.ok(!codesOf(defectChoicesForObject(BUILT_IN, { isTrack })).includes('FMT-ROT'));
    }
});

test('missing cuboid is never offered: there is no object to click', () => {
    for (const isTrack of [false, true]) {
        assert.ok(!codesOf(defectChoicesForObject(BUILT_IN, { isTrack })).includes('EXI-MISS'));
    }
});

test('choices are grouped by category with readable titles', () => {
    const groups = groupDefectChoices(defectChoicesForObject(BUILT_IN, { isTrack: true }));
    assert.deepEqual(groups.map((g) => g.title), ['Tồn tại', 'Hình học', 'Theo vết']);
});

test('the issue text is the code and the readable name, without a severity', () => {
    const [choice] = defectChoicesForObject(BUILT_IN, { isTrack: false }).filter((c) => c.code === 'GEO-HDG');
    assert.equal(defectIssueMessage(choice), '[GEO-HDG] heading flipped');
});

test('no codes are offered when the taxonomy is empty', () => {
    assert.deepEqual(defectChoicesForObject([], { isTrack: true }), []);
    assert.deepEqual(defectChoicesForPointCloud([]), []);
});

test('point-cloud empty-space click offers only EXI-MISS', () => {
    assert.deepEqual(codesOf(defectChoicesForPointCloud(BUILT_IN)), ['EXI-MISS']);
});

test('real taxonomy: which codes are offered for shapes and tracks, and which never', { skip: !fs.existsSync(REAL) }, () => {
    const codes = toCodes(JSON.parse(fs.readFileSync(REAL, 'utf8')).error_types);
    const shape = codesOf(defectChoicesForObject(codes, { isTrack: false }));
    const track = codesOf(defectChoicesForObject(codes, { isTrack: true }));

    // never offered at all: they can only be created through the API
    const never = codes.map((c) => c.code).filter((c) => !track.includes(c));
    assert.deepEqual(never, ['EXI-MISS', 'FMT-SCHEMA', 'FMT-FRAME', 'FMT-ROT']);
    // offered for tracks only
    assert.deepEqual(track.filter((c) => !shape.includes(c)), ['TRK-IDSW', 'TRK-FRAG', 'TRK-JUMP', 'TRK-SIZE', 'TRK-CLS']);
    assert.equal(shape.length, 11);
    assert.equal(track.length, 16);
});

test('simplified error taxonomy E1-E6 are defined with metadata', () => {
    assert.equal(SIMPLIFIED_ERROR_CATEGORIES.length, 6);
    assert.deepEqual(SIMPLIFIED_ERROR_CATEGORIES.map((c) => c.code), ['E1', 'E2', 'E3', 'E4', 'E5', 'E6']);
});

test('mapToPrimaryCategory maps simplified and legacy codes correctly', () => {
    assert.equal(mapToPrimaryCategory('E1'), 'E1');
    assert.equal(mapToPrimaryCategory('e3'), 'E3');
    assert.equal(mapToPrimaryCategory('EXI-MISS'), 'E1');
    assert.equal(mapToPrimaryCategory('CLS-WRNG'), 'E2');
    assert.equal(mapToPrimaryCategory('GEO-POS'), 'E3');
    assert.equal(mapToPrimaryCategory('ATT-MISS'), 'E4');
    assert.equal(mapToPrimaryCategory('LOG-REL'), 'E5');
    assert.equal(mapToPrimaryCategory('TRK-SCALE'), 'E6');
    assert.equal(mapToPrimaryCategory('UNKNOWN'), 'E5');
});

test('subDefectsForCategory maps E1..E6 cleanly and excludes track codes on shapes', () => {
    assert.deepEqual(subDefectsForCategory('E1', true).map((d) => d.code), ['EXI-EXTRA', 'EXI-DUP']);
    assert.deepEqual(subDefectsForCategory('E2', true).map((d) => d.code), ['CLS-LABEL']);
    assert.equal(subDefectsForCategory('E3', false).length, 7);
    assert.deepEqual(subDefectsForCategory('E4', false).map((d) => d.code), ['CLS-ATTR']);
    assert.deepEqual(subDefectsForCategory('E5', false).map((d) => d.code), ['LOG-REL', 'LOG-RULE']);
    assert.equal(subDefectsForCategory('E6', false).length, 0);
    assert.equal(subDefectsForCategory('E6', true).length, 5);
});

test('parseIssueComment resolves params.sub_code fallback when server stores primary E5 code', () => {
    const parsed = parseIssueComment(
        '[E5][major] Collision / Overlap: physical overlap on Vehicle [PARAMS:class=Vehicle;other_id=#700;sub_code=LOG-REL]',
    );
    assert.equal(parsed.code, 'LOG-REL');
    assert.equal(parsed.categoryCode, 'E5');
    assert.equal(parsed.defectTitle, 'Va chạm / Xuyên thấu hộp');
    assert.equal(parsed.params.other_id, '#700');
});

test('parseIssueComment preserves Missing cuboid (Class) prose without stripping prefix without colon', () => {
    const parsed = parseIssueComment(
        '[EXI-MISS][major] Missing cuboid (Vehicle) at (8.77, -14.88, -0.34)m (range 17.3m) — parked van',
    );
    assert.equal(parsed.code, 'EXI-MISS');
    assert.equal(parsed.categoryCode, 'E1');
    assert.equal(
        parsed.displayNotes,
        'Missing cuboid (Vehicle) at (8.77, -14.88, -0.34)m (range 17.3m) — parked van',
    );
});

test('plain-English reviewer actions expose 6 cuboid actions + Missing Object and map cleanly to server codes', () => {
    assert.equal(PLAIN_CUBOID_DEFECT_ACTIONS.length, 6);
    assert.deepEqual(
        PLAIN_CUBOID_DEFECT_ACTIONS.map((a) => a.label),
        ['Hộp ma / Vẽ thừa', 'Sai phân lớp', 'Sai kích thước / Độ ôm hộp', 'Ngược / Lệch hướng đầu xe', 'Sai thuộc tính', 'Sai Track / Tráo ID'],
    );
    const taxWithSubCodes = { codes: BUILT_IN, canFlag: true };
    assert.deepEqual(resolveServerDefectCode('GEO-HDG', 'E3', taxWithSubCodes), { code: 'GEO-HDG', severity: 'major' });
    const taxPrimaryOnly = {
        codes: [{ code: 'E3', name: 'geometry', category: 'GEO', owner: 'annotator', severity: 'major' }],
        canFlag: true,
    };
    assert.deepEqual(resolveServerDefectCode('GEO-SIZE', 'E3', taxPrimaryOnly), { code: 'E3', severity: 'major' });
    assert.equal(plainTitleForIssue(parseIssueComment('[GEO-HDG][major] flipped')), 'Ngược hướng đầu xe 180°');
    assert.equal(plainTitleForIssue(parseIssueComment('[EXI-MISS][major] missing')), 'Thiếu đối tượng');
    assert.equal(plainTitleForIssue(parseIssueComment('[TRK-SIZE][major] drift')), 'Trôi kích thước dọc track');
    assert.equal(mapToPrimaryCategory('CLS-UNK'), 'E2');
    assert.equal(plainTitleForIssue(parseIssueComment('[CLS-UNK][major] Unknown model')), 'Đối tượng chưa biết');
});

test('CLS-UNK fallback metadata sets owner=escalation & targetScope=point_cloud and isEscalationIssue detects escalations', () => {
    assert.equal(CLS_UNK_DEFAULT_METADATA.code, 'CLS-UNK');
    assert.equal(CLS_UNK_DEFAULT_METADATA.owner, 'escalation');
    assert.equal(CLS_UNK_DEFAULT_METADATA.targetScope, 'point_cloud');

    const unkBadge = getDefectBadgeInfo('CLS-UNK');
    assert.equal(unkBadge.owner, 'escalation');
    assert.equal(unkBadge.targetScope, 'point_cloud');
    assert.equal(unkBadge.defectTitle, 'Đối tượng chưa biết');

    const directUnk = parseIssueComment('[CLS-UNK][major] Unknown model at (1.0, 2.0, 0.0)m');
    assert.equal(directUnk.owner, 'escalation');
    assert.equal(directUnk.targetScope, 'point_cloud');
    assert.equal(isEscalationIssue(directUnk, null), true);

    const subCodeUnk = parseIssueComment('[E2][major] Unknown object model [PARAMS:sub_code=CLS-UNK]');
    assert.equal(isEscalationIssue(subCodeUnk, null), true);

    const customTaxonomy = {
        codes: [
            ...BUILT_IN,
            { code: 'CLS-UNK', name: 'unknown_model', category: 'CLS', owner: 'escalation', severity: 'major', targetScope: 'point_cloud' },
            { code: 'CUSTOM-ESC', name: 'custom_hold', category: 'LOG', owner: 'escalation', severity: 'major' },
        ],
        canFlag: true,
    };
    const customEsc = parseIssueComment('[CUSTOM-ESC][major] Needs TL decision');
    assert.equal(isEscalationIssue(customEsc, null), false);
    assert.equal(isEscalationIssue(customEsc, customTaxonomy), true);

    assert.equal(isEscalationIssue(parseIssueComment('[EXI-MISS][major] Missing car'), customTaxonomy), false);
    assert.equal(isEscalationIssue(parseIssueComment('[GEO-SIZE][major] Bad fit'), customTaxonomy), false);
    assert.equal(isEscalationIssue(parseIssueComment('[FMT-ROT][critical] Rotation mismatch'), customTaxonomy), false);

    // Wrong Class (CLS-LABEL -> E2) never accidentally falls back to escalation CLS-UNK
    assert.deepEqual(resolveServerDefectCode('CLS-LABEL', 'E2', customTaxonomy), { code: 'CLS-LABEL', severity: 'major' });
    assert.deepEqual(resolveServerDefectCode('CLS-UNK', 'E2', customTaxonomy), { code: 'CLS-UNK', severity: 'major' });
});

test('markIssueUnclearAsync passes optional detail and transitionJobStageQCAsync posts stage action', async () => {
    const core = getCore();
    const prevConfig = core.config;
    const prevServer = core.server;
    const prevJobs = core.jobs;
    const requests = [];
    try {
        core.config = { backendAPI: '/api' };
        core.server = {
            request: async (url, opts) => {
                requests.push({ url, opts });
                if (url.endsWith('/qc-transition')) {
                    return { data: { id: 42, resolved: false, comment: { id: 1, message: '[UNCLEAR] Escalated to QC L2' } } };
                }
                return { data: { id: 14, stage: 'acceptance', state: 'new' } };
            },
        };
        const refreshedJob = { id: 14, stage: 'acceptance', state: 'new', issues: async () => [] };
        core.jobs = { get: async ({ jobID }) => (jobID === 14 ? [refreshedJob] : []) };

        const actions = [];
        const getState = () => ({
            auth: { user: { username: 'l1_qc' } },
            review: { issues: [{ id: 42, resolved: false, comments: [] }] },
            annotation: { player: { frame: { number: 2 } } },
        });

        await markIssueUnclearAsync(42, 'Escalated to QC L2')((a) => actions.push(a), getState);
        assert.equal(requests[0].url, '/api/issues/42/qc-transition');
        assert.deepEqual(requests[0].opts, {
            method: 'POST',
            data: { transition: 'unclear', detail: 'Escalated to QC L2' },
        });

        const stageRes = await transitionJobStageQCAsync(14, 'accept_l1')((a) => actions.push(a), getState);
        assert.equal(stageRes.stage, 'acceptance');
        assert.equal(requests[1].url, '/api/jobs/14/qc-stage-transition');
        assert.deepEqual(requests[1].opts, {
            method: 'POST',
            data: { action: 'accept_l1' },
        });
        assert.ok(actions.some((a) => a.type === 'UPDATE_JOB_SUCCESS' && a.payload.job === refreshedJob));

        // Ensure HTTP 403 on rejectIssueFixAsync propagates to caller for L2 escalation prompt
        core.server = {
            request: async () => {
                const err = new Error('Disputed issues must be adjudicated by QC L2');
                err.code = 403;
                throw err;
            },
        };
        await assert.rejects(
            () => rejectIssueFixAsync(42)((a) => actions.push(a), getState),
            (err) => err.code === 403,
        );
    } finally {
        core.config = prevConfig;
        core.server = prevServer;
        core.jobs = prevJobs;
    }
});

test('getIssueCategoryInfo distinguishes prelabel vs human_qc and dismissPrelabelIssueFpAsync updates audit metadata', async () => {
    const preqcIssue = {
        id: 101,
        resolved: false,
        comments: [{ message: '[GEO-SIZE][major][REF:preqc:0:track_5:size] Undersized box' }],
    };
    const autoIssue = {
        id: 102,
        resolved: false,
        comments: [{ message: '[GEO-GND][major][REF:auto:2:track_8:ground] Floating cuboid' }],
    };
    const manualQcIssue = {
        id: 103,
        resolved: false,
        comments: [{ message: '[GEO-HDG][major] Heading 180 flip' }],
    };
    const clarifyIssue = {
        id: 104,
        resolved: false,
        comments: [{ message: '[CLS-UNK][major] Unknown construction trailer' }],
    };

    assert.equal(getIssueCategoryInfo(preqcIssue).category, 'prelabel');
    assert.equal(getIssueCategoryInfo(preqcIssue).source, 'preqc');
    assert.equal(getIssueCategoryInfo(autoIssue).category, 'prelabel');
    assert.equal(getIssueCategoryInfo(autoIssue).source, 'auto');
    assert.equal(getIssueCategoryInfo(manualQcIssue).category, 'human_qc');
    assert.equal(getIssueCategoryInfo(manualQcIssue).source, 'manual');
    assert.equal(getIssueCategoryInfo(clarifyIssue).category, 'human_qc');
    assert.equal(getIssueCategoryInfo(clarifyIssue).source, 'clarification');

    const rosterMap = {
        101: {
            category: 'human_qc',
            source: 'manual',
            is_dismissed_fp: false,
            dismissed_by: 'ann_user',
            dismiss_reason: 'Thought it was noise',
            dismissed_at: '2026-11-11T10:00:00Z',
        },
    };
    const promotedInfo = getIssueCategoryInfo(preqcIssue, rosterMap);
    assert.equal(promotedInfo.category, 'human_qc');
    assert.equal(promotedInfo.is_dismissed_fp, false);
    assert.equal(promotedInfo.dismissed_by, 'ann_user');

    const core = getCore();
    const prevConfig = core.config;
    const prevServer = core.server;
    const requests = [];
    try {
        core.config = { backendAPI: '/api' };
        core.server = {
            request: async (url, opts) => {
                requests.push({ url, opts });
                if (url.endsWith('/issues/101/qc-transition')) {
                    return {
                        data: {
                            id: 101,
                            resolved: true,
                            comment: { id: 9, message: '[PRELABEL-FP] Sensor artifact' },
                            issue_category: 'prelabel',
                            issue_source: 'preqc',
                            is_dismissed_fp: true,
                            dismissed_by: 'ann_user',
                            dismiss_reason: 'Sensor artifact',
                            dismissed_at: '2026-11-11T11:00:00Z',
                        },
                    };
                }
                return { data: { id: 15, stage: 'annotation', state: 'in progress', work_state: 'in progress', pipeline_step: 'annotator' } };
            },
        };
        const getState = () => ({
            auth: { user: { username: 'ann_user' } },
            review: { issues: [preqcIssue] },
            annotation: { player: { frame: { number: 0 } }, job: { instance: { id: 15 } } },
        });
        await dismissPrelabelIssueFpAsync(101, 'Sensor artifact')(() => {}, getState);
        assert.equal(requests[0].url, '/api/issues/101/qc-transition');
        assert.deepEqual(requests[0].opts, {
            method: 'POST',
            data: { transition: 'dismiss_prelabel_fp', detail: 'Sensor artifact' },
        });
        const liveCat = getIssueCategoryInfo(preqcIssue);
        assert.equal(liveCat.is_dismissed_fp, true);
        assert.equal(liveCat.dismissed_by, 'ann_user');
        assert.equal(liveCat.dismiss_reason, 'Sensor artifact');

        const startRes = await transitionJobStageQCAsync(15, 'start_work')(() => {}, getState);
        assert.equal(startRes.work_state, 'in progress');
        assert.deepEqual(requests[1].opts, {
            method: 'POST',
            data: { action: 'start_work' },
        });
    } finally {
        core.config = prevConfig;
        core.server = prevServer;
    }
});
