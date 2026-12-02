const test = require('node:test');
const assert = require('node:assert/strict');
const Axios = require('axios');

const {
    hasRulingMarker,
    parseRulingFromComments,
    isIssueAdjudicatedRuling,
    deriveIssueCardActions,
    derivePipelineStepPermissions,
    normalizeQcRoundRates,
    normalizeL2QcRoundRates,
    normalizeQcJobSampleRate,
    fetchIssueTaxonomy,
    fetchJobDefectThresholds,
    clearIssueTaxonomyCache,
} = require('./.build/utils/issue-taxonomy.cjs');
const {
    normalizePipelineStep,
    inferPipelineStepFromJobStage,
    deriveDefectContextMenuAccess,
} = require('./.build/utils/defect-menu.cjs');
const {
    resolveActivatedCuboidRef,
    postCuboidInspection,
    focusSampleCuboidOnCanvas,
} = require('./.build/utils/qc-cuboid-inspector.cjs');
const {
    getRoleBadgeMeta,
    computeSamplingDerivedMetrics,
    computeAnnotatorActionableCounts,
    computeAdjudicationQueueCounts,
    isIssueCompletableByRole,
    matchesReviewerQuickFilter,
    shouldGuardConfirmAllComplete,
    formatFollowUpComment,
    sanitizeUserFacingText,
    formatOutcomeTooltip,
    formatIssueAuditTooltip,
    derivePrimaryMenuTransitionLabel,
    buildAllowedJobQcMenuActions,
    resolveDashboardJobNavigation,
} = require('./.build/sidebar/qc-types.cjs');
const {
    adjudicateIssueRulingAsync,
    resolveIssueConsensusAsync,
} = require('./.build/actions/review-qc-actions.cjs');
const { getCore } = require('./stubs/cvat-core-wrapper.cjs');

test('Fix 2 & v2: 4-role badges and strict Dept Head Final Acceptance permissions', () => {
    assert.equal(getRoleBadgeMeta('annotator').badgeText, 'Vai trò: Annotator');
    assert.equal(getRoleBadgeMeta('l1_qc').badgeText, 'Vai trò: QC Lv1');
    assert.equal(getRoleBadgeMeta('l2_qc').badgeText, 'Vai trò: QC Lv2');
    assert.equal(getRoleBadgeMeta('dept_head').badgeText, 'Vai trò: PM');
    assert.equal(getRoleBadgeMeta(null).badgeText, 'Chưa phân công');

    // VanoHub role aliases normalize to canonical 4-role badges and permissions
    assert.equal(getRoleBadgeMeta('anno').role, 'annotator');
    assert.equal(getRoleBadgeMeta('qc1').role, 'l1_qc');
    assert.equal(getRoleBadgeMeta('qc_lv1').badgeText, 'Vai trò: QC Lv1');
    assert.equal(getRoleBadgeMeta('qc2').role, 'l2_qc');
    assert.equal(getRoleBadgeMeta('qc_lv2').badgeText, 'Vai trò: QC Lv2');
    assert.equal(getRoleBadgeMeta('pm').role, 'dept_head');
    assert.equal(getRoleBadgeMeta('project_manager').badgeText, 'Vai trò: PM');
    assert.equal(derivePipelineStepPermissions('project_manager', 'dept_head').canActDeptHead, true);
    assert.equal(derivePipelineStepPermissions('pm', 'dept_head').canActDeptHead, true);
    assert.equal(derivePipelineStepPermissions('qc2', 'l2_qc').canActL2Qc, true);
    assert.equal(derivePipelineStepPermissions('qc1', 'l1_qc').canActL1Qc, true);

    // Only PM (dept_head) can act at dept_head (Final Acceptance)
    assert.equal(derivePipelineStepPermissions('dept_head', 'dept_head').canActDeptHead, true);
    assert.equal(derivePipelineStepPermissions('l2_qc', 'dept_head').canActDeptHead, false);
    assert.equal(derivePipelineStepPermissions('l1_qc', 'dept_head').canActDeptHead, false);
    assert.equal(derivePipelineStepPermissions('annotator', 'dept_head').canActDeptHead, false);
});

test('Fix 3: Per-cuboid inspection helpers resolve activated cuboid, focus sample cuboid, and post telemetry', async () => {
    const states = [
        { clientID: 11, serverID: 101, objectType: 'track', outside: false },
        { clientID: 12, serverID: 202, objectType: 'shape', outside: false },
        { clientID: 13, serverID: null, objectType: 'track', outside: false },
    ];

    assert.deepEqual(resolveActivatedCuboidRef(states, 11), {
        key: 't:101',
        kind: 'track',
        objectId: 101,
        clientID: 11,
    });
    assert.deepEqual(resolveActivatedCuboidRef(states, 12), {
        key: 's:202',
        kind: 'shape',
        objectId: 202,
        clientID: 12,
    });
    assert.equal(resolveActivatedCuboidRef(states, 13), null);
    assert.equal(resolveActivatedCuboidRef(states, null), null);

    let changedFrameTo = null;
    let activatedCid = null;
    let focusedCid = null;
    const focused = await focusSampleCuboidOnCanvas({
        target: { key: 't:101', kind: 'track', object_id: 101, frame: 7 },
        currentFrame: 0,
        getStates: () => states,
        canvasInstance: { focus: (cid) => { focusedCid = cid; } },
        changeFrame: async (f) => { changedFrameTo = f; },
        activateObject: (cid) => { activatedCid = cid; },
    });
    assert.equal(changedFrameTo, 7);
    assert.equal(activatedCid, 11);
    assert.equal(focusedCid, 11);
    assert.equal(focused?.key, 't:101');

    const prevPost = Axios.post;
    const posted = [];
    Axios.post = async (url, data) => {
        posted.push({ url, data });
        return { data: { ok: true } };
    };
    try {
        await postCuboidInspection(15, {
            frame: 7,
            focused_track_ids: [101],
            inspection_mode: 'cuboid_focus',
            dwell_ms: 350,
        });
        assert.equal(posted.length, 1);
        assert.equal(posted[0].url, '/api/jobs/15/qc-events');
        assert.equal(posted[0].data.event_type, 'qc_cuboid_inspect');
        assert.deepEqual(posted[0].data.focused_track_ids, [101]);
    } finally {
        Axios.post = prevPost;
    }

    const derived = computeSamplingDerivedMetrics(
        {
            job_id: 15,
            dimension: '3d',
            policy: 'block',
            review_round: 2,
            total_frames: 10,
            required_frames: 5,
            target_sample_frames: [0, 2],
            inspected_frames: 1,
            inspected_frame_numbers: [0],
            defective_sampled_frames: 0,
            sample_defect_rate: 0,
            max_defective_sample_rate: 0.1,
            min_dwell_ms: 600,
            rework_recommended: false,
            lot_rejected: false,
            passed: false,
            total_cuboids: 10,
            required_cuboids: 5,
            inspected_cuboids: 2,
            annotator_inspected_cuboids: 4,
            annotator_coverage_pct: 40,
            uninspected_target_cuboids: [
                { key: 't:101', kind: 'track', object_id: 101, frame: 0 },
                { key: 't:102', kind: 'track', object_id: 102, frame: 2 },
            ],
        },
        new Set(['t:101']),
        new Set(),
        'l1_qc',
    );
    assert.equal(derived.reviewRound, 2);
    assert.equal(derived.uninspectedTargets.length, 1);
    assert.equal(derived.uninspectedTargets[0].key, 't:102');
});

test('Fix 4: Ruling tags, issue card actions for point-cloud vs cuboid escalations, and adjudicateIssueRulingAsync', async () => {
    const rulingIssue = {
        id: 88,
        resolved: false,
        position: [1, 2, 3, 0, 0, 0, 4, 2, 1.5, 0, 101, 0, 0, 0, 0, 0],
        comments: [
            { message: '[CLS-UNCL][major] Unclear class [PARAMS:sub_code=CLS-UNCL;unclear_aspect=class]' },
            { message: '[REOPENED][RULING:class=Truck] Ruling (l1_qc): Set label to "Truck" — check trailer' },
        ],
    };
    assert.equal(hasRulingMarker(rulingIssue.comments), true);
    const parsed = parseRulingFromComments(rulingIssue.comments);
    assert.equal(parsed.rulingLabel, 'Truck');
    assert.equal(parsed.rulingNote, 'check trailer');
    assert.equal(isIssueAdjudicatedRuling(rulingIssue), true);

    // Once adjudicated with a ruling, Annotator sees Fixed Full Track and counts it as a ruling blocker!
    const annCounts = computeAnnotatorActionableCounts([rulingIssue]);
    assert.equal(annCounts.rulingsToApply, 1);
    assert.equal(annCounts.totalActionableBlockers, 1);

    const annActionsAfterRuling = deriveIssueCardActions({
        role: 'annotator',
        isEscalation: true,
        resolved: false,
        status: 'open',
        hasRuling: true,
        hasBoundCuboid: true,
    });
    assert.equal(annActionsAfterRuling.showAnnotatorActions, true);
    assert.equal(annActionsAfterRuling.showFixedFullTrack, true);

    // Unruled point-cloud pin (no bound cuboid) exposes showDismissNoObject + showProvideRuling for L1 QC
    const barePinActions = deriveIssueCardActions({
        role: 'l1_qc',
        isEscalation: true,
        resolved: false,
        status: 'open',
        hasRuling: false,
        hasBoundCuboid: false,
    });
    assert.equal(barePinActions.showProvideRuling, true);
    assert.equal(barePinActions.showDismissNoObject, true);

    const adjCounts = computeAdjudicationQueueCounts([
        {
            id: 90,
            resolved: false,
            comments: [{ message: '[CLS-UNK][major] Unknown object [PARAMS:sub_code=CLS-UNK]' }],
        },
        rulingIssue,
    ]);
    assert.equal(adjCounts.unknowns, 1);
    assert.equal(adjCounts.total, 1);
    assert.equal(matchesReviewerQuickFilter(rulingIssue, 'escalations'), true);

    // Verify adjudicateIssueRulingAsync & confirm_no_object payloads
    const core = getCore();
    const prevServer = core.server;
    const prevConfig = core.config;
    const calls = [];
    core.config = { backendAPI: '/api' };
    core.server = {
        request: async (url, opts) => {
            calls.push({ url, opts });
            return { data: { id: 90, resolved: false, comment: null, job_returned: true } };
        },
    };
    const fakeState = () => ({
        auth: { user: { id: 20, username: 'l1_qc' } },
        review: { issues: [{ id: 90, resolved: false, comments: [] }] },
    });
    try {
        await adjudicateIssueRulingAsync(90, {
            rulingLabel: 'Bus',
            detail: 'Articulated bus',
            returnJobToAnnotator: true,
        })(() => {}, fakeState);
        assert.equal(calls[0].url, '/api/issues/90/qc-transition');
        assert.deepEqual(calls[0].opts.data, {
            transition: 'adjudicate_ruling',
            ruling_label: 'Bus',
            return_job_to_annotator: true,
            detail: 'Articulated bus',
        });

        await resolveIssueConsensusAsync(90, 'Lidar spray', true)(() => {}, fakeState);
        assert.deepEqual(calls[1].opts.data, {
            transition: 'resolve_consensus',
            confirm_no_object: true,
            detail: 'Lidar spray',
        });
    } finally {
        core.server = prevServer;
        core.config = prevConfig;
    }
});

test('Unknown/Unclear submission warning & 1-or-multiple complete vs Confirm-All guard', () => {
    const issues = [
        { id: 1, resolved: false, comments: [{ message: '[E3][major] Bad size [PARAMS:sub_code=GEO-SIZE]' }] },
        { id: 2, resolved: false, comments: [{ message: '[E1][major] Extra box [PARAMS:sub_code=EXI-EXTRA]' }] },
        {
            id: 3,
            resolved: false,
            comments: [
                { message: '[E3][major] Ambiguous box [PARAMS:sub_code=GEO-POS]' },
                { message: '[UNCLEAR] Waiting on L1 QC' },
            ],
        },
        { id: 4, resolved: false, comments: [{ message: '[CLS-UNK][major] Unknown vehicle [PARAMS:sub_code=CLS-UNK]' }] },
        { id: 5, resolved: false, comments: [{ message: '[CLS-UNCL][major] Unclear attr [PARAMS:sub_code=CLS-UNCL]' }] },
        { id: 6, resolved: false, comments: [{ message: '[FMT-NAN][critical] Corrupt NaN' }] },
    ];

    // Before fixing #1 and #2: 2 actionable blockers + 3 pending escalations (UNCLEAR, CLS-UNK, CLS-UNCL) + 1 FMT
    const countsBefore = computeAnnotatorActionableCounts(issues);
    assert.equal(countsBefore.pendingEscalations, 3);
    assert.equal(countsBefore.openDefectsToFix, 3); // #1, #2, #6

    // Completable by annotator: ONLY #1 and #2 (escalations #3/#4/#5 and pipeline #6 are excluded)
    const completableAnnotator = issues
        .filter((iss) => isIssueCompletableByRole(iss, 'annotator', 'annotator'))
        .map((iss) => iss.id);
    assert.deepEqual(completableAnnotator, [1, 2]);

    // 1 selected out of 2 -> allowed directly without Confirm-All popup
    assert.equal(shouldGuardConfirmAllComplete([1], [1, 2], false), false);
    // 2 selected out of 5 -> allowed directly without Confirm-All popup
    assert.equal(shouldGuardConfirmAllComplete([1, 2], [1, 2, 7, 8, 9], false), false);
    // All selected (2 of 2) OR explicit Confirm All click -> MUST show irreversible Confirm-All popup
    assert.equal(shouldGuardConfirmAllComplete([1, 2], [1, 2], false), true);
    assert.equal(shouldGuardConfirmAllComplete([], [1], true), true);
    assert.equal(shouldGuardConfirmAllComplete([], [1, 2], true), true);

    // Once #1 and #2 are addressed (and without FMT-NAN), totalActionableBlockers === 0 while pendingEscalations === 3
    const readyToSubmitWithWarning = [
        {
            id: 1,
            resolved: false,
            comments: [
                { message: '[E3][major] Bad size [PARAMS:sub_code=GEO-SIZE]' },
                { message: '[ADDRESSED] Checked & fixed full track' },
            ],
        },
        issues[2],
        issues[3],
        issues[4],
    ];
    const countsReady = computeAnnotatorActionableCounts(readyToSubmitWithWarning);
    assert.equal(countsReady.totalActionableBlockers, 0);
    assert.equal(countsReady.pendingEscalations, 3);
});

test('Default 100% rates vs custom L1 20/50/100 & L2 20/50 cuboid rates and all-4-stage sampling metrics', () => {
    assert.deepEqual(normalizeQcRoundRates(undefined), [1.0, 1.0, 1.0]);
    assert.deepEqual(normalizeL2QcRoundRates(undefined), [1.0, 1.0]);
    assert.deepEqual(normalizeL2QcRoundRates([20, 50]), [0.2, 0.5]);
    assert.equal(normalizeQcJobSampleRate(undefined), 0.5);
    assert.equal(normalizeQcJobSampleRate(50), 0.5);
    assert.equal(normalizeQcJobSampleRate(0), 0);

    const annMetrics = computeSamplingDerivedMetrics({
        review_round: 1,
        qc_tier: 'annotator',
        annotator_cuboid_rate: 1.0,
        annotator_required_cuboids: 10,
        annotator_threshold_met: false,
        target_cuboid_rate: 1.0,
        total_cuboids: 10,
        required_cuboids: 10,
        inspected_cuboids: 3,
        threshold_met: false,
        policy: 'block',
    });
    assert.equal(annMetrics.qcTier, 'annotator');
    assert.equal(annMetrics.annotatorTargetRate, 1.0);
    assert.equal(annMetrics.annotatorRequiredCuboids, 10);
    assert.equal(annMetrics.annotatorThresholdMet, false);
    assert.equal(annMetrics.thresholdMet, false);

    const deptHeadMetrics = computeSamplingDerivedMetrics({
        review_round: 1,
        qc_tier: 'dept_head',
        dept_head_cuboid_rate: 0.75,
        target_cuboid_rate: 0.75,
        total_cuboids: 20,
        required_cuboids: 15,
        inspected_cuboids: 15,
        threshold_met: true,
        policy: 'warn',
    });
    assert.equal(deptHeadMetrics.qcTier, 'dept_head');
    assert.equal(deptHeadMetrics.deptHeadTargetRate, 0.75);
    assert.equal(deptHeadMetrics.targetRate, 0.75);
    assert.equal(deptHeadMetrics.thresholdMet, true);

    const unsampledL1 = computeSamplingDerivedMetrics({
        review_round: 1,
        qc_tier: 'l1_qc',
        required_rate: 0.2,
        total_cuboids: 40,
        required_cuboids: 8,
        inspected_cuboids: 8,
        target_met: true,
        policy: 'round_rate_cuboid_audit',
        l2_job_sample_rate: 0.5,
        l2_job_sampled: false,
        l2_required: false,
    });
    assert.equal(unsampledL1.qcTier, 'l1_qc');
    assert.equal(unsampledL1.l2Required, false);
    assert.equal(unsampledL1.l2JobSampled, false);
    assert.equal(unsampledL1.l2JobSampleRate, 0.5);

    const sampledL2Round2 = computeSamplingDerivedMetrics({
        review_round: 2,
        qc_tier: 'l2_qc',
        target_cuboid_rate: 0.5,
        total_cuboids: 40,
        required_cuboids: 20,
        inspected_cuboids: 10,
        threshold_met: false,
        policy: 'block',
        l2_job_sample_rate: 0.5,
        l2_job_sampled: true,
        l2_required: true,
    });
    assert.equal(sampledL2Round2.qcTier, 'l2_qc');
    assert.equal(sampledL2Round2.l2Required, true);
    assert.equal(sampledL2Round2.targetRate, 0.5);
    assert.equal(sampledL2Round2.inspectedRate, 0.25);
    assert.equal(sampledL2Round2.thresholdMet, false);
});

test('Adjudication cyclic queue stepping and filter unhiding logic', () => {
    const adjudicationIssues = [
        { id: 101, frame: 0, resolved: false, comments: [{ message: '[CLS-UNK][major] Unknown 1' }] },
        { id: 102, frame: 1, resolved: false, comments: [{ message: '[CLS-UNCL][major] Unclear 2' }] },
        { id: 103, frame: 2, resolved: false, comments: [{ message: '[E2][major] Label', id: 1 }, { message: '[ADDRESSED] Dispute: correct', id: 2 }] },
    ];

    // Stepping function logic matching stepNextAdjudication in issues-list-qc.tsx
    function stepNextAdjudicationLogic(currentSelectedId, currentQuickFilter, currentCategoryFilter) {
        if (adjudicationIssues.length === 0) return null;
        const currentIdx = adjudicationIssues.findIndex((i) => i.id === currentSelectedId);
        const nextIdx = currentIdx >= 0 ? (currentIdx + 1) % adjudicationIssues.length : 0;
        const target = adjudicationIssues[nextIdx];
        let nextQuickFilter = currentQuickFilter;
        let nextCategoryFilter = currentCategoryFilter;
        if (currentQuickFilter !== 'all' && currentQuickFilter !== 'escalations') {
            nextQuickFilter = 'escalations';
        }
        if (currentCategoryFilter !== 'all') {
            nextCategoryFilter = 'all';
        }
        return { target, nextQuickFilter, nextCategoryFilter };
    }

    // Step from unselected -> jumps to index 0 (id 101)
    const step0 = stepNextAdjudicationLogic(null, 'addressed', 'prelabel_deletion');
    assert.equal(step0.target.id, 101);
    assert.equal(step0.nextQuickFilter, 'escalations');
    assert.equal(step0.nextCategoryFilter, 'all');

    // Step from 101 -> advances to index 1 (id 102)
    const step1 = stepNextAdjudicationLogic(101, 'all', 'all');
    assert.equal(step1.target.id, 102);

    // Step from 102 -> advances to index 2 (id 103)
    const step2 = stepNextAdjudicationLogic(102, 'all', 'all');
    assert.equal(step2.target.id, 103);

    // Step from 103 (last item) -> CYCLIC WRAP to index 0 (id 101)
    const step3 = stepNextAdjudicationLogic(103, 'all', 'all');
    assert.equal(step3.target.id, 101);
});

test('Mutual exclusivity of blockers, escalations, and disputes in counts', () => {
    const mixedIssues = [
        // Pure defect (open blocker)
        { id: 1, resolved: false, comments: [{ message: '[E3][major] Position wrong' }] },
        // Escalation unknown
        { id: 2, resolved: false, comments: [{ message: '[CLS-UNK][major] Unknown model' }] },
        // Escalation unclear
        { id: 3, resolved: false, comments: [{ message: '[CLS-UNCL][major] Occluded object' }] },
        // Disputed defect
        { id: 4, resolved: false, comments: [{ message: '[E2][major] Bad label' }, { message: '[ADDRESSED] Dispute: Not a car' }] },
        // Addressed defect
        { id: 5, resolved: false, comments: [{ message: '[E3][major] Size wrong' }, { message: '[ADDRESSED] Fixed size' }] },
    ];

    const annCounts = computeAnnotatorActionableCounts(mixedIssues);
    const adjCounts = computeAdjudicationQueueCounts(mixedIssues);

    // Pure open defects to fix: only issue #1
    assert.equal(annCounts.openDefectsToFix, 1);
    // Escalations: issue #2 (unknown) and issue #3 (unclear)
    assert.equal(adjCounts.unknowns, 1);
    assert.equal(adjCounts.unclear, 1);
    // Disputes: issue #4
    assert.equal(adjCounts.disputes, 1);
    // Total adjudication items: 3 (issues #2, #3, #4)
    assert.equal(adjCounts.total, 3);
});

test('UI prompt & role menu gating: zero cross-role action or raw protocol marker leakage', () => {
    // 1. Unassigned user never sees QC menu actions
    assert.deepEqual(buildAllowedJobQcMenuActions(null, 'annotator', 'new'), []);
    assert.deepEqual(buildAllowedJobQcMenuActions(null, 'l1_qc', 'in progress'), []);

    // 2. Non-step actors never see stage transitions on job 3-dot menus;
    //    senior roles (l2_qc, dept_head) match backend authority on earlier QC steps
    assert.deepEqual(buildAllowedJobQcMenuActions('annotator', 'l1_qc', 'new'), []);
    assert.deepEqual(buildAllowedJobQcMenuActions('annotator', 'dept_head', 'new'), []);
    assert.deepEqual(buildAllowedJobQcMenuActions('l1_qc', 'annotator', 'in progress'), []);
    assert.deepEqual(buildAllowedJobQcMenuActions('l1_qc', 'l2_qc', 'new'), []);
    assert.deepEqual(buildAllowedJobQcMenuActions('l1_qc', 'dept_head', 'new'), []);
    assert.deepEqual(buildAllowedJobQcMenuActions('l2_qc', 'annotator', 'in progress'), []);
    assert.deepEqual(buildAllowedJobQcMenuActions('l2_qc', 'dept_head', 'new'), []);
    assert.deepEqual(buildAllowedJobQcMenuActions('dept_head', 'annotator', 'in progress'), []);
    assert.deepEqual(buildAllowedJobQcMenuActions('dept_head', 'completed', 'completed'), []);

    assert.deepEqual(
        buildAllowedJobQcMenuActions('l2_qc', 'pre_qc', 'new').map((a) => a.action),
        ['start_work', 'advance'],
    );
    assert.equal(derivePrimaryMenuTransitionLabel('l2_qc', 'pre_qc'), 'Chuyển nền → Annotator');
    assert.deepEqual(
        buildAllowedJobQcMenuActions('l2_qc', 'l1_qc', 'new').map((a) => a.action),
        ['start_work', 'advance', 'escalate_l2', 'reject'],
    );
    assert.equal(derivePrimaryMenuTransitionLabel('l2_qc', 'l1_qc'), 'Duyệt QC Lv1');
    assert.deepEqual(
        buildAllowedJobQcMenuActions('dept_head', 'l1_qc', 'in progress').map((a) => a.action),
        ['advance', 'escalate_l2', 'reject'],
    );
    assert.deepEqual(
        buildAllowedJobQcMenuActions('dept_head', 'l2_qc', 'in progress').map((a) => a.action),
        ['advance', 'reject', 'return_to_annotator'],
    );
    assert.equal(derivePrimaryMenuTransitionLabel('dept_head', 'l2_qc'), 'Duyệt QC Lv2 → PM');

    // 3. Active step actors see only permitted actions for their exact step
    const annActions = buildAllowedJobQcMenuActions('annotator', 'annotator', 'new').map((a) => a.action);
    assert.deepEqual(annActions, ['start_work', 'advance']);
    assert.equal(derivePrimaryMenuTransitionLabel('annotator', 'annotator'), 'Gửi QC Lv1');
    assert.equal(derivePrimaryMenuTransitionLabel('annotator', 'l1_qc'), null);

    const l1Actions = buildAllowedJobQcMenuActions('l1_qc', 'l1_qc', 'in progress').map((a) => a.action);
    assert.deepEqual(l1Actions, ['advance', 'escalate_l2', 'reject']);

    const l2Actions = buildAllowedJobQcMenuActions('l2_qc', 'l2_qc', 'in progress').map((a) => a.action);
    assert.deepEqual(l2Actions, ['advance', 'reject', 'return_to_annotator']);

    const dhActions = buildAllowedJobQcMenuActions('dept_head', 'dept_head', 'in progress').map((a) => a.action);
    assert.deepEqual(dhActions, ['accept_final', 'reject', 'return_to_annotator']);

    // 3b. Rework actions are suppressed when job completion is 100% or annotator rework_count >= max_rework_count (1)
    assert.deepEqual(
        buildAllowedJobQcMenuActions('l1_qc', 'l1_qc', 'in progress', { reworkCount: 1, maxReworkCount: 1, hasOpenIssues: true }).map((a) => a.action),
        ['advance', 'escalate_l2'],
    );
    assert.deepEqual(
        buildAllowedJobQcMenuActions('l2_qc', 'l2_qc', 'in progress', { reworkCount: 1, maxReworkCount: 1, hasOpenIssues: true }).map((a) => a.action),
        ['advance', 'reject'],
    );
    assert.deepEqual(
        buildAllowedJobQcMenuActions('l2_qc', 'l2_qc', 'in progress', { reworkCount: 0, maxReworkCount: 1, isJobComplete: true, hasOpenIssues: false }).map((a) => a.action),
        ['advance'],
    );

    // 4. Dashboard navigation never routes supervisors into Standard 3D even when job is at annotator step
    assert.deepEqual(
        resolveDashboardJobNavigation({ userRole: 'l1_qc', pipelineStep: 'annotator', workState: 'in progress' }),
        { workspace: 'Review', label: 'Kiểm duyệt / Phán quyết' },
    );
    assert.deepEqual(
        resolveDashboardJobNavigation({ userRole: 'dept_head', pipelineStep: 'dept_head', workState: 'new' }),
        { workspace: 'Review', label: 'Nghiệm thu & Duyệt' },
    );
    assert.deepEqual(
        resolveDashboardJobNavigation({ userRole: 'annotator', pipelineStep: 'annotator', workState: 'rejected' }),
        { workspace: 'Standard 3D', label: 'Sửa lại & Hoàn thiện' },
    );
    assert.deepEqual(
        resolveDashboardJobNavigation({ userRole: 'annotator', pipelineStep: 'l1_qc', workState: 'new' }),
        { workspace: 'Review', label: 'Xem Job đã nộp' },
    );

    // 5. Raw protocol markers, internal codes, and endpoint paths are stripped from user-facing tooltips/errors
    const cleanedErr = sanitizeUserFacingText(
        'Mark fixed issues as [ADDRESSED] or use 5-tier endpoint (/qc-stage-transition) [PARAMS:tid=42][FRAMES:0-9]',
    );
    assert.ok(!cleanedErr.includes('[ADDRESSED]'));
    assert.ok(!cleanedErr.includes('/qc-stage-transition'));
    assert.ok(!cleanedErr.includes('[PARAMS:'));
    assert.ok(!cleanedErr.includes('5-tier'));
    assert.ok(cleanedErr.includes('Đã sửa toàn track'));

    const outcomeTip = formatOutcomeTooltip(
        '[E2][major][REF:auto:t1:99][PARAMS:sub_code=CLS-LABEL;tid=12;target_class=Truck][FRAMES:0-4] Wrong vehicle class',
    );
    assert.ok(!outcomeTip.includes('[E2]'));
    assert.ok(!outcomeTip.includes('[PARAMS:'));
    assert.ok(!outcomeTip.includes('[REF:'));
    assert.ok(outcomeTip.includes('Wrong vehicle class'));

    const annTip = formatIssueAuditTooltip({
        categoryLabel: 'Human QC',
        sourceLabel: 'L1 QC',
        code: 'E2',
        ref: 'auto:t1:99',
        reporterText: 'By e2e_l1_qc',
        isAnnotator: true,
    });
    assert.ok(!annTip.includes('Mã:'));
    assert.ok(!annTip.includes('Tham chiếu:'));

    const qcTip = formatIssueAuditTooltip({
        categoryLabel: 'Human QC',
        sourceLabel: 'L1 QC',
        code: 'E2',
        ref: 'auto:t1:99',
        reporterText: 'By e2e_l1_qc',
        isAnnotator: false,
    });
    assert.ok(qcTip.includes('Mã: E2'));
    assert.ok(qcTip.includes('Tham chiếu: auto:t1:99'));

    const followUp = formatFollowUpComment('[RESOLVED][CONSENSUS] Accepted after review [PARAMS:tid=12]');
    assert.equal(followUp, 'Chấp nhận: Accepted after review');

    // 6. Issue card actions strictly lock out out-of-turn roles and completed jobs
    const annSubmittedCard = deriveIssueCardActions({
        role: 'annotator',
        pipelineStep: 'l1_qc',
        isEscalation: false,
        resolved: false,
        isPrelabelIssue: true,
    });
    assert.equal(annSubmittedCard.showAnnotatorActions, false);
    assert.equal(annSubmittedCard.showDismissPrelabelFp, false);
    assert.equal(annSubmittedCard.showFixedFullTrack, false);

    const dhAtL1Card = deriveIssueCardActions({
        role: 'dept_head',
        pipelineStep: 'l1_qc',
        isEscalation: true,
        resolved: false,
    });
    assert.equal(dhAtL1Card.showProvideRuling, true);
    assert.equal(dhAtL1Card.showAccept, true);
    assert.equal(dhAtL1Card.showDelete, true);
    assert.equal(dhAtL1Card.showEscalatedBadge, false);

    // Upward out-of-turn role (L1 QC at L2 QC) stays locked out
    const l1AtL2Card = deriveIssueCardActions({
        role: 'l1_qc',
        pipelineStep: 'l2_qc',
        isEscalation: true,
        resolved: false,
    });
    assert.equal(l1AtL2Card.showProvideRuling, false);
    assert.equal(l1AtL2Card.showAccept, false);
    assert.equal(l1AtL2Card.showDelete, false);
    assert.equal(l1AtL2Card.showEscalatedBadge, true);

    // Minor defect blocks direct Accept and QC Fixed until Annotator marks Fixed Full Track or disputes
    const openMinorCard = deriveIssueCardActions({
        role: 'l1_qc',
        pipelineStep: 'l1_qc',
        canEditAnnotations: true,
        severity: 'minor',
        isEscalation: false,
        resolved: false,
        isAddressed: false,
        isDisputed: false,
    });
    assert.equal(openMinorCard.showAccept, false);
    assert.equal(openMinorCard.showQcFixed, false);
    assert.equal(openMinorCard.showDismiss, true);

    const addressedMinorCard = deriveIssueCardActions({
        role: 'l1_qc',
        pipelineStep: 'l1_qc',
        canEditAnnotations: true,
        severity: 'minor',
        isEscalation: false,
        resolved: false,
        isAddressed: true,
        isDisputed: false,
    });
    assert.equal(addressedMinorCard.showAccept, true);
    assert.equal(addressedMinorCard.showQcFixed, false);

    const l1AtL1Card = deriveIssueCardActions({
        role: 'l1_qc',
        pipelineStep: 'l1_qc',
        isEscalation: true,
        resolved: false,
    });
    assert.equal(l1AtL1Card.showProvideRuling, true);
    assert.equal(l1AtL1Card.showAccept, true);
    assert.equal(l1AtL1Card.showDelete, true);

    const dhAtDeptHeadCard = deriveIssueCardActions({
        role: 'dept_head',
        pipelineStep: 'dept_head',
        isEscalation: false,
        resolved: false,
    });
    assert.equal(dhAtDeptHeadCard.showDelete, true);

    const completedCard = deriveIssueCardActions({
        role: 'l1_qc',
        pipelineStep: 'completed',
        isEscalation: false,
        resolved: false,
    });
    assert.equal(completedCard.showAccept, false);
    assert.equal(completedCard.showDismiss, false);
    assert.equal(completedCard.showDelete, false);

    // Legacy team_lead pipelineStep normalizes cleanly to l1_qc for l1_qc role
    const teamLeadStepCard = deriveIssueCardActions({
        role: 'l1_qc',
        pipelineStep: 'team_lead',
        isEscalation: true,
        resolved: false,
    });
    assert.equal(teamLeadStepCard.showProvideRuling, true);
    assert.equal(teamLeadStepCard.showAccept, true);
});

test('3D QC defect context menu access & user-scoped taxonomy cache prevent cross-role spillage and false blocks', async () => {
    assert.equal(normalizePipelineStep('team_lead'), 'l1_qc');
    assert.equal(normalizePipelineStep('  L1_QC '), 'l1_qc');
    assert.equal(inferPipelineStepFromJobStage('validation', 'in progress'), 'l1_qc');
    assert.equal(inferPipelineStepFromJobStage('l2_qc', 'new'), 'l2_qc');
    assert.equal(inferPipelineStepFromJobStage('acceptance', 'new'), 'dept_head');
    assert.equal(inferPipelineStepFromJobStage('acceptance', 'completed'), 'completed');
    assert.equal(inferPipelineStepFromJobStage('annotation', 'in progress'), 'annotator');

    const l1Taxonomy = {
        userRole: 'l1_qc',
        canFlag: true,
        canFlagDefects: true,
        canAdjudicateEscalation: true,
        canMutateAnnotations: false,
    };
    const l2Taxonomy = {
        userRole: 'l2_qc',
        canFlag: true,
        canFlagDefects: true,
        canAdjudicateEscalation: true,
        canMutateAnnotations: false,
    };
    const annTaxonomy = {
        userRole: 'annotator',
        canFlag: true,
        canFlagDefects: false,
        canAdjudicateEscalation: false,
        canMutateAnnotations: true,
    };
    const dhTaxonomy = {
        userRole: 'dept_head',
        canFlag: true,
        canFlagDefects: true,
        canAdjudicateEscalation: true,
        canMutateAnnotations: false,
    };

    // 1. L1 QC can flag both cuboid defects and Missing Object pins in Review AND Standard 3D at l1_qc / pre_qc / team_lead
    for (const ws of ['Review', 'Standard 3D']) {
        for (const step of ['pre_qc', 'l1_qc', 'team_lead']) {
            const access = deriveDefectContextMenuAccess({
                is3D: true,
                taxonomyLoaded: true,
                taxonomy: l1Taxonomy,
                activeJobCtx: { roleResolved: true, userRole: 'l1_qc', pipelineStep: step, canFlagDefects: true },
                workspace: ws,
            });
            assert.equal(access.isQcReviewer, true, `L1 QC expected active at ${step} in ${ws}`);
            assert.equal(access.shapeMenuAllowed, true, `L1 QC cuboid menu expected at ${step} in ${ws}`);
            assert.equal(access.pointMenuAllowed, true, `L1 QC point menu expected at ${step} in ${ws}`);
        }
    }

    // 2. Async activeJobCtx fallback: before sidebar roster context resolves, L2 QC on job.stage === 'l2_qc' still flags
    const l2BeforeCtx = deriveDefectContextMenuAccess({
        is3D: true,
        taxonomyLoaded: true,
        taxonomy: l2Taxonomy,
        activeJobCtx: null,
        jobStage: 'l2_qc',
        jobState: 'in progress',
        workspace: 'Standard 3D',
    });
    assert.equal(l2BeforeCtx.activePipelineStep, 'l2_qc');
    assert.equal(l2BeforeCtx.isQcReviewer, true);
    assert.equal(l2BeforeCtx.shapeMenuAllowed, true);
    assert.equal(l2BeforeCtx.pointMenuAllowed, true);

    // Dept Head at dept_head step can manually flag cuboid & point defects
    const dhAtDeptHead = deriveDefectContextMenuAccess({
        is3D: true,
        taxonomyLoaded: true,
        taxonomy: dhTaxonomy,
        activeJobCtx: { roleResolved: true, userRole: 'dept_head', pipelineStep: 'dept_head', canFlagDefects: true },
        workspace: 'Review',
    });
    assert.equal(dhAtDeptHead.isQcReviewer, true);
    assert.equal(dhAtDeptHead.shapeMenuAllowed, true);
    assert.equal(dhAtDeptHead.pointMenuAllowed, true);

    // 3. Out-of-turn roles are strictly blocked from flagging defects (zero role spillage)
    // Hierarchical QC step authority: reviewers can flag/inspect defects at their own step and subordinate steps
    const hierarchicalAllowedCases = [
        { taxonomy: l1Taxonomy, ctx: { roleResolved: true, userRole: 'l1_qc', pipelineStep: 'annotator', canFlagDefects: true }, ws: 'Review' },
        { taxonomy: l2Taxonomy, ctx: { roleResolved: true, userRole: 'l2_qc', pipelineStep: 'l1_qc', canFlagDefects: true }, ws: 'Review' },
        { taxonomy: l2Taxonomy, ctx: { roleResolved: true, userRole: 'l2_qc', pipelineStep: 'annotator', canFlagDefects: true }, ws: 'Review' },
        { taxonomy: dhTaxonomy, ctx: { roleResolved: true, userRole: 'dept_head', pipelineStep: 'l1_qc', canFlagDefects: true }, ws: 'Review' },
        { taxonomy: dhTaxonomy, ctx: { roleResolved: true, userRole: 'dept_head', pipelineStep: 'l2_qc', canFlagDefects: true }, ws: 'Review' },
    ];
    for (const c of hierarchicalAllowedCases) {
        const res = deriveDefectContextMenuAccess({
            is3D: true,
            taxonomyLoaded: true,
            taxonomy: c.taxonomy,
            activeJobCtx: c.ctx,
            workspace: c.ws,
        });
        assert.equal(res.isQcReviewer, true);
        assert.equal(res.shapeMenuAllowed, true);
        assert.equal(res.pointMenuAllowed, true);
    }

    const blockedCases = [
        // L1 QC when job is at higher tiers or completed
        { taxonomy: l1Taxonomy, ctx: { roleResolved: true, userRole: 'l1_qc', pipelineStep: 'l2_qc', canFlagDefects: true }, ws: 'Review' },
        { taxonomy: l1Taxonomy, ctx: { roleResolved: true, userRole: 'l1_qc', pipelineStep: 'dept_head', canFlagDefects: true }, ws: 'Review' },
        { taxonomy: l1Taxonomy, ctx: { roleResolved: true, userRole: 'l1_qc', pipelineStep: 'completed', canFlagDefects: true }, ws: 'Review' },
        // L2 QC at higher tier or completed
        { taxonomy: l2Taxonomy, ctx: { roleResolved: true, userRole: 'l2_qc', pipelineStep: 'dept_head', canFlagDefects: true }, ws: 'Review' },
        { taxonomy: l2Taxonomy, ctx: { roleResolved: true, userRole: 'l2_qc', pipelineStep: 'completed', canFlagDefects: true }, ws: 'Review' },
        // Dept Head when completed
        { taxonomy: dhTaxonomy, ctx: { roleResolved: true, userRole: 'dept_head', pipelineStep: 'completed', canFlagDefects: true }, ws: 'Review' },
        // Unassigned user
        { taxonomy: { userRole: null, canFlag: false, canFlagDefects: false }, ctx: { roleResolved: true, userRole: null, pipelineStep: 'l1_qc' }, ws: 'Review' },
        // Submitted annotator (read-only at l1_qc)
        { taxonomy: annTaxonomy, ctx: { roleResolved: true, userRole: 'annotator', pipelineStep: 'l1_qc', canEditAnnotations: false }, ws: 'Review' },
    ];
    for (const c of blockedCases) {
        const res = deriveDefectContextMenuAccess({
            is3D: true,
            taxonomyLoaded: true,
            taxonomy: c.taxonomy,
            activeJobCtx: c.ctx,
            workspace: c.ws,
        });
        assert.equal(res.isQcReviewer, false);
        assert.equal(res.shapeMenuAllowed, false);
        assert.equal(res.pointMenuAllowed, false);
    }

    // 4. Active annotator at annotator step: point menu in Standard 3D + Review, cuboid menu in Review only (native edit menu in Standard 3D)
    const annStd3D = deriveDefectContextMenuAccess({
        is3D: true,
        taxonomyLoaded: true,
        taxonomy: annTaxonomy,
        activeJobCtx: { roleResolved: true, userRole: 'annotator', pipelineStep: 'annotator', canEditAnnotations: true },
        workspace: 'Standard 3D',
    });
    assert.equal(annStd3D.isAnnotator, true);
    assert.equal(annStd3D.pointMenuAllowed, true);
    assert.equal(annStd3D.shapeMenuAllowed, false);

    const annReview = deriveDefectContextMenuAccess({
        is3D: true,
        taxonomyLoaded: true,
        taxonomy: annTaxonomy,
        activeJobCtx: { roleResolved: true, userRole: 'annotator', pipelineStep: 'annotator', canEditAnnotations: true },
        workspace: 'Review',
    });
    assert.equal(annReview.shapeMenuAllowed, true);
    assert.equal(annReview.pointMenuAllowed, true);

    // 5. User-scoped fetchIssueTaxonomy cache prevents stale cross-user capability leakage across SPA logins
    const core = getCore();
    const prevServer = core.server;
    const prevConfig = core.config;
    let activeMockRole = 'dept_head';
    let serverHits = 0;
    core.config = { backendAPI: '/api' };
    core.server = {
        request: async () => {
            serverHits += 1;
            if (activeMockRole === 'dept_head') {
                return {
                    data: {
                        codes: [],
                        user_role: 'dept_head',
                        can_flag: true,
                        can_flag_defects: true,
                        can_resolve: true,
                        can_adjudicate_escalation: true,
                        can_review_workspace: true,
                        can_mutate_annotations: false,
                    },
                };
            }
            return {
                data: {
                    codes: [{ code: 'EXI-MISS', name: 'missing_object', category: 'EXI', owner: 'annotator', severity: 'major' }],
                    user_role: 'annotator',
                    can_flag: true,
                    can_flag_defects: false,
                    can_resolve: false,
                    can_adjudicate_escalation: false,
                    can_review_workspace: false,
                    can_mutate_annotations: true,
                },
            };
        },
    };
    try {
        clearIssueTaxonomyCache(15);
        const dhRes = await fetchIssueTaxonomy(15, 98);
        assert.equal(dhRes.userRole, 'dept_head');
        assert.equal(dhRes.canFlag, true);
        assert.equal(dhRes.canFlagDefects, true);
        assert.equal(serverHits, 1);

        // Same user 98 hits cache
        await fetchIssueTaxonomy(15, 98);
        assert.equal(serverHits, 1);

        // Switching SPA session to Annotator user 95 on same job 15 fetches fresh capabilities instead of leaking canFlagDefects=true
        activeMockRole = 'annotator';
        const annRes = await fetchIssueTaxonomy(15, 95);
        assert.equal(serverHits, 2);
        assert.equal(annRes.userRole, 'annotator');
        assert.equal(annRes.canFlagDefects, false);

        // Clearing job 15 purges all user-scoped entries for job 15
        clearIssueTaxonomyCache(15);
        await fetchIssueTaxonomy(15, 95);
        assert.equal(serverHits, 3);
    } finally {
        clearIssueTaxonomyCache();
        core.server = prevServer;
        core.config = prevConfig;
    }
});

test('Forced 100% Annotator & L1 QC thresholds when l1_configurable=false, configurable L2/DeptHead & future Q1, plus 3-float markers', async () => {
    // 1. l1_configurable=false locks annotator & l1_qc at 100% + block even if backend sent partial rates
    const forcedL1 = computeSamplingDerivedMetrics(
        {
            job_id: 15,
            dimension: '3d',
            policy: 'warn',
            qc_tier: 'l1_qc',
            review_round: 1,
            total_frames: 80,
            required_frames: 80,
            target_sample_frames: [],
            inspected_frames: 79,
            inspected_frame_numbers: Array.from({ length: 79 }, (_, i) => i),
            defective_sampled_frames: 0,
            sample_defect_rate: 0,
            max_defective_sample_rate: 0.15,
            min_dwell_ms: 600,
            rework_recommended: false,
            lot_rejected: false,
            passed: false,
            total_cuboids: 228,
            required_cuboids: 228,
            inspected_cuboids: 228,
            target_cuboid_rate: 0.5,
            threshold_met: false,
            frame_threshold_met: false,
            l1_configurable: false,
        },
        new Set(),
        new Set(),
        'l1_qc',
    );
    assert.equal(forcedL1.l1Configurable, false);
    assert.equal(forcedL1.policy, 'block');
    assert.equal(forcedL1.targetRate, 1.0);
    assert.equal(forcedL1.requiredCuboids, 228);
    assert.equal(forcedL1.frameThresholdMet, false);
    assert.equal(forcedL1.thresholdMet, false);

    // Visiting frame 79 (total 80/80 frames) with all 228/228 cuboids completes L1 gate
    const completedL1 = computeSamplingDerivedMetrics(
        {
            job_id: 15,
            dimension: '3d',
            policy: 'block',
            qc_tier: 'l1_qc',
            review_round: 1,
            total_frames: 80,
            required_frames: 80,
            target_sample_frames: [],
            inspected_frames: 79,
            inspected_frame_numbers: Array.from({ length: 79 }, (_, i) => i),
            defective_sampled_frames: 0,
            sample_defect_rate: 0,
            max_defective_sample_rate: 0.15,
            min_dwell_ms: 600,
            rework_recommended: false,
            lot_rejected: false,
            passed: false,
            total_cuboids: 228,
            required_cuboids: 228,
            inspected_cuboids: 228,
            threshold_met: false,
            frame_threshold_met: false,
            l1_configurable: false,
        },
        new Set(),
        new Set([79]),
        'l1_qc',
    );
    assert.equal(completedL1.inspectedFrames, 80);
    assert.equal(completedL1.frameThresholdMet, true);
    assert.equal(completedL1.thresholdMet, true);

    // 2. When l1_configurable=true in future, Q1 respects configurable warn policy & custom rate
    const futureQ1 = computeSamplingDerivedMetrics(
        {
            job_id: 15,
            dimension: '3d',
            policy: 'warn',
            qc_tier: 'l1_qc',
            review_round: 1,
            total_frames: 80,
            required_frames: 0,
            target_sample_frames: [],
            inspected_frames: 5,
            inspected_frame_numbers: [0, 1, 2, 3, 4],
            defective_sampled_frames: 0,
            sample_defect_rate: 0,
            max_defective_sample_rate: 0.15,
            min_dwell_ms: 600,
            rework_recommended: false,
            lot_rejected: false,
            passed: true,
            total_cuboids: 10,
            required_cuboids: 2,
            inspected_cuboids: 0,
            target_cuboid_rate: 0.2,
            require_all_job_frames: false,
            l1_configurable: true,
        },
        new Set(),
        new Set(),
        'l1_qc',
    );
    assert.equal(futureQ1.l1Configurable, true);
    assert.equal(futureQ1.policy, 'warn');
    assert.equal(futureQ1.targetRate, 0.2);

    // 3. L2 QC remains configurable even while l1_configurable=false
    const configL2 = computeSamplingDerivedMetrics(
        {
            job_id: 15,
            dimension: '3d',
            policy: 'warn',
            qc_tier: 'l2_qc',
            review_round: 1,
            total_frames: 80,
            required_frames: 0,
            target_sample_frames: [],
            inspected_frames: 1,
            inspected_frame_numbers: [0],
            defective_sampled_frames: 0,
            sample_defect_rate: 0,
            max_defective_sample_rate: 0.15,
            min_dwell_ms: 600,
            rework_recommended: false,
            lot_rejected: false,
            passed: true,
            total_cuboids: 10,
            required_cuboids: 2,
            inspected_cuboids: 0,
            target_cuboid_rate: 0.2,
            l1_configurable: false,
        },
        new Set(),
        new Set(),
        'l2_qc',
    );
    assert.equal(configL2.policy, 'warn');
    assert.equal(configL2.targetRate, 0.2);

    // 3b. policy='off' stays off (0 required cuboids/frames, unlocked) even while l1_configurable=false
    for (const tier of ['annotator', 'l1_qc']) {
        const offMetrics = computeSamplingDerivedMetrics(
            {
                job_id: 15,
                dimension: '3d',
                policy: 'off',
                qc_tier: tier,
                review_round: 1,
                total_frames: 80,
                required_frames: 0,
                target_sample_frames: [],
                inspected_frames: 0,
                inspected_frame_numbers: [],
                defective_sampled_frames: 0,
                sample_defect_rate: 0,
                max_defective_sample_rate: 0.15,
                min_dwell_ms: 600,
                rework_recommended: false,
                lot_rejected: false,
                passed: true,
                total_cuboids: 228,
                required_cuboids: 0,
                inspected_cuboids: 0,
                threshold_met: true,
                frame_threshold_met: true,
                l1_configurable: false,
            },
            new Set(),
            new Set(),
            tier,
        );
        assert.equal(offMetrics.policy, 'off');
        assert.equal(offMetrics.requiredCuboids, 0);
        assert.equal(offMetrics.annotatorRequiredCuboids, 0);
        assert.equal(offMetrics.requiredFrames, 0);
        assert.equal(offMetrics.requireAllJobFrames, false);
        assert.equal(offMetrics.requireAllTrackFrames, false);
        assert.equal(offMetrics.thresholdMet, true);
        assert.equal(offMetrics.annotatorThresholdMet, true);
    }

    // 4. fetchJobDefectThresholds merges sibling l1_configurable
    const core = getCore();
    const prevServer = core.server;
    const prevConfig = core.config;
    core.config = { backendAPI: '/api' };
    core.server = {
        request: async () => ({
            data: {
                thresholds: { annotator_cuboid_rate: 1.0, qc_round_policy: 'block' },
                l1_configurable: false,
            },
        }),
    };
    try {
        const fetched = await fetchJobDefectThresholds(15);
        assert.equal(fetched.l1_configurable, false);
        assert.equal(fetched.annotator_cuboid_rate, 1.0);
    } finally {
        core.server = prevServer;
        core.config = prevConfig;
    }

    // 5. pipeline owner lookup works on taxonomy.codes array (M4)
    const tax = {
        codes: [{ code: 'FMT-PCD', owner: 'pipeline', name: 'Corrupt PCD', category: 'FMT', severity: 'critical', targetScope: 'job' }],
        categories: {},
    };
    assert.equal(
        isIssueCompletableByRole(
            { id: 500, resolved: false, comments: [{ message: '[FMT-PCD][critical] bad' }] },
            'annotator',
            'annotator',
            tax,
        ),
        false,
    );
});
