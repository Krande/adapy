/**
 * Topology Output's "Transparent" view. Every loaded design (CAD) model's plates and solids
 * are drawn translucent, in their own colour; beams, stiffeners and girders (every ada.Beam --
 * object metadata `type: "Beam"`) stay fully opaque. An FEA result mesh is never touched
 * (`CustomBatchedMesh.is_design` gates it).
 *
 * The classification source is the SAME one `colorBy.ts`'s design-property painter already
 * reads -- `useLineageStore`'s per-CAD-file `metadataByName`, keyed by the object's own DISPLAY
 * name -- not `CustomBatchedMesh.ada_ext_data` directly, so this agrees with what the Properties
 * panel and "Colour by Material/Section/Thickness" already call a Beam. A draw-range id is
 * resolved to that name via the group's own `id_hierarchy` (`idHierarchyOf`/`resolveRangeName`,
 * `meshLookup.ts`) before the lookup -- the two already agree for an IFC-sourced model (its range
 * ids ARE those names), but a compiled PROCEDURAL model's range ids are a plain running integer.
 * A range with no type metadata at all (an untagged solid) defaults to the translucent bucket:
 * conservative, since only an explicit "Beam" tag is a reason to keep something opaque.
 */

import {loadedSourceGroups} from "@/state/modelState";
import {useLineageStore} from "@/state/lineageStore";
import {requestRender} from "@/state/perfStore";
import {CustomBatchedMesh} from "@/utils/mesh_select/CustomBatchedMesh";
import {idHierarchyOf, resolveRangeName} from "@/utils/scene/meshLookup";
import {useTopologyViewStore, type TopologyViewMode} from "@/state/topologyViewStore";
import {activeViewport} from "@/viewport/api/viewportApi";

/** Apply (`on`) or clear (`!on`) the Transparent view over every loaded design model. Idempotent;
 *  called both when the user flips the toggle and whenever a (re)compiled result lands in the
 *  scene (`jobsSlice.ts`'s `viewResult`, the same spot `reapplyGroupViewToResult` runs from) --
 *  a freshly loaded `CustomBatchedMesh` starts with nothing of its own, so a result built while
 *  Transparent view was already on needs telling again.
 *
 * Two paths, kept deliberately independent so neither depends on the other's plumbing:
 *  - three.js: `CustomBatchedMesh.setTransparentView`, per mesh, found by walking
 *    `loadedSourceGroups` (unchanged from the first cut of Transparent view);
 *  - whichever viewport is active (three OR native): `ViewportApi.setTransparentView`, with the
 *    BEAM ids (the inverse set -- what stays opaque), the same shape `setObjectFade`'s `keep`
 *    already takes. A no-op on three.js today (it has no implementation there, see below); the
 *    native/adacpp viewport's own ghost-instance mechanism (`NativeScene.writeTransparentGhost`)
 *    is what actually draws it there, in each object's own colour, never a fixed fade grey.
 */
export function applyTopologyTransparentView(on: boolean): void {
    const keepBeams = new Map<string, Set<string>>();
    for (const entry of useLineageStore.getState().entries.values()) {
        const cad = entry.cad;
        if (!cad) continue;
        const group = loadedSourceGroups.get(cad.fileName);
        if (!group) continue;
        const hierarchy = on ? idHierarchyOf(group) : null;
        // The BEAM range ids (not names -- the native viewport's `keep` names the same draw-range
        // space `CustomBatchedMesh.drawRanges` does), collected over every mesh of this file as
        // the SAME loop below classifies them, so the metadata lookup happens once per range.
        const beams = on ? new Set<string>() : null;
        if (beams) keepBeams.set(cad.fileName, beams);
        group.traverse((o) => {
            if (!(o instanceof CustomBatchedMesh) || !o.is_design) return;
            if (!on) {
                o.setTransparentView(null);
                return;
            }
            const translucent = new Set<string>();
            for (const rangeId of o.drawRanges.keys()) {
                const name = resolveRangeName(hierarchy, rangeId);
                const meta = cad.metadataByName.get(name) as {type?: string} | undefined;
                if (meta?.type === "Beam") beams!.add(rangeId);
                else translucent.add(rangeId);
            }
            o.setTransparentView(translucent);
        });
    }
    activeViewport()?.setTransparentView?.(
        on ? {keep: keepBeams, opacity: CustomBatchedMesh.TRANSPARENT_VIEW_OPACITY} : null,
    );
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

/**
 * Keep the scene in step with whether the active mode shows the View toolbar at all (`inScope`:
 * the mode's own `toolbars` names "view", as only Topology Output's does today -- `desktopShell.ts`).
 * Called from the SAME mode-change report `notifyActiveModeSceneColor`/`setFeaDeformationShown`
 * already run from (`ComposedLayout.tsx`'s `useModeEffects`), on every switch.
 *
 * The toggle used to be global: turn Transparent view on in Topology Output, switch to another
 * mode (Build, FEM Results), and the compiled model stayed translucent there too, with no View
 * toolbar left on screen to turn it back off. Leaving the scope puts the scene back to Default
 * WITHOUT touching the user's own pick (`useTopologyViewStore`), so it is never lost, only not
 * drawn where there is no control for it; returning to the scope re-applies that pick exactly as
 * it was left. A no-op whenever the stored pick is already "default". */
export function notifyActiveModeTopologyView(inScope: boolean): void {
    applyTopologyTransparentView(inScope && useTopologyViewStore.getState().mode === "transparent");
}
