const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const Module = require('node:module');

const ROOT_DIR = path.resolve(__dirname, '..');
const TS_PLUGIN_ROOT = path.join(ROOT_DIR, 'ui', 'plugin', 'src', 'ts');

function resolveTypeScript() {
    const candidates = [
        process.env.CVAT_DIR && path.join(process.env.CVAT_DIR, 'node_modules', 'typescript'),
        '/media/bang/Work/projects/cvat-base/node_modules/typescript',
        'typescript',
    ].filter(Boolean);
    for (const candidate of candidates) {
        try {
            return require(candidate);
        } catch {
            // keep looking
        }
    }
    throw new Error('Could not resolve typescript compiler for tests/sidebar-dm.test.cjs');
}

const ts = resolveTypeScript();
const { getCore } = require('./stubs/cvat-core-wrapper.cjs');

function createTsTestLoader() {
    const cache = new Map();
    const stubs = new Map();

    const noopComp = () => null;
    const dummyAntdComp = new Proxy(noopComp, {
        get: (_target, prop) => (prop === '__esModule' ? true : noopComp),
    });
    const dummyRedux = {
        useDispatch: () => () => undefined,
        useSelector: () => ({}),
        shallowEqual: (a, b) => a === b,
    };
    const dummyReact = {
        createElement: () => null,
        Fragment: 'Fragment',
        useState: (init) => [typeof init === 'function' ? init() : init, () => undefined],
        useEffect: () => undefined,
        useCallback: (fn) => fn,
        useMemo: (fn) => fn(),
        useRef: (init) => ({ current: init }),
    };

    const resolveTsFile = (specifier, parentFilename) => {
        if (!specifier.startsWith('.')) return null;
        const base = path.resolve(path.dirname(parentFilename), specifier);
        for (const ext of ['.ts', '.tsx', '.js', '.jsx']) {
            if (fs.existsSync(base + ext)) return base + ext;
        }
        if (fs.existsSync(base) && fs.statSync(base).isFile()) return base;
        return null;
    };

    const loadModule = (filePath) => {
        const absPath = path.resolve(filePath);
        if (cache.has(absPath)) {
            return cache.get(absPath).exports;
        }
        const source = fs.readFileSync(absPath, 'utf8');
        const transpiled = ts.transpileModule(source, {
            fileName: absPath,
            compilerOptions: {
                target: ts.ScriptTarget.ES2020,
                module: ts.ModuleKind.CommonJS,
                jsx: ts.JsxEmit.React,
                esModuleInterop: true,
                allowJs: true,
            },
        });

        const mod = { exports: {} };
        cache.set(absPath, mod);

        const localRequire = (specifier) => {
            if (specifier === 'react') return { ...dummyReact, default: dummyReact };
            if (specifier === 'react-redux') return dummyRedux;
            if (specifier === 'cvat-core-wrapper') {
                return {
                    getCore,
                    ObjectType: { TRACK: 'track', SHAPE: 'shape', TAG: 'tag' },
                    ShapeType: { CUBOID: 'cuboid' },
                    DimensionType: { DIMENSION_3D: '3d', DIMENSION_2D: '2d' },
                    ConflictSeverity: { WARNING: 'warning', ERROR: 'error' },
                };
            }
            if (specifier === 'cvat-canvas3d-wrapper') {
                return { Canvas3d: class Canvas3d {} };
            }
            if (specifier === 'axios') {
                return { __esModule: true, default: { get: async () => ({ data: {} }), post: async () => ({ data: {} }) } };
            }
            if (specifier === 'dayjs' || specifier.startsWith('dayjs/')) {
                if (specifier.startsWith('dayjs/')) return () => undefined;
                const d = () => ({ format: () => '', fromNow: () => '' });
                d.extend = () => undefined;
                return d;
            }
            if (specifier === 'utils/redux') {
                return {
                    shallowEqual: (a, b) => a === b,
                    createAction: (type, payload) => ({ type, payload }),
                };
            }
            if (specifier === 'reducers') {
                return {
                    ActiveControl: { CURSOR: 'cursor' },
                    Workspace: { STANDARD3D: 'Standard 3D', REVIEW: 'Review' },
                };
            }
            if (
                specifier.startsWith('antd/') ||
                specifier === '@ant-design/icons' ||
                specifier.startsWith('actions/') ||
                specifier.startsWith('components/')
            ) {
                if (!stubs.has(specifier)) {
                    stubs.set(specifier, new Proxy({}, {
                        get: (_t, prop) => (prop === '__esModule' ? true : dummyAntdComp),
                    }));
                }
                return stubs.get(specifier);
            }

            const targetFile = resolveTsFile(specifier, absPath);
            if (targetFile) {
                const uiOnlyLeafs = [
                    'qc-outcomes-modal.tsx',
                    'qc-roster-modal.tsx',
                    'qc-dismissed-fp-drawer.tsx',
                    'qc-integrations-modal.tsx',
                    'qc-role-header.tsx',
                    'annotator-rework-panel.tsx',
                    'qc-reviewer-panel.tsx',
                    'team-lead-adjudication-panel.tsx',
                    'dept-head-signoff-panel.tsx',
                    'qc-thresholds-modal.tsx',
                ];
                if (uiOnlyLeafs.includes(path.basename(targetFile))) {
                    return { __esModule: true, default: noopComp, inferPipelineStepFromJobStage: () => 'annotator' };
                }
                return loadModule(targetFile);
            }

            return Module.createRequire(absPath)(specifier);
        };

        const fn = new Function('exports', 'require', 'module', '__filename', '__dirname', transpiled.outputText);
        fn(mod.exports, localRequire, mod, absPath, path.dirname(absPath));
        return mod.exports;
    };

    return { loadModule };
}

const loader = createTsTestLoader();
const issuesListMod = loader.loadModule(path.join(TS_PLUGIN_ROOT, 'issues-list-qc.tsx'));
const markers3dMod = loader.loadModule(path.join(TS_PLUGIN_ROOT, 'issue-markers-3d.tsx'));
const issueCardMod = loader.loadModule(path.join(TS_PLUGIN_ROOT, 'sidebar', 'qc-issue-card.tsx'));
const rulingModalMod = loader.loadModule(path.join(TS_PLUGIN_ROOT, 'sidebar', 'qc-ruling-modal.tsx'));
const createDefectModalMod = loader.loadModule(path.join(TS_PLUGIN_ROOT, 'sidebar', 'qc-create-defect-modal.tsx'));
const issueTrackMod = loader.loadModule(path.join(TS_PLUGIN_ROOT, 'utils', 'issue-track.ts'));
const issueTaxonomyMod = loader.loadModule(path.join(TS_PLUGIN_ROOT, 'utils', 'issue-taxonomy.ts'));

test('computePriorReworkDiff flags micro-edits (<5cm & <2°) and handles ±pi yaw wraparound', () => {
    const prior = [10.0, 2.0, 0.5, 0, 0, Math.PI - 0.01, 4.2, 1.9, 1.6];

    // Wraparound across ±pi (~0.02 rad = ~1.15°) and tiny 2cm position move -> micro-edit!
    const micro = [10.02, 2.0, 0.5, 0, 0, -Math.PI + 0.01, 4.21, 1.9, 1.6];
    const microDiff = issuesListMod.computePriorReworkDiff(prior, micro, 'S1');
    assert.ok(microDiff);
    assert.equal(microDiff.stage, 'S1');
    assert.ok(microDiff.dPosM < 0.05);
    assert.ok(microDiff.dDimM < 0.05);
    assert.ok(microDiff.dYawDeg < 2.0, `Expected wrapped yaw < 2°, got ${microDiff.dYawDeg}`);
    assert.equal(microDiff.isMicroEdit, true);

    // Real position fix (>= 5cm) -> not micro-edit
    const posFix = [10.18, 2.0, 0.5, 0, 0, Math.PI - 0.01, 4.2, 1.9, 1.6];
    const posDiff = issuesListMod.computePriorReworkDiff(prior, posFix, 'S1');
    assert.equal(posDiff.isMicroEdit, false);
    assert.ok(posDiff.dPosM >= 0.17);

    // Real yaw fix (5°) -> not micro-edit
    const yawFix = [10.0, 2.0, 0.5, 0, 0, Math.PI - 0.01 - (5 * Math.PI) / 180, 4.2, 1.9, 1.6];
    const yawDiff = issuesListMod.computePriorReworkDiff(prior, yawFix, 'S0');
    assert.equal(yawDiff.stage, 'S0');
    assert.equal(yawDiff.isMicroEdit, false);
    assert.ok(Math.abs(yawDiff.dYawDeg - 5.0) < 0.01);

    // Invalid inputs return null
    assert.equal(issuesListMod.computePriorReworkDiff([1, 2], posFix, 'S1'), null);
    assert.equal(issuesListMod.computePriorReworkDiff(prior, null, 'S1'), null);
});

test('resolveIssuePriorReworkDiff & shouldShowGhostBox enforce strict QC-only role-gating', () => {
    const trackPos = issueTrackMod.bindIssuePositionToTrack(
        [0, 0, 0, 0, 0, 0, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0],
        42,
    );
    const issue = {
        id: 77,
        frame: 5,
        position: trackPos,
        resolved: false,
        comments: [{ message: '[E3] Tighter box' }],
    };
    const states = [
        {
            objectType: 'track',
            serverID: 42,
            points: [1.5, 2.0, 0.3, 0, 0, 0.2, 4.4, 1.8, 1.6],
        },
    ];
    const posesByStage = {
        S0: { 'track:42:5': [1.0, 2.0, 0.3, 0, 0, 0.2, 4.4, 1.8, 1.6] },
        S1: { 'track:42:5': [1.3, 2.0, 0.3, 0, 0, 0.2, 4.4, 1.8, 1.6] },
    };

    // Strict zero-spillage: Annotator NEVER gets reworkDiff or ghost box
    const annDiff = issuesListMod.resolveIssuePriorReworkDiff(issue, states, posesByStage, false, true);
    assert.equal(annDiff, null);
    assert.equal(
        issuesListMod.resolveIssuePriorReworkDiff(issue, states, posesByStage, true, true),
        null,
    );

    // QC reviewer gets S1 diff (prefers S1 over S0) and shows ghost box
    const qcDiff = issuesListMod.resolveIssuePriorReworkDiff(issue, states, posesByStage, true, false);
    assert.ok(qcDiff);
    assert.equal(qcDiff.stage, 'S1');
    assert.ok(Math.abs(qcDiff.dPosM - 0.2) < 1e-6);
    assert.equal(issuesListMod.shouldShowGhostBox(qcDiff, true, false), true);
    assert.equal(issuesListMod.shouldShowGhostBox(qcDiff, false, false), false);
    assert.equal(issuesListMod.shouldShowGhostBox(qcDiff, true, true), false);
});

test('resolveIssuePriorReworkDiff is role-aware: L1 sees annotator rework, L2 sees only what L1 changed', () => {
    const trackPos = issueTrackMod.bindIssuePositionToTrack(
        [0, 0, 0, 0, 0, 0, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0],
        42,
    );
    const issue = { id: 78, frame: 5, position: trackPos, resolved: false, comments: [{ message: '[E3] Box' }] };
    const p = (x) => [x, 2.0, 0.3, 0, 0, 0.2, 4.4, 1.8, 1.6];
    const s1 = p(1.0); // first submission (round 1)
    const latest = p(1.4); // latest submission (after round-2 rework: +0.4)
    const s2 = p(2.0); // after L1 edits (+0.6)
    const cur = p(2.3); // after L2 -> L1 round trip (+0.3)
    const states = [{ objectType: 'track', serverID: 42, points: cur }];
    const all = { S1: { 'track:42:5': s1 }, S1_LATEST: { 'track:42:5': latest }, S2: { 'track:42:5': s2 } };
    const close = (a, b) => Math.abs(a - b) < 1e-6;

    // L1: rework since the first submission, no L1/L2 lines
    const l1 = issuesListMod.resolveIssuePriorReworkDiff(issue, states, all, true, false, 'l1_qc');
    assert.equal(l1.label, 'Đã sửa so với lần nộp 1');
    assert.ok(close(l1.dPosM, 1.3));
    assert.equal(l1.extra, undefined);

    // L2: ghost = latest annotator submission; "L1 edits" isolates L1 (0.6, not 1.0 incl. rework)
    const l2 = issuesListMod.resolveIssuePriorReworkDiff(issue, states, all, true, false, 'l2_qc');
    assert.equal(l2.label, 'So với bản Annotator nộp');
    assert.deepEqual(l2.priorPoints, latest);
    const byLabel = Object.fromEntries(l2.extra.map((x) => [x.label, x.dPosM]));
    assert.ok(close(byLabel['Chỉnh sửa của QC Lv1'], 0.6));
    assert.ok(close(byLabel['Sau khi QC Lv1 duyệt'], 0.3));

    // Nothing moved after L1 approval: no "Since L1 approval" line
    const atS2 = [{ objectType: 'track', serverID: 42, points: s2 }];
    const l2b = issuesListMod.resolveIssuePriorReworkDiff(issue, atS2, all, true, false, 'dept_head');
    assert.deepEqual(l2b.extra.map((x) => x.label), ['Chỉnh sửa của QC Lv1']);

    // No S2 yet (L1 has not approved): L2 falls back to the L1 view
    const noS2 = { S1: { 'track:42:5': s1 }, S1_LATEST: { 'track:42:5': latest } };
    assert.equal(issuesListMod.resolveIssuePriorReworkDiff(issue, states, noS2, true, false, 'l2_qc').label,
        'Đã sửa so với lần nộp 1');

    // Legacy jobs without S1_LATEST: L1 edits measured from S1
    const legacy = { S1: { 'track:42:5': s1 }, S2: { 'track:42:5': s2 } };
    const l2c = issuesListMod.resolveIssuePriorReworkDiff(issue, states, legacy, true, false, 'l2_qc');
    assert.ok(close(Object.fromEntries(l2c.extra.map((x) => [x.label, x.dPosM]))['Chỉnh sửa của QC Lv1'], 1.0));

    // Annotators never get a diff
    assert.equal(issuesListMod.resolveIssuePriorReworkDiff(issue, states, all, true, true, 'l2_qc'), null);
});

test('build3DIssueMarkers attaches ghostPoints only to selected marker when QC ghost context is active', () => {
    const pos1 = [1, 2, 0.5, 0, 0, 0, 4, 2, 1.5, 0, 0, 0, 10, 0, 0, 0];
    const pos2 = [5, 6, 0.5, 0, 0, 0, 3, 1.5, 1.5, 0, 0, 0, 11, 0, 0, 0];
    const issues = [
        { id: 1, frame: 3, position: pos1, resolved: false, comments: [{ message: '[E3] Pose' }] },
        { id: 2, frame: 3, position: pos2, resolved: false, comments: [{ message: '[E1] Missing' }] },
    ];
    const states = [];
    const ghostCtx = {
        jobId: 99,
        canRenderGhost: true,
        selectedIssueId: 1,
        ghostPointsByIssueId: {
            1: [1.4, 2.0, 0.5, 0, 0, 0.1, 4.0, 2.0, 1.5],
            2: [5.5, 6.0, 0.5, 0, 0, 0.1, 3.0, 1.5, 1.5],
        },
    };

    const qcMarkers = markers3dMod.build3DIssueMarkers(issues, 3, states, {
        ghostContext: ghostCtx,
        jobId: 99,
    });
    assert.equal(qcMarkers.length, 2);
    assert.equal(qcMarkers[0].selected, true);
    assert.deepEqual(qcMarkers[0].ghostPoints, [1.4, 2.0, 0.5, 0, 0, 0.1, 4.0, 2.0, 1.5]);
    assert.equal(qcMarkers[1].selected, false);
    assert.equal(qcMarkers[1].ghostPoints, undefined);

    // Blocked when canRenderGhost is false or job mismatches
    const disabledMarkers = markers3dMod.build3DIssueMarkers(issues, 3, states, {
        ghostContext: { ...ghostCtx, canRenderGhost: false },
        jobId: 99,
    });
    assert.equal(disabledMarkers[0].selected, false);
    assert.equal(disabledMarkers[0].ghostPoints, undefined);

    markers3dMod.setIssueGhostContext({ ...ghostCtx, canRenderGhost: false });
    assert.equal(markers3dMod.getIssueGhostContext(), null);

    // "Hide closed issues" never hides the issue the reviewer opened (L2 audits closed issues)
    const closed = issues.map((iss) => ({ ...iss, resolved: true }));
    const hiddenClosed = markers3dMod.build3DIssueMarkers(closed, 3, states, {
        ghostContext: ghostCtx,
        jobId: 99,
        issuesResolvedHidden: true,
    });
    assert.deepEqual(hiddenClosed.map((m) => m.id), [1]);
    assert.ok(Array.isArray(hiddenClosed[0].ghostPoints));
    const noSelection = markers3dMod.build3DIssueMarkers(closed, 3, states, {
        ghostContext: { ...ghostCtx, selectedIssueId: null },
        jobId: 99,
        issuesResolvedHidden: true,
    });
    assert.equal(noSelection.length, 0);

    // 3-float unbound pin markers are rendered and non-finite coordinates are skipped (M3)
    const pinMarkers = markers3dMod.build3DIssueMarkers(
        [
            { id: 101, frame: 3, resolved: false, position: [12.5, -3.2, 0.9], comments: [{ message: '[EXI-MISS][major] pin' }] },
            { id: 102, frame: 3, resolved: false, position: [Number.NaN, 1.0, 2.0], comments: [{ message: '[EXI-MISS][major] nan' }] },
            { id: 103, frame: 3, resolved: false, position: [3.5, -1.5], comments: [{ message: '[EXI-MISS][major] fallback2d' }] },
        ],
        3,
        [],
        {},
    );
    assert.equal(pinMarkers.length, 2);
    assert.deepEqual(pinMarkers[0].position, [12.5, -3.2, 0.9]);
    assert.deepEqual(pinMarkers[1].position, [3.5, -1.5, 0]);
});

test('Role-gating hides root_cause, reworkDiff, and raw E1-E6 prefixes from annotator', () => {
    const qcOpts = issuesListMod.getCategoryFilterOptions(false);
    const annOpts = issuesListMod.getCategoryFilterOptions(true);
    assert.equal(qcOpts[0].label, 'Tất cả nhóm lỗi');
    assert.equal(annOpts[0].label, 'Tất cả nhóm lỗi');
    assert.ok(qcOpts.some((o) => o.value === 'E3' && o.label.startsWith('E3 ·')));
    assert.ok(annOpts.every((o) => !/\bE[1-6]\b/.test(o.label)));

    const diff = { stage: 'S1', dPosM: 0.25, dDimM: 0.01, dYawDeg: 3.1, isMicroEdit: false, priorPoints: [0, 0, 0, 0, 0, 0, 1, 1, 1] };
    assert.deepEqual(
        issueCardMod.getVisibleCardMetaForRole(true, diff, 'annotator_error'),
        { visibleReworkDiff: null, visibleRootCause: '' },
    );
    assert.deepEqual(
        issueCardMod.getVisibleCardMetaForRole(false, diff, 'annotator_error'),
        { visibleReworkDiff: diff, visibleRootCause: 'annotator_error' },
    );

    assert.equal(rulingModalMod.formatRootCauseLabel('annotator_error'), 'Lỗi gán nhãn');
    assert.equal(rulingModalMod.formatRootCauseLabel('prelabel_bias'), 'Sai lệch tiền nhãn');

    const rawPrecedent = {
        issue_id: 12,
        job_id: 5,
        task_id: 2,
        frame: 4,
        track_id: 9,
        defect_code: 'E2',
        ruling_label: 'Car',
        ruling_attributes: { occluded: 'true' },
        ruling_note: 'Confirmed sedan',
        root_cause: 'annotator_error',
    };
    const annRow = issuesListMod.sanitizePrecedentRow(rawPrecedent, true);
    assert.equal(annRow.root_cause, '');
    assert.equal(annRow.defect_code, '');
    assert.equal(annRow.ruling_label, 'Car');

    const qcRow = issuesListMod.sanitizePrecedentRow(rawPrecedent, false);
    assert.equal(qcRow.root_cause, 'annotator_error');
    assert.equal(qcRow.defect_code, 'E2');
});

test('filterAndSortQcIssues & groupQcIssuesByTrack support search, E1-E6 filter, sort, and track grouping', () => {
    const posT7 = issueTrackMod.bindIssuePositionToTrack([0, 0, 0, 0, 0, 0, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0], 7);
    const posT3 = issueTrackMod.bindIssuePositionToTrack([0, 0, 0, 0, 0, 0, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0], 3);
    const posUnbound = [0, 0, 0, 0, 0, 0, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0];

    const issues = [
        { id: 10, frame: 8, position: posT7, resolved: false, comments: [{ message: '[E3] Yaw tilted' }] },
        { id: 11, frame: 2, position: posT3, resolved: false, comments: [{ message: '[E1] Missing car' }] },
        { id: 12, frame: 5, position: posT7, resolved: false, comments: [{ message: '[E3] Dimension off' }] },
        { id: 13, frame: 1, position: posUnbound, resolved: false, comments: [{ message: '[E5] Scene violation' }] },
    ];

    // Defect category filter E3
    const e3Only = issuesListMod.filterAndSortQcIssues(issues, { defectCategoryFilter: 'E3', sortBy: 'frame' });
    assert.deepEqual(e3Only.map((i) => i.id), [12, 10]);

    // Search by track ID
    const track3 = issuesListMod.filterAndSortQcIssues(issues, { searchQuery: 'track #3' });
    assert.deepEqual(track3.map((i) => i.id), [11]);

    // Sort by track puts track 3, track 7, and unbound last
    const byTrack = issuesListMod.filterAndSortQcIssues(issues, { sortBy: 'track' });
    assert.deepEqual(byTrack.map((i) => i.id), [11, 12, 10, 13]);

    // Group by track
    const groups = issuesListMod.groupQcIssuesByTrack(byTrack);
    assert.equal(groups.length, 3);
    assert.equal(groups[0].title, 'Track #3');
    assert.deepEqual(groups[0].issues.map((i) => i.id), [11]);
    assert.equal(groups[1].title, 'Track #7');
    assert.deepEqual(groups[1].issues.map((i) => i.id), [12, 10]);
    assert.equal(groups[2].title, 'Đám mây điểm / Chung');
    assert.deepEqual(groups[2].issues.map((i) => i.id), [13]);
});

test('3D patch uses separate ISSUE_GHOST_NAME group outside ringScale & UI files contain zero screenshot APIs', () => {
    const patchText = fs.readFileSync(path.join(ROOT_DIR, 'patches', '01-issues-3d.patch'), 'utf8');
    assert.ok(patchText.includes("const ISSUE_GHOST_NAME = 'issueGhostBoxes';"));
    assert.ok(patchText.includes('ghostGroup.name = consts.ISSUE_GHOST_NAME;'));
    assert.ok(!patchText.includes('issueGhostBoxes') === false);

    // Ensure strict privacy (zero canvas.toDataURL / screenshot calls) across our owned UI files
    const ownedUiFiles = [
        path.join(TS_PLUGIN_ROOT, 'issue-markers-3d.tsx'),
        path.join(TS_PLUGIN_ROOT, 'issues-list-qc.tsx'),
        path.join(TS_PLUGIN_ROOT, 'sidebar', 'qc-issue-card.tsx'),
        path.join(TS_PLUGIN_ROOT, 'sidebar', 'qc-ruling-modal.tsx'),
        path.join(TS_PLUGIN_ROOT, 'sidebar', 'qc-create-defect-modal.tsx'),
        path.join(TS_PLUGIN_ROOT, 'sidebar', 'qc-role-header.tsx'),
    ];
    for (const file of ownedUiFiles) {
        const content = fs.readFileSync(file, 'utf8');
        assert.ok(!content.includes('toDataURL'), `Forbidden toDataURL found in ${file}`);
        assert.ok(!/captureScreenshot|takeScreenshot|getScreenshot/i.test(content), `Forbidden screenshot helper in ${file}`);
    }

    const issuesListSource = fs.readFileSync(path.join(TS_PLUGIN_ROOT, 'issues-list-qc.tsx'), 'utf8');
    assert.ok(
        !issuesListSource.includes('switchIssuesResolvedHiddenFlag'),
        'Deep-link handler must use reviewActions.switchIssuesHiddenResolvedFlag, not switchIssuesResolvedHiddenFlag',
    );
    assert.ok(
        issuesListSource.includes('reviewActions.switchIssuesHiddenResolvedFlag(false)'),
        'Deep-link handler must unhide resolved issues via reviewActions.switchIssuesHiddenResolvedFlag(false)',
    );
});

test('deriveFlagTriggerState enforces 4-role isolation for + Flag Defect vs + Flag Unclear vs Dept Head', () => {
    const { deriveFlagTriggerState } = issuesListMod;

    // L1 QC: enabled at pre_qc, annotator, l1_qc; visible-disabled at higher tiers (l2_qc / dept_head) & completed
    const l1AtPreQc = deriveFlagTriggerState({ userRole: 'l1_qc', pipelineStep: 'pre_qc' });
    assert.equal(l1AtPreQc.visible, true);
    assert.equal(l1AtPreQc.enabled, true);
    assert.equal(l1AtPreQc.label, '+ Báo lỗi');
    assert.equal(l1AtPreQc.className, 'cvat-qc-create-defect-btn');

    const l1AtL1 = deriveFlagTriggerState({ userRole: 'l1_qc', pipelineStep: 'l1_qc' });
    assert.equal(l1AtL1.visible, true);
    assert.equal(l1AtL1.enabled, true);

    const l1AtAnnotator = deriveFlagTriggerState({ userRole: 'l1_qc', pipelineStep: 'annotator' });
    assert.equal(l1AtAnnotator.visible, true);
    assert.equal(l1AtAnnotator.enabled, true);

    const l1AtDeptHead = deriveFlagTriggerState({ userRole: 'l1_qc', pipelineStep: 'dept_head' });
    assert.equal(l1AtDeptHead.visible, true);
    assert.equal(l1AtDeptHead.enabled, false);
    assert.match(l1AtDeptHead.tooltip, /PM/);

    const l1AtCompleted = deriveFlagTriggerState({ userRole: 'l1_qc', pipelineStep: 'completed' });
    assert.equal(l1AtCompleted.visible, true);
    assert.equal(l1AtCompleted.enabled, false);
    assert.match(l1AtCompleted.tooltip, /Hoàn tất/);

    // L2 QC: enabled at l2_qc and subordinate steps (l1_qc, annotator); visible-disabled at dept_head
    const l2AtL2 = deriveFlagTriggerState({ userRole: 'l2_qc', pipelineStep: 'l2_qc' });
    assert.equal(l2AtL2.visible, true);
    assert.equal(l2AtL2.enabled, true);
    assert.equal(l2AtL2.label, '+ Báo lỗi');
    assert.equal(l2AtL2.className, 'cvat-qc-create-defect-btn');

    const l2AtL1 = deriveFlagTriggerState({ userRole: 'l2_qc', pipelineStep: 'l1_qc' });
    assert.equal(l2AtL1.visible, true);
    assert.equal(l2AtL1.enabled, true);

    const l2AtDeptHead = deriveFlagTriggerState({ userRole: 'l2_qc', pipelineStep: 'dept_head' });
    assert.equal(l2AtDeptHead.visible, true);
    assert.equal(l2AtDeptHead.enabled, false);
    assert.match(l2AtDeptHead.tooltip, /PM/);

    // Annotator: NEVER sees + Flag Defect; sees + Flag Unclear (enabled only at annotator with canEditAnnotations)
    const annActive = deriveFlagTriggerState({
        userRole: 'annotator',
        pipelineStep: 'annotator',
        canEditAnnotations: true,
    });
    assert.equal(annActive.visible, true);
    assert.equal(annActive.enabled, true);
    assert.equal(annActive.label, '+ Báo chưa rõ');
    assert.equal(annActive.className, 'cvat-qc-create-escalation-btn');

    const annLocked = deriveFlagTriggerState({
        userRole: 'annotator',
        pipelineStep: 'l1_qc',
        canEditAnnotations: false,
    });
    assert.equal(annLocked.visible, true);
    assert.equal(annLocked.enabled, false);
    assert.equal(annLocked.label, '+ Báo chưa rõ');

    // Dept Head gets "+ Báo lỗi" enabled at dept_head step and disabled out-of-turn; unassigned never sees it
    const dhActive = deriveFlagTriggerState({ userRole: 'dept_head', pipelineStep: 'dept_head' });
    assert.deepEqual(dhActive, {
        visible: true,
        enabled: true,
        kind: 'qc_defect',
        label: '+ Báo lỗi',
        tooltip: 'Tạo lỗi 3D trên hộp/track hoặc báo thiếu đối tượng tại frame hiện tại',
        className: 'cvat-qc-create-defect-btn',
    });

    for (const step of ['pre_qc', 'annotator', 'l1_qc', 'l2_qc', 'dept_head']) {
        const dhStep = deriveFlagTriggerState({ userRole: 'dept_head', pipelineStep: step });
        assert.equal(dhStep.visible, true);
        assert.equal(dhStep.enabled, true, `Dept Head trigger must be enabled hierarchically at ${step}`);
        assert.equal(dhStep.kind, 'qc_defect');
        assert.equal(dhStep.label, '+ Báo lỗi');
    }

    const dhCompleted = deriveFlagTriggerState({ userRole: 'dept_head', pipelineStep: 'completed' });
    assert.equal(dhCompleted.visible, true);
    assert.equal(dhCompleted.enabled, false, 'Dept Head trigger must be disabled at completed');

    for (const step of ['pre_qc', 'annotator', 'l1_qc', 'l2_qc', 'dept_head', 'completed']) {
        const none = deriveFlagTriggerState({ userRole: null, pipelineStep: step });
        assert.equal(none.visible, false);
        assert.equal(none.kind, 'none');
    }
});

test('computeJobDefectProgress computes Closed X/Y (Z%) and Open / Fixed / Reopened / Disputed-Escalated counts', () => {
    const empty = issuesListMod.computeJobDefectProgress([]);
    assert.equal(empty.total, 0);
    assert.equal(empty.closed, 0);
    assert.equal(empty.closedPct, 0);
    assert.equal(empty.summaryLabel, 'Đã đóng 0/0 (0%)');

    const issues = [
        // 1. Closed (resolved)
        { id: 1, frame: 0, resolved: true, comments: [{ message: '[GEO-SIZE] Bad size' }, { message: '[RESOLVED] Accepted' }] },
        // 2. Dismissed Prelabel FP (excluded from job defect denominator)
        { id: 2, frame: 0, resolved: true, comments: [{ message: '[E1][REF:preqc:1] Box' }, { message: '[PRELABEL-FP] Lidar noise' }] },
        // 3. Open actionable defect
        { id: 3, frame: 1, resolved: false, comments: [{ message: '[GEO-HDG] Flipped heading' }] },
        // 4. Fixed (Addressed awaiting QC verification)
        { id: 4, frame: 2, resolved: false, comments: [{ message: '[CLS-LABEL] Wrong class' }, { message: '[ADDRESSED] Fixed across track' }] },
        // 5. Reopened
        { id: 5, frame: 3, resolved: false, comments: [{ message: '[GEO-POS] Offset' }, { message: '[REOPENED] Still off by 20cm' }] },
        // 6. Disputed by annotator
        { id: 6, frame: 4, resolved: false, comments: [{ message: '[EXI-EXTRA] Ghost box' }, { message: '[ADDRESSED] Dispute: Valid parked scooter' }] },
        // 7. Unclear escalation from annotator
        { id: 7, frame: 5, resolved: false, comments: [{ message: '[CLS-UNCL] Unclear class [PARAMS:sub_code=CLS-UNCL;unclear_aspect=class]' }] },
    ];

    const prog = issuesListMod.computeJobDefectProgress(issues);
    assert.equal(prog.total, 6);
    assert.equal(prog.closed, 1);
    assert.equal(prog.open, 1);
    assert.equal(prog.fixed, 1);
    assert.equal(prog.reopened, 1);
    assert.equal(prog.disputedEscalated, 2);
    assert.equal(prog.closed + prog.open + prog.fixed + prog.reopened + prog.disputedEscalated, prog.total);
    assert.equal(prog.closedPct, Math.round((1 / 6) * 100));
    assert.equal(prog.summaryLabel, 'Đã đóng 1/6 (17%)');
});

test('invalidateIssueTaxonomyCache clears per-job and global caches so custom codes appear immediately', async () => {
    const core = getCore();
    const prevServer = core.server;
    const prevConfig = core.config;
    let callCount = 0;
    let includeCustomCode = false;

    core.config = core.config || { backendAPI: '/api' };
    core.server = {
        request: async (_url, opts) => {
            callCount += 1;
            const jobId = opts?.params?.job_id;
            const baseCodes = [
                { code: 'GEO-SIZE', name: 'bad_size', category: 'GEO', owner: 'annotator', severity: 'major' },
            ];
            if (includeCustomCode && jobId === 15) {
                baseCodes.push({
                    code: 'GEO-BUMPER_GAP',
                    name: 'bumper_gap',
                    category: 'GEO',
                    owner: 'annotator',
                    severity: 'critical',
                });
            }
            return {
                data: {
                    codes: baseCodes,
                    can_flag: true,
                    user_role: 'l1_qc',
                    can_flag_defects: true,
                },
            };
        },
    };

    try {
        issueTaxonomyMod.invalidateIssueTaxonomyCache();
        const t1 = await issueTaxonomyMod.fetchIssueTaxonomy(15, 42);
        const t1Cached = await issueTaxonomyMod.fetchIssueTaxonomy(15, 42);
        const tOtherJob = await issueTaxonomyMod.fetchIssueTaxonomy(16, 42);
        assert.equal(callCount, 2);
        assert.equal(t1.codes.length, 1);
        assert.equal(t1Cached.codes.length, 1);
        assert.equal(tOtherJob.codes.length, 1);

        // Add custom defect code on server and invalidate job 15 only
        includeCustomCode = true;
        issueTaxonomyMod.invalidateIssueTaxonomyCache(15);

        // Job 16 stays cached; Job 15 re-fetches and immediately surfaces GEO-BUMPER_GAP in modal catalog
        await issueTaxonomyMod.fetchIssueTaxonomy(16, 42);
        assert.equal(callCount, 2);

        const t1Refreshed = await issueTaxonomyMod.fetchIssueTaxonomy(15, 42);
        assert.equal(callCount, 3);
        assert.ok(t1Refreshed.codes.some((c) => c.code === 'GEO-BUMPER_GAP'));

        const cats = createDefectModalMod.buildModalDefectCategories(t1Refreshed, true);
        const e3 = cats.find((c) => c.code === 'E3');
        assert.ok(e3 && e3.defects.some((d) => d.code === 'GEO-BUMPER_GAP' && d.severity === 'critical'));
    } finally {
        core.server = prevServer;
        core.config = prevConfig;
        issueTaxonomyMod.invalidateIssueTaxonomyCache();
    }
});

test('QcCreateDefectModal enforces role isolation, E1-E6 catalog, duplicate protection, and zero E1-E6 leakage in Mode B', () => {
    const {
        canOpenCreateDefectModal,
        buildFrameCuboidOptions,
        resolveDefaultCuboidClientId,
        resolveDefaultPointCoords,
        buildModalDefectCategories,
        collectOpenCodesForObject,
        buildCreateDefectPayload,
    } = createDefectModalMod;

    // Strict modal authorization
    assert.equal(canOpenCreateDefectModal('qc_defect', 'l1_qc'), true);
    assert.equal(canOpenCreateDefectModal('qc_defect', 'l2_qc'), true);
    assert.equal(canOpenCreateDefectModal('qc_defect', 'annotator'), false);
    assert.equal(canOpenCreateDefectModal('qc_defect', 'dept_head'), true);
    assert.equal(canOpenCreateDefectModal('qc_defect', null), false);

    assert.equal(canOpenCreateDefectModal('annotator_escalation', 'annotator'), true);
    assert.equal(canOpenCreateDefectModal('annotator_escalation', 'l1_qc'), false);
    assert.equal(canOpenCreateDefectModal('annotator_escalation', 'l2_qc'), false);
    assert.equal(canOpenCreateDefectModal('annotator_escalation', 'dept_head'), false);

    // Frame cuboid options & activatedStateID auto-default
    const states = [
        { clientID: 4, serverID: 104, objectType: 'track', shapeType: 'cuboid', outside: false, label: { name: 'Vehicle' }, points: [12.345, -3.21, 0.85, 0, 0, 0.1, 4.5, 1.9, 1.6] },
        { clientID: 9, serverID: 209, objectType: 'shape', shapeType: 'cuboid', outside: false, label: { name: 'Pedestrian' }, points: [5, 1, 0.2, 0, 0, 0, 0.8, 0.8, 1.7] },
        { clientID: 12, serverID: null, objectType: 'track', shapeType: 'cuboid', outside: false, label: { name: 'Vehicle' }, points: [1, 1, 1, 0, 0, 0, 4, 2, 1.5] },
    ];
    const opts = buildFrameCuboidOptions(states);
    assert.equal(opts.length, 3);
    assert.equal(opts[0].displayLabel, 'Track #104 · Vehicle (client #4)');
    assert.equal(resolveDefaultCuboidClientId(opts, 9), 9);
    assert.equal(resolveDefaultCuboidClientId(opts, 12), 4); // unsaved falls back to first saved
    assert.deepEqual(resolveDefaultPointCoords(opts[0]), [12.35, -3.21, 0.85]);
    assert.deepEqual(resolveDefaultPointCoords(null), [10, 0, 0]);

    // Categories E3, E1, E2, E4, E5, E6 for track vs shape (E6 omitted on shape)
    const trackCats = buildModalDefectCategories(null, true);
    assert.deepEqual(
        trackCats.map((c) => c.title),
        ['E3 Hình học', 'E1 Tồn tại', 'E2 Phân lớp', 'E4 Thuộc tính', 'E5 Logic', 'E6 Theo vết'],
    );
    const shapeCats = buildModalDefectCategories(null, false);
    assert.ok(!shapeCats.some((c) => c.code === 'E6'));

    // Duplicate detection on bound cuboid blocks duplicate sub-code submission
    const boundPos = issueTrackMod.bindIssuePositionToTrack([0, 0, 0, 0, 0, 0, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0], 104);
    const openIssues = [
        { id: 88, frame: 2, resolved: false, position: boundPos, comments: [{ message: '[E3][major] Dimensions (LWH) [PARAMS:sub_code=GEO-SIZE]' }] },
    ];
    const openMap = collectOpenCodesForObject(openIssues, 104, null);
    assert.equal(openMap.get('GEO-SIZE'), 88);

    const dupRes = buildCreateDefectPayload({
        mode: 'qc_defect',
        userRole: 'l1_qc',
        frame: 2,
        targetType: 'cuboid',
        selectedCuboid: opts[0],
        selectedCategoryCode: 'E3',
        selectedDefect: { code: 'GEO-SIZE', label: 'Sai kích thước (Dài-Rộng-Cao)', severity: 'major' },
        scope: 'track',
        taxonomy: null,
        openCodeMap: openMap,
    });
    assert.equal(dupRes.ok, false);
    assert.match(dupRes.error, /#88/);

    // Valid cuboid CLS-LABEL on 3D track always propagates full track (no frames span); severity comes from the definition
    const clsRes = buildCreateDefectPayload({
        mode: 'qc_defect',
        userRole: 'l1_qc',
        frame: 7,
        targetType: 'cuboid',
        selectedCuboid: opts[0],
        selectedCategoryCode: 'E2',
        selectedDefect: { code: 'CLS-LABEL', label: 'Sai phân lớp', severity: 'critical' },
        scope: 'frame',
        expectedClass: 'Pedestrian',
        note: 'Clearly a person on sidewalk',
        taxonomy: null,
        openCodeMap: openMap,
    });
    assert.equal(clsRes.ok, true);
    assert.equal(clsRes.payload.trackServerID, 104);
    assert.equal(clsRes.payload.frames, undefined);
    assert.equal(clsRes.payload.severity, 'critical');
    assert.match(clsRes.payload.message, /toàn track/);
    assert.equal(clsRes.payload.params.expected_class, 'Pedestrian');
    assert.equal(clsRes.payload.params.sub_code, 'CLS-LABEL');

    // Valid Missing Object in Frame (EXI-MISS)
    const missRes = buildCreateDefectPayload({
        mode: 'qc_defect',
        userRole: 'l2_qc',
        frame: 7,
        targetType: 'point',
        selectedCuboid: null,
        coords: [14.2, -2.5, 0.4],
        expectedClass: 'Two-wheels',
        visibility: 'lidar',
        note: 'Cyclist cluster in right lane',
        taxonomy: null,
    });
    assert.equal(missRes.ok, true);
    assert.equal(missRes.payload.code, 'EXI-MISS');
    assert.equal(missRes.payload.params.visibility, 'lidar');
    assert.equal(missRes.payload.params.expected_class, 'Two-wheels');

    // Valid Annotator Escalation (CLS-UNCL) & role rejection if annotator tries qc_defect
    const blockedAnnDefect = buildCreateDefectPayload({
        mode: 'qc_defect',
        userRole: 'annotator',
        frame: 7,
        targetType: 'point',
        selectedCuboid: null,
        taxonomy: null,
    });
    assert.equal(blockedAnnDefect.ok, false);

    const annEsc = buildCreateDefectPayload({
        mode: 'annotator_escalation',
        userRole: 'annotator',
        frame: 7,
        targetType: 'cuboid',
        selectedCuboid: opts[0],
        escalationKind: 'unclear',
        unclearAspect: 'both',
        visibility: 'context_image',
        note: 'Occluded trailer vs truck',
        taxonomy: null,
    });
    assert.equal(annEsc.ok, true);
    assert.equal(annEsc.payload.code, 'CLS-UNCL');
    assert.equal(annEsc.payload.params.unclear_aspect, 'both');
    assert.equal(annEsc.payload.params.visibility, 'context_image');
});

test('QcCreateDefectModal edit-mode helpers extract notes idempotently, synthesize off-frame cuboids, and build edit payloads', () => {
    const {
        extractEditableNoteFromMessage,
        deriveInitialEditModalState,
        collectOpenCodesForObject,
        buildFrameCuboidOptions,
        buildCreateDefectPayload,
    } = createDefectModalMod;

    // 1. Idempotent note extraction for generated cuboid & missing-object messages
    assert.equal(
        extractEditableNoteFromMessage('[E3][major] Dimensions (LWH) (GEO-SIZE) — check & fix across full track: Roof rack clipped [PARAMS:sub_code=GEO-SIZE]'),
        'Roof rack clipped',
    );
    assert.equal(
        extractEditableNoteFromMessage('[E3][major] Dimensions (LWH) (GEO-SIZE) — check & fix across full track [PARAMS:sub_code=GEO-SIZE]'),
        '',
    );
    assert.equal(
        extractEditableNoteFromMessage('[E1][major] Missing object (Pedestrian) at (14.0, -2.5, 0.4)m [seen/estimated: LiDAR] — track across all visible frames: Near curb [PARAMS:sub_code=EXI-MISS;visibility=lidar;expected_class=Pedestrian]'),
        'Near curb',
    );

    const states = [
        { clientID: 4, serverID: 104, objectType: 'track', shapeType: 'cuboid', outside: false, label: { name: 'Vehicle' }, points: [12.345, -3.21, 0.85, 0, 0, 0.1, 4.5, 1.9, 1.6] },
    ];
    const opts = buildFrameCuboidOptions(states);

    // 2. deriveInitialEditModalState on-frame cuboid match with [FRAMES:3-5]
    const bound104Pos = issueTrackMod.bindIssuePositionToTrack([1, 2, 0.5, 0, 0, 0, 4, 2, 1.5, 0, 0, 0, 0, 0, 0, 0], 104);
    const onFrameIssue = {
        id: 88,
        frame: 3,
        resolved: false,
        position: bound104Pos,
        comments: [{
            id: 1,
            message: '[E2][critical] Wrong class (should be Pedestrian) — fix across frame F3-5 only: Sidewalk person [FRAMES:3-5] [PARAMS:sub_code=CLS-LABEL;expected_class=Pedestrian]',
        }],
    };
    const initOnFrame = deriveInitialEditModalState(onFrameIssue, opts);
    assert.equal(initOnFrame.targetType, 'cuboid');
    assert.equal(initOnFrame.selectedCuboidId, 4);
    assert.equal(initOnFrame.syntheticCuboidOption, null);
    assert.equal(initOnFrame.selectedCategory, 'E2');
    assert.equal(initOnFrame.selectedDefectCode, 'CLS-LABEL');
    assert.equal(initOnFrame.severity, 'critical');
    assert.equal(initOnFrame.scope, 'track');
    assert.equal(initOnFrame.expectedClass, 'Pedestrian');
    assert.equal(initOnFrame.note, 'Sidewalk person');
    assert.deepEqual(initOnFrame.existingFrameSpan, [3, 5]);

    // 3. Off-frame bound track synthesizes saved FrameCuboidOption fallback
    const bound555Pos = issueTrackMod.bindIssuePositionToTrack([5, 6, 1, 0, 0, 0, 4, 2, 1.5, 0, 0, 0, 0, 0, 0, 0], 555);
    const offFrameIssue = {
        id: 89,
        frame: 9,
        resolved: false,
        position: bound555Pos,
        comments: [{
            id: 2,
            message: '[E3][major] Heading Flipped (GEO-HDG) — check & fix across full track [PARAMS:sub_code=GEO-HDG]',
        }],
    };
    const initOffFrame = deriveInitialEditModalState(offFrameIssue, opts);
    assert.equal(initOffFrame.targetType, 'cuboid');
    assert.ok(initOffFrame.syntheticCuboidOption);
    assert.equal(initOffFrame.syntheticCuboidOption.saved, true);
    assert.equal(initOffFrame.syntheticCuboidOption.serverID, 555);
    assert.equal(initOffFrame.selectedCuboidId, initOffFrame.syntheticCuboidOption.clientID);
    assert.equal(initOffFrame.scope, 'track');
    assert.equal(initOffFrame.note, '');

    // 4. Unbound EXI-MISS 3D point issue
    const missIssue = {
        id: 90,
        frame: 4,
        resolved: false,
        position: [14.2, -2.5, 0.4, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0],
        comments: [{
            id: 3,
            message: '[E1][major] Missing object (Two-wheels) at (14.2, -2.5, 0.4)m [seen/estimated: LiDAR] — track across all visible frames: Cyclist cluster [PARAMS:sub_code=EXI-MISS;visibility=lidar;expected_class=Two-wheels]',
        }],
    };
    const initMiss = deriveInitialEditModalState(missIssue, opts);
    assert.equal(initMiss.targetType, 'point');
    assert.deepEqual(initMiss.coords, [14.2, -2.5, 0.4]);
    assert.equal(initMiss.visibility, 'lidar');
    assert.equal(initMiss.expectedClass, 'Two-wheels');
    assert.equal(initMiss.note, 'Cyclist cluster');

    // 5. collectOpenCodesForObject excludes editingIssueId so keeping own code is valid, while other open code still collides
    const sameObjIssues = [
        { id: 88, frame: 2, resolved: false, position: bound104Pos, comments: [{ message: '[E3][major] Dimensions [PARAMS:sub_code=GEO-SIZE]' }] },
        { id: 91, frame: 2, resolved: false, position: bound104Pos, comments: [{ message: '[E3][major] Heading [PARAMS:sub_code=GEO-HDG]' }] },
    ];
    const exclMap = collectOpenCodesForObject(sameObjIssues, 104, null, 88);
    assert.equal(exclMap.has('GEO-SIZE'), false);
    assert.equal(exclMap.get('GEO-HDG'), 91);

    const keepOwnOk = buildCreateDefectPayload({
        mode: 'qc_defect',
        editingIssueId: 88,
        userRole: 'l1_qc',
        frame: 3,
        targetType: 'cuboid',
        selectedCuboid: opts[0],
        selectedCategoryCode: 'E3',
        selectedDefect: { code: 'GEO-SIZE', label: 'Dimensions (LWH)', severity: 'major' },
        scope: 'track',
        note: 'Roof rack clipped',
        taxonomy: null,
        openCodeMap: exclMap,
    });
    assert.equal(keepOwnOk.ok, true);
    assert.equal(keepOwnOk.payload.editingIssueId, 88);
    assert.equal(keepOwnOk.payload.severity, 'major');
    assert.deepEqual(keepOwnOk.payload.frames, []);
    // Note round-trips back identically
    assert.equal(extractEditableNoteFromMessage(`[E3][minor] ${keepOwnOk.payload.message}`), 'Roof rack clipped');

    // Editing a 3D track always clears any legacy frame span ([]) so defect propagates full track
    const keepSpanOk = buildCreateDefectPayload({
        mode: 'qc_defect',
        editingIssueId: 88,
        existingFrameSpan: [3, 5],
        userRole: 'dept_head',
        frame: 3,
        targetType: 'cuboid',
        selectedCuboid: opts[0],
        selectedCategoryCode: 'E3',
        selectedDefect: { code: 'GEO-SIZE', label: 'Dimensions (LWH)', severity: 'major' },
        scope: 'frame',
        taxonomy: null,
        openCodeMap: exclMap,
    });
    assert.equal(keepSpanOk.ok, true);
    assert.equal(keepSpanOk.payload.severity, 'major');

    // Live taxonomy severity wins over the static catalog severity (definition is authoritative)
    const taxWins = buildCreateDefectPayload({
        mode: 'qc_defect',
        userRole: 'l1_qc',
        frame: 3,
        targetType: 'cuboid',
        selectedCuboid: opts[0],
        selectedCategoryCode: 'E3',
        selectedDefect: { code: 'GEO-YAW', label: 'Yaw', severity: 'critical' },
        scope: 'track',
        taxonomy: { codes: [{ code: 'GEO-YAW', severity: 'minor', owner: 'annotator' }] },
        openCodeMap: new Map(),
    });
    assert.equal(taxWins.ok, true);
    assert.equal(taxWins.payload.severity, 'minor');
    assert.deepEqual(keepSpanOk.payload.frames, []);

    const collideOtherFail = buildCreateDefectPayload({
        mode: 'qc_defect',
        editingIssueId: 88,
        userRole: 'l2_qc',
        frame: 3,
        targetType: 'cuboid',
        selectedCuboid: opts[0],
        selectedCategoryCode: 'E3',
        selectedDefect: { code: 'GEO-HDG', label: 'Heading Flipped', severity: 'major' },
        scope: 'track',
        taxonomy: null,
        openCodeMap: exclMap,
    });
    assert.equal(collideOtherFail.ok, false);
    assert.match(collideOtherFail.error, /#91/);
});

test('computeSamplingDerivedMetrics tracks faulty multi-frame track progress and keeps incomplete target visible', () => {
    const { computeSamplingDerivedMetrics } = loader.loadModule(path.join(TS_PLUGIN_ROOT, 'sidebar', 'qc-types.ts'));

    const samplingPayload = {
        job_id: 15,
        dimension: '3d',
        policy: 'block',
        qc_tier: 'annotator',
        review_round: 1,
        total_frames: 10,
        required_frames: 10,
        target_sample_frames: [],
        inspected_frames: 1,
        inspected_frame_numbers: [0],
        defective_sampled_frames: 0,
        sample_defect_rate: 0,
        max_defective_sample_rate: 0.2,
        min_dwell_ms: 400,
        rework_recommended: false,
        lot_rejected: false,
        passed: false,
        total_cuboids: 2,
        required_cuboids: 2,
        inspected_cuboids: 1,
        annotator_required_cuboids: 2,
        annotator_inspected_cuboids: 1,
        annotator_threshold_met: false,
        faulty_track_checks: [
            {
                track_id: 10,
                label: 'Car',
                total_frames: 5,
                checked_frames: 1,
                missing_frames: [1, 2, 3, 4],
                complete: false,
            },
        ],
        faulty_track_frames_complete: false,
        uninspected_target_cuboids: [
            { key: 't:10', kind: 'track', object_id: 10, frame: 1, label: 'Car' },
        ],
    };

    const metrics = computeSamplingDerivedMetrics(
        samplingPayload,
        new Set(['t:10']),
        new Set([0]),
        'annotator',
    );
    assert.equal(metrics.faultyTrackFramesComplete, false);
    assert.equal(metrics.incompleteFaultyTrackFramesCount, 4);
    assert.equal(metrics.faultyTrackChecks.length, 1);
    assert.equal(metrics.uninspectedTargets.length, 1);
    assert.equal(metrics.uninspectedTargets[0].frame, 1);
});
