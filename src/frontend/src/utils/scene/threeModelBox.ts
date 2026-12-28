// The box of the models in the three.js scene (`useModelState.boundingBox`, which the three.js
// viewport's `modelBounds` answers with): one box per thing that was put in the scene, measured once
// when it is, and their union published. What has left the scene, by whichever path, is left out, and
// with nothing left the box is null, so nothing goes on measuring by a model that is gone.
import * as THREE from "three";

import {useModelState} from "@/state/modelState";
import {getViewerRuntime} from "@/state/viewerRuntime";

const boxes = new Map<THREE.Object3D, THREE.Box3>();

/** In the scene on screen: not in one the viewer has left, nor in a comparison view's own. */
const inScene = (object: THREE.Object3D): boolean => {
    let top = object;
    while (top.parent) top = top.parent;
    return top === getViewerRuntime().scene.current;
};

/** `object`, now in the scene, is part of what is shown, and `box` (world) is where it is: measured here
 *  when the caller has not. */
export function addThreeModelBox(object: THREE.Object3D, box: THREE.Box3 = new THREE.Box3().setFromObject(object)): void {
    if (!box.isEmpty()) boxes.set(object, box.clone());
    refreshThreeModelBox();
}

/** Publish the box again after something was taken out of the scene. One look per object, no vertex. */
export function refreshThreeModelBox(): void {
    const union = new THREE.Box3();
    for (const [object, box] of boxes) {
        if (inScene(object)) union.union(box);
        else boxes.delete(object);
    }
    const {boundingBox, setBoundingBox} = useModelState.getState();
    if (!union.isEmpty()) setBoundingBox(union);
    else if (boundingBox) setBoundingBox(null);
}
