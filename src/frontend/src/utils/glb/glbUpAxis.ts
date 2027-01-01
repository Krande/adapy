// Which way is up in a GLB's own coordinates, said in the file itself.
//
// The viewer's world is Z-up and so are adapy's own GLBs. glTF's convention is Y-up, and a file that
// follows it lies on its side here. Nothing in such a file tells the two apart, so the user says it.
// What they say is written into the file: ONE node around everything in the scene, which turns it
// upright, marked as added here. Every reader of the file then agrees (both viewports, the clash
// check, an export, a link), with no setting beside it that a copy or a replaced file could lose.
//
// Only the JSON chunk changes. The vertex data is neither read nor touched, so this works whatever
// the meshes are compressed with, costs no memory for a large file, and "Z is up" gives back
// the scene as it was.
//
// A node around the roots, not a rotation on each: a root may be moved by an animation, which would
// overwrite it, and the three.js loader takes only the position of a mesh's own node over.

const GLB_MAGIC = 0x46546c67;
const CHUNK_JSON = 0x4e4f534a;
const MARK = "ada_up_axis";

export type UpAxis = "z" | "y";

/** (x, y, z) -> (x, -z, y), column-major: the same turn as `sourceUpAxisMatrix("y")`, in exact numbers. */
export const Y_UP_TO_Z_UP: readonly number[] = [1, 0, 0, 0, 0, 0, 1, 0, 0, -1, 0, 0, 0, 0, 0, 1];

interface GltfNode {
    children?: number[];
    extras?: Record<string, unknown>;
}

interface Gltf {
    scene?: number;
    scenes?: {nodes?: number[]}[];
    nodes?: GltfNode[];
}

/** The scene viewers show, its only root when that is the node added here, or null. */
function turnedBy(gltf: Gltf): {scene: {nodes?: number[]}; added: number | null} | null {
    const scene = gltf.scenes?.[gltf.scene ?? 0];
    if (!scene?.nodes?.length || !gltf.nodes) return null;
    const only = scene.nodes.length === 1 ? scene.nodes[0] : null;
    return {scene, added: only !== null && gltf.nodes[only]?.extras?.[MARK] === "y" ? only : null};
}

/** `gltf` changed in place so that its contents are read as `up`. False when they already are. */
export function setGltfUpAxis(gltf: Gltf, up: UpAxis): boolean {
    const found = turnedBy(gltf);
    if (!found) throw new Error("the file has no scene to turn");
    const {scene, added} = found;
    if ((up === "y") === (added !== null)) return false;
    const nodes = gltf.nodes!;
    if (up === "y") {
        const roots = scene.nodes!;
        // A node with a parent can't be a root of another scene as well.
        if (gltf.scenes!.some((s) => s !== scene && s.nodes?.some((n) => roots.includes(n)))) {
            throw new Error("the file has several scenes that share their parts");
        }
        nodes.push({name: "Y-up to Z-up", matrix: [...Y_UP_TO_Z_UP], children: roots, extras: {[MARK]: "y"}} as GltfNode);
        scene.nodes = [nodes.length - 1];
        return true;
    }
    scene.nodes = nodes[added!].children ?? [];
    // Left where it is when something was added after it: taking it out would renumber the rest.
    if (added === nodes.length - 1) nodes.pop();
    return true;
}

/** The GLB `file` with its contents read as `up`, or null when they already are. Throws on anything
 *  that is not a GLB, or cannot be turned. */
export async function withUpAxis(file: Blob, up: UpAxis): Promise<Blob | null> {
    const head = new DataView(await file.slice(0, 20).arrayBuffer());
    if (head.byteLength < 20 || head.getUint32(0, true) !== GLB_MAGIC || head.getUint32(4, true) !== 2 || head.getUint32(16, true) !== CHUNK_JSON) {
        throw new Error("not a GLB file");
    }
    const length = head.getUint32(12, true);
    const total = head.getUint32(8, true);
    if (total !== file.size || 20 + length > total) throw new Error("the GLB file is incomplete");
    const gltf = JSON.parse(await file.slice(20, 20 + length).text()) as Gltf;
    if (!setGltfUpAxis(gltf, up)) return null;
    const text = new TextEncoder().encode(JSON.stringify(gltf));
    const json = new Uint8Array((text.length + 3) & ~3).fill(0x20);
    json.set(text);
    const start = new DataView(new ArrayBuffer(20));
    start.setUint32(0, GLB_MAGIC, true);
    start.setUint32(4, 2, true);
    start.setUint32(8, total - length + json.length, true);
    start.setUint32(12, json.length, true);
    start.setUint32(16, CHUNK_JSON, true);
    return new Blob([start.buffer as ArrayBuffer, json, file.slice(20 + length)], {type: "model/gltf-binary"});
}
