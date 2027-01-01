// What a measurement of both viewports says: whether they drew on the same card, and the text of the result.
import assert from "node:assert/strict";
import {test} from "node:test";

import {compareCards, isSoftwareCard} from "@/utils/viewCost/cards";
import {cardSentence, orderSentence, resultText, speedSentence} from "@/utils/viewCost/resultText";
import type {CardFacts, ViewCost} from "@/utils/viewCost/types";

const card = (name: string | null): CardFacts => ({name, software: isSoftwareCard(name)});
const compared = (a: string | null, b: string | null) => [compareCards(card(a), card(b)), compareCards(card(b), card(a))];
const both = (answer: string) => [answer, answer];

const ANGLE_NVIDIA = "ANGLE (NVIDIA, NVIDIA GeForce RTX 3080 (0x00002206) Direct3D11 vs_5_0 ps_5_0, D3D11)";
const ANGLE_INTEL = "ANGLE (Intel, Intel(R) UHD Graphics 770 (0x00004680) Direct3D11 vs_5_0 ps_5_0, D3D11)";
const ANGLE_SOFTWARE = "ANGLE (Google, Vulkan 1.3.0 (SwiftShader Device (Subzero) (0x0000C0DE)), SwiftShader driver)";

test("cards of two makers, or software in one view only, are different", () => {
    assert.deepEqual(compared(ANGLE_NVIDIA, "intel gen-12lp"), both("different"));
    assert.deepEqual(compared(ANGLE_INTEL, "nvidia ampere"), both("different"));
    assert.deepEqual(compared(ANGLE_SOFTWARE, "nvidia ampere"), both("different"));
    assert.deepEqual(compared(ANGLE_SOFTWARE, null), both("different"));
});

test("a maker alone does not make two cards the same, nor does a missing name", () => {
    assert.deepEqual(compared(ANGLE_NVIDIA, "nvidia ampere"), both("unknown"));
    assert.deepEqual(compared(ANGLE_NVIDIA, "nvidia"), both("unknown"));
    assert.deepEqual(compared(ANGLE_NVIDIA, null), both("unknown"));
    assert.deepEqual(compared(null, null), both("unknown"));
    // The drawing interface and the device number are no card's name.
    assert.deepEqual(compared(ANGLE_INTEL, "intel gen-11 Direct3D11"), both("unknown"));
});

test("a card named in both views is the same one; software in both is said as such", () => {
    assert.deepEqual(compared(ANGLE_NVIDIA, "nvidia ampere NVIDIA GeForce RTX 3080"), both("same"));
    assert.deepEqual(compared(ANGLE_SOFTWARE, "google swiftshader"), both("software"));
});

const part = (median: number) => ({median, low: median - 1, high: median + 1, processor: 0.5});
const cost = (view: ViewCost["view"], name: string | null, patch: Partial<ViewCost> = {}): ViewCost => ({
    view, card: card(name), power: {charging: false, percent: 80}, pixelRatio: 1.25, window: [1536, 730], pixels: [1920, 912],
    samples: view === "native" ? {moving: 1, resting: 4} : {moving: 4, resting: 4},
    counts: {draws: 12, triangles: 1234567, culling: view === "native" ? "gpu" : "none"}, modelTriangles: 1234567,
    parts: {"as-is": part(10), "no-edges": part(6), "as-is-again": part(11)}, turning: {average: 16.7, worst: 21}, zooming: null, ...patch,
});
const result = (views: ViewCost[], notMeasured: string | null = null) => ({views, notMeasured, at: "2026-01-31 14:05", cores: 8, platform: "Windows"});

test("the text starts with whether the views can be compared, and has every number of both", () => {
    const text = resultText(result([cost("three", ANGLE_NVIDIA), cost("native", "intel gen-12lp", {parts: {"as-is": part(20), "four-samples": part(30)}})]));
    const lines = text.split("\n");
    assert.equal(lines[0], "The two views ran on different graphics cards: the numbers compare the cards, not the views.");
    assert.ok(text.indexOf("three.js (WebGL)") < text.indexOf("adacpp WebGPU"));
    assert.match(text, /Power: battery, 80 %/);
    assert.match(text, /Pixels drawn: 1920 x 912/);
    assert.match(text, /Triangles: 1 234 567, before culling/);
    assert.match(text, /^As it is +10\.0 \(9\.00-11\.0\) +20\.0 \(19\.0-21\.0\)$/m);
    assert.match(text, /^4 samples a pixel +- +30\.0 \(29\.0-31\.0\)$/m, "a part only one view has");
    assert.match(text, /^Zooming +too few frames +too few frames$/m);
});

test("the text says in one line which view was measured first, whichever it was", () => {
    const [three, native] = [cost("three", ANGLE_NVIDIA), cost("native", "nvidia ampere")];
    const said = (views: ViewCost[]) => resultText(result(views)).split("\n").filter((line) => line.includes("measured first"));
    assert.deepEqual(said([three, native]), ["three.js (WebGL) was measured first, adacpp WebGPU second."]);
    assert.deepEqual(said([native, three]), ["adacpp WebGPU was measured first, three.js (WebGL) second."]);
});

test("one view alone is compared with nothing, and the text says why there is one", () => {
    const why = "Only three.js (WebGL) was measured. adacpp WebGPU was not: this browser has no WebGPU.";
    const views = [cost("three", ANGLE_NVIDIA)];
    assert.equal(cardSentence(views), null);
    assert.equal(orderSentence(views), null);
    assert.doesNotMatch(resultText(result(views, why)), /measured first/);
    assert.equal(resultText(result(views, why)).split("\n")[0], why);
});

test("a view that costs over a fifth more or less at the end says to measure again", () => {
    const ending = (median: number) => [cost("three", null, {parts: {"as-is": part(10), "as-is-again": part(median)}})];
    assert.equal(speedSentence(ending(11.9)), null);
    assert.equal(speedSentence(ending(8.1)), null);
    for (const views of [ending(12.1), ending(7.9)]) {
        assert.match(speedSentence(views)!, /speed changed/);
        assert.match(resultText(result(views)), /speed changed while measuring: measure again\.$/);
    }
});
