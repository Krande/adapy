// SceneSync mirrors the three.js scene into the adacpp WebGPU renderer. These tests drive it against a
// recording stand-in for the wasm module, so what reaches the renderer -- segments, per-range state,
// re-uploads -- is checked without a GPU.
import {test} from "node:test";
import assert from "node:assert/strict";
import * as THREE from "three";

import {CustomBatchedMesh} from "@/utils/mesh_select/CustomBatchedMesh";
import {ensureElementLocalVertices} from "@/utils/scene/fea/elementLocalGeometry";
import {resetBasePositions, writeMorphTarget} from "@/utils/scene/fea/gpuRefresh";
import {useAppearanceStore} from "@/state/appearanceStore";
import {ensureResultLook} from "@/utils/scene/fea/threeResultLook";
import {SceneSync, SPRITE_LAYER} from "@/viewport/adacpp/sceneSync";
import {bindOrthographic} from "@/utils/scene/orthographicProjection";
import {InstanceFlag, SegmentFlag, SpriteFlag, Topology, type AdacppModule, type WebRendererApi} from "@/viewport/adacpp/types";

interface Recorded {
    geometries: Map<number, {topology: number; vertexCount: number; segments: number[]}>;
    states: Map<number, number[]>;
    removed: number[];
    colorUpdates: number;
    morphUpdates: Map<number, number[]>; // geometry -> first morph component of each update
    influences: Map<number, number>; // geometry -> morph influence of its latest setInstance
    flags: Map<number, number>; // geometry -> flags of its latest setInstance
    clipPlanes: number[][] | null; // the latest setClipPlanes, as (nx, ny, nz, constant) rows
    lighting: [number, number][]; // every setLighting: ambient, headlight
    looks: Map<number, {rgb: number[]; specular: boolean}>; // geometry -> colour and highlight of its latest setInstance
}

function fakeModule(): {module: AdacppModule; renderer: WebRendererApi; rec: Recorded} {
    const heap = new ArrayBuffer(1 << 20);
    let top = 16;
    const module = {
        HEAPU8: new Uint8Array(heap),
        HEAPU32: new Uint32Array(heap),
        HEAPF32: new Float32Array(heap),
        _malloc: (n: number) => {
            const p = top;
            top += (n + 15) & ~15;
            return p;
        },
        _free: () => {},
    } as unknown as AdacppModule;
    const u32 = (p: number, n: number) => (p ? Array.from(module.HEAPU32.subarray(p >> 2, (p >> 2) + n)) : []);
    const rec: Recorded = {geometries: new Map(), states: new Map(), removed: [], colorUpdates: 0, morphUpdates: new Map(), influences: new Map(), flags: new Map(), clipPlanes: null, lighting: [], looks: new Map()};
    const f32 = (p: number, n: number) => (p ? Array.from(module.HEAPF32.subarray(p >> 2, (p >> 2) + n)) : []);
    let nextGeom = 0;
    let nextInst = 0;
    const geomOfInst = new Map<number, number>();
    const renderer = {
        addGeometry: (topology: number, _p: number, vertexCount: number, _n: number, _c: number, _m: number,
                      _i: number, _ic: number, segments: number, segmentCount: number) => {
            const id = nextGeom++;
            rec.geometries.set(id, {topology, vertexCount, segments: u32(segments, segmentCount * 2)});
            return id;
        },
        addInstance: (geometry: number) => {
            const id = nextInst++;
            geomOfInst.set(id, geometry);
            return id;
        },
        setSegmentStates: (instance: number, packed: number, count: number) => {
            rec.states.set(instance, u32(packed, count * 2));
        },
        removeGeometry: (g: number) => rec.removed.push(g),
        updateColors: () => rec.colorUpdates++,
        setInstance: (instance: number, _m: number, r: number, g: number, b: number, _a: number, flags: number,
                      influence: number, _metalness: number, _roughness: number, specular: boolean) => {
            rec.influences.set(geomOfInst.get(instance)!, influence);
            rec.looks.set(geomOfInst.get(instance)!, {rgb: [r, g, b], specular});
            rec.flags.set(geomOfInst.get(instance)!, flags);
        },
        setClipPlanes: (p: number, count: number) => {
            rec.clipPlanes = Array.from({length: count}, (_, i) => f32(p + i * 16, 4));
        },
        removeInstance: () => {},
        updateMorph: (g: number, p: number) => {
            rec.morphUpdates.set(g, [...(rec.morphUpdates.get(g) ?? []), f32(p, 1)[0]]);
        },
        setCamera: () => {},
        setBackground: () => {},
        setLighting: (ambient: number, headlight: number) => rec.lighting.push([ambient, headlight]),
    } as unknown as WebRendererApi;
    return {module, renderer, rec};
}

function batched(): CustomBatchedMesh {
    // 4 triangles; ranges cover triangles 1 and 3, leaving gaps at 0 and 2.
    const pos = new Float32Array(12 * 3).map((_, i) => i * 0.1);
    const g = new THREE.BufferGeometry();
    g.setAttribute("position", new THREE.BufferAttribute(pos, 3));
    g.setIndex(new THREE.BufferAttribute(Uint32Array.from({length: 12}, (_, i) => i), 1));
    const ranges = new Map<string, [number, number]>([["a", [3, 3]], ["b", [9, 3]]]);
    return new CustomBatchedMesh(g, new THREE.MeshStandardMaterial(), ranges, "m", true, null);
}

function cameraAndScene(...objs: THREE.Object3D[]) {
    const scene = new THREE.Scene();
    objs.forEach((o) => scene.add(o));
    const camera = new THREE.PerspectiveCamera();
    camera.layers.enableAll();
    return {scene, camera};
}

test("batched mesh: draw ranges become segments, gaps included", () => {
    const {module, renderer, rec} = fakeModule();
    const mesh = batched();
    const {scene, camera} = cameraAndScene(mesh);
    new SceneSync(module, renderer).sync(scene, camera);
    const tri = [...rec.geometries.values()].find((g) => g.topology === Topology.Triangles)!;
    assert.deepEqual(tri.segments, [0, 3, 3, 3, 6, 3, 9, 3]);
});

test("hidden and selected ranges reach the renderer as segment state, only when they change", () => {
    const {module, renderer, rec} = fakeModule();
    const mesh = batched();
    const {scene, camera} = cameraAndScene(mesh);
    const sync = new SceneSync(module, renderer);
    sync.sync(scene, camera);
    mesh.hideBatchDrawRange(["a"]);
    mesh.updateSelectionGroups(["b"]);
    rec.states.clear();
    sync.sync(scene, camera);
    const state = [...rec.states.values()][0];
    // segments: gap, a, gap, b -> a hidden, b coloured (override alpha 255), gaps untouched
    assert.equal(state[3], SegmentFlag.Hidden);
    assert.equal(state[6] >>> 24, 255);
    // The selected segment is lit matte, as three.js' selection material is.
    assert.equal(state[7], SegmentFlag.Matte);
    assert.equal(state[1] | state[5], 0);

    rec.states.clear();
    sync.sync(scene, camera);
    assert.equal(rec.states.size, 0, "unchanged state is not re-sent");
});

test("Topology Output's Transparent view draws its ranges on a translucent ghost, in the mesh's own colour -- the adacpp WebGPU analogue of CustomBatchedMesh's material slot 3", () => {
    const {module, renderer, rec} = fakeModule();
    const mesh = batched();
    const {scene, camera} = cameraAndScene(mesh);
    const sync = new SceneSync(module, renderer);
    sync.sync(scene, camera);

    mesh.setTransparentView(new Set(["a", "b"]));
    rec.states.clear();
    sync.sync(scene, camera);
    assert.equal(rec.states.size, 2, "the mesh's own instance, plus a new ghost instance for Transparent view");
    const [s1, s2] = [...rec.states.values()];
    const main = s1[3] === SegmentFlag.Hidden ? s1 : s2;
    const ghost = main === s1 ? s2 : s1;
    assert.notEqual(main, ghost);
    // segments: gap, a, gap, b -- Transparent view suppresses both named ranges on the mesh itself...
    assert.deepEqual([main[1], main[3], main[5], main[7]], [0, SegmentFlag.Hidden, 0, SegmentFlag.Hidden]);
    // ...and the ghost draws exactly those two, nothing else.
    assert.deepEqual([ghost[1], ghost[3], ghost[5], ghost[7]], [SegmentFlag.Hidden, 0, SegmentFlag.Hidden, 0]);
    // The ghost (last `setInstance` for this geometry id, after the mesh's own) is transparent,
    // both-sided and unpickable, but -- unlike `pushGhost`'s flat grey fade -- lit normally and in
    // the mesh's own colour: a plain white `MeshStandardMaterial`, not overridden.
    const [geomId] = rec.flags.keys();
    const flags = rec.flags.get(geomId)!;
    for (const f of [InstanceFlag.Transparent, InstanceFlag.DoubleSided, InstanceFlag.NoPick]) assert.ok(flags & f);
    assert.equal(flags & InstanceFlag.Unlit, 0, "shaded like the real material, not flattened like the fade ghost");
    const look = rec.looks.get(geomId)!;
    assert.ok(look.rgb.every((c) => Math.abs(c - 1) < 1e-6), "the mesh's own (white) colour, not a tint");
    assert.ok(look.specular, "the mesh's own MeshStandardMaterial shading carried onto the ghost");

    // Turned off: the ghost instance is dropped, and the mesh's own ranges draw normally again.
    mesh.setTransparentView(null);
    rec.states.clear();
    sync.sync(scene, camera);
    assert.equal(rec.states.size, 1, "only the mesh's own state; the ghost is gone");
    assert.deepEqual([...rec.states.values()][0], [0, 0, 0, 0, 0, 0, 0, 0]);
});

test("a range that is both hidden and in Transparent view is drawn by the flat grey fade ghost, never the Transparent-view one", () => {
    const {module, renderer, rec} = fakeModule();
    const mesh = batched();
    mesh.setHiddenAppearance("ghost", 0.5);
    const {scene, camera} = cameraAndScene(mesh);
    const sync = new SceneSync(module, renderer);
    sync.sync(scene, camera);

    mesh.setTransparentView(new Set(["a", "b"]));
    mesh.hideBatchDrawRange(["a"]);
    rec.states.clear();
    sync.sync(scene, camera);
    assert.equal(rec.states.size, 3, "the mesh's own instance, the fade ghost, and the Transparent-view ghost");
    const arrays = [...rec.states.values()];
    const main = arrays.find((s) => s[3] === SegmentFlag.Hidden && s[7] === SegmentFlag.Hidden)!;
    const fadeGhost = arrays.find((s) => s[3] === 0 && s[7] === SegmentFlag.Hidden)!;
    const transparentGhost = arrays.find((s) => s[3] === SegmentFlag.Hidden && s[7] === 0)!;
    assert.ok(main && fadeGhost && transparentGhost, "all three present and distinct");
    // "a" (hidden AND named by Transparent view): drawn only by the flat grey fade ghost.
    assert.equal(fadeGhost[3], 0);
    assert.equal(transparentGhost[3], SegmentFlag.Hidden);
    // "b" (named by Transparent view only): drawn only by the Transparent-view ghost.
    assert.equal(fadeGhost[7], SegmentFlag.Hidden);
    assert.equal(transparentGhost[7], 0);
});

test("a new position buffer version re-uploads; a colour change only updates colours", () => {
    const {module, renderer, rec} = fakeModule();
    const g = new THREE.BufferGeometry();
    g.setAttribute("position", new THREE.BufferAttribute(new Float32Array(9), 3));
    g.setAttribute("color", new THREE.BufferAttribute(new Float32Array(9), 3));
    const mesh = new THREE.Mesh(g, new THREE.MeshBasicMaterial({vertexColors: true}));
    const {scene, camera} = cameraAndScene(mesh);
    const sync = new SceneSync(module, renderer);
    sync.sync(scene, camera);
    (g.attributes.color as THREE.BufferAttribute).needsUpdate = true;
    sync.sync(scene, camera);
    assert.equal(rec.colorUpdates, 1);
    assert.equal(rec.removed.length, 0);
    (g.attributes.position as THREE.BufferAttribute).needsUpdate = true;
    sync.sync(scene, camera);
    assert.equal(rec.removed.length, 1);
});

test("objects removed from the scene are dropped from the renderer", () => {
    const {module, renderer, rec} = fakeModule();
    const g = new THREE.BufferGeometry();
    g.setAttribute("position", new THREE.BufferAttribute(new Float32Array(9), 3));
    const mesh = new THREE.Mesh(g, new THREE.MeshBasicMaterial());
    const {scene, camera} = cameraAndScene(mesh);
    const sync = new SceneSync(module, renderer);
    sync.sync(scene, camera);
    scene.remove(mesh);
    sync.sync(scene, camera);
    assert.equal(rec.removed.length, 1);
});

test("edge overlay: rangeId runs become line segments", () => {
    const {module, renderer, rec} = fakeModule();
    const g = new THREE.BufferGeometry();
    g.setAttribute("position", new THREE.BufferAttribute(new Float32Array(6 * 3), 3));
    g.setAttribute("rangeId", new THREE.BufferAttribute(new Float32Array([0, 0, 0, 0, 1, 1]), 1));
    const tex = new THREE.DataTexture(new Uint8Array([255, 0]), 2, 1);
    const mat = new THREE.ShaderMaterial({uniforms: {uVisibleTex: {value: tex}}});
    const lines = new THREE.LineSegments(g, mat);
    const {scene, camera} = cameraAndScene(lines);
    new SceneSync(module, renderer).sync(scene, camera);
    const geom = [...rec.geometries.values()].find((x) => x.topology === Topology.Lines)!;
    assert.deepEqual(geom.segments, [0, 4, 4, 2]);
    const state = [...rec.states.values()][0];
    assert.deepEqual([state[1], state[3]], [0, SegmentFlag.Hidden]);
});

test("a warp swapped in as a new buffer reaches a wireframe that shares it (FEA step change)", () => {
    // applyField installs a fresh morph BufferAttribute on every step; the element-edge wireframe
    // shares the morph array with the mesh. A fresh attribute starts at the same version as the one
    // it replaces, so only its identity says it changed.
    const {module, renderer, rec} = fakeModule();
    const pos = new Float32Array(9);
    const meshGeom = new THREE.BufferGeometry();
    meshGeom.setAttribute("position", new THREE.BufferAttribute(pos, 3));
    const mesh = new THREE.Mesh(meshGeom, new THREE.MeshBasicMaterial());
    const lineGeom = new THREE.BufferGeometry();
    lineGeom.setAttribute("position", new THREE.BufferAttribute(pos, 3)); // same array, own attribute
    lineGeom.setIndex([0, 1, 1, 2]);
    const lines = new THREE.LineSegments(lineGeom, new THREE.LineBasicMaterial());
    mesh.add(lines);
    const {scene, camera} = cameraAndScene(mesh);
    const sync = new SceneSync(module, renderer);
    sync.sync(scene, camera); // wireframe first seen before any result is applied

    const step = (value: number) => {
        meshGeom.morphAttributes.position = [new THREE.BufferAttribute(new Float32Array(9).fill(value), 3)];
        meshGeom.morphTargetsRelative = true;
        lineGeom.morphAttributes.position = meshGeom.morphAttributes.position;
        lineGeom.morphTargetsRelative = true;
        mesh.morphTargetInfluences = [1];
        lines.morphTargetInfluences = mesh.morphTargetInfluences;
        sync.sync(scene, camera);
    };
    step(1);
    step(2);
    const lineGeomId = [...rec.geometries.entries()].find(([, g]) => g.topology === Topology.Lines)![0];
    assert.deepEqual(rec.morphUpdates.get(lineGeomId), [1, 2]);
});

test("an element field's element-local expansion re-uploads the geometry (field switch)", () => {
    // A nodal paint resets positions once (version 1). An element field then swaps in a
    // non-indexed position buffer and a sequential index, and its own reset bumps the new
    // buffer to version 1 as well: same uuid, same versions, different buffers. Kept on the
    // old upload, the element-local colours and warp land on the source-numbered vertices.
    const {module, renderer, rec} = fakeModule();
    const g = new THREE.BufferGeometry();
    const base = new Float32Array([0, 0, 0, 1, 0, 0, 1, 1, 0, 0, 1, 0]);
    g.setAttribute("position", new THREE.BufferAttribute(base.slice(), 3));
    g.setIndex([0, 1, 2, 0, 2, 3]);
    const mesh = new THREE.Mesh(g, new THREE.MeshBasicMaterial());
    const {scene, camera} = cameraAndScene(mesh);
    const sync = new SceneSync(module, renderer);

    resetBasePositions(g, base, null);
    sync.sync(scene, camera);
    assert.equal([...rec.geometries.values()][0].vertexCount, 4);

    const renderToSource = ensureElementLocalVertices(g);
    resetBasePositions(g, base, renderToSource);
    writeMorphTarget(g, new Float32Array(12), renderToSource);
    sync.sync(scene, camera);
    assert.equal(rec.removed.length, 1, "the source-numbered upload is dropped");
    const latest = [...rec.geometries.values()].at(-1)!;
    assert.equal(latest.vertexCount, 6);
});

test("onBeforeRender hooks run before mirroring: an overlay that copies the influence there follows the warp", () => {
    // setSourceMorph gives the element wireframe its own morph and mirrors the mesh's influence in
    // onBeforeRender -- a hook three.js only calls when it draws, which in WebGPU mode it does not.
    const {module, renderer, rec} = fakeModule();
    const meshGeom = new THREE.BufferGeometry();
    meshGeom.setAttribute("position", new THREE.BufferAttribute(new Float32Array(9), 3));
    meshGeom.morphAttributes.position = [new THREE.BufferAttribute(new Float32Array(9).fill(1), 3)];
    meshGeom.morphTargetsRelative = true;
    const mesh = new THREE.Mesh(meshGeom, new THREE.MeshBasicMaterial());
    mesh.updateMorphTargets();
    const lineGeom = new THREE.BufferGeometry();
    lineGeom.setAttribute("position", new THREE.BufferAttribute(new Float32Array(9), 3));
    lineGeom.morphAttributes.position = [new THREE.BufferAttribute(new Float32Array(9).fill(1), 3)];
    lineGeom.morphTargetsRelative = true;
    lineGeom.setIndex([0, 1, 1, 2]);
    const lines = new THREE.LineSegments(lineGeom, new THREE.LineBasicMaterial());
    lines.updateMorphTargets();
    lines.onBeforeRender = () => {
        lines.morphTargetInfluences![0] = mesh.morphTargetInfluences![0];
    };
    mesh.add(lines);
    const {scene, camera} = cameraAndScene(mesh);
    const sync = new SceneSync(module, renderer);
    mesh.morphTargetInfluences![0] = 0.75;
    sync.sync(scene, camera);
    const lineGeomId = [...rec.geometries.entries()].find(([, g]) => g.topology === Topology.Lines)![0];
    assert.equal(rec.influences.get(lineGeomId), 0.75);
});


test("section planes, polygonOffset overlays and sprites reach the renderer", () => {
    const {module, renderer, rec} = fakeModule();
    const sync = new SceneSync(module, renderer);
    const scene = new THREE.Scene();
    const camera = new THREE.PerspectiveCamera();
    const tri = () => {
        const g = new THREE.BufferGeometry();
        g.setAttribute("position", new THREE.BufferAttribute(new Float32Array([0, 0, 0, 1, 0, 0, 0, 1, 0]), 3));
        return g;
    };
    const plane = new THREE.Plane(new THREE.Vector3(1, 0, 0), -0.5);
    const cut = new THREE.Mesh(tri(), new THREE.MeshBasicMaterial({clippingPlanes: [plane]}));
    const overlay = new THREE.Mesh(tri(), new THREE.MeshBasicMaterial({
        polygonOffset: true, polygonOffsetFactor: -4, polygonOffsetUnits: -16,
    }));
    const sprite = new THREE.Sprite(new THREE.SpriteMaterial());
    scene.add(cut, overlay, sprite);

    sync.sync(scene, camera);
    const all = [...rec.flags.values()];
    assert.equal(all.filter((f) => f & InstanceFlag.Clipped).length, 1, "only the mesh with clippingPlanes is cut");
    assert.equal(all.filter((f) => f & InstanceFlag.DepthOffset).length, 1, "only the polygonOffset overlay");
    assert.deepEqual(rec.clipPlanes, [[1, 0, 0, -0.5]]);
    // Sprites are not mirrored: they go to the three.js sprite pass, on its layer.
    assert.equal(rec.geometries.size, 2);
    assert.equal(sync.spriteCount, 1);
    assert.ok(sprite.layers.isEnabled(SPRITE_LAYER));

    // Unchanged planes are not re-sent; a moved plane is.
    rec.clipPlanes = null;
    sync.sync(scene, camera);
    assert.equal(rec.clipPlanes, null);
    plane.constant = 0.25;
    sync.sync(scene, camera);
    assert.deepEqual(rec.clipPlanes, [[1, 0, 0, 0.25]]);
});

test("a highlighted face is uploaded as its own triangles, not as a second copy of the model", () => {
    const {module, renderer, rec} = fakeModule();
    const mesh = batched(); // 12 vertices, 4 triangles
    const {scene, camera} = cameraAndScene(mesh);
    const sync = new SceneSync(module, renderer);
    sync.sync(scene, camera);
    assert.equal(rec.geometries.size, 1);

    mesh.highlightFaceRange(6, 3); // the third triangle
    sync.sync(scene, camera);
    const face = [...rec.geometries.entries()].find(([, g]) => g.vertexCount === 3);
    assert.ok(face, "the face's three vertices, not the model's twelve");
    const flags = rec.flags.get(face[0])!;
    assert.ok(flags & InstanceFlag.DepthOffset, "in front of the surface it lies on");
    assert.ok(flags & InstanceFlag.NoPick, "a click goes to the model, not to the highlight");

    mesh.highlightFaceRange(0, 6); // another face: the old one goes, the new one has two triangles
    sync.sync(scene, camera);
    assert.ok(rec.removed.includes(face[0]));
    assert.ok([...rec.geometries.values()].some((g) => g.vertexCount === 6));

    mesh.clearFaceHighlight();
    sync.sync(scene, camera);
    assert.equal(rec.removed.length, 2, "cleared: nothing of the highlight stays in the renderer");
});

test("section caps are the renderer's: three.js' stencil helpers are not mirrored, the cap quad switches caps on", () => {
    const {module, renderer, rec} = fakeModule();
    const caps: Array<boolean | number[]> = [];
    Object.assign(renderer, {
        setSectionCaps: (on: boolean) => caps.push(on),
        setSectionCapColor: (r: number, g: number, b: number, a: number) => caps.push([r, g, b, a]),
    });
    const plane = new THREE.Plane(new THREE.Vector3(1, 0, 0), 0);
    const solid = batched();
    (solid.originalMaterial as THREE.Material).clippingPlanes = [plane];
    const shell = batched();
    shell.originalMaterial = new THREE.MeshStandardMaterial({side: THREE.DoubleSide, clippingPlanes: [plane]});
    const stencil = new THREE.Mesh(new THREE.BoxGeometry(), new THREE.MeshBasicMaterial({colorWrite: false}));
    const cap = new THREE.Mesh(new THREE.PlaneGeometry(), new THREE.MeshStandardMaterial({color: 0xff0000}));
    cap.userData.__sectionCap = true;
    const {scene, camera} = cameraAndScene(solid, shell, stencil, cap);
    const sync = new SceneSync(module, renderer);
    sync.sync(scene, camera);

    assert.equal(rec.geometries.size, 2, "only the two model meshes: no stencil pass, no cap quad");
    const flags = [...rec.flags.values()];
    assert.equal(flags.filter((f) => f & InstanceFlag.Capped).length, 1, "the closed solid is capped, the open shell is not");
    assert.deepEqual(caps, [true, [1, 0, 0, 1]]);

    scene.remove(cap);
    sync.sync(scene, camera);
    assert.equal(caps.at(-1), false, "no cap quad, no caps");

    // Geometry-coloured cap mode passes alpha = 0 so the WebGPU renderer uses each instance's colour.
    cap.userData.__sectionCapUseGeometryColor = true;
    scene.add(cap);
    sync.sync(scene, camera);
    assert.deepEqual(caps.slice(-2), [true, [0, 0, 0, 0]]);
});

test("depthTest false draws on top, and a single-sided transparent material keeps its culling", () => {
    const {module, renderer, rec} = fakeModule();
    const handle = new THREE.Mesh(new THREE.BoxGeometry(), new THREE.MeshBasicMaterial({depthTest: false}));
    const fill = new THREE.Mesh(new THREE.PlaneGeometry(), new THREE.MeshBasicMaterial({transparent: true, opacity: 0.2, side: THREE.BackSide}));
    const glass = new THREE.Mesh(new THREE.PlaneGeometry(), new THREE.MeshBasicMaterial({transparent: true, opacity: 0.2, side: THREE.DoubleSide}));
    const {scene, camera} = cameraAndScene(handle, fill, glass);
    new SceneSync(module, renderer).sync(scene, camera);
    const [h, f, g] = [...rec.flags.values()];
    assert.ok(h & InstanceFlag.OnTop);
    assert.ok(f & InstanceFlag.CullBack && !(f & InstanceFlag.DoubleSided), "BackSide is single-sided (its winding is reversed at upload)");
    assert.ok(g & InstanceFlag.DoubleSided && !(g & InstanceFlag.CullBack));
});

test("with labels handed over, sprites become renderer sprites and their texture uploads once per version", () => {
    const {module, renderer} = fakeModule();
    const calls: string[] = [];
    const sprites: Record<number, number[]> = {};
    let nextTexture = 10, nextSprite = 20;
    Object.assign(renderer, {
        addTexture: (_p: number, w: number, h: number) => (calls.push(`addTexture ${w}x${h}`), nextTexture++),
        updateTexture: (t: number) => calls.push(`updateTexture ${t}`),
        removeTexture: (t: number) => calls.push(`removeTexture ${t}`),
        addSprite: () => nextSprite++,
        setSprite: (id: number, ...rest: number[]) => (sprites[id] = rest),
        removeSprite: (s: number) => calls.push(`removeSprite ${s}`),
    });
    const map = new THREE.Texture({width: 2, height: 1} as unknown as HTMLImageElement);
    const sprite = new THREE.Sprite(new THREE.SpriteMaterial({map, sizeAttenuation: false, depthTest: true, opacity: 0.5}));
    sprite.position.set(1, 2, 3);
    sprite.scale.set(4, 5, 1);
    const through = new THREE.Mesh(new THREE.BoxGeometry(), new THREE.MeshBasicMaterial());
    through.userData.__overlayPass = true;
    const {scene, camera} = cameraAndScene(sprite, through);
    const sync = new SceneSync(module, renderer, () => ({data: new Uint8Array(8), width: 2, height: 1}));
    sync.nativeSprites = true;
    sync.sync(scene, camera);
    sync.sync(scene, camera);

    assert.equal(sync.spriteCount, 0, "nothing left for the three.js pass");
    assert.deepEqual(calls, ["addTexture 2x1"], "the texture is uploaded once, not every frame");
    const [texture, x, y, z, sx, sy, cx, cy, , , , , a, flags] = sprites[20];
    assert.deepEqual([texture, x, y, z, sx, sy, cx, cy, a], [10, 1, 2, 3, 4, 5, 0.5, 0.5, 0.5]);
    assert.ok(flags & SpriteFlag.DepthTest && !(flags & SpriteFlag.SizeAttenuation));

    map.needsUpdate = true; // a relabelled canvas
    sync.sync(scene, camera);
    assert.equal(calls.at(-1), "updateTexture 10");

    scene.remove(sprite);
    sync.sync(scene, camera);
    assert.deepEqual(calls.slice(-2), ["removeSprite 20", "removeTexture 10"]);
});

test("a renderer that cannot draw sprites hands them back to the three.js pass, with the reason", () => {
    const {module, renderer} = fakeModule();
    Object.assign(renderer, {
        addSprite: () => { throw new Error("no sprite pass"); },
        removeSprite: () => {}, removeTexture: () => {},
    });
    const sprite = new THREE.Sprite(new THREE.SpriteMaterial());
    const {scene, camera} = cameraAndScene(sprite);
    const sync = new SceneSync(module, renderer, () => null);
    sync.nativeSprites = true;
    sync.sync(scene, camera);
    assert.equal(sync.nativeSprites, false);
    assert.equal(sync.nativeSpritesError, "no sprite pass");
    assert.equal(sync.spriteCount, 1);
    assert.ok(sprite.layers.isEnabled(SPRITE_LAYER));
});

test("an image lying in the world is a renderer quad: its texture uploaded once per version, its first row at the rectangle's first corner", async () => {
    const {createThreeImageLayer} = await import("@/viewport/api/threeImages");
    const {module, renderer} = fakeModule();
    const calls: string[] = [];
    let quad: {texture: number; matrix: number[]; alpha: number; flags: number} | null = null;
    Object.assign(renderer, {
        addPlainTexture: (p: number, w: number, h: number) => (calls.push(`addPlainTexture ${w}x${h} ${[...module.HEAPU8.subarray(p, p + 4)]}`), 10),
        updateTexture: (t: number, _p: number, w: number, h: number) => calls.push(`updateTexture ${t} ${w}x${h}`),
        removeTexture: (t: number) => calls.push(`removeTexture ${t}`),
        addQuad: () => 30,
        setQuad: (_id: number, texture: number, matrix: number, _r: number, _g: number, _b: number, alpha: number, flags: number) => {
            quad = {texture, matrix: [...module.HEAPF32.subarray(matrix >> 2, (matrix >> 2) + 16)], alpha, flags};
        },
        removeQuad: (q: number) => calls.push(`removeQuad ${q}`),
    });
    const root = new THREE.Group();
    root.position.set(100, 0, 0);
    const images = createThreeImageLayer(() => root, "test");
    const handle = images.add({origin: [1, 2, 0], u: [4, 0, 0], v: [0, 2, 0], width: 2, height: 1, pixels: Uint8Array.from([9, 8, 7, 6, 5, 4, 3, 2]), nearest: true, opacity: 0.5});
    const {scene, camera} = cameraAndScene(root);
    const sync = new SceneSync(module, renderer);
    sync.sync(scene, camera);
    sync.sync(scene, camera);
    assert.deepEqual(calls, ["addPlainTexture 2x1 9,8,7,6"], "the pixels as they are, once");
    const drawn = quad!;
    assert.equal(drawn.texture, 10);
    assert.equal(drawn.alpha, 0.5);
    assert.ok(drawn.flags & InstanceFlag.Nearest && drawn.flags & InstanceFlag.DepthOffset);
    // The square's upper-left corner (where the renderer has a texture's first pixel) is the origin,
    // where the scene has the mesh.
    const at = (x: number, y: number) => [0, 1, 2].map((r) => drawn.matrix[r] * x + drawn.matrix[4 + r] * y + drawn.matrix[12 + r]);
    assert.deepEqual(at(-0.5, 0.5), [101, 2, 0]);
    assert.deepEqual(at(0.5, -0.5), [105, 4, 0]);

    images.setPixels(handle, new Uint8Array(8));
    sync.sync(scene, camera);
    assert.equal(calls.at(-1), "updateTexture 10 2x1", "new pixels go into the texture that is there");
    images.remove(handle);
    sync.sync(scene, camera);
    assert.deepEqual(calls.slice(-2).sort(), ["removeQuad 30", "removeTexture 10"]);
});

test("the lights are the appearance settings', set when they change and not per frame", () => {
    const {module, renderer, rec} = fakeModule();
    const {scene, camera} = cameraAndScene(batched());
    const sync = new SceneSync(module, renderer);
    sync.sync(scene, camera);
    sync.sync(scene, camera);
    assert.deepEqual(rec.lighting, [[Math.PI / 4, 0.7]], "the default brightness, 0.5");
    useAppearanceStore.getState().setBrightness(2);
    assert.deepEqual(rec.lighting.at(-1), [Math.PI, 2.8]);
    useAppearanceStore.getState().reset();
    sync.dispose();
    useAppearanceStore.getState().setBrightness(0.5);
    assert.equal(rec.lighting.length, 3, "disposed: no longer following");
    useAppearanceStore.getState().reset();
});

test("a painted FEA result is mirrored unlit, as three.js draws it; shaded results are lit", () => {
    const {module, renderer, rec} = fakeModule();
    const mesh = batched();
    ensureResultLook(mesh);
    const {scene, camera} = cameraAndScene(mesh);
    const sync = new SceneSync(module, renderer);
    sync.sync(scene, camera);
    const flags = () => [...rec.flags.values()][0];
    const look = () => [...rec.looks.values()][0];
    useAppearanceStore.getState().setShadeResults(false);
    sync.sync(scene, camera);
    assert.equal(flags() & InstanceFlag.Unlit, 0, "unpainted: lit");
    assert.equal(look().specular, true, "unpainted: the model's matte material");
    mesh.geometry.setAttribute("color", new THREE.BufferAttribute(new Float32Array(12 * 3).fill(0.5), 3));
    (mesh.originalMaterial as THREE.MeshStandardMaterial).vertexColors = true;
    sync.sync(scene, camera);
    assert.ok(flags() & InstanceFlag.Unlit);
    assert.ok(flags() & InstanceFlag.VertexColors);
    useAppearanceStore.getState().setShadeResults(true);
    sync.sync(scene, camera);
    assert.equal(flags() & InstanceFlag.Unlit, 0);
    // Shaded: the diffuse light alone (a highlight greys a colour), at most the colour itself.
    assert.equal(look().specular, false);
    assert.deepEqual(look().rgb, [1, 1, 1]);
    useAppearanceStore.getState().setBrightness(2);
    sync.sync(scene, camera);
    const k = Math.PI / (2 * (Math.PI / 2 + 1.4));
    look().rgb.forEach((c) => assert.ok(Math.abs(c - k) < 1e-6, `over-bright lights scaled down: ${c}`));
    useAppearanceStore.getState().reset();
});

test("colours the user gave objects reach the renderer through the mesh's colour attribute", () => {
    const {module, renderer, rec} = fakeModule();
    const mesh = batched();
    const {scene, camera} = cameraAndScene(mesh);
    const sync = new SceneSync(module, renderer);
    sync.sync(scene, camera);
    const uploads = rec.geometries.size;
    mesh.setUserColors(["a"], 0xff0000);
    sync.sync(scene, camera);
    assert.equal(rec.colorUpdates, 1, "one colour upload");
    assert.equal(rec.geometries.size, uploads, "no geometry");
    assert.ok([...rec.flags.values()][0] & InstanceFlag.VertexColors);
});

test("an orthographic view reaches the renderer: its projection, the flag, and constant-size sprites sized for it", () => {
    const {module, renderer} = fakeModule();
    const cameras: boolean[] = [];
    const sprites: Record<number, number[]> = {};
    let nextSprite = 20;
    Object.assign(renderer, {
        setCamera: (_v: number, _p: number, orthographic: boolean) => cameras.push(orthographic),
        addTexture: () => 10,
        updateTexture: () => {},
        removeTexture: () => {},
        addSprite: () => nextSprite++,
        setSprite: (id: number, ...rest: number[]) => (sprites[id] = rest),
        removeSprite: () => {},
    });
    const map = new THREE.Texture({width: 2, height: 1} as unknown as HTMLImageElement);
    const label = new THREE.Sprite(new THREE.SpriteMaterial({map, sizeAttenuation: false}));
    label.scale.set(0.1, 0.05, 1);
    const {scene, camera} = cameraAndScene(label);
    camera.position.set(0, 0, 10);
    camera.lookAt(0, 0, 0);
    camera.updateMatrixWorld();
    let isOrtho = false;
    const release = bindOrthographic(scene, camera, () => new THREE.Vector3(), () => isOrtho);
    const sync = new SceneSync(module, renderer, () => ({data: new Uint8Array(8), width: 2, height: 1}));
    sync.nativeSprites = true;
    try {
        sync.sync(scene, camera);
        assert.deepEqual(sprites[20].slice(4, 6), [0.1, 0.05], "perspective: the renderer scales it by its depth");
        isOrtho = true;
        camera.updateProjectionMatrix();
        sync.sync(scene, camera);
        // adacpp's sprite shader, as three.js', scales a constant-size sprite by its depth only under a
        // perspective matrix: here it is handed the size three.js draws it at (scale * distance).
        const [sx, sy] = sprites[20].slice(4, 6);
        assert.ok(Math.abs(sx - 1) < 1e-6 && Math.abs(sy - 0.5) < 1e-6, `${sx}, ${sy}`);
        isOrtho = false;
        camera.updateProjectionMatrix();
        sync.sync(scene, camera);
        assert.deepEqual(sprites[20].slice(4, 6).map((v) => Math.round(v * 1e6) / 1e6), [0.1, 0.05], "and back");
        assert.deepEqual(cameras, [false, true, false], "the renderer is told which projection it draws");
    } finally {
        release();
    }
});
