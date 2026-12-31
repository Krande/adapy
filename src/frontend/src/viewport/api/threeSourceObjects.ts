// `ViewportApi.sourceObjects` on the three.js viewport: an object is a draw range of the model's
// batched meshes (one range per mesh that draws it), named by the model's id_hierarchy.
import type * as THREE from "three";

import {loadedSourceGroups} from "@/state/modelState";
import {rangeBounds} from "@/utils/bboxSelection/rangeBounds";
import {rangeTriangles} from "@/utils/glb/rangeTriangles";
import type {CustomBatchedMesh} from "@/utils/mesh_select/CustomBatchedMesh";
import {idHierarchyOf, isBatched, sourceSpaceRoot} from "@/utils/scene/meshLookup";
import type {ObjectMesh, SourceObjects} from "./sourceObjects";
import {restPlaces} from "./threeRestPlaces";

/** The objects of the model loaded as `sourceName`; null when no such model is in the scene. */
export function threeSourceObjects(sourceName: string): SourceObjects | null {
    const group = loadedSourceGroups.get(sourceName);
    if (!group) return null;
    const meshes: CustomBatchedMesh[] = [];
    group.traverse((o) => void (isBatched(o) && meshes.push(o)));
    if (!meshes.length) return null;
    const names = idHierarchyOf(group);
    const nameOf = (id: string): string | null => names?.[id]?.[0] ?? null;
    // The wrapper the loader registers stands at the origin, unless its model is drawn beside its place.
    const root = sourceSpaceRoot(group);
    const wrapped = root !== group;
    const moved = (): THREE.Vector3Tuple => (wrapped ? [group.position.x, group.position.y, group.position.z] : [0, 0, 0]);
    return {
        model: meshes[0].unique_key,
        nameOf,
        forEach(visit) {
            const [dx, dy, dz] = moved();
            const shift = [dx, dy, dz, dx, dy, dz];
            const boxes = new Map<string, Float64Array>();
            const rest = restPlaces(root);
            if (rest) root.updateWorldMatrix(true, false);
            for (const mesh of meshes) {
                // A part that moves: where it rests, whatever moment is shown.
                const still = rest?.get(mesh);
                const rb = still ? rangeBounds(mesh, still.clone().premultiply(root.matrixWorld)) : rangeBounds(mesh);
                if (!rb) continue;
                for (let r = 0; r < rb.ids.length; r++) {
                    const at = r * 6;
                    if (!(rb.bounds[at] <= rb.bounds[at + 3])) continue;
                    const box = boxes.get(rb.ids[r]);
                    if (!box) {
                        boxes.set(rb.ids[r], Float64Array.from(rb.bounds.subarray(at, at + 6), (v, k) => v - shift[k]));
                        continue;
                    }
                    for (let k = 0; k < 3; k++) {
                        box[k] = Math.min(box[k], rb.bounds[at + k] - shift[k]);
                        box[k + 3] = Math.max(box[k + 3], rb.bounds[at + k + 3] - shift[k]);
                    }
                }
            }
            for (const [id, box] of boxes) visit(id, nameOf(id) ?? id, box);
        },
        triangles(id) {
            if (restPlaces(root)) return null;
            const shift = moved();
            const own = meshes.filter((mesh) => mesh.drawRanges?.has(id));
            const quick = own.length === 1 ? plainRange(own[0], id, shift) : null;
            if (quick) return quick;
            const positions: number[] = [], indices: number[] = [];
            for (const mesh of own) if (!addRange(mesh, id, shift, positions, indices)) return null;
            return indices.length ? {positions, indices} : null;
        },
    };
}

const deformed = (mesh: CustomBatchedMesh): boolean => (mesh.morphTargetInfluences ?? []).some((w) => w !== 0);

/** The triangles of draw range `id` of `mesh`, read from its plain arrays: what nearly every mesh has, and
 *  quicker. Null when it has others (or is deformed); `addRange` then says what there is. */
function plainRange(mesh: CustomBatchedMesh, id: string, shift: THREE.Vector3Tuple): ObjectMesh | null {
    const range = mesh.drawRanges.get(id);
    const geometry = mesh.geometry as THREE.BufferGeometry;
    const position = geometry.attributes.position as THREE.BufferAttribute & {isInterleavedBufferAttribute?: boolean};
    const index = geometry.index?.array;
    if (!range || deformed(mesh) || !position || position.isInterleavedBufferAttribute || !(position.array instanceof Float32Array)) return null;
    if (!(index instanceof Uint32Array || index instanceof Uint16Array)) return null;
    mesh.updateWorldMatrix(true, false);
    return rangeTriangles(position.array, index, range[0], range[1], mesh.matrixWorld.elements, [-shift[0], -shift[1], -shift[2]]);
}

/** Put the triangles of draw range `id` of `mesh` onto the end of `positions` and `indices`, none when it
 *  draws none of it. False when they are drawn elsewhere than the mesh says (a deformed result). */
function addRange(mesh: CustomBatchedMesh, id: string, shift: THREE.Vector3Tuple, positions: number[], indices: number[]): boolean {
    const range = mesh.drawRanges?.get(id);
    if (!range) return true;
    if (deformed(mesh)) return false;
    const geometry = mesh.geometry as THREE.BufferGeometry;
    const index = geometry.index, position = geometry.attributes.position as THREE.BufferAttribute | undefined;
    if (!index || !position) return true;
    mesh.updateWorldMatrix(true, false);
    const m = mesh.matrixWorld.elements;
    const own = new Map<number, number>();
    for (let i = range[0]; i < range[0] + range[1]; i++) {
        const v = index.getX(i);
        let at = own.get(v);
        if (at === undefined) {
            own.set(v, (at = positions.length / 3));
            const x = position.getX(v), y = position.getY(v), z = position.getZ(v);
            positions.push(
                m[0] * x + m[4] * y + m[8] * z + m[12] - shift[0],
                m[1] * x + m[5] * y + m[9] * z + m[13] - shift[1],
                m[2] * x + m[6] * y + m[10] * z + m[14] - shift[2],
            );
        }
        indices.push(at);
    }
    return true;
}
