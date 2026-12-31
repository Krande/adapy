// Splitting ONE object at a plane: how much of it lies on the upper side, and where that part's
// centre is. Pure maths over plain numbers, no three.js, no DOM; `./massSweep.ts` runs it for the
// objects a section plane passes.
//
// Everything is measured along the plane's UPPER direction (`upperDirection`), so a plane and the
// same plane flipped give the same answer: the plane is `s = h`, with `s` the distance along it.
//
// The shape gives only the SHARE of the object that lies above and the two centres. The object's mass
// and centre of gravity stay the ones its file states: both centres are moved alike, so that together
// they give exactly that centre of gravity (`PartAbove.offset` is from the shape's own centre).

import type {Vec3} from "./massTakeoff";

const NEARLY_ZERO = 1e-9;

/** The side of a plane called upper: towards +Z; for a vertical plane towards +Y, and for one that is
 *  square to X towards +X. Unit length, and the same for `n` and `-n`. */
export function upperDirection(n: readonly number[]): Vec3 {
    const l = Math.hypot(n[0], n[1], n[2]) || 1;
    const u = [n[0] / l, n[1] / l, n[2] / l];
    const lead = Math.abs(u[2]) > NEARLY_ZERO ? u[2] : Math.abs(u[1]) > NEARLY_ZERO ? u[1] : u[0];
    // `+ 0` keeps -0 out of what is compared and shown.
    return lead < 0 ? [-u[0] + 0, -u[1] + 0, -u[2] + 0] : [u[0] + 0, u[1] + 0, u[2] + 0];
}

/** Three unit axes at right angles, the first of them the upper direction. */
export interface CutAxes {
    s: Vec3;
    t: Vec3;
    w: Vec3;
}

export function cutAxes(upper: Vec3): CutAxes {
    const [x, y, z] = upper;
    // Square to the axis the direction has least of, so the cross product is never near zero.
    const help: Vec3 = Math.abs(x) <= Math.abs(y) && Math.abs(x) <= Math.abs(z) ? [1, 0, 0] : Math.abs(y) <= Math.abs(z) ? [0, 1, 0] : [0, 0, 1];
    const c: Vec3 = [y * help[2] - z * help[1], z * help[0] - x * help[2], x * help[1] - y * help[0]];
    const l = Math.hypot(c[0], c[1], c[2]);
    const t: Vec3 = [c[0] / l, c[1] / l, c[2] / l];
    return {s: upper, t, w: [y * t[2] - z * t[1], z * t[0] - x * t[2], x * t[1] - y * t[0]]};
}

/** The part of an object above a plane. */
export interface PartAbove {
    /** Its share of the object, 0 to 1. */
    share: number;
    /** From the whole object's centre to this part's centre. */
    offset: [number, number, number];
}

/** An object as it is cut along one direction. */
export interface CutShape {
    /** Its extent along the direction. */
    lo: number;
    hi: number;
    /** The part above `s = h`, written into `out`. */
    above(h: number, out: PartAbove): void;
    /** About how many bytes it keeps. */
    bytes: number;
}

function clamp01(v: number): number {
    return v < 0 ? 0 : v > 1 ? 1 : v;
}

/** A line of even weight, `half` to either side of a centre at `centre` along the direction `s`: a
 *  straight member of one section, split by length. */
export function cutLine(centre: number, half: Vec3, s: Vec3): CutShape {
    const reach = half[0] * s[0] + half[1] * s[1] + half[2] * s[2];
    const size = Math.abs(reach);
    return {
        lo: centre - size,
        hi: centre + size,
        bytes: 64,
        above(h, out) {
            const share = size > 0 ? clamp01((centre + size - h) / (2 * size)) : h <= centre ? 1 : 0;
            // The part above ends at the line's upper end: its middle is (1 - share) of the half length up.
            const k = (1 - share) * (reach < 0 ? -1 : 1);
            out.share = share;
            for (let i = 0; i < 3; i++) out.offset[i] = half[i] * k;
        },
    };
}

/** Where a mesh, open or closed, begins and ends along `s`; null when it has no triangles. */
export function meshExtent(positions: ArrayLike<number>, indices: ArrayLike<number>, s: Vec3): [number, number] | null {
    let lo = Infinity, hi = -Infinity;
    for (let k = 0; k < indices.length; k++) {
        const v = indices[k] * 3;
        const at = s[0] * positions[v] + s[1] * positions[v + 1] + s[2] * positions[v + 2];
        if (at < lo) lo = at;
        if (at > hi) hi = at;
    }
    return lo <= hi ? [lo, hi] : null;
}

/** Numbers kept per triangle by `cutSolid`: its area seen along the direction, then s, t and w of its corners. */
const STRIDE = 10;

/** Two work arrays `cutSolid` fills anew each time: a drag makes hundreds of solids a second. */
const rooms: [Float64Array, Float64Array] = [new Float64Array(3072), new Float64Array(10240)];

/** Room for `size` numbers. One large mesh does not keep its room. */
function room(which: 0 | 1, size: number): Float64Array {
    if (size <= rooms[which].length) return rooms[which];
    const made = new Float64Array(size);
    if (size <= 1 << 18) rooms[which] = made;
    return made;
}

/**
 * A closed triangle mesh, split by volume; null when the mesh is not closed (or encloses nothing), as
 * its volume then means nothing.
 *
 * The volume above `s = h` is the flux of `(s - h)` along `s` through the surface above the plane: the
 * face the cut would make lies at `s = h` and adds nothing, so it never has to be made. The same holds
 * for the first moments. A triangle standing along the direction adds nothing either and is left out.
 *
 * Closed is decided by the surface itself, not by shared corners (faces are usually meshed one by one):
 * its areas as vectors cancel, and the volume comes out the same measured along each of the three axes.
 * A mesh with a hole, a missing face or faces turned about fails one of them; one turned inside out as
 * a whole is accepted.
 *
 * `precision`: how far off the positions may be (32-bit positions, by where they are).
 */
export function cutSolid(positions: ArrayLike<number>, indices: ArrayLike<number>, axes: CutAxes, precision: number): CutShape | null {
    const vertices = Math.floor(positions.length / 3);
    const count = Math.floor(indices.length / 3);
    if (!count || !vertices) return null;
    const {s, t, w} = axes;
    // About the first corner: small numbers, however far out the object is.
    const ox = positions[indices[0] * 3], oy = positions[indices[0] * 3 + 1], oz = positions[indices[0] * 3 + 2];
    const base = s[0] * ox + s[1] * oy + s[2] * oz;
    const p = room(0, vertices * 3);
    for (let v = 0; v < vertices; v++) {
        const x = positions[v * 3] - ox, y = positions[v * 3 + 1] - oy, z = positions[v * 3 + 2] - oz;
        p[v * 3] = s[0] * x + s[1] * y + s[2] * z;
        p[v * 3 + 1] = t[0] * x + t[1] * y + t[2] * z;
        p[v * 3 + 2] = w[0] * x + w[1] * y + w[2] * z;
    }
    const kept = room(1, count * STRIDE);
    let used = 0;
    let lo = Infinity, hi = -Infinity;
    let area = 0, as = 0, at = 0, aw = 0, vs = 0, vt = 0, vw = 0;
    for (let k = 0; k < count; k++) {
        const a = indices[k * 3] * 3, b = indices[k * 3 + 1] * 3, c = indices[k * 3 + 2] * 3;
        const s0 = p[a], t0 = p[a + 1], w0 = p[a + 2];
        const s1 = p[b], t1 = p[b + 1], w1 = p[b + 2];
        const s2 = p[c], t2 = p[c + 1], w2 = p[c + 2];
        const ns = ((t1 - t0) * (w2 - w0) - (w1 - w0) * (t2 - t0)) / 2;
        const nt = ((w1 - w0) * (s2 - s0) - (s1 - s0) * (w2 - w0)) / 2;
        const nw = ((s1 - s0) * (t2 - t0) - (t1 - t0) * (s2 - s0)) / 2;
        const size = Math.sqrt(ns * ns + nt * nt + nw * nw);
        lo = Math.min(lo, s0, s1, s2);
        hi = Math.max(hi, s0, s1, s2);
        area += size;
        as += ns;
        at += nt;
        aw += nw;
        vs += (ns * (s0 + s1 + s2)) / 3;
        vt += (nt * (t0 + t1 + t2)) / 3;
        vw += (nw * (w0 + w1 + w2)) / 3;
        if (Math.abs(ns) <= size * 1e-12) continue;
        kept[used] = ns;
        kept[used + 1] = s0;
        kept[used + 2] = s1;
        kept[used + 3] = s2;
        kept[used + 4] = t0;
        kept[used + 5] = t1;
        kept[used + 6] = t2;
        kept[used + 7] = w0;
        kept[used + 8] = w1;
        kept[used + 9] = w2;
        used += STRIDE;
    }
    const volume = Math.abs(vs);
    const slack = 1e-3 * volume + 2 * precision * area;
    if (!(volume > precision * area)) return null;
    if (Math.abs(vs - vt) > slack || Math.abs(vs - vw) > slack) return null;
    if (Math.hypot(as, at, aw) > 1e-4 * area) return null;
    const tris = kept.slice(0, used);
    // The whole is what is above the lowest corner, measured from there as every part is.
    solidAbove(tris, lo);
    const whole = sum[0];
    const cs = sum[1] / whole + lo, ct = sum[2] / whole, cw = sum[3] / whole;
    return {
        lo: base + lo,
        hi: base + hi,
        bytes: tris.byteLength + 256,
        above(h, out) {
            const local = h - base;
            solidAbove(tris, local);
            const share = clamp01(sum[0] / whole);
            out.share = share;
            if (!(share > 0)) {
                out.offset[0] = out.offset[1] = out.offset[2] = 0;
                return;
            }
            const ds = sum[1] / sum[0] + local - cs, dt = sum[2] / sum[0] - ct, dw = sum[3] / sum[0] - cw;
            for (let i = 0; i < 3; i++) out.offset[i] = s[i] * ds + t[i] * dt + w[i] * dw;
        },
    };
}

/** What `solidAbove` last worked out: read before the next call. */
const sum = new Float64Array(4);

/** The volume above `h` and its first moments (along s from `h`, along t and w from 0), into `sum`. */
function solidAbove(tris: Float64Array, h: number): void {
    let v = 0, ms = 0, mt = 0, mw = 0;
    for (let k = 0; k < tris.length; k += STRIDE) {
        const s0 = tris[k + 1] - h, s1 = tris[k + 2] - h, s2 = tris[k + 3] - h;
        const up = (s0 > 0 ? 1 : 0) + (s1 > 0 ? 2 : 0) + (s2 > 0 ? 4 : 0);
        if (up === 0) continue;
        const a = tris[k];
        const t0 = tris[k + 4], t1 = tris[k + 5], t2 = tris[k + 6];
        const w0 = tris[k + 7], w1 = tris[k + 8], w2 = tris[k + 9];
        // The corner alone on its side of the plane, when the plane cuts the triangle: the piece at it is
        // the part above (one corner up), or what the part above lacks (two up).
        const single = up === 1 || up === 6 ? 0 : up === 2 || up === 5 ? 1 : up === 4 || up === 3 ? 2 : -1;
        const oneUp = up === 1 || up === 2 || up === 4;
        if (!oneUp) {
            // The whole triangle: products of linear functions, averaged over it.
            const ss = s0 + s1 + s2;
            v += (a * ss) / 3;
            ms += (a * (ss * ss + s0 * s0 + s1 * s1 + s2 * s2)) / 24;
            mt += (a * (ss * (t0 + t1 + t2) + s0 * t0 + s1 * t1 + s2 * t2)) / 12;
            mw += (a * (ss * (w0 + w1 + w2) + s0 * w0 + s1 * w1 + s2 * w2)) / 12;
        }
        if (single < 0) continue;
        const ps = single === 0 ? s0 : single === 1 ? s1 : s2;
        const pt = single === 0 ? t0 : single === 1 ? t1 : t2;
        const pw = single === 0 ? w0 : single === 1 ? w1 : w2;
        const qs = single === 0 ? s1 : single === 1 ? s2 : s0;
        const qt = single === 0 ? t1 : single === 1 ? t2 : t0;
        const qw = single === 0 ? w1 : single === 1 ? w2 : w0;
        const rs = single === 0 ? s2 : single === 1 ? s0 : s1;
        const rt = single === 0 ? t2 : single === 1 ? t0 : t1;
        const rw = single === 0 ? w2 : single === 1 ? w0 : w1;
        // The piece's other two corners are in the plane, `f` and `g` of the way along its edges.
        const f = ps / (ps - qs), g = ps / (ps - rs);
        const piece = (oneUp ? a : -a) * f * g;
        const ft = pt + f * (qt - pt), gt = pt + g * (rt - pt);
        const fw = pw + f * (qw - pw), gw = pw + g * (rw - pw);
        v += (piece * ps) / 3;
        ms += (piece * ps * ps) / 12;
        mt += (piece * ps * (2 * pt + ft + gt)) / 12;
        mw += (piece * ps * (2 * pw + fw + gw)) / 12;
    }
    sum[0] = v;
    sum[1] = ms;
    sum[2] = mt;
    sum[3] = mw;
}

const BOX_TRIANGLES = [0, 2, 1, 1, 2, 3, 4, 5, 6, 5, 7, 6, 0, 1, 4, 1, 5, 4, 2, 6, 3, 3, 6, 7, 0, 4, 2, 2, 4, 6, 1, 3, 5, 3, 7, 5];

/** A box standing anywhere, as its eight corners: corner `k` is one corner plus the first edge when
 *  `k & 1`, the second when `k & 2`, the third when `k & 4`. */
export function boxCorners(corner: Vec3, edges: readonly [Vec3, Vec3, Vec3]): Float64Array {
    const out = new Float64Array(24);
    for (let k = 0; k < 8; k++) {
        for (let i = 0; i < 3; i++) {
            out[k * 3 + i] = corner[i] + (k & 1 ? edges[0][i] : 0) + (k & 2 ? edges[1][i] : 0) + (k & 4 ? edges[2][i] : 0);
        }
    }
    return out;
}

/** A box, split by volume; null for one without a volume. */
export function cutBox(corners: ArrayLike<number>, axes: CutAxes): CutShape | null {
    return cutSolid(corners, BOX_TRIANGLES, axes, 0);
}
