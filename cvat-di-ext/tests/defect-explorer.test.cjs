const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { createRequire } = require('node:module');

const testsDir = __dirname;
const extRoot = path.resolve(testsDir, '..');
const cvatDir = path.resolve(
    process.env.CVAT_DIR || '/media/bang/Work/projects/cvat-base',
);
const ts = createRequire(path.join(cvatDir, 'package.json'))('typescript');

const tempBuildDir = fs.mkdtempSync(path.join(os.tmpdir(), 'defect-explorer-test-'));

function compileDefectExplorerModule() {
    const sourceMap = {
        'utils/issue-params': path.join(extRoot, 'ui/plugin/src/ts/utils/issue-params.ts'),
        './issue-params': path.join(extRoot, 'ui/plugin/src/ts/utils/issue-params.ts'),
        'utils/issue-track': path.join(extRoot, 'ui/plugin/src/ts/utils/issue-track.ts'),
        '../utils/issue-track': path.join(extRoot, 'ui/plugin/src/ts/utils/issue-track.ts'),
        'utils/issue-resolution': path.join(extRoot, 'ui/plugin/src/ts/utils/issue-resolution.ts'),
        './issue-resolution': path.join(extRoot, 'ui/plugin/src/ts/utils/issue-resolution.ts'),
        '../utils/issue-resolution': path.join(extRoot, 'ui/plugin/src/ts/utils/issue-resolution.ts'),
        'utils/issue-taxonomy': path.join(extRoot, 'ui/plugin/src/ts/utils/issue-taxonomy.ts'),
        './issue-taxonomy': path.join(extRoot, 'ui/plugin/src/ts/utils/issue-taxonomy.ts'),
        '../utils/issue-taxonomy': path.join(extRoot, 'ui/plugin/src/ts/utils/issue-taxonomy.ts'),
        'utils/qc-cuboid-inspector': path.join(extRoot, 'ui/plugin/src/ts/utils/qc-cuboid-inspector.ts'),
        '../utils/qc-cuboid-inspector': path.join(extRoot, 'ui/plugin/src/ts/utils/qc-cuboid-inspector.ts'),
        'sidebar/qc-types': path.join(extRoot, 'ui/plugin/src/ts/sidebar/qc-types.ts'),
        '../sidebar/qc-types': path.join(extRoot, 'ui/plugin/src/ts/sidebar/qc-types.ts'),
        'utils/defect-explorer-client': path.join(extRoot, 'ui/plugin/src/ts/utils/defect-explorer-client.ts'),
    };

    const axiosStubPath = path.join(tempBuildDir, 'axios-stub.cjs');
    fs.writeFileSync(axiosStubPath, 'module.exports = { post: async () => ({ data: {} }), get: async () => ({ data: {} }) };\n');

    const stubs = {
        'cvat-core-wrapper': path.join(testsDir, 'stubs/cvat-core-wrapper.cjs'),
        axios: axiosStubPath,
    };

    const normalizeRel = (specifier) => specifier.replace(/^(?:\.\.\/|\.\/)+/, '');
    const compiled = new Set();

    for (const [spec, srcPath] of Object.entries(sourceMap)) {
        const outPath = path.join(tempBuildDir, `${normalizeRel(spec)}.cjs`);
        if (compiled.has(outPath)) continue;
        compiled.add(outPath);

        const { outputText } = ts.transpileModule(fs.readFileSync(srcPath, 'utf8'), {
            compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
            fileName: srcPath,
        });
        const rewritten = outputText.replace(/require\("([^"]+)"\)/g, (match, reqSpec) => {
            if (reqSpec in sourceMap) {
                return `require(${JSON.stringify(path.join(tempBuildDir, `${normalizeRel(reqSpec)}.cjs`))})`;
            }
            if (reqSpec in stubs) {
                return `require(${JSON.stringify(stubs[reqSpec])})`;
            }
            return match;
        });
        fs.mkdirSync(path.dirname(outPath), { recursive: true });
        fs.writeFileSync(outPath, rewritten);
    }

    return require(path.join(tempBuildDir, 'utils/defect-explorer-client.cjs'));
}

const { getCore } = require('./stubs/cvat-core-wrapper.cjs');
const {
    PRIVACY_MODE_LABEL,
    ROOT_CAUSE_OPTIONS,
    formatRootCauseLabel,
    canViewDefectExplorer,
    canEditDefectTaxonomy,
    buildDefectDeepLink,
    sanitizeExplorerText,
    computeParetoShares,
    computeWilson95Interval,
    deriveDefectProgressAndSubCodes,
    sanitizeDefectExplorerPayload,
    fetchDefectExplorer,
    fetchDefectAnalytics,
    fetchManagedTaxonomy,
    saveManagedTaxonomy,
} = compileDefectExplorerModule();

test.after(() => {
    fs.rmSync(tempBuildDir, { recursive: true, force: true });
});

test('buildDefectDeepLink builds privacy-safe Review 3D deep-links and clamps frames', () => {
    assert.equal(
        buildDefectDeepLink({ taskId: 12, jobId: 34, frame: 7, issueId: 99 }),
        '/tasks/12/jobs/34?frame=7&defaultWorkspace=Review&issueId=99',
    );
    assert.equal(
        buildDefectDeepLink({ taskId: 12, jobId: 34, frame: -5.9, issueId: null, workspace: 'Standard 3D' }),
        '/tasks/12/jobs/34?frame=0&defaultWorkspace=Standard%203D',
    );
    assert.equal(
        buildDefectDeepLink({ taskId: 1, jobId: 2, frame: 4.8 }),
        '/tasks/1/jobs/2?frame=4&defaultWorkspace=Review',
    );
    assert.equal(
        buildDefectDeepLink({ taskId: 1, jobId: 2, frame: Number.NaN, issueId: 0 }),
        '/tasks/1/jobs/2?frame=0&defaultWorkspace=Review',
    );
});

test('formatRootCauseLabel maps all root-cause codes and falls back to Chưa phân loại', () => {
    assert.equal(ROOT_CAUSE_OPTIONS.length, 4);
    assert.equal(formatRootCauseLabel('annotator_error'), 'Lỗi gán nhãn');
    assert.equal(formatRootCauseLabel('prelabel_bias'), 'Sai lệch nhãn tự động');
    assert.equal(formatRootCauseLabel('guideline_gap'), 'Thiếu quy chuẩn');
    assert.equal(formatRootCauseLabel('sensor_occlusion'), 'Che khuất cảm biến');
    assert.equal(formatRootCauseLabel(' ANNOTATOR_ERROR '), 'Lỗi gán nhãn');
    assert.equal(formatRootCauseLabel(''), 'Chưa phân loại');
    assert.equal(formatRootCauseLabel(null), 'Chưa phân loại');
    assert.equal(formatRootCauseLabel(undefined), 'Chưa phân loại');
    assert.equal(formatRootCauseLabel('something_else'), 'Chưa phân loại');
});

test('canViewDefectExplorer and canEditDefectTaxonomy enforce strict 4-role RBAC', () => {
    assert.equal(canViewDefectExplorer('l1_qc'), true);
    assert.equal(canViewDefectExplorer('l2_qc'), true);
    assert.equal(canViewDefectExplorer('dept_head'), true);
    assert.equal(canViewDefectExplorer(' L1_QC '), true);

    assert.equal(canViewDefectExplorer('annotator'), false);
    assert.equal(canViewDefectExplorer('team_lead'), false);
    assert.equal(canViewDefectExplorer('observer'), false);
    assert.equal(canViewDefectExplorer(''), false);
    assert.equal(canViewDefectExplorer(null), false);
    assert.equal(canViewDefectExplorer(undefined), false);

    // Taxonomy editing is strictly L2 QC and Dept Head only (L1 QC is read-only; Annotator denied)
    assert.equal(canEditDefectTaxonomy('l2_qc'), true);
    assert.equal(canEditDefectTaxonomy('dept_head'), true);
    assert.equal(canEditDefectTaxonomy(' L2_QC '), true);
    assert.equal(canEditDefectTaxonomy(' DEPT_HEAD '), true);

    assert.equal(canEditDefectTaxonomy('l1_qc'), false);
    assert.equal(canEditDefectTaxonomy('annotator'), false);
    assert.equal(canEditDefectTaxonomy('team_lead'), false);
    assert.equal(canEditDefectTaxonomy(''), false);
    assert.equal(canEditDefectTaxonomy(null), false);
    assert.equal(canEditDefectTaxonomy(undefined), false);
});

test('computeParetoShares and computeWilson95Interval handle zero totals cleanly', () => {
    const rows = [
        { category: 'E1', label: 'Missing / Extra', total: 3, open: 2, reopened: 1, resolved: 0, dismissed_fp: 0, prelabel_count: 1, human_qc_count: 2 },
        { category: 'E3', label: 'Geometry [PARAMS:dx=0.1]', total: 1, open: 1, reopened: 0, resolved: 0, dismissed_fp: 0, prelabel_count: 0, human_qc_count: 1 },
        { category: 'E6', label: 'Tracking', total: 0, open: 0, reopened: 0, resolved: 0, dismissed_fp: 0, prelabel_count: 0, human_qc_count: 0 },
    ];
    const shares = computeParetoShares(rows);
    assert.equal(shares.length, 3);
    assert.equal(shares[0].sharePct, 75);
    assert.equal(shares[1].sharePct, 25);
    assert.equal(shares[1].label, 'Geometry');
    assert.equal(shares[2].sharePct, 0);

    const zeroRows = [
        { category: 'E1', label: 'Missing', total: 0, open: 0, reopened: 0, resolved: 0, dismissed_fp: 0, prelabel_count: 0, human_qc_count: 0 },
        { category: 'E2', label: 'Class', total: 0, open: 0, reopened: 0, resolved: 0, dismissed_fp: 0, prelabel_count: 0, human_qc_count: 0 },
    ];
    const zeroShares = computeParetoShares(zeroRows);
    assert.equal(zeroShares[0].sharePct, 0);
    assert.equal(zeroShares[1].sharePct, 0);
    assert.equal(Number.isNaN(zeroShares[0].sharePct), false);

    assert.deepEqual(computeParetoShares([]), []);
    assert.deepEqual(computeWilson95Interval(0, 0), [0, 0]);
    const ci = computeWilson95Interval(2, 10);
    assert.ok(ci[0] > 0 && ci[0] < 0.2);
    assert.ok(ci[1] > 0.2 && ci[1] < 1);
});

test('deriveDefectProgressAndSubCodes uses server progress/by_defect_code when present and falls back cleanly when omitted', () => {
    // Case A: Server provides explicit progress & by_defect_code
    const serverProvided = deriveDefectProgressAndSubCodes({
        total: 4,
        items: [],
        pareto_by_category: [],
        progress: {
            total_issues: 10,
            resolved_count: 4,
            dismissed_fp_count: 1,
            qc_fixed_count: 1,
            closed_total: 6,
            addressed_pending_qc_count: 2,
            open_actionable_count: 2,
            reopened_count: 1,
            disputed_count: 1,
            escalation_count: 0,
            resolution_pct: 60.0,
            addressed_or_closed_pct: 80.0,
            jobs_total: 3,
            jobs_completed: 1,
            jobs_in_rework: 1,
            sampling_target_met_jobs: 2,
            jobs_by_step: { l1_qc: 1, annotator: 1, completed: 1 },
        },
        by_defect_code: [
            {
                code: 'geo-hdg',
                label: 'Heading Flipped [PARAMS:yaw=180]',
                primary_category: 'E3',
                severity: 'major',
                total: 6,
                share_pct: 60,
                open: 1,
                reopened: 1,
                addressed: 1,
                disputed: 0,
                resolved: 2,
                dismissed_fp: 0,
                qc_fixed: 1,
                prelabel_count: 2,
                human_qc_count: 4,
            },
            {
                code: 'exi-miss',
                label: 'Missing Cuboid',
                primary_category: 'E1',
                severity: 'critical',
                total: 4,
                share_pct: 40,
                open: 1,
                reopened: 0,
                addressed: 1,
                disputed: 0,
                resolved: 1,
                dismissed_fp: 1,
                qc_fixed: 0,
                prelabel_count: 1,
                human_qc_count: 3,
            },
        ],
    });

    assert.equal(serverProvided.progress.total_issues, 10);
    assert.equal(serverProvided.progress.closed_total, 6);
    assert.equal(serverProvided.progress.resolution_pct, 60);
    assert.equal(serverProvided.progress.addressed_or_closed_pct, 80);
    assert.equal(serverProvided.progress.jobs_by_step.l1_qc, 1);
    assert.equal(serverProvided.progress.jobs_by_step.pre_qc, 0);
    assert.equal(serverProvided.subCodes.length, 2);
    assert.equal(serverProvided.subCodes[0].code, 'GEO-HDG');
    assert.equal(serverProvided.subCodes[0].label, 'Heading Flipped');
    assert.equal(serverProvided.subCodes[0].share_pct, 60);
    assert.equal(serverProvided.subCodes[1].code, 'EXI-MISS');

    // Case B: Fallback derivation when progress and by_defect_code are omitted
    const fallbackDerived = deriveDefectProgressAndSubCodes({
        total: 4,
        items: [
            {
                issue_id: 1,
                job_id: 15,
                task_id: 5,
                task_name: 'Urban',
                project_name: null,
                pipeline_step: 'l1_qc',
                review_round: 1,
                frame: 0,
                track_id: 10,
                shape_id: null,
                primary_category: 'E3',
                defect_code: 'E3',
                sub_code: 'GEO-YAW',
                severity: 'major',
                plain_title: 'Yaw offset',
                category: 'Geometry',
                source: 'human_qc',
                lifecycle_status: 'resolved',
                is_reopened: false,
                is_disputed: false,
                dispute_reason: '',
                is_escalation: false,
                ruling_label: '',
                ruling_note: '',
                root_cause: 'annotator_error',
                annotator_username: 'ann1',
                owner_username: 'qc1',
                created_date: null,
                updated_date: null,
                age_hours: 1,
            },
            {
                issue_id: 2,
                job_id: 15,
                task_id: 5,
                task_name: 'Urban',
                project_name: null,
                pipeline_step: 'l1_qc',
                review_round: 1,
                frame: 2,
                track_id: 11,
                shape_id: null,
                primary_category: 'E3',
                defect_code: 'GEO-YAW',
                sub_code: null,
                severity: 'major',
                plain_title: 'Yaw offset 2',
                category: 'Geometry',
                source: 'prelabel',
                lifecycle_status: 'addressed',
                is_reopened: false,
                is_disputed: false,
                dispute_reason: '',
                is_escalation: false,
                ruling_label: '',
                ruling_note: '',
                root_cause: 'prelabel_bias',
                annotator_username: 'ann1',
                owner_username: 'qc1',
                created_date: null,
                updated_date: null,
                age_hours: 2,
            },
            {
                issue_id: 3,
                job_id: 16,
                task_id: 5,
                task_name: 'Urban',
                project_name: null,
                pipeline_step: 'completed',
                review_round: 1,
                frame: 5,
                track_id: null,
                shape_id: null,
                primary_category: 'E1',
                defect_code: 'EXI-MISS',
                sub_code: 'EXI-MISS',
                severity: 'critical',
                plain_title: 'Missing car',
                category: 'Existence',
                source: 'prelabel',
                lifecycle_status: 'dismissed_fp',
                is_reopened: false,
                is_disputed: false,
                dispute_reason: '',
                is_escalation: false,
                ruling_label: '',
                ruling_note: '',
                root_cause: 'prelabel_bias',
                annotator_username: 'ann1',
                owner_username: 'qc1',
                created_date: null,
                updated_date: null,
                age_hours: 3,
            },
            {
                issue_id: 4,
                job_id: 17,
                task_id: 5,
                task_name: 'Urban',
                project_name: null,
                pipeline_step: 'annotator',
                review_round: 2,
                frame: 8,
                track_id: 14,
                shape_id: null,
                primary_category: 'E6',
                defect_code: 'TRK-IDSW',
                sub_code: 'TRK-IDSW',
                severity: 'critical',
                plain_title: 'Track switch',
                category: 'Tracking',
                source: 'human_qc',
                lifecycle_status: 'reopened',
                is_reopened: true,
                is_disputed: true,
                dispute_reason: 'Check occlusion',
                is_escalation: false,
                ruling_label: '',
                ruling_note: '',
                root_cause: 'sensor_occlusion',
                annotator_username: 'ann1',
                owner_username: 'qc1',
                created_date: null,
                updated_date: null,
                age_hours: 4,
            },
        ],
        pareto_by_category: [],
    });

    assert.equal(fallbackDerived.progress.total_issues, 4);
    assert.equal(fallbackDerived.progress.resolved_count, 1);
    assert.equal(fallbackDerived.progress.dismissed_fp_count, 1);
    assert.equal(fallbackDerived.progress.closed_total, 2);
    assert.equal(fallbackDerived.progress.addressed_pending_qc_count, 1);
    assert.equal(fallbackDerived.progress.open_actionable_count, 1);
    assert.equal(fallbackDerived.progress.reopened_count, 1);
    assert.equal(fallbackDerived.progress.disputed_count, 1);
    assert.equal(fallbackDerived.progress.resolution_pct, 50);
    assert.equal(fallbackDerived.progress.addressed_or_closed_pct, 75);
    assert.equal(fallbackDerived.progress.jobs_total, 3);
    assert.equal(fallbackDerived.progress.jobs_completed, 1);
    assert.equal(fallbackDerived.progress.jobs_in_rework, 1);

    assert.equal(fallbackDerived.subCodes.length, 3);
    assert.equal(fallbackDerived.subCodes[0].code, 'GEO-YAW');
    assert.equal(fallbackDerived.subCodes[0].total, 2);
    assert.equal(fallbackDerived.subCodes[0].share_pct, 50);
    assert.equal(fallbackDerived.subCodes[0].resolved, 1);
    assert.equal(fallbackDerived.subCodes[0].addressed, 1);
    assert.equal(fallbackDerived.subCodes[0].prelabel_count, 1);
    assert.equal(fallbackDerived.subCodes[0].human_qc_count, 1);

    // Case C: Empty / null payload safety
    const emptyDerived = deriveDefectProgressAndSubCodes(null);
    assert.equal(emptyDerived.progress.total_issues, 0);
    assert.equal(emptyDerived.progress.resolution_pct, 0);
    assert.deepEqual(emptyDerived.subCodes, []);
});

test('sanitizeExplorerText and sanitizeDefectExplorerPayload strip raw protocol markers', () => {
    const cleaned1 = sanitizeExplorerText('[REOPENED] [PARAMS:sub_code=GEO-HDG;dyaw=15] [REF:abc] [FRAMES:1-10] [ADDRESSED] Heading misaligned [CONSENSUS] (/api/jobs/1)');
    assert.ok(!cleaned1.includes('[REOPENED]'));
    assert.ok(!cleaned1.includes('[PARAMS:'));
    assert.ok(!cleaned1.includes('[REF:'));
    assert.ok(!cleaned1.includes('[FRAMES:'));
    assert.ok(!cleaned1.includes('[ADDRESSED]'));
    assert.ok(!cleaned1.includes('[CONSENSUS]'));
    assert.ok(!cleaned1.includes('/api/jobs/1'));
    assert.ok(cleaned1.endsWith('Heading misaligned'));

    const cleaned2 = sanitizeExplorerText('[RULING:Car] [UNCLEAR] Confirm vehicle class [CUSTOMER]');
    assert.ok(!cleaned2.includes('[RULING:'));
    assert.ok(!cleaned2.includes('[UNCLEAR]'));
    assert.ok(!cleaned2.includes('[CUSTOMER]'));
    assert.ok(cleaned2.endsWith('Confirm vehicle class'));

    const sanitized = sanitizeDefectExplorerPayload({
        privacy_mode: 'metadata_only_no_screenshots',
        total: 1,
        items: [{
            issue_id: 10,
            job_id: 20,
            task_id: 5,
            task_name: 'Highway [REF:internal]',
            project_name: null,
            pipeline_step: 'l1_qc',
            review_round: 2,
            frame: 4,
            track_id: 101,
            shape_id: null,
            primary_category: 'E3',
            defect_code: 'GEO-HDG',
            sub_code: 'GEO-HDG',
            severity: 'major',
            plain_title: '[REOPENED] Heading error [PARAMS:yaw=12] [FRAMES:0-5]',
            category: 'Geometry',
            source: 'human_qc',
            lifecycle_status: 'reopened',
            is_reopened: true,
            is_disputed: false,
            dispute_reason: '[ADDRESSED] Checked lidar [PARAMS:x=1]',
            is_escalation: false,
            ruling_label: '[RULING:Car] Car',
            ruling_note: '[CONSENSUS] Follow curb orientation',
            root_cause: 'annotator_error',
            annotator_username: 'ann1',
            owner_username: 'qc1',
            created_date: null,
            updated_date: null,
            age_hours: 3.2,
        }],
        by_defect_code: [{
            code: 'GEO-HDG',
            label: 'Heading Flipped [PARAMS:yaw=180]',
            primary_category: 'E3',
            severity: 'major',
            total: 1,
            share_pct: 100,
            open: 0,
            reopened: 1,
            addressed: 0,
            disputed: 0,
            resolved: 0,
            dismissed_fp: 0,
            qc_fixed: 0,
            prelabel_count: 0,
            human_qc_count: 1,
        }],
        ruling_precedents: [{
            issue_id: 11,
            job_id: 21,
            task_id: 5,
            task_name: 'Highway',
            frame: 9,
            track_id: 105,
            defect_code: 'CLS-UNCL',
            ruling_label: 'Pedestrian',
            ruling_note: '[CUSTOMER] Occluded near pillar [REF:t9]',
            unclear_aspect: 'Sparse points [PARAMS:pts=3]',
            sensor_visibility: 'Partial occlusion',
            root_cause: 'sensor_occlusion',
            updated_date: null,
        }],
    });

    assert.equal(sanitized.items[0].task_name, 'Highway');
    assert.equal(sanitized.items[0].plain_title, 'Heading error');
    assert.ok(!sanitized.items[0].dispute_reason.includes('[ADDRESSED]') && !sanitized.items[0].dispute_reason.includes('[PARAMS:'));
    assert.ok(sanitized.items[0].dispute_reason.endsWith('Checked lidar'));
    assert.equal(sanitized.items[0].ruling_note, 'Follow curb orientation');
    assert.equal(sanitized.by_defect_code[0].label, 'Heading Flipped');
    assert.equal(sanitized.ruling_precedents[0].ruling_note, 'Occluded near pillar');
    assert.equal(sanitized.ruling_precedents[0].unclear_aspect, 'Sparse points');
});

test('fetchDefectExplorer, fetchDefectAnalytics, fetchManagedTaxonomy, and saveManagedTaxonomy wire exact API contracts', async () => {
    const core = getCore();
    const prevConfig = core.config;
    const prevServer = core.server;
    const prevWindow = global.window;
    const prevCustomEvent = global.CustomEvent;
    const requests = [];
    const dispatchedEvents = [];

    try {
        core.config = { backendAPI: '/api' };
        global.CustomEvent = class MockCustomEvent {
            constructor(type, init) {
                this.type = type;
                this.detail = init ? init.detail : undefined;
            }
        };
        global.window = {
            dispatchEvent: (ev) => {
                dispatchedEvents.push(ev);
                return true;
            },
        };

        core.server = {
            request: async (url, opts) => {
                requests.push({ url, opts });
                if (url.endsWith('/server/defect-explorer')) {
                    return {
                        data: {
                            privacy_mode: 'metadata_only_no_screenshots',
                            total: 1,
                            items: [{
                                issue_id: 77,
                                job_id: 88,
                                task_id: 9,
                                task_name: 'Seq 9',
                                project_name: null,
                                pipeline_step: 'l1_qc',
                                review_round: 1,
                                frame: 12,
                                track_id: 500,
                                shape_id: null,
                                primary_category: 'E1',
                                defect_code: 'EXI-MISS',
                                sub_code: null,
                                severity: 'critical',
                                plain_title: 'Missing cuboid [PARAMS:x=1]',
                                category: 'Existence',
                                source: 'human_qc',
                                lifecycle_status: 'open',
                                is_reopened: false,
                                is_disputed: false,
                                dispute_reason: '',
                                is_escalation: false,
                                ruling_label: '',
                                ruling_note: '',
                                root_cause: 'prelabel_bias',
                                annotator_username: 'ann1',
                                owner_username: 'qc1',
                                created_date: null,
                                updated_date: null,
                                age_hours: 1.5,
                            }],
                            pareto_by_category: [],
                            by_annotator: [],
                            by_root_cause: {
                                annotator_error: 0,
                                prelabel_bias: 1,
                                guideline_gap: 0,
                                sensor_occlusion: 0,
                                unclassified: 0,
                            },
                            ruling_precedents: [],
                        },
                    };
                }
                if (url.endsWith('/server/issue-taxonomy')) {
                    return {
                        data: {
                            job_id: 88,
                            task_id: 9,
                            codes: [
                                {
                                    code: 'GEO-ROOF',
                                    name: 'Loose Roof Fit',
                                    category: 'E3',
                                    owner: 'annotator',
                                    severity: 'major',
                                    enabled: true,
                                    target_scope: 'object',
                                },
                            ],
                        },
                    };
                }
                return {
                    data: {
                        scope: { project_id: null, task_id: 9, job_id: null },
                        total_jobs: 1,
                        total_frames: 20,
                        total_tracks: 5,
                        total_cuboid_frames: 40,
                        total_issues: 1,
                        detached_track_issues: 0,
                        rates: {
                            track_defect_rate: 0.2,
                            defective_tracks: 1,
                            cuboid_frame_defect_rate: 0.025,
                            defective_cuboid_frames: 1,
                            missing_object_density: 0.05,
                            missing_objects: 1,
                        },
                        by_code: [],
                    },
                };
            },
        };

        const explorer = await fetchDefectExplorer({
            task_id: 9,
            job_id: 88,
            primary_category: 'E1',
            defect_code: ' exi-miss ',
            q: 'missing',
            annotator: undefined,
            limit: 25,
        });
        assert.equal(explorer.privacy_mode, 'metadata_only_no_screenshots');
        assert.equal(explorer.items[0].plain_title, 'Missing cuboid');
        assert.deepEqual(requests[0], {
            url: '/api/server/defect-explorer',
            opts: {
                method: 'GET',
                params: {
                    task_id: 9,
                    job_id: 88,
                    primary_category: 'E1',
                    defect_code: 'EXI-MISS',
                    q: 'missing',
                    limit: 25,
                },
            },
        });

        // 'all' defect_code is stripped cleanly
        await fetchDefectExplorer({ task_id: 9, defect_code: 'all' });
        assert.deepEqual(requests[1], {
            url: '/api/server/defect-explorer',
            opts: {
                method: 'GET',
                params: { task_id: 9 },
            },
        });

        const analytics = await fetchDefectAnalytics({ task_id: 9 });
        assert.equal(analytics.rates.track_defect_rate, 0.2);
        assert.deepEqual(requests[2], {
            url: '/api/server/defect-analytics',
            opts: {
                method: 'GET',
                params: { task_id: 9 },
            },
        });

        const taxGet = await fetchManagedTaxonomy({ taskId: 9, includeDisabled: true });
        assert.equal(taxGet.codes[0].code, 'GEO-ROOF');
        assert.deepEqual(requests[3], {
            url: '/api/server/issue-taxonomy',
            opts: {
                method: 'GET',
                params: { task_id: 9, include_disabled: 1 },
            },
        });

        const taxPut = await saveManagedTaxonomy({
            jobId: 88,
            taskId: 9,
            applyToTask: true,
            codes: [{ code: 'GEO-ROOF', name: 'Loose Roof Fit', category: 'E3', severity: 'major', enabled: true }],
        });
        assert.equal(taxPut.codes.length, 1);
        assert.deepEqual(requests[4], {
            url: '/api/server/issue-taxonomy',
            opts: {
                method: 'PUT',
                data: {
                    job_id: 88,
                    task_id: 9,
                    apply_to_task: true,
                    codes: [{ code: 'GEO-ROOF', name: 'Loose Roof Fit', category: 'E3', severity: 'major', enabled: true }],
                },
            },
        });
        assert.equal(dispatchedEvents.length, 1);
        assert.equal(dispatchedEvents[0].type, 'cvat-ext:taxonomy-updated');
        assert.deepEqual(dispatchedEvents[0].detail, { jobId: 88, taskId: 9 });
    } finally {
        core.config = prevConfig;
        core.server = prevServer;
        global.window = prevWindow;
        global.CustomEvent = prevCustomEvent;
    }
});

test('UI components enforce privacy mode (zero screenshots/images), role gating, manual review tabs, and automation separation', () => {
    const clientSrc = fs.readFileSync(path.join(extRoot, 'ui/plugin/src/ts/utils/defect-explorer-client.ts'), 'utf8');
    const taxonomySrc = fs.readFileSync(path.join(extRoot, 'ui/plugin/src/ts/qc-taxonomy-modal.tsx'), 'utf8');
    const panelSrc = fs.readFileSync(path.join(extRoot, 'ui/plugin/src/ts/defect-explorer-panel.tsx'), 'utf8');
    const execSrc = fs.readFileSync(path.join(extRoot, 'ui/plugin/src/ts/executive-qc-dashboard.tsx'), 'utf8');
    const taskSrc = fs.readFileSync(path.join(extRoot, 'ui/plugin/src/ts/task-qc-dashboard.tsx'), 'utf8');
    const navSrc = fs.readFileSync(path.join(extRoot, 'ui/plugin/src/ts/header-qc-nav-item.tsx'), 'utf8');
    const automationSrc = fs.readFileSync(path.join(extRoot, 'ui/plugin/src/ts/qc-integrations-modal.tsx'), 'utf8');

    assert.equal(PRIVACY_MODE_LABEL, 'Bảo mật: Chỉ lưu metadata & liên kết 3D (không lưu ảnh chụp)');
    assert.ok(panelSrc.includes('PRIVACY_MODE_LABEL'));
    assert.ok(panelSrc.includes('canViewDefectExplorer(userRole)'));
    assert.ok(panelSrc.includes('export function DefectSummaryModal'));
    assert.ok(panelSrc.includes('onSelectIssueInSameJob'));

    assert.ok(taxonomySrc.includes('export function QcTaxonomyManager'));
    assert.ok(taxonomySrc.includes('export function QcTaxonomyModal'));
    assert.ok(taxonomySrc.includes('canEditDefectTaxonomy'));
    assert.ok(taxonomySrc.includes('Chỉ xem (QC Lv2 / PM được sửa)'));

    assert.ok(navSrc.includes('cvat-header-qc-button'));
    assert.ok(navSrc.includes('/qc-dashboard'));
    assert.ok(navSrc.includes('Quản lý QC'));
    assert.ok(navSrc.includes('Trung tâm Quản lý Chất lượng & Lỗi 3D'));

    assert.ok(execSrc.includes('Trung tâm Quản lý QC 3D'));
    assert.ok(execSrc.includes('Hàng đợi &amp; Tiến độ'));
    assert.ok(execSrc.includes('Tự động hóa &amp; Công cụ'));
    assert.ok(execSrc.includes('QcAutomationPanel'));

    assert.ok(taskSrc.includes('cvat-task-qc-dashboard-card'));
    assert.ok(taskSrc.includes('Kiểm định QC 3D'));
    assert.ok(taskSrc.includes("user_task_role !== 'annotator'"));
    assert.ok(taskSrc.includes('Tự động hóa &amp; Công cụ'));
    assert.ok(taskSrc.includes('QcAutomationPanel'));

    for (const src of [clientSrc, taxonomySrc, panelSrc, execSrc, taskSrc, navSrc, automationSrc]) {
        assert.equal(/<img\b/i.test(src), false, 'Must never render <img> previews');
        assert.equal(/toDataURL\s*\(/i.test(src), false, 'Must never capture canvas images');
        assert.equal(/<canvas\b/i.test(src), false, 'Must never embed canvas image previews');
        assert.equal(/createObjectURL\s*\(/i.test(src), false, 'Must never create blob image URLs');
        assert.equal(/FileReader\b/.test(src), false, 'Must never read image files');
    }
});
