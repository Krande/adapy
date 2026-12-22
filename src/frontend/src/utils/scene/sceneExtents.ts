// Scene extents: find the body of a model and the geometry stray from it (no three.js, no DOM).
//
// Some published models carry geometry far from the real model: a group exported in local
// coordinates, without its owner's transform, lands near the origin hundreds of metres away and
// wrecks fit-to-view and navigation. `detectExtents` takes the objects' boxes and
//  1. puts every object into the cells of a coarse grid its box touches,
//  2. joins touching cells (26 neighbours) and the cells one object spans into components,
//  3. takes the component with the most objects as the body, and its objects' union (plus a small
//     margin) as the extents box,
//  4. calls stray every object whose box does not touch that box ("partial" keep: an object that
//     reaches into the box stays, as a box selection's "partially within").
// `extentsDiff` is the bookkeeping for hiding the strays: it hides what the user has not hidden,
// remembers what it hid, and gives back exactly that.

/** Min xyz then max xyz. */
export type Box6 = readonly [number, number, number, number, number, number];

export interface ExtentsResult {
    /** The body's box with a margin; null when there is no object with a box. */
    box: Box6 | null;
    /** The body's own box, without the margin. */
    body: Box6 | null;
    /** Indices (into the objects given) of the objects that do not touch `box`. */
    stray: number[];
    /** Objects with a box: kept + stray. */
    total: number;
    kept: number;
    strayCount: number;
    /** The cell size the grid used. */
    cell: number;
}

/** The spread of the objects' centres is measured between these percentiles. */
export const SPREAD_LOW = 0.05;
export const SPREAD_HIGH = 0.95;
/** The cell size is the spread over this many cells ... */
export const SPREAD_CELLS = 50;
/** ... but never under the whole extent over this many (keeps a cell index under CELL_LIMIT). */
export const MAX_CELLS_ACROSS = 1000;
const CELL_LIMIT = 1024;
/** An object spanning more cells than this along an axis is sampled at this many cells along it. */
export const MAX_SAMPLES_PER_AXIS = 8;
/** The extents box is the body's box grown by this much of its size along each axis. */
export const MARGIN_FRACTION = 0.02;

const usable = (b: ArrayLike<number>, o: number): boolean =>
    b[o] <= b[o + 3] && b[o + 1] <= b[o + 4] && b[o + 2] <= b[o + 5] && Number.isFinite(b[o] + b[o + 1] + b[o + 2] + b[o + 3] + b[o + 4] + b[o + 5]);

/** Whether two boxes (six numbers each, from offsets `a` and `b`) touch, edges included. */
export function boxesTouch(boxes: ArrayLike<number>, a: number, other: ArrayLike<number>, b: number): boolean {
    return boxes[a] <= other[b + 3] && boxes[a + 3] >= other[b] && boxes[a + 1] <= other[b + 4] && boxes[a + 4] >= other[b + 1] && boxes[a + 2] <= other[b + 5] && boxes[a + 5] >= other[b + 2];
}

function percentile(sorted: Float64Array, q: number): number {
    if (sorted.length === 0) return 0;
    const at = q * (sorted.length - 1);
    const lo = Math.floor(at), hi = Math.ceil(at);
    return sorted[lo] + (sorted[hi] - sorted[lo]) * (at - lo);
}

class Joined {
    private parent: Int32Array;
    constructor(n: number) {
        this.parent = new Int32Array(n);
        for (let i = 0; i < n; i++) this.parent[i] = i;
    }
    find(i: number): number {
        const p = this.parent;
        while (p[i] !== i) {
            p[i] = p[p[i]];
            i = p[i];
        }
        return i;
    }
    join(a: number, b: number): void {
        const ra = this.find(a), rb = this.find(b);
        if (ra !== rb) this.parent[rb] = ra;
    }
}

/** `boxes`: six numbers per object (min xyz, max xyz); an object whose min is over its max has no
 *  box and counts for nothing. */
export function detectExtents(boxes: ArrayLike<number>): ExtentsResult {
    const n = Math.floor(boxes.length / 6);
    const objects: number[] = [];
    for (let i = 0; i < n; i++) if (usable(boxes, i * 6)) objects.push(i);
    const total = objects.length;
    if (total === 0) return {box: null, body: null, stray: [], total: 0, kept: 0, strayCount: 0, cell: 0};

    // The whole extent and the spread of the centres, robust against a far cluster.
    const lo = [Infinity, Infinity, Infinity], hi = [-Infinity, -Infinity, -Infinity];
    const centres = [new Float64Array(total), new Float64Array(total), new Float64Array(total)];
    objects.forEach((i, k) => {
        const o = i * 6;
        for (let a = 0; a < 3; a++) {
            lo[a] = Math.min(lo[a], boxes[o + a]);
            hi[a] = Math.max(hi[a], boxes[o + 3 + a]);
            centres[a][k] = (boxes[o + a] + boxes[o + 3 + a]) / 2;
        }
    });
    let spread = 0;
    for (let a = 0; a < 3; a++) {
        const sorted = centres[a].slice().sort();
        spread = Math.max(spread, percentile(sorted, SPREAD_HIGH) - percentile(sorted, SPREAD_LOW));
    }
    const whole = Math.max(hi[0] - lo[0], hi[1] - lo[1], hi[2] - lo[2]);
    const cell = Math.max(spread / SPREAD_CELLS, whole / MAX_CELLS_ACROSS, 1e-6);

    // Cells, and the objects that touch them. A cell is joined to every cell its object touches.
    const cellIds = new Map<number, number>();
    const cellOf = (x: number, y: number, z: number): number => {
        const key = x + CELL_LIMIT * (y + CELL_LIMIT * z);
        let id = cellIds.get(key);
        if (id === undefined) cellIds.set(key, (id = cellIds.size));
        return id;
    };
    const first = new Int32Array(total);
    const pairs: number[] = [];
    const objectCells: number[][] = [];
    for (let k = 0; k < total; k++) {
        const o = objects[k] * 6;
        const from: number[] = [], to: number[] = [];
        for (let a = 0; a < 3; a++) {
            from.push(Math.min(CELL_LIMIT - 1, Math.max(0, Math.floor((boxes[o + a] - lo[a]) / cell))));
            to.push(Math.min(CELL_LIMIT - 1, Math.max(0, Math.floor((boxes[o + 3 + a] - lo[a]) / cell))));
        }
        const along = (a: number): number[] => {
            const span = to[a] - from[a] + 1;
            if (span <= MAX_SAMPLES_PER_AXIS) return Array.from({length: span}, (_, s) => from[a] + s);
            // A huge object: its two ends and evenly between, so it still ties its ends together.
            return Array.from({length: MAX_SAMPLES_PER_AXIS}, (_, s) => from[a] + Math.round((s * (span - 1)) / (MAX_SAMPLES_PER_AXIS - 1)));
        };
        const xs = along(0), ys = along(1), zs = along(2);
        const mine: number[] = [];
        for (const x of xs) for (const y of ys) for (const z of zs) mine.push(cellOf(x, y, z));
        objectCells.push(mine);
        first[k] = mine[0];
        for (let c = 1; c < mine.length; c++) pairs.push(mine[0], mine[c]);
    }
    const cellCount = cellIds.size;
    const joined = new Joined(cellCount);
    for (let p = 0; p < pairs.length; p += 2) joined.join(pairs[p], pairs[p + 1]);
    for (const [key, id] of cellIds) {
        const x = key % CELL_LIMIT, y = Math.floor(key / CELL_LIMIT) % CELL_LIMIT, z = Math.floor(key / (CELL_LIMIT * CELL_LIMIT));
        // Half of the 26 neighbours are enough: the other half joins this cell from their side.
        for (let dz = 0; dz <= 1; dz++) {
            for (let dy = dz ? -1 : 0; dy <= 1; dy++) {
                for (let dx = dz || dy ? -1 : 1; dx <= 1; dx++) {
                    const nx = x + dx, ny = y + dy, nz = z + dz;
                    if (nx < 0 || nx >= CELL_LIMIT || ny < 0 || ny >= CELL_LIMIT || nz >= CELL_LIMIT) continue;
                    const other = cellIds.get(nx + CELL_LIMIT * (ny + CELL_LIMIT * nz));
                    if (other !== undefined) joined.join(id, other);
                }
            }
        }
    }

    // The component with the most objects is the body.
    const weight = new Map<number, number>();
    const rootOf = new Int32Array(total);
    for (let k = 0; k < total; k++) {
        const r = joined.find(first[k]);
        rootOf[k] = r;
        weight.set(r, (weight.get(r) ?? 0) + 1);
    }
    let body = -1, most = -1;
    for (const [root, count] of weight) {
        if (count > most || (count === most && root < body)) {
            body = root;
            most = count;
        }
    }
    const min = [Infinity, Infinity, Infinity], max = [-Infinity, -Infinity, -Infinity];
    for (let k = 0; k < total; k++) {
        if (rootOf[k] !== body) continue;
        const o = objects[k] * 6;
        for (let a = 0; a < 3; a++) {
            min[a] = Math.min(min[a], boxes[o + a]);
            max[a] = Math.max(max[a], boxes[o + 3 + a]);
        }
    }
    const margin = [0, 1, 2].map((a) => Math.max((max[a] - min[a]) * MARGIN_FRACTION, cell * 0.5));
    const box: Box6 = [min[0] - margin[0], min[1] - margin[1], min[2] - margin[2], max[0] + margin[0], max[1] + margin[1], max[2] + margin[2]];

    const stray: number[] = [];
    for (let k = 0; k < total; k++) if (!boxesTouch(boxes, objects[k] * 6, box, 0)) stray.push(objects[k]);
    const body6: Box6 = [min[0], min[1], min[2], max[0], max[1], max[2]];
    return {box, body: body6, stray, total, kept: total - stray.length, strayCount: stray.length, cell};
}

/** What to hide and show so that the objects outside `extents` (null: none) are the ones this helper hid.
 *  `mine` is what it hid before, and is updated in place; `isHidden` says what is hidden now. An object
 *  the user hid is left alone, in or out; one this helper hid comes back when it is inside again. */
export function extentsDiff(
    keys: readonly string[],
    boxes: ArrayLike<number>,
    extents: Box6 | null,
    mine: Set<string>,
    isHidden: (key: string) => boolean,
): {hide: string[]; show: string[]; outside: number} {
    const hide: string[] = [], show: string[] = [];
    let outside = 0;
    const present = new Set<string>();
    for (let i = 0; i < keys.length; i++) {
        const key = keys[i];
        present.add(key);
        const out = extents !== null && usable(boxes, i * 6) && !boxesTouch(boxes, i * 6, extents, 0);
        if (out) {
            outside++;
            if (!isHidden(key)) {
                hide.push(key);
                mine.add(key);
            }
        } else if (mine.delete(key)) {
            show.push(key);
        }
    }
    // Objects that are gone (an unloaded model) are not remembered.
    for (const key of mine) if (!present.has(key)) mine.delete(key);
    return {hide, show, outside};
}
