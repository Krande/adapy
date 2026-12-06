// A saved animated sequence (`@2`): a step keeps its changes from the step before, with the whole value
// every so often; it reads back to the same steps, the unchanged parts of a model shared between them;
// a change a file should not make is refused; and a sequence saved as `@1` still opens.
import assert from "node:assert/strict";
import {test} from "node:test";

import {
    decodeSteps,
    encodeSteps,
    KEYFRAME_EVERY,
    parseSequence,
    SEQUENCE_FORMAT,
    SEQUENCE_FORMAT_V1,
    serialiseSequence,
    type AnimatedSequenceDoc,
    type SequenceStep,
} from "@/state/animation/animatedSequence";
import {applyPatch, diffJson, jsonEqual} from "@/state/animation/sequenceDiff";

const space = (name: string, x: number) => ({NAME: name, X: x, Y: 0, Z: 0, DX: 6, DY: 5, DZ: 3.5, INCLUDE: true, FACES: {"+X": "wall", "-X": "wall", "+Y": "wall", "-Y": null}});

/** A model built a space, a rename and a door at a time, like a recording of it. */
function buildSteps(n: number): {initial: unknown; steps: SequenceStep[]} {
    const initial = {name: "Module", doc: {spaces: [] as unknown[], equipments: [] as unknown[], openings: [] as unknown[]}, revision: 0, dirty: false};
    let doc = initial.doc;
    const steps: SequenceStep[] = [];
    for (let i = 0; i < n; i++) {
        if (i % 3 === 0) doc = {...doc, spaces: [...doc.spaces, space(`Space_${i}`, i * 6)]};
        else if (i % 3 === 1) doc = {...doc, spaces: doc.spaces.map((s, k) => (k === doc.spaces.length - 1 ? {...(s as object), NAME: `Room_${i}`} : s))};
        else doc = {...doc, openings: [...doc.openings, {KIND: "Door", SPACE: `Room_${i - 1}`, SIDE: "+X", W: 0.9, H: 2.1}]};
        steps.push({t: i * 0.5, value: {name: "Module", doc, revision: 0, dirty: true}, label: "edit"});
    }
    return {initial, steps};
}

function docWith(channels: AnimatedSequenceDoc["channels"]): AnimatedSequenceDoc {
    return {format: SEQUENCE_FORMAT, name: "s", createdAt: "2026-01-01T00:00:00.000Z", duration: 30, range: null, camera: null, channels};
}

test("diff and patch: a value made into another, and back to the same", () => {
    const pairs: [unknown, unknown][] = [
        [{a: 1, b: [1, 2, 3], c: {d: "x"}}, {a: 2, b: [1, 2], c: {d: "x", e: null}}],
        [[1, 2], [1, 2, 3, {x: 1}]],
        [{a: [1]}, {a: {"0": 1}}],
        [null, {a: 1}],
        ["text", 3],
        [{a: {b: {c: [1, {d: 2}]}}}, {a: {b: {c: [1, {d: 3}], z: true}}}],
    ];
    for (const [from, to] of pairs) {
        const ops = diffJson(from, to);
        assert.ok(jsonEqual(applyPatch(from, ops), to), JSON.stringify({from, to, ops}));
    }
    assert.deepEqual(diffJson({a: 1}, {a: 1}), [], "nothing changed: no changes");
});

test("a patch leaves the value before it as it was, and shares what it did not change", () => {
    const before = {spaces: [{NAME: "A"}, {NAME: "B"}], equipments: [{NAME: "Pump"}]};
    const after = applyPatch(before, [{op: "set", path: ["spaces", 1, "NAME"], value: "C"}]) as typeof before;
    assert.equal(before.spaces[1].NAME, "B");
    assert.equal(after.spaces[1].NAME, "C");
    assert.equal(after.equipments, before.equipments, "the unchanged part is the same object");
    assert.equal(after.spaces[0], before.spaces[0]);
});

test("a change a file should not make is refused: a prototype key, an index past the end, a path through a number", () => {
    assert.throws(() => applyPatch({}, [{op: "set", path: ["__proto__", "polluted"], value: true}]), /Bad key/);
    assert.equal(({} as Record<string, unknown>).polluted, undefined);
    assert.throws(() => applyPatch({a: []}, [{op: "set", path: ["a", 5], value: 1}]), /Bad array index/);
    assert.throws(() => applyPatch({a: 1}, [{op: "set", path: ["a", "b"], value: 1}]), /not an object or an array/);
    assert.throws(() => applyPatch({a: [1, 2]}, [{op: "del", path: ["a", 0]}]), /trim/);
});

test("steps are saved as changes, with the whole value every KEYFRAME_EVERY steps, and read back the same", () => {
    const {initial, steps} = buildSteps(3 * KEYFRAME_EVERY + 5);
    const stored = encodeSteps(initial, steps);
    stored.forEach((s, i) => {
        if ((i + 1) % KEYFRAME_EVERY === 0) assert.ok("value" in s && !s.patch, `step ${i} is a keyframe`);
    });
    assert.ok(stored.filter((s) => s.patch).length > stored.length / 2, "most steps are changes");
    const back = decodeSteps("builder-model", initial, JSON.parse(JSON.stringify(stored)));
    assert.equal(back.length, steps.length);
    back.forEach((s, i) => {
        assert.equal(s.t, steps[i].t);
        assert.equal(s.label, "edit");
        assert.ok(jsonEqual(s.value, JSON.parse(JSON.stringify(steps[i].value))), `step ${i}`);
    });
});

test("a saved sequence is a fraction of its steps saved whole, and opens to the same document", () => {
    const {initial, steps} = buildSteps(60);
    const doc = docWith({"builder-model": {label: "Model", initial, steps}, "shell-mode": {label: "Mode", initial: "Input", steps: [{t: 3, value: "Output"}]}});
    const v2 = serialiseSequence(doc);
    const v1 = JSON.stringify({...doc, format: SEQUENCE_FORMAT_V1});
    assert.ok(v2.length * 4 < v1.length, `@2 ${v2.length} B against @1 ${v1.length} B`);
    assert.equal(JSON.parse(v2).format, SEQUENCE_FORMAT);
    const back = parseSequence(v2);
    assert.deepEqual(JSON.parse(JSON.stringify(back)), JSON.parse(JSON.stringify(doc)));
});

test("a sequence saved as @1 (every step whole) still opens, as the same document", () => {
    const {initial, steps} = buildSteps(8);
    const doc = docWith({"builder-model": {label: "Model", initial, steps}});
    const opened = parseSequence(JSON.stringify({...doc, format: SEQUENCE_FORMAT_V1}));
    assert.equal(opened.format, SEQUENCE_FORMAT, "read as the current format: saved again as @2");
    assert.deepEqual(JSON.parse(JSON.stringify(opened.channels)), JSON.parse(JSON.stringify(doc.channels)));
});

test("a step whose changes cannot be applied is left out up to the next whole value", () => {
    const {initial, steps} = buildSteps(KEYFRAME_EVERY + 3);
    const stored = encodeSteps(initial, steps);
    stored[2] = {t: stored[2].t, patch: [{op: "set", path: ["__proto__"], value: 1}]};
    const back = decodeSteps("builder-model", initial, stored);
    // Steps 0 and 1, then from the keyframe (index KEYFRAME_EVERY - 1) on.
    assert.deepEqual(back.map((s) => s.t), [steps[0].t, steps[1].t, ...steps.slice(KEYFRAME_EVERY - 1).map((s) => s.t)]);
    assert.ok(jsonEqual(back[2].value, JSON.parse(JSON.stringify(steps[KEYFRAME_EVERY - 1].value))));
});
