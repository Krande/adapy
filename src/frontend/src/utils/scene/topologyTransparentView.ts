/**
 * T3: Topology Output's "Transparent" view. Every loaded design (CAD) model's plates and solids
 * are drawn translucent, in their own colour; beams, stiffeners and girders (every ada.Beam --
 * object metadata `type: "Beam"`) stay fully opaque. An FEA result mesh is never touched
 * (`CustomBatchedMesh.is_design` gates it).
 *
 * The classification source is the SAME one `colorBy.ts`'s design-property painter already
 * reads -- `useLineageStore`'s per-CAD-file `metadataByName`, keyed by the object's own name
 * (the draw-range id) -- not `CustomBatchedMesh.ada_ext_data` directly, so this agrees with
 * what the Properties panel and "Colour by Material/Section/Thickness" already call a Beam.
 * A range with no type metadata at all (an untagged solid) defaults to the translucent bucket:
 * conservative, since only an explicit "Beam" tag is a reason to keep something opaque.
 */

import {loadedSourceGroups} from "@/state/modelState";
import {useLineageStore} from "@/state/lineageStore";
import {requestRender} from "@/state/perfStore";
import {CustomBatchedMesh} from "@/utils/mesh_select/CustomBatchedMesh";
import {useTopologyViewStore, type TopologyViewMode} from "@/state/topologyViewStore";

/** Apply (`on`) or clear (`!on`) the Transparent view over every loaded design model. Idempotent;
 *  called both when the user flips the toggle and whenever a (re)compiled result lands in the
 *  scene (`jobsSlice.ts`'s `viewResult`, the same spot `reapplyGroupViewToResult` runs from) --
 *  a freshly loaded `CustomBatchedMesh` starts with nothing of its own, so a result built while
 *  Transparent view was already on needs telling again. */
export function applyTopologyTransparentView(on: boolean): void {
    for (const entry of useLineageStore.getState().entries.values()) {
        const cad = entry.cad;
        if (!cad) continue;
        const group = loadedSourceGroups.get(cad.fileName);
        if (!group) continue;
        group.traverse((o) => {
            if (!(o instanceof CustomBatchedMesh) || !o.is_design) return;
            if (!on) {
                o.setTransparentView(null);
                return;
            }
            const ids = new Set<string>();
            for (const rangeId of o.drawRanges.keys()) {
                const meta = cad.metadataByName.get(rangeId) as {type?: string} | undefined;
                if (meta?.type !== "Beam") ids.add(rangeId);
            }
            o.setTransparentView(ids);
        });
    }
    requestRender();
}

/** Pick the toolbar's View mode: updates `useTopologyViewStore` and applies it to the scene in
 *  one call -- the one path both the mode toolbar's `<select>` and the core command use, so
 *  neither can move the store without the other. */
export function setTopologyViewMode(mode: TopologyViewMode): void {
    useTopologyViewStore.getState().setMode(mode);
    applyTopologyTransparentView(mode === "transparent");
}

/** Re-apply the CURRENT View mode -- called wherever a (re)compiled result lands in the scene
 *  (`jobsSlice.ts`'s `viewResult`), since a freshly loaded `CustomBatchedMesh` starts with
 *  nothing of its own even while Transparent view is already on. A no-op in "default". */
export function reapplyTopologyTransparentView(): void {
    applyTopologyTransparentView(useTopologyViewStore.getState().mode === "transparent");
}
