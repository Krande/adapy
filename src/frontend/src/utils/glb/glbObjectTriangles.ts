// One object's triangles out of a GLB, read without a scene library: what the three.js-free viewport
// finds an object's feature edges from (the Measure tab snaps to them), since its renderer keeps the
// model's geometry on the GPU and hands none of it back.
//
// The objects are the ones that viewport's reader (adacpp) makes of the same file:
//   - a GLB with adapy's scene extras: "draw_ranges_<node name>": {object id: [start, count]} names
//     each object's share of a merged node's index buffer (one primitive per such node);
//   - any other GLB: every node is an object, its id the node's index in decimal, drawn by its mesh.
// Positions come out in the world: each node's transform and then `offset` applied in double
// precision, as that reader places them, before they become 32-bit. Triangles only; a compressed
// primitive (Draco, meshopt) is skipped. No three.js in this module.

import {rangeTriangles} from "./rangeTriangles";

export interface ObjectTriangles {
    /** xyz per vertex, in the world (only the vertices the triangles use). */
    positions: Float32Array;
    /** Three per triangle, into `positions`. */
    indices: Uint32Array;
}

export interface NodeTriangles extends ObjectTriangles {
    /** The node of the file that draws them, and the nodes it hangs on, nearest first. */
    nodes: readonly number[];
}

export interface GlbObjectReader {
    /** The triangles that draw object `id`, placed by `offset`; null when it draws none. */
    triangles(id: string, offset?: readonly [number, number, number]): ObjectTriangles | null;
    /** The same triangles, those of each node that draws some of them apart: for a model whose nodes move. */
    trianglesByNode(id: string, offset?: readonly [number, number, number]): NodeTriangles[];
    /** The vertices object `id`'s triangles use, xyz each in the world, placed by `offset`: each once,
     *  in the order its file lists them (a mesh's own vertex order, what three.js' loader keeps); null
     *  when it draws none. */
    vertices(id: string, offset?: readonly [number, number, number]): Float32Array | null;
}

const GLB_MAGIC = 0x46546c67; // "glTF"
const CHUNK_JSON = 0x4e4f534a;
const CHUNK_BIN = 0x004e4942;
const IDENTITY = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1];
const DRAW_RANGES = "draw_ranges_";
/** glTF is; typed arrays over its bytes read true only where the machine is too. */
const LITTLE_ENDIAN = new Uint8Array(new Uint16Array([1]).buffer)[0] === 1;

interface Accessor {
    bufferView?: number;
    byteOffset?: number;
    componentType: number;
    count: number;
    type: string;
    sparse?: unknown;
}
interface BufferView {
    buffer: number;
    byteOffset?: number;
    byteLength: number;
    byteStride?: number;
}
interface Primitive {
    attributes: Record<string, number>;
    indices?: number;
    mode?: number;
    extensions?: Record<string, unknown>;
}
interface GltfNode {
    name?: string;
    mesh?: number;
    children?: number[];
    matrix?: number[];
    translation?: number[];
    rotation?: number[];
    scale?: number[];
}
interface Gltf {
    accessors?: Accessor[];
    bufferViews?: BufferView[];
    meshes?: {primitives?: Primitive[]}[];
    nodes?: GltfNode[];
    scenes?: {nodes?: number[]; extras?: Record<string, unknown>}[];
    scene?: number;
}

/** a * b, both column-major 4x4. */
function multiply(a: ArrayLike<number>, b: ArrayLike<number>): number[] {
    const out = new Array<number>(16);
    for (let col = 0; col < 4; col++) {
        for (let row = 0; row < 4; row++) {
            let sum = 0;
            for (let k = 0; k < 4; k++) sum += a[k * 4 + row] * b[col * 4 + k];
            out[col * 4 + row] = sum;
        }
    }
    return out;
}

/** A node's own transform: its matrix, or its translation * rotation * scale. */
function localMatrix(node: GltfNode): number[] {
    if (node.matrix?.length === 16) return node.matrix;
    const [tx, ty, tz] = node.translation ?? [0, 0, 0];
    const [x, y, z, w] = node.rotation ?? [0, 0, 0, 1];
    const [sx, sy, sz] = node.scale ?? [1, 1, 1];
    return [
        (1 - 2 * (y * y + z * z)) * sx, 2 * (x * y + z * w) * sx, 2 * (x * z - y * w) * sx, 0,
        2 * (x * y - z * w) * sy, (1 - 2 * (x * x + z * z)) * sy, 2 * (y * z + x * w) * sy, 0,
        2 * (x * z + y * w) * sz, 2 * (y * z - x * w) * sz, (1 - 2 * (x * x + y * y)) * sz, 0,
        tx, ty, tz, 1,
    ];
}

/** Where an object's triangles are: a primitive, placed by a node, and a range of its index list
 *  (the whole list when `count` is -1). */
interface Part {
    primitive: Primitive;
    matrix: number[];
    /** The node, and those it hangs on, nearest first. */
    nodes: readonly number[];
    start: number;
    count: number;
}

/** A readable part: its vertex reader, where the node places it, and its triangles' corners. */
interface ReadPart {
    pos: (i: number, c: number) => number;
    matrix: number[];
    corners: number[];
}

const num = (v: unknown): number => (typeof v === "number" ? v : Number(v));

/** Read a GLB's JSON and binary chunks once; each object's triangles are read when asked for. Throws
 *  on a file that is not a binary glTF. */
export function glbObjectReader(bytes: Uint8Array): GlbObjectReader {
    const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
    if (bytes.byteLength < 20 || view.getUint32(0, true) !== GLB_MAGIC) throw new Error("not a binary glTF (GLB) file");
    let gltf: Gltf | null = null;
    let bin: Uint8Array | null = null;
    for (let offset = 12; offset + 8 <= bytes.byteLength; ) {
        const length = view.getUint32(offset, true);
        const type = view.getUint32(offset + 4, true);
        const chunk = bytes.subarray(offset + 8, offset + 8 + length);
        if (type === CHUNK_JSON) gltf = JSON.parse(new TextDecoder().decode(chunk)) as Gltf;
        else if (type === CHUNK_BIN && !bin) bin = chunk;
        offset += 8 + length;
    }
    if (!gltf) throw new Error("the GLB has no JSON chunk");
    const doc = gltf;
    const sceneIndex = doc.scene ?? 0;
    const extras = doc.scenes?.[sceneIndex]?.extras ?? {};
    const adapy = Object.keys(extras).some((k) => k.startsWith(DRAW_RANGES));

    // Where each object is drawn, found in one walk of the scene on first use.
    let parts: Map<string, Part[]> | null = null;
    const index = (): Map<string, Part[]> => {
        if (parts) return parts;
        const found = new Map<string, Part[]>();
        const add = (id: string, part: Part) => {
            const list = found.get(id);
            if (list) list.push(part);
            else found.set(id, [part]);
        };
        const nodes = doc.nodes ?? [];
        const roots = doc.scenes?.[sceneIndex]?.nodes ?? nodes.map((_, i) => i);
        const stack: {node: number; parent: number[]; above: readonly number[]}[] = roots.map((node) => ({node, parent: IDENTITY, above: []})).reverse();
        const seen = new Set<number>();
        while (stack.length) {
            const {node, parent, above} = stack.pop()!;
            const n = nodes[node];
            if (!n || seen.has(node)) continue;
            seen.add(node);
            const world = multiply(parent, localMatrix(n));
            const path = [node, ...above];
            const primitives = n.mesh !== undefined ? (doc.meshes?.[n.mesh]?.primitives ?? []) : [];
            if (adapy) {
                const ranges = primitives.length === 1 && n.name !== undefined ? extras[DRAW_RANGES + n.name] : undefined;
                if (ranges && typeof ranges === "object") {
                    for (const [id, range] of Object.entries(ranges as Record<string, unknown>)) {
                        if (!Array.isArray(range) || range.length < 2) continue;
                        add(id, {primitive: primitives[0], matrix: world, nodes: path, start: num(range[0]), count: num(range[1])});
                    }
                }
            } else {
                for (const primitive of primitives) add(String(node), {primitive, matrix: world, nodes: path, start: 0, count: -1});
            }
            for (const child of [...(n.children ?? [])].reverse()) stack.push({node: child, parent: world, above: path});
        }
        return (parts = found);
    };

    /** A primitive's positions and indices as plain arrays over the file's bytes, kept once made: reading an
     *  object from them is several times quicker than number by number. Null when they are not laid out
     *  for that (interleaved, off their alignment, another type); `reader` takes those. */
    const flat = new Map<Primitive, {positions: Float32Array; indices: Uint32Array | Uint16Array} | null>();
    const flatOf = (primitive: Primitive): {positions: Float32Array; indices: Uint32Array | Uint16Array} | null => {
        const had = flat.get(primitive);
        if (had !== undefined) return had;
        const array = (at: number | undefined, type: string): Float32Array | Uint32Array | Uint16Array | null => {
            const accessor = at === undefined ? undefined : doc.accessors?.[at];
            if (!accessor || accessor.type !== type || accessor.bufferView === undefined || accessor.sparse || !bin) return null;
            const bufferView = doc.bufferViews?.[accessor.bufferView];
            const Kind = {5126: Float32Array, 5125: Uint32Array, 5123: Uint16Array}[accessor.componentType];
            if (!bufferView || bufferView.buffer !== 0 || !Kind) return null;
            const components = type === "VEC3" ? 3 : 1;
            if (bufferView.byteStride && bufferView.byteStride !== components * Kind.BYTES_PER_ELEMENT) return null;
            const start = bin.byteOffset + (bufferView.byteOffset ?? 0) + (accessor.byteOffset ?? 0);
            const length = accessor.count * components;
            if (start % Kind.BYTES_PER_ELEMENT || start + length * Kind.BYTES_PER_ELEMENT > bin.byteOffset + bin.byteLength) return null;
            return new Kind(bin.buffer as ArrayBuffer, start, length);
        };
        const positions = array(primitive.attributes?.POSITION, "VEC3"), indices = array(primitive.indices, "SCALAR");
        const made = positions instanceof Float32Array && indices && !(indices instanceof Float32Array) ? {positions, indices} : null;
        flat.set(primitive, made);
        return made;
    };

    /** The triangles of one part, read from `flatOf`: the same numbers as the other way gives. Null when that cannot. */
    const flatTriangles = ({primitive, matrix: m, start, count}: Part, offset: readonly [number, number, number]): ObjectTriangles | null => {
        if (!LITTLE_ENDIAN) return null;
        if ((primitive.mode ?? 4) !== 4 || primitive.extensions) return null;
        const arrays = flatOf(primitive);
        if (!arrays) return null;
        return rangeTriangles(arrays.positions, arrays.indices, start, count < 0 ? Infinity : count, m, offset);
    };

    /** An accessor's element `i`, component `c`, as a number. */
    const reader = (accessorIndex: number): ((i: number, c: number) => number) | null => {
        const accessor = doc.accessors?.[accessorIndex];
        if (!accessor || accessor.bufferView === undefined || accessor.sparse || !bin) return null;
        const bufferView = doc.bufferViews?.[accessor.bufferView];
        if (!bufferView || bufferView.buffer !== 0) return null;
        const components = accessor.type === "VEC3" ? 3 : accessor.type === "SCALAR" ? 1 : 0;
        if (!components) return null;
        const size = accessor.componentType === 5126 || accessor.componentType === 5125 ? 4 : accessor.componentType === 5123 ? 2 : accessor.componentType === 5121 ? 1 : 0;
        if (!size) return null;
        const stride = bufferView.byteStride || size * components;
        const start = bin.byteOffset + (bufferView.byteOffset ?? 0) + (accessor.byteOffset ?? 0);
        const data = new DataView(bin.buffer, start, Math.max(0, (accessor.count - 1) * stride + size * components));
        switch (accessor.componentType) {
            case 5126: return (i, c) => data.getFloat32(i * stride + c * 4, true);
            case 5125: return (i, c) => data.getUint32(i * stride + c * 4, true);
            case 5123: return (i, c) => data.getUint16(i * stride + c * 2, true);
            default: return (i, c) => data.getUint8(i * stride + c);
        }
    };

    const partsOf = (id: string): readonly Part[] => index().get(id) ?? [];

    /** Each of `parts` that can be read: its vertex reader, where the node places it, and the
     *  corners of each of its triangles (indices into the primitive's vertices), in order. */
    const readable = (parts: readonly Part[]): ReadPart[] => {
        const out: ReadPart[] = [];
        for (const {primitive, matrix, start, count} of parts) {
            if ((primitive.mode ?? 4) !== 4) continue;
            if (Object.keys(primitive.extensions ?? {}).some((e) => /draco|meshopt/i.test(e))) continue;
            const posAccessor = primitive.attributes?.POSITION;
            const pos = posAccessor !== undefined ? reader(posAccessor) : null;
            const posCount = posAccessor !== undefined ? (doc.accessors?.[posAccessor]?.count ?? 0) : 0;
            if (!pos) continue;
            const idx = primitive.indices !== undefined ? reader(primitive.indices) : null;
            const idxCount = primitive.indices !== undefined ? (doc.accessors?.[primitive.indices]?.count ?? 0) : posCount;
            if (primitive.indices !== undefined && !idx) continue;
            const from = Math.max(0, start);
            const to = Math.min(idxCount, count < 0 ? idxCount : from + count);
            const corners: number[] = [];
            for (let k = from; k + 2 < to; k += 3) {
                const a = idx ? idx(k, 0) : k, b = idx ? idx(k + 1, 0) : k + 1, c = idx ? idx(k + 2, 0) : k + 2;
                if (a >= posCount || b >= posCount || c >= posCount) continue;
                corners.push(a, b, c);
            }
            out.push({pos, matrix, corners});
        }
        return out;
    };

    /** Vertex `v` of a part, placed by its node and then `offset`, onto the end of `out`. */
    const place = (out: number[], pos: (i: number, c: number) => number, m: number[], v: number, offset: readonly [number, number, number]): void => {
        const x = pos(v, 0), y = pos(v, 1), z = pos(v, 2);
        out.push(
            m[0] * x + m[4] * y + m[8] * z + m[12] + offset[0],
            m[1] * x + m[5] * y + m[9] * z + m[13] + offset[1],
            m[2] * x + m[6] * y + m[10] * z + m[14] + offset[2],
        );
    };

    /** The triangles of `parts` as one mesh, where the FILE has them: what an animation or a pose does to a node
     *  since is in neither way of reading. One part is nearly always read the quick way, the rest number by number. */
    const trianglesOf = (parts: readonly Part[], offset: readonly [number, number, number]): ObjectTriangles | null => {
        const quick = parts.length === 1 ? flatTriangles(parts[0], offset) : null;
        if (quick) return quick;
        const positions: number[] = [];
        const indices: number[] = [];
        for (const {pos, matrix, corners} of readable(parts)) {
            // Only the vertices the range uses, each placed once.
            const remap = new Map<number, number>();
            for (const v of corners) {
                let at = remap.get(v);
                if (at === undefined) {
                    at = positions.length / 3;
                    remap.set(v, at);
                    place(positions, pos, matrix, v, offset);
                }
                indices.push(at);
            }
        }
        if (!indices.length) return null;
        return {positions: Float32Array.from(positions), indices: Uint32Array.from(indices)};
    };

    return {
        triangles: (id, offset = [0, 0, 0]) => trianglesOf(partsOf(id), offset),
        trianglesByNode(id, offset = [0, 0, 0]) {
            const byNode = new Map<number, Part[]>();
            for (const part of partsOf(id)) {
                const list = byNode.get(part.nodes[0]);
                if (list) list.push(part);
                else byNode.set(part.nodes[0], [part]);
            }
            const out: NodeTriangles[] = [];
            for (const parts of byNode.values()) {
                const triangles = trianglesOf(parts, offset);
                if (triangles) out.push({...triangles, nodes: parts[0].nodes});
            }
            return out;
        },
        vertices(id, offset = [0, 0, 0]) {
            const positions: number[] = [];
            for (const {pos, matrix, corners} of readable(partsOf(id))) {
                const used = Array.from(new Set(corners)).sort((a, b) => a - b);
                for (const v of used) place(positions, pos, matrix, v, offset);
            }
            return positions.length ? Float32Array.from(positions) : null;
        },
    };
}
