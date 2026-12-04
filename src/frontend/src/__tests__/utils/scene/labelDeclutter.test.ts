import assert from "node:assert/strict";
import test from "node:test";

import {declutterLabels, labelWorldHeight, type DeclutterBox} from "@/utils/scene/labelDeclutter";

test("labelWorldHeight: proportional to distance, clamped at both ends", () => {
    const opts = {factor: 0.02, min: 0.1, max: 1.0};
    // Within the normal range: exactly distance * factor.
    assert.equal(labelWorldHeight(10, opts), 0.2);
    assert.equal(labelWorldHeight(25, opts), 0.5);
    // Close up: the proportional value would be smaller than the floor -- held at `min`.
    assert.equal(labelWorldHeight(1, opts), 0.1);
    assert.equal(labelWorldHeight(0, opts), 0.1);
    // Zoomed far out: the proportional value would exceed the ceiling -- held at `max`, so the
    // label's SCREEN size (world height / distance) keeps shrinking as distance keeps growing.
    assert.equal(labelWorldHeight(1000, opts), 1.0);
    assert.ok(labelWorldHeight(1000, opts) / 1000 < labelWorldHeight(25, opts) / 25, "screen size at 1000m is smaller than at 25m");
});

test("labelWorldHeight: a negative distance (should never happen) reads as zero, not a negative size", () => {
    assert.equal(labelWorldHeight(-5, {factor: 0.02, min: 0.1, max: 1.0}), 0.1);
});

const box = (id: string, x: number, y: number, priority = 0, half = 0.5): DeclutterBox => ({id, x, y, halfW: half, halfH: half, priority});

test("declutterLabels: two boxes far apart never clash -- both kept", () => {
    const hidden = declutterLabels([box("a", 0, 0), box("b", 10, 10)]);
    assert.deepEqual([...hidden], []);
});

test("declutterLabels: two overlapping boxes of equal priority -- the first in reading order survives", () => {
    const hidden = declutterLabels([box("a", 0, 0), box("b", 0.2, 0)]);
    assert.deepEqual([...hidden], ["b"]);
});

test("declutterLabels: a higher-priority box always beats a lower-priority one it overlaps, whichever order they are given in", () => {
    const high = box("line", 0, 0, 2);
    const low = box("spacing", 0.1, 0, 1);
    assert.deepEqual([...declutterLabels([low, high])], ["spacing"]);
    assert.deepEqual([...declutterLabels([high, low])], ["spacing"]);
});

test("declutterLabels: a lower-priority box clear of every higher-priority one is kept", () => {
    const high = box("line", 0, 0, 2);
    const low = box("spacing", 50, 50, 1);
    assert.deepEqual([...declutterLabels([high, low])], []);
});

test("declutterLabels: a long same-priority run keeps every Nth label instead of collapsing to one survivor", () => {
    // Seven boxes in a row, each overlapping its neighbour (spacing 0.2, half-width 0.5) --
    // a single "first wins" rule would hide six of the seven; keepEveryNth=3 keeps #0, #3, #6.
    const boxes = Array.from({length: 7}, (_, i) => box(String(i), i * 0.2, 0));
    const hidden = declutterLabels(boxes, 3);
    assert.deepEqual([...hidden].sort(), ["1", "2", "4", "5"]);
    for (const kept of ["0", "3", "6"]) assert.ok(!hidden.has(kept), `#${kept} survives`);
});

test("declutterLabels: priority tiers are counted independently -- a lower tier's own run starts its Nth count fresh", () => {
    const lines = [box("l0", 0, 10, 2), box("l1", 0.2, 10, 2), box("l2", 0.4, 10, 2)];
    const spacing = [box("s0", 0, 0, 1), box("s1", 0.2, 0, 1), box("s2", 0.4, 0, 1)];
    const hidden = declutterLabels([...lines, ...spacing], 2);
    // Lines (higher tier): #0 and #2 kept, #1 hidden (2nd in its own tier's run).
    assert.ok(!hidden.has("l0") && hidden.has("l1") && !hidden.has("l2"));
    // Spacing (lower tier), none of which overlaps any line (different y): same "every 2nd"
    // pattern within its OWN tier, not pushed further along by the lines' run.
    assert.ok(!hidden.has("s0") && hidden.has("s1") && !hidden.has("s2"));
});

test("declutterLabels: an empty input returns nothing to hide", () => {
    assert.deepEqual([...declutterLabels([])], []);
});
