import {describe, it} from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {fileURLToPath} from "node:url";
import path from "node:path";

import {loadFeaStatics, parseFeaStatics, type FeaStaticsData} from "../../services/feaStatics";

// The file and what is in it come from the Python writer (`scripts/codegen/gen_statics_fixture.py`; a pytest
// asserts they are current), so the two sides cannot drift apart unseen.
const DIR = path.join(path.dirname(fileURLToPath(import.meta.url)), "..", "fixtures", "statics");
const expected = JSON.parse(readFileSync(path.join(DIR, "statics.expected.json"), "utf-8"));

function fixture(): ArrayBuffer {
    const buf = readFileSync(path.join(DIR, "statics.bin"));
    return buf.buffer.slice(buf.byteOffset, buf.byteOffset + buf.byteLength) as ArrayBuffer;
}

/** NaN as null, as the expected values have it. */
const flat = (values: ArrayLike<number>) => Array.from(values, (v) => (Number.isNaN(v) ? null : v));

function parsed(): FeaStaticsData {
    const statics = parseFeaStatics(fixture());
    assert.ok(statics.covered);
    return statics;
}

/** A file of `version` with one case and one combination, both with `check`, and nothing in its arrays. */
function minimalFile(version: number, check: unknown): ArrayBuffer {
    const table = (type: string, ...shape: number[]) => ({offset: 0, type, shape});
    const header = {
        covered: true,
        units: null,
        element_mass: table("f32", 0),
        lines: {n_axes: 0, elements: table("u32", 0), ends: table("f32", 0, 6)},
        faces: {elements: table("u32", 0), nodes: table("u32", 0, 4)},
        point_masses: {nodes: table("u32", 0), values: table("f32", 0, 3)},
        left_out: [],
        cases: [{n: 1, name: "", acceleration: null, reactions: null, left_out: [], check}],
        combinations: [{n: 2, name: "", terms: [[1, 2]], check}],
        refused: [],
    };
    const json = JSON.stringify(header);
    const text = new TextEncoder().encode(json.padEnd(Math.ceil(json.length / 4) * 4));
    const bytes = new Uint8Array(16 + text.length);
    const view = new DataView(bytes.buffer);
    view.setUint32(0, 0x54534641, true);
    view.setUint32(4, version, true);
    view.setUint32(8, text.length, true);
    bytes.set(text, 16);
    return bytes.buffer;
}

const entry = {url: "fea.statics.bin", bytes: 1, version: 2, covered: true};

describe("parseFeaStatics", () => {
    it("reads what the model carries once", () => {
        const s = parsed();
        assert.deepEqual(flat(s.elementMass), expected.elementMass);
        assert.equal(s.lines.nAxes, expected.nAxes);
        assert.deepEqual(flat(s.lines.elements), expected.lineElements);
        assert.deepEqual(flat(s.lines.ends), expected.lineEnds);
        assert.deepEqual(flat(s.faces.elements), expected.faceElements);
        assert.deepEqual(flat(s.faces.nodes), expected.faceNodes);
        assert.deepEqual(flat(s.pointMasses.nodes), expected.massNodes);
        assert.deepEqual(flat(s.pointMasses.values), expected.massValues);
        assert.deepEqual(s.units, expected.units);
        assert.deepEqual(s.left_out, expected.left_out);
        assert.deepEqual(s.refused, expected.refused);
        assert.deepEqual(s.combinations, expected.combinations);
    });

    it("reads every kind of load of a case", () => {
        const c = parsed().cases[0];
        const want = expected.full;
        assert.deepEqual(c.acceleration, want.acceleration);
        assert.deepEqual(flat(c.nodalLoads.nodes), want.loadNodes);
        assert.deepEqual(flat(c.nodalLoads.values), want.loadValues);
        assert.deepEqual(flat(c.lineLoads.lines), want.lineRows);
        assert.deepEqual(flat(c.lineLoads.values), want.lineValues);
        assert.deepEqual(flat(c.pressures.uniform.faces), want.uniformFaces);
        assert.deepEqual(flat(c.pressures.uniform.values), want.uniformValues);
        assert.deepEqual(flat(c.pressures.varying.faces), want.varyingFaces);
        assert.deepEqual(flat(c.pressures.varying.values), want.varyingValues);
        assert.deepEqual(flat(c.tractions.faces), want.tractionFaces);
        assert.deepEqual(flat(c.tractions.values), want.tractionValues);
        assert.ok(c.reactions);
        assert.deepEqual(flat(c.reactions.nodes), want.reactionNodes);
        assert.deepEqual(flat(c.reactions.values), want.reactionValues);
        assert.deepEqual(flat(c.springs.nodes), want.springNodes);
        assert.deepEqual(flat(c.springs.values), want.springValues);
        assert.deepEqual(c.solver, want.solver);
        assert.deepEqual(c.check, expected.checks[0]);
    });

    it("tells a part that is missing from one that is empty", () => {
        const c = parsed().cases[1];
        assert.equal(c.reactions, null);
        assert.deepEqual(c.step, expected.partStep);
        assert.equal(parsed().cases[0].step, null);
        assert.equal(c.acceleration, null);
        assert.equal(c.nodalLoads.nodes.length, 0);
        assert.equal(c.springs.nodes.length, 0);
        assert.deepEqual(c.left_out, expected.partLeftOut);
        assert.deepEqual(c.check, expected.checks[1]);
        assert.equal(c.check?.complete, false);
    });

    it("reads a version 1 file as one without spring forces", () => {
        const check = {about: [0, 0, 0], inertia: [0, 0, 0, 0, 0, 0], complete: true, reasons: []};
        const s = parseFeaStatics(minimalFile(1, check));
        assert.ok(s.covered);
        assert.equal(s.cases[0].springs.nodes.length, 0);
        assert.deepEqual(s.cases[0].check?.springs, [0, 0, 0, 0, 0, 0]);
        assert.deepEqual(s.combinations[0].check?.springs, [0, 0, 0, 0, 0, 0]);
    });

    for (const version of [1, 2]) {
        it(`keeps a check that was not made as null, in version ${version}`, () => {
            const s = parseFeaStatics(minimalFile(version, null));
            assert.ok(s.covered);
            assert.equal(s.cases[0].check, null);
            assert.equal(s.combinations[0].check, null);
        });
    }

    it("refuses another file, another version and a file cut short", () => {
        const other = fixture();
        new DataView(other).setUint32(0, 0x12345678, true);
        assert.throws(() => parseFeaStatics(other), /bad magic/);
        const newer = fixture();
        new DataView(newer).setUint32(4, 3, true);
        assert.throws(() => parseFeaStatics(newer), /version 3, expected 1 or 2/);
        const whole = fixture();
        assert.throws(() => parseFeaStatics(whole.slice(0, whole.byteLength - 4)), /cut short/);
        assert.throws(() => parseFeaStatics(whole.slice(0, 40)), /cut short/);
        assert.throws(() => parseFeaStatics(new ArrayBuffer(4)), /too small/);
    });
});

describe("loadFeaStatics", () => {
    it("fetches the file the manifest names", async () => {
        const asked: string[] = [];
        const statics = await loadFeaStatics(
            async (url) => {
                asked.push(url);
                return fixture();
            },
            {statics: entry},
        );
        assert.deepEqual(asked, ["fea.statics.bin"]);
        assert.ok(statics?.covered);
    });

    it("gives null for a bake without the file, and the reason for one that is not covered", async () => {
        const never = async () => assert.fail("nothing to fetch");
        assert.equal(await loadFeaStatics(never, {}), null);
        const reason = "an eigenvalue analysis: a mode has no size of its own";
        assert.deepEqual(await loadFeaStatics(never, {statics: {...entry, covered: false, reason}}), {
            covered: false,
            reason,
        });
    });
});
