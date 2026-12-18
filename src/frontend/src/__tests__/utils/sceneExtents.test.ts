import assert from "node:assert/strict";
import {describe, it} from "node:test";

import {detectExtents, extentsDiff, type Box6} from "@/utils/scene/sceneExtents";

/** A small box of `size` at (x, y, z), pushed onto a flat list. */
const put = (out: number[], x: number, y: number, z: number, size = 1): void => {
    out.push(x, y, z, x + size, y + size, z + size);
};

/** A body of n * n * 4 touching objects (a dense model, as a plant is) around (300, 400, -100). */
function body(out: number[], n = 20): void {
    for (let i = 0; i < n; i++) for (let j = 0; j < n; j++) for (let k = 0; k < 4; k++) out.push(268 + i * 3, 368 + j * 6, -132 + k * 8, 271 + i * 3, 374 + j * 6, -124 + k * 8);
}

describe("detectExtents", () => {
    it("flags far clusters and keeps the body", () => {
        const boxes: number[] = [];
        body(boxes);
        const bodyCount = boxes.length / 6;
        for (let i = 0; i < 30; i++) put(boxes, 5 + (i % 6), 2 + Math.floor(i / 6), 1); // near the origin
        for (let i = 0; i < 9; i++) put(boxes, 10 + i, 500, 3); // another stray group
        const r = detectExtents(boxes);
        assert.equal(r.total, bodyCount + 39);
        assert.equal(r.strayCount, 39);
        assert.equal(r.kept, bodyCount);
        assert.ok(r.stray.every((i) => i >= bodyCount));
        const b = r.box!;
        assert.ok(b[0] <= 268 && b[3] >= 268 + 19 * 3 + 1 && b[0] > 250);
        assert.ok(b[2] <= -132 && b[5] >= -132 + 24 + 1);
    });

    it("keeps a big plate spanning many cells, and what it touches", () => {
        const boxes: number[] = [];
        body(boxes, 10);
        const bodyCount = boxes.length / 6;
        boxes.push(260, 360, -133, 330, 430, -131); // a plate over the body
        put(boxes, 400, 500, 0); // stray
        const r = detectExtents(boxes);
        assert.deepEqual(r.stray, [bodyCount + 1]);
        assert.ok(r.box![0] <= 260 && r.box![3] >= 330);
    });

    it("a partly overlapping object stays", () => {
        const boxes: number[] = [];
        body(boxes, 10);
        const edge = boxes.length / 6;
        const hi = Math.max(...boxes.filter((_, i) => i % 6 === 3));
        boxes.push(hi - 0.2, 380, -130, hi + 50, 381, -129); // reaches out of the body
        const r = detectExtents(boxes);
        assert.equal(r.strayCount, 0);
        assert.ok(!r.stray.includes(edge));
    });

    it("reports no strays for one cluster", () => {
        const boxes: number[] = [];
        body(boxes, 8);
        const r = detectExtents(boxes);
        assert.equal(r.strayCount, 0);
        assert.equal(r.kept, r.total);
        assert.ok(r.box);
    });

    it("handles empty, single and identical objects", () => {
        assert.equal(detectExtents([]).box, null);
        assert.equal(detectExtents([1, 1, 1, 0, 0, 0]).total, 0); // min over max: no box
        const one = detectExtents([0, 0, 0, 1, 1, 1]);
        assert.equal(one.strayCount, 0);
        assert.ok(one.box![0] <= 0 && one.box![3] >= 1);
        const same: number[] = [];
        for (let i = 0; i < 25; i++) put(same, 7, 7, 7);
        const r = detectExtents(same);
        assert.equal(r.strayCount, 0);
        assert.equal(r.kept, 25);
    });
});

describe("extentsDiff", () => {
    const keys = ["a", "b", "c"];
    const boxes = [0, 0, 0, 1, 1, 1, 10, 10, 10, 11, 11, 11, 100, 100, 100, 101, 101, 101];
    const extents: Box6 = [-1, -1, -1, 12, 12, 12];

    it("hides what is outside, remembers it, and shows it when it comes back inside", () => {
        const mine = new Set<string>();
        const hidden = new Set<string>();
        let d = extentsDiff(keys, boxes, extents, mine, (k) => hidden.has(k));
        assert.deepEqual(d.hide, ["c"]);
        assert.equal(d.outside, 1);
        hidden.add("c");
        d = extentsDiff(keys, boxes, extents, mine, (k) => hidden.has(k));
        assert.deepEqual(d.hide, []);
        d = extentsDiff(keys, boxes, [-1, -1, -1, 200, 200, 200], mine, (k) => hidden.has(k));
        assert.deepEqual(d.show, ["c"]);
        assert.equal(mine.size, 0);
    });

    it("leaves what the user hid alone, and gives back only its own", () => {
        const mine = new Set<string>();
        const hidden = new Set<string>(["c", "a"]); // the user hid c (outside) and a (inside)
        let d = extentsDiff(keys, boxes, extents, mine, (k) => hidden.has(k));
        assert.deepEqual(d.hide, []);
        assert.equal(mine.size, 0);
        d = extentsDiff(keys, boxes, null, mine, (k) => hidden.has(k));
        assert.deepEqual(d.show, []);
    });

    it("disabling shows exactly what it hid, and forgets unloaded objects", () => {
        const mine = new Set<string>();
        extentsDiff(keys, boxes, extents, mine, () => false);
        assert.deepEqual([...mine], ["c"]);
        const d = extentsDiff(["a", "b"], boxes.slice(0, 12), extents, mine, () => true);
        assert.equal(mine.size, 0);
        assert.deepEqual(d.show, []);
        const e = extentsDiff(keys, boxes, extents, mine, () => false);
        assert.deepEqual(extentsDiff(keys, boxes, null, mine, () => true).show, e.hide);
    });
});


