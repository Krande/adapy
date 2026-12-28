import * as THREE from "three";

import {selectionEdgeColor as selectionEdgeHex, useAppearanceStore} from "@/state/appearanceStore";
import {requestRender} from "@/state/perfStore";

// The selection's fill on the three.js viewport: ONE THREE.Color, the appearance setting
// `selectionColor`. Every material and uniform that draws the selection holds this very object,
// not a copy of it (`selectionMaterial`, `selectionColor`), so a change of the setting reaches every
// one of them at once, with no walk over the scene.

export const selectedMaterial = new THREE.MeshStandardMaterial({
    color: useAppearanceStore.getState().selectionColor,
    side: THREE.DoubleSide,
});

/** The selection's colour (linear, as three.js holds it): shared, never to be set by its users. */
export function selectionColor(): THREE.Color {
    return selectedMaterial.color;
}

const edgeColor = new THREE.Color(selectionEdgeHex());

/** The colour of the selected part's own edges (linear, shared like `selectionColor`): a darker
 *  shade of the selection colour (`selectionEdgeColor` of the appearance store). */
export function selectionEdgeColor(): THREE.Color {
    return edgeColor;
}

/** A copy of `selectedMaterial` to configure as its user needs (sides, offsets, passes), drawing in
 *  the selection's colour as it is now and after any change of the setting. */
export function selectionMaterial(): THREE.MeshStandardMaterial {
    const material = selectedMaterial.clone();
    material.color = selectedMaterial.color;
    return material;
}

useAppearanceStore.subscribe((s, prev) => {
    if (s.selectionColor === prev.selectionColor) return;
    selectedMaterial.color.set(s.selectionColor);
    edgeColor.set(selectionEdgeHex(s));
    requestRender();
});

// export const defaultMaterial = new THREE.MeshStandardMaterial({color: 'white', side: THREE.DoubleSide});
export const defaultMaterial = new THREE.MeshStandardMaterial({
      color: 0x808080, // Gray color
      metalness: 0.1,
      roughness: 0.5,
      flatShading: true, // Enable flat shading
      side: THREE.DoubleSide,
    });
