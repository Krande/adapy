// T3: Topology Output's "Transparent" view (CustomBatchedMesh.setTransparentView) draws some
// ranges translucent, in their own colour. Picking must agree with what that looks like: a click
// through a translucent plate/solid should reach what is behind it, not stop at the plate -- but
// a plate with nothing opaque behind it must still be pickable, so "transparent" never means
// "unclickable".
//
// The retry: pick normally; if it resolved to a transparent range, ask the SAME mesh to exclude
// just that one range from its picker's next sync only (`CustomBatchedMesh.setPickExcluded` --
// touches no real visibility/material/group, only `GpuMeshPicker`'s own pick-only geometry) and
// pick again. A hit now is "what is behind it"; a miss means nothing solid is there, so the
// original (transparent) hit is kept. One retry, not a peel through several layers: the brief
// asks for "the nearest non-transparent object behind it", singular.
//
// NATIVE/ADACPP NOTE: `setPickExcluded` is a three.js-only seam (`GpuMeshPicker` is the only
// reader). The adacpp WebGPU renderer's own pick reads its own instance/segment state and knows
// nothing of it, so on that backend the retry is a harmless no-op -- the second pick lands on the
// exact same transparent hit, which this still returns correctly (satisfies "still pickable with
// nothing behind it" trivially; "picks through to behind it" is three.js-only for now, documented
// here rather than built against an opaque, unverifiable native pick path).

import {CustomBatchedMesh} from "@/utils/mesh_select/CustomBatchedMesh";
import {pickMeshAt} from "@/viewport/picking";
import type {GpuMeshPickResult} from "@/utils/mesh_select/GpuMeshPicker";

/** `pickMeshAt`, refined for T3: a hit on a Transparent-view range tries once more with that
 *  range excluded from picking, keeping the original hit only if the retry found nothing. */
export async function pickMeshThroughTransparency(clientX: number, clientY: number): Promise<GpuMeshPickResult> {
    const pick = await pickMeshAt(clientX, clientY);
    if (!pick || !(pick.mesh instanceof CustomBatchedMesh) || !pick.mesh.isRangeTransparentView(pick.rangeId)) {
        return pick;
    }
    const mesh = pick.mesh;
    mesh.setPickExcluded(new Set([pick.rangeId]));
    try {
        const behind = await pickMeshAt(clientX, clientY);
        return behind ?? pick;
    } finally {
        mesh.setPickExcluded(null);
    }
}
