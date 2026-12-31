// What a measurement does to a viewport is undone to the last value: the parts left out, the size and samples of
// the picture, the camera, and who draws the frames.
import assert from "node:assert/strict";
import {test} from "node:test";

await import("../fixtures/panelRealm");
const THREE = await import("three");
const {isRenderSuspended} = await import("@/state/perfStore");
const {getViewerRuntime} = await import("@/state/viewerRuntime");
const {createThreeMeasurer} = await import("@/viewport/api/threeMeasurer");
const {createNativeMeasurer} = await import("@/viewport/native/nativeMeasurer");
const {nativeSceneStandIn} = await import("../fixtures/nativeSceneStandIn");
const {usePerfStore} = await import("@/state/perfStore");
const {CustomBatchedMesh} = await import("@/utils/mesh_select/CustomBatchedMesh");
const {setModelVisible} = await import("@/layout/sceneInfoActions");
const {setSourceOffset} = await import("@/utils/scene/handlers/model_translate");
const {setThreeObjectFade} = await import("@/utils/scene/threeObjectFade");
const {loadedSourceGroups, useModelState} = await import("@/state/modelState");
const {useSelectedObjectStore} = await import("@/state/useSelectedObjectStore");
const {selectionOutlineOf} = await import("@/utils/scene/selectionOutline");
type Handles = Parameters<typeof createThreeMeasurer>[0];
type NativeScene = Parameters<typeof createNativeMeasurer>[0];

test("three.js: parts, pixel ratio, camera and the renderer's own drawing are as before", () => {
    const scene = new THREE.Scene();
    const grid = new THREE.GridHelper(10, 10);
    grid.layers.set(1);
    const mesh = new THREE.Mesh(new THREE.BoxGeometry(1, 1, 1));
    const edges = new THREE.LineSegments(new THREE.EdgesGeometry(mesh.geometry));
    edges.layers.set(1);
    mesh.add(edges);
    scene.add(grid, mesh);
    const camera = new THREE.PerspectiveCamera();
    camera.up.set(0, 0, 1);
    camera.position.set(3, 4, 5);
    camera.lookAt(0, 0, 0);
    const target = new THREE.Vector3();
    let ratio = 1.25;
    let seen: string[] = [];
    const layers = new THREE.Layers();
    layers.enable(1);
    const render = () => {
        seen = [];
        scene.traverse((o) => void (o.layers.test(layers) && o.type !== "Scene" && seen.push(o.type)));
    };
    const canvas = {parentElement: null, addEventListener() {}, removeEventListener() {}};
    const renderer = {
        domElement: canvas, render, info: {render: {calls: 3, triangles: 12}}, getRenderTarget: () => null,
        getContext: () => ({drawingBufferWidth: 100, drawingBufferHeight: 50, SAMPLES: 1, getParameter: () => 4, readPixels() {}}),
        getPixelRatio: () => ratio, setPixelRatio: (r: number) => void (ratio = r),
    };
    const runtime = getViewerRuntime();
    runtime.renderer.current = renderer as never;
    runtime.modelKeyMap.current = new Map([["m", mesh]]) as never;
    const state = () => ({
        layers: [grid, mesh, edges].map((o) => o.layers.mask), visible: [grid, mesh, edges].map((o) => o.visible),
        eye: camera.position.toArray(), facing: camera.quaternion.toArray(), target: target.toArray(), ratio,
        suspended: isRenderSuspended(), own: renderer.render === render,
    });
    const before = state();
    const m = createThreeMeasurer({scene, camera, controls: {target} as never} as Handles);
    assert.equal(m.modelTriangles(), 12);
    m.hold();
    assert.equal(isRenderSuspended(), true);
    for (const [variant, drawn] of [
        ["no-edges", ["GridHelper", "Mesh"]], ["no-faces", ["GridHelper", "LineSegments"]], ["no-grid", ["Mesh", "LineSegments"]], ["background", []],
    ] as const) {
        const undo = m.apply(variant);
        m.frame();
        assert.deepEqual(seen, drawn, variant);
        undo();
    }
    assert.notDeepEqual(camera.position.toArray(), before.eye);
    m.apply("half-size");
    assert.equal(ratio, 0.625);
    m.apply("no-faces");
    m.dispose(); // in the middle of a part
    assert.deepEqual(state(), before);
    runtime.renderer.current = null;
    runtime.modelKeyMap.current = null as never;
});

test("three.js: a frame has the selection's outline in it, drawn anew for each step, and counted", () => {
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute("position", new THREE.BufferAttribute(new Float32Array(18), 3));
    geometry.setIndex([0, 1, 2, 3, 4, 5]);
    const mesh = new CustomBatchedMesh(geometry, new THREE.MeshBasicMaterial(), new Map([["1", [0, 3]], ["2", [3, 3]]]), "m", true, null);
    const scene = new THREE.Scene();
    scene.add(mesh);
    const camera = new THREE.PerspectiveCamera();
    camera.position.set(3, 4, 5);
    let target: unknown = null, ratio = 2;
    // Counts as three.js does: each render starts over unless told not to; a draw for each object the camera sees.
    const info = {autoReset: true, render: {calls: 0, triangles: 0}};
    const renderer = {
        domElement: {parentElement: null, addEventListener() {}, removeEventListener() {}}, info, autoClear: true,
        render: (what: InstanceType<typeof THREE.Object3D>, from: InstanceType<typeof THREE.Camera>) => {
            if (info.autoReset) Object.assign(info.render, {calls: 0, triangles: 0});
            what.traverseVisible((o) => {
                const drawn = o as InstanceType<typeof THREE.Mesh>;
                if (!drawn.isMesh || !o.layers.test(from.layers)) return;
                const {groups, index, attributes} = drawn.geometry;
                info.render.calls++;
                info.render.triangles += (o !== mesh && groups.length ? groups[0].count : (index ?? attributes.position).count) / 3;
            });
        },
        getRenderTarget: () => target, setRenderTarget: (t: unknown) => void (target = t), getContext: () => ({}),
        getPixelRatio: () => ratio, setPixelRatio: (r: number) => void (ratio = r),
        getDrawingBufferSize: (v: InstanceType<typeof THREE.Vector2>) => v.set(100 * ratio, 50 * ratio),
        getClearColor: (c: InstanceType<typeof THREE.Color>) => c, getClearAlpha: () => 1, setClearColor() {},
    };
    const runtime = getViewerRuntime();
    runtime.renderer.current = renderer as never;
    const m = createThreeMeasurer({scene, camera, controls: {target: new THREE.Vector3()} as never} as Handles);
    const outline = selectionOutlineOf(renderer as never);
    const frame = () => {
        const before = outline.maskDraws;
        m.frame();
        return {draws: m.counts().draws, triangles: m.counts().triangles, masks: outline.maskDraws - before};
    };
    assert.deepEqual(frame(), {draws: 1, triangles: 2, masks: 0}, "nothing selected");

    useSelectedObjectStore.getState().addSelectedObject(mesh, "2");
    // The scene, then the mask (one triangle selected), the row distances and the ring (one triangle each).
    const withOutline = {draws: 4, triangles: 5, masks: 1};
    assert.deepEqual([frame(), frame()], [withOutline, withOutline]);
    for (const [variant, expected] of [
        ["no-edges", withOutline], ["no-grid", withOutline], ["half-size", withOutline],
        ["no-faces", {draws: 0, triangles: 0, masks: 0}], ["background", {draws: 0, triangles: 0, masks: 0}],
    ] as const) {
        const undo = m.apply(variant);
        assert.deepEqual(frame(), expected, variant);
        undo();
    }
    assert.deepEqual(frame(), withOutline, "and back");
    assert.deepEqual([info.autoReset, renderer.autoClear, target], [true, true, null], "the renderer's settings");
    assert.equal(m.drawn(), 0, "none of them is the loop's");
    m.dispose();
    useSelectedObjectStore.getState().clearSelectedObjects();
    runtime.renderer.current = null;
});

test("WebGPU: parts, picture size, samples, camera and the pause are as before", () => {
    const heap = new Float32Array(64);
    const matrices = new Map([1, 2, 3].map((id) => [id, Float32Array.from({length: 16}, (_, i) => id + i / 8)]));
    const canvas = {width: 101, height: 51};
    let samples = 4, eye = "home", size = [101, 51];
    const renderer = {
        instanceMatrix: (id: number) => matrices.get(id)!, setInstanceMatrix: (id: number, p: number) => void matrices.set(id, heap.slice(p >>> 2, (p >>> 2) + 16)),
        setSampleCount: (n: number) => void (samples = n), resize: (...to: number[]) => void (size = to),
        cameraOrbit: () => void (eye = "turned"), cameraUpdate() {}, render() {}, stats: () => ({drawCalls: 1, gpuCulled: false, trianglesDrawn: 5, trianglesTotal: 9}),
    };
    const scene = {
        paused: false, invalidate() {}, elements: {view: {}}, cameraSample: () => eye, applyCameraSample: (e: string) => void (eye = e),
        drawingParts: () => ({renderer, module: {_malloc: () => 16, _free() {}, HEAPF32: heap}, canvas, edges: [1], faces: [2], grid: [3], samples: 4}),
        frameCounters: {drawn: 0}, modelTriangles: 9, drawMeasuredOutline: () => ({draws: 0, triangles: 0}),
    };
    const state = () => ({matrices: [...matrices].sort(([a], [b]) => a - b).map(([id, m]) => [id, [...m]]), canvas: {...canvas}, samples, eye, size, paused: scene.paused});
    const before = state();
    const m = createNativeMeasurer(scene as unknown as NativeScene);
    m.hold();
    assert.equal(scene.paused, true);
    const away = () => [...matrices].filter(([, at]) => at[12] > 1e7).map(([id]) => id).sort();
    for (const [variant, gone] of [["no-edges", [1]], ["no-faces", [2]], ["no-grid", [3]], ["background", [1, 2, 3]]] as const) {
        const undo = m.apply(variant);
        m.frame();
        assert.deepEqual(away(), gone, variant);
        undo();
        assert.deepEqual(away(), []);
    }
    m.apply("half-size");
    assert.deepEqual(size, [50, 25]);
    m.apply("four-samples");
    m.apply("no-edges");
    m.dispose(); // in the middle of a part
    assert.deepEqual(state(), before);
});

test("WebGPU: a measurement draws with the samples of the chosen edge smoothing, and gives back the viewport's own", () => {
    const {nativeMsaa} = usePerfStore.getState();
    let samples = 4, sceneSamples = 4;
    const renderer = {setSampleCount: (n: number) => void (samples = n) as unknown, cameraOrbit() {}};
    const scene = {paused: false, invalidate() {}, elements: {view: {}}, cameraSample: () => "home", applyCameraSample() {}, drawingParts: () => ({renderer, module: {}, canvas: {}, edges: [], faces: [], grid: [], samples: sceneSamples})};
    try {
        for (const [choice, moving, resting] of [["off", 1, 1], ["still", 1, 4], ["always", 4, 4]] as const) {
            usePerfStore.getState().setNativeMsaa(choice);
            samples = sceneSamples = resting;
            const m = createNativeMeasurer(scene as unknown as NativeScene);
            assert.deepEqual(m.samples(), {moving, resting}, choice);
            m.hold();
            assert.equal(samples, moving, choice);
            m.apply("four-samples")();
            assert.equal(samples, moving, `${choice}, after the variant`);
            m.apply("four-samples");
            m.dispose(); // in the middle of it
            assert.deepEqual([samples, scene.paused], [resting, false], choice);
        }
        usePerfStore.getState().setNativeMsaa("off");
        const fixed = {...scene, drawingParts: () => ({...scene.drawingParts(), renderer: {}})};
        assert.deepEqual(createNativeMeasurer(fixed as unknown as NativeScene).samples(), {moving: 4, resting: 4}, "a renderer that has 4 only");
    } finally {
        usePerfStore.getState().setNativeMsaa(nativeMsaa);
    }
});

test("three.js: what loading the models again would lose is named, and nothing once it is undone", async () => {
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute("position", new THREE.BufferAttribute(new Float32Array([0, 0, 0, 1, 0, 0, 0, 1, 0]), 3));
    geometry.setIndex([0, 1, 2]);
    const mesh = new CustomBatchedMesh(geometry, new THREE.MeshBasicMaterial(), new Map([["1", [0, 3]]]), "m", true, null);
    const group = new THREE.Group();
    group.add(mesh);
    const scene = new THREE.Scene();
    scene.add(group);
    useModelState.getState().registerLoadedSource("a.glb", group);
    const runtime = getViewerRuntime();
    runtime.renderer.current = {
        domElement: {parentElement: null, addEventListener() {}, removeEventListener() {}}, render() {}, getContext: () => ({}),
    } as never;
    const camera = new THREE.PerspectiveCamera();
    const m = createThreeMeasurer({scene, camera, controls: {target: new THREE.Vector3()} as never} as Handles);
    const overlay = new THREE.Group();
    overlay.name = "__diff_overlay__:other";
    const red = new THREE.Color(1, 0, 0);
    for (const [set, undo, said] of [
        [() => setSourceOffset("a.glb", {x: 5}), () => setSourceOffset("a.glb", {x: 0}), /a model was moved/],
        [() => setModelVisible("a.glb", false), () => setModelVisible("a.glb", true), /a model is hidden as a whole/],
        [() => mesh.setRangeColors(new Map([["1", red]])), () => mesh.disableVertexColorsAndResetMaterial(), /coloured by a tool/],
        [() => mesh.setTransparentView(new Set(["1"])), () => mesh.setTransparentView(null), /transparent/],
        [() => mesh.setMarks(new Map([["1", 0xff0000]])), () => mesh.setMarks(null), /highlighted or faded/],
        [() => setThreeObjectFade({keep: new Map([["a.glb", new Set<string>()]]), opacity: 0.2}), () => setThreeObjectFade(null), /highlighted or faded/],
        [() => scene.add(overlay), () => scene.remove(overlay), /not opened as a model/],
    ] as [() => unknown, () => unknown, RegExp][]) {
        assert.equal(m.lostBySwitch(), null);
        await set();
        assert.match(m.lostBySwitch() ?? "nothing", said);
        await undo();
    }
    mesh.setUserColors(["1"], 0xff0000);
    assert.equal(m.lostBySwitch(), null, "the user's own colours are given to the other view");
    m.dispose();
    loadedSourceGroups.clear();
    runtime.renderer.current = null;
});

test("WebGPU: a moved model, the transparent view, marks and a fade are named", async () => {
    const {scene} = nativeSceneStandIn([0, 0, 0, 1, 1, 1]);
    await scene.load(new Uint8Array([1]), "a.glb", {sourceName: "a.glb"});
    const lost = () => createNativeMeasurer(scene).lostBySwitch();
    const all = {keep: new Map([["a.glb", new Set<string>()]]), opacity: 0.3};
    for (const [set, undo, said] of [
        [() => scene.shiftSource("a.glb", [5, 0, 0]), () => scene.shiftSource("a.glb", [0, 0, 0]), /a model was moved/],
        [() => scene.setTransparentView(all), () => scene.setTransparentView(null), /transparent/],
        [() => scene.setObjectFade(all), () => scene.setObjectFade(null), /highlighted or faded/],
        [() => scene.setObjectMarks(new Map([["x", [1, 0, 0]]])), () => scene.setObjectMarks(new Map()), /highlighted or faded/],
    ] as [() => unknown, () => unknown, RegExp][]) {
        assert.equal(lost(), null);
        set();
        assert.match(lost() ?? "nothing", said);
        undo();
    }
});
