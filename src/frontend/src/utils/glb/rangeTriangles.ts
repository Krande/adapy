// The triangles of one stretch of a merged index buffer, as a mesh of their own: how either viewport reads
// one object. A file of its own so that the three.js viewport does not bring the GLB reader along.

import type {ObjectTriangles} from "./glbObjectTriangles";

/** The triangles of `count` indices from `start` on, each vertex they use once, in the order they use it:
 *  placed by `m` (column-major) and then `offset`. Null when there are none, when one names a vertex that
 *  is not there, or when their vertices lie far apart in `positions` (this keeps a table as long as that
 *  stretch): the caller then reads them some other way. */
export function rangeTriangles(
    source: Float32Array,
    order: Uint32Array | Uint16Array,
    start: number,
    count: number,
    m: ArrayLike<number>,
    offset: readonly [number, number, number],
): ObjectTriangles | null {
    const from = Math.max(0, start);
    const used = Math.max(0, Math.floor((Math.min(order.length, from + count) - from) / 3) * 3);
    let low = Infinity, high = -1;
    for (let k = from; k < from + used; k++) {
        const v = order[k];
        if (v < low) low = v;
        if (v > high) high = v;
    }
    if (high < 0 || high * 3 + 2 >= source.length || high - low > used * 4) return null;
    const slot = new Int32Array(high - low + 1);
    const positions = new Float32Array(Math.min(used, high - low + 1) * 3);
    const indices = new Uint32Array(used);
    let vertices = 0;
    for (let k = 0; k < used; k++) {
        const v = order[from + k];
        let at = slot[v - low];
        if (at === 0) {
            const x = source[v * 3], y = source[v * 3 + 1], z = source[v * 3 + 2];
            positions[vertices * 3] = m[0] * x + m[4] * y + m[8] * z + m[12] + offset[0];
            positions[vertices * 3 + 1] = m[1] * x + m[5] * y + m[9] * z + m[13] + offset[1];
            positions[vertices * 3 + 2] = m[2] * x + m[6] * y + m[10] * z + m[14] + offset[2];
            at = slot[v - low] = ++vertices;
        }
        indices[k] = at - 1;
    }
    return {positions: vertices * 3 === positions.length ? positions : positions.slice(0, vertices * 3), indices};
}
