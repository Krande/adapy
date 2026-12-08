import assert from "node:assert/strict";
import test from "node:test";

import {declutterLabels, detectViewAxis, VIEW_AXIS_ENTER_DEG, VIEW_AXIS_LEAVE_DEG, type DeclutterBox, type Vec3} from "@/utils/scene/labelDeclutter";

const v = (x: number, y: number, z: number): Vec3 => ({x, y, z});

test("detectViewAxis: a camera looking straight down an axis enters plane mode for it", () => {
    assert.equal(detectViewAxis(v(0, 0, -1), null), "z"); // looking down +Z -> Top
    assert.equal(detectViewAxis(v(0, 0, 1), null), "z"); // looking up -Z -> Bottom: same axis, unsigned
    assert.equal(detectViewAxis(v(1, 0, 0), null), "x"); // Left/Right
    assert.equal(detectViewAxis(v(0, 1, 0), null), "y"); // Front/Back
});

test("detectViewAxis: an oblique direction (comfortably past the enter threshold on every axis) stays null", () => {
    assert.equal(detectViewAxis(v(1, 1, 1), null), null);
});

test("detectViewAxis: within the enter threshold of an axis commits to it; just past does not", () => {
    const justInside = Math.PI / 2 - (VIEW_AXIS_ENTER_DEG - 1) * (Math.PI / 180);
    const justOutside = Math.PI / 2 - (VIEW_AXIS_ENTER_DEG + 1) * (Math.PI / 180);
    // A forward direction tilted off straight-down-Z by just under/over the enter angle, in the XZ plane.
    assert.equal(detectViewAxis(v(Math.cos(justInside), 0, -Math.sin(justInside)), null), "z");
    assert.equal(detectViewAxis(v(Math.cos(justOutside), 0, -Math.sin(justOutside)), null), null);
});

test("detectViewAxis: hysteresis -- once in a state, only LEAVES past the wider leave threshold, not the enter one", () => {
    // Just past enter (12 deg) but still well inside leave (18 deg): a camera that already
    // reads "z" keeps it; a camera starting fresh from here would not have entered it at all.
    const between = Math.PI / 2 - ((VIEW_AXIS_ENTER_DEG + VIEW_AXIS_LEAVE_DEG) / 2) * (Math.PI / 180);
    const tilted = v(Math.cos(between), 0, -Math.sin(between));
    assert.equal(detectViewAxis(tilted, null), null, "too far off-axis to enter from oblique");
    assert.equal(detectViewAxis(tilted, "z"), "z", "but close enough to KEEP an already-entered axis");
});

test("detectViewAxis: past the leave threshold, the axis is dropped back to oblique (null)", () => {
    const pastLeave = Math.PI / 2 - (VIEW_AXIS_LEAVE_DEG + 2) * (Math.PI / 180);
    const tilted = v(Math.cos(pastLeave), 0, -Math.sin(pastLeave));
    assert.equal(detectViewAxis(tilted, "z"), null);
});

test("detectViewAxis: a degenerate (zero-length) forward direction changes nothing", () => {
    assert.equal(detectViewAxis(v(0, 0, 0), "x"), "x");
    assert.equal(detectViewAxis(v(0, 0, 0), null), null);
});

test("detectViewAxis: never flickers across a single orbit sweep from Top through oblique to Front", () => {
    // Sweep the forward direction from straight down (Top, axis z) through 90 degrees to
    // straight along +Y (Front, axis y), in one-degree steps, carrying the state forward --
    // the real way a camera orbit would feed this function one frame at a time.
    let axis: "x" | "y" | "z" | null = "z";
    let flips = 0;
    let lastNonNull: "x" | "y" | "z" | null = axis;
    for (let deg = 0; deg <= 90; deg++) {
        const rad = (deg * Math.PI) / 180;
        const forward = v(0, Math.sin(rad), -Math.cos(rad));
        const next = detectViewAxis(forward, axis);
        if (next !== axis) flips++;
        axis = next;
        if (axis) lastNonNull = axis;
    }
    // Exactly two transitions over the whole sweep: z -> null (leaving Top) and null -> y
    // (entering Front) -- never back and forth between them.
    assert.equal(flips, 2);
    assert.equal(lastNonNull, "y");
    assert.equal(axis, "y");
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
