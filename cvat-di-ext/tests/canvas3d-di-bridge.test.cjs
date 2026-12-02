const test = require('node:test');
const assert = require('node:assert/strict');
const THREE = require('three');

const {
    hasPluginPath,
    hasNative3dReviewSeams,
    dispatchSelectSidebarTab,
    SIDEBAR_TAB_SELECT_EVENT,
} = require('./.build/utils/plugin-di.cjs');
const {
    createCanvas3dIssueBridge,
} = require('./.build/utils/canvas3d-issue-bridge.cjs');

function createEventTargetMock() {
    const listeners = new Map();
    return {
        listeners,
        addEventListener(type, fn) {
            if (!listeners.has(type)) listeners.set(type, new Set());
            listeners.get(type).add(fn);
        },
        removeEventListener(type, fn) {
            listeners.get(type)?.delete(fn);
        },
        dispatchEvent(evt) {
            for (const fn of Array.from(listeners.get(evt.type) || [])) {
                fn(evt);
            }
            return true;
        },
        getBoundingClientRect() {
            return { left: 0, top: 0, width: 200, height: 200 };
        },
    };
}

test('hasPluginPath and hasNative3dReviewSeams distinguish stock vs patched plugins state', () => {
    const stockPlugins = {
        components: {
            annotationPage: {
                player: { slider: [] },
                menuActions: { items: [] },
            },
            jobActions: { items: [] },
            router: [],
        },
        overridableComponents: {
            annotationPage: {
                conflictRequirement: [],
            },
        },
    };

    assert.equal(hasPluginPath(stockPlugins, 'components', 'annotationPage.player.slider'), true);
    assert.equal(hasPluginPath(stockPlugins, 'components', 'annotationPage.header.rightGroup.items'), false);
    assert.equal(hasPluginPath(stockPlugins, 'components', 'jobItem.items'), false);
    assert.equal(hasPluginPath(stockPlugins, 'overridableComponents', 'annotationPage.reviewWorkspace3D'), false);
    assert.equal(hasNative3dReviewSeams(stockPlugins), false);

    const patchedPlugins = {
        ...stockPlugins,
        overridableComponents: {
            annotationPage: {
                reviewWorkspace3D: [() => null],
                issuesList: [() => null],
            },
        },
    };
    assert.equal(hasPluginPath(patchedPlugins, 'overridableComponents', 'annotationPage.reviewWorkspace3D'), true);
    assert.equal(hasNative3dReviewSeams(patchedPlugins), true);
});

test('dispatchSelectSidebarTab emits cvat-ext:select-sidebar-tab with tab and open payload', () => {
    const dispatched = [];
    const target = {
        dispatchEvent(evt) {
            dispatched.push(evt);
            return true;
        },
    };

    dispatchSelectSidebarTab('issues', true, target);
    assert.equal(dispatched.length, 1);
    assert.equal(dispatched[0].type, SIDEBAR_TAB_SELECT_EVENT);
    assert.deepEqual(dispatched[0].detail, { tab: 'issues', open: true });
});

test('createCanvas3dIssueBridge uses seam mode when native methods exist', () => {
    const perspectiveEl = createEventTargetMock();
    const calls = { markers: [], focus: [], points: [] };
    const patchedCanvas = {
        setupIssueMarkers(markers) {
            calls.markers.push(markers);
        },
        focusPosition(x, y, z) {
            calls.focus.push([x, y, z]);
        },
        html() {
            return { perspective: perspectiveEl };
        },
    };

    const bridge = createCanvas3dIssueBridge(patchedCanvas);
    assert.equal(bridge.mode, 'seam');

    bridge.setupIssueMarkers([{ id: 7, position: [1, 2, 3], height: 1.5, resolved: false }]);
    assert.equal(calls.markers.length, 1);
    assert.equal(calls.markers[0][0].id, 7);

    bridge.focusPosition(4, 5, 6);
    assert.deepEqual(calls.focus, [[4, 5, 6]]);

    const detach = bridge.attachContextMenuListeners({
        onPointContextMenu: (d) => calls.points.push(d),
    });
    perspectiveEl.dispatchEvent({
        type: 'canvas.pointcontextmenu',
        detail: { clientX: 50, clientY: 60, position: [1, 2, 3] },
    });
    assert.equal(calls.points.length, 1);
    assert.deepEqual(calls.points[0], { clientX: 50, clientY: 60, position: [1, 2, 3] });

    detach();
    bridge.clear();
    assert.deepEqual(calls.markers[1], []);
});

test('createCanvas3dIssueBridge runtime-di mode renders markers, survives canvas.setup, focuses, and raycasts cuboids/points', () => {
    const dom = {
        perspective: createEventTargetMock(),
        top: createEventTargetMock(),
        side: createEventTargetMock(),
        front: createEventTargetMock(),
    };

    const makeSceneWithCloud = () => {
        const scene = new THREE.Scene();
        const geom = new THREE.BufferGeometry();
        geom.setAttribute('position', new THREE.Float32BufferAttribute([0, 0, 0, 1, 0, 0], 3));
        const pts = new THREE.Points(geom, new THREE.PointsMaterial());
        scene.add(pts);
        return scene;
    };

    const perspectiveCam = new THREE.PerspectiveCamera(60, 1, 0.1, 100);
    perspectiveCam.position.set(0, 0, 10);
    perspectiveCam.lookAt(0, 0, 0);
    perspectiveCam.updateMatrixWorld(true);

    const orthoCam = () => {
        const c = new THREE.OrthographicCamera(-10, 10, 10, -10, 0.1, 100);
        c.position.set(0, 0, 10);
        c.lookAt(0, 0, 0);
        c.updateMatrixWorld(true);
        return c;
    };

    const movedTo = [];
    const cuboidMesh = new THREE.Mesh(new THREE.BoxGeometry(2, 2, 2), new THREE.MeshBasicMaterial());
    cuboidMesh.name = '42';
    cuboidMesh.position.set(0, 0, 0);
    cuboidMesh.updateMatrixWorld(true);

    const views = {
        perspective: {
            scene: makeSceneWithCloud(),
            camera: perspectiveCam,
            renderer: { domElement: dom.perspective },
            controls: { moveTo: (x, y, z, anim) => movedTo.push([x, y, z, anim]) },
        },
        top: { scene: makeSceneWithCloud(), camera: orthoCam(), renderer: { domElement: dom.top } },
        side: { scene: makeSceneWithCloud(), camera: orthoCam(), renderer: { domElement: dom.side } },
        front: { scene: makeSceneWithCloud(), camera: orthoCam(), renderer: { domElement: dom.front } },
    };

    const stockCanvas = {
        mode: () => 'idle',
        html: () => dom,
        view: {
            views,
            drawnObjects: {
                42: {
                    data: { points: [0, 0, 0, 0, 0, 0, 2, 2, 2] },
                    cuboid: {
                        perspective: cuboidMesh,
                        top: cuboidMesh,
                        side: cuboidMesh,
                        front: cuboidMesh,
                    },
                },
            },
            sceneBBox: new THREE.Box3(new THREE.Vector3(-10, -10, -2), new THREE.Vector3(10, 10, 4)),
            cameraSettings: {
                top: { position: [0, 0, 8] },
                side: { position: [0, 8, 0] },
                front: { position: [8, 0, 0] },
            },
        },
    };

    const bridge = createCanvas3dIssueBridge(stockCanvas);
    assert.equal(bridge.mode, 'runtime-di');

    bridge.setupIssueMarkers([
        {
            id: 11,
            position: [0, 0, 0],
            height: 0,
            resolved: false,
            selected: true,
            ghostPoints: [0, 0, 0, 0, 0, 0, 2, 2, 2],
        },
    ]);
    assert.ok(views.perspective.scene.getObjectByName('issueMarkers'));
    assert.ok(views.perspective.scene.getObjectByName('issueGhostBoxes'));
    assert.ok(views.top.scene.getObjectByName('issueMarkers'));

    // Simulate stock clearScene() wiping scene + reloading point cloud + firing canvas.setup
    views.perspective.scene = makeSceneWithCloud();
    views.top.scene = makeSceneWithCloud();
    dom.perspective.dispatchEvent({ type: 'canvas.setup' });
    assert.ok(views.perspective.scene.getObjectByName('issueMarkers'));
    assert.ok(views.top.scene.getObjectByName('issueMarkers'));

    // focusPosition repositions perspective controls and ortho cameras
    bridge.focusPosition(3, 4, 1, false);
    assert.deepEqual(movedTo, [[3, 4, 1, false]]);
    assert.deepEqual(views.top.camera.position.toArray(), [3, 4, 9]);

    // Context menu raycast: center click hits cuboid #42; corner click misses cuboid -> point menu
    const shapeHits = [];
    const pointHits = [];
    let cleared = 0;
    const detach = bridge.attachContextMenuListeners({
        onShapeContextMenu: (d) => shapeHits.push(d),
        onPointContextMenu: (d) => pointHits.push(d),
        onClearSelection: () => { cleared += 1; },
    });

    const mkMouseEvt = (type, clientX, clientY, button = 2) => ({
        type,
        clientX,
        clientY,
        button,
        preventDefault() {},
        stopPropagation() {},
        stopImmediatePropagation() {},
    });

    // Click center (100, 100) -> hits cuboid #42
    dom.perspective.dispatchEvent(mkMouseEvt('mousedown', 100, 100, 2));
    dom.perspective.dispatchEvent(mkMouseEvt('contextmenu', 100, 100, 2));
    assert.equal(shapeHits.length, 1);
    assert.equal(shapeHits[0].clientID, 42);

    // Right-drag >= 6px is ignored
    dom.perspective.dispatchEvent(mkMouseEvt('mousedown', 100, 100, 2));
    dom.perspective.dispatchEvent(mkMouseEvt('contextmenu', 120, 100, 2));
    assert.equal(shapeHits.length, 1);

    // Click corner (5, 5) -> misses cuboid -> clears selection + emits point menu via ground fallback
    dom.perspective.dispatchEvent(mkMouseEvt('mousedown', 5, 5, 2));
    dom.perspective.dispatchEvent(mkMouseEvt('contextmenu', 5, 5, 2));
    assert.equal(cleared, 1);
    assert.equal(pointHits.length, 1);
    assert.equal(pointHits[0].position.length, 16);

    detach();
    bridge.clear();
    assert.equal(views.perspective.scene.getObjectByName('issueMarkers'), undefined);
});
