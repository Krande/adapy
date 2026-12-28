// The selection outline: which draw ranges feed its mask, that nothing is drawn while nothing shown is
// selected, and that the mask is redrawn only when the selection, what is hidden or the camera changed.
// The passes run against a stand-in renderer that counts them (no GPU here).
import {afterEach, beforeEach, test} from "node:test";
import assert from "node:assert/strict";
import * as THREE from "three";

import {useSelectedObjectStore} from "@/state/useSelectedObjectStore";
import {CustomBatchedMesh} from "@/utils/mesh_select/CustomBatchedMesh";
import {currentOutlineSources, SelectionOutlinePass} from "@/utils/scene/selectionOutline";
import {maskRuns, outlineReach, outlineWidthPx} from "@/viewport/api/selectionOutlineCore";
import {mergeOutlineGeometry} from "@/viewport/native/nativeSelectionOutline";

/** Four ranges of one triangle each, a..d, in index order. */
function strip(): CustomBatchedMesh {
    const pos = new Float32Array(12 * 3).map((_, i) => i % 7);
    const g = new THREE.BufferGeometry();
    g.setAttribute("position", new THREE.BufferAttribute(pos, 3));
    g.setIndex(new THREE.BufferAttribute(new Uint32Array(12).map((_, i) => i), 1));
    const ranges = new Map<string, [number, number]>([["d", [9, 3]], ["a", [0, 3]], ["b", [3, 3]], ["c", [6, 3]]]);
    return new CustomBatchedMesh(g, new THREE.MeshBasicMaterial(), ranges, "m", true, null);
}

/** What the pass calls on a WebGLRenderer, counting the scenes it draws. */
function fakeRenderer() {
    const drawn: THREE.Object3D[] = [];
    let target: THREE.WebGLRenderTarget | null = null;
    const renderer = {
        autoClear: true,
        info: {autoReset: true},
        getPixelRatio: () => 2,
        getRenderTarget: () => target,
        setRenderTarget: (t: THREE.WebGLRenderTarget | null) => void (target = t),
        getDrawingBufferSize: (v: THREE.Vector2) => v.set(200, 100),
        getClearColor: (c: THREE.Color) => c.set(0x123456),
        getClearAlpha: () => 1,
        setClearColor: () => {},
        render: (scene: THREE.Object3D) => void drawn.push(scene),
    };
    return {renderer: renderer as unknown as THREE.WebGLRenderer, drawn};
}

let scene: THREE.Scene;
let camera: THREE.PerspectiveCamera;
let mesh: CustomBatchedMesh;

beforeEach(() => {
    scene = new THREE.Scene();
    camera = new THREE.PerspectiveCamera();
    camera.position.set(0, 0, 10);
    mesh = strip();
    scene.add(mesh);
    useSelectedObjectStore.getState().clearSelectedObjects();
});

afterEach(() => useSelectedObjectStore.getState().clearSelectedObjects());

test("the mask covers the selected ranges, neighbours merged into one run", () => {
    const sel = new Set(["a", "b", "d"]);
    assert.deepEqual(maskRuns(["a", "b", "c", "d"], [0, 3, 6, 9], [3, 3, 3, 3], sel, new Set()), [
        {start: 0, count: 6},
        {start: 9, count: 3},
    ]);
});

test("hidden ranges are left out of the mask, and nothing selected is no run at all", () => {
    const ids = ["a", "b", "c"];
    assert.deepEqual(maskRuns(ids, [0, 3, 6], [3, 3, 3], new Set(["a", "b", "c"]), new Set(["b"])), [
        {start: 0, count: 3},
        {start: 6, count: 3},
    ]);
    assert.deepEqual(maskRuns(ids, [0, 3, 6], [3, 3, 3], new Set(), new Set()), []);
});

test("the outline is 2 CSS pixels wide at any pixel ratio", () => {
    assert.equal(outlineWidthPx(1), 2);
    assert.equal(outlineWidthPx(2), 4);
    assert.equal(outlineWidthPx(1.5), 3);
    assert.equal(outlineWidthPx(0), 2); // a broken ratio falls back to 1
    assert.equal(outlineReach(outlineWidthPx(1)), 3);
});

test("the sources are the batched meshes of the selection store, with their shown selected ranges", () => {
    assert.deepEqual(currentOutlineSources(scene, camera), []);
    useSelectedObjectStore.getState().addBatchofMeshes([[mesh, "b"], [mesh, "c"]]);
    const sources = currentOutlineSources(scene, camera);
    assert.equal(sources.length, 1);
    assert.equal(sources[0].mesh, mesh);
    assert.deepEqual(sources[0].runs, [{start: 3, count: 6}]);

    mesh.hideBatchDrawRange(["c"]);
    assert.deepEqual(currentOutlineSources(scene, camera)[0].runs, [{start: 3, count: 3}]);
    mesh.hideBatchDrawRange(["b"]);
    assert.deepEqual(currentOutlineSources(scene, camera), [], "every selected range hidden: nothing");
});

test("a selected mesh that is not shown, or not in the scene, is not outlined", () => {
    useSelectedObjectStore.getState().addSelectedObject(mesh, "a");
    const group = new THREE.Group();
    scene.add(group);
    group.add(mesh);
    group.visible = false;
    assert.deepEqual(currentOutlineSources(scene, camera), []);
    group.visible = true;
    assert.equal(currentOutlineSources(scene, camera).length, 1);
    scene.remove(group);
    assert.deepEqual(currentOutlineSources(scene, camera), []);
});

test("with nothing selected the pass draws nothing", () => {
    const {renderer, drawn} = fakeRenderer();
    const pass = new SelectionOutlinePass();
    assert.equal(pass.draw(renderer, scene, camera), false);
    assert.equal(drawn.length, 0);
    assert.equal(pass.maskDraws, 0);
});

test("the mask is redrawn only when the selection, what is hidden or the camera changed", () => {
    const {renderer, drawn} = fakeRenderer();
    const pass = new SelectionOutlinePass();
    useSelectedObjectStore.getState().addBatchofMeshes([[mesh, "a"], [mesh, "c"]]);

    assert.equal(pass.draw(renderer, scene, camera), true);
    assert.equal(drawn.length, 3, "mask, row distances, ring");
    assert.equal(pass.maskDraws, 1);
    // The mask scene holds one mesh drawing the selected runs, sharing the batched mesh's buffers.
    const maskScene = drawn[0];
    assert.equal(maskScene.children.length, 1);
    const maskMesh = maskScene.children[0] as THREE.Mesh;
    assert.equal(maskMesh.geometry.index, mesh.geometry.index);
    assert.deepEqual(maskMesh.geometry.groups.map((g) => [g.start, g.count]), [[0, 3], [6, 3]]);

    // The same frame again (a redraw of the scene alone): only the ring.
    drawn.length = 0;
    pass.draw(renderer, scene, camera);
    assert.equal(drawn.length, 1);
    assert.equal(pass.maskDraws, 1);

    // The camera moves.
    camera.position.x += 1;
    camera.updateMatrixWorld();
    pass.draw(renderer, scene, camera);
    assert.equal(pass.maskDraws, 2);

    // A selected range is hidden: out of the mask.
    mesh.hideBatchDrawRange(["c"]);
    pass.draw(renderer, scene, camera);
    assert.equal(pass.maskDraws, 3);
    assert.deepEqual(maskMesh.geometry.groups.map((g) => [g.start, g.count]), [[0, 3]]);

    // The selection is cleared: nothing drawn, and the renderer left as it was.
    useSelectedObjectStore.getState().clearSelectedObjects();
    drawn.length = 0;
    assert.equal(pass.draw(renderer, scene, camera), false);
    assert.equal(drawn.length, 0);
    assert.equal(renderer.getRenderTarget(), null);
    assert.equal(renderer.autoClear, true);
    assert.equal(renderer.info.autoReset, true);
});

test("the three.js-free viewport's outline geometry: objects merged, indices shifted to their vertices", () => {
    const one = {positions: new Float32Array([0, 0, 0, 1, 0, 0, 0, 1, 0]), indices: new Uint32Array([0, 1, 2])};
    const two = {positions: new Float32Array([5, 5, 5, 6, 5, 5, 5, 6, 5]), indices: new Uint32Array([2, 1, 0])};
    const merged = mergeOutlineGeometry([one, two]);
    assert.deepEqual([...merged.indices], [0, 1, 2, 5, 4, 3]);
    assert.equal(merged.positions.length, 18);
    assert.equal(merged.positions[9], 5);
});
