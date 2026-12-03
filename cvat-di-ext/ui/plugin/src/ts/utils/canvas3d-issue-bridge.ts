// Copyright (C) CVAT.ai Corporation
//
// SPDX-License-Identifier: MIT

import * as THREE from 'three';

export interface IssueMarker3D {
    id: number;
    position: [number, number, number];
    height: number;
    resolved: boolean;
    addressed?: boolean;
    detached?: boolean;
    selected?: boolean;
    ghostPoints?: number[];
}

export type Canvas3dBridgeMode = 'seam' | 'runtime-di';

export interface Canvas3dContextMenuHandlers {
    onShapeContextMenu?: (detail: { clientID: number; clientX: number; clientY: number }) => void;
    onPointContextMenu?: (detail: { clientX: number; clientY: number; position: number[] }) => void;
    onClearSelection?: () => void;
}

export interface Canvas3dIssueBridge {
    readonly mode: Canvas3dBridgeMode;
    setupIssueMarkers(markers: IssueMarker3D[]): void;
    focusPosition(x: number, y: number, z: number, animate?: boolean): void;
    attachContextMenuListeners(handlers: Canvas3dContextMenuHandlers): () => void;
    clear(): void;
}

const ISSUE_MARKERS_NAME = 'issueMarkers';
const ISSUE_GHOST_NAME = 'issueGhostBoxes';
const ISSUE_MARKER_LENGTH = 1.6;
const ISSUE_MARKER_HEAD_LENGTH = 0.42;
const ISSUE_MARKER_HEAD_WIDTH = 0.26;
const OPEN_ISSUE_MARKER_COLOR = '#ff4136';
const ADDRESSED_ISSUE_MARKER_COLOR = '#ff7300';
const RESOLVED_ISSUE_MARKER_COLOR = '#979797';

type ViewKey = 'perspective' | 'top' | 'side' | 'front';
const ALL_VIEW_KEYS: ViewKey[] = ['perspective', 'top', 'side', 'front'];
const ORTHO_VIEW_KEYS: ViewKey[] = ['top', 'side', 'front'];

function markerColor(marker: IssueMarker3D): string {
    if (marker.resolved) return RESOLVED_ISSUE_MARKER_COLOR;
    if (marker.addressed) return ADDRESSED_ISSUE_MARKER_COLOR;
    return OPEN_ISSUE_MARKER_COLOR;
}

function disposeObjectTree(root: THREE.Object3D): void {
    root.traverse((obj: THREE.Object3D) => {
        const meshLike = obj as unknown as {
            geometry?: THREE.BufferGeometry;
            material?: THREE.Material | THREE.Material[];
        };
        if (meshLike.geometry && !meshLike.geometry.userData?.__sharedGeometry) {
            meshLike.geometry.dispose();
        }
        if (Array.isArray(meshLike.material)) {
            meshLike.material.forEach((m) => m?.dispose?.());
        } else if (meshLike.material && typeof meshLike.material.dispose === 'function') {
            meshLike.material.dispose();
        }
    });
}

function createNoopBridge(): Canvas3dIssueBridge {
    return {
        mode: 'runtime-di',
        setupIssueMarkers: () => {},
        focusPosition: () => {},
        attachContextMenuListeners: () => () => {},
        clear: () => {},
    };
}

function createSeamBridge(canvasInstance: any): Canvas3dIssueBridge {
    return {
        mode: 'seam',
        setupIssueMarkers(markers: IssueMarker3D[]): void {
            canvasInstance.setupIssueMarkers(markers);
        },
        focusPosition(x: number, y: number, z: number): void {
            canvasInstance.focusPosition(x, y, z);
        },
        attachContextMenuListeners(handlers: Canvas3dContextMenuHandlers): () => void {
            const perspectiveEl = canvasInstance.html?.()?.perspective as HTMLElement | undefined;
            if (!perspectiveEl || !handlers.onPointContextMenu) {
                return () => {};
            }
            const onPoint = (event: Event): void => {
                const detail = (event as CustomEvent)?.detail;
                if (!detail) return;
                handlers.onPointContextMenu?.({
                    clientX: detail.clientX,
                    clientY: detail.clientY,
                    position: detail.position,
                });
            };
            perspectiveEl.addEventListener('canvas.pointcontextmenu', onPoint);
            return () => {
                perspectiveEl.removeEventListener('canvas.pointcontextmenu', onPoint);
            };
        },
        clear(): void {
            canvasInstance.setupIssueMarkers([]);
        },
    };
}

function getRuntimeView(canvasInstance: any): any | null {
    return canvasInstance?.view ?? null;
}

function getVisibleCuboidsForView(view: any, viewKey: ViewKey): THREE.Object3D[] {
    if (typeof view?.getAllVisibleCuboids === 'function') {
        try {
            const list = view.getAllVisibleCuboids(viewKey);
            if (Array.isArray(list)) return list;
        } catch {
            // Fall through to drawnObjects scan
        }
    }
    const drawn = view?.drawnObjects;
    if (!drawn || typeof drawn !== 'object') return [];
    const out: THREE.Object3D[] = [];
    for (const entry of Object.values(drawn) as Array<{ cuboid?: Record<string, THREE.Object3D> }>) {
        const mesh = entry?.cuboid?.[viewKey];
        if (mesh && mesh.visible !== false) {
            out.push(mesh);
        }
    }
    return out;
}

function createRuntimeDiBridge(canvasInstance: any): Canvas3dIssueBridge {
    let latestMarkers: IssueMarker3D[] = [];
    let setupListenerAttachedEl: HTMLElement | null = null;

    const pickRaycaster = new THREE.Raycaster();
    const pickNdc = new THREE.Vector2();
    const pickLocalRay = new THREE.Ray();
    const pickInvMatrix = new THREE.Matrix4();
    const pickWorldPt = new THREE.Vector3();
    const pickGroundPlane = new THREE.Plane();

    const removeGroupsFromScenes = (view: any): void => {
        if (!view?.views) return;
        for (const viewKey of ALL_VIEW_KEYS) {
            const scene: THREE.Scene | undefined = view.views?.[viewKey]?.scene;
            if (!scene) continue;
            const prevMarkers = scene.getObjectByName(ISSUE_MARKERS_NAME);
            if (prevMarkers) {
                scene.remove(prevMarkers);
                disposeObjectTree(prevMarkers);
            }
            const prevGhost = scene.getObjectByName(ISSUE_GHOST_NAME);
            if (prevGhost) {
                scene.remove(prevGhost);
                disposeObjectTree(prevGhost);
            }
        }
    };

    const renderRuntimeMarkers = (): void => {
        const view = getRuntimeView(canvasInstance);
        if (!view?.views) return;

        removeGroupsFromScenes(view);

        const perspectiveScene: THREE.Scene | undefined = view.views?.perspective?.scene;
        if (!perspectiveScene || !perspectiveScene.children.length || !latestMarkers.length) {
            return;
        }

        const markersGroup = new THREE.Group();
        markersGroup.name = ISSUE_MARKERS_NAME;
        for (const marker of latestMarkers) {
            const [x, y, z] = marker.position;
            const top = z + marker.height / 2 + (marker.height > 0 ? 0.22 : 0.05);
            const arrow = new THREE.ArrowHelper(
                new THREE.Vector3(0, 0, -1),
                new THREE.Vector3(x, y, top + ISSUE_MARKER_LENGTH),
                ISSUE_MARKER_LENGTH,
                markerColor(marker),
                ISSUE_MARKER_HEAD_LENGTH,
                ISSUE_MARKER_HEAD_WIDTH,
            );
            arrow.name = `${ISSUE_MARKERS_NAME}_${marker.id}`;
            arrow.traverse((part: THREE.Object3D) => {
                const { material } = part as THREE.Mesh;
                if (material) {
                    (material as THREE.Material).depthTest = false;
                }
                part.renderOrder = 1;
            });
            markersGroup.add(arrow);
        }
        perspectiveScene.add(markersGroup);

        for (const orthoKey of ORTHO_VIEW_KEYS) {
            const orthoScene: THREE.Scene | undefined = view.views?.[orthoKey]?.scene;
            if (!orthoScene || !orthoScene.children.length) continue;
            const orthoGroup = new THREE.Group();
            orthoGroup.name = ISSUE_MARKERS_NAME;
            const helperSize = typeof view.computeHelperSphereWorldSize === 'function' ?
                view.computeHelperSphereWorldSize(orthoKey) : 0.25;
            const ringScale = Math.max(0.25, helperSize * 2.2);
            for (const marker of latestMarkers) {
                if (marker.height > 0 && !marker.detached) continue;
                const [x, y, z] = marker.position;
                // Fresh geometry per render: stock disposeScene() ignores __sharedGeometry on frame switch.
                const ringGeom = new THREE.RingGeometry(0.45, 0.58, 32);
                const ring = new THREE.Mesh(
                    ringGeom,
                    new THREE.MeshBasicMaterial({
                        color: markerColor(marker),
                        side: THREE.DoubleSide,
                        depthTest: false,
                        transparent: true,
                        opacity: 0.85,
                    }),
                );
                if (orthoKey === 'side') {
                    ring.rotation.x = Math.PI / 2;
                } else if (orthoKey === 'front') {
                    ring.rotation.y = Math.PI / 2;
                }
                ring.scale.set(ringScale, ringScale, ringScale);
                ring.position.set(x, y, z);
                ring.renderOrder = 2;
                ring.name = `${ISSUE_MARKERS_NAME}_${marker.id}`;
                orthoGroup.add(ring);
            }
            if (orthoGroup.children.length > 0) {
                orthoScene.add(orthoGroup);
            }
        }

        const ghostMarkers = latestMarkers.filter(
            (m) => m.selected && Array.isArray(m.ghostPoints) && m.ghostPoints.length >= 9,
        );
        if (ghostMarkers.length > 0) {
            for (const viewKey of ALL_VIEW_KEYS) {
                const viewScene: THREE.Scene | undefined = view.views?.[viewKey]?.scene;
                if (!viewScene || !viewScene.children.length) continue;
                const ghostGroup = new THREE.Group();
                ghostGroup.name = ISSUE_GHOST_NAME;
                for (const marker of ghostMarkers) {
                    const [gx, gy, gz, grx, gry, grz, gdx, gdy, gdz] = marker.ghostPoints as number[];
                    const unitBox = new THREE.BoxGeometry(1, 1, 1);
                    const edgesGeom = new THREE.EdgesGeometry(unitBox);
                    unitBox.dispose();
                    const mat = new THREE.LineDashedMaterial({
                        color: 0x00e5ff,
                        dashSize: 0.25,
                        gapSize: 0.12,
                        transparent: true,
                        opacity: 0.88,
                        depthTest: false,
                    });
                    const ghostBox = new THREE.LineSegments(edgesGeom, mat);
                    ghostBox.computeLineDistances();
                    ghostBox.rotation.order = 'XYZ';
                    ghostBox.position.set(gx, gy, gz);
                    ghostBox.rotation.set(grx, gry, grz);
                    ghostBox.scale.set(
                        Math.max(0.05, Math.abs(gdx) || 0.05),
                        Math.max(0.05, Math.abs(gdy) || 0.05),
                        Math.max(0.05, Math.abs(gdz) || 0.05),
                    );
                    ghostBox.renderOrder = 3;
                    ghostBox.name = `${ISSUE_GHOST_NAME}_${marker.id}`;
                    ghostGroup.add(ghostBox);
                }
                viewScene.add(ghostGroup);
            }
        }
    };

    const onCanvasSetup = (): void => {
        if (latestMarkers.length > 0) {
            renderRuntimeMarkers();
        }
    };

    const ensureSetupListener = (): void => {
        const perspectiveEl = canvasInstance.html?.()?.perspective as HTMLElement | undefined;
        if (perspectiveEl && setupListenerAttachedEl !== perspectiveEl) {
            if (setupListenerAttachedEl) {
                setupListenerAttachedEl.removeEventListener('canvas.setup', onCanvasSetup);
            }
            perspectiveEl.addEventListener('canvas.setup', onCanvasSetup);
            setupListenerAttachedEl = perspectiveEl;
        }
    };

    const pickPointCloudOrGroundPosition = (
        view: any,
        event: MouseEvent,
        viewKey: ViewKey,
    ): [number, number, number] | null => {
        const viewObj = view?.views?.[viewKey];
        const camera = viewObj?.camera;
        const renderer = viewObj?.renderer;
        const perspectiveScene: THREE.Scene | undefined = view?.views?.perspective?.scene;
        if (!camera || !renderer?.domElement || !perspectiveScene?.children?.length) {
            return null;
        }
        const rect = renderer.domElement.getBoundingClientRect();
        if (!rect.width || !rect.height) {
            return null;
        }
        pickNdc.set(
            ((event.clientX - rect.left) / rect.width) * 2 - 1,
            -((event.clientY - rect.top) / rect.height) * 2 + 1,
        );
        pickRaycaster.setFromCamera(pickNdc, camera);

        let bestT = Infinity;
        let foundHit = false;
        for (const child of perspectiveScene.children) {
            if (!(child instanceof THREE.Points) || !child.visible) continue;
            const posAttr = child.geometry?.getAttribute('position');
            if (!posAttr || posAttr.itemSize < 3) continue;
            const arr = posAttr.array as ArrayLike<number>;
            const step = posAttr.itemSize;
            const total = posAttr.count * step;

            pickInvMatrix.copy(child.matrixWorld).invert();
            pickLocalRay.copy(pickRaycaster.ray).applyMatrix4(pickInvMatrix);
            const maxScale = Math.max(1e-6, child.matrixWorld.getMaxScaleOnAxis());
            const localThresh = 0.25 / maxScale;
            const localThreshSq = localThresh * localThresh;

            const ox = pickLocalRay.origin.x;
            const oy = pickLocalRay.origin.y;
            const oz = pickLocalRay.origin.z;
            const dxr = pickLocalRay.direction.x;
            const dyr = pickLocalRay.direction.y;
            const dzr = pickLocalRay.direction.z;

            for (let i = 0; i < total; i += step) {
                const px = arr[i] - ox;
                const py = arr[i + 1] - oy;
                const pz = arr[i + 2] - oz;
                const t = px * dxr + py * dyr + pz * dzr;
                if (t <= 0 || t >= bestT) continue;
                const perpSq = px * px + py * py + pz * pz - t * t;
                if (perpSq <= localThreshSq) {
                    bestT = t;
                    pickWorldPt.set(arr[i], arr[i + 1], arr[i + 2]).applyMatrix4(child.matrixWorld);
                    foundHit = true;
                }
            }
        }
        if (foundHit) {
            return [pickWorldPt.x, pickWorldPt.y, pickWorldPt.z];
        }

        const drawnValues = view?.drawnObjects ? Object.values(view.drawnObjects) as Array<{ data?: { points?: number[] } }> : [];
        const cuboidBottoms = drawnValues
            .map((entry) => {
                const pts = entry?.data?.points;
                return Array.isArray(pts) && pts.length >= 9 ? pts[2] - pts[8] / 2 : null;
            })
            .filter((v): v is number => v !== null && Number.isFinite(v))
            .sort((a, b) => a - b);

        let groundZ = -1.5;
        const sceneBBox: THREE.Box3 | undefined = view?.sceneBBox;
        if (cuboidBottoms.length > 0) {
            groundZ = cuboidBottoms[Math.floor(cuboidBottoms.length / 2)];
        } else if (sceneBBox && !sceneBBox.isEmpty()) {
            groundZ = Math.max(sceneBBox.min.z, -2.5);
        }

        pickGroundPlane.normal.set(0, 0, 1);
        pickGroundPlane.constant = -groundZ;
        if (pickRaycaster.ray.intersectPlane(pickGroundPlane, pickWorldPt)) {
            if (sceneBBox && !sceneBBox.isEmpty()) {
                const margin = 25;
                pickWorldPt.x = THREE.MathUtils.clamp(
                    pickWorldPt.x,
                    sceneBBox.min.x - margin,
                    sceneBBox.max.x + margin,
                );
                pickWorldPt.y = THREE.MathUtils.clamp(
                    pickWorldPt.y,
                    sceneBBox.min.y - margin,
                    sceneBBox.max.y + margin,
                );
            }
            return [pickWorldPt.x, pickWorldPt.y, groundZ];
        }

        const fallbackCenter = sceneBBox && !sceneBBox.isEmpty() ?
            sceneBBox.getCenter(pickWorldPt) :
            pickWorldPt.set(0, 0, groundZ);
        return [fallbackCenter.x, fallbackCenter.y, groundZ];
    };

    return {
        mode: 'runtime-di',
        setupIssueMarkers(markers: IssueMarker3D[]): void {
            latestMarkers = Array.isArray(markers) ? [...markers] : [];
            ensureSetupListener();
            renderRuntimeMarkers();
        },
        focusPosition(x: number, y: number, z: number, animate = true): void {
            const view = getRuntimeView(canvasInstance);
            if (!view?.views) return;
            const controls = view.views.perspective?.controls;
            if (controls && typeof controls.moveTo === 'function') {
                controls.moveTo(x, y, z, animate);
            }
            for (const orthoKey of ORTHO_VIEW_KEYS) {
                const camera = view.views?.[orthoKey]?.camera;
                const camSettings = view.cameraSettings?.[orthoKey]?.position;
                if (camera && Array.isArray(camSettings) && camSettings.length >= 3) {
                    camera.position.set(
                        x + camSettings[0],
                        y + camSettings[1],
                        z + camSettings[2],
                    );
                    camera.lookAt(x, y, z);
                }
            }
        },
        attachContextMenuListeners(handlers: Canvas3dContextMenuHandlers): () => void {
            const domMap = canvasInstance.html?.() as Record<ViewKey, HTMLElement | undefined> | undefined;
            if (!domMap) return () => {};

            let rightMouseDownPos: { x: number; y: number } | null = null;
            const cleanups: Array<() => void> = [];

            for (const viewKey of ALL_VIEW_KEYS) {
                const el = domMap[viewKey];
                if (!el) continue;

                const onMouseDown = (e: MouseEvent): void => {
                    if (e.button === 2) {
                        rightMouseDownPos = { x: e.clientX, y: e.clientY };
                        return;
                    }
                    if (
                        viewKey !== 'perspective' &&
                        e.button === 0 &&
                        typeof document !== 'undefined' &&
                        document.body?.dataset?.qcReadonlyAnnotations === 'true'
                    ) {
                        e.stopImmediatePropagation();
                    }
                };

                const onContextMenu = (e: MouseEvent): void => {
                    const mode = typeof canvasInstance.mode === 'function' ? String(canvasInstance.mode()) : 'idle';
                    if (mode === 'draw') {
                        return;
                    }
                    e.preventDefault();
                    e.stopPropagation();

                    if (rightMouseDownPos !== null) {
                        const moved = Math.hypot(
                            e.clientX - rightMouseDownPos.x,
                            e.clientY - rightMouseDownPos.y,
                        );
                        rightMouseDownPos = null;
                        if (moved >= 6) {
                            return;
                        }
                    }

                    const view = getRuntimeView(canvasInstance);
                    const viewObj = view?.views?.[viewKey];
                    const camera = viewObj?.camera;
                    const rect = el.getBoundingClientRect();
                    let hitClientID: number | null = null;
                    if (view && camera && rect.width && rect.height) {
                        pickNdc.set(
                            ((e.clientX - rect.left) / rect.width) * 2 - 1,
                            -((e.clientY - rect.top) / rect.height) * 2 + 1,
                        );
                        pickRaycaster.setFromCamera(pickNdc, camera);
                        const intersects = pickRaycaster.intersectObjects(
                            getVisibleCuboidsForView(view, viewKey),
                            false,
                        );
                        if (intersects.length > 0) {
                            const parsed = Number(intersects[0].object.name);
                            if (Number.isInteger(parsed)) {
                                hitClientID = parsed;
                            }
                        }
                    }

                    if (hitClientID !== null) {
                        handlers.onShapeContextMenu?.({
                            clientID: hitClientID,
                            clientX: e.clientX,
                            clientY: e.clientY,
                        });
                        return;
                    }

                    if (mode === 'idle' || mode === 'drag_canvas') {
                        handlers.onClearSelection?.();
                        const picked = view ? pickPointCloudOrGroundPosition(view, e, viewKey) : null;
                        if (picked !== null) {
                            handlers.onPointContextMenu?.({
                                clientX: e.clientX,
                                clientY: e.clientY,
                                position: [
                                    picked[0], picked[1], picked[2],
                                    0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
                                ],
                            });
                        }
                    }
                };

                el.addEventListener('mousedown', onMouseDown, true);
                el.addEventListener('contextmenu', onContextMenu, true);
                cleanups.push(() => {
                    el.removeEventListener('mousedown', onMouseDown, true);
                    el.removeEventListener('contextmenu', onContextMenu, true);
                });
            }

            return () => {
                cleanups.forEach((fn) => fn());
            };
        },
        clear(): void {
            latestMarkers = [];
            if (setupListenerAttachedEl) {
                setupListenerAttachedEl.removeEventListener('canvas.setup', onCanvasSetup);
                setupListenerAttachedEl = null;
            }
            const view = getRuntimeView(canvasInstance);
            if (view) {
                removeGroupsFromScenes(view);
            }
        },
    };
}

/**
 * Dependency-injected Canvas3d adapter factory:
 * - Returns a `seam` bridge when `cvat-canvas3d` includes `01-issues-3d.patch` methods.
 * - Returns a `runtime-di` bridge when running standalone via `CLIENT_PLUGINS` on stock `cvat-base`.
 */
let warnedIncompatibleRuntimeView = false;

export function createCanvas3dIssueBridge(canvasInstance: any): Canvas3dIssueBridge {
    if (!canvasInstance) {
        return createNoopBridge();
    }
    if (
        typeof canvasInstance.setupIssueMarkers === 'function' &&
        typeof canvasInstance.focusPosition === 'function'
    ) {
        return createSeamBridge(canvasInstance);
    }
    const runtimeView = getRuntimeView(canvasInstance);
    if (!runtimeView || typeof runtimeView !== 'object' || !runtimeView.views) {
        if (!warnedIncompatibleRuntimeView && typeof console !== 'undefined') {
            warnedIncompatibleRuntimeView = true;
            console.warn(
                '[cvat-di-ext] Canvas3d runtime view structure changed; falling back to frame-level issue logging.',
            );
        }
        return createNoopBridge();
    }
    return createRuntimeDiBridge(canvasInstance);
}
