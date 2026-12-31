// The section mass panel: what it says for a result, and that its switch, its ticks and its way of counting
// are the stores'. The numbers themselves are tested in state/sectionMassStore.test.ts.
import assert from "node:assert/strict";
import {beforeEach, test} from "node:test";

import {setServerState} from "../fixtures/panelRealm";

import type {SectionMassResult} from "@/state/sectionMassStore";
import type {MassTakeoffResult, Vec3} from "@/utils/scene/massTakeoff";

const React = (await import("react")).default;
const {renderToStaticMarkup} = await import("react-dom/server");
const {SectionMassPanel} = await import("@/components/info_box_scene/SectionMassPanel");
const {useSectionMassStore} = await import("@/state/sectionMassStore");
const {useSectionStore} = await import("@/state/sectionStore");
const {MASS_CATEGORY_DEFS} = await import("@/utils/scene/massTakeoff");
const {setActiveViewport} = await import("@/viewport/api/viewportApi");
const {coordinate, sectionMassTable, sideWord, tonnes} = await import("@/utils/scene/sectionMassText");

/** A viewport with a model on it, or an empty one. */
const viewport = (box: number[] | null) => setActiveViewport({modelBounds: () => box, onModelBoundsChange: () => () => {}, onSelectionChange: () => () => {}} as never);

// The part that is loaded when it is switched on: from here on it is there at once.
setServerState(useSectionMassStore, {enabled: true});
assert.match(renderToStaticMarkup(<SectionMassPanel />), /Working it out/);
await import("@/components/info_box_scene/SectionMassDetails");
await new Promise((done) => setTimeout(done));

function takeoff(mass: number, cog: Vec3 | null, count = 1): MassTakeoffResult {
    const categories = MASS_CATEGORY_DEFS.map(({key, label}, i) => ({key, label, included: key !== "other", count: i ? 0 : count, mass: i ? 0 : mass, cog: i ? null : cog}));
    return {categories, totalMass: mass, totalCog: cog, scoped: false};
}

const RESULT: SectionMassResult = {
    planeId: "a",
    upper: [0, 0, 1],
    position: 12.4,
    shown: "above",
    otherPlanes: 0,
    way: "precise",
    partlySide: "upper",
    sides: {above: takeoff(2000, [1, 2, 14]), below: takeoff(1000, [1, 2, -0.0001]), notCounted: takeoff(0, null, 0), cut: 2, rough: 0, whole: 0},
    overview: takeoff(3000, [1, 2, 9], 5),
    present: MASS_CATEGORY_DEFS.map(({key}) => key),
    withoutMass: 0,
};

const plane = {id: "a", label: "Z", normal: [0, 0, 1] as [number, number, number], constant: -12.4, enabled: true};
const show = (patch: Partial<SectionMassResult> = {}) => {
    setServerState(useSectionMassStore, {enabled: true, result: {...RESULT, ...patch}});
    return renderToStaticMarkup(<SectionMassPanel />).replace(/<[^>]+>/g, "|").replace(/\|+/g, "|");
};

beforeEach(() => {
    viewport([0, 0, 0, 1, 1, 1]);
    setServerState(useSectionStore, {planes: [plane], activeId: "a"});
    setServerState(useSectionMassStore, {enabled: false, result: null, failed: null});
});

const text = (html: string) => html.replace(/<[^>]+>/g, "|").replace(/\|+/g, "|");
const SENTENCES = {
    precise: "Objects the plane cuts are split at the plane.",
    within: "Objects the plane cuts count on neither side.",
    partly: "Objects the plane cuts count whole on:",
};

test("off, it is a switch and nothing else", () => {
    assert.equal(text(renderToStaticMarkup(<SectionMassPanel />)), "|Weight on each side of Z|");
});

test("across Z the sides are above and below, upper first; a flip changes only which is shown, and a plane turned off shows neither", () => {
    const html = show();
    assert.match(html, /^\|Weight on each side of Z\|Objects cut by the plane\|Precise\|Fully within\|Partially within\|/);
    assert.match(html, /\|Above Z 12\.400\|Below Z 12\.400\|shown\|cut away\|/);
    assert.equal(show({shown: "below"}), html.replace("|shown|cut away|", "|cut away|shown|"));
    assert.equal(show({shown: null}), html.replace("shown|cut away|", ""));
});

test("across X or Y the sides are over and under; a sloped plane has an upper and a lower side and its normal", () => {
    assert.match(show({upper: [1, 0, 0], position: 4}), /\|Over X 4\.000\|Under X 4\.000\|shown/);
    assert.match(show({upper: [0, 1, 0], position: -0.0001}), /\|Over Y 0\.000\|Under Y 0\.000\|shown/);
    assert.match(show({upper: [0.6, 0, 0.8]}), /\|Upper side\|Lower side\|normal 0\.600, 0\.000, 0\.800\|shown/);
    assert.deepEqual(([[0, 0, 1], [1, 0, 0], [0.6, 0, 0.8]] as Vec3[]).map((upper) => (["above", "below"] as const).map((s) => sideWord({upper}, s))), [
        ["Above", "Below"],
        ["Over", "Under"],
        ["Upper", "Lower"],
    ]);
});

test("the table: the overview's ticks, the total, the weight, then the centre of gravity", () => {
    const html = show();
    const at = ["Beams|2.000|1.000", "Other|", "Total, t|2.000|1.000", "Weight, kN|19.62|9.81", "COG X, m|1.000|1.000", "COG Y, m|2.000", "COG Z, m|14.000|0.000", "Copy table"].map((s) => html.indexOf(s));
    assert.ok(at[0] > 0);
    assert.deepEqual(at, [...at].sort((a, b) => a - b));
    const markup = renderToStaticMarkup(<SectionMassPanel />);
    assert.equal(markup.match(/title="Also in the mass overview"/g)?.length, 6);
    assert.match(markup, /title="Beams: 5 objects"/);
    assert.match(markup, /<table [^>]*aria-label="Weight on each side of plane Z"/);
});

test("a category the model has nothing in has no row and no column; one of 0 or not ticked keeps both or its row", () => {
    const html = show({present: ["beams", "plates", "other"]});
    assert.match(html, /\|Beams\|2\.000\|1\.000\|Plates\|0\.000\|0\.000\|Other\|0\.000\|0\.000\|Total/);
    const copied = sectionMassTable({...RESULT, present: ["beams", "plates"]}, "Z");
    assert.match(copied, /\nCategories left out: none\n\nSide\tBeams \(t\)\tPlates \(t\)\tTotal/);
});

const notes = (patch: Partial<SectionMassResult>) => /COG Z, m\|[^|]+\|[^|]+\|(.*)Copy table/.exec(show(patch).replaceAll("&#x27;", "'"))![1].split("|").filter(Boolean);

test("all notes stand below the last row, each only when there is something to say, and true for what is behind it", () => {
    assert.deepEqual(notes({}), []);
    assert.deepEqual(notes({withoutMass: 1, sides: {...RESULT.sides, rough: 1, whole: 1}}), [
        "1 object is split roughly: its shape isn't closed or can't be read.",
        "1 object counts whole where its centre of gravity is: its shape can't be split or isn't known.",
        "1 object has no mass and isn't counted.",
    ]);
    assert.deepEqual(notes({withoutMass: 12, sides: {...RESULT.sides, rough: 2, whole: 3}}), [
        "2 objects are split roughly: their shapes aren't closed or can't be read.",
        "3 objects count whole where their centres of gravity are: their shapes can't be split or aren't known.",
        "12 objects have no mass and aren't counted.",
    ]);
    // Nothing is split in the other ways.
    assert.deepEqual(notes({way: "partly", sides: {...RESULT.sides, rough: 1}}), ["1 object is placed by its box or length: its shape can't be read."]);
    assert.deepEqual(notes({way: "partly", sides: {...RESULT.sides, rough: 2}}), ["2 objects are placed by their box or length: their shapes can't be read."]);
});

test("the ways are one group of three radio buttons, all to be seen, with one line for the chosen one", () => {
    for (const way of ["precise", "within", "partly"] as const) {
        setServerState(useSectionMassStore, {way});
        const html = show({way});
        for (const w of ["precise", "within", "partly"] as const) assert.equal(html.includes(SENTENCES[w]), w === way);
        const markup = renderToStaticMarkup(<SectionMassPanel />);
        const group = markup.slice(markup.indexOf('role="radiogroup"'), markup.indexOf("data-section-mass-way"));
        assert.match(group, /aria-label="Objects cut by the plane"/);
        const inputs = group.match(/<input [^>]*>/g)!;
        assert.equal(inputs.length, 3);
        assert.equal(new Set(inputs.map((i) => /name="([^"]+)"/.exec(i)![1])).size, 1);
        assert.deepEqual(inputs.filter((i) => /checked/.test(i)).map((i) => /value="(\w+)"/.exec(i)![1]), [way]);
    }
    setServerState(useSectionMassStore, {way: "precise"});
});

test("what is not counted is the first note, at 0 too, in the one way that leaves anything out", () => {
    assert.doesNotMatch(show(), /not counted/);
    assert.doesNotMatch(show({way: "partly"}), /not counted/);
    const all = "Both sides and not counted: 3.000 t.";
    assert.deepEqual(notes({way: "within"}), ["Cut by the plane, not counted: 0 objects, 0.000 t", all]);
    assert.deepEqual(notes({way: "within", withoutMass: 1}).slice(1), [all, "1 object has no mass and isn't counted."]);
    assert.match(show({way: "within", sides: {...RESULT.sides, notCounted: takeoff(500, [0, 0, 12], 2)}}), /not counted: 2 objects, 0\.500 t\|/);
});

test("the side that takes the cut objects is picked by its word, which a flip leaves as it is", () => {
    setServerState(useSectionMassStore, {way: "partly"});
    assert.match(show({way: "partly"}), /count whole on:\|Above\|Below\|/);
    assert.match(show({way: "partly", shown: "below"}), /count whole on:\|Above\|Below\|/);
    assert.match(show({way: "partly", upper: [0, 1, 0]}), /count whole on:\|Over\|Under\|/);
    assert.match(show({way: "partly", upper: [0.6, 0, 0.8]}), /count whole on:\|Upper\|Lower\|/);
    setServerState(useSectionMassStore, {way: "precise"});
});

test("a selection is named in the heading; without an active plane it says to choose one", () => {
    assert.match(show({overview: {...RESULT.overview, scoped: true}}), /^\|Weight on each side of Z \(selection\)\|/);
    setServerState(useSectionMassStore, {enabled: true, result: null});
    setServerState(useSectionStore, {planes: [plane], activeId: null});
    const html = text(renderToStaticMarkup(<SectionMassPanel />));
    assert.match(html, /^\|Weight on each side\|/);
    assert.match(html, /Choose a plane above\./);
});

test("with nothing ticked the ticks stay in reach", () => {
    const none = {...takeoff(3000, [1, 2, 9], 5), totalMass: 0, totalCog: null};
    none.categories = none.categories.map((c) => ({...c, included: false}));
    assert.match(show({overview: none}), /Beams\|/);
});

test("the copied table: how it was counted, a row per side with units in the heads, and what is not in it", () => {
    const copied = sectionMassTable({...RESULT, way: "partly", partlySide: "lower", withoutMass: 1}, "Z");
    assert.deepEqual(copied.split("\n"), [
        "Partially within: Objects the plane cuts count whole on: Below",
        "Plane Z: Z 12.400 m, model coordinates",
        "Whole model",
        "Categories left out: Other",
        "",
        "Side\tBeams (t)\tPlates (t)\tEquipment (t)\tPoint masses (t)\tDesign masses (t)\tTotal (t)\tWeight (kN)\tCOG X (m)\tCOG Y (m)\tCOG Z (m)",
        "Above Z 12.400\t2.000\t0.000\t0.000\t0.000\t0.000\t2.000\t19.62\t1.000\t2.000\t14.000",
        "Below Z 12.400\t1.000\t0.000\t0.000\t0.000\t0.000\t1.000\t9.81\t1.000\t2.000\t0.000",
        "",
        "1 object has no mass and isn't counted.",
    ]);
    assert.doesNotMatch(copied, /shown|cut away/);
    assert.equal(sectionMassTable({...RESULT, shown: "below"}, "Z"), sectionMassTable(RESULT, "Z"), "a flip changes nothing in it");
});

test("the copied table names each way, a sloped plane, the selection, and what is not counted only when there is any", () => {
    for (const way of ["precise", "within"] as const) assert.ok(sectionMassTable({...RESULT, way}, "Z").startsWith(`${way === "precise" ? "Precise" : "Fully within"}: ${SENTENCES[way]}\n`));
    assert.doesNotMatch(sectionMassTable({...RESULT, way: "within"}, "Z"), /not counted/);
    const sides = {...RESULT.sides, below: takeoff(0, null, 0), notCounted: takeoff(500, [0, 0, 12], 2)};
    const within = sectionMassTable({...RESULT, way: "within", upper: [0.6, 0, 0.8], sides, overview: {...RESULT.overview, scoped: true}}, "P");
    assert.match(within, /\nPlane P: normal 0\.600000, 0\.000000, 0\.800000, constant -12\.400 m \(normal · x \+ constant = 0\), model coordinates\nSelection only\n/);
    assert.match(within, /\nLower side\t.*\t0\.000\t0\.00\t\t\t\n\nCut by the plane, not counted: 2 objects, 0\.500 t$/);
});

test("a rounded nothing has no sign", () => {
    assert.equal(coordinate([-0.0004, 0, 0], 0), "0.000");
    assert.equal(tonnes(-0.2), "0.000");
});

test("a model without a mass, no model at all, and what went wrong are each said", () => {
    const none = {...takeoff(0, null, 0)};
    assert.match(show({overview: none, withoutMass: 4}), /\|Nothing in the model has a mass\.\|4 objects have no mass and aren&#x27;t counted\.\|/);
    assert.match(show({overview: {...none, scoped: true}}), /\|Selection has no mass data\.\|/);
    setServerState(useSectionMassStore, {enabled: true, result: null, failed: "no such file"});
    assert.match(text(renderToStaticMarkup(<SectionMassPanel />)), /\|The weights could not be worked out: no such file\|/);
    viewport(null);
    assert.match(show(), /\|Load a model to see its weight on each side\.\|/);
});

test("the heading's title says that other planes are ignored", () => {
    setServerState(useSectionMassStore, {enabled: true, result: {...RESULT, otherPlanes: 2}});
    assert.match(renderToStaticMarkup(<SectionMassPanel />), /title="Plane Z counts\. 2 other planes are ignored\."/);
});
