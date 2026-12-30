// The world boxes of the objects loaded in the three.js viewport, as the scene-extents detector takes
// them: six numbers per object. A merged mesh holds many objects, one per draw range.
import * as THREE from "three";

type Ranged = THREE.Mesh & {drawRanges?: ReadonlyMap<string, readonly [number, number]>};

/** The boxes of a geometry's objects in its own coordinates: read once, a loaded geometry is not edited. */
const localBoxes = new WeakMap<THREE.BufferGeometry, Float64Array>();

function boxesOf(mesh: Ranged): Float64Array {
    const geometry = mesh.geometry;
    const known = localBoxes.get(geometry);
    if (known) return known;
    const position = geometry.getAttribute("position");
    const index = geometry.index;
    const count = index ? index.count : (position?.count ?? 0);
    const ranges: Iterable<readonly [number, number]> = mesh.drawRanges?.size ? mesh.drawRanges.values() : [[0, count]];
    const out: number[] = [];
    if (position) {
        for (const [start, n] of ranges) {
            const b = [Infinity, Infinity, Infinity, -Infinity, -Infinity, -Infinity];
            for (let i = start; i < Math.min(start + n, count); i++) {
                const v = index ? index.getX(i) : i;
                const x = position.getX(v), y = position.getY(v), z = position.getZ(v);
                if (x < b[0]) b[0] = x;
                if (y < b[1]) b[1] = y;
                if (z < b[2]) b[2] = z;
                if (x > b[3]) b[3] = x;
                if (y > b[4]) b[4] = y;
                if (z > b[5]) b[5] = z;
            }
            if (b[0] <= b[3]) out.push(...b);
        }
    }
    const boxes = Float64Array.from(out);
    localBoxes.set(geometry, boxes);
    return boxes;
}

/** Hung on a merged mesh and drawn from its triangles (its pick mesh, a selection's or a mark's overlay): no
 *  object of the model, and there or not depending on when one looks. */
const isHelperOf = (o: THREE.Object3D): boolean => !(o as Ranged).drawRanges && !!(o.parent as Ranged | null)?.drawRanges;

export function threeObjectBoxes(roots: Iterable<THREE.Object3D>): number[] {
    const out: number[] = [];
    const box = new THREE.Box3();
    for (const root of roots) {
        root.updateWorldMatrix(true, true);
        root.traverse((o) => {
            if (!(o as THREE.Mesh).isMesh || isHelperOf(o)) return;
            const local = boxesOf(o as Ranged);
            for (let i = 0; i < local.length; i += 6) {
                box.min.set(local[i], local[i + 1], local[i + 2]);
                box.max.set(local[i + 3], local[i + 4], local[i + 5]);
                box.applyMatrix4(o.matrixWorld);
                out.push(box.min.x, box.min.y, box.min.z, box.max.x, box.max.y, box.max.z);
            }
        });
    }
    return out;
}
