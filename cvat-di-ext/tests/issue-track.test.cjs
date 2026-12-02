// Tests of the track ID stored in slot 10 of a 3D issue position (cvat-ui/src/utils/issue-track.ts).
// Some tests pin down weaknesses of this convention on purpose: they pass while the weakness exists.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');

const {
    bindIssuePositionToTrack,
    bindIssuePositionToShape,
    getIssueTrackServerID,
    getIssueShapeServerID,
    extractIssueFrameSpan,
    filter3DFrameIssues,
} = require(path.join(__dirname, '.build/utils/issue-track.cjs'));

// [x, y, z, rx, ry, rz, sx, sy, sz] followed by 7 zeros, as the 3D canvas creates cuboids
const cuboidPose = (x = 1) => [x, 2, 0.5, 0, 0, 0.3, 4, 2, 1.5, 0, 0, 0, 0, 0, 0, 0];
const track = (serverID, extra = {}) => ({ objectType: 'track', serverID, outside: false, ...extra });
const issue = (id, frame, position) => ({ id, frame, position });

test('binding stores the track ID in slot 10 and reads it back', () => {
    const position = bindIssuePositionToTrack(cuboidPose(), 1042);

    assert.equal(position[10], 1043);
    assert.equal(getIssueTrackServerID(position), 1042);
});

test('binding keeps the cuboid pose and does not change the input', () => {
    const pose = cuboidPose();
    const position = bindIssuePositionToTrack(pose, 7);

    assert.deepEqual(position.slice(0, 10), pose.slice(0, 10));
    assert.deepEqual(pose, cuboidPose());
});

test('the largest database ID survives the round trip', () => {
    const maxID = 2 ** 31 - 1;
    assert.equal(getIssueTrackServerID(bindIssuePositionToTrack(cuboidPose(), maxID)), maxID);
});

test('track ID 0 is distinguishable from "no track"', () => {
    assert.equal(getIssueTrackServerID(bindIssuePositionToTrack(cuboidPose(), 0)), 0);
    assert.equal(getIssueTrackServerID(cuboidPose()), null);
});

test('positions too short to have slot 10 are not bound', () => {
    const short = [1, 2, 3, 4];
    assert.deepEqual(bindIssuePositionToTrack(short, 5), short);
    assert.equal(getIssueTrackServerID(short), null);
    assert.equal(getIssueTrackServerID(undefined), null);
});

test('a fractional value in slot 10 is not read as a track ID', () => {
    const position = cuboidPose();
    position[10] = 12.5;
    assert.equal(getIssueTrackServerID(position), null);
});

test('WEAKNESS: rewriting the position from cuboid points silently unbinds the issue', () => {
    // the 3D canvas writes zeros in the padding, so copying points over a bound position
    // loses the track without any error
    const bound = bindIssuePositionToTrack(cuboidPose(), 1042);
    const rewritten = [...cuboidPose(5).slice(0, 9), ...bound.slice(9).map(() => 0)];

    assert.equal(getIssueTrackServerID(bound), 1042);
    assert.equal(getIssueTrackServerID(rewritten), null);
});

test('a 2D polygon position is not misread as a track ID', () => {
    // an 8-vertex 2D polygon also has 16 numbers; slot 10 is the x coordinate of its 6th vertex.
    // The trailing padding check (slots 12-15 must be 0) distinguishes this from a 3D cuboid.
    const polygon = [10, 10, 50, 10, 90, 20, 95, 60, 80, 90, 41, 95, 15, 80, 5, 40];
    assert.equal(getIssueTrackServerID(polygon), null);
});

test('an issue is listed on the frame where it was opened', () => {
    const opened = issue(1, 5, cuboidPose());
    assert.deepEqual(filter3DFrameIssues([opened], 5, []), [opened]);
    assert.deepEqual(filter3DFrameIssues([opened], 6, []), []);
});

test('a track issue is listed on other frames where the track is visible', () => {
    const bound = issue(1, 5, bindIssuePositionToTrack(cuboidPose(), 1042));

    assert.deepEqual(filter3DFrameIssues([bound], 20, [track(1042)]), [bound]);
    assert.deepEqual(filter3DFrameIssues([bound], 20, [track(999)]), []);
    assert.deepEqual(filter3DFrameIssues([bound], 20, []), []);
});

test('a track issue is hidden where the track is outside', () => {
    const bound = issue(1, 5, bindIssuePositionToTrack(cuboidPose(), 1042));
    assert.deepEqual(filter3DFrameIssues([bound], 20, [track(1042, { outside: true })]), []);
});

test('a track issue stays on its own frame after the track is deleted', () => {
    const bound = issue(1, 5, bindIssuePositionToTrack(cuboidPose(), 1042));
    assert.deepEqual(filter3DFrameIssues([bound], 5, []), [bound]);
});

test('a shape with the same server ID as the track does not show the issue', () => {
    // shapes and tracks are different tables, so their IDs can coincide
    const bound = issue(1, 5, bindIssuePositionToTrack(cuboidPose(), 1042));
    const shape = { objectType: 'shape', serverID: 1042, outside: false };
    assert.deepEqual(filter3DFrameIssues([bound], 20, [shape]), []);
});

test('unbound issues are not shown on other frames', () => {
    const unbound = issue(1, 5, cuboidPose());
    assert.deepEqual(filter3DFrameIssues([unbound], 20, [track(1042)]), []);
});

test('IDs above float32 (2^24) and int32 (2^32) survive float64 encoding intact', () => {
    for (const id of [16_777_219, 5_000_000_001, Number.MAX_SAFE_INTEGER - 1]) {
        const trackBound = bindIssuePositionToTrack(cuboidPose(), id);
        assert.equal(getIssueTrackServerID(trackBound), id);
        assert.equal(getIssueShapeServerID(trackBound), null);

        const shapeBound = bindIssuePositionToShape(cuboidPose(), id);
        assert.equal(getIssueShapeServerID(shapeBound), id);
        assert.equal(getIssueTrackServerID(shapeBound), null);
    }
});

test('Float32Array is strictly rejected to prevent silent >2^24 ID corruption', () => {
    const f32 = new Float32Array(cuboidPose());
    assert.throws(() => bindIssuePositionToTrack(f32, 16_777_219), TypeError);
    assert.throws(() => bindIssuePositionToShape(f32, 16_777_219), TypeError);
    assert.equal(getIssueTrackServerID(f32), null);
    assert.equal(getIssueShapeServerID(f32), null);
});

test('a track issue always renders on every visible frame of the track regardless of [FRAMES:start-end]', () => {
    const spanned = {
        id: 77,
        frame: 12,
        position: bindIssuePositionToTrack(cuboidPose(), 1042),
        resolved: false,
        comments: [{ message: '[E6][major] Tracking drift [FRAMES:12-35]' }],
    };
    assert.deepEqual(extractIssueFrameSpan(spanned), [12, 35]);
    assert.deepEqual(
        extractIssueFrameSpan({ comments: [], frames_span: [40, 15] }),
        [15, 40],
    );
    assert.deepEqual(filter3DFrameIssues([spanned], 11, [track(1042)]), [spanned]);
    assert.deepEqual(filter3DFrameIssues([spanned], 12, [track(1042)]), [spanned]);
    assert.deepEqual(filter3DFrameIssues([spanned], 25, [track(1042)]), [spanned]);
    assert.deepEqual(filter3DFrameIssues([spanned], 25, [track(1042, { outside: true })]), []);
    assert.deepEqual(filter3DFrameIssues([spanned], 35, [track(1042)]), [spanned]);
    assert.deepEqual(filter3DFrameIssues([spanned], 36, [track(1042)]), [spanned]);
});

test('unbound EXI-MISS / Unknown pin with [FRAMES:start-end] renders across every frame in span', () => {
    const missingSpan = {
        id: 88,
        frame: 10,
        position: [15.5, -2.1, 0.3, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0],
        resolved: false,
        comments: [{ message: '[EXI-MISS][major] Missing Unknown at (15.50, -2.10, 0.30) [FRAMES:10-40]' }],
    };
    assert.deepEqual(extractIssueFrameSpan(missingSpan), [10, 40]);
    assert.deepEqual(filter3DFrameIssues([missingSpan], 9, []), []);
    assert.deepEqual(filter3DFrameIssues([missingSpan], 10, []), [missingSpan]);
    assert.deepEqual(filter3DFrameIssues([missingSpan], 25, [track(1042)]), [missingSpan]);
    assert.deepEqual(filter3DFrameIssues([missingSpan], 40, []), [missingSpan]);
    assert.deepEqual(filter3DFrameIssues([missingSpan], 41, []), []);
});

test('track-bound TRK-FRAG / outside issue propagates across all outside frames of the track', () => {
    const gapSpan = {
        id: 89,
        frame: 10,
        position: bindIssuePositionToTrack(cuboidPose(), 1042),
        resolved: false,
        comments: [{ message: '[TRK-FRAG][major] Erroneous outside frames [FRAMES:10-20]' }],
    };
    assert.deepEqual(filter3DFrameIssues([gapSpan], 15, [track(1042, { outside: true })]), [gapSpan]);
    assert.deepEqual(filter3DFrameIssues([gapSpan], 21, [track(1042, { outside: true })]), [gapSpan]);
});
