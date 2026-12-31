/** `BufferGeometry.computeVertexNormals` for an indexed xyz Float32 mesh, straight over the arrays:
 *  the same operations in the same order, so the same bits, without three's calls per vertex. */
export function vertexNormals(pos: Float32Array, index: ArrayLike<number>): Float32Array {
    const out = new Float32Array(pos.length);
    for (let i = 0, n = index.length - (index.length % 3); i < n; i += 3) {
        const a = index[i] * 3, b = index[i + 1] * 3, c = index[i + 2] * 3;
        const bx = pos[b], by = pos[b + 1], bz = pos[b + 2];
        const ux = pos[c] - bx, uy = pos[c + 1] - by, uz = pos[c + 2] - bz;
        const vx = pos[a] - bx, vy = pos[a + 1] - by, vz = pos[a + 2] - bz;
        const x = uy * vz - uz * vy, y = uz * vx - ux * vz, z = ux * vy - uy * vx;
        // Read before any write, as three does: a triangle may name one vertex twice.
        const ax = out[a] + x, ay = out[a + 1] + y, az = out[a + 2] + z;
        const dx = out[b] + x, dy = out[b + 1] + y, dz = out[b + 2] + z;
        const ex = out[c] + x, ey = out[c + 1] + y, ez = out[c + 2] + z;
        out[a] = ax;
        out[a + 1] = ay;
        out[a + 2] = az;
        out[b] = dx;
        out[b + 1] = dy;
        out[b + 2] = dz;
        out[c] = ex;
        out[c + 1] = ey;
        out[c + 2] = ez;
    }
    toUnitLength(out);
    return out;
}

/** A function of its own, not a second loop above: V8 compiles a running function for the loop it is
 *  in, and throws that code away at a loop it has not seen run yet. With both loops in one function a
 *  call on 2.9 M vertices took 0.06 s or 0.6 s, depending on what had been called before. */
function toUnitLength(out: Float32Array): void {
    for (let i = 0; i < out.length; i += 3) {
        const x = out[i], y = out[i + 1], z = out[i + 2];
        const s = 1 / (Math.sqrt(x * x + y * y + z * z) || 1);
        out[i] = x * s;
        out[i + 1] = y * s;
        out[i + 2] = z * s;
    }
}
