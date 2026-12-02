// Tests of the issue status shown in the Issues tab (cvat-ui/src/utils/issue-resolution.ts).
const { test } = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');

const {
    getIssueStatus,
    isResolutionComment,
    isIssueReopened,
    isIssueQcFixed,
    getIssueDisputeInfo,
    getPrelabelFpDismissalFromComments,
    formatThreadComment,
} = require(
    path.join(__dirname, '.build/utils/issue-resolution.cjs'),
);
const { compute9DofDelta, formatParamsDeltaTag } = require(
    path.join(__dirname, '.build/utils/qc-audit-logger.cjs'),
);

const issue = (resolved, ...messages) => ({ resolved, comments: messages.map((message) => ({ message })) });

test('an unresolved issue is open, whatever its comments say', () => {
    assert.equal(getIssueStatus(issue(false, '[GEO-HDG][major] heading flipped', '[NOT-AN-ISSUE]')), 'open');
});

test('a resolved issue is resolved', () => {
    assert.equal(getIssueStatus(issue(true, '[GEO-HDG][major] heading flipped', 'fixed')), 'resolved');
});

test('a resolved issue marked as not an issue is not an issue', () => {
    assert.equal(getIssueStatus(issue(true, '[GEO-HDG][major] heading flipped', '[NOT-AN-ISSUE]')), 'not-an-issue');
});

test('replies after the mark do not change it', () => {
    assert.equal(getIssueStatus(issue(true, '[GEO-YAW][minor] x', '[NOT-AN-ISSUE]', 'ok, thanks')), 'not-an-issue');
});

test('reopened then resolved again is resolved, not "not an issue"', () => {
    assert.equal(
        getIssueStatus(issue(true, '[GEO-YAW][minor] x', '[NOT-AN-ISSUE]', '[REOPENED]', 'fixed now')),
        'resolved',
    );
});

test('the marker must start the comment', () => {
    assert.equal(isResolutionComment('this is [NOT-AN-ISSUE]'), false);
    assert.equal(isResolutionComment('[NOT-AN-ISSUE]'), true);
    assert.equal(isResolutionComment('[REOPENED]'), true);
    assert.equal(isResolutionComment('[ADDRESSED]'), true);
    assert.equal(isResolutionComment('[UNCLEAR]'), true);
    assert.equal(isResolutionComment(undefined), false);
});

test('an unresolved issue marked [ADDRESSED] shows addressed until reopened or resolved', () => {
    assert.equal(getIssueStatus(issue(false, '[GEO-HDG][major] flipped', '[ADDRESSED]')), 'addressed');
    assert.equal(
        getIssueStatus(issue(false, '[GEO-HDG][major] flipped', '[ADDRESSED]', '[REOPENED]')),
        'open',
    );
    assert.equal(
        getIssueStatus(issue(true, '[GEO-HDG][major] flipped', '[ADDRESSED]')),
        'resolved',
    );
});

test('an unresolved issue marked [UNCLEAR] shows unclear until reopened or addressed', () => {
    assert.equal(getIssueStatus(issue(false, '[GEO-HDG][major] flipped', '[UNCLEAR]')), 'unclear');
    assert.equal(
        getIssueStatus(issue(false, '[GEO-HDG][major] flipped', '[UNCLEAR]', '[REOPENED]')),
        'open',
    );
    assert.equal(
        getIssueStatus(issue(false, '[GEO-HDG][major] flipped', '[UNCLEAR]', '[ADDRESSED]')),
        'addressed',
    );
});

test('isIssueReopened distinguishes fresh Open from Round-2 Reopened and resets on Reworked/Closed', () => {
    assert.equal(isIssueReopened(issue(false, '[E3][major] Incorrect Geometry')), false);
    assert.equal(isIssueReopened(issue(false, '[E3][major] Incorrect Geometry', '[ADDRESSED]')), false);
    assert.equal(
        isIssueReopened(issue(false, '[E3][major] Incorrect Geometry', '[ADDRESSED]', '[REOPENED]')),
        true,
    );
    assert.equal(
        isIssueReopened(issue(false, '[E3][major] Incorrect Geometry', '[ADDRESSED]', '[REOPENED]', 'will fix')),
        true,
    );
    assert.equal(
        isIssueReopened(issue(false, '[E3][major] Incorrect Geometry', '[ADDRESSED]', '[REOPENED]', '[ADDRESSED]')),
        false,
    );
    assert.equal(
        isIssueReopened(issue(true, '[E3][major] Incorrect Geometry', '[ADDRESSED]', '[REOPENED]')),
        false,
    );
});

test('getIssueDisputeInfo parses [ADDRESSED] Dispute comments correctly', () => {
    assert.deepEqual(
        getIssueDisputeInfo(issue(false, '[E3][major] Incorrect Geometry', '[ADDRESSED] Dispute: ghost reflection')),
        { isDisputed: true, comment: 'ghost reflection' },
    );
    assert.deepEqual(
        getIssueDisputeInfo(issue(false, '[E3][major] Incorrect Geometry', '[ADDRESSED] [DISPUTE] LiDAR points are noise')),
        { isDisputed: true, comment: 'LiDAR points are noise' },
    );
    assert.deepEqual(
        getIssueDisputeInfo(issue(false, '[E3][major] Incorrect Geometry', '[ADDRESSED] Dispute')),
        { isDisputed: true, comment: '' },
    );
    assert.deepEqual(
        getIssueDisputeInfo(issue(false, '[E3][major] Incorrect Geometry', '[ADDRESSED] Fixed via inline cuboid editor')),
        { isDisputed: false, comment: '' },
    );
    assert.deepEqual(
        getIssueDisputeInfo(issue(false, '[E3][major] Incorrect Geometry', '[ADDRESSED]')),
        { isDisputed: false, comment: '' },
    );
    assert.deepEqual(
        getIssueDisputeInfo(issue(true, '[E3][major] Incorrect Geometry', '[ADDRESSED] Dispute: something')),
        { isDisputed: false, comment: '' },
    );
});

test('isIssueQcFixed detects [QC-FIXED] comments and compute9DofDelta formats parameter deltas', () => {
    assert.equal(isResolutionComment('[QC-FIXED] Flipped 180 deg'), true);
    assert.equal(
        isIssueQcFixed(issue(true, '[GEO-HDG][minor] Flipped', '[QC-FIXED] Flipped 180 deg [PARAMS:action=flip_180]')),
        true,
    );
    assert.equal(
        isIssueQcFixed(issue(false, '[GEO-HDG][minor] Flipped', '[QC-FIXED] Flipped 180 deg', '[REOPENED]')),
        false,
    );

    const beforePts = [10, 2, 0.5, 0, 0, 0, 4.5, 1.9, 1.6];
    const afterPts = [10.15, 2, 0.4, 0, 0, Math.PI, 4.6, 1.9, 1.6];
    const summary = compute9DofDelta(beforePts, afterPts);
    assert.equal(summary.dl_m, 0.1);
    assert.equal(summary.dx_m, 0.15);
    const tag = formatParamsDeltaTag('flip_180', summary);
    assert.equal(tag.fix, 'flip_180');
    assert.equal(tag.lwh_m, '4.50x1.90x1.60->4.60x1.90x1.60');
});

test('prelabel false-positive dismissal [PRELABEL-FP] resolves status and parses audit details', () => {
    assert.equal(isResolutionComment('[PRELABEL-FP] Sensor glare reflection'), true);
    assert.equal(
        getIssueStatus(issue(true, '[EXI-EXTRA][major][REF:preqc:0:track_3:ghost] Ghost box', '[PRELABEL-FP] Sensor glare')),
        'prelabel-fp',
    );
    assert.equal(
        getIssueStatus(
            issue(false, '[EXI-EXTRA][major][REF:preqc:0:track_3:ghost] Ghost box', '[PRELABEL-FP] Glare', '[REOPENED]'),
        ),
        'open',
    );

    const dismissedIssue = {
        resolved: true,
        comments: [
            { message: '[EXI-EXTRA][major][REF:preqc:0:track_3:ghost] Ghost box', owner: { username: 'admin' } },
            { message: '[PRELABEL-FP] LiDAR raindrop cluster', owner: { username: 'ann_1' } },
        ],
    };
    assert.deepEqual(getPrelabelFpDismissalFromComments(dismissedIssue), {
        isDismissedFp: true,
        reason: 'LiDAR raindrop cluster',
        dismissedBy: 'ann_1',
    });

    const reopenedIssue = {
        resolved: false,
        comments: [
            ...dismissedIssue.comments,
            { message: '[REOPENED]', owner: { username: 'l1_qc' } },
        ],
    };
    assert.deepEqual(getPrelabelFpDismissalFromComments(reopenedIssue), {
        isDismissedFp: false,
        reason: '',
        dismissedBy: null,
    });
});

test('thread comments never render raw lifecycle markers or storage tags', () => {
    assert.equal(formatThreadComment('[ADDRESSED] Checked & fixed full track'), 'Đã sửa: Checked & fixed full track');
    assert.equal(
        formatThreadComment('[REOPENED][RULING:class=Vehicle] Multi-frame roof confirms van'),
        'Mở lại: Multi-frame roof confirms van',
    );
    assert.equal(formatThreadComment('[ADDRESSED][DISPUTE] box is correct'), 'Khiếu nại: box is correct');
    assert.equal(formatThreadComment('[QC-FIXED]'), 'QC tự sửa');
    assert.equal(formatThreadComment('plain reply [PARAMS:sub_code=GEO-GND]'), 'plain reply');
    for (const raw of ['[ADDRESSED] x', '[REOPENED] y', '[NOT-AN-ISSUE] z [BASIS:consensus]']) {
        assert.doesNotMatch(formatThreadComment(raw), /\[[A-Z-]+/);
    }
});
