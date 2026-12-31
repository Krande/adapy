import * as THREE from "three";
import {vertexNormals} from "./vertexNormals";

/** CustomBatchedMesh addresses what it draws, hides and selects as ranges of the index buffer. A
 *  mesh written without one (every three vertices a triangle) gets the index that says the same. */
export function ensureIndexed(geometry: THREE.BufferGeometry): void {
    const position = geometry.getAttribute("position");
    if (geometry.index || !position) return;
    const count = position.count;
    const index = count > 65535 ? new Uint32Array(count) : new Uint16Array(count);
    for (let i = 0; i < count; i++) index[i] = i;
    geometry.setIndex(new THREE.BufferAttribute(index, 1));
}

/** Vertex normals for a mesh written without them, made when something smooth-shaded is first drawn
 *  with its vertices: a flat material takes its normals from the surface in the shader and reads none.
 *  Normals that are there stay. */
export function ensureNormals(geometry: THREE.BufferGeometry): void {
    const position = geometry.getAttribute("position");
    if (!position || geometry.getAttribute("normal")) return;
    const index = geometry.index;
    if (index && position instanceof THREE.BufferAttribute && position.array instanceof Float32Array && position.itemSize === 3) {
        geometry.setAttribute("normal", new THREE.BufferAttribute(vertexNormals(position.array, index.array), 3));
    } else {
        geometry.computeVertexNormals();
    }
}
