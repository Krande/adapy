// Topology Output's "Transparent" view on CustomBatchedMesh -- the 4th material slot
// (translucent, in the mesh's own colour), which ranges route to it, picking-only exclusion
// (`setPickExcluded`/`getPickHiddenRanges`), and that a hidden range still looks hidden even
// while this is on.

import assert from "node:assert/strict";
import {test} from "node:test";
import * as THREE from "three";

import {CustomBatchedMesh} from "@/utils/mesh_select/CustomBatchedMesh";

/** Two unit triangles side by side in z = 0, ranges `r0` (x 0..1) and `r1` (x 1..2). */
function mesh(): CustomBatchedMesh {
    const pos = new Float32Array([0, 0, 0, 1, 0, 0, 1, 1, 0, 1, 0, 0, 2, 0, 0, 2, 1, 0]);
    const g = new THREE.BufferGeometry();
    g.setAttribute("position", new THREE.BufferAttribute(pos, 3));
    g.setIndex(new THREE.BufferAttribute(Uint32Array.from({length: 6}, (_, i) => i), 1));
    const ranges = new Map<string, [number, number]>([["r0", [0, 3]], ["r1", [3, 3]]]);
    const mat = new THREE.MeshStandardMaterial({color: 0x336699, side: THREE.DoubleSide});
    const m = new CustomBatchedMesh(g, mat, ranges, "m", true, null);
    m.updateMatrixWorld(true);
    return m;
}

/** The material index `CustomBatchedMesh` routed range `id` to, by walking its geometry groups
 *  (mirroring what the real renderer and the raycaster both read). */
function slotOf(m: CustomBatchedMesh, id: string): number | undefined {
    const [start] = m.drawRanges.get(id)!;
    for (const g of m.geometry.groups) {
        if (start >= g.start && start < g.start + g.count) return g.materialIndex;
    }
    return undefined;
}

test("off by default: both ranges on slot 0, no 4th material in play", () => {
    const m = mesh();
    assert.equal(slotOf(m, "r0"), 0);
    assert.equal(slotOf(m, "r1"), 0);
    assert.equal(m.isRangeTransparentView("r0"), false);
});

test("setTransparentView(ids) routes named ranges to slot 3, leaves the rest on slot 0", () => {
    const m = mesh();
    m.setTransparentView(new Set(["r0"]));
    assert.equal(slotOf(m, "r0"), 3);
    assert.equal(slotOf(m, "r1"), 0);
    assert.equal(m.isRangeTransparentView("r0"), true);
    assert.equal(m.isRangeTransparentView("r1"), false);
});

test("the slot-3 material is translucent, in the mesh's own colour, depth-write off", () => {
    const m = mesh();
    m.setTransparentView(new Set(["r0", "r1"]));
    const mats = m.material as THREE.MeshStandardMaterial[];
    const t = mats[3];
    assert.equal(t.transparent, true);
    assert.equal(t.opacity, CustomBatchedMesh.TRANSPARENT_VIEW_OPACITY);
    assert.equal(t.depthWrite, false);
    assert.equal(t.side, THREE.DoubleSide);
    assert.equal(t.color.getHex(), 0x336699, "the object's OWN colour, not a fixed ghost grey");
    // slot 0 (the real material) is untouched: still opaque.
    assert.equal(mats[0].transparent, false);
});

test("setTransparentView(null) turns it off; an empty Set is 'on, nothing to make translucent'", () => {
    const m = mesh();
    m.setTransparentView(new Set(["r0"]));
    m.setTransparentView(null);
    assert.equal(slotOf(m, "r0"), 0);
    assert.equal(m.isRangeTransparentView("r0"), false);

    m.setTransparentView(new Set());
    assert.equal(slotOf(m, "r0"), 0, "on, but nothing named -- still slot 0");
    assert.equal(m.isRangeTransparentView("r0"), false);
});

test("a HIDDEN range still looks hidden even while Transparent view names it too", () => {
    const m = mesh();
    m.setTransparentView(new Set(["r0", "r1"]));
    m.hideBatchDrawRange(["r0"]);
    assert.equal(slotOf(m, "r0"), 2, "hidden wins over transparent");
    assert.equal(slotOf(m, "r1"), 3);
});

test("isFaceIndexTransparent answers by geometry group, the way a raycast hit's faceIndex needs", () => {
    const m = mesh();
    m.setTransparentView(new Set(["r0"]));
    // r0 is index positions 0..3 -> faces 0; r1 is 3..6 -> face 1.
    assert.equal(m.isFaceIndexTransparent(0), true);
    assert.equal(m.isFaceIndexTransparent(1), false);
    m.setTransparentView(null);
    assert.equal(m.isFaceIndexTransparent(0), false, "off: nothing is transparent any more");
});

test("getPickHiddenRanges: the real hidden set alone until a transient pick-exclusion is set", () => {
    const m = mesh();
    assert.deepEqual([...m.getPickHiddenRanges()], []);
    m.hideBatchDrawRange(["r0"]);
    assert.deepEqual([...m.getPickHiddenRanges()].sort(), ["r0"]);

    m.setPickExcluded(new Set(["r1"]));
    assert.deepEqual([...m.getPickHiddenRanges()].sort(), ["r0", "r1"], "real hidden + the transient exclusion");
    // The REAL hidden/visible state (what updateGroups/the renderer reads) is untouched by it.
    assert.deepEqual([...m.getHiddenRanges()].sort(), ["r0"]);

    m.setPickExcluded(null);
    assert.deepEqual([...m.getPickHiddenRanges()].sort(), ["r0"], "cleared: back to the real hidden set alone");
});

test("setPickExcluded bumps hiddenChangeCounter so GpuMeshPicker's cheap early-out does not skip the resync", () => {
    const m = mesh();
    const before = m.hiddenChangeCounter;
    m.setPickExcluded(new Set(["r0"]));
    assert.ok(m.hiddenChangeCounter > before);
    const mid = m.hiddenChangeCounter;
    m.setPickExcluded(null);
    assert.ok(m.hiddenChangeCounter > mid, "clearing it again also counts as a change");
});

test("setTransparentView(ids, opacity) applies custom opacity and bumps renderStateVersion", () => {
    const m = mesh();
    const v0 = m.renderStateVersion;
    m.setTransparentView(new Set(["r0", "r1"]), 0.55);
    assert.ok(m.renderStateVersion > v0);
    assert.equal(m.getTransparentViewOpacity(), 0.55);
    const mats = m.material as THREE.MeshStandardMaterial[];
    assert.ok(Math.abs(mats[3].opacity - 0.55) < 1e-6);
    m.setTransparentView(new Set(["r0", "r1"]), 0.2);
    assert.ok(Math.abs(mats[3].opacity - 0.2) < 1e-6);
});

test("dispose() frees the 4th material without throwing", () => {
    const m = mesh();
    m.setTransparentView(new Set(["r0"]));
    assert.doesNotThrow(() => m.dispose());
});
