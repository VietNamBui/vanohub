// Closed 4-role RBAC capability derivation, unassigned denial, issue-card visibility,
// and pipeline step transition tests across VALID_QC_ROLES + null unassigned users.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');

const {
    CLS_UNCL_DEFAULT_METADATA,
    DEFAULT_ANNOTATOR_CUBOID_RATE,
    DEFAULT_DEPT_HEAD_CUBOID_RATE,
    DEFAULT_QC_ROUND_RATES,
    VALID_QC_ROLES,
    clearIssueTaxonomyCache,
    computeRoundCuboidTarget,
    deriveIssueCardActions,
    derivePipelineStepPermissions,
    deriveRoleCapabilities,
    fetchIssueTaxonomy,
    fetchJobDefectThresholds,
    fetchQcSamplingStatus,
    getDefectBadgeInfo,
    getIssueCategoryInfo,
    isEscalationIssue,
    isValidQcRole,
    normalizeQcRoundPolicy,
    normalizeQcRoundRates,
    normalizeStageCuboidRate,
    parseIssueComment,
    plainTitleForIssue,
    saveJobDefectThresholds,
    saveJobRoster,
} = require(path.join(__dirname, '.build/utils/issue-taxonomy.cjs'));
const {
    CONSENSUS_BASIS_TAG,
    CUSTOMER_BASIS_TAG,
    getIssueDisputeInfo,
    getIssueResolutionBasis,
} = require(path.join(__dirname, '.build/utils/issue-resolution.cjs'));
const {
    editIssueQCAsync,
    resolveIssueConsensusAsync,
    resolveIssueCustomerAsync,
    transitionJobStageQCAsync,
} = require(path.join(__dirname, '.build/actions/review-qc-actions.cjs'));
const { getCore } = require(path.join(__dirname, 'stubs/cvat-core-wrapper.cjs'));

const ALL_ROLES = ['annotator', 'l1_qc', 'l2_qc', 'dept_head'];

test('VALID_QC_ROLES enforces closed 4-role model and deriveRoleCapabilities returns exact matrix', () => {
    assert.deepEqual(VALID_QC_ROLES, ALL_ROLES);
    for (const role of ALL_ROLES) {
        assert.equal(isValidQcRole(role), true);
    }
    assert.equal(isValidQcRole(null), false);
    assert.equal(isValidQcRole(undefined), false);
    assert.equal(isValidQcRole(''), false);
    assert.equal(isValidQcRole('team_lead'), false);
    assert.equal(isValidQcRole('unassigned_user'), false);

    const expectedMatrix = {
        annotator: {
            userRole: 'annotator',
            isAnnotator: true,
            canFlag: true,
            canFlagDefects: false,
            canResolve: false,
            canAdjudicateEscalation: false,
            canReviewWorkspace: false,
            canMutateAnnotations: true,
        },
        l1_qc: {
            userRole: 'l1_qc',
            isAnnotator: false,
            canFlag: true,
            canFlagDefects: true,
            canResolve: true,
            canAdjudicateEscalation: true,
            canReviewWorkspace: true,
            canMutateAnnotations: false,
        },
        l2_qc: {
            userRole: 'l2_qc',
            isAnnotator: false,
            canFlag: true,
            canFlagDefects: true,
            canResolve: true,
            canAdjudicateEscalation: true,
            canReviewWorkspace: true,
            canMutateAnnotations: false,
        },
        dept_head: {
            userRole: 'dept_head',
            isAnnotator: false,
            canFlag: true,
            canFlagDefects: true,
            canResolve: true,
            canAdjudicateEscalation: true,
            canReviewWorkspace: true,
            canMutateAnnotations: false,
        },
    };

    for (const role of ALL_ROLES) {
        assert.deepEqual(deriveRoleCapabilities(role), expectedMatrix[role], `mismatch for role=${role}`);
    }

    // Unassigned / unknown role (including removed legacy 'team_lead') returns userRole=null and all capability flags strictly false
    const deniedExpected = {
        userRole: null,
        isAnnotator: false,
        canFlag: false,
        canFlagDefects: false,
        canResolve: false,
        canAdjudicateEscalation: false,
        canReviewWorkspace: false,
        canMutateAnnotations: false,
    };
    assert.deepEqual(deriveRoleCapabilities(null), deniedExpected);
    assert.deepEqual(deriveRoleCapabilities(undefined), deniedExpected);
    assert.deepEqual(deriveRoleCapabilities(''), deniedExpected);
    assert.deepEqual(deriveRoleCapabilities('team_lead'), deniedExpected);
    assert.deepEqual(deriveRoleCapabilities('unknown_role', { canFlag: true, canResolve: true }), deniedExpected);
    assert.deepEqual(deriveRoleCapabilities(null, { canFlag: false }), deniedExpected);

    // Workspace guard check: l1_qc, l2_qc, and dept_head keep Review workspace access, while annotator and null do not
    assert.equal(deriveRoleCapabilities('l1_qc').canReviewWorkspace, true);
    assert.equal(deriveRoleCapabilities('l2_qc').canReviewWorkspace, true);
    assert.equal(deriveRoleCapabilities('dept_head').canReviewWorkspace, true);
    assert.equal(deriveRoleCapabilities('annotator').canReviewWorkspace, false);
    assert.equal(deriveRoleCapabilities(null).canReviewWorkspace, false);
});

test('deriveRoleCapabilities honors server capability overrides and handles legacy/failed taxonomy fallbacks', () => {
    // Unassigned annotator or annotator when job is at l1_qc step: server sets canMutateAnnotations=false
    const lockedAnnotator = deriveRoleCapabilities('annotator', {
        codes: [],
        userRole: 'annotator',
        canFlag: true,
        canMutateAnnotations: false,
    });
    assert.equal(lockedAnnotator.isAnnotator, true);
    assert.equal(lockedAnnotator.canMutateAnnotations, false);

    // Failed taxonomy fetch (userRole=null) does not clobber valid roster user_role (e.g. dept_head or l1_qc)
    const failedTaxonomy = {
        codes: [],
        userRole: null,
        canFlag: false,
        canFlagDefects: false,
        canResolve: false,
        canAdjudicateEscalation: false,
        canReviewWorkspace: false,
        canMutateAnnotations: false,
    };
    const deptHeadFromRoster = deriveRoleCapabilities('dept_head', failedTaxonomy);
    assert.equal(deptHeadFromRoster.userRole, 'dept_head');
    assert.equal(deptHeadFromRoster.canResolve, true);
    assert.equal(deptHeadFromRoster.canAdjudicateEscalation, true);
    assert.equal(deptHeadFromRoster.canReviewWorkspace, true);

    const l1QcFromRoster = deriveRoleCapabilities('l1_qc', failedTaxonomy);
    assert.equal(l1QcFromRoster.userRole, 'l1_qc');
    assert.equal(l1QcFromRoster.canResolve, true);
    assert.equal(l1QcFromRoster.canAdjudicateEscalation, true);
    assert.equal(l1QcFromRoster.canReviewWorkspace, true);

    // Legacy / gate-off taxonomy response without userRole when canFlag is explicitly true
    const legacyQc = deriveRoleCapabilities(null, { canFlag: true });
    assert.equal(legacyQc.userRole, 'l1_qc');
    assert.equal(legacyQc.canFlagDefects, true);
    assert.equal(legacyQc.canResolve, true);
    assert.equal(legacyQc.canAdjudicateEscalation, true);
    assert.equal(legacyQc.canReviewWorkspace, true);
});

test('fetchIssueTaxonomy populates explicit capabilities across all 4 roles and denies unassigned/403', async () => {
    const core = getCore();
    const prevConfig = core.config;
    const prevServer = core.server;
    try {
        core.config = { backendAPI: '/api' };

        const rolePayloads = [
            { jobId: 901, data: { codes: [], can_flag: true, user_role: 'annotator', can_mutate_annotations: false } },
            { jobId: 902, data: { codes: [], can_flag: true, user_role: 'l1_qc' } },
            { jobId: 903, data: { codes: [], can_flag: false, user_role: 'team_lead' } },
            { jobId: 904, data: { codes: [], can_flag: true, user_role: 'l2_qc' } },
            { jobId: 905, data: { codes: [], can_flag: true, can_flag_defects: true, user_role: 'dept_head' } },
            { jobId: 906, data: { codes: [], can_flag: false, user_role: null } },
        ];

        core.server = {
            request: async (_url, opts) => {
                const found = rolePayloads.find((p) => p.jobId === opts.params.job_id);
                if (!found) {
                    const err = new Error('PermissionDenied');
                    err.code = 403;
                    throw err;
                }
                return { data: found.data };
            },
        };

        clearIssueTaxonomyCache();
        const annTax = await fetchIssueTaxonomy(901);
        assert.equal(annTax.userRole, 'annotator');
        assert.equal(annTax.canFlag, true);
        assert.equal(annTax.canFlagDefects, false);
        assert.equal(annTax.canResolve, false);
        assert.equal(annTax.canAdjudicateEscalation, false);
        assert.equal(annTax.canReviewWorkspace, false);
        assert.equal(annTax.canMutateAnnotations, false);

        const l1Tax = await fetchIssueTaxonomy(902);
        assert.equal(l1Tax.userRole, 'l1_qc');
        assert.equal(l1Tax.canFlagDefects, true);
        assert.equal(l1Tax.canResolve, true);
        assert.equal(l1Tax.canAdjudicateEscalation, true);
        assert.equal(l1Tax.canReviewWorkspace, true);

        const removedTlTax = await fetchIssueTaxonomy(903);
        assert.equal(removedTlTax.userRole, null);
        assert.equal(removedTlTax.canFlagDefects, false);
        assert.equal(removedTlTax.canResolve, false);
        assert.equal(removedTlTax.canAdjudicateEscalation, false);
        assert.equal(removedTlTax.canReviewWorkspace, false);

        const l2Tax = await fetchIssueTaxonomy(904);
        assert.equal(l2Tax.userRole, 'l2_qc');
        assert.equal(l2Tax.canFlagDefects, true);
        assert.equal(l2Tax.canResolve, true);
        assert.equal(l2Tax.canAdjudicateEscalation, true);
        assert.equal(l2Tax.canReviewWorkspace, true);

        const dhTax = await fetchIssueTaxonomy(905);
        assert.equal(dhTax.userRole, 'dept_head');
        assert.equal(dhTax.canFlag, true);
        assert.equal(dhTax.canFlagDefects, true);
        assert.equal(dhTax.canResolve, true);
        assert.equal(dhTax.canAdjudicateEscalation, true);
        assert.equal(dhTax.canReviewWorkspace, true);

        const nullRoleTax = await fetchIssueTaxonomy(906);
        assert.equal(nullRoleTax.userRole, null);
        assert.equal(nullRoleTax.canFlag, false);
        assert.equal(nullRoleTax.canFlagDefects, false);
        assert.equal(nullRoleTax.canResolve, false);
        assert.equal(nullRoleTax.canAdjudicateEscalation, false);
        assert.equal(nullRoleTax.canReviewWorkspace, false);
        assert.equal(nullRoleTax.canMutateAnnotations, false);

        const forbiddenTax = await fetchIssueTaxonomy(999);
        assert.equal(forbiddenTax.userRole, null);
        assert.equal(forbiddenTax.canFlag, false);
        assert.equal(forbiddenTax.canFlagDefects, false);
        assert.equal(forbiddenTax.canResolve, false);
        assert.equal(forbiddenTax.canAdjudicateEscalation, false);
        assert.equal(forbiddenTax.canReviewWorkspace, false);
        assert.equal(forbiddenTax.canMutateAnnotations, false);
    } finally {
        clearIssueTaxonomyCache();
        core.config = prevConfig;
        core.server = prevServer;
    }
});

test('escalation issues (CLS-UNK) restrict Accept/Dismiss to l1_qc, l2_qc, dept_head and show gold badge to annotator/null', () => {
    const parsedUnk = parseIssueComment('[E2][major] Unknown trailer [PARAMS:sub_code=CLS-UNK]');
    assert.equal(isEscalationIssue(parsedUnk, null), true);

    const parsedWrongClass = parseIssueComment('[E2][major] Wrong Class [PARAMS:sub_code=CLS-LABEL]');
    assert.equal(isEscalationIssue(parsedWrongClass, null), false);

    for (const role of [...ALL_ROLES, null]) {
        const openEsc = deriveIssueCardActions({
            role,
            isEscalation: true,
            resolved: false,
        });
        const resolvedEsc = deriveIssueCardActions({
            role,
            isEscalation: true,
            resolved: true,
        });

        assert.equal(openEsc.showAnnotatorActions, false, `annotator actions leaked on escalation for ${role}`);
        assert.equal(openEsc.showFixedFullTrack, false);
        assert.equal(openEsc.showDispute, false);
        assert.equal(openEsc.showDismissPrelabelFp, false);
        assert.equal(openEsc.showApplyFix, false);

        const canAdjudicate = role !== null && ['l1_qc', 'l2_qc', 'dept_head'].includes(role);
        assert.equal(openEsc.showAccept, canAdjudicate, `escalation Accept mismatch for ${role}`);
        assert.equal(openEsc.showDismiss, canAdjudicate, `escalation Dismiss mismatch for ${role}`);
        assert.equal(openEsc.showEscalatedBadge, !canAdjudicate, `escalation badge mismatch for ${role}`);
        assert.equal(resolvedEsc.showReopenResolved, canAdjudicate, `escalation Reopen mismatch for ${role}`);
    }
});

test('regular issues restrict Annotator buttons to annotator only and QC resolve/reopen to l1_qc, l2_qc, dept_head', () => {
    for (const role of [...ALL_ROLES, null]) {
        const openRegular = deriveIssueCardActions({
            role,
            isEscalation: false,
            resolved: false,
            isAddressed: false,
            isDisputed: false,
            isPrelabelIssue: false,
            hasApplicablePatch: role === 'annotator',
        });
        const openPrelabel = deriveIssueCardActions({
            role,
            isEscalation: false,
            resolved: false,
            isPrelabelIssue: true,
        });
        const reworkedRegular = deriveIssueCardActions({
            role,
            isEscalation: false,
            resolved: false,
            isAddressed: true,
        });
        const resolvedRegular = deriveIssueCardActions({
            role,
            isEscalation: false,
            resolved: true,
        });

        const isAnnotator = role === 'annotator';
        const canResolve = role !== null && ['l1_qc', 'l2_qc', 'dept_head'].includes(role);

        assert.equal(openRegular.showAnnotatorActions, isAnnotator, `showAnnotatorActions mismatch for ${role}`);
        assert.equal(openRegular.showFixedFullTrack, isAnnotator, `showFixedFullTrack mismatch for ${role}`);
        assert.equal(openRegular.showDispute, isAnnotator, `showDispute mismatch for ${role}`);
        assert.equal(openRegular.showApplyFix, isAnnotator, `showApplyFix mismatch for ${role}`);
        assert.equal(openPrelabel.showDismissPrelabelFp, isAnnotator, `showDismissPrelabelFp mismatch for ${role}`);

        assert.equal(openRegular.showAccept, canResolve, `regular Accept mismatch for ${role}`);
        assert.equal(openRegular.showDismiss, canResolve, `regular Dismiss mismatch for ${role}`);
        assert.equal(reworkedRegular.showReopenFix, canResolve, `reworked Reopen mismatch for ${role}`);
        assert.equal(resolvedRegular.showReopenResolved, canResolve, `resolved Reopen mismatch for ${role}`);
        assert.equal(openRegular.showDelete, canResolve, `Delete mismatch for ${role}`);
    }

    // Explicit guard: unassigned (null) and removed legacy 'team_lead' get zero regular issue action buttons
    for (const nonResolver of ['team_lead', null]) {
        const card = deriveIssueCardActions({
            role: nonResolver,
            isEscalation: false,
            resolved: false,
            isAddressed: true,
        });
        assert.equal(card.showAnnotatorActions, false);
        assert.equal(card.showAccept, false);
        assert.equal(card.showDismiss, false);
        assert.equal(card.showReopenFix, false);
        assert.equal(card.showDelete, false);
    }
});

test('derivePipelineStepPermissions gates 5-tier actions, Escalate to L2, Return to Annotator, Auto-Check, and null denial', () => {
    for (const step of ['l1_qc', 'team_lead']) {
        for (const role of [...ALL_ROLES, null]) {
            const p = derivePipelineStepPermissions(role, step);
            const allowed = role !== null && ['l1_qc', 'l2_qc', 'dept_head'].includes(role);
            assert.equal(p.canActL1Qc, allowed, `${step} step mismatch for ${role}`);
            assert.equal(p.canEscalateL2, allowed, `${step} escalate_l2 mismatch for ${role}`);
            assert.equal(p.canReturnToAnnotator, allowed, `${step} return_to_annotator mismatch for ${role}`);
        }
    }

    assert.equal(derivePipelineStepPermissions('annotator', 'annotator').canAutoCheck, false);
    assert.equal(derivePipelineStepPermissions('team_lead', 'l1_qc').canAutoCheck, false);
    assert.equal(derivePipelineStepPermissions(null, 'l1_qc').canAutoCheck, false);
    assert.equal(derivePipelineStepPermissions('l1_qc', 'l1_qc').canAutoCheck, true);
    assert.equal(derivePipelineStepPermissions('l2_qc', 'l2_qc').canAutoCheck, true);
    assert.equal(derivePipelineStepPermissions('dept_head', 'dept_head').canAutoCheck, true);

    for (const role of [...ALL_ROLES, null]) {
        const p = derivePipelineStepPermissions(role, 'l1_qc');
        const expectedExec = role !== null && ['l1_qc', 'l2_qc', 'dept_head'].includes(role);
        const expectedManage = role === 'dept_head';
        assert.equal(p.canExecuteTools, expectedExec, `canExecuteTools mismatch for ${role}`);
        assert.equal(p.canManageIntegrations, expectedManage, `canManageIntegrations mismatch for ${role}`);
    }

    for (const step of ['l2_qc', 'dept_head']) {
        for (const role of [...ALL_ROLES, null]) {
            const p = derivePipelineStepPermissions(role, step);
            const allowed = role !== null && (
                step === 'dept_head' ? role === 'dept_head' : ['l2_qc', 'dept_head'].includes(role)
            );
            assert.equal(p.isStepActor, allowed, `${step} actor mismatch for ${role}`);
            assert.equal(p.canReturnToAnnotator, allowed, `${step} return_to_annotator mismatch for ${role}`);
        }
    }

    assert.equal(derivePipelineStepPermissions(null, 'pre_qc').canReleasePreQc, false);
    assert.equal(derivePipelineStepPermissions('annotator', 'pre_qc').canReleasePreQc, false);
    assert.equal(derivePipelineStepPermissions('team_lead', 'pre_qc').canReleasePreQc, false);
    assert.equal(derivePipelineStepPermissions('l1_qc', 'pre_qc').canReleasePreQc, true);
});

test('saveJobRoster supports apply_to_task/reset and transitionJobStageQCAsync posts return_to_annotator & escalate_l2', async () => {
    const core = getCore();
    const prevConfig = core.config;
    const prevServer = core.server;
    const prevJobs = core.jobs;
    const calls = [];
    try {
        core.config = { backendAPI: '/api' };
        core.server = {
            request: async (url, opts) => {
                calls.push({ url, opts });
                if (url.endsWith('/qc-roster')) {
                    return {
                        data: {
                            job_id: 21,
                            pipeline_step: 'l1_qc',
                            roster: { annotator_id: 5, l1_qc_id: 6, l2_qc_id: null, dept_head_id: null },
                            effective_roster: { annotator_id: 5, l1_qc_id: 6, l2_qc_id: 8, dept_head_id: 9 },
                            can_manage_roster: true,
                            can_manage_senior_roster: false,
                            candidate_users: [{ id: 5, username: 'ann1' }],
                        },
                    };
                }
                return { data: { id: 21, pipeline_step: 'annotator', stage: 'annotation', state: 'rejected' } };
            },
        };
        core.jobs = { get: async () => [] };

        const saved = await saveJobRoster(21, {
            annotator_id: 5,
            l1_qc_id: 6,
            apply_to_task: true,
        });
        assert.equal(calls[0].url, '/api/jobs/21/qc-roster');
        assert.deepEqual(calls[0].opts, {
            method: 'POST',
            data: { annotator_id: 5, l1_qc_id: 6, apply_to_task: true },
        });
        assert.equal(saved.can_manage_senior_roster, false);
        assert.equal(saved.candidate_users.length, 1);

        const getState = () => ({
            auth: { user: { username: 'tl_user' } },
            review: { issues: [] },
            annotation: { player: { frame: { number: 0 } } },
        });

        await transitionJobStageQCAsync(21, 'return_to_annotator', 'Missing vehicles in F10-F20')(() => {}, getState);
        assert.equal(calls[1].url, '/api/jobs/21/qc-stage-transition');
        assert.deepEqual(calls[1].opts, {
            method: 'POST',
            data: { action: 'return_to_annotator', reason: 'Missing vehicles in F10-F20' },
        });

        await transitionJobStageQCAsync(21, 'escalate_l2')(() => {}, getState);
        assert.equal(calls[2].url, '/api/jobs/21/qc-stage-transition');
        assert.deepEqual(calls[2].opts, {
            method: 'POST',
            data: { action: 'escalate_l2' },
        });
    } finally {
        core.config = prevConfig;
        core.server = prevServer;
        core.jobs = prevJobs;
    }
});

test('computeRoundCuboidTarget defaults to 100% across all stages and supports custom schedules & warn/block/off policies', () => {
    assert.equal(DEFAULT_ANNOTATOR_CUBOID_RATE, 1.0);
    assert.equal(DEFAULT_DEPT_HEAD_CUBOID_RATE, 1.0);
    assert.deepEqual(DEFAULT_QC_ROUND_RATES, [1.0, 1.0, 1.0]);
    assert.deepEqual(normalizeQcRoundRates('20, 50, 100'), [0.2, 0.5, 1.0]);
    assert.deepEqual(normalizeQcRoundRates([30, 75, 100]), [0.3, 0.75, 1.0]);
    assert.deepEqual(normalizeQcRoundRates(''), [1.0, 1.0, 1.0]);
    assert.equal(normalizeStageCuboidRate(80, DEFAULT_ANNOTATOR_CUBOID_RATE), 0.8);
    assert.equal(normalizeStageCuboidRate(0, DEFAULT_DEPT_HEAD_CUBOID_RATE), 0);
    assert.equal(normalizeQcRoundPolicy('BLOCK'), 'block');
    assert.equal(normalizeQcRoundPolicy('off'), 'off');
    assert.equal(normalizeQcRoundPolicy('invalid'), 'warn');

    // Fresh default Round 1 -> 100% all_cuboids
    const defR1 = computeRoundCuboidTarget(1, undefined, 25);
    assert.equal(defR1.reviewRound, 1);
    assert.equal(defR1.policy, 'warn');
    assert.equal(defR1.targetRate, 1.0);
    assert.equal(defR1.targetPct, 100);
    assert.equal(defR1.requiredCuboids, 25);
    assert.equal(defR1.cuboidPoolScope, 'all_cuboids');
    assert.equal(defR1.enabled, true);

    // Custom Round 1 -> 20% prelabeled
    const r1 = computeRoundCuboidTarget(1, [0.2, 0.5, 1.0], 25);
    assert.equal(r1.reviewRound, 1);
    assert.equal(r1.policy, 'warn');
    assert.equal(r1.targetRate, 0.2);
    assert.equal(r1.targetPct, 20);
    assert.equal(r1.requiredCuboids, 5);
    assert.equal(r1.cuboidPoolScope, 'prelabeled');
    assert.equal(r1.enabled, true);

    // Custom Round 2 -> 50% all_cuboids (ceil rounding: 25 * 0.5 = 13)
    const r2 = computeRoundCuboidTarget(2, [0.2, 0.5, 1.0], 25, 'warn');
    assert.equal(r2.reviewRound, 2);
    assert.equal(r2.targetRate, 0.5);
    assert.equal(r2.targetPct, 50);
    assert.equal(r2.requiredCuboids, 13);
    assert.equal(r2.cuboidPoolScope, 'all_cuboids');

    // Round 3 -> 100% all_cuboids
    const r3 = computeRoundCuboidTarget(3, undefined, 25, 'block');
    assert.equal(r3.reviewRound, 3);
    assert.equal(r3.policy, 'block');
    assert.equal(r3.targetRate, 1.0);
    assert.equal(r3.targetPct, 100);
    assert.equal(r3.requiredCuboids, 25);
    assert.equal(r3.cuboidPoolScope, 'all_cuboids');

    // Round 5+ -> clamps to last schedule entry (100%)
    const r5 = computeRoundCuboidTarget(5, undefined, 40, 'block');
    assert.equal(r5.reviewRound, 5);
    assert.equal(r5.targetRate, 1.0);
    assert.equal(r5.requiredCuboids, 40);
    assert.equal(r5.cuboidPoolScope, 'all_cuboids');

    // Custom 4-round schedule with percentage numbers > 1.0
    const customR2 = computeRoundCuboidTarget(2, [15, 40, 80, 100], 20, 'block');
    assert.deepEqual(customR2.rates, [0.15, 0.4, 0.8, 1.0]);
    assert.equal(customR2.targetRate, 0.4);
    assert.equal(customR2.targetPct, 40);
    assert.equal(customR2.requiredCuboids, 8);

    // Policy 'off' disables quota requirement (requiredCuboids = 0, enabled = false)
    const offTarget = computeRoundCuboidTarget(1, [0.2, 0.5, 1.0], 50, 'off');
    assert.equal(offTarget.policy, 'off');
    assert.equal(offTarget.enabled, false);
    assert.equal(offTarget.requiredCuboids, 0);
});

test('derivePipelineStepPermissions grants hierarchical canEditAnnotations/canRecallFromAnnotator and locks completed/upward steps', () => {
    const matrix = [
        ['annotator', 'annotator', true, false],
        ['annotator', 'l1_qc', false, false],
        ['annotator', 'completed', false, false],
        ['l1_qc', 'pre_qc', true, false],
        ['l1_qc', 'l1_qc', true, false],
        ['l1_qc', 'annotator', false, true],
        ['l1_qc', 'l2_qc', false, false],
        ['l1_qc', 'completed', false, false],
        ['l2_qc', 'pre_qc', true, false],
        ['l2_qc', 'l1_qc', true, false],
        ['l2_qc', 'l2_qc', true, false],
        ['l2_qc', 'annotator', false, true],
        ['l2_qc', 'dept_head', false, false],
        ['dept_head', 'pre_qc', true, false],
        ['dept_head', 'l1_qc', true, false],
        ['dept_head', 'l2_qc', true, false],
        ['dept_head', 'dept_head', true, false],
        ['dept_head', 'annotator', false, true],
        ['dept_head', 'completed', false, false],
        [null, 'l1_qc', false, false],
    ];
    for (const [role, step, expectedEdit, expectedRecall] of matrix) {
        const perms = derivePipelineStepPermissions(role, step);
        assert.equal(
            perms.canEditAnnotations,
            expectedEdit,
            `canEditAnnotations mismatch for role=${role} step=${step}`,
        );
        assert.equal(
            perms.canRecallFromAnnotator,
            expectedRecall,
            `canRecallFromAnnotator mismatch for role=${role} step=${step}`,
        );
    }
});

test('fetchQcSamplingStatus, fetchJobDefectThresholds, and saveJobDefectThresholds hit expected endpoints', async () => {
    const core = getCore();
    const prevConfig = core.config;
    const prevServer = core.server;

    const calls = [];
    try {
        core.config = { backendAPI: '/api' };
        core.server = {
            request: async (url, opts) => {
                calls.push({ url, opts });
                if (url === '/api/jobs/42/qc-sampling-status') {
                    return {
                        data: {
                            job_id: 42,
                            dimension: '3d',
                            policy: 'warn',
                            review_round: 1,
                            cuboid_pool_scope: 'prelabeled',
                            round_rates: [0.2, 0.5, 1.0],
                            target_cuboid_rate: 0.2,
                            total_cuboids: 30,
                            required_cuboids: 6,
                            inspected_cuboids: 4,
                            inspected_cuboid_rate: 0.1333,
                            threshold_met: false,
                            warning_active: true,
                            target_sample_frames: [2, 8, 15],
                            inspected_frame_numbers: [2],
                            min_dwell_ms: 600,
                            passed: true,
                        },
                    };
                }
                if (url === '/api/jobs/99/qc-sampling-status') {
                    throw new Error('403 Forbidden');
                }
                if (url === '/api/jobs/42/defect-matrix/thresholds' && opts.method === 'GET') {
                    return {
                        data: {
                            job_id: 42,
                            task_id: 7,
                            thresholds: {
                                annotator_cuboid_rate: 1.0,
                                qc_round_cuboid_rates: [1.0, 1.0, 1.0],
                                l2_qc_round_cuboid_rates: [1.0, 1.0],
                                dept_head_cuboid_rate: 1.0,
                                qc_round_policy: 'warn',
                                qc_min_dwell_ms: 600,
                            },
                        },
                    };
                }
                if (url === '/api/jobs/42/defect-matrix/thresholds' && opts.method === 'PUT') {
                    return {
                        data: {
                            job_id: 42,
                            task_id: 7,
                            thresholds: {
                                annotator_cuboid_rate: opts.data.annotator_cuboid_rate,
                                qc_round_cuboid_rates: opts.data.qc_round_cuboid_rates,
                                l2_qc_round_cuboid_rates: opts.data.l2_qc_round_cuboid_rates,
                                dept_head_cuboid_rate: opts.data.dept_head_cuboid_rate,
                                qc_round_policy: opts.data.qc_round_policy,
                                qc_min_dwell_ms: 600,
                            },
                        },
                    };
                }
                throw new Error(`Unexpected request: ${url}`);
            },
        };

        const status = await fetchQcSamplingStatus(42);
        assert.equal(status.review_round, 1);
        assert.equal(status.cuboid_pool_scope, 'prelabeled');
        assert.equal(status.required_cuboids, 6);
        assert.equal(status.threshold_met, false);

        const deniedStatus = await fetchQcSamplingStatus(99);
        assert.equal(deniedStatus, null);

        const loadedThresholds = await fetchJobDefectThresholds(42);
        assert.equal(loadedThresholds.annotator_cuboid_rate, 1.0);
        assert.deepEqual(loadedThresholds.qc_round_cuboid_rates, [1.0, 1.0, 1.0]);
        assert.equal(loadedThresholds.dept_head_cuboid_rate, 1.0);
        assert.equal(loadedThresholds.qc_round_policy, 'warn');

        const savedThresholds = await saveJobDefectThresholds(42, {
            annotator_cuboid_rate: 0.85,
            qc_round_cuboid_rates: [0.25, 0.6, 1.0],
            l2_qc_round_cuboid_rates: [0.5, 1.0],
            dept_head_cuboid_rate: 0.5,
            qc_round_policy: 'block',
            apply_to_task: true,
        });
        assert.equal(savedThresholds.annotator_cuboid_rate, 0.85);
        assert.deepEqual(savedThresholds.qc_round_cuboid_rates, [0.25, 0.6, 1.0]);
        assert.equal(savedThresholds.dept_head_cuboid_rate, 0.5);
        assert.equal(savedThresholds.qc_round_policy, 'block');
        assert.deepEqual(calls[3], {
            url: '/api/jobs/42/defect-matrix/thresholds',
            opts: {
                method: 'PUT',
                data: {
                    annotator_cuboid_rate: 0.85,
                    qc_round_cuboid_rates: [0.25, 0.6, 1.0],
                    l2_qc_round_cuboid_rates: [0.5, 1.0],
                    dept_head_cuboid_rate: 0.5,
                    qc_round_policy: 'block',
                    apply_to_task: true,
                },
            },
        });
    } finally {
        core.config = prevConfig;
        core.server = prevServer;
    }
});

test('Phase 4: CLS-UNCL escalation metadata, isEscalationIssue, and plainTitleForIssue for CLS-UNCL & EXI-MISS visibility', () => {
    assert.equal(CLS_UNCL_DEFAULT_METADATA.code, 'CLS-UNCL');
    assert.equal(CLS_UNCL_DEFAULT_METADATA.owner, 'escalation');
    assert.equal(CLS_UNCL_DEFAULT_METADATA.targetScope, 'point_cloud');

    const badge = getDefectBadgeInfo('CLS-UNCL');
    assert.equal(badge.code, 'CLS-UNCL');
    assert.equal(badge.owner, 'escalation');
    assert.equal(badge.categoryCode, 'E2');

    const unclClass = parseIssueComment('[CLS-UNCL][major] Unclear class [PARAMS:sub_code=CLS-UNCL;unclear_aspect=class]');
    const unclAttr = parseIssueComment('[E2][major] Unclear attr [PARAMS:sub_code=CLS-UNCL;unclear_aspect=attribute]');
    const unclBoth = parseIssueComment('[E4][major] Unclear both [PARAMS:sub_code=CLS-UNCL;unclear_aspect=both]');
    const unclDefault = parseIssueComment('[CLS-UNCL] Unclear object');

    assert.equal(isEscalationIssue(unclClass, null), true);
    assert.equal(isEscalationIssue(unclAttr, null), true);
    assert.equal(isEscalationIssue(unclBoth, null), true);
    assert.equal(isEscalationIssue({ code: 'E2', categoryCode: 'E2', severity: 'major', ref: null, defectTitle: 'Wrong Class', categoryTitle: 'Class', icon: '', color: '', displayNotes: '', params: { sub_code: 'CLS-UNCL' } }, null), true);

    assert.equal(plainTitleForIssue(unclClass), 'Chưa rõ phân lớp');
    assert.equal(plainTitleForIssue(unclAttr), 'Chưa rõ thuộc tính');
    assert.equal(plainTitleForIssue(unclBoth), 'Chưa rõ lớp / thuộc tính');
    assert.equal(plainTitleForIssue(unclDefault), 'Chưa rõ lớp / thuộc tính');

    const catInfo = getIssueCategoryInfo({
        id: 501,
        resolved: false,
        comments: [{ message: '[CLS-UNCL][major] Unclear sedan vs coupe [PARAMS:sub_code=CLS-UNCL;unclear_aspect=class]' }],
    });
    assert.equal(catInfo.category, 'human_qc');
    assert.equal(catInfo.source, 'clarification');

    const missPlain = parseIssueComment('[EXI-MISS][major] Missing object');
    const missImg = parseIssueComment('[E1][major] Missing [PARAMS:sub_code=EXI-MISS;visibility=context_image]');
    const missLidar = parseIssueComment('[EXI-MISS][major] Missing [PARAMS:sub_code=EXI-MISS;visibility=lidar]');
    const missBoth = parseIssueComment('[EXI-MISS][major] Missing [PARAMS:sub_code=EXI-MISS;visibility=both]');

    assert.equal(plainTitleForIssue(missPlain), 'Thiếu đối tượng');
    assert.equal(plainTitleForIssue(missImg), 'Thiếu đối tượng (Ảnh ngữ cảnh)');
    assert.equal(plainTitleForIssue(missLidar), 'Thiếu đối tượng (LiDAR)');
    assert.equal(plainTitleForIssue(missBoth), 'Thiếu đối tượng (Ảnh + LiDAR)');
});

test('Phase 4: getIssueDisputeInfo preserves dispute across [UNCLEAR] and getIssueResolutionBasis parses consensus/customer', () => {
    const baseComment = { message: '[GEO-SIZE][major] Bad fit' };
    const disputeComment = { message: '[ADDRESSED] Dispute: LiDAR returns are sparse mirror reflections' };
    const unclearEscalation = { message: '[UNCLEAR] Dispute escalated for consensus/customer ruling' };

    // Active dispute before escalation
    const disputed = getIssueDisputeInfo({
        resolved: false,
        comments: [baseComment, disputeComment],
    });
    assert.deepEqual(disputed, {
        isDisputed: true,
        comment: 'LiDAR returns are sparse mirror reflections',
    });

    // Preserved across L1 QC [UNCLEAR] escalation
    const escalatedDispute = getIssueDisputeInfo({
        resolved: false,
        comments: [baseComment, disputeComment, unclearEscalation],
    });
    assert.deepEqual(escalatedDispute, {
        isDisputed: true,
        comment: 'LiDAR returns are sparse mirror reflections',
    });

    // Cleared by [REOPENED]
    assert.equal(
        getIssueDisputeInfo({
            resolved: false,
            comments: [baseComment, disputeComment, unclearEscalation, { message: '[REOPENED]' }],
        }).isDisputed,
        false,
    );

    // Cleared by non-dispute [ADDRESSED]
    assert.equal(
        getIssueDisputeInfo({
            resolved: false,
            comments: [baseComment, disputeComment, { message: '[ADDRESSED] Checked & fixed full track' }],
        }).isDisputed,
        false,
    );

    // Cleared when resolved
    assert.equal(
        getIssueDisputeInfo({
            resolved: true,
            comments: [baseComment, disputeComment],
        }).isDisputed,
        false,
    );

    // Resolution basis parsing
    assert.equal(
        getIssueResolutionBasis({
            resolved: true,
            comments: [
                baseComment,
                disputeComment,
                { message: `[RESOLVED]${CONSENSUS_BASIS_TAG} Estimation accepted with consensus` },
            ],
        }),
        'consensus',
    );
    assert.equal(
        getIssueResolutionBasis({
            resolved: true,
            comments: [
                baseComment,
                disputeComment,
                { message: `[RESOLVED]${CUSTOMER_BASIS_TAG} Estimation accepted from customer: per v2 spec` },
            ],
        }),
        'customer',
    );
    assert.equal(
        getIssueResolutionBasis({
            resolved: false,
            comments: [
                baseComment,
                { message: `[RESOLVED]${CONSENSUS_BASIS_TAG} Estimation accepted with consensus` },
                { message: '[REOPENED]' },
            ],
        }),
        null,
    );
    assert.equal(
        getIssueResolutionBasis({
            resolved: true,
            comments: [baseComment, { message: '[NOT-AN-ISSUE]' }],
        }),
        null,
    );
    assert.equal(
        getIssueResolutionBasis({
            resolved: true,
            comments: [baseComment, { message: '[RESOLVED] Verified fix' }],
        }),
        null,
    );
});

test('Phase 4: deriveIssueCardActions gates showEscalateDispute, showAcceptConsensus, showAcceptCustomer and thunks post transitions', async () => {
    for (const role of [...ALL_ROLES, null]) {
        const disputedOpen = deriveIssueCardActions({
            role,
            isEscalation: false,
            resolved: false,
            status: 'addressed',
            isAddressed: true,
            isDisputed: true,
        });
        const disputedAlreadyUnclear = deriveIssueCardActions({
            role,
            isEscalation: false,
            resolved: false,
            status: 'unclear',
            isAddressed: false,
            isDisputed: true,
        });
        const escalationOpen = deriveIssueCardActions({
            role,
            isEscalation: true,
            resolved: false,
            status: 'open',
        });
        const disputedResolved = deriveIssueCardActions({
            role,
            isEscalation: false,
            resolved: true,
            status: 'resolved',
            isDisputed: true,
        });

        const isL1 = role === 'l1_qc';
        const canAdjudicate = role !== null && ['l1_qc', 'l2_qc', 'dept_head'].includes(role);

        assert.equal(disputedOpen.showEscalateDispute, isL1, `showEscalateDispute mismatch for ${role}`);
        assert.equal(disputedAlreadyUnclear.showEscalateDispute, false, `unclear dispute should hide Escalate for ${role}`);
        assert.equal(escalationOpen.showEscalateDispute, false, `escalation should not showEscalateDispute for ${role}`);

        assert.equal(disputedOpen.showAcceptConsensus, canAdjudicate, `disputed showAcceptConsensus mismatch for ${role}`);
        assert.equal(disputedOpen.showAcceptCustomer, canAdjudicate, `disputed showAcceptCustomer mismatch for ${role}`);
        assert.equal(disputedAlreadyUnclear.showAcceptConsensus, canAdjudicate);
        assert.equal(disputedAlreadyUnclear.showAcceptCustomer, canAdjudicate);
        assert.equal(escalationOpen.showAcceptConsensus, canAdjudicate, `escalation showAcceptConsensus mismatch for ${role}`);
        assert.equal(escalationOpen.showAcceptCustomer, canAdjudicate, `escalation showAcceptCustomer mismatch for ${role}`);

        assert.equal(disputedResolved.showAcceptConsensus, false);
        assert.equal(disputedResolved.showAcceptCustomer, false);
        assert.equal(disputedResolved.showEscalateDispute, false);
    }

    // Verify resolveIssueConsensusAsync & resolveIssueCustomerAsync hit atomic qc-transition endpoint
    const core = getCore();
    const prevConfig = core.config;
    const prevServer = core.server;
    const calls = [];
    try {
        core.config = { backendAPI: '/api' };
        core.server = {
            request: async (url, opts) => {
                calls.push({ url, opts });
                return {
                    data: {
                        id: 77,
                        resolved: true,
                        comment: {
                            id: 901,
                            message: opts.data.transition === 'resolve_consensus' ?
                                '[RESOLVED][BASIS:consensus] Estimation accepted with consensus' :
                                '[RESOLVED][BASIS:customer] Estimation accepted from customer',
                        },
                    },
                };
            },
        };
        const makeState = () => ({
            auth: { user: { username: 'tl1' } },
            review: {
                issues: [
                    {
                        id: 77,
                        resolved: false,
                        comments: [{ id: 1, message: '[CLS-UNCL] Unclear [PARAMS:sub_code=CLS-UNCL;unclear_aspect=both]' }],
                    },
                ],
            },
            annotation: { player: { frame: { number: 3 } } },
        });

        await resolveIssueConsensusAsync(77)(() => {}, makeState);
        await resolveIssueCustomerAsync(77, 'approved in weekly sync')(() => {}, makeState);

        assert.equal(calls.length, 2);
        assert.equal(calls[0].url, '/api/issues/77/qc-transition');
        assert.equal(calls[0].opts.data.transition, 'resolve_consensus');
        assert.equal(calls[1].url, '/api/issues/77/qc-transition');
        assert.equal(calls[1].opts.data.transition, 'resolve_customer');
        assert.equal(calls[1].opts.data.detail, 'approved in weekly sync');
    } finally {
        core.config = prevConfig;
        core.server = prevServer;
    }
});

test('deriveIssueCardActions.showEdit, showQcFixed, and editIssueQCAsync allow hierarchical L1/L2/DeptHead authority and gate minor fixes', async () => {
    // Hierarchical step permissions for regular & escalation issues
    const allowedCombos = [
        ['l1_qc', 'pre_qc'],
        ['l1_qc', 'annotator'],
        ['l1_qc', 'l1_qc'],
        ['l1_qc', 'team_lead'],
        ['l1_qc', undefined],
        ['l2_qc', 'pre_qc'],
        ['l2_qc', 'annotator'],
        ['l2_qc', 'l1_qc'],
        ['l2_qc', 'l2_qc'],
        ['l2_qc', undefined],
        ['dept_head', 'pre_qc'],
        ['dept_head', 'annotator'],
        ['dept_head', 'l1_qc'],
        ['dept_head', 'l2_qc'],
        ['dept_head', 'dept_head'],
        ['dept_head', undefined],
    ];
    for (const [role, pipelineStep] of allowedCombos) {
        for (const isEscalation of [false, true]) {
            const card = deriveIssueCardActions({
                role,
                pipelineStep,
                isEscalation,
                resolved: false,
            });
            assert.equal(card.showEdit, true, `expected showEdit=true for role=${role} step=${pipelineStep} esc=${isEscalation}`);
        }
    }

    // Blocked combinations: annotator, unassigned, legacy team_lead role, upward tier, resolved, completed, pipeline hold
    const blockedCases = [
        { role: 'annotator', pipelineStep: 'annotator', resolved: false },
        { role: null, pipelineStep: 'l1_qc', resolved: false },
        { role: 'team_lead', pipelineStep: 'l1_qc', resolved: false },
        { role: 'l1_qc', pipelineStep: 'l2_qc', resolved: false },
        { role: 'l1_qc', pipelineStep: 'dept_head', resolved: false },
        { role: 'l1_qc', pipelineStep: 'completed', resolved: false },
        { role: 'l2_qc', pipelineStep: 'dept_head', resolved: false },
        { role: 'l2_qc', pipelineStep: 'completed', resolved: false },
        { role: 'dept_head', pipelineStep: 'completed', resolved: false },
        { role: 'l1_qc', pipelineStep: 'l1_qc', resolved: true },
        { role: 'l1_qc', pipelineStep: 'l1_qc', resolved: false, isPipelineHold: true },
    ];
    for (const tc of blockedCases) {
        const card = deriveIssueCardActions(tc);
        assert.equal(card.showEdit, false, `expected showEdit=false for ${JSON.stringify(tc)}`);
    }

    // Major defects allow showQcFixed when canEditAnnotations=true; Minor defects forbid showQcFixed and block showAccept until addressed
    assert.equal(
        deriveIssueCardActions({
            role: 'l2_qc',
            pipelineStep: 'l1_qc',
            canEditAnnotations: true,
            severity: 'major',
            resolved: false,
        }).showQcFixed,
        true,
    );
    assert.equal(
        deriveIssueCardActions({
            role: 'l2_qc',
            pipelineStep: 'l1_qc',
            canEditAnnotations: true,
            severity: 'minor',
            resolved: false,
            isAddressed: false,
        }).showQcFixed,
        false,
    );
    assert.equal(
        deriveIssueCardActions({
            role: 'l2_qc',
            pipelineStep: 'annotator',
            canEditAnnotations: false,
            severity: 'major',
            resolved: false,
        }).showQcFixed,
        false,
    );

    // Verify editIssueQCAsync hits atomic qc-transition endpoint and updates comments[0], position, frame in place
    const core = getCore();
    const prevConfig = core.config;
    const prevServer = core.server;
    const calls = [];
    const dispatched = [];
    const issueObj = {
        id: 88,
        frame: 2,
        position: [0, 0, 0, 0, 0, 0, 1, 1, 1, 0, 105, 0, 0, 0, 0, 0],
        resolved: false,
        comments: [
            { id: 10, message: '[E3][major][REF:auto:104:size] Auto warning [PARAMS:sub_code=GEO-SIZE]' },
            { id: 11, message: '[ADDRESSED] Followup reply' },
        ],
    };
    const newPos = [1, 2, 0.5, 0, 0, 0, 1, 1, 1, 0, 105, 0, 0, 0, 0, 0];
    try {
        core.config = { backendAPI: '/api' };
        core.server = {
            request: async (url, opts) => {
                calls.push({ url, opts });
                return {
                    data: {
                        id: 88,
                        resolved: false,
                        frame: 6,
                        position: newPos,
                        comment: {
                            id: 10,
                            message: '[E2][critical] Wrong class (should be Pedestrian) — fix across full track: Pedestrian in lane [PARAMS:expected_class=Pedestrian;sub_code=CLS-LABEL]',
                        },
                    },
                };
            },
        };
        const getState = () => ({
            auth: { user: { username: 'l1' } },
            review: { issues: [issueObj] },
            annotation: { player: { frame: { number: 6 } } },
        });
        await editIssueQCAsync(88, {
            code: 'CLS-LABEL',
            severity: 'critical',
            message: 'Wrong class (should be Pedestrian) — fix across full track: Pedestrian in lane',
            params: { sub_code: 'CLS-LABEL', expected_class: 'Pedestrian' },
            frames: [],
            position: newPos,
            frame: 6,
        })((action) => dispatched.push(action), getState);

        assert.equal(calls.length, 1);
        assert.equal(calls[0].url, '/api/issues/88/qc-transition');
        assert.equal(calls[0].opts.method, 'POST');
        assert.equal(calls[0].opts.data.transition, 'edit_defect');
        assert.equal(calls[0].opts.data.defect_code, 'CLS-LABEL');
        assert.equal(calls[0].opts.data.severity, 'critical');
        assert.deepEqual(calls[0].opts.data.frames, []);
        assert.equal(calls[0].opts.data.frame, 6);
        assert.deepEqual(calls[0].opts.data.position, newPos);

        // First comment mutated in place without appending an extra comment
        assert.equal(issueObj.comments.length, 2);
        assert.match(issueObj.comments[0].message, /\[critical\]/);
        assert.equal(issueObj.comments[1].message, '[ADDRESSED] Followup reply');
        assert.equal(issueObj.frame, 6);
        assert.deepEqual(issueObj.position, newPos);
        assert.ok(dispatched.some((a) => a.type === 'COMMENT_ISSUE_SUCCESS'));
    } finally {
        core.config = prevConfig;
        core.server = prevServer;
    }
});
