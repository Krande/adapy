import assert from "node:assert/strict";
import {test} from "node:test";

import {
    categoryOfMassGlyphKind,
    categoryOfObjectType,
    massTakeoff,
    type MassTakeoffInput,
} from "@/utils/scene/massTakeoff";

const bm1 = {name: "bm1", type: "Beam", mass: 100, cog: [0, 0, 0] as const};
const bm2 = {name: "bm2", type: "Beam", mass: 200, cog: [10, 0, 0] as const};
const pl1 = {name: "pl1", type: "Plate", mass: 50, cog: [0, 10, 0] as const};
const shape1 = {name: "equip1", type: "Shape", mass: 1000, cog: [0, 0, 5] as const};

const base: MassTakeoffInput = {
    objects: [bm1, bm2, pl1, shape1],
    massGlyphs: [],
    equipmentGlyphs: [],
    selectedNames: null,
    included: {},
};

test("object types map to the right category", () => {
    assert.equal(categoryOfObjectType("Beam"), "beams");
    assert.equal(categoryOfObjectType("Plate"), "plates");
    assert.equal(categoryOfObjectType("PlateCurved"), "plates");
    assert.equal(categoryOfObjectType("Shape"), "equipment");
    assert.equal(categoryOfObjectType("weld"), "other");
    assert.equal(categoryOfObjectType(undefined), "other");
});

test("mass glyph kind maps to the right category, missing kind is a plain point mass", () => {
    assert.equal(categoryOfMassGlyphKind("equipment"), "equipment");
    assert.equal(categoryOfMassGlyphKind("design"), "designMasses");
    assert.equal(categoryOfMassGlyphKind("point"), "pointMasses");
    assert.equal(categoryOfMassGlyphKind(undefined), "pointMasses");
    assert.equal(categoryOfMassGlyphKind("not-a-kind"), "pointMasses");
});

test("whole-model totals are the mass-weighted sum of every category, everything switched on", () => {
    const r = massTakeoff(base);
    assert.equal(r.scoped, false);
    // 100 + 200 + 50 + 1000
    assert.equal(r.totalMass, 1350);
    const beams = r.categories.find((c) => c.key === "beams")!;
    assert.equal(beams.count, 2);
    assert.equal(beams.mass, 300);
    // bm1@[0,0,0]*100 + bm2@[10,0,0]*200 -> cog x = 2000/300
    assert.ok(beams.cog && Math.abs(beams.cog[0] - 2000 / 300) < 1e-9);
});

test("a selection scopes the take-off to the selected names, by name across every source", () => {
    const r = massTakeoff({...base, selectedNames: new Set(["bm1", "equip1"])});
    assert.equal(r.scoped, true);
    assert.equal(r.totalMass, 100 + 1000);
    const plates = r.categories.find((c) => c.key === "plates")!;
    assert.equal(plates.count, 0);
    assert.equal(plates.mass, 0);
    assert.equal(plates.cog, null);
});

test("a glyph or object with no name is dropped from a scoped take-off (nothing to match)", () => {
    const r = massTakeoff({
        ...base,
        massGlyphs: [{mass: 5, cog: [0, 0, 0]}],
        selectedNames: new Set(["bm1"]),
    });
    assert.equal(r.totalMass, 100); // the nameless mass glyph never joins a scoped take-off
});

test("unticking a category drops it from the total and the COG, but its own row still reports", () => {
    const r = massTakeoff({...base, included: {plates: false}});
    const plates = r.categories.find((c) => c.key === "plates")!;
    assert.equal(plates.included, false);
    assert.equal(plates.mass, 50); // the row still shows what it would contribute
    assert.equal(r.totalMass, 1350 - 50); // but it is out of the total
});

test("ticking off every category but one leaves the total exactly that one's own", () => {
    const included = {beams: false, equipment: false, pointMasses: false, designMasses: false, other: false};
    const r = massTakeoff({...base, included});
    assert.equal(r.totalMass, 50);
    assert.deepEqual(r.totalCog, [0, 10, 0]);
});

test("FemConcepts mass glyphs and equipment glyphs are counted, split by kind", () => {
    const r = massTakeoff({
        objects: [],
        massGlyphs: [
            {name: "design-1", kind: "design", mass: 500, cog: [1, 0, 0]},
            {name: "point-1", mass: 10, cog: [0, 1, 0]},
        ],
        equipmentGlyphs: [{name: "eq-glyph", mass: 2000, cog: [0, 0, 1]}],
        selectedNames: null,
        included: {},
    });
    const design = r.categories.find((c) => c.key === "designMasses")!;
    const point = r.categories.find((c) => c.key === "pointMasses")!;
    const equipment = r.categories.find((c) => c.key === "equipment")!;
    assert.equal(design.mass, 500);
    assert.equal(point.mass, 10);
    assert.equal(equipment.mass, 2000); // the equipment GLYPH, not a MassGlyph tagged "equipment"
    assert.equal(r.totalMass, 2510);
});

test("an object_metadata entry sharing a glyph's name is skipped, not double-counted", () => {
    // An older GLB, built before the producer stopped writing mass/cog for a MassPoint, still
    // carries both: an object_metadata "Shape" entry AND a MassGlyph with the same name. The
    // glyph wins; the object entry must not add its mass a second time.
    const r = massTakeoff({
        objects: [bm1, {name: "mp1", type: "Shape", mass: 300, cog: [2, 0, 0]}],
        massGlyphs: [{name: "mp1", mass: 300, cog: [2, 0, 0]}],
        equipmentGlyphs: [],
        selectedNames: null,
        included: {},
    });
    assert.equal(r.totalMass, 100 + 300); // bm1 + the glyph, not the object entry as well
    const equipment = r.categories.find((c) => c.key === "equipment")!;
    assert.equal(equipment.mass, 0); // the stale "Shape" object entry contributed nothing
    const point = r.categories.find((c) => c.key === "pointMasses")!;
    assert.equal(point.mass, 300);
});

test("a category with zero mass reports a null cog, never [0, 0, 0]", () => {
    const r = massTakeoff({objects: [], massGlyphs: [], equipmentGlyphs: [], selectedNames: null, included: {}});
    for (const c of r.categories) {
        assert.equal(c.mass, 0);
        assert.equal(c.cog, null);
    }
    assert.equal(r.totalCog, null);
});
