// What of the selection outline moves on its own: the elements of a result, drawn at `base + influence *
// displacement`, and the nodes an animation or a pose places. Their triangles are kept as they are at rest and
// written where they are drawn now, so while they move only their vertices are uploaded. No three.js in this module.
import type {OutlineGeometry} from "@/viewport/native/nativeSelectionOutline";
import {multiply4} from "@/viewport/api/mat4";

/** A result layer as the outline reads it. The arrays are the layer's own: read, never written. */
export interface OutlinedLayer {
    readonly instanceId: number;
    readonly positions: Float32Array;
    readonly indices: Uint32Array | null;
    readonly shown: boolean;
    /** Another number whenever the displacement, its influence or whether the layer is shown changed. */
    readonly poseVersion: number;
    readonly influence: number;
    /** xyz per vertex, null for none. A view of memory that may move: read at once. */
    displacement(): Float32Array | null;
}

/** Above this many moving vertices the outline waits until they stand still: writing them every frame would cost
 *  the playback more than the outline is worth. */
export const MAX_FOLLOWED_VERTICES = 100_000;

export class MovingPart {
    /** Which of the layer's vertices each one is; null for a node's. */
    private readonly vertices: Uint32Array | null;
    private readonly placed = new Float64Array(16);
    private seenMatrix: Float32Array | null = null;
    private seenVersion = -1;

    /** `toInstance`: from the space of `rest.positions` to the instance's own, null when it is that one. */
    constructor(
        private readonly instance: number,
        private readonly rest: OutlineGeometry,
        private readonly toInstance: ArrayLike<number> | null,
        private readonly layer: OutlinedLayer | null = null,
        vertices: Uint32Array | null = null,
    ) {
        this.vertices = vertices;
    }

    get vertexCount(): number {
        return this.rest.positions.length / 3;
    }

    get indices(): Uint32Array {
        return this.rest.indices;
    }

    /** Whether it is drawn elsewhere than when last asked. `matrixOf`: where the renderer has an instance. */
    moved(matrixOf: (instance: number) => ArrayLike<number>): boolean {
        const now = matrixOf(this.instance);
        const seen = this.seenMatrix;
        const version = this.layer?.poseVersion ?? 0;
        let same = seen !== null && version === this.seenVersion;
        for (let i = 0; same && i < 16; i++) same = seen![i] === now[i];
        if (same) return false;
        this.seenMatrix = Float32Array.from(now);
        this.seenVersion = version;
        return true;
    }

    /** Its vertices where they are drawn, as `moved` last saw them, into `out` from number `at` on. */
    write(out: Float32Array, at: number): void {
        const {positions} = this.rest;
        const layer = this.layer;
        if (layer && !layer.shown) {
            out.fill(0, at, at + positions.length); // triangles of no size: nothing to outline
            return;
        }
        let m: ArrayLike<number> = this.seenMatrix!;
        if (this.toInstance) m = multiply4(this.placed, m, this.toInstance);
        const by = layer?.influence ?? 0;
        const displacement = by !== 0 ? (layer!.displacement() ?? null) : null;
        const vertices = this.vertices;
        for (let i = 0; i < positions.length; i += 3) {
            let x = positions[i], y = positions[i + 1], z = positions[i + 2];
            if (displacement) {
                const v = vertices![i / 3] * 3;
                x += by * displacement[v];
                y += by * displacement[v + 1];
                z += by * displacement[v + 2];
            }
            out[at + i] = m[0] * x + m[4] * y + m[8] * z + m[12];
            out[at + i + 1] = m[1] * x + m[5] * y + m[9] * z + m[13];
            out[at + i + 2] = m[2] * x + m[6] * y + m[10] * z + m[14];
        }
    }
}

/** The part of `layer` its index ranges `ranges` (start and count, two numbers each) draw; null for none. */
export function layerPart(layer: OutlinedLayer, ranges: readonly number[]): MovingPart | null {
    let corners = 0;
    for (let r = 1; r < ranges.length; r += 2) corners += ranges[r];
    if (!corners) return null;
    const {positions, indices: source} = layer;
    const place = new Int32Array(positions.length / 3).fill(-1); // each vertex once
    const indices = new Uint32Array(corners);
    const vertices = new Uint32Array(Math.min(corners, place.length));
    let n = 0, i = 0;
    for (let r = 0; r + 1 < ranges.length; r += 2) {
        for (let k = ranges[r], end = k + ranges[r + 1]; k < end; k++) {
            const v = source ? source[k] : k;
            if (place[v] < 0) {
                place[v] = n;
                vertices[n++] = v;
            }
            indices[i++] = place[v];
        }
    }
    const used = vertices.slice(0, n);
    const rest = new Float32Array(n * 3);
    for (let k = 0; k < n; k++) for (let c = 0; c < 3; c++) rest[k * 3 + c] = positions[used[k] * 3 + c];
    return new MovingPart(layer.instanceId, {positions: rest, indices}, null, layer, used);
}
