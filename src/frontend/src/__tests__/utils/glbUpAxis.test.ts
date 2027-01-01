// "Which way is up" written into a GLB: the turn, its undoing, and what both viewers make of it.
import assert from "node:assert/strict";
import {test} from "node:test";
import * as THREE from "three";
import {GLTFLoader} from "three/examples/jsm/loaders/GLTFLoader.js";
import {setGltfUpAxis, withUpAxis, Y_UP_TO_Z_UP, type UpAxis} from "@/utils/glb/glbUpAxis";
import {setStoredUpAxis, turnableKeys, type UpAxisDeps} from "@/utils/storage/storedUpAxis";
import {sourceUpAxisMatrix} from "@/utils/scene/sourceUpAxis";

/** One triangle; `gltf` is merged over the file's JSON. */
function glb(gltf: Record<string, unknown> = {}): Uint8Array {
    const bin = new Uint8Array(new Float32Array([0, 0, 0, 1, 0, 0, 0, 2, 3]).buffer);
    const json = new TextEncoder().encode(JSON.stringify({
        asset: {version: "2.0"}, scene: 0, scenes: [{nodes: [0], extras: {kept: [1, "å"]}}],
        nodes: [{name: "part", mesh: 0, translation: [10, 20, 30]}],
        meshes: [{primitives: [{attributes: {POSITION: 0}}]}],
        accessors: [{bufferView: 0, componentType: 5126, count: 3, type: "VEC3", min: [0, 0, 0], max: [1, 2, 3]}],
        bufferViews: [{buffer: 0, byteLength: 36}], buffers: [{byteLength: 36}], ...gltf,
    }));
    const n = (json.length + 3) & ~3;
    const out = new Uint8Array(12 + 8 + n + 8 + bin.length).fill(0x20);
    const v = new DataView(out.buffer);
    [0x46546c67, 2, out.length, n, 0x4e4f534a].forEach((x, i) => v.setUint32(i * 4, x, true));
    out.set(json, 20);
    v.setUint32(20 + n, bin.length, true);
    v.setUint32(24 + n, 0x004e4942, true);
    out.set(bin, 28 + n);
    return out;
}
const blob = (b: Uint8Array) => new Blob([b as BlobPart]);
const bytes = async (b: Blob) => new Uint8Array(await b.arrayBuffer());
function split(b: Uint8Array) {
    const v = new DataView(b.buffer, b.byteOffset);
    const n = v.getUint32(12, true);
    assert.equal(v.getUint32(8, true), b.length, "the header names the file's length");
    assert.equal(n % 4, 0);
    return {json: JSON.parse(new TextDecoder().decode(b.subarray(20, 20 + n))), rest: b.subarray(20 + n)};
}

test("the turn is the one the viewer applies to a Y-up model", () => {
    assert.deepEqual([...Y_UP_TO_Z_UP], sourceUpAxisMatrix("y").toArray().map((x) => x + 0));
});

test("Y is up: a model stands upright in three.js, its own placement turned with it", async () => {
    const turned = await bytes((await withUpAxis(blob(glb()), "y"))!);
    const {scene} = await new GLTFLoader().parseAsync(turned.buffer as ArrayBuffer, "");
    scene.updateMatrixWorld(true);
    const box = new THREE.Box3().setFromObject(scene);
    // x 10..11, y 20..22, z 30..33 in the file: height is y.
    const near = (a: THREE.Vector3, b: number[]) => a.toArray().forEach((x, i) => assert.ok(Math.abs(x - b[i]) < 1e-5, `${a.toArray()} is not ${b}`));
    near(box.min, [10, -33, 20]);
    near(box.max, [11, -30, 22]);
});

test("only the JSON chunk changes, and Z is up gives the file's contents back", async () => {
    const before = glb();
    const turned = await bytes((await withUpAxis(blob(before), "y"))!);
    assert.deepEqual(split(turned).rest, split(before).rest);
    assert.notDeepEqual(split(turned).json, split(before).json);
    const back = await bytes((await withUpAxis(blob(turned), "z"))!);
    assert.deepEqual(split(back).json, split(before).json);
    assert.deepEqual(split(back).rest, split(before).rest);
});

test("saying what already holds changes nothing, however often", async () => {
    assert.equal(await withUpAxis(blob(glb()), "z"), null);
    const turned = (await withUpAxis(blob(glb()), "y"))!;
    assert.equal(await withUpAxis(turned, "y"), null);
});

test("all roots are turned together, and a node added by another program later stays valid", () => {
    const g = {scene: 0, scenes: [{nodes: [0, 1]}], nodes: [{}, {}] as {children?: number[]}[]};
    assert.equal(setGltfUpAxis(g, "y"), true);
    assert.deepEqual([g.scenes[0].nodes, g.nodes[2].children], [[2], [0, 1]]);
    g.nodes.push({});
    assert.equal(setGltfUpAxis(g, "z"), true);
    assert.deepEqual([g.scenes[0].nodes, g.nodes.length], [[0, 1], 4]);
});

test("a file's own root with a turn of its own is not taken for the one added here", async () => {
    const own = glb({scenes: [{nodes: [1]}], nodes: [{mesh: 0}, {matrix: [...Y_UP_TO_Z_UP], children: [0], extras: {ada_up_axis: "x"}}]});
    assert.equal(await withUpAxis(blob(own), "z"), null);
    assert.ok(await withUpAxis(blob(own), "y"));
});

test("what can't be turned says why", async () => {
    await assert.rejects(withUpAxis(blob(new TextEncoder().encode("solid of some other format")), "y"), /not a GLB/);
    await assert.rejects(withUpAxis(blob(glb().subarray(0, 300)), "y"), /incomplete/);
    await assert.rejects(withUpAxis(blob(glb({scenes: [{nodes: []}]})), "y"), /no scene/);
    await assert.rejects(withUpAxis(blob(glb({scenes: [{nodes: [0]}, {nodes: [0]}]})), "y"), /several scenes/);
});

test("offered for GLBs, not for other formats or CI versions", () => {
    assert.deepEqual(turnableKeys(["a/x.GLB", "a/x.ifc", "versions/1/x.glb", "/versions/x.glb", "y.glb"]), ["a/x.GLB", "y.glb"]);
});

function store(versions: string[]) {
    const put: {key: string; name: string; file: File}[] = [];
    let asked = 0;
    const deps: UpAxisDeps = {
        read: async () => glb().buffer as ArrayBuffer,
        version: async () => versions[Math.min(asked++, versions.length - 1)],
        store: async (_scope, key, file) => void put.push({key, name: file.name, file}),
    };
    return {put, deps};
}
const set = (up: UpAxis, deps: UpAxisDeps) => setStoredUpAxis("s", "a/b/x.glb", up, deps);

test("the turned file is stored under its own name, and nothing when it already holds", async () => {
    const {put, deps} = store(["1"]);
    assert.equal(await set("z", deps), false);
    assert.equal(put.length, 0);
    assert.equal(await set("y", deps), true);
    assert.deepEqual([put[0].key, put[0].name], ["a/b/x.glb", "x.glb"]);
    assert.equal(await withUpAxis(put[0].file, "y"), null);
});

test("a file somebody replaced meanwhile is left as they stored it", async () => {
    const {put, deps} = store(["1", "2"]);
    await assert.rejects(set("y", deps), /replaced meanwhile/);
    assert.equal(put.length, 0);
});
