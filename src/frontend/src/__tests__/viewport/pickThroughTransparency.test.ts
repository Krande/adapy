// Picking through Topology Output's Transparent view: a click resolving to a Transparent-view
// range retries, excluding that range from the picker's next sync only; a hit on the retry
// (something solid behind the plate) wins, a hit on ANOTHER transparent range retries again
// (peeling a whole stack, capped), and a miss keeps the last transparent hit found -- so a plate
// with nothing behind it stays pickable. Exercised through the SAME fake-adacpp seam
// `viewport/picking.test.ts` uses, since `pickMeshThroughTransparency` only ever calls
// `pickMeshAt` -- whichever renderer answers it.

import {afterEach, test} from "node:test";
import assert from "node:assert/strict";
import * as THREE from "three";

import {CustomBatchedMesh} from "@/utils/mesh_select/CustomBatchedMesh";
import {setPickingViewport} from "@/viewport/picking";
import {pickMeshThroughTransparency} from "@/viewport/pickThroughTransparency";
import type {AdacppViewport} from "@/viewport/adacpp/adacppViewport";
import type {RawPick} from "@/viewport/adacpp/types";

function mesh(): CustomBatchedMesh {
    const g = new THREE.BufferGeometry();
    g.setAttribute("position", new THREE.BufferAttribute(new Float32Array(12 * 3), 3));
    g.setIndex(new THREE.BufferAttribute(Uint32Array.from({length: 12}, (_, i) => i), 1));
    return new CustomBatchedMesh(g, new THREE.MeshStandardMaterial(), new Map([["a", [0, 6]], ["b", [6, 6]]]), "m", true, null);
}

/** Three ranges, for a stack of more than one transparent layer: "deck1" and "deck2" (segments
 *  0, 1) over "beam" (segment 2). */
function meshThreeRanges(): CustomBatchedMesh {
    const g = new THREE.BufferGeometry();
    g.setAttribute("position", new THREE.BufferAttribute(new Float32Array(18 * 3), 3));
    g.setIndex(new THREE.BufferAttribute(Uint32Array.from({length: 18}, (_, i) => i), 1));
    return new CustomBatchedMesh(
        g,
        new THREE.MeshStandardMaterial(),
        new Map([["deck1", [0, 6]], ["deck2", [6, 6]], ["beam", [12, 6]]]),
        "m",
        true,
        null,
    );
}

const hit = (instance: number, segment: number): RawPick => ({hit: true, instance, segment, triangle: 3, world: [1, 2, 3]});

afterEach(() => setPickingViewport(null));

test("a non-transparent hit is returned as-is, with no retry", async () => {
    const m = mesh(); // Transparent view off: nothing is transparent.
    let calls = 0;
    const vp = {
        alive: true,
        pickRaw: async () => {
            calls++;
            return hit(7, 1);
        },
        entryForInstance: () => ({obj: m, segmentIds: ["a", "b"]}),
    } as unknown as AdacppViewport;
    setPickingViewport(vp);
    const r = await pickMeshThroughTransparency(10, 10);
    assert.equal(r?.rangeId, "b");
    assert.equal(calls, 1, "no retry for an ordinary hit");
});

test("a transparent hit with something solid behind it: the retry's hit wins", async () => {
    const m = mesh();
    m.setTransparentView(new Set(["b"])); // the first hit, range "b", is the plate.
    let calls = 0;
    const vp = {
        alive: true,
        pickRaw: async () => {
            calls++;
            // First call: the plate ("b", segment 1). Retry: something behind it ("a", segment 0).
            return calls === 1 ? hit(7, 1) : hit(7, 0);
        },
        entryForInstance: () => ({obj: m, segmentIds: ["a", "b"]}),
    } as unknown as AdacppViewport;
    setPickingViewport(vp);
    const r = await pickMeshThroughTransparency(10, 10);
    assert.equal(calls, 2, "one retry");
    assert.equal(r?.rangeId, "a", "the solid range behind the plate, not the plate itself");
    assert.deepEqual([...m.getPickHiddenRanges()], [], "the transient exclusion is cleared again after the retry");
});

test("two transparent decks over a beam: both are peeled, and the beam (opaque) wins", async () => {
    const m = meshThreeRanges();
    m.setTransparentView(new Set(["deck1", "deck2"]));
    let calls = 0;
    const vp = {
        alive: true,
        pickRaw: async () => {
            calls++;
            // 1st: deck1 (segment 0). 2nd (deck1 excluded): deck2 (segment 1). 3rd (both decks
            // excluded): the beam underneath (segment 2, opaque).
            return hit(7, calls - 1);
        },
        entryForInstance: () => ({obj: m, segmentIds: ["deck1", "deck2", "beam"]}),
    } as unknown as AdacppViewport;
    setPickingViewport(vp);
    const r = await pickMeshThroughTransparency(10, 10);
    assert.equal(calls, 3, "two retries: one per transparent deck");
    assert.equal(r?.rangeId, "beam", "the opaque range under both decks");
    assert.deepEqual([...m.getPickHiddenRanges()], [], "the transient exclusion (both decks) is cleared again");
});

test("two transparent decks over open air: both are peeled, the last (transparent) hit is kept", async () => {
    const m = meshThreeRanges();
    m.setTransparentView(new Set(["deck1", "deck2"]));
    let calls = 0;
    const vp = {
        alive: true,
        pickRaw: async () => {
            calls++;
            // 1st: deck1. 2nd (deck1 excluded): deck2. 3rd (both decks excluded): nothing at all.
            return calls <= 2 ? hit(7, calls - 1) : null;
        },
        entryForInstance: () => ({obj: m, segmentIds: ["deck1", "deck2", "beam"]}),
    } as unknown as AdacppViewport;
    setPickingViewport(vp);
    const r = await pickMeshThroughTransparency(10, 10);
    assert.equal(calls, 3);
    assert.equal(r?.rangeId, "deck2", "the last transparent hit found, nothing behind it");
    assert.deepEqual([...m.getPickHiddenRanges()], []);
});

test("a cap on how many transparent layers one pick peels through: it gives up rather than loop forever", async () => {
    // Ten distinct transparent ranges, each one a NEW range the retry has not excluded yet, so the
    // "same hit again" short-circuit never fires -- only the cap can stop this from retrying
    // without end.
    const rangeIds = Array.from({length: 10}, (_, i) => `r${i}`);
    const g = new THREE.BufferGeometry();
    g.setAttribute("position", new THREE.BufferAttribute(new Float32Array(rangeIds.length * 6 * 3), 3));
    g.setIndex(new THREE.BufferAttribute(Uint32Array.from({length: rangeIds.length * 6}, (_, i) => i), 1));
    const m = new CustomBatchedMesh(
        g,
        new THREE.MeshStandardMaterial(),
        new Map(rangeIds.map((id, i) => [id, [i * 6, 6]])),
        "m",
        true,
        null,
    );
    m.setTransparentView(new Set(rangeIds));
    let calls = 0;
    const vp = {
        alive: true,
        pickRaw: async () => {
            calls++;
            return hit(7, calls - 1); // r0, r1, r2, ... one new range per call.
        },
        entryForInstance: () => ({obj: m, segmentIds: rangeIds}),
    } as unknown as AdacppViewport;
    setPickingViewport(vp);
    const r = await pickMeshThroughTransparency(10, 10);
    assert.equal(calls, 9, "the initial pick plus exactly MAX_TRANSPARENT_LAYERS (8) retries");
    assert.equal(r?.rangeId, "r8", "gives up on the last (still transparent) hit found, same as a miss would");
    assert.deepEqual([...m.getPickHiddenRanges()], [], "the transient exclusion is cleared again even when the cap is hit");
});

test("a transparent hit with nothing behind it: the original (transparent) hit is kept", async () => {
    const m = mesh();
    m.setTransparentView(new Set(["b"]));
    let calls = 0;
    const vp = {
        alive: true,
        pickRaw: async () => {
            calls++;
            return calls === 1 ? hit(7, 1) : null; // the retry finds nothing at all.
        },
        entryForInstance: () => ({obj: m, segmentIds: ["a", "b"]}),
    } as unknown as AdacppViewport;
    setPickingViewport(vp);
    const r = await pickMeshThroughTransparency(10, 10);
    assert.equal(calls, 2);
    assert.equal(r?.rangeId, "b", "a transparent plate stays pickable with nothing opaque behind it");
    assert.deepEqual([...m.getPickHiddenRanges()], []);
});

test("a miss stays a miss, with no retry", async () => {
    setPickingViewport({alive: true, pickRaw: async () => null, entryForInstance: () => null} as unknown as AdacppViewport);
    assert.equal(await pickMeshThroughTransparency(0, 0), null);
});

test(
    "native-backend note: a retry whose picker does not consult setPickExcluded (adacpp's own pick " +
        "reads its own instance state, not CustomBatchedMesh) lands on the SAME transparent hit again " +
        "-- documented in pickThroughTransparency.ts as that backend's limitation, not a crash or a wrong pick",
    async () => {
        const m = mesh();
        m.setTransparentView(new Set(["b"]));
        let calls = 0;
        const vp = {
            alive: true,
            // Unaware of setPickExcluded -- always answers the same hit, exactly like the real
            // adacpp pick would (nothing here reads CustomBatchedMesh.getPickHiddenRanges()).
            pickRaw: async () => {
                calls++;
                return hit(7, 1);
            },
            entryForInstance: () => ({obj: m, segmentIds: ["a", "b"]}),
        } as unknown as AdacppViewport;
        setPickingViewport(vp);
        const r = await pickMeshThroughTransparency(10, 10);
        assert.equal(calls, 2, "the retry still happens (the wrapper cannot tell which backend is active)");
        assert.equal(r?.rangeId, "b", "lands on the plate again -- not broken, just not 'through' on this backend");
    },
);
