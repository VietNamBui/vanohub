const { describe, it } = require('node:test');
const assert = require('node:assert/strict');

const {
    formatTier1ActionLabel,
    prepareTier1PatchStates,
    verifyBeforeGuard,
} = require('./.build/utils/tier1-patch-client.cjs');

describe('tier1-patch-client', () => {
    it('formats Tier-1 action codes into plain labels', () => {
        assert.equal(formatTier1ActionLabel('SNAP_TO_GROUND'), 'Hạ chạm mặt đất');
        assert.equal(formatTier1ActionLabel('LEVEL_PITCH_ROLL'), 'Cân bằng Pitch/Roll');
        assert.equal(formatTier1ActionLabel('ZERO_ROLL_PITCH'), 'Cân bằng Pitch/Roll');
        assert.equal(formatTier1ActionLabel('INVERT_HEADING_180'), 'Đảo hướng 180°');
    });

    it('verifies 9-DoF before guards including +/-pi wraparound on yaw', () => {
        const base = [10.0, 2.0, 0.8, 0.0, 0.0, Math.PI - 0.005, 4.5, 1.9, 1.5];
        const wrapped = [10.0, 2.0, 0.8, 0.0, 0.0, -Math.PI + 0.005, 4.5, 1.9, 1.5];
        assert.equal(verifyBeforeGuard(wrapped, base, 0.02), true);

        const shifted = [10.25, 2.0, 0.8, 0.0, 0.0, Math.PI, 4.5, 1.9, 1.5];
        assert.equal(verifyBeforeGuard(shifted, base, 0.02), false);
    });

    it('applies set_points and add_outside ops onto client ObjectStates and rejects stale geometry', async () => {
        const trackKf0 = {
            objectType: 'track',
            serverID: 42,
            clientID: 7,
            frame: 0,
            lock: false,
            outside: false,
            keyframe: false,
            points: [10.0, 2.0, 1.1, 0.25, -0.1, 0.0, 4.5, 1.9, 1.5, 0, 0, 0, 0, 0, 0, 0],
        };
        const trackKf4 = {
            objectType: 'track',
            serverID: 42,
            clientID: 7,
            frame: 4,
            lock: false,
            outside: false,
            keyframe: false,
            points: [14.0, 2.0, 0.8, 0.0, 0.0, 0.0, 4.5, 1.9, 1.5],
        };
        const fakeJob = {
            annotations: {
                get: async (f) => (f === 0 ? [trackKf0] : f === 4 ? [trackKf4] : []),
            },
        };

        const entry = {
            issue_id: 99,
            track_id: 42,
            shape_id: null,
            code: 'GEO-TILT',
            patch: {
                action: 'LEVEL_PITCH_ROLL',
                applicable: true,
                ops: [
                    {
                        op: 'set_points',
                        frame: 0,
                        before: [10.0, 2.0, 1.1, 0.25, -0.1, 0.0, 4.5, 1.9, 1.5],
                        after: [10.0, 2.0, 1.1, 0.0, 0.0, 0.0, 4.5, 1.9, 1.5],
                    },
                    {
                        op: 'add_outside',
                        frame: 4,
                        points: [14.0, 2.0, 0.8, 0.0, 0.0, 0.0, 4.5, 1.9, 1.5],
                    },
                ],
                notes: [],
            },
        };

        const res = await prepareTier1PatchStates(fakeJob, entry);
        assert.equal(res.statesToSave.length, 2);
        assert.equal(res.firstFrame, 0);
        assert.deepEqual(trackKf0.points.slice(0, 9), [10.0, 2.0, 1.1, 0.0, 0.0, 0.0, 4.5, 1.9, 1.5]);
        assert.equal(trackKf0.points.length, 16); // preserves 16-float cuboid tail
        assert.equal(trackKf0.keyframe, true);
        assert.equal(trackKf4.outside, true);
        assert.equal(trackKf4.keyframe, true);

        // Re-applying the same patch now fails the before guard because roll=0.0 != 0.25!
        await assert.rejects(
            () => prepareTier1PatchStates(fakeJob, entry),
            /đã bị chỉnh sửa/,
        );
    });
});
