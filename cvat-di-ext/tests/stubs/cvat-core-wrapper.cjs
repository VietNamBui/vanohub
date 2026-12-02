// Minimal stand-in for cvat-core-wrapper: the enum values mirror cvat-core/src/enums.ts.
// Issue.hull is replaced by a marker, so tests can see whether it was applied.
const hullCalls = [];

class StubIssue {
    constructor(data) {
        Object.assign(this, data);
    }

    static hull(position) {
        hullCalls.push(position);
        return ['hulled'];
    }
}

const coreSingleton = {
    classes: {
        Issue: StubIssue,
    },
};

module.exports = {
    DimensionType: { DIMENSION_1D: '1d', DIMENSION_2D: '2d', DIMENSION_3D: '3d' },
    ObjectType: { TAG: 'tag', SHAPE: 'shape', TRACK: 'track', INTERVAL: 'interval' },
    ShapeType: { CUBOID: 'cuboid', RECTANGLE: 'rectangle' },
    getCore: () => coreSingleton,
    hullCalls,
};
