// Tests for folded 2D/3D quick-issue logger, VanoHub taxonomy aliases, ruling helpers, and DI core.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');

const {
    bindIssuePositionToTrack,
    getIssueTrackServerID,
    getIssueShapeServerID,
    encode2dPosition,
    encode3dPositionSimple,
} = require(path.join(__dirname, '.build/utils/issue-track.cjs'));

const {
    mapToPrimaryCategory,
    parseIssueComment,
    getDefectBadgeInfo,
    formatIssueFrameLabel,
    formatIssueObjectLabel,
} = require(path.join(__dirname, '.build/utils/issue-taxonomy.cjs'));
const { deriveDefectContextMenuAccess } = require(
    path.join(__dirname, '.build/utils/defect-menu.cjs'),
);

const {
    QUICK_DEFECT_OPTIONS,
    QUICK_CLARIFICATION_OPTIONS,
    getQuickSeverityFloor,
    resolveBoundObjectForQuickLogger,
    shouldShowQuickIssueSliderTrigger,
    buildQuickIssuePayload,
    groupIssuesByFrame,
    summarizeQuickIssues,
    subscribeOpenQuickLogger,
    triggerOpenQuickLogger,
    formatQuickSubmissionError,
} = require(path.join(__dirname, '.build/utils/quick-issue-logger-core.cjs'));

test('encode2dPosition handles rectangle, ellipse, mask, 16-element polygon collapse, and frame fallback', () => {
    const rect = encode2dPosition({ shapeType: 'rectangle', points: [10, 20, 50, 80] });
    assert.deepEqual(rect, [10, 20, 50, 20, 50, 80, 10, 80]);

    const mask = encode2dPosition({ shapeType: 'mask', points: [1, 2, 3, 10, 20, 30, 40] });
    assert.deepEqual(mask, [10, 20, 30, 20, 30, 40, 10, 40]);

    // 16-coord 2D polygon must collapse to 8 bbox corners so it never collides with 16-float 3D position
    const poly16 = [10, 10, 50, 10, 90, 20, 95, 60, 80, 90, 41, 95, 15, 80, 5, 40];
    const collapsed = encode2dPosition({ shapeType: 'polygon', points: poly16 });
    assert.equal(collapsed.length, 8);
    assert.deepEqual(collapsed, [5, 10, 95, 10, 95, 95, 5, 95]);

    assert.deepEqual(encode2dPosition({ frameWidth: 1920, frameHeight: 1080 }), [960, 540]);
    assert.deepEqual(encode2dPosition({}), [24, 24]);
});

test('3D slot readers enforce mutual exclusivity between slot 10 (track) and slot 11 (shape)', () => {
    const pos = encode3dPositionSimple({ dimension: '3d', trackId: 42 });
    assert.equal(getIssueTrackServerID(pos), 42);
    assert.equal(getIssueShapeServerID(pos), null);

    // Corrupting slot 11 alongside slot 10 must reject both
    const both = [...pos];
    both[11] = 100;
    assert.equal(getIssueTrackServerID(both), null);
    assert.equal(getIssueShapeServerID(both), null);

    // Non-3D fallback returns [0, 0]
    assert.deepEqual(encode3dPositionSimple({ dimension: '2d', trackId: 42 }), [0, 0]);
});

test('VanoHub taxonomy aliases and BDD_/DMS_ prefixes map onto VanoHub SSoT E1..E6', () => {
    assert.equal(mapToPrimaryCategory('EXI-MISS'), 'E1');
    assert.equal(mapToPrimaryCategory('EXI-FP'), 'E4');
    assert.equal(mapToPrimaryCategory('EXI-EXTRA'), 'E4');
    assert.equal(mapToPrimaryCategory('CLS-WRG'), 'E2');
    assert.equal(mapToPrimaryCategory('POS-SHIFT'), 'E3');
    assert.equal(mapToPrimaryCategory('DIM-SIZE'), 'E3');
    assert.equal(mapToPrimaryCategory('ROT-YAW'), 'E3');
    assert.equal(mapToPrimaryCategory('BND-DRIFT'), 'E3');
    assert.equal(mapToPrimaryCategory('ATR-WRG'), 'E5');
    assert.equal(mapToPrimaryCategory('OCC-WRG'), 'E5');
    assert.equal(mapToPrimaryCategory('LOG-REL'), 'E5');
    assert.equal(mapToPrimaryCategory('TRK-BRK'), 'E6');
    assert.equal(mapToPrimaryCategory('BDD_MISSED_CAR'), 'E1');
    assert.equal(mapToPrimaryCategory('BDD_DUPLICATE_BOX'), 'E4');
    assert.equal(mapToPrimaryCategory('BDD_INVALID_TAXONOMY'), 'E2');
    assert.equal(mapToPrimaryCategory('BDD_BOX_DRIFT'), 'E3');
    assert.equal(mapToPrimaryCategory('DMS_OCC_WRONG'), 'E5');
    assert.equal(mapToPrimaryCategory('DMS_001_SWITCH'), 'E6');
    assert.equal(mapToPrimaryCategory('DMS_005_YAW'), 'E3');

    // Case-insensitive comment parsing
    const parsed = parseIssueComment('[cls-wrg][MAJOR] Truck labeled as car [FRAMES:10-20]');
    assert.equal(parsed.code, 'CLS-WRG');
    assert.equal(parsed.categoryCode, 'E2');
    assert.equal(parsed.severity, 'major');
    assert.deepEqual(parsed.frameSpan, [10, 20]);

    const badge = getDefectBadgeInfo('ATR-WRG');
    assert.equal(badge.categoryCode, 'E5');
});

test('frame/object label helpers and 3D context-menu workspace access rules', () => {
    assert.equal(formatIssueFrameLabel({ frameNumber: 5 }), 'Frame #5');
    assert.equal(formatIssueFrameLabel({ frameNumber: 5, frameStart: 5, frameEnd: 5 }), 'Frame #5');
    assert.equal(formatIssueFrameLabel({ frameNumber: 5, frameStart: 2, frameEnd: 9 }), 'Frame #2–9 (tại #5)');
    assert.equal(formatIssueObjectLabel({ trackId: 12 }), 'Track #12');
    assert.equal(formatIssueObjectLabel({ shapeId: 7 }), 'Shape #7');
    assert.equal(formatIssueObjectLabel({}), null);

    // Review workspace: cuboid + point-cloud defect logging enabled
    assert.deepEqual(
        deriveDefectContextMenuAccess({ is3D: true, workspace: 'Review' }),
        { shapeMenuAllowed: true, pointMenuAllowed: true },
    );
    // Standard 3D: point-cloud logging enabled, cuboid right-click stays native CVAT unless readonlyReview is active
    assert.deepEqual(
        deriveDefectContextMenuAccess({ is3D: true, workspace: 'Standard 3D' }),
        { shapeMenuAllowed: false, pointMenuAllowed: true },
    );
    assert.deepEqual(
        deriveDefectContextMenuAccess({ is3D: true, workspace: 'Standard 3D', readonlyReview: true }),
        { shapeMenuAllowed: true, pointMenuAllowed: true },
    );
    // 2D job: 3D context menu disabled
    assert.deepEqual(
        deriveDefectContextMenuAccess({ is3D: false, workspace: 'Review' }),
        { shapeMenuAllowed: false, pointMenuAllowed: false },
    );
});

test('resolveBoundObjectForQuickLogger and buildQuickIssuePayload work for both 2D and 3D', () => {
    const bound2d = resolveBoundObjectForQuickLogger(
        1,
        [{ clientID: 1, objectType: 'shape', serverID: 77, shapeType: 'rectangle', points: [10, 20, 40, 60], rotation: 0 }],
        '2d',
    );
    assert.equal(bound2d.isBound, true);
    assert.equal(bound2d.labelText, 'Shape #77');

    const payload2d = buildQuickIssuePayload({
        dimension: '2d',
        frameNumber: 3,
        frameWidth: 1280,
        frameHeight: 720,
        boundObject: bound2d,
        mode: 'defect',
        code: 'CLS-LABEL',
        severity: 'minor', // clamped up to major floor
        description: 'Wrong class',
        frameStart: 3,
        frameEnd: 5,
    });
    assert.equal(payload2d.message, '[CLS-WRG][major] Wrong class [FRAMES:3-5]');
    assert.deepEqual(payload2d.position, [10, 20, 40, 20, 40, 60, 10, 60]);

    const bound3d = resolveBoundObjectForQuickLogger(
        2,
        [{ clientID: 2, objectType: 'track', serverID: 99, points: [1, 2, 3, 0, 0, 0.5, 4, 2, 1.5] }],
        '3d',
    );
    assert.equal(bound3d.isBound, true);
    assert.equal(bound3d.trackId, 99);

    const payload3d = buildQuickIssuePayload({
        dimension: '3d',
        frameNumber: 8,
        boundObject: bound3d,
        mode: 'clarification',
        code: 'CLS-UNCL',
        severity: 'major',
        description: 'Hard to tell class',
        unclearAspect: 'class',
    });
    assert.equal(
        payload3d.message,
        '[CLS-UNCL][major] Hard to tell class [PARAMS:sub_code=CLS-UNCL;unclear_aspect=class]',
    );
    assert.equal(payload3d.position.length, 16);
    assert.equal(getIssueTrackServerID(payload3d.position), 99);

    assert.throws(() => buildQuickIssuePayload({
        dimension: '2d',
        frameNumber: 0,
        boundObject: bound2d,
        mode: 'defect',
        code: 'CLS-LABEL',
        description: '   ',
    }));
});

test('groupIssuesByFrame, summarizeQuickIssues, modal bus, and error formatting', () => {
    const posBound = bindIssuePositionToTrack([1, 2, 3, 0, 0, 0, 4, 2, 1.5, 0, 0, 0, 0, 0, 0, 0], 55);
    const issues = [
        {
            frame: 4,
            resolved: false,
            position: posBound,
            comments: [{ id: 1, message: '[GEO-POS][major] shifted' }],
        },
        {
            frame: 4,
            resolved: false,
            position: [10, 20],
            comments: [
                { id: 2, message: '[CLS-UNK][major] unknown' },
                { id: 3, message: '[ADDRESSED] Dispute: clearly a cyclist' },
            ],
        },
        {
            frame: 9,
            resolved: true,
            position: [10, 20],
            comments: [{ id: 4, message: '[CLS-LABEL][major] fixed' }],
        },
    ];

    const grouped = groupIssuesByFrame(issues);
    assert.equal(grouped.get(4).length, 2);
    assert.equal(grouped.get(9).length, 1);

    const summary = summarizeQuickIssues(issues, 4);
    assert.deepEqual(summary, {
        total: 3,
        openCount: 2,
        frameOpenCount: 2,
        escalationCount: 1,
        disputedCount: 1,
        bound3dCount: 1,
    });

    let opens = 0;
    const unsub = subscribeOpenQuickLogger(() => { opens += 1; });
    triggerOpenQuickLogger();
    unsub();
    triggerOpenQuickLogger();
    assert.equal(opens, 1);

    const err403 = formatQuickSubmissionError({ code: 403, message: 'Forbidden' });
    assert.match(err403, /403/);
    assert.match(err403, /assignee/i);

    assert.equal(shouldShowQuickIssueSliderTrigger('2d'), true);
    assert.equal(shouldShowQuickIssueSliderTrigger(undefined), true);
    assert.equal(shouldShowQuickIssueSliderTrigger('3d'), true);
    assert.equal(shouldShowQuickIssueSliderTrigger('3D'), true);
    assert.equal(shouldShowQuickIssueSliderTrigger('audio'), false);
});

test('canonical E1-E6 floors, minor allowance on EXI-FP/OCC-WRG, verdict=edge, and EXI-MISS unbinding', () => {
    assert.deepEqual(
        QUICK_DEFECT_OPTIONS.map((o) => [o.code, o.category, o.floor]),
        [
            ['EXI-MISS', 'E1', 'major'],
            ['CLS-WRG', 'E2', 'major'],
            ['GEO-HDG', 'E3', 'major'],
            ['POS-SHIFT', 'E3', 'major'],
            ['DIM-SIZE', 'E3', 'major'],
            ['ROT-YAW', 'E3', 'major'],
            ['BND-DRIFT', 'E3', 'major'],
            ['EXI-FP', 'E4', 'minor'],
            ['ATR-WRG', 'E5', 'major'],
            ['OCC-WRG', 'E5', 'minor'],
            ['TRK-IDSW', 'E6', 'major'],
            ['TRK-BRK', 'E6', 'major'],
        ],
    );
    assert.deepEqual(QUICK_CLARIFICATION_OPTIONS.map((o) => o.code), ['CLS-UNK', 'CLS-UNCL']);
    assert.equal(getQuickSeverityFloor('EXI-FP'), 'minor');
    assert.equal(getQuickSeverityFloor('OCC-WRG'), 'minor');
    assert.equal(getQuickSeverityFloor('ATR-WRG'), 'major');

    const bound3d = resolveBoundObjectForQuickLogger(
        1,
        [{ clientID: 1, objectType: 'track', serverID: 44, points: [1, 2, 3, 0, 0, 0, 4, 2, 1.5] }],
        '3d',
    );

    // Minor allowed on EXI-FP + verdict=edge emitted via [PARAMS:verdict=edge]
    const edgeFp = buildQuickIssuePayload({
        dimension: '3d',
        frameNumber: 12,
        boundObject: bound3d,
        mode: 'defect',
        code: 'EXI-FP',
        severity: 'minor',
        verdict: 'edge',
        description: 'Noise cluster on boundary',
        frameStart: 10,
        frameEnd: 15,
    });
    assert.equal(edgeFp.severity, 'minor');
    assert.equal(edgeFp.verdict, 'edge');
    assert.equal(edgeFp.message, '[EXI-FP][minor] Noise cluster on boundary [PARAMS:verdict=edge] [FRAMES:10-15]');
    assert.equal(getIssueTrackServerID(edgeFp.position), 44);
    assert.equal(parseIssueComment(edgeFp.message).verdict, 'edge');

    // EXI-MISS always unbinds object IDs and ignores verdict=edge so FPY missing_tracks stays accurate
    const miss3d = buildQuickIssuePayload({
        dimension: '3d',
        frameNumber: 7,
        boundObject: bound3d,
        mode: 'defect',
        code: 'EXI-MISS',
        severity: 'minor',
        verdict: 'edge',
        description: 'Pedestrian missed',
    });
    assert.equal(miss3d.severity, 'major');
    assert.equal(miss3d.verdict, 'fail');
    assert.equal(miss3d.message, '[EXI-MISS][major] Pedestrian missed');
    assert.equal(getIssueTrackServerID(miss3d.position), null);
    assert.equal(getIssueShapeServerID(miss3d.position), null);
});

test('mandatory QC/PM read-only lock when job.stage !== annotation & edit shortcut blocker', () => {
    const {
        shouldLockAnnotationsForStage,
        shouldBlockReadonlyEditKey,
    } = require('./.build/utils/quick-issue-logger-core.cjs');

    assert.equal(shouldLockAnnotationsForStage('annotation'), false);
    assert.equal(shouldLockAnnotationsForStage('ANNOTATION'), false);
    assert.equal(shouldLockAnnotationsForStage(''), false);
    assert.equal(shouldLockAnnotationsForStage(null), false);
    assert.equal(shouldLockAnnotationsForStage('validation'), true);
    assert.equal(shouldLockAnnotationsForStage('acceptance'), true);

    assert.equal(shouldBlockReadonlyEditKey({ key: 's', ctrlKey: true, target: { tagName: 'DIV' } }), true);
    assert.equal(shouldBlockReadonlyEditKey({ key: 'Delete', target: { tagName: 'CANVAS' } }), true);
    assert.equal(shouldBlockReadonlyEditKey({ key: 'Backspace', target: { tagName: 'BODY' } }), true);
    assert.equal(shouldBlockReadonlyEditKey({ key: 'ArrowRight', target: { tagName: 'BODY' } }), false);
    assert.equal(shouldBlockReadonlyEditKey({ key: 'Backspace', target: { tagName: 'INPUT' } }), false);
    assert.equal(
        shouldBlockReadonlyEditKey({ key: 'Delete', target: { tagName: 'DIV', closest: () => ({}) } }),
        false,
    );
});
