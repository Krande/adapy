// AFST (Adapy Fea STatics) sidecar: what acts on the model in each static case.
//
// The force one side of a plane gets from the other is minus the sum of everything outside
// that acts on it: mass times the acceleration field, the applied loads, the supports'
// reactions and the forces of springs to ground. The file holds those four; ada.fem.results.artefacts.statics writes it and
// describes it, and both sides test against one fixture
// (`scripts/codegen/gen_statics_fixture.py`).
//
//   bytes  content
//   0..3   magic = "AFST"
//   4..7   uint32 little-endian, version (=3; 2 is the same without the accelerations that differ over the model,
//          1 without the springs' forces too)
//   8..11  uint32 little-endian, length of the JSON header
//   12..15 4-byte zero pad
//   16..   the JSON header, padded to 4 bytes, then the arrays it names
//
// Three answers that are not the same, and that must not look alike:
//   * `loadFeaStatics` gives null: baked before the file existed, bake again for it;
//   * `covered: false`: the result has no such data, `reason` says why;
//   * a case's `reactions: null`, or an entry of `left_out`: this part is missing. Never a zero.

import type {FeaManifest} from "./api/fea";
import type {FeaFetcher} from "./fea/feaFetcher";

const MAGIC = 0x54534641; // "AFST" little-endian
const HEADER_BYTES = 16;
const VERSIONS = [1, 2, 3];

export type Vec3 = [number, number, number];
/** Force and moment: `[fx, fy, fz, mx, my, mz]`. */
export type Vec6 = [number, number, number, number, number, number];

/** `count` things of one `kind` that the file does not hold. */
export interface FeaStaticsLeftOut {
    kind: string;
    count: number;
    why: string;
    /** It matters only to a case with an acceleration. */
    mass_only?: boolean;
}

/** The sum over the whole model, moments about `about`. It must be zero. */
export interface FeaStaticsCheck {
    about: Vec3;
    /** Mass times acceleration. */
    inertia: Vec6;
    loads: Vec6;
    reactions: Vec6 | null;
    /** The forces of springs to ground. */
    springs: Vec6;
    left_over: Vec6;
    /** The sizes of all single forces, and of all single moments, added up: what `left_over` is measured against. */
    force_scale: number;
    moment_scale: number;
    /** Reactions there, nothing left out, at most 0.1 % left over. */
    complete: boolean;
    /** Why not. */
    reasons: string[];
}

export interface FeaStaticsCase {
    n: number;
    name: string;
    /** Where the case's results are. null: at the manifest steps of value `n`. Else at the `k`-th step (from 0) of
     *  value `value`, in the fields whose names start with `fields`. */
    step: {fields: string; value: number; k: number} | null;
    /** The whole model's. `rigidAcceleration` and `nodalAccelerations` add to it: `accelerationField` has all three, and
     *  `isAccelerated` says whether there is any. */
    acceleration: Vec3 | null;
    /** A rigid body's: at `r` it is `linear + angular x (r - point)`. */
    rigidAcceleration: {point: Vec3; linear: Vec3; angular: Vec3} | null;
    /** Rows of the mesh's points, and 3 values each; a node that is not named has none. `nodes` null: all points, in
     *  order. Linear between an element's corners: `elementInertia`. */
    nodalAccelerations: {nodes: Uint32Array | null; values: Float32Array} | null;
    /** Rows of the mesh's points, and 6 values each. A node may be there more than once. */
    nodalLoads: {nodes: Uint32Array; values: Float32Array};
    /** Rows of `lines`, and 6 values each: force per length at the first and the second end, linear between. */
    lineLoads: {lines: Uint32Array; values: Float32Array};
    /** Rows of `faces`. `uniform` has one value each, `varying` four (a triangle uses three). A positive one pushes
     *  along the right-hand normal of the face's nodes. */
    pressures: {
        uniform: {faces: Uint32Array; values: Float32Array};
        varying: {faces: Uint32Array; values: Float32Array};
    };
    /** Rows of `faces`, and 4 x 3 values each: force per area at each corner. */
    tractions: {faces: Uint32Array; values: Float32Array};
    /** The supports' force and moment on the structure; null when the result has none. */
    reactions: {nodes: Uint32Array; values: Float32Array} | null;
    /** The force and moment on the structure of each spring to ground: it holds the model as a support does, and is not
     *  in `reactions`. Empty: the model has none, or `left_out` lists them. */
    springs: {nodes: Uint32Array; values: Float32Array};
    left_out: FeaStaticsLeftOut[];
    /** The solver's own sums, moments about the origin, where the source has them. */
    solver: {loads?: Vec6; reactions?: Vec6} | null;
    /** null: the sum was not made, which says nothing about the case. */
    check: FeaStaticsCheck | null;
}

export interface FeaStaticsCombination {
    n: number;
    name: string;
    /** `[basic case, factor]`. */
    terms: [number, number][];
    /** The sum of the reactions the source has for the combination itself, moments about the origin. */
    stored_reactions?: Vec6;
    /** null: the sum was not made. */
    check: FeaStaticsCheck | null;
}

export interface FeaStaticsData {
    covered: true;
    /** null: not known. */
    units: {length: string; force: string; length_to_si: number; force_to_si: number} | null;
    /** Spread evenly over each element, in the order of `fea.mesh.elements.bin`. NaN: not known. */
    elementMass: Float32Array;
    /** Per line its element's row and its end points (6 values). The first `nAxes` are the line elements themselves,
     *  offsets included; the others carry line loads only. */
    lines: {nAxes: number; elements: Uint32Array; ends: Float32Array};
    /** Per loaded face its element's row and four nodes (a triangle repeats its last). */
    faces: {elements: Uint32Array; nodes: Uint32Array};
    /** Rows of the mesh's points, and the mass in x, y and z. */
    pointMasses: {nodes: Uint32Array; values: Float32Array};
    left_out: FeaStaticsLeftOut[];
    cases: FeaStaticsCase[];
    combinations: FeaStaticsCombination[];
    /** Cases of the result that cannot be added up, and why. */
    refused: {n: number; name: string; reason: string}[];
}

export type FeaStatics = FeaStaticsData | {covered: false; reason: string};

interface ArrayRef {
    offset: number;
    type: "u32" | "f32";
    shape: number[];
}

/** The file's content; the arrays are views on `buf`. Throws on a file that is not one, of another version, or cut
 *  short. */
export function parseFeaStatics(buf: ArrayBuffer): FeaStatics {
    if (buf.byteLength < HEADER_BYTES) throw new Error(`statics: too small (${buf.byteLength} bytes)`);
    const dv = new DataView(buf);
    const magic = dv.getUint32(0, true);
    if (magic !== MAGIC) throw new Error(`statics: bad magic 0x${magic.toString(16)}`);
    const version = dv.getUint32(4, true);
    if (!VERSIONS.includes(version)) {
        throw new Error(`statics: version ${version}, expected ${VERSIONS.join(" or ")}`);
    }
    const start = HEADER_BYTES + dv.getUint32(8, true);
    if (buf.byteLength < start) throw new Error("statics: header cut short");
    const header = JSON.parse(new TextDecoder().decode(new Uint8Array(buf, HEADER_BYTES, start - HEADER_BYTES)));
    if (!header.covered) return {covered: false, reason: String(header.reason)};

    const span = (ref: ArrayRef, type: ArrayRef["type"]): [number, number] => {
        const count = ref.shape.reduce((a, b) => a * b, 1);
        if (ref.type !== type) throw new Error(`statics: an array of ${ref.type}, expected ${type}`);
        if (buf.byteLength < start + ref.offset + 4 * count) throw new Error("statics: payload cut short");
        return [start + ref.offset, count];
    };
    const u32 = (ref?: ArrayRef) => (ref ? new Uint32Array(buf, ...span(ref, "u32")) : new Uint32Array(0));
    const f32 = (ref?: ArrayRef) => (ref ? new Float32Array(buf, ...span(ref, "f32")) : new Float32Array(0));
    const onNodes = (t?: {nodes: ArrayRef; values: ArrayRef}) => ({nodes: u32(t?.nodes), values: f32(t?.values)});
    const onFaces = (t?: {faces: ArrayRef; values: ArrayRef}) => ({faces: u32(t?.faces), values: f32(t?.values)});

    // A version 1 file has no spring force to add up.
    const checked = (check: FeaStaticsCheck | null): FeaStaticsCheck | null =>
        check && {...check, springs: check.springs ?? [0, 0, 0, 0, 0, 0]};

    return {
        covered: true,
        units: header.units,
        elementMass: f32(header.element_mass),
        lines: {nAxes: header.lines.n_axes, elements: u32(header.lines.elements), ends: f32(header.lines.ends)},
        faces: {elements: u32(header.faces.elements), nodes: u32(header.faces.nodes)},
        pointMasses: onNodes(header.point_masses),
        left_out: header.left_out,
        // eslint-disable-next-line @typescript-eslint/no-explicit-any
        cases: header.cases.map((c: any): FeaStaticsCase => ({
            n: c.n,
            name: c.name,
            step: c.step ?? null,
            acceleration: c.acceleration,
            rigidAcceleration: c.rigid_acceleration ?? null,
            nodalAccelerations: c.nodal_accelerations
                ? {
                      nodes: c.nodal_accelerations.nodes ? u32(c.nodal_accelerations.nodes) : null,
                      values: f32(c.nodal_accelerations.values),
                  }
                : null,
            nodalLoads: onNodes(c.nodal_loads),
            lineLoads: {lines: u32(c.line_loads?.lines), values: f32(c.line_loads?.values)},
            pressures: {uniform: onFaces(c.pressures?.uniform), varying: onFaces(c.pressures?.varying)},
            tractions: onFaces(c.tractions),
            reactions: c.reactions ? onNodes(c.reactions) : null,
            springs: onNodes(c.springs),
            left_out: c.left_out,
            solver: c.solver ?? null,
            check: checked(c.check),
        })),
        combinations: header.combinations.map((c: FeaStaticsCombination) => ({...c, check: checked(c.check)})),
        refused: header.refused,
    };
}

type Acceleration = Pick<FeaStaticsCase, "acceleration" | "rigidAcceleration" | "nodalAccelerations">;

/** Whether the case has an acceleration of any kind: only then does a mass, or a `mass_only` entry of `left_out`,
 *  matter to it. */
export function isAccelerated(c: Acceleration): boolean {
    return c.acceleration !== null || c.rigidAcceleration !== null || c.nodalAccelerations !== null;
}

const cross = (a: ArrayLike<number>, b: ArrayLike<number>): Vec3 => [
    a[1] * b[2] - a[2] * b[1],
    a[2] * b[0] - a[0] * b[2],
    a[0] * b[1] - a[1] * b[0],
];

/** The case's acceleration, all its parts added up, as a function of a place and of the mesh point (row) it belongs
 *  to. `nPoints`: the mesh's. For an end of a line element give the end itself from `lines.ends` and the node it hangs
 *  on; for a point mass its node. A combination adds up the forces of its cases, each times its factor. */
export function accelerationField(c: Acceleration, nPoints: number): (at: ArrayLike<number>, node: number) => Vec3 {
    const {acceleration: uniform, rigidAcceleration: rigid, nodalAccelerations: given} = c;
    let nodal = given?.values;
    if (given?.nodes) {
        nodal = new Float32Array(3 * nPoints);
        for (let i = 0; i < given.nodes.length; i++) {
            nodal.set(given.values.subarray(3 * i, 3 * i + 3), 3 * given.nodes[i]);
        }
    }
    return (at, node) => {
        const a: Vec3 = uniform ? [...uniform] : [0, 0, 0];
        const {point, linear, angular} = rigid ?? {};
        const turn = point && angular && cross(angular, [at[0] - point[0], at[1] - point[1], at[2] - point[2]]);
        for (let d = 0; d < 3; d++) a[d] += (linear?.[d] ?? 0) + (turn?.[d] ?? 0) + (nodal?.[3 * node + d] ?? 0);
        return a;
    };
}

export type ElementShape = "line" | "triangle" | "quad" | "tetra" | "pyramid" | "wedge" | "hexahedron";

/** Each shape's corners as those of a line, a quad or a hexahedron, some of them more than once. */
const AS_REGULAR: Record<ElementShape, readonly number[]> = {
    line: [0, 1],
    triangle: [0, 1, 2, 2],
    quad: [0, 1, 2, 3],
    tetra: [0, 1, 2, 2, 3, 3, 3, 3],
    pyramid: [0, 1, 2, 3, 4, 4, 4, 4],
    wedge: [0, 1, 2, 2, 3, 4, 5, 5],
    hexahedron: [0, 1, 2, 3, 4, 5, 6, 7],
};
const SIGNS = [[-1, -1, -1], [1, -1, -1], [1, 1, -1], [-1, 1, -1], [-1, -1, 1], [1, -1, 1], [1, 1, 1], [-1, 1, 1]];
/** Gauss points and weights along one direction: exact for a line, for a flat quad and for a hexahedron. */
const TWO = [[-Math.sqrt(1 / 3), 1], [Math.sqrt(1 / 3), 1]];
const THREE = [[-Math.sqrt(3 / 5), 5 / 9], [0, 8 / 9], [Math.sqrt(3 / 5), 5 / 9]];

/** Force and moment (about `about`) on the structure of an element whose `mass` is spread evenly over it and whose
 *  acceleration is linear between its corners. `corners` and `accelerations` (`accelerationField`) have 3 values a
 *  corner, corners in the mesh's order (of a second-order element the corners only).
 *
 *  Exact for lines, triangles, flat quads and solids. A warped quad's force is off by at most 1e-4 of mass times
 *  acceleration, and its moment by 3e-4 of that times its diagonal, up to a lean of 0.1 of the normals at its corners;
 *  the case's `left_out` counts those beyond, and folded shapes. The same sums as
 *  `ada.fem.results.artefacts.inertia`, tested with one fixture. */
export function elementInertia(
    shape: ElementShape,
    corners: ArrayLike<number>,
    accelerations: ArrayLike<number>,
    mass: number,
    about: Vec3,
): Vec6 {
    const slots = AS_REGULAR[shape];
    const dims = Math.log2(slots.length);
    const rule = dims === 3 ? THREE : TWO;
    const sum = [0, 0, 0, 0, 0, 0];
    let size = 0;
    for (let g = 0; g < rule.length ** dims; g++) {
        const along = [0, 1, 2].slice(0, dims).map((d) => rule[Math.floor(g / rule.length ** d) % rule.length]);
        const at = [0, 0, 0];
        const a = [0, 0, 0];
        const slopes = along.map(() => [0, 0, 0]);
        slots.forEach((slot, c) => {
            const factors = along.map(([x], d) => (1 + x * SIGNS[c][d]) / 2);
            const share = factors.reduce((p, f) => p * f, 1);
            for (let k = 0; k < 3; k++) {
                const x = corners[3 * slot + k];
                at[k] += share * (x - about[k]);
                a[k] += share * accelerations[3 * slot + k];
                for (let d = 0; d < dims; d++) {
                    slopes[d][k] += x * factors.reduce((p, f, e) => p * (e === d ? SIGNS[c][d] / 2 : f), 1);
                }
            }
        });
        const normal = dims > 1 ? cross(slopes[0], slopes[1]) : slopes[0];
        const measure =
            dims === 3
                ? normal[0] * slopes[2][0] + normal[1] * slopes[2][1] + normal[2] * slopes[2][2]
                : Math.hypot(...normal);
        const weight = along.reduce((p, [, w]) => p * w, measure);
        size += weight;
        [...a, ...cross(at, a)].forEach((v, k) => (sum[k] += weight * v));
    }
    return sum.map((v) => (size !== 0 ? (mass * v) / size : 0)) as Vec6;
}

/** The statics of the result `manifest` describes, fetched now: call it when something asks for them, not when the
 *  result opens. null: the result was baked before the file existed. Rejects when the file cannot be fetched or read. */
export async function loadFeaStatics(
    fetcher: FeaFetcher,
    manifest: Pick<FeaManifest, "statics">,
): Promise<FeaStatics | null> {
    const entry = manifest.statics;
    if (!entry) return null;
    // The manifest says so already: nothing to fetch.
    if (!entry.covered) return {covered: false, reason: entry.reason ?? "not covered"};
    return parseFeaStatics(await fetcher(entry.url));
}
