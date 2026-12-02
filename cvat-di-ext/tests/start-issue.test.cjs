// Tests of startIssueAsync (cvat-ui/src/actions/review-actions.ts): which position a new issue gets.
// This is also the guard against the removed hack that guessed "3D" from a 16-number position.
const { test, beforeEach } = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');

const { hullCalls } = require(path.join(__dirname, 'stubs/cvat-core-wrapper.cjs'));
const {
    startIssueAsync,
    create3DIssueAsync,
    ADD_OPTIMISTIC_3D_ISSUE,
    REMOVE_OPTIMISTIC_3D_ISSUE,
} = require(path.join(__dirname, '.build/actions/review-qc-actions.cjs'));
const { getIssueTrackServerID, getIssueShapeServerID } = require(
    path.join(__dirname, '.build/utils/issue-track.cjs'),
);

const cuboidPose = [1, 2, 0.5, 0, 0, 0.3, 4, 2, 1.5, 0, 0, 0, 0, 0, 0, 0];
const polygon8 = [10, 10, 50, 10, 90, 20, 95, 60, 80, 90, 41, 95, 15, 80, 5, 40];

async function start(dimension, position, source, trackServerID, shapeServerID = null) {
    const actions = [];
    const getState = () => ({ annotation: { job: { instance: { dimension } } } });
    await startIssueAsync(position, source, trackServerID, shapeServerID)(
        (action) => actions.push(action),
        getState,
    );
    assert.equal(actions.length, 1);
    assert.equal(actions[0].type, 'START_ISSUE');
    return actions[0].payload;
}

beforeEach(() => {
    hullCalls.length = 0;
});

test('3D: the cuboid pose is kept, not reduced to a 2D hull', async () => {
    const { position } = await start('3d', cuboidPose);

    assert.deepEqual(position, cuboidPose);
    assert.equal(hullCalls.length, 0);
});

test('3D: an issue for a saved track is bound to it', async () => {
    const { position } = await start('3d', cuboidPose, 'tool', 1042);

    assert.equal(getIssueTrackServerID(position), 1042);
    assert.deepEqual(position.slice(0, 9), cuboidPose.slice(0, 9));
});

test('3D: an issue for a shape or an unsaved track is not bound', async () => {
    const { position } = await start('3d', cuboidPose, 'tool', null);
    assert.equal(getIssueTrackServerID(position), null);
});

test('2D: an 8-vertex polygon (16 numbers) is still reduced to its hull', async () => {
    const { position } = await start('2d', polygon8);

    assert.deepEqual(hullCalls, [polygon8]);
    assert.deepEqual(position, ['hulled']);
});

test('2D: a track ID is ignored', async () => {
    const { position } = await start('2d', polygon8, 'tool', 1042);

    assert.deepEqual(position, ['hulled']);
});

test('3D: an issue for a saved single-frame shape is bound to slot 11', async () => {
    const { position } = await start('3d', cuboidPose, 'quick_issue', null, 508);
    assert.equal(getIssueShapeServerID(position), 508);
    assert.equal(getIssueTrackServerID(position), null);
});

test('the issue source is passed through, with the issue tool as default', async () => {
    assert.equal((await start('3d', cuboidPose)).source, 'tool');
    assert.equal((await start('3d', cuboidPose, 'quick_issue')).source, 'quick_issue');
});

test('create3DIssueAsync dispatches optimistic 3D marker synchronously before network resolves and cleans up', async () => {
    const actions = [];
    let resolveServer;
    const openIssuePromise = new Promise((res) => { resolveServer = res; });
    const getState = () => ({
        auth: { user: { username: 'qc1' } },
        annotation: {
            player: { frame: { number: 3 } },
            job: {
                instance: {
                    id: 77,
                    dimension: '3d',
                    openIssue: (_issue, msg) => openIssuePromise.then((id) => ({ id, comments: [{ message: msg }] })),
                },
            },
        },
    });

    const pending = create3DIssueAsync(cuboidPose, 'GEO-HDG', 'Wrong heading', 238, null, 'major')(
        (action) => actions.push(action),
        getState,
    );

    // Optimistic marker is dispatched synchronously (0ms) before network finishes
    assert.equal(actions.length, 1);
    assert.equal(actions[0].type, ADD_OPTIMISTIC_3D_ISSUE);
    assert.ok(actions[0].payload.issue.id < 0);
    assert.equal(getIssueTrackServerID(actions[0].payload.issue.position), 238);

    resolveServer(999);
    const saved = await pending;
    assert.equal(saved.id, 999);
    assert.equal(actions[1].type, REMOVE_OPTIMISTIC_3D_ISSUE);
    assert.equal(actions[1].payload.tempId, actions[0].payload.issue.id);
    assert.equal(actions[2].type, 'FINISH_ISSUE_SUCCESS');
});

test('create3DIssueAsync rolls back optimistic 3D marker if server rejects', async () => {
    const actions = [];
    const getState = () => ({
        auth: { user: { username: 'qc1' } },
        annotation: {
            player: { frame: { number: 1 } },
            job: {
                instance: {
                    id: 77,
                    dimension: '3d',
                    openIssue: async () => { throw new Error('network down'); },
                },
            },
        },
    });

    await assert.rejects(() => create3DIssueAsync(cuboidPose, 'CLS-UNK', 'Unknown model')(
        (action) => actions.push(action),
        getState,
    ));
    assert.equal(actions[0].type, ADD_OPTIMISTIC_3D_ISSUE);
    assert.equal(actions[1].type, REMOVE_OPTIMISTIC_3D_ISSUE);
    assert.equal(actions[1].payload.tempId, actions[0].payload.issue.id);
});
