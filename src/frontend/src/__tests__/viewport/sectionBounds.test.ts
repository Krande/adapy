// What the section planes can cut is asked of the viewport on screen (viewport/api/sectionBounds): a CAD
// model, a FEA model (a mesh without results) or a FEA result, on the three.js viewport and on the
// three.js-free one, and nothing once they are gone. Told when a model comes, goes or is replaced, and
// when the renderer changes; not when a layer of the same model is made again.
import assert from "node:assert/strict";
import {afterEach, beforeEach, test} from "node:test";
import * as THREE from "three";

await import("../fixtures/panelRealm");
const {nativeSceneStandIn} = await import("../fixtures/nativeSceneStandIn");
const {createNativeViewportApi} = await import("@/viewport/native/nativeViewportApi");
const {createThreeViewport} = await import("@/viewport/api/threeViewport");
const {setActiveViewport} = await import("@/viewport/api/viewportApi");
const S = await import("@/viewport/api/sectionBounds");
const {addThreeModelBox, refreshThreeModelBox} = await import("@/utils/scene/threeModelBox");
const {clearThreeSceneModels} = await import("@/utils/scene/clearThreeSceneModels");
const {getViewerRuntime} = await import("@/state/viewerRuntime");
const {useModelState} = await import("@/state/modelState");
const {useSectionStore} = await import("@/state/sectionStore");
const {resetSceneFrame, useSceneFrameStore} = await import("@/state/sceneFrameStore");
const {sectionAxis} = await import("@/utils/scene/sectionOffset");
import type {ResultMeshData} from "@/viewport/api/resultLayer";

const at = (x: number) => [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, x, 0, 0, 1];
/** A 4 x 2 quad (elements E1, E2) and a beam, E3, from its corner up to z = 6: the nodes of one mesh. */
const NODES = new Float32Array([0, 0, 0, 4, 0, 0, 4, 2, 0, 0, 2, 0, 4, 2, 6]);
const IDS = ["E1", "E2", "E3"];
const faces = (over: Partial<ResultMeshData> = {}): ResultMeshData => ({
    positions: NODES, indices: new Uint32Array([0, 1, 2, 0, 2, 3]), topology: "triangles",
    objects: {model: "fea-result:a", ids: IDS, segments: new Uint32Array([0, 3, 3, 3]), objectOf: new Int32Array([0, 1])},
    ...over,
});
const edges = (over: Partial<ResultMeshData> = {}): ResultMeshData => ({positions: NODES, indices: new Uint32Array([0, 1, 1, 2, 2, 4]), topology: "lines", ...over});

let told = 0;
let off = () => {};
let withdraw = () => {};
beforeEach(() => {
    resetSceneFrame();
    told = 0;
    off = S.subscribeSectionBounds(() => void told++);
});
afterEach(() => {
    off();
    withdraw();
    withdraw = () => {};
    useSectionStore.setState({planes: [], activeId: null});
    useModelState.setState({boundingBox: null});
    refreshThreeModelBox();
});
/** How often a listener was told since the last time this was asked. */
const news = () => {
    const n = told;
    told = 0;
    return n;
};

function native(box = [0, 0, 0, 10, 4, 2]) {
    const s = nativeSceneStandIn(box);
    withdraw = setActiveViewport(createNativeViewportApi(s.scene));
    news();
    return s;
}

function three() {
    const scene = new THREE.Scene();
    getViewerRuntime().scene.current = scene;
    const runtime = getViewerRuntime();
    runtime.modelKeyMap.current = new Map();
    withdraw = setActiveViewport(createThreeViewport({scene, camera: new THREE.PerspectiveCamera(), controls: {} as never}));
    news();
    return {
        scene,
        /** A model as the loader puts one in the scene. */
        add(name: string, box: number[]) {
            const group = new THREE.Group();
            scene.add(group);
            runtime.modelKeyMap.current!.set(name, group);
            addThreeModelBox(group, new THREE.Box3(new THREE.Vector3(...box.slice(0, 3)), new THREE.Vector3(...box.slice(3))));
            return group;
        },
    };
}

test("three.js-free: a CAD model, a FEA model and a FEA result can each be cut, and nothing once cleared", () => {
    const {scene} = native();
    assert.equal(S.sectionBounds(), null, "an empty scene");

    scene.load(new Uint8Array(8), "cad", {sourceName: "a.glb"});
    assert.ok(S.sectionBounds());
    assert.equal(news(), 1, "a CAD model arrived");

    // A FEA model or result takes its place: its faces, and its element edges beside them.
    scene.createResultLayer(faces(), {replaceModel: true});
    scene.createResultLayer(edges());
    assert.deepEqual(S.sectionBounds(), [0, 0, 0, 4, 2, 6]);
    assert.equal(news(), 1, "the model was replaced: told once, not once per layer");

    scene.clearModels();
    assert.equal(S.sectionBounds(), null);
    assert.ok(news() >= 1, "it left");
});

test("three.js-free: a mesh whose elements are not known is a model like any other", () => {
    const {scene} = native();
    // No elements sidecar: the faces draw no objects, and the scene has no model of them.
    const layer = scene.createResultLayer(faces({objects: undefined}), {replaceModel: true});
    const lines = scene.createResultLayer(edges());
    assert.deepEqual(S.sectionBounds(), [0, 0, 0, 4, 2, 6]);
    layer.remove();
    lines.remove();
    assert.equal(S.sectionBounds(), null, "its layers are gone, and the box with them");
});

test("three.js-free: a mesh of line elements only", () => {
    const {scene} = native();
    scene.createResultLayer({positions: NODES, indices: new Uint32Array([2, 4]), topology: "lines"}, {replaceModel: true});
    assert.deepEqual(S.sectionBounds(), [0, 0, 0, 4, 2, 6]);
});

test("three.js-free: the box is that of every layer of the model, and shrinks again with them", () => {
    const {scene} = native();
    scene.createResultLayer(faces({matrix: at(100)}), {replaceModel: true});
    scene.createResultLayer(edges({matrix: at(100)}));
    assert.deepEqual(S.sectionBounds(), [100, 0, 0, 104, 2, 6]);
    // The beam drawn as its section, wider than its axis.
    const section = scene.createResultLayer({
        positions: new Float32Array([4, 1, 0, 5, 3, 0, 5, 3, 6]), indices: null, topology: "triangles", matrix: at(100),
        objects: {model: "fea-result:a", ids: IDS, segments: new Uint32Array([0, 3]), objectOf: new Int32Array([2])},
    });
    assert.deepEqual(S.sectionBounds(), [100, 0, 0, 105, 3, 6]);
    section.remove();
    assert.deepEqual(S.sectionBounds(), [100, 0, 0, 104, 2, 6]);
    // A second result beside it.
    const beside = scene.createResultLayer({positions: NODES, indices: null, topology: "triangles", matrix: at(200)});
    assert.deepEqual(S.sectionBounds(), [100, 0, 0, 204, 2, 6]);
    beside.remove();
    assert.deepEqual(S.sectionBounds(), [100, 0, 0, 104, 2, 6]);
});

test("three.js-free: what is drawn over the model is not the model, and a layer made again is no news", () => {
    const {scene} = native();
    const before = scene.createResultLayer(faces(), {replaceModel: true});
    const lines = scene.createResultLayer(edges());
    news();
    const far = new Float32Array([-50, 0, 0, 50, 0, 0]);
    scene.createResultLayer({positions: far, indices: null, topology: "lines", overlay: {}});
    // Result points: at their own place through the thickness, off the surface.
    scene.createResultLayer({
        positions: new Float32Array([1, 1, -9]), indices: null, topology: "points",
        objects: {model: "fea-result:a", ids: IDS, segments: new Uint32Array([0, 1]), objectOf: new Int32Array([0])},
    });
    // The first element field makes the faces again without the beam's nodes; hiding makes the edges again.
    scene.createResultLayer(faces({positions: NODES.slice(0, 12), extent: NODES}));
    before.remove();
    scene.createResultLayer(edges());
    lines.remove();
    assert.deepEqual(S.sectionBounds(), [0, 0, 0, 4, 2, 6]);
    assert.equal(news(), 0);
});

test("three.js-free: faces made again keep the nodes only beams use, with the element edges switched off", () => {
    const {scene} = native();
    const before = scene.createResultLayer(faces(), {replaceModel: true});
    news();
    scene.createResultLayer(faces({positions: NODES.slice(0, 12), extent: NODES}));
    before.remove();
    assert.deepEqual(S.sectionBounds(), [0, 0, 0, 4, 2, 6]);
    assert.equal(news(), 0);
});

test("three.js: models arrive, leave and are cleared, and an old box does not outlive them", () => {
    const {scene, add} = three();
    assert.equal(S.sectionBounds(), null, "an empty scene");
    const a = add("a", [0, 0, 0, 10, 4, 2]);
    assert.deepEqual(S.sectionBounds(), [0, 0, 0, 10, 4, 2]);
    assert.equal(news(), 1);
    add("b", [20, 0, 0, 30, 4, 2]);
    assert.deepEqual(S.sectionBounds(), [0, 0, 0, 30, 4, 2], "both, not the last one loaded");
    assert.equal(news(), 1);
    scene.remove(a);
    refreshThreeModelBox();
    assert.deepEqual(S.sectionBounds(), [20, 0, 0, 30, 4, 2]);
    news();
    clearThreeSceneModels();
    assert.equal(useModelState.getState().boundingBox, null);
    assert.equal(S.sectionBounds(), null);
    assert.equal(news(), 1);
});

test("three.js: the same box published again is no news", () => {
    const {add} = three();
    add("a", [0, 0, 0, 10, 4, 2]);
    const box = S.sectionBounds();
    news();
    refreshThreeModelBox();
    assert.equal(news(), 0);
    assert.equal(S.sectionBounds(), box);
});

test("three.js: a result mesh beside the model counts, an annotation does not", () => {
    const {add} = three();
    add("a", [0, 0, 0, 1, 1, 1]);
    const {results} = createThreeViewport({scene: getViewerRuntime().scene.current!, camera: new THREE.PerspectiveCamera(), controls: {} as never});
    const mark = results.createResultMesh({...faces({matrix: at(500)}), overlay: {}});
    assert.deepEqual(S.sectionBounds(), [0, 0, 0, 1, 1, 1]);
    const beside = results.createResultMesh(faces({matrix: at(10)}));
    assert.deepEqual(S.sectionBounds(), [0, 0, 0, 14, 2, 6]);
    beside.remove();
    mark.remove();
    assert.deepEqual(S.sectionBounds(), [0, 0, 0, 1, 1, 1]);
});

test("three.js: a model left in another scene is not on screen", () => {
    three().add("old", [0, 0, 0, 10, 4, 2]);
    withdraw();
    const {add} = three();
    refreshThreeModelBox();
    assert.equal(S.sectionBounds(), null);
    add("new", [0, 0, 0, 1, 1, 1]);
    assert.deepEqual(S.sectionBounds(), [0, 0, 0, 1, 1, 1]);
});

test("another renderer answers for itself: the box of the one left is not kept", () => {
    const {add} = three();
    add("a", [0, 0, 0, 10, 4, 2]);
    assert.ok(S.sectionBounds());
    withdraw();
    const {scene} = nativeSceneStandIn([0, 0, 0, 10, 4, 2]);
    news();
    withdraw = setActiveViewport(createNativeViewportApi(scene));
    assert.equal(news(), 1, "the renderer changed");
    assert.equal(S.sectionBounds(), null, "nothing is on this one yet");
    scene.createResultLayer(faces(), {replaceModel: true});
    assert.equal(news(), 1, "and its models are followed");
    assert.deepEqual(S.sectionBounds(), [0, 0, 0, 4, 2, 6]);
});

test("a tool's own content can be cut while no model is loaded; the model's box is used while one is", () => {
    const {scene} = native();
    let cells: [number, number, number, number, number, number] | null = null;
    let changed = () => {};
    const remove = S.registerSectionContent({bounds: () => cells, onChange: (l) => ((changed = l), () => (changed = () => {}))});
    assert.equal(S.sectionBounds(), null, "registered, with nothing drawn yet");
    news();
    cells = [0, 0, 0, 3, 3, 3];
    changed();
    assert.equal(news(), 1);
    assert.deepEqual(S.sectionBounds(), [0, 0, 0, 3, 3, 3]);
    scene.createResultLayer(faces(), {replaceModel: true});
    assert.deepEqual(S.sectionBounds(), [0, 0, 0, 4, 2, 6]);
    scene.clearModels();
    assert.deepEqual(S.sectionBounds(), [0, 0, 0, 3, 3, 3]);
    remove();
    assert.equal(S.sectionBounds(), null);
});

test("the first plane goes through the middle of what is shown, and the slider covers it, placed off its own origin", () => {
    const {scene} = native();
    // The result's own x runs 5000..5004; the scene frame draws it 4000 back.
    useSceneFrameStore.setState({offset: [-4000, 0, 0]});
    scene.createResultLayer(faces({matrix: at(1000)}), {replaceModel: true});
    scene.createResultLayer(edges({matrix: at(1000)}));
    useSectionStore.getState().addPlane("x");
    useSectionStore.getState().addPlane("z");
    const [x, z] = useSectionStore.getState().planes;
    assert.equal(-x.constant, 1002);
    assert.equal(-z.constant, 3, "through the beam's half height too");
    const {position, lo, hi} = sectionAxis(x, S.sectionBounds(), useSceneFrameStore.getState().offset);
    assert.equal(position, 5002);
    assert.ok(lo < 5000 && hi > 5004);
});
