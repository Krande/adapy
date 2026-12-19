// Topology Output's "Transparent" view (CustomBatchedMesh.setTransparentView) draws some
// ranges translucent, in their own colour. Picking must agree with what that looks like: a click
// through a translucent plate/solid should reach what is behind it, not stop at the plate -- but
// a plate with nothing opaque behind it must still be pickable, so "transparent" never means
// "unclickable".
//
// The retry: pick normally; if it resolved to a transparent range, ask that range's mesh to
// exclude it from its picker's next sync only (`CustomBatchedMesh.setPickExcluded` -- touches no
// real visibility/material/group, only `GpuMeshPicker`'s own pick-only geometry) and pick again.
// A hit on ANOTHER transparent range peels that one too (the exclusion set grows, per mesh --
// two transparent decks stacked over a beam, say, are usually two ranges of the SAME mesh, but
// nothing here assumes that); an opaque hit, or a miss, ends it. Capped at
// `MAX_TRANSPARENT_LAYERS` peels so a pathological stack of many transparent ranges cannot loop
// the pointer handler forever -- past the cap, the last transparent hit found is returned, same as
// a miss would be.
//
// `setPickExcluded` is a three.js-only seam (`GpuMeshPicker` is the only reader). A picker that
// does not consult it answers the same transparent hit again; that hit is returned (no progress,
// so no further peeling).

import {CustomBatchedMesh} from "@/utils/mesh_select/CustomBatchedMesh";
import {pickMeshAt} from "@/viewport/picking";
import type {GpuMeshPickResult} from "@/utils/mesh_select/GpuMeshPicker";

/** How many transparent ranges one pick peels through before giving up and returning the last one
 *  found, same as a miss. Generous for any real stack of Transparent-view plates/solids; a floor
 *  against a pathological one looping the pointer handler. */
const MAX_TRANSPARENT_LAYERS = 8;

/** `pickMeshAt` (or the `pickMesh` given in its place), refined for Transparent view: a hit on a Transparent-view range tries again with it excluded
 *  from picking, and again on each further transparent hit (up to `MAX_TRANSPARENT_LAYERS`),
 *  keeping the last hit found once a retry lands on an opaque range or finds nothing at all. */
export async function pickMeshThroughTransparency(
    clientX: number,
    clientY: number,
    pickMesh: (clientX: number, clientY: number) => Promise<GpuMeshPickResult> = pickMeshAt,
): Promise<GpuMeshPickResult> {
    let pick = await pickMesh(clientX, clientY);
    if (!pick || !(pick.mesh instanceof CustomBatchedMesh) || !pick.mesh.isRangeTransparentView(pick.rangeId)) {
        return pick;
    }
    const excludedByMesh = new Map<CustomBatchedMesh, Set<string>>();
    try {
        for (let layer = 0; layer < MAX_TRANSPARENT_LAYERS; layer++) {
            const mesh = pick.mesh as CustomBatchedMesh;
            let excluded = excludedByMesh.get(mesh);
            if (!excluded) {
                excluded = new Set<string>();
                excludedByMesh.set(mesh, excluded);
            }
            excluded.add(pick.rangeId);
            mesh.setPickExcluded(excluded);
            const behind = await pickMesh(clientX, clientY);
            if (!behind) return pick; // nothing further behind: keep the last transparent hit
            if (!(behind.mesh instanceof CustomBatchedMesh) || !behind.mesh.isRangeTransparentView(behind.rangeId)) {
                return behind; // opaque: this is what the click reaches
            }
            if (excludedByMesh.get(behind.mesh)?.has(behind.rangeId)) return pick; // no progress (a
            // picker that does not consult the exclusion at all, see the note above): the same
            // transparent hit again, not a new layer to peel.
            pick = behind; // another transparent layer: peel it too
        }
        return pick; // cap reached: stop peeling, same as a miss would have
    } finally {
        for (const mesh of excludedByMesh.keys()) mesh.setPickExcluded(null);
    }
}
