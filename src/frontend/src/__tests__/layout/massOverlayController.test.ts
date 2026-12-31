// The mass overlay's COG marker (MassOverlayController.initCogMarker) must draw where the viewport
// draws everything else: in SCENE coordinates (model + the scene frame's offset -- see
// state/sceneFrameStore.ts), not in the model's own. A model built far from the origin is recentred
// by that offset; a marker placed at the model-space COG then sits off by the whole offset.

import assert from "node:assert/strict";
import {beforeEach, test} from "node:test";

const memory = new Map<string, string>();
const fakeLocalStorage = {
    getItem: (k: string) => memory.get(k) ?? null,
    setItem: (k: string, v: string) => void memory.set(k, String(v)),
    removeItem: (k: string) => void memory.delete(k),
};
(globalThis as unknown as Record<string, unknown>).localStorage = fakeLocalStorage;
(globalThis as unknown as Record<string, unknown>).window = {localStorage: fakeLocalStorage};

const {initCogMarker} = await import("@/layout/MassOverlayController");
const {useMassOverlayStore} = await import("@/state/massStore");
const {useLineageStore} = await import("@/state/lineageStore");
const {useSceneFrameStore, setSceneOffset} = await import("@/state/sceneFrameStore");
import type {OverlayHandle} from "@/viewport/api/overlayManager";
import type {OverlayLayer, OverlayLines, OverlayPoints} from "@/viewport/api/overlayLayer";
import type {ViewportApi} from "@/viewport/api/viewportApi";

/** A minimal lineage CAD entry -- just enough for massTakeoffNow's object_metadata scan. */
function fakeCadEntry(assemblyGuid: string, metadataByName: Map<string, unknown>) {
    return {
        assemblyGuid,
        cad: {fileName: "model.glb", root: null, nameToGuid: new Map(), guidToName: new Map(), metadataByName},
        fea: [],
    };
}

function fakeViewport(): ViewportApi {
    return {modelBounds: () => null, onSelectionChange: () => () => {}} as unknown as ViewportApi;
}

/** Records what the marker drew, without three.js or a real viewport. */
function fakeLayer(): OverlayLayer & {points: OverlayPoints[]; lines: OverlayLines[]} {
    const layer = {
        points: [] as OverlayPoints[],
        lines: [] as OverlayLines[],
        addPoints(p: OverlayPoints) {
            layer.points.push(p);
            return layer.points.length;
        },
        addLines(l: OverlayLines) {
            layer.lines.push(l);
            return layer.lines.length;
        },
        addMesh: () => 0,
        setPositions: () => {},
        setGeometry: () => {},
        setLook: () => {},
        remove: () => {},
        clear() {
            layer.points.length = 0;
            layer.lines.length = 0;
        },
        dispose: () => {},
    };
    return layer;
}

beforeEach(() => {
    memory.clear();
    useMassOverlayStore.setState({enabled: true, included: {}});
    useLineageStore.setState({entries: new Map()} as never);
    setSceneOffset(null);
});

test("the marker sits at the scene-space COG (model + offset), not the model-space one", () => {
    const meta = {mass: 10, cog: [1, 2, 3], type: "Shape"};
    useLineageStore.setState({entries: new Map([["g1", fakeCadEntry("g1", new Map([["pump1", meta]]))]])} as never);
    setSceneOffset([100, 200, 300]);

    const layer = fakeLayer();
    const handle = {lines: () => layer} as unknown as OverlayHandle;
    initCogMarker(fakeViewport(), handle);

    assert.equal(layer.points.length, 1);
    const [x, y, z] = layer.points[0].positions;
    // Scene-space: model COG (1,2,3) PLUS the offset -- what modelToScene(cog, offset) gives. The
    // bug this guards subtracted the offset instead, which would place it at (-99, -198, -297).
    assert.deepEqual([x, y, z], [101, 202, 303]);
});

test("moving the scene frame redraws the marker at the new scene position", () => {
    const meta = {mass: 10, cog: [0, 0, 0], type: "Shape"};
    useLineageStore.setState({entries: new Map([["g1", fakeCadEntry("g1", new Map([["pump1", meta]]))]])} as never);

    const layer = fakeLayer();
    const handle = {lines: () => layer} as unknown as OverlayHandle;
    initCogMarker(fakeViewport(), handle);
    assert.deepEqual([...layer.points[0].positions], [0, 0, 0]);

    setSceneOffset([5, 0, 0]);
    assert.deepEqual([...layer.points[0].positions], [5, 0, 0], "rebuilt from the sceneFrameStore subscription");
    assert.equal(useSceneFrameStore.getState().offset?.[0], 5);
});

test("the overlay off, or no COG, draws nothing", () => {
    useMassOverlayStore.setState({enabled: false, included: {}});
    const layer = fakeLayer();
    const handle = {lines: () => layer} as unknown as OverlayHandle;
    initCogMarker(fakeViewport(), handle);
    assert.equal(layer.points.length, 0);
});
