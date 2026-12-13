// The section plane's visual and 3D drag handle on the three.js-free WebGPU viewport:
// plane fitting, matrices, 3D handle mesh geometry, axis colours, translucent plane fill,
// and pointer drag/hover lifecycle.
import {test} from "node:test";
import assert from "node:assert/strict";

import {useSectionStore} from "@/state/sectionStore";
import {InstanceFlag, NO_TEXTURE} from "@/viewport/adacpp/types";
import type {ResultMeshData} from "@/viewport/api/resultLayer";
import {
    bindSectionGizmo,
    buildGizmoHandleMesh,
    dragAlongArrow,
    gizmoAxisColors,
    gizmoGeometry,
} from "@/viewport/native/sectionGizmo";
import type {NativeScene} from "@/viewport/native/nativeScene";

const BOX = [0, 0, 0, 4, 2, 1];
const close = (a: number, b: number, eps = 1e-5) => assert.ok(Math.abs(a - b) < eps, `${a} != ${b}`);

function transformPoint(m: Float32Array, x: number, y: number, z: number): [number, number, number] {
    return [
        m[0] * x + m[4] * y + m[8] * z + m[12],
        m[1] * x + m[5] * y + m[9] * z + m[13],
        m[2] * x + m[6] * y + m[10] * z + m[14],
    ];
}

test("the arrow starts on the plane, at the model's centre moved onto it, and points along the normal", () => {
    // The plane x = 1: normal (1, 0, 0), constant -1.
    const g = gizmoGeometry({normal: [1, 0, 0], constant: -1}, BOX);
    assert.deepEqual(g.base.map((v) => +v.toFixed(6)), [1, 1, 0.5]);
    close(g.tip[0] - g.base[0], g.length);
    close(g.tip[1], g.base[1]);
    close(g.tip[2], g.base[2]);
    assert.ok(g.length > 0);
});

test("the outline and brackets lie in the plane, tightly enclose the model's box, and match planeMatrix", () => {
    const g = gizmoGeometry({normal: [0, 0, 1], constant: -0.25}, BOX);
    assert.equal(g.outline.length, 4 * 2 * 3, "four border segments");
    assert.equal(g.brackets.length, 8 * 2 * 3, "eight corner bracket segments");
    for (let i = 0; i < g.outline.length; i += 3) close(g.outline[i + 2], 0.25);
    for (let i = 0; i < g.brackets.length; i += 3) close(g.brackets[i + 2], 0.25);
    const xs = [...g.outline].filter((_, i) => i % 3 === 0);
    const ys = [...g.outline].filter((_, i) => i % 3 === 1);
    assert.ok(Math.min(...xs) < 0 && Math.max(...xs) > 4, "wider than the box in X");
    assert.ok(Math.min(...ys) < 0 && Math.max(...ys) > 2, "wider than the box in Y");
    // Fitted to the elongated box's aspect ratio rather than an oversized square.
    assert.ok(g.halfU > g.halfV || g.halfV > g.halfU, "tracks box aspect ratio");
    assert.ok(Math.min(g.halfU, g.halfV) < 1.5, "tighter than old 0.6 * diagonal (~2.75)");

    // planeMatrix maps unit square corners [-0.5, 0.5]^2 x {0} onto the plane z = 0.25.
    for (const [sx, sy] of [[-0.5, -0.5], [0.5, -0.5], [0.5, 0.5], [-0.5, 0.5]]) {
        const p = transformPoint(g.planeMatrix, sx, sy, 0);
        close(p[2], 0.25);
    }
    // handleMatrix maps (0,0,0) -> base and (0,0,1) -> tip.
    const h0 = transformPoint(g.handleMatrix, 0, 0, 0);
    const h1 = transformPoint(g.handleMatrix, 0, 0, 1);
    for (let k = 0; k < 3; k++) {
        close(h0[k], g.base[k]);
        close(h1[k], g.tip[k]);
    }
});

test("a drag moves the plane by its share along the arrow on screen", () => {
    const base = {x: 100, y: 100}, tip = {x: 200, y: 100}; // the arrow is 100 px long, and 2 long in the world
    close(dragAlongArrow(50, 0, base, tip, 2), 1);
    close(dragAlongArrow(-25, 0, base, tip, 2), -0.5);
    close(dragAlongArrow(0, 80, base, tip, 2), 0);
    close(dragAlongArrow(10, 10, base, base, 2), 0); // seen end-on: nothing to drag along
});

test("buildGizmoHandleMesh produces valid lit 3D arrow and base collar with unit normals", () => {
    const {arrow, collar} = buildGizmoHandleMesh(16);
    for (const [name, mesh] of [["arrow", arrow], ["collar", collar]] as const) {
        const vCount = mesh.positions.length / 3;
        assert.ok(vCount > 20, `${name} has vertices`);
        assert.equal(mesh.normals.length, mesh.positions.length, `${name} normals match positions`);
        assert.ok(mesh.indices.length > 0 && mesh.indices.length % 3 === 0, `${name} has triangle indices`);
        for (let i = 0; i < vCount; i++) {
            const nx = mesh.normals[i * 3], ny = mesh.normals[i * 3 + 1], nz = mesh.normals[i * 3 + 2];
            close(Math.hypot(nx, ny, nz), 1, 1e-4);
        }
        for (let i = 0; i < mesh.indices.length; i += 3) {
            const a = mesh.indices[i], b = mesh.indices[i + 1], c = mesh.indices[i + 2];
            assert.ok(a < vCount && b < vCount && c < vCount, `${name} index in range`);
            assert.ok(a !== b && b !== c && a !== c, `${name} non-degenerate triangle`);
        }
    }
    let minZ = Infinity, maxZ = -Infinity;
    for (let i = 2; i < arrow.positions.length; i += 3) {
        minZ = Math.min(minZ, arrow.positions[i]);
        maxZ = Math.max(maxZ, arrow.positions[i]);
    }
    assert.ok(minZ < 0, "arrow includes rear anchor nub");
    close(maxZ, 1, 1e-5);
});

test("gizmoAxisColors distinguishes X, Y, Z, and oblique planes", () => {
    const x = gizmoAxisColors([1, 0, 0]).idle;
    const y = gizmoAxisColors([0, 1, 0]).idle;
    const z = gizmoAxisColors([0, 0, 1]).idle;
    const o = gizmoAxisColors([1, 1, 0]).idle;
    assert.ok(x[0] > x[1] && x[0] > x[2], "X is red");
    assert.ok(y[1] > y[0] && y[1] > y[2], "Y is green");
    assert.ok(z[2] > z[0] && z[2] > z[1], "Z is blue");
    assert.ok(o[1] > o[0] && o[2] > o[0], "oblique is cyan");
});

test("bindSectionGizmo renders translucent plane fill quad, CAD border/brackets, and 3D handle, and cleans up", () => {
    useSectionStore.getState().clearAll();
    useSectionStore.getState().setGizmoVisible(true);

    let nextQuad = 1;
    const quads = new Map<number, {texture: number; opacity: number; flags: number; color: readonly [number, number, number]}>();
    const layers: Array<{data: ResultMeshData; visible: boolean; removed: boolean; matrix: Float32Array | null; color: readonly [number, number, number] | null}> = [];
    const onLoaded = new Set<() => void>();

    const fakeScene = {
        sceneEpoch: 1,
        modelBounds: BOX,
        drawsQuads: true,
        elements: null,
        onLoaded,
        dragInterceptor: null,
        addQuad: () => nextQuad++,
        setQuad: (q: number, texture: number, _m: ArrayLike<number>, opacity: number, flags: number, color: readonly [number, number, number] = [1, 1, 1]) => {
            quads.set(q, {texture, opacity, flags, color});
        },
        removeQuad: (q: number) => {
            quads.delete(q);
        },
        createResultLayer: (data: ResultMeshData) => {
            const entry = {data, visible: true, removed: false, matrix: null as Float32Array | null, color: data.color ?? null};
            layers.push(entry);
            return {
                setMatrix: (m: ArrayLike<number> | null) => { entry.matrix = m ? Float32Array.from(m) : null; },
                setColor: (c: readonly [number, number, number] | null) => { entry.color = c; },
                setOpacity: () => {},
                setVisible: (v: boolean) => { entry.visible = v; },
                remove: () => { entry.removed = true; },
            };
        },
        worldToClient: (p: readonly [number, number, number]) => ({x: 200 + p[0] * 50, y: 200 - p[1] * 50}),
    } as unknown as NativeScene;

    const cleanup = bindSectionGizmo(fakeScene);
    assert.equal(quads.size, 0, "no planes yet");

    useSectionStore.getState().addPlane("z");
    assert.equal(quads.size, 1, "translucent fill quad created for the active plane");
    const q = [...quads.values()][0];
    assert.equal(q.texture, NO_TEXTURE, "untextured solid-tint quad");
    assert.ok(q.opacity > 0.05 && q.opacity < 0.4, "translucent fill opacity");
    assert.equal(q.flags & InstanceFlag.DepthOffset, InstanceFlag.DepthOffset, "depth-offset so it does not z-fight caps");

    const aliveLayers = layers.filter((l) => !l.removed);
    assert.equal(aliveLayers.length, 4, "border lines + corner brackets + 3D arrow + 3D collar");
    for (const l of aliveLayers) {
        assert.ok((l.data.indices?.length ?? 0) > 0, `${l.data.topology} layer has non-empty indices`);
    }
    const litLayers = aliveLayers.filter((l) => l.data.topology === "triangles" && l.data.overlay?.lit && l.data.overlay?.onTop);
    assert.equal(litLayers.length, 2, "lit 3D arrow and collar drawn on top");

    // Hiding the gizmo removes plane visuals and handle.
    useSectionStore.getState().setGizmoVisible(false);
    assert.equal(quads.size, 0, "fill quad removed when gizmo hidden");
    assert.equal(layers.filter((l) => !l.removed).length, 0, "layers removed when gizmo hidden");

    // Showing again restores them, and cleanup releases everything.
    useSectionStore.getState().setGizmoVisible(true);
    assert.equal(quads.size, 1);
    cleanup();
    assert.equal(quads.size, 0);
    assert.equal(layers.filter((l) => !l.removed).length, 0);
    useSectionStore.getState().clearAll();
});

test("useSectionStore defaults section cut caps to enabled with geometry colour", () => {
    const s = useSectionStore.getState();
    assert.equal(s.capsVisible, true, "section cut cap fill defaults ON");
    assert.equal(s.capUseGeometryColor, true, "geometry colour cap fill defaults ON");
    s.setCapsVisible(false);
    assert.equal(useSectionStore.getState().capsVisible, false);
    s.setCapUseGeometryColor(false);
    assert.equal(useSectionStore.getState().capUseGeometryColor, false);
    s.setCapsVisible(true);
    s.setCapUseGeometryColor(true);
});
