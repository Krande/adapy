// Fading objects on the three.js viewport (`ViewportApi.setObjectFade`, utils/scene/threeObjectFade.ts):
// the models are found by their source, every range but the kept ones goes to each batched mesh's
// hidden slot drawn as a ghost, and what the user hid is put back as it was.
import assert from "node:assert/strict";
import {beforeEach, test} from "node:test";
import * as THREE from "three";

import {loadedSourceGroups} from "@/state/modelState";
import {CustomBatchedMesh} from "@/utils/mesh_select/CustomBatchedMesh";
import {forgetThreeObjectFade, setThreeObjectFade} from "@/utils/scene/threeObjectFade";
import {createThreeViewport} from "@/viewport/api/threeViewport";
import type {ObjectFade} from "@/viewport/api/objectFade";

function mesh(ids: string[]): CustomBatchedMesh {
    const pos: number[] = [];
    ids.forEach((_, i) => pos.push(i, 0, 0, i + 1, 0, 0, i + 1, 1, 0));
    const g = new THREE.BufferGeometry();
    g.setAttribute("position", new THREE.BufferAttribute(new Float32Array(pos), 3));
    g.setIndex(new THREE.BufferAttribute(new Uint32Array(pos.length / 3).map((_, i) => i), 1));
    return new CustomBatchedMesh(g, new THREE.MeshBasicMaterial(), new Map(ids.map((id, i) => [id, [i * 3, 3]])), "m", true, null);
}

/** One model of `ids` loaded as `name`, as a load registers it. */
function load(name: string, ids: string[]): CustomBatchedMesh {
    const group = new THREE.Group();
    const m = mesh(ids);
    group.add(m);
    new THREE.Scene().add(group);
    loadedSourceGroups.set(name, group);
    return m;
}

const fade = (keep: Record<string, string[]>, opacity: number): ObjectFade => ({keep: new Map(Object.entries(keep).map(([k, v]) => [k, new Set(v)])), opacity});
const hidden = (m: CustomBatchedMesh) => [...m.getHiddenRanges()].sort();
const IDS = ["e0", "e1", "e2", "e3"];

beforeEach(() => {
    setThreeObjectFade(null);
    loadedSourceGroups.clear();
});

test("the viewport fades the rest of each model it names, and puts every one back", () => {
    const viewport = createThreeViewport({} as never);
    const a = load("models/a.glb", IDS);
    const b = load("models/b.glb", IDS);
    const c = load("models/c.glb", IDS);
    b.hideBatchDrawRange(["e3"]);

    viewport.setObjectFade!(fade({"models/a.glb": ["e1"], "models/b.glb": []}, 0.2));
    assert.deepEqual(hidden(a), ["e0", "e2", "e3"]);
    assert.deepEqual(hidden(b), IDS, "an empty set fades the model whole");
    assert.deepEqual(hidden(c), [], "a model not named is left alone");
    for (const m of [a, b]) assert.ok(Math.abs(m.hiddenGhostOpacity()! - 0.2) < 1e-6, "drawn as a ghost, not hidden");
    assert.equal(c.hiddenGhostOpacity(), null);

    // Another focus: the previous fade is put back first, so nothing accumulates.
    viewport.setObjectFade!(fade({"models/a.glb": ["e0", "e3"]}, 0.4));
    assert.deepEqual(hidden(a), ["e1", "e2"]);
    assert.deepEqual(hidden(b), ["e3"], "the user's own hiding is back");
    assert.equal(b.hiddenGhostOpacity(), null);

    viewport.setObjectFade!(null);
    assert.deepEqual(hidden(a), []);
    assert.equal(a.hiddenGhostOpacity(), null, "the hidden slot draws nothing again");
});

test("what the user hid stays out of a fade; opacity 0 hides the rest instead", () => {
    const a = load("models/a.glb", IDS);
    a.hideBatchDrawRange(["e1"]);
    setThreeObjectFade(fade({"models/a.glb": ["e1", "e2"]}, 0));
    assert.deepEqual(hidden(a), ["e0", "e1", "e3"], "a hidden member is not brought back");
    assert.equal(a.hiddenGhostOpacity(), null);
    setThreeObjectFade(null);
    assert.deepEqual(hidden(a), ["e1"]);
});

test("a model cleared under a fade is forgotten, not touched", () => {
    const a = load("models/a.glb", IDS);
    setThreeObjectFade(fade({"models/a.glb": ["e1"]}, 0.2));
    a.dispose();
    forgetThreeObjectFade();
    setThreeObjectFade(null); // nothing left to put back
    // And a mesh disposed without being forgotten does not stop the rest being put back.
    const b = load("models/b.glb", IDS);
    const c = load("models/c.glb", IDS);
    setThreeObjectFade(fade({"models/b.glb": ["e1"], "models/c.glb": ["e2"]}, 0.2));
    b.dispose();
    setThreeObjectFade(null);
    assert.deepEqual(hidden(c), []);
});

test("a faded range draws no feature edges and is out of the pick (the hidden path the picker mirrors)", () => {
    const viewport = createThreeViewport({} as never);
    const a = load("models/a.glb", IDS);
    a.getEdgeOverlay({capabilities: {maxTextureSize: 4096}} as never);
    const visible = () => {
        const index = (a as unknown as {rangeIdToIndex: Map<string, number>}).rangeIdToIndex;
        const data = ((a as unknown as {edgeMaterial: THREE.ShaderMaterial}).edgeMaterial.uniforms.uVisibleTex.value as THREE.DataTexture).image.data as Uint8Array;
        return IDS.map((id) => (index.has(id) ? data[index.get(id)!] : -1));
    };
    assert.ok(visible().some((v) => v !== -1), "the overlay has edges of these ranges");
    assert.ok(visible().every((v) => v === 255 || v === -1));
    const before = a.hiddenChangeCounter;
    viewport.setObjectFade!(fade({"models/a.glb": ["e1"]}, 0.15));
    const v = visible();
    for (const [i, id] of IDS.entries()) if (v[i] !== -1) assert.equal(v[i], id === "e1" ? 255 : 0, `${id}'s edges`);
    // GpuMeshPicker re-reads the hidden set when this counter moves: hidden ranges never win a pick.
    assert.notEqual(a.hiddenChangeCounter, before);
    assert.deepEqual(hidden(a), ["e0", "e2", "e3"]);
    viewport.setObjectFade!(null);
    assert.ok(visible().every((x) => x === 255 || x === -1), "edges back with the fade gone");
});