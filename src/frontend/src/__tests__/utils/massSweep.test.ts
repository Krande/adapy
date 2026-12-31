// The mass on each side of a section plane: by hand for shapes with a known answer, and against the
// overview for random models, planes, ticks and selections.
import assert from "node:assert/strict";
import {test} from "node:test";

import {cutAxes, cutSolid, upperDirection} from "@/utils/scene/massSplit";
import {MassSweep, type CutWay, type DrawnShape, type MassSides} from "@/utils/scene/massSweep";
import {massParts, massTakeoff, type MassObjectEntry, type MassTakeoffInput, type MassTakeoffResult, type Vec3} from "@/utils/scene/massTakeoff";

const WAYS: readonly CutWay[] = ["split", "neither", "above", "below"];
const FACES = [[0, 2, 3, 1], [4, 5, 7, 6], [0, 1, 5, 4], [2, 6, 7, 3], [0, 4, 6, 2], [1, 3, 7, 5]];

interface Mesh {positions: number[]; indices: number[]}

/** A box, as a mesher gives it: each face with corners of its own. */
function box(min: Vec3, max: Vec3, skip = -1): Mesh {
    const positions: number[] = [], indices: number[] = [];
    FACES.forEach((face, f) => {
        if (f === skip) return;
        const at = positions.length / 3;
        for (const c of face) positions.push(c & 1 ? max[0] : min[0], c & 2 ? max[1] : min[1], c & 4 ? max[2] : min[2]);
        indices.push(at, at + 1, at + 2, at, at + 2, at + 3);
    });
    return {positions, indices};
}

/** `outer` with `inner` taken out of it, all the way through or as a void: its faces turned about. */
function without(outer: Mesh, inner: Mesh): Mesh {
    const at = outer.positions.length / 3;
    const turned: number[] = [];
    for (let i = 0; i < inner.indices.length; i += 3) turned.push(inner.indices[i] + at, inner.indices[i + 2] + at, inner.indices[i + 1] + at);
    return {positions: [...outer.positions, ...inner.positions], indices: [...outer.indices, ...turned]};
}

function boundsOf(m: Mesh): number[] {
    const b = [Infinity, Infinity, Infinity, -Infinity, -Infinity, -Infinity];
    m.positions.forEach((v, i) => {
        b[i % 3] = Math.min(b[i % 3], v);
        b[(i % 3) + 3] = Math.max(b[(i % 3) + 3], v);
    });
    return b;
}

const drawnAs = (m: Mesh | null): DrawnShape | null => m && {box: boundsOf(m), triangles: () => m};

/** The box of all of a model that is drawn or weighed, in the scene. */
function modelBox(model: Model, offset: Vec3 = [0, 0, 0]): number[] {
    const at = [...model.input.objects, ...model.input.massGlyphs, ...model.input.equipmentGlyphs].flatMap((o) => o.cog.map((v, k) => v + offset[k]));
    return boundsOf({positions: [...at, ...Object.values(model.meshes).flatMap((m) => boundsOf(m))], indices: []});
}

interface Model {
    input: MassTakeoffInput;
    meshes: Record<string, Mesh>;
}

const nothing: MassTakeoffInput = {objects: [], massGlyphs: [], equipmentGlyphs: [], selectedNames: null, included: {}};

function sides(model: Model, plane: {normal: readonly number[]; constant: number}, way: CutWay = "split", offset: Vec3 = [0, 0, 0]): MassSides {
    const u = upperDirection(plane.normal);
    const l = Math.hypot(...plane.normal);
    const sign = u[0] * plane.normal[0] + u[1] * plane.normal[1] + u[2] * plane.normal[2] < 0 ? -1 : 1;
    const parts = massParts(model.input);
    const sweep = new MassSweep(parts, (i) => drawnAs(model.meshes[parts[i].object?.name ?? ""] ?? null), u, modelBox(model, offset), offset, model.input.selectedNames !== null);
    return sweep.at((-plane.constant * sign) / l, way, model.input.included);
}

const near = (got: number, want: number, eps = 1e-9, what = "") => assert.ok(Math.abs(got - want) <= eps * Math.max(1, Math.abs(want)), `${what} ${got} is not ${want}`);
const nearVec = (got: readonly number[] | null, want: readonly number[], eps = 1e-9, what = "") => {
    assert.ok(got, `${what}: there is a centre`);
    want.forEach((v, k) => near(got![k], v, eps, `${what}[${k}]`));
};
const moment = (r: {totalMass: number; totalCog: Vec3 | null}, k: number) => r.totalMass * (r.totalCog?.[k] ?? 0);

/** above + below + not counted = the overview: in total and per category, mass and moment. */
function addsUp(s: MassSides, whole: MassTakeoffResult, what: string): void {
    const all = [s.above, s.below, s.notCounted];
    const scale = Math.max(1, whole.totalMass);
    near(all.reduce((m, r) => m + r.totalMass, 0) / scale, whole.totalMass / scale, 1e-9, `${what}: mass`);
    const size = [0, 1, 2].reduce((m, k) => Math.max(m, Math.abs(moment(whole, k))), 1);
    for (let k = 0; k < 3; k++) near(all.reduce((m, r) => m + moment(r, k), 0) / size, moment(whole, k) / size, 1e-9, `${what}: moment ${k}`);
    whole.categories.forEach((c, i) => {
        near(all.reduce((m, r) => m + r.categories[i].mass, 0) / scale, c.mass / scale, 1e-9, `${what}: ${c.key}`);
        assert.ok(all.reduce((n, r) => n + r.categories[i].count, 0) <= c.count, `${what}: ${c.key} counts none twice`);
    });
}

const z = (at: number) => ({normal: [0, 0, 1], constant: -at});
const flipped = (p: {normal: readonly number[]; constant: number}) => ({normal: p.normal.map((v) => -v), constant: -p.constant});

const column: Model = {
    input: {...nothing, objects: [{name: "column", type: "Beam", mass: 300, cog: [0, 0, 3]}]},
    meshes: {column: box([-0.1, -0.1, 0], [0.1, 0.1, 6])},
};

test("a column cut at a third of its height: a third and two thirds, centred at a sixth and at two thirds", () => {
    const s = sides(column, z(2));
    near(s.below.totalMass, 100);
    near(s.above.totalMass, 200);
    nearVec(s.below.totalCog, [0, 0, 1]);
    nearVec(s.above.totalCog, [0, 0, 4]);
    assert.deepEqual([s.cut, s.rough, s.whole, s.notCounted.totalMass], [1, 0, 0, 0]);
});

test("split by its axis alone, a column's mesh being unreadable, it comes out the same and is said to be rough", () => {
    const input = {...nothing, objects: [{...column.input.objects[0], axis: [[0, 0, 6], [0, 0, 0]] as const}]};
    const s = sides({input, meshes: {}}, z(2));
    near(s.below.totalMass, 100);
    nearVec(s.below.totalCog, [0, 0, 1]);
    nearVec(s.above.totalCog, [0, 0, 4]);
    assert.deepEqual([s.cut, s.rough, s.whole], [1, 1, 0]);
});

test("a cut column counts on neither side, or whole on the one asked for", () => {
    const neither = sides(column, z(2), "neither");
    assert.deepEqual([neither.above.totalMass, neither.below.totalMass, neither.notCounted.totalMass], [0, 0, 300]);
    assert.equal(neither.notCounted.categories[0].count, 1);
    const above = sides(column, z(2), "above");
    assert.deepEqual([above.above.totalMass, above.below.totalMass, above.notCounted.totalMass], [300, 0, 0]);
    const below = sides(column, z(2), "below");
    assert.deepEqual([below.above.totalMass, below.below.totalMass, below.notCounted.totalMass], [0, 300, 0]);
});

test("what only touches the plane is not cut, in any way of counting", () => {
    for (const way of WAYS) {
        const foot = sides(column, z(0), way), top = sides(column, z(6), way);
        assert.deepEqual([foot.above.totalMass, foot.below.totalMass, foot.cut], [300, 0, 0], way);
        assert.deepEqual([top.above.totalMass, top.below.totalMass, top.cut], [0, 300, 0], way);
    }
});

test("a sloped plane that passes only the box of a part does not cut the part", () => {
    // A thin bar along x = z, inside a large box; the plane x - z = 1 passes that box beside the bar.
    const bar: Mesh = box([0, 0, 0], [0.1, 0.1, 0.1]);
    for (let i = 0; i < bar.positions.length; i += 3) if (bar.positions[i + 1] > 0.05) {
        bar.positions[i] += 10;
        bar.positions[i + 2] += 10;
    }
    const model: Model = {input: {...nothing, objects: [{name: "bar", type: "Beam", mass: 7, cog: [5, 0.05, 5]}]}, meshes: {bar}};
    const s = sides(model, {normal: [1, 0, -1], constant: -1}, "neither");
    assert.deepEqual([s.above.totalMass, s.below.totalMass, s.notCounted.totalMass, s.cut], [7, 0, 0, 0]);
    assert.equal(sides(model, {normal: [1, 0, -1], constant: 0}, "neither").notCounted.totalMass, 7);
});

test("a frame with equipment under a sloped plane, by hand", () => {
    // The plane x + z = 4 (upper side: z up). Two columns of 4 m at x = 0 and 4, a girder over them at
    // z = 4..4.2, and a 2 m cube of equipment whose centre of gravity is not its middle.
    const plane = {normal: [1, 0, 1], constant: -4};
    const model: Model = {
        input: {
            ...nothing,
            objects: [
                {name: "left", type: "Beam", mass: 40, cog: [0, 0, 2]},
                {name: "right", type: "Beam", mass: 40, cog: [4, 0, 2]},
                {name: "girder", type: "Beam", mass: 50, cog: [2, 0, 4.1]},
            ],
            equipmentGlyphs: [{name: "unit", mass: 800, cog: [2, 0, 1.5], box: {corner: [1, -1, 1], edges: [[2, 0, 0], [0, 2, 0], [0, 0, 2]]}}],
        },
        meshes: {left: box([-0.1, -0.1, 0], [0.1, 0.1, 4]), right: box([3.9, -0.1, 0], [4.1, 0.1, 4]), girder: box([0.2, -0.1, 4], [3.8, 0.1, 4.2])},
    };
    const s = sides(model, plane);
    // left: the corner beyond x + z = 4 is a wedge 0.1 x 0.1 / 2 over the 0.2 m depth; right: the wedge below, the same.
    const wedge = (40 * (0.1 * 0.1 * 0.5 * 0.2)) / (0.2 * 0.2 * 4);
    // the girder is above whole; the cube is halved, its halves centred a third of a metre from its middle.
    near(s.above.categories[2].mass, 400);
    near(s.above.totalMass, wedge + (40 - wedge) + 50 + 400);
    nearVec(s.above.categories[2].cog, [2 + 1 / 3, 0, 1.5 + 1 / 3]);
    nearVec(s.below.categories[2].cog, [2 - 1 / 3, 0, 1.5 - 1 / 3]);
    addsUp(s, massTakeoff(model.input), "frame");
});

test("a plate with a hole is split by its area without the hole", () => {
    // 4 x 2 m, with a hole of 1 x 1 m at x = 2.5..3.5: 7 m2, of which 4 left of x = 2.
    const plate = without(box([0, 0, 0], [4, 2, 0.01]), box([2.5, 0.5, 0], [3.5, 1.5, 0.01]));
    const cog: Vec3 = [(8 * 2 - 1 * 3) / 7, 1, 0.005];
    const model: Model = {input: {...nothing, objects: [{name: "plate", type: "Plate", mass: 70, cog}]}, meshes: {plate}};
    const s = sides(model, {normal: [1, 0, 0], constant: -2});
    near(s.below.totalMass, 40);
    near(s.above.totalMass, 30);
    nearVec(s.below.totalCog, [1, 1, 0.005]);
    nearVec(s.above.totalCog, [3, 1, 0.005]);
});

test("the file's centre of gravity holds: both centres are moved alike when the mesh's own is elsewhere", () => {
    const model: Model = {input: {...nothing, objects: [{...column.input.objects[0], cog: [0.5, 0, 3.3]}]}, meshes: column.meshes};
    const s = sides(model, z(2));
    nearVec(s.below.totalCog, [0.5, 0, 1.3]);
    nearVec(s.above.totalCog, [0.5, 0, 4.3]);
});

test("a mass exactly in the plane is on the upper side, and stays there when the plane is flipped", () => {
    const at: Vec3 = [1, 2, 3];
    const model: Model = {input: {...nothing, massGlyphs: [{name: "m", kind: "point", mass: 5, cog: at}]}, meshes: {}};
    for (const normal of [[0, 0, 1], [0, 1, 0], [1, 0, 0], [1, 1, 0], [1, -1, 0], [1, 2, -3], [0.6, 0, 0.8]]) {
        for (const offset of [[0, 0, 0], [-1234.5678, 77.7, 0.1]] as Vec3[]) {
            const p = {normal, constant: -normal.reduce((d, n, k) => d + n * (at[k] + offset[k]), 0)};
            for (const way of WAYS) for (const plane of [p, flipped(p)]) {
                const s = sides(model, plane, way, offset);
                assert.deepEqual([s.above.totalMass, s.below.totalMass, s.notCounted.totalMass, s.cut], [5, 0, 0, 0], `${normal} ${way}`);
            }
        }
    }
});

test("a sheet without thickness lying in the plane is above it, flipped or not; a plate of some thickness is halved", () => {
    const sheet = {positions: [0, 0, 3, 1, 0, 3, 1, 1, 3, 0, 1, 3], indices: [0, 1, 2, 0, 2, 3]};
    const objects = (cog: Vec3): MassObjectEntry[] => [{name: "sheet", type: "Plate", mass: 5, cog}];
    for (const plane of [z(3), flipped(z(3))]) for (const way of WAYS) {
        const s = sides({input: {...nothing, objects: objects([0.5, 0.5, 3])}, meshes: {sheet}}, plane, way);
        assert.deepEqual([s.above.totalMass, s.cut], [5, 0]);
    }
    const s = sides({input: {...nothing, objects: objects([0.5, 0.5, 3])}, meshes: {sheet: box([0, 0, 2.99], [1, 1, 3.01])}}, z(3));
    near(s.above.totalMass, 2.5);
});

test("the upper direction is towards +Z, for a vertical plane +Y, then +X, whichever way the normal points", () => {
    assert.deepEqual(upperDirection([0, 0, -2]), [0, 0, 1]);
    assert.deepEqual(upperDirection([5, -1, 0]), upperDirection([-5, 1, 0]));
    assert.ok(upperDirection([5, -1, 0])[1] > 0);
    assert.deepEqual(upperDirection([-1, 0, 0]), [1, 0, 0]);
});

test("a mesh with a face missing, or one turned about, is not split by volume; one inside out as a whole is", () => {
    const axes = cutAxes([0, 0, 1]);
    for (let f = 0; f < 6; f++) {
        const open = box([0, 0, 0], [0.1, 0.1, 10], f);
        assert.equal(cutSolid(open.positions, open.indices, axes, 1e-6), null, `without face ${f}`);
        const turned = box([0, 0, 0], [0.1, 0.1, 10]);
        for (const t of [f * 6, f * 6 + 3]) [turned.indices[t], turned.indices[t + 1]] = [turned.indices[t + 1], turned.indices[t]];
        assert.equal(cutSolid(turned.positions, turned.indices, axes, 1e-6), null, `face ${f} turned`);
    }
    const inside = without({positions: [], indices: []}, box([0, 0, 0], [1, 1, 1]));
    const shape = cutSolid(inside.positions, inside.indices, axes, 1e-6)!;
    const part = {share: 0, offset: [0, 0, 0] as [number, number, number]};
    shape.above(0.75, part);
    near(part.share, 0.25);
    near(part.offset[2], 0.375);
});

test("an open mesh is split by the box it is drawn in, and one with nothing to go by counts whole, both said", () => {
    const objects: MassObjectEntry[] = [{name: "open", type: "Shape", mass: 10, cog: [0.5, 0.5, 2]}, {name: "unseen", type: "Shape", mass: 3, cog: [0, 0, 5]}];
    const s = sides({input: {...nothing, objects}, meshes: {open: box([0, 0, 0], [1, 1, 4], 1)}}, z(1));
    near(s.above.totalMass, 7.5 + 3);
    assert.deepEqual([s.cut, s.rough, s.whole], [1, 1, 1]);
});

test("where nothing is split, an open mesh is placed as well as a closed one, and only an unreadable one is said to be rough", () => {
    const objects: MassObjectEntry[] = [{name: "open", type: "Shape", mass: 10, cog: [0.5, 0.5, 2]}];
    const open: Model = {input: {...nothing, objects}, meshes: {open: box([0, 0, 0], [1, 1, 4], 1)}};
    const unreadable: Model = {input: {...nothing, objects: [{...column.input.objects[0], axis: [[0, 0, 6], [0, 0, 0]]}]}, meshes: {}};
    for (const way of ["neither", "above", "below"] as const) {
        const s = sides(open, z(1), way), t = sides(unreadable, z(2), way);
        assert.deepEqual([s.cut, s.rough, s.whole], [1, 0, 0], way);
        assert.deepEqual([t.cut, t.rough, t.whole], [1, 1, 0], way);
    }
});

test("what the plane cuts but cannot divide counts whole by its centre, and is not said to be split", () => {
    // A flat sheet standing across the plane, and an open beam the plane passes lengthwise beside its axis.
    const sheet: MassObjectEntry = {name: "sheet", type: "Plate", mass: 8, cog: [1, 0, 2]};
    const beam: MassObjectEntry = {name: "beam", type: "Beam", mass: 5, cog: [5, 0, 1.5], axis: [[0, 0, 1.5], [10, 0, 1.5]]};
    const meshes = {
        sheet: {positions: [0, 0, 0, 2, 0, 0, 2, 0, 4, 0, 0, 4], indices: [0, 1, 2, 0, 2, 3]},
        beam: box([0, -0.5, 0.5], [10, 0.5, 2.5], 1),
    };
    const model: Model = {input: {...nothing, objects: [sheet, beam]}, meshes};
    const s = sides(model, z(1));
    assert.deepEqual([s.above.totalMass, s.below.totalMass, s.cut, s.rough, s.whole], [13, 0, 2, 0, 2]);
    const neither = sides(model, z(1), "neither");
    assert.deepEqual([neither.notCounted.totalMass, neither.cut, neither.rough, neither.whole], [13, 2, 0, 0]);
});

/** A small generator with a seed: a failing case can be run again. */
function random(seed: number): () => number {
    let a = seed;
    return () => {
        a = (a + 0x6d2b79f5) | 0;
        let t = Math.imul(a ^ (a >>> 15), 1 | a);
        t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
        return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
}

function randomModel(r: () => number, n: number, far: number): Model {
    const v = (size: number): Vec3 => [r() * size, r() * size, r() * size];
    const plus = (a: Vec3, b: Vec3): Vec3 => [a[0] + b[0], a[1] + b[1], a[2] + b[2]];
    const base: Vec3 = [far, -far / 2, far / 10];
    const objects: MassObjectEntry[] = [], meshes: Record<string, Mesh> = {};
    for (let i = 0; i < n; i++) {
        const name = `o${i}`, min = plus(base, v(20)), max = plus(min, plus(v(4), [0.01, 0.01, 0.01]));
        const type = ["Beam", "Plate", "Shape", "Other"][i % 4];
        const cog: Vec3 = [0, 1, 2].map((k) => min[k] + (max[k] - min[k]) * (0.3 + 0.4 * r())) as unknown as Vec3;
        objects.push({name, type, mass: r() * 1000, cog, axis: i % 8 === 0 ? [min, max] : undefined});
        if (i % 5) meshes[name] = box(min, max, i % 7 === 0 ? 2 : -1);
    }
    const massGlyphs = Array.from({length: 20}, (_, i) => ({name: `m${i}`, kind: ["point", "design", "equipment"][i % 3], mass: r() * 500, cog: plus(base, v(20))}));
    // One shares an object's name: it takes that object's place in every sum.
    massGlyphs[0].name = "o1";
    const equipmentGlyphs = Array.from({length: 10}, (_, i) => {
        const corner = plus(base, v(20));
        return {name: `e${i}`, mass: r() * 5000, cog: plus(corner, v(2)), box: {corner, edges: [[2, 1, 0], [-1, 2, 0], [0, 0, 1 + r()]] as [Vec3, Vec3, Vec3]}};
    });
    return {input: {objects, massGlyphs, equipmentGlyphs, selectedNames: null, included: {}}, meshes};
}

test("above + below + not counted = the overview, for random planes, ticks and selections, near the origin and far from it", () => {
    for (const [seed, far] of [[1, 0], [2, 0], [3, 400000]]) {
        const r = random(seed);
        const model = randomModel(r, 300, far);
        const names = [...model.input.objects, ...model.input.massGlyphs, ...model.input.equipmentGlyphs].map((o) => o.name!);
        for (let round = 0; round < 40; round++) {
            const normal = round % 4 === 0 ? [[1, 0, 0], [0, -1, 0], [0, 0, 1]][round % 3] : [r() - 0.5, r() - 0.5, r() - 0.5];
            const through: Vec3 = [far + r() * 20, -far / 2 + r() * 20, far / 10 + r() * 20];
            const plane = {normal, constant: -(normal[0] * through[0] + normal[1] * through[1] + normal[2] * through[2])};
            const included = Object.fromEntries(["beams", "plates", "equipment", "pointMasses", "designMasses", "other"].map((k) => [k, r() > 0.3]));
            const selectedNames = round % 2 ? new Set(names.filter(() => r() > 0.5)) : null;
            const input = {...model.input, included, selectedNames};
            const whole = massTakeoff(input);
            for (const way of WAYS) {
                const s = sides({input, meshes: model.meshes}, plane, way);
                addsUp(s, whole, `seed ${seed}, round ${round}, ${way}`);
                assert.equal(s.notCounted.totalMass === 0 || way === "neither", true);
                const back = sides({input, meshes: model.meshes}, flipped(plane), way);
                assert.deepEqual(back, s, "flipping the plane changes nothing");
            }
        }
    }
});

test("no object is on two sides: each one, alone, is whole on one, or split into two shares that make it up", () => {
    const model = randomModel(random(11), 120, 0);
    const parts = massParts(model.input);
    const seen = {above: 0, below: 0, cut: 0};
    for (const normal of [[0, 0, 1], [0, -1, 0], [1, 2, -3], [-0.3, 0.1, 0.9]]) {
        const u = upperDirection(normal);
        for (const p of parts) {
            const mesh = drawnAs(model.meshes[p.object?.name ?? ""] ?? null);
            const sweep = new MassSweep([p], () => mesh, u, modelBox(model));
            const h = 10 * (u[0] + u[1] + u[2]);
            const of = (way: CutWay) => {
                const s = sweep.at(h, way, {});
                return [s.above.totalMass, s.below.totalMass, s.notCounted.totalMass];
            };
            const neither = of("neither"), split = of("split");
            const side = neither.indexOf(p.mass);
            assert.deepEqual(neither, [0, 1, 2].map((k) => (k === side ? p.mass : 0)));
            assert.deepEqual(of("above"), side === 1 ? [0, p.mass, 0] : [p.mass, 0, 0]);
            assert.deepEqual(of("below"), side === 0 ? [p.mass, 0, 0] : [0, p.mass, 0]);
            if (side < 2) assert.deepEqual(split, neither);
            else {
                assert.ok(split[0] >= 0 && split[1] >= 0 && split[2] === 0);
                near(split[0] + split[1], p.mass);
            }
            if (!p.object && !p.equipment) assert.ok(side < 2, "a point mass is never cut");
            seen[(["above", "below", "cut"] as const)[side]]++;
        }
    }
    assert.ok(Math.min(seen.above, seen.below, seen.cut) > 20, JSON.stringify(seen));
});

test("a plate the plane passes the thickness of is cut in every way; one whose face is in the plane in none, sloped or level, flipped or not", () => {
    // A plate 20 mm thick square to `n`, its middle `from` the point (1, 2, 3) along `n`.
    const plate = (n: Vec3, from: number): Model => {
        const {t, w} = cutAxes(n);
        const m = box([-0.01, -1, -1], [0.01, 1, 1]);
        const at: Vec3 = [1 + n[0] * from, 2 + n[1] * from, 3 + n[2] * from];
        for (let i = 0; i < m.positions.length; i += 3) {
            const [a, b, c] = m.positions.slice(i, i + 3);
            for (let k = 0; k < 3; k++) m.positions[i + k] = at[k] + n[k] * a + t[k] * b + w[k] * c;
        }
        return {input: {...nothing, objects: [{name: "p", type: "Plate", mass: 8, cog: at}]}, meshes: {p: m}};
    };
    for (const n of [[0, 0, 1], [0.6, 0, 0.8], upperDirection([1, -2, 3])] as Vec3[]) {
        const p = {normal: n, constant: -(n[0] + 2 * n[1] + 3 * n[2])};
        for (const plane of [p, flipped(p)]) {
            for (const [way, want] of [["split", [4, 4, 0]], ["neither", [0, 0, 8]], ["above", [8, 0, 0]], ["below", [0, 8, 0]]] as [CutWay, number[]][]) {
                const read = (from: number) => {
                    const s = sides(plate(n, from), plane, way);
                    return [s.above.totalMass, s.below.totalMass, s.notCounted.totalMass];
                };
                read(0).forEach((v, k) => near(v, want[k], 1e-9, `${n} ${way}`));
                assert.deepEqual(read(0.01), [8, 0, 0], `${n} ${way}: resting on the plane`);
                assert.deepEqual(read(-0.01), [0, 8, 0], `${n} ${way}: hanging under it`);
            }
        }
    }
});

test("an open mesh a sloped plane passes only the box of is not cut", () => {
    const wedge = {positions: [0, 0, 0, 10, 0, 10, 10, 1, 10, 0, 1, 0], indices: [0, 1, 2, 0, 2, 3]};
    const model: Model = {input: {...nothing, objects: [{name: "o", type: "Shape", mass: 7, cog: [5, 0.5, 5]}]}, meshes: {o: wedge}};
    for (const way of WAYS) {
        const s = sides(model, {normal: [1, 0, -1], constant: -1}, way);
        assert.deepEqual([s.above.totalMass, s.below.totalMass, s.notCounted.totalMass, s.cut], [7, 0, 0, 0], way);
    }
});

test("touching is one distance, by the model's size and within limits", () => {
    const at = (x: number) => new MassSweep([], () => null, [0, 0, 1], [0, 0, 0, x, 0, 0]).touch;
    assert.equal(at(0.1), 1e-6);
    near(at(100) / 4.8e-5, 1);
    assert.equal(at(1e6), 1e-3);
});

test("one sweep asked for many planes answers as a new one for each", () => {
    const model = randomModel(random(7), 1500, 0);
    const parts = massParts(model.input);
    const make = () => new MassSweep(parts, (i) => drawnAs(model.meshes[parts[i].object?.name ?? ""] ?? null), upperDirection([1, 2, 3]), modelBox(model));
    const kept = make();
    for (let h = -2; h < 40; h += 1.7) assert.deepEqual(kept.at(h, "split", {}), make().at(h, "split", {}));
});

test("the scene's offset moves nothing: the same numbers for the same plane of the model", () => {
    const offset: Vec3 = [-10, 5.5, 3];
    const model = randomModel(random(9), 200, 0);
    const moved: Model = {
        input: model.input,
        meshes: Object.fromEntries(Object.entries(model.meshes).map(([k, m]) => [k, {...m, positions: m.positions.map((v, i) => v + offset[i % 3])}])),
    };
    const normal = [1, -2, 0.5], constant = -3;
    const here = sides(model, {normal, constant});
    const there = sides(moved, {normal, constant: constant - normal.reduce((d, n, k) => d + n * offset[k], 0)}, "split", offset);
    near(there.above.totalMass, here.above.totalMass);
    nearVec(there.above.totalCog, here.above.totalCog!);
    nearVec(there.below.totalCog, here.below.totalCog!);
});
