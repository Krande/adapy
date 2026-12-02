/**
 * MIRROR preview OVERLAY -- what the open Mirror panel shows in the 3D scene before Apply: the
 * mirror plane itself (a translucent rectangle sized to the selection's bounds) and a ghost of
 * every item the draft would create, drawn exactly where `applyMirror` would place them. Built
 * from the same pure data `CellBuilderMirrorPanel.tsx`'s numeric readout already uses
 * (`./mirrorPreview.ts`, deliberately left unchanged -- see its own header), so the 3D ghost can
 * never drift from the readout or from Apply itself. Nothing is drawn while the panel is closed
 * (`mirrorDraft` null) or nothing is targeted.
 *
 * One frame per structure (./structureFrames.ts), as the COG and ports overlays draw into: a
 * selection spanning more than one structure is out of scope today, same as it is for
 * `utils/cellbuilder/mirror.ts`'s `unionBounds` ("each box in the SAME frame -- the caller
 * resolves structure origins first"), so the plane and every ghost are drawn in the explicit
 * selection's own one structure.
 */

import * as THREE from "three";
import {useCellBuilderStore} from "@/state/cellBuilderStore";
import {requestRender} from "@/state/perfStore";
import {unionBounds, type MirrorBounds} from "@/utils/cellbuilder/mirror";
import {mirrorPreview} from "./mirrorPreview";
import {GHOST_COLOR, MIRROR_PLANE_COLOR, MIRROR_PLANE_MARGIN, MIRROR_PLANE_OPACITY} from "./sceneConstants";
import type {CellBuilderScene} from "./sceneContext";
import {boxStructure, structureFrame} from "./structureFrames";

function disposeObject(o: THREE.Object3D): void {
    o.traverse((child) => {
        if (child instanceof THREE.Mesh) {
            child.geometry.dispose();
            const mats = Array.isArray(child.material) ? child.material : [child.material];
            mats.forEach((m) => m.dispose());
        }
    });
}

/** Drop every drawn preview item and the plane -- called on every rebuild (so a stale ghost never
 *  lingers behind a fresh one) and whenever the panel closes (cancel, apply, or Escape). */
export const clearMirrorPreview = (ctx: CellBuilderScene): void => {
    for (const frame of [...ctx.mirrorPreviewGroup.children]) {
        disposeObject(frame);
        ctx.mirrorPreviewGroup.remove(frame);
    }
};

/** A ghost box in the SAME translucent-green look as the placement ghost (`ctx.ghost`, sceneContext.ts)
 *  -- the look this preview reuses rather than inventing a second one, per `size`, centred at `origin`. */
function makeGhostBox(origin: readonly [number, number, number], size: readonly [number, number, number]): THREE.Mesh {
    const mesh = new THREE.Mesh(
        new THREE.BoxGeometry(size[0], size[1], size[2]),
        new THREE.MeshBasicMaterial({color: GHOST_COLOR, transparent: true, opacity: 0.35, depthWrite: false}),
    );
    mesh.position.set(origin[0] + size[0] / 2, origin[1] + size[1] / 2, origin[2] + size[2] / 2);
    mesh.raycast = () => {}; // a preview, never picked
    mesh.userData.__excludeFromFit = true;
    return mesh;
}

/** The mirror plane: an explicit quad (built the same way the selected-face overlay is,
 *  overlays.ts's `updateFaceOverlay`) in the two axes `axis` leaves alone, sized to `bounds` on
 *  those axes plus a margin so it visibly extends past the boxes it mirrors, at `planePosition`
 *  on `axis`. */
function makePlaneMesh(bounds: MirrorBounds, axis: 0 | 1 | 2, planePosition: number): THREE.Mesh {
    const [a1, a2] = ([0, 1, 2] as const).filter((a) => a !== axis) as [0 | 1 | 2, 0 | 1 | 2];
    const lo1 = bounds.min[a1] - MIRROR_PLANE_MARGIN;
    const hi1 = bounds.max[a1] + MIRROR_PLANE_MARGIN;
    const lo2 = bounds.min[a2] - MIRROR_PLANE_MARGIN;
    const hi2 = bounds.max[a2] + MIRROR_PLANE_MARGIN;
    const corner = (v1: number, v2: number): [number, number, number] => {
        const p: [number, number, number] = [0, 0, 0];
        p[axis] = planePosition;
        p[a1] = v1;
        p[a2] = v2;
        return p;
    };
    const c0 = corner(lo1, lo2);
    const c1 = corner(hi1, lo2);
    const c2 = corner(hi1, hi2);
    const c3 = corner(lo1, hi2);
    const geo = new THREE.BufferGeometry();
    geo.setAttribute("position", new THREE.BufferAttribute(new Float32Array([...c0, ...c1, ...c2, ...c3]), 3));
    geo.setIndex(new THREE.BufferAttribute(new Uint16Array([0, 1, 2, 0, 2, 3]), 1));
    geo.computeBoundingSphere();
    const mesh = new THREE.Mesh(
        geo,
        new THREE.MeshBasicMaterial({
            color: MIRROR_PLANE_COLOR,
            transparent: true,
            opacity: MIRROR_PLANE_OPACITY,
            depthWrite: false,
            side: THREE.DoubleSide,
        }),
    );
    mesh.raycast = () => {};
    mesh.userData.__excludeFromFit = true;
    return mesh;
}

/** Redraw the preview from the store's live mirror draft -- the plane plus a ghost of every item
 *  the draft would create. Clears (and draws nothing) when the panel is closed, or when
 *  `mirrorSelection()` targets nothing. */
export const rebuildMirrorPreview = (ctx: CellBuilderScene): void => {
    clearMirrorPreview(ctx);
    const st = useCellBuilderStore.getState();
    const draft = st.mirrorDraft;
    if (!draft) {
        requestRender();
        return;
    }
    const selected = st.mirrorSelection();
    const preview = mirrorPreview(selected, draft, st.gridStep);
    const bounds = unionBounds(selected);
    if (!preview || !bounds || !selected.length) {
        requestRender();
        return;
    }
    // The explicit selection's own structure: the one frame that can be right for the whole
    // preview, since unionBounds (what both the readout and Apply itself use) already assumes a
    // single frame for the entire selection.
    const structure = boxStructure(st, {cell: selected[0]});
    const frame = structureFrame(ctx.mirrorPreviewGroup, structure, st.groups);
    frame.add(makePlaneMesh(bounds, draft.axis, preview.planePosition));
    for (const item of preview.items) frame.add(makeGhostBox(item.origin, item.size));
    requestRender();
};
