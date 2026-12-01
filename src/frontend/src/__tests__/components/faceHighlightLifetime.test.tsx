// The cell builder's selected-face highlight (the red always-on-top quad and the face tint) lives as
// long as face selection in the TOPOLOGY view, not as long as the pick: Tab to edges, Escape, a
// result representation (Simulation / Detail, superimposed or not), closing the builder -- each
// takes it away, and Topology with a face picked brings it back. Checked on the three.js scene and
// on the three.js-free (native WebGPU) viewport, which draws that scene through its overlays.

import assert from "node:assert/strict";
import {test} from "node:test";
import * as THREE from "three";
import {LineMaterial} from "three/examples/jsm/lines/LineMaterial";
import {LineSegments2} from "three/examples/jsm/lines/LineSegments2";
import {LineSegmentsGeometry} from "three/examples/jsm/lines/LineSegmentsGeometry";

import type {ProceduralDoc} from "@/services/viewerApi";
import type {OverlayLayer, OverlayLookChange} from "@/viewport/api/overlayLayer";
import type {BillboardLayer} from "@/viewport/api/billboards";

await import("../fixtures/panelRealm");

const {useCellBuilderStore} = await import("@/state/cellBuilderStore");
const {rebuild} = await import("@/components/viewer/cellbuilder/meshRebuild");
const {faceHighlightOn, faceHighlightToggled, refreshFaceStyles} = await import("@/components/viewer/cellbuilder/overlays");
const {SELECTED_FACE_COLOR} = await import("@/components/viewer/cellbuilder/sceneConstants");
const {createSceneMirror} = await import("@/viewport/sceneMirror");

const st = () => useCellBuilderStore.getState();

const doc = {
    schema_version: "1.1",
    grid: {},
    blueprint: {},
    spaces: [{NAME: "A1", X: 0, Y: 0, Z: 0, DX: 2, DY: 2, DZ: 2}],
    equipments: [],
} as unknown as ProceduralDoc;

const line = () => new LineSegments2(new LineSegmentsGeometry(), new LineMaterial());
const OVERLAY_TEST_COLOR = 0x12ab34;

/** The parts of the builder's scene the highlight touches, in a real three.js scene. */
function makeCtx() {
    const scene = new THREE.Scene();
    const cellsGroup = new THREE.Group();
    // Its own colour here, so the native test can tell the quad from the cell's tinted face.
    const faceOverlay = new THREE.Mesh(new THREE.BufferGeometry(), new THREE.MeshBasicMaterial({color: OVERLAY_TEST_COLOR, transparent: true, opacity: 0.5, depthTest: false}));
    faceOverlay.visible = false;
    scene.add(cellsGroup, faceOverlay);
    const el = {getBoundingClientRect: () => ({left: 0, top: 0, width: 100, height: 100})};
    const ctx = {
        host: {camera: () => new THREE.PerspectiveCamera(), input: () => el, rect: () => el.getBoundingClientRect()},
        raycaster: new THREE.Raycaster(),
        pointer: new THREE.Vector2(),
        cellsGroup,
        refsGroup: new THREE.Group(),
        refMeshById: new Map(),
        meshById: new Map(),
        cadPreviewShown: new Set<string>(),
        cadPreviewCache: new Map(),
        hovered: null,
        hoveredEdge: null,
        ghost: {visible: false},
        ghostBox: null,
        selectedEdgeLine: line(),
        hoverEdgeLine: line(),
        faceOverlay,
    } as unknown as Parameters<typeof rebuild>[0];
    return {ctx, scene, faceOverlay};
}

/** What the scene subscription does on a store change (initScene.ts): restyle on a new pick, or
 *  when the highlight turns on or off without one. */
function track(ctx: Parameters<typeof rebuild>[0]) {
    return useCellBuilderStore.subscribe((s, prev) => {
        if (s.selection !== prev.selection || s.selectedCellIds !== prev.selectedCellIds || faceHighlightToggled(s, prev)) {
            refreshFaceStyles(ctx);
        }
    });
}

function withFacePicked(run: (h: ReturnType<typeof makeCtx>, cellId: string) => void) {
    st().open("m", "Model", 1, doc);
    const h = makeCtx();
    rebuild(h.ctx);
    const unsub = track(h.ctx);
    const cellId = Object.values(st().cells).find((c) => c.name === "A1")!.id;
    try {
        // Face selection mode (Tab from a cell pick), a face picked.
        st().setSelection({kind: "cell", cellId});
        st().cycleSelectMode(1);
        assert.equal(st().selectMode, "face");
        assert.equal(h.faceOverlay.visible, true, "the picked face is highlighted");
        run(h, cellId);
    } finally {
        unsub();
        if (st().active) st().close();
        useCellBuilderStore.setState({repMode: "topology", cellsVisible: true, superimpose: false, sideBySide: false});
    }
}

const faceTinted = (ctx: Parameters<typeof rebuild>[0], cellId: string) =>
    ((ctx.meshById.get(cellId)!.material as THREE.MeshBasicMaterial[]).some((m) => m.color.getHex() === SELECTED_FACE_COLOR));

test("the highlight is on only for a face pick in the Topology view with its cells shown", () => {
    const face = {kind: "face"};
    assert.equal(faceHighlightOn({selection: face, repMode: "topology", cellsVisible: true}), true);
    assert.equal(faceHighlightOn({selection: face, repMode: "simulation", cellsVisible: true}), false, "superimposed result");
    assert.equal(faceHighlightOn({selection: face, repMode: "detail", cellsVisible: false}), false);
    assert.equal(faceHighlightOn({selection: face, repMode: "topology", cellsVisible: false}), false);
    assert.equal(faceHighlightOn({selection: {kind: "edge"}, repMode: "topology", cellsVisible: true}), false);
    assert.equal(faceHighlightOn({selection: null, repMode: "topology", cellsVisible: true}), false);
});

test("Tab again (to edge selection) takes the highlight away", () => {
    withFacePicked(({ctx, faceOverlay}, cellId) => {
        st().cycleSelectMode(1);
        assert.equal(st().selectMode, "edge");
        assert.equal(faceOverlay.visible, false);
        assert.equal(faceTinted(ctx, cellId), false);
    });
});

test("Escape (the pick cleared) takes the highlight away", () => {
    withFacePicked(({ctx, faceOverlay}, cellId) => {
        st().setSelection(null);
        assert.equal(faceOverlay.visible, false);
        assert.equal(faceTinted(ctx, cellId), false);
    });
});

for (const [label, state] of [
    ["Simulation (the cells hidden)", {repMode: "simulation", cellsVisible: false}],
    ["Detail (the cells hidden)", {repMode: "detail", cellsVisible: false}],
    ["Simulation, superimposed on the cells", {repMode: "simulation", cellsVisible: true, superimpose: true}],
    ["Simulation, side by side", {repMode: "simulation", cellsVisible: true, sideBySide: true}],
] as const) {
    test(`switching the representation to ${label} takes the highlight away, Topology brings it back`, () => {
        withFacePicked(({ctx, faceOverlay}, cellId) => {
            // What setRepMode / setSuperimpose / setSideBySide leave in the store.
            useCellBuilderStore.setState(state);
            assert.equal(faceOverlay.visible, false, "no red face over the result");
            assert.equal(faceTinted(ctx, cellId), false);
            assert.equal(st().selection?.kind, "face", "the pick itself is kept");
            useCellBuilderStore.setState({repMode: "topology", cellsVisible: true, superimpose: false, sideBySide: false});
            assert.equal(faceOverlay.visible, true, "back in Topology, still in face mode: shown again");
            assert.equal(faceTinted(ctx, cellId), true);
        });
    });
}

test("side by side in the Topology view keeps the highlight (the topology is still what is edited)", () => {
    withFacePicked(({faceOverlay}) => {
        useCellBuilderStore.setState({sideBySide: true, cellsVisible: true});
        assert.equal(faceOverlay.visible, true);
    });
});

test("closing the cell builder takes the highlight away", () => {
    withFacePicked(({faceOverlay}) => {
        st().close();
        assert.equal(faceOverlay.visible, false);
    });
});

// --- the three.js-free (native WebGPU) viewport: the same scene, drawn through its overlays ---------

function recordingOverlays() {
    let next = 1;
    const looks = new Map<number, OverlayLookChange[]>();
    const meshes = new Map<number, {color?: number[]}>();
    const overlays: OverlayLayer = {
        addLines: () => next++,
        addPoints: () => next++,
        addMesh: (m) => (meshes.set(next, m as {color?: number[]}), next++),
        setPositions: () => {},
        setGeometry: () => {},
        setLook: (h, look) => void looks.set(h, [...(looks.get(h) ?? []), look]),
        remove: (h) => void meshes.delete(h),
        clear: () => meshes.clear(),
        dispose: () => {},
    };
    const billboards: BillboardLayer = {
        add: () => next++,
        update: () => {},
        remove: () => {},
        clear: () => {},
        onClick: () => () => {},
        dispose: () => {},
    };
    /** Is the overlay drawn for `mesh` shown now (its last visibility look, else shown at add)? */
    const shown = (handles: number[]) =>
        handles.some((h) => {
            const v = (looks.get(h) ?? []).filter((l) => l.visible !== undefined).pop();
            return v ? v.visible !== false : true;
        });
    return {target: {overlays, billboards, screen: () => ({height: 600, fovDeg: 50})}, meshes, shown};
}

test("on the native viewport every exit hides the highlight it draws, and Topology shows it again", () => {
    withFacePicked(({scene, faceOverlay}) => {
        const rec = recordingOverlays();
        const mirror = createSceneMirror(scene, new THREE.PerspectiveCamera(), rec.target);
        const overlayHandles = () => {
            // The face quad: the one mesh drawn in its colour.
            const c = new THREE.Color(OVERLAY_TEST_COLOR);
            return [...rec.meshes.entries()].filter(([, m]) => m.color && Math.abs(m.color[0] - c.r) < 1e-6).map(([h]) => h);
        };
        mirror.sync();
        assert.ok(faceOverlay.visible && overlayHandles().length > 0 && rec.shown(overlayHandles()), "drawn while picked");

        for (const exit of [
            () => useCellBuilderStore.setState({repMode: "simulation", cellsVisible: false}),
            () => useCellBuilderStore.setState({repMode: "detail", cellsVisible: true, superimpose: true}),
            () => st().cycleSelectMode(1),
            () => st().setSelection(null),
        ]) {
            // Back to a face pick in Topology first.
            useCellBuilderStore.setState({repMode: "topology", cellsVisible: true, superimpose: false});
            const cellId = Object.values(st().cells)[0].id;
            st().setSelection({kind: "face", cellId, faceIndex: 0});
            useCellBuilderStore.setState({selectMode: "face"});
            mirror.sync();
            assert.ok(rec.shown(overlayHandles()), "shown again in Topology");
            exit();
            mirror.sync();
            assert.equal(rec.shown(overlayHandles()), false, "hidden on the native viewport too");
        }
        mirror.dispose();
    });
});
