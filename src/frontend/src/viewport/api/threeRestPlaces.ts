// Where the meshes of a model whose parts move (an animation, a pose) stood before anything moved them, on the
// three.js viewport: the place the model's metadata speaks of, whatever moment is shown. Noted by what moves
// them, just before it first does; a model nothing moves is not in here.
import {Matrix4, type Object3D} from "three";

import {isBatched} from "@/utils/scene/meshLookup";

const rest = new WeakMap<Object3D, Map<Object3D, Matrix4>>();

/** Keep where the meshes under `root`, the loaded scene, are now, against `root` itself. Only the first call counts. */
export function noteRestPlaces(root: Object3D): void {
    if (rest.has(root)) return;
    const places = new Map<Object3D, Matrix4>();
    root.updateWorldMatrix(true, true);
    const inverse = root.matrixWorld.clone().invert();
    root.traverse((o) => void (isBatched(o) && places.set(o, new Matrix4().multiplyMatrices(inverse, o.matrixWorld))));
    rest.set(root, places);
}

/** What `noteRestPlaces` kept of `root`; null for a model whose parts stand still. */
export const restPlaces = (root: Object3D): ReadonlyMap<Object3D, Matrix4> | null => rest.get(root) ?? null;
