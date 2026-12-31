// The mass on each side of a plane, for a plane that is being dragged: the parts of the mass overview
// (`massParts`) put in order once along the plane's direction, with running sums, so that moving the
// plane costs two searches and the parts it passes.
//
// A part is above the plane, below it, or cut by it. Only a cut one is looked at closely: by its mesh
// where that is closed, else roughly (`./massSplit.ts`). What touches the plane is not cut, and what
// lies in it (a point mass, a sheet) is above. What becomes of a cut part is the caller's choice
// (`CutWay`); in every one of them above + below + "not counted" is the overview.
//
// All in the scene's coordinates (model + the scene offset), which keeps the numbers small; the results
// are in the model's own. No three.js, no zustand.

import {boxCorners, cutAxes, cutBox, cutLine, cutSolid, meshExtent, type CutAxes, type CutShape, type PartAbove} from "./massSplit";
import {
    emptyAccumulators,
    MASS_CATEGORY_DEFS,
    takeoffOf,
    type MassAccumulators,
    type MassCategoryKey,
    type MassPart,
    type MassTakeoffInput,
    type MassTakeoffResult,
    type Vec3,
} from "./massTakeoff";

/** What a part the plane cuts counts as: split at the plane; on neither side; or whole, on one side. */
export type CutWay = "split" | "neither" | "above" | "below";

export interface Triangles {
    positions: ArrayLike<number>;
    indices: ArrayLike<number>;
}

/** How a part is drawn, in the scene's coordinates. */
export interface DrawnShape {
    /** The box around it (min xyz, max xyz). */
    box: ArrayLike<number>;
    /** Its triangles, read when a plane first passes the box; null when there are none to read. */
    triangles: () => Triangles | null;
}

export interface MassSides {
    /** Towards the plane's upper direction (`upperDirection`). A part that is split is in the masses
     *  of both sides and in the `count` of neither (`cut` has it). */
    above: MassTakeoffResult;
    below: MassTakeoffResult;
    /** The parts the plane cuts, in the "neither" way; empty in the others. */
    notCounted: MassTakeoffResult;
    /** Of the ticked categories: how many parts the plane cuts, */
    cut: number;
    /** how many of those went by their axis or their box: to be split, their mesh being open or unreadable;
     *  in the other ways only to be placed, for which an open mesh is as good as a closed one; */
    rough: number;
    /** and how many parts count whole where their centre of gravity is: cut or not, those of which no shape is
     *  known; and what should be split but has nothing the plane divides (a flat sheet, a line along the
     *  plane). Point masses are not in it. */
    whole: number;
}

/** 32-bit positions are off by about this share of themselves. */
const FLOAT32_ERROR = 1.2e-7;
/** What is this close to the plane touches it and is not cut: one distance for all parts, this share of the
 *  model's size (its largest coordinate in the scene, which is what 32-bit positions are as coarse as), and
 *  within these limits, metres: a single part far away must not make thin plates count as flat. */
const TOUCH_SHARE = 4 * FLOAT32_ERROR;
const TOUCH_LEAST = 1e-6;
const TOUCH_MOST = 1e-3;
/** Parts kept as cut along the direction in use, in bytes: a drag cuts mostly the same ones again. */
const KEEP_BYTES = 64 * 1024 * 1024;
const BLOCK = 256;

/** Room for the parts of one category, in the order of their lowest and of their highest point. */
interface Lane {
    key: MassCategoryKey;
    n: number;
    /** Lowest points, rising; the part of each; its highest point; and the highest of each block of those. */
    lows: Float64Array;
    lowPart: Uint32Array;
    highOf: Float64Array;
    blockHigh: Float64Array;
    /** Mass and moments of the parts from this one up (`[i * 4]` .. `+ 3`). */
    fromHere: Float64Array;
    /** Highest points, rising; and mass and moments of the parts before this one. */
    highs: Float64Array;
    before: Float64Array;
    shapeless: number;
}

interface CutPart {
    shape: CutShape | null;
    /** `shape` is not the part's own but its axis or the box it is drawn in. */
    rough: boolean;
    /** `low` and `high` are the part's own, from its mesh or its placed box. */
    measured: boolean;
    /** Where the part itself begins and ends, as `Lane` has it for its box: a plane that passes only the box
     *  does not cut it. */
    low: number;
    high: number;
}

/** The first index whose value is `>= v`. */
function search(sorted: Float64Array, v: number): number {
    let lo = 0, hi = sorted.length;
    while (lo < hi) {
        const mid = (lo + hi) >>> 1;
        if (sorted[mid] < v) lo = mid + 1;
        else hi = mid;
    }
    return lo;
}

/** The indices 0..n-1 in the rising order of `values`, and those values in that order. */
function inOrder(values: Float64Array): {order: Uint32Array; sorted: Float64Array} {
    const order = new Uint32Array(values.length);
    for (let i = 0; i < order.length; i++) order[i] = i;
    order.sort((a, b) => values[a] - values[b] || a - b);
    const sorted = new Float64Array(values.length);
    for (let i = 0; i < order.length; i++) sorted[i] = values[order[i]];
    return {order, sorted};
}

/** The parts of one take-off, ordered along one direction. Made anew when either changes; a plane that
 *  only moves asks `at` again. */
export class MassSweep {
    /** The direction, as `upperDirection` gives it. */
    readonly upper: Vec3;
    private readonly axes: CutAxes;
    private readonly lanes: Lane[] = [];
    /** What is this close to the plane touches it, metres (`TOUCH_SHARE`). */
    readonly touch: number;
    /** What the moments are about: the middle of the centres, in the scene. */
    private readonly origin: [number, number, number] = [0, 0, 0];
    /** Parts made to be cut, the ones asked for lately and the ones before those: when the first are half of
     *  `KEEP_BYTES`, the second are let go of and the first take their place. */
    private kept = new Map<number, CutPart>();
    private keptBefore = new Map<number, CutPart>();
    private keptBytes = 0;
    // Filled again for each part a plane cuts, so a drag leaves nothing behind per part.
    private readonly piece: PartAbove = {share: 0, offset: [0, 0, 0]};
    private readonly cog: [number, number, number] = [0, 0, 0];
    private readonly centre: [number, number, number] = [0, 0, 0];

    /**
     * `drawn(i)`: how `parts[i]` is drawn, null when it is not (or nothing says). `model`: the box of
     * all that is on screen (min xyz, max xyz), in the scene. `offset`: the scene's
     * coordinates less the model's.
     */
    constructor(
        private readonly parts: readonly MassPart[],
        private readonly drawn: (i: number) => DrawnShape | null,
        upper: Vec3,
        model: ArrayLike<number>,
        private readonly offset: Vec3 = [0, 0, 0],
        private readonly scoped = false,
    ) {
        this.upper = upper;
        this.axes = cutAxes(upper);
        for (const p of parts) for (let k = 0; k < 3; k++) this.origin[k] += (p.cog[k] + offset[k]) / parts.length;
        this.touch = Math.min(TOUCH_MOST, Math.max(TOUCH_LEAST, TOUCH_SHARE * largest(model)));
        const members = new Map<MassCategoryKey, number[]>(MASS_CATEGORY_DEFS.map(({key}) => [key, []]));
        parts.forEach((p, i) => members.get(p.category)!.push(i));
        for (const [key, list] of members) if (list.length) this.lanes.push(this.lane(key, list));
    }

    private lane(key: MassCategoryKey, list: number[]): Lane {
        const n = list.length;
        const low = new Float64Array(n), high = new Float64Array(n);
        const span: [number, number] = [0, 0];
        let shapeless = 0;
        for (let j = 0; j < n; j++) {
            if (!this.extent(list[j], span)) shapeless++;
            low[j] = span[0];
            high[j] = span[1];
        }
        const sumsOf = (order: Uint32Array, fromEnd: boolean): Float64Array => {
            const sums = new Float64Array((n + 1) * 4);
            for (let step = 0; step < n; step++) {
                const j = fromEnd ? n - 1 - step : step;
                const p = this.parts[list[order[j]]];
                const from = (fromEnd ? j + 1 : j) * 4, to = (fromEnd ? j : j + 1) * 4;
                sums[to] = sums[from] + p.mass;
                for (let k = 0; k < 3; k++) sums[to + 1 + k] = sums[from + 1 + k] + p.mass * (p.cog[k] + this.offset[k] - this.origin[k]);
            }
            return sums;
        };
        const byLow = inOrder(low), byHigh = inOrder(high);
        const highOf = new Float64Array(n), blockHigh = new Float64Array(Math.ceil(n / BLOCK)).fill(-Infinity);
        const lowPart = new Uint32Array(n);
        for (let j = 0; j < n; j++) {
            lowPart[j] = list[byLow.order[j]];
            highOf[j] = high[byLow.order[j]];
            const b = Math.floor(j / BLOCK);
            if (highOf[j] > blockHigh[b]) blockHigh[b] = highOf[j];
        }
        return {
            key, n, lows: byLow.sorted, lowPart, highOf, blockHigh, fromHere: sumsOf(byLow.order, true),
            highs: byHigh.sorted, before: sumsOf(byHigh.order, false), shapeless,
        };
    }

    /** Where part `i` begins and ends along the direction, less what counts as touching at either end.
     *  False when nothing is known of its shape and it should have one. From the box it is drawn in: a part a
     *  sloped plane passes the box of may still turn out not to be cut (`at`). */
    private extent(i: number, span: [number, number]): boolean {
        const p = this.parts[i], s = this.axes.s;
        const centre = this.along(p.cog, this.offset);
        const box = p.equipment?.box;
        if (box) {
            const from = this.along(box.corner, this.offset);
            let lo = from, hi = from;
            for (const e of box.edges) {
                const d = e[0] * s[0] + e[1] * s[1] + e[2] * s[2];
                if (d < 0) lo += d;
                else hi += d;
            }
            narrow(span, lo, hi, this.touch);
            return true;
        }
        const b = p.object ? this.drawn(i)?.box : undefined;
        if (b) {
            let mid = 0, half = 0;
            for (let k = 0; k < 3; k++) {
                mid += (s[k] * (b[k] + b[k + 3])) / 2;
                half += (Math.abs(s[k]) * (b[k + 3] - b[k])) / 2;
            }
            narrow(span, mid - half, mid + half, this.touch);
            return true;
        }
        const half = halfAxis(p);
        if (half) {
            const reach = Math.abs(half[0] * s[0] + half[1] * s[1] + half[2] * s[2]);
            narrow(span, centre - reach, centre + reach, this.touch);
            return true;
        }
        narrow(span, centre, centre, this.touch);
        return !p.object && !p.equipment;
    }

    private along(p: ArrayLike<number>, offset: Vec3): number {
        const s = this.axes.s;
        return s[0] * (p[0] + offset[0]) + s[1] * (p[1] + offset[1]) + s[2] * (p[2] + offset[2]);
    }

    /** Part `i` as it is cut: by its placed box, by its mesh, or roughly by its axis or the box it is drawn in. */
    private cutPart(i: number): CutPart {
        let had = this.kept.get(i);
        if (had) return had;
        had = this.keptBefore.get(i) ?? this.makeCutPart(i);
        this.keptBytes += had.shape?.bytes ?? 0;
        if (this.keptBytes > KEEP_BYTES / 2) {
            this.keptBefore = this.kept;
            this.kept = new Map();
            this.keptBytes = had.shape?.bytes ?? 0;
        }
        this.kept.set(i, had);
        return had;
    }

    private makeCutPart(i: number): CutPart {
        const p = this.parts[i];
        const span: [number, number] = [-Infinity, Infinity];
        let shape: CutShape | null = null;
        let rough = false, measured = false;
        if (p.equipment?.box) {
            const {corner, edges} = p.equipment.box;
            const o = this.offset;
            shape = cutBox(boxCorners([corner[0] + o[0], corner[1] + o[1], corner[2] + o[2]], edges), this.axes);
            measured = true;
        } else if (p.object) {
            const drawn = this.drawn(i);
            const mesh = drawn?.triangles() ?? null;
            shape = mesh && cutSolid(mesh.positions, mesh.indices, this.axes, drawn ? largest(drawn.box) * FLOAT32_ERROR : 0);
            // An open mesh too says where the part begins and ends: only its volume means nothing.
            const reach = shape ? [shape.lo, shape.hi] : mesh && meshExtent(mesh.positions, mesh.indices, this.axes.s);
            if (reach) narrow(span, reach[0], reach[1], this.touch);
            measured = !!reach;
            if (!shape) {
                rough = true;
                const half = halfAxis(p);
                if (half) shape = cutLine(this.along(p.cog, this.offset), half, this.axes.s);
                else if (drawn) shape = cutBox(boxOf(drawn.box), this.axes);
            }
        }
        return {shape, rough, measured, low: span[0], high: span[1]};
    }

    /** The two sides of the plane at `h` along the direction, in the scene's coordinates. */
    at(h: number, way: CutWay, included: MassTakeoffInput["included"]): MassSides {
        const above = emptyAccumulators(), below = emptyAccumulators(), notCounted = emptyAccumulators();
        let cut = 0, rough = 0, whole = 0;
        for (const lane of this.lanes) {
            const on = included[lane.key] ?? true;
            const k = search(lane.lows, h), j = search(lane.highs, h);
            addSums(above, lane.key, lane.fromHere, k, lane.n - k);
            addSums(below, lane.key, lane.before, j, j);
            if (on) whole += lane.shapeless;
            // What begins below the plane and does not end below it. (`k - j` of them.)
            let left = k - j;
            for (let block = 0; left > 0; block++) {
                if (lane.blockHigh[block] < h) continue;
                const end = Math.min(k, (block + 1) * BLOCK);
                for (let at = block * BLOCK; at < end; at++) {
                    if (lane.highOf[at] < h) continue;
                    left--;
                    const how = this.place(lane.lowPart[at], lane.key, h, way, above, below, notCounted);
                    // The numbers beside the total are of what the total counts.
                    if (on && how) cut++;
                    if (on && how === "rough") rough++;
                    if (on && how === "whole") whole++;
                }
            }
        }
        const model: Vec3 = [this.origin[0] - this.offset[0], this.origin[1] - this.offset[1], this.origin[2] - this.offset[2]];
        const result = (acc: MassAccumulators) => takeoffOf(acc, included, this.scoped, model);
        return {above: result(above), below: result(below), notCounted: result(notCounted), cut, rough, whole};
    }

    /** Count part `i`, whose box the plane passes. Null when the part itself turns out to be on one side. */
    private place(
        i: number, key: MassCategoryKey, h: number, way: CutWay,
        above: MassAccumulators, below: MassAccumulators, notCounted: MassAccumulators,
    ): "cut" | "rough" | "whole" | null {
        const p = this.parts[i];
        const {shape, rough, measured, low, high} = this.cutPart(i);
        const cog = this.cog;
        for (let k = 0; k < 3; k++) cog[k] = p.cog[k] + this.offset[k] - this.origin[k];
        if (low >= h || high < h) {
            (low >= h ? above : below)[key].add(cog, p.mass);
            return null;
        }
        if (way !== "split") {
            (way === "neither" ? notCounted : way === "above" ? above : below)[key].add(cog, p.mass);
            return measured ? "cut" : "rough";
        }
        if (!shape) {
            // Nothing to cut it by: whole, by its centre.
            (this.along(p.cog, this.offset) >= h ? above : below)[key].add(cog, p.mass);
            return "whole";
        }
        shape.above(h, this.piece);
        const {share, offset} = this.piece;
        const up = p.mass * share, down = p.mass - up;
        // The rest's centre lies opposite, so that the two together have the part's own centre.
        const back = down > 0 ? up / down : 0;
        const centre = this.centre;
        if (up > 0) {
            for (let k = 0; k < 3; k++) centre[k] = cog[k] + offset[k];
            above[key].add(centre, up, 0);
        }
        if (down > 0) {
            for (let k = 0; k < 3; k++) centre[k] = cog[k] - offset[k] * back;
            below[key].add(centre, down, 0);
        }
        // A line along the plane, or one that ends before it: nothing of it is on the other side.
        return !rough ? "cut" : up > 0 && down > 0 ? "rough" : "whole";
    }
}

/** `lo` to `hi` less `touch` at either end. What is no thicker than that is one point, moved up by as much:
 *  a plane it lies in has it above. (Above: the span begins at the plane or higher; below: it ends lower.) */
function narrow(span: [number, number], lo: number, hi: number, touch: number): void {
    const flat = hi - lo <= 2 * touch;
    span[0] = flat ? (lo + hi) / 2 + touch : lo + touch;
    span[1] = flat ? span[0] : hi - touch;
}

function largest(box: ArrayLike<number>): number {
    let m = 0;
    for (let k = 0; k < 6; k++) m = Math.max(m, Math.abs(box[k]));
    return m;
}

const boxOf = (b: ArrayLike<number>): Float64Array =>
    boxCorners([b[0], b[1], b[2]], [[b[3] - b[0], 0, 0], [0, b[4] - b[1], 0], [0, 0, b[5] - b[2]]]);

/** Half of a beam's axis, from its middle to its second end; null without one. */
function halfAxis(p: MassPart): Vec3 | null {
    const axis = p.object?.axis;
    if (!axis) return null;
    const half: Vec3 = [(axis[1][0] - axis[0][0]) / 2, (axis[1][1] - axis[0][1]) / 2, (axis[1][2] - axis[0][2]) / 2];
    return half[0] || half[1] || half[2] ? half : null;
}

function addSums(acc: MassAccumulators, key: MassCategoryKey, sums: Float64Array, at: number, count: number): void {
    if (!count) return;
    const a = acc[key];
    a.mass += sums[at * 4];
    for (let k = 0; k < 3; k++) a.moment[k] += sums[at * 4 + 1 + k];
    a.count += count;
}
