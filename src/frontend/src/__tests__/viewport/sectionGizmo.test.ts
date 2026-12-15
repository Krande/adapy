// The section plane's visual and 3D drag handle on the three.js-free WebGPU viewport:
// plane fitting, the handle's solids, their drawing order and size on screen, axis colours, and pointer drag/hover lifecycle.
import {test} from "node:test";
import assert from "node:assert/strict";

import {useSectionStore} from "@/state/sectionStore";
import {InstanceFlag, NO_TEXTURE} from "@/viewport/adacpp/types";
import type {ResultMeshData} from "@/viewport/api/resultLayer";
import {
    bindSectionGizmo,
    buildGizmoHandle,
    dragAlongArrow,
    gizmoAxisColors,
    gizmoGeometry,
    gizmoHandleMatrix,
    nearestPlaneBorder,
    handleDrawOrder,
    handleView,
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

test("the handle stands on the plane, at the model's centre moved onto it, along the normal", () => {
    // The plane x = 1: normal (1, 0, 0), constant -1.
    const g = gizmoGeometry({normal: [1, 0, 0], constant: -1}, BOX);
    assert.deepEqual(g.base.map((v) => +v.toFixed(6)), [1, 1, 0.5]);
    const m = gizmoHandleMatrix(g, 0.01);
    assert.deepEqual(transformPoint(m, 0, 0, 0).map((v) => +v.toFixed(6)), [1, 1, 0.5]);
    assert.deepEqual(transformPoint(m, 0, 0, 100).map((v) => +v.toFixed(6)), [2, 1, 0.5], "100 px at 0.01 a pixel");
});

test("the border lies in the plane and encloses the model's box", () => {
    const g = gizmoGeometry({normal: [0, 0, 1], constant: -0.25}, BOX);
    const corners = [[-0.5, -0.5], [0.5, -0.5], [0.5, 0.5], [-0.5, 0.5]].map(([x, y]) => transformPoint(g.planeMatrix, x, y, 0));
    for (const c of corners) close(c[2], 0.25);
    const xs = corners.map((c) => c[0]), ys = corners.map((c) => c[1]);
    assert.ok(Math.min(...xs) < 0 && Math.max(...xs) > 4, "wider than the box in X");
    assert.ok(Math.min(...ys) < 0 && Math.max(...ys) > 2, "wider than the box in Y");
    assert.ok(Math.min(g.halfU, g.halfV) < 1.5, "fitted to the box, not a square around its diagonal");
});
test("a drag moves the plane by its share along the arrow on screen", () => {
    const base = {x: 100, y: 100}, tip = {x: 200, y: 100}; // the arrow is 100 px long, and 2 long in the world
    close(dragAlongArrow(50, 0, base, tip, 2), 1);
    close(dragAlongArrow(-25, 0, base, tip, 2), -0.5);
    close(dragAlongArrow(0, 80, base, tip, 2), 0);
    close(dragAlongArrow(10, 10, base, base, 2), 0); // seen end-on: nothing to drag along
});

test("every part of the handle is a closed convex solid facing outwards, in a span of the axis of its own", () => {
    const parts = buildGizmoHandle(16);
    for (const [k, part] of parts.entries()) {
        if (k) close(part.z0, parts[k - 1].z1);
        assert.ok(part.z1 > part.z0);
        for (const {positions: p, normals, indices} of [part.mesh, part.halo]) {
            const at = (i: number) => [p[i * 3], p[i * 3 + 1], p[i * 3 + 2]];
            let volume = 0;
            for (let i = 0; i < indices.length; i += 3) {
                const [a, b, c] = [at(indices[i]), at(indices[i + 1]), at(indices[i + 2])];
                const e = b.map((v, j) => v - a[j]), f = c.map((v, j) => v - a[j]);
                const n = [e[1] * f[2] - e[2] * f[1], e[2] * f[0] - e[0] * f[2], e[0] * f[1] - e[1] * f[0]];
                const l = Math.hypot(...n);
                assert.ok(l > 1e-9, "no empty triangle");
                volume += (a[0] * n[0] + a[1] * n[1] + a[2] * n[2]) / 6;
                // Convex and wound outwards: no vertex is in front of any face, so a culled part cannot overdraw itself.
                for (let v = 0; v < p.length / 3; v++) {
                    const d = at(v).reduce((s, x, j) => s + (x - a[j]) * n[j], 0) / l;
                    assert.ok(d < 1e-4, `part ${k}: vertex ${v} is ${d} in front of a face`);
                }
                const s = indices[i] * 3;
                assert.ok(normals[s] * n[0] + normals[s + 1] * n[1] + normals[s + 2] * n[2] > 0, "the normal faces out");
            }
            assert.ok(volume > 0);
        }
    }
    close(parts[0].z0, -parts[parts.length - 1].z1); // the same both ways along the normal
});

test("the parts are drawn back to front from wherever the eye is along the axis", () => {
    const parts = buildGizmoHandle(16);
    assert.deepEqual(handleDrawOrder(parts, Infinity), [0, 1, 2, 3, 4], "from in front of the +normal tip");
    assert.deepEqual(handleDrawOrder(parts, -Infinity), [4, 3, 2, 1, 0], "from behind");
    assert.deepEqual(handleDrawOrder(parts, 0), [2, 3, 4, 3, 2], "level with the hub");
    assert.deepEqual(handleDrawOrder(parts, 20), [1, 2, 3, 4, 3], "level with the +normal shaft");
});

test("the handle keeps its size on screen, in perspective and orthographic views", () => {
    // Looking along -z from (0, 0, d), 800 px tall.
    const view = (d: number) => [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, -d, 1];
    const perspective = [1, 0, 0, 0, 0, 2, 0, 0, 0, 0, 0, -1, 0, 0, 0.1, 0];
    const orthographic = [1, 0, 0, 0, 0, 0.5, 0, 0, 0, 0, 0.01, 0, 0, 0, 0, 1];
    const near = handleView({view: view(10), proj: perspective, height: 800}, [0, 0, 0], [0, 0, 1])!;
    const far = handleView({view: view(40), proj: perspective, height: 800}, [0, 0, 0], [0, 0, 1])!;
    close(near.scale, 10 / 800);
    close(far.scale, 4 * near.scale);
    close(near.eyeZ * near.scale, 10);
    close(handleView({view: view(10), proj: perspective, height: 800}, [0, 0, 0], [0, 0, -1])!.eyeZ * near.scale, -10);
    const ortho = handleView({view: view(10), proj: orthographic, height: 800}, [0, 0, 0], [0, 0, 1])!;
    close(ortho.scale, 4 / 800);
    assert.equal(ortho.eyeZ, Infinity);
    assert.equal(handleView({view: view(-10), proj: perspective, height: 800}, [0, 0, 0], [0, 0, 1]), null, "behind the camera");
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

test("bindSectionGizmo draws the fill, the border and the handle, re-sorts it as the camera moves, and cleans up", () => {
    useSectionStore.getState().clearAll();
    useSectionStore.getState().setGizmoVisible(true);

    let nextQuad = 1;
    const quads = new Map<number, {texture: number; opacity: number; flags: number; color: readonly [number, number, number]}>();
    const layers: Array<{data: ResultMeshData; visible: boolean; removed: boolean; order: number; matrix: Float32Array | null; color: readonly [number, number, number] | null}> = [];
    const onLoaded = new Set<() => void>();
    const onBeforeDraw = new Set<() => void>();
    let side = 1; // which side of the plane z = const the camera looks from

    const fakeScene = {
        sceneEpoch: 1,
        modelBounds: BOX,
        drawsQuads: true,
        elements: null,
        onLoaded,
        onBeforeDraw,
        screenProjection: () => ({
            view: new Float32Array([side, 0, 0, 0, 0, 1, 0, 0, 0, 0, side, 0, 0, 0, -10, 1]),
            proj: new Float32Array([1, 0, 0, 0, 0, 2, 0, 0, 0, 0, 0, -1, 0, 0, 0.1, 0]),
            width: 800, height: 800,
        }),
        dragInterceptor: null,
        addQuad: () => nextQuad++,
        setQuad: (q: number, texture: number, _m: ArrayLike<number>, opacity: number, flags: number, color: readonly [number, number, number] = [1, 1, 1]) => {
            quads.set(q, {texture, opacity, flags, color});
        },
        removeQuad: (q: number) => {
            quads.delete(q);
        },
        createResultLayer: (data: ResultMeshData) => {
            const entry = {data, visible: true, removed: false, order: data.overlay?.renderOrder ?? 0, matrix: null as Float32Array | null, color: data.color ?? null};
            layers.push(entry);
            return {
                setMatrix: (m: ArrayLike<number> | null) => { entry.matrix = m ? Float32Array.from(m) : null; },
                setColor: (c: readonly [number, number, number] | null) => { entry.color = c; },
                setOpacity: () => {},
                setRenderOrder: (o: number) => { entry.order = o; },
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
    assert.ok(q.opacity > 0.02 && q.opacity < 0.2, "translucent fill opacity");
    assert.equal(q.flags & InstanceFlag.DepthOffset, InstanceFlag.DepthOffset, "depth-offset so it does not z-fight caps");

    const aliveLayers = layers.filter((l) => !l.removed);
    assert.equal(aliveLayers.length, 11, "the border, five parts and their outlines");
    assert.ok(!aliveLayers.find((l) => l.data.topology === "lines")!.data.overlay?.onTop, "the model hides the border");
    const onTop = aliveLayers.filter((l) => l.data.overlay?.onTop);
    assert.equal(onTop.length, 10);
    assert.ok(onTop.every((l) => l.data.overlay?.frontOnly), "drawn with no depth test, so its far sides must be culled");
    const parts = onTop.filter((l) => l.data.overlay?.lit), halos = onTop.filter((l) => !l.data.overlay?.lit);
    const order = () => parts.map((l) => l.order);
    assert.ok(Math.max(...halos.map((l) => l.order)) < Math.min(...order()), "the outline is under every part");
    const from = order();
    side = -1;
    for (const listener of onBeforeDraw) listener();
    assert.deepEqual(order(), [...from].reverse(), "seen from the other side the parts are drawn the other way round");
    // Hiding the gizmo removes plane visuals and handle.
    useSectionStore.getState().setGizmoVisible(false);
    assert.equal(quads.size, 0, "fill quad removed when gizmo hidden");
    assert.equal(layers.filter((l) => !l.removed).length, 0, "layers removed when gizmo hidden");

    // Showing again restores them, and cleanup releases everything.
    useSectionStore.getState().setGizmoVisible(true);
    assert.equal(quads.size, 1);
    cleanup();
    assert.equal(onBeforeDraw.size, 0);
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

test("a click picks the plane whose border is nearest, within reach, and skips sides behind the camera", () => {
    const square = (x: number, y: number, s: number) => [{x, y}, {x: x + s, y}, {x: x + s, y: y + s}, {x, y: y + s}];
    const planes = [
        {id: "a", corners: square(0, 0, 100)},
        {id: "b", corners: square(50, 50, 100)},
    ];
    assert.equal(nearestPlaneBorder({x: 100, y: 20}, planes, 10), "a");
    assert.equal(nearestPlaneBorder({x: 148, y: 120}, planes, 10), "b");
    // Inside both, far from any border: nothing.
    assert.equal(nearestPlaneBorder({x: 75, y: 75}, planes, 10), null);
    // A corner behind the camera leaves out its two sides.
    const behind = [{id: "c", corners: [null, {x: 100, y: 0}, {x: 100, y: 100}, {x: 0, y: 100}]}];
    assert.equal(nearestPlaneBorder({x: 50, y: 2}, behind, 10), null);
    assert.equal(nearestPlaneBorder({x: 99, y: 50}, behind, 10), "c");
});

test("turning a plane on gives it the gizmo; turning the active one off or removing it hands it to the newest plane still on", () => {
    const s = useSectionStore;
    s.getState().clearAll();
    try {
        s.getState().addPlane("x");
        s.getState().addPlane("y");
        const [x, y] = s.getState().planes.map((p) => p.id);
        assert.equal(s.getState().activeId, y);
        s.getState().toggle(y);
        assert.equal(s.getState().activeId, x);
        s.getState().toggle(y);
        assert.equal(s.getState().activeId, y);
        s.getState().setActive(x);
        s.getState().toggle(y);
        assert.equal(s.getState().activeId, x, "turning another plane off leaves the gizmo where it is");
        s.getState().toggle(y);
        s.getState().removePlane(y);
        assert.equal(s.getState().activeId, x);
        s.getState().toggle(x);
        assert.equal(s.getState().activeId, null);
    } finally {
        s.getState().clearAll();
    }
});