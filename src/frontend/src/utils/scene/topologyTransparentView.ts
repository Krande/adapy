/**
 * The "Transparent" view, generalised past Topology Output's own design (CAD) models to every
 * mode's own meshes -- Fem > Model/Results and a plugin mode included. Two
 * classification rules, by what is actually loaded, never by WHICH MODE is active (the view mode
 * itself, `useTopologyViewStore`, is the one shared setting every mode reads; only `inScope`,
 * `notifyActiveModeTopologyView` below, decides whether a mode draws it at all):
 *
 *  - a DESIGN (CAD) model's plates and solids are drawn translucent, in their own colour; beams,
 *    stiffeners and girders (object metadata `type: "Beam"`) stay fully opaque. Unchanged from the
 *    first cut: the classification source is the SAME one `colorBy.ts`'s design-property painter
 *    already reads -- `useLineageStore`'s per-CAD-file `metadataByName`, keyed by the object's own
 *    DISPLAY name -- not `CustomBatchedMesh.ada_ext_data` directly, so this agrees with what the
 *    Properties panel and "Colour by Material/Section/Thickness" already call a Beam. A draw-range
 *    id is resolved to that name via the group's own `id_hierarchy` (`idHierarchyOf`/
 *    `resolveRangeName`, `meshLookup.ts`) before the lookup. A range with no type metadata at all
 *    (an untagged solid) defaults to the translucent bucket: conservative, since only an explicit
 *    "Beam" tag is a reason to keep something opaque.
 *  - an FEA model (`!is_design`, loaded directly -- streamed results, a meshed Fem > Model GLB, or
 *    a plugin mode's own FEA mesh (the same mesh a design model would otherwise use) has no
 *    such per-element "type" metadata to read at all, so this classifies it by GEOMETRY instead,
 *    the decision's own allowance: the main mesh (shells, plates, solids -- `node0`, every draw
 *    range) goes translucent whole; the beam-SOLID sidecar mesh (`tryLoadBeamSolids`'s own
 *    `userData.feaBeamSolids`, a SEPARATE `CustomBatchedMesh` the beam/line elements are rendered
 *    as, never sharing a mesh with the shells) is left alone -- never put into the translucent
 *    slot at all, so it stays at its ordinary opaque material. A beam with no solid rendering (the
 *    coloured-line fallback) is drawn as `THREE.LineSegments`, never a `CustomBatchedMesh`, so this
 *    walk never reaches it either -- a line has no "opaque/translucent" material to flip.
 */

import {loadedSourceGroups} from "@/state/modelState";
import {useLineageStore, type LoadedCad} from "@/state/lineageStore";
import {requestRender} from "@/state/perfStore";
import {activeModeDef, activeShellMode} from "@/layout/shellModes";
import {CustomBatchedMesh} from "@/utils/mesh_select/CustomBatchedMesh";
import {idHierarchyOf, resolveRangeName} from "@/utils/scene/meshLookup";
import {useTopologyViewStore, type TopologyViewMode} from "@/state/topologyViewStore";
import {activeViewport} from "@/viewport/api/viewportApi";

/** Every design (CAD) file's own loaded group, by its lineage entry's `cad.fileName` -- the
 *  design half of `applyTopologyTransparentView`'s walk, unchanged from the first cut. */
function designGroups(): Map<string, LoadedCad> {
    const out = new Map<string, LoadedCad>();
    for (const entry of useLineageStore.getState().entries.values()) {
        if (entry.cad) out.set(entry.cad.fileName, entry.cad);
    }
    return out;
}

/** Apply (`on`) or clear (`!on`) the Transparent view over every loaded model this mode's own
 *  meshes can be found in -- design AND FEA alike (see the module header for the two
 *  classifications). Idempotent; called both when the user flips the toggle and whenever a
 *  (re)compiled result or a freshly loaded FEA mesh lands in the scene (`jobsSlice.ts`'s
 *  `viewResult`, the same spot `reapplyGroupViewToResult` runs from) -- a freshly loaded
 *  `CustomBatchedMesh` starts with nothing of its own, so a model built while Transparent view
 *  was already on needs telling again.
 *
 * Two paths, kept deliberately independent so neither depends on the other's plumbing:
 *  - three.js: `CustomBatchedMesh.setTransparentView`, per mesh, found by walking every loaded
 *    source's group (`loadedSourceGroups`), design or FEA;
 *  - whichever viewport is active (three OR native): `ViewportApi.setTransparentView`, with the
 *    ids that stay opaque (the inverse set -- a design model's beams, or an FEA model's beam-solid
 *    mesh has none of its OWN range ids collected here at all, see below), the same shape
 *    `setObjectFade`'s `keep` already takes. A no-op on three.js today (it has no implementation
 *    there, see below); the native/adacpp viewport's own ghost-instance mechanism
 *    (`NativeScene.writeTransparentGhost`) is what actually draws it there, in each object's own
 *    colour, never a fixed fade grey.
 */
export function applyTopologyTransparentView(on: boolean): void {
    const keepOpaque = new Map<string, Set<string>>();
    const designByFileName = designGroups();
    for (const sourceName of loadedSourceGroups.keys()) {
        const group = loadedSourceGroups.get(sourceName);
        if (!group) continue;
        const design = designByFileName.get(sourceName) ?? null;
        const hierarchy = on && design ? idHierarchyOf(group) : null;
        // The ids that stay opaque (not names -- the native viewport's `keep` names the same
        // draw-range space `CustomBatchedMesh.drawRanges` does), collected over every mesh of
        // this source as the SAME loop below classifies them, so the lookup happens once per
        // range. A source with nothing to keep opaque (an all-translucent design, or an FEA
        // source with no beam-solid mesh at all) still gets an entry -- an empty Set reads as
        // "on, nothing of this source's own stays opaque", the same convention `keepBeams` always
        // used, kept distinct from the source simply not being in the map at all (not loaded, or
        // not a `CustomBatchedMesh` source -- a pure point-cloud/line source, say).
        const keep = on ? new Set<string>() : null;
        if (keep) keepOpaque.set(sourceName, keep);
        group.traverse((o) => {
            if (!(o instanceof CustomBatchedMesh)) return;
            if (!on) {
                o.setTransparentView(null);
                return;
            }
            if (o.is_design) {
                if (!design) {
                    // A design mesh this source's own lineage entry does not cover (should not
                    // happen -- every design source has one): leave it opaque rather than guess.
                    for (const rangeId of o.drawRanges.keys()) keep!.add(rangeId);
                    return;
                }
                const translucent = new Set<string>();
                for (const rangeId of o.drawRanges.keys()) {
                    const name = resolveRangeName(hierarchy, rangeId);
                    const meta = design.metadataByName.get(name) as {type?: string} | undefined;
                    if (meta?.type === "Beam") keep!.add(rangeId);
                    else translucent.add(rangeId);
                }
                o.setTransparentView(translucent);
                return;
            }
            // An FEA mesh: no per-range "type" metadata at all, so classify by geometry instead --
            // the beam-solid sidecar (`feaBeamSolids`, a WHOLE separate mesh from the shells) stays
            // opaque; the main mesh (shells, plates, solids) goes translucent whole. Every one of
            // the beam-solid mesh's own range ids also goes into `keep`: three.js never calls
            // `setTransparentView` on it at all (it is simply left at its ordinary opaque
            // material), but the native viewport's own `keep` is read per SOURCE, across every
            // mesh of it together -- without its ids there, the ghost mechanism would read "not
            // kept" as "make translucent" for ranges it otherwise never hears a per-mesh skip for.
            if (o.userData?.feaBeamSolids) {
                for (const rangeId of o.drawRanges.keys()) keep!.add(rangeId);
                return;
            }
            o.setTransparentView(new Set(o.drawRanges.keys()));
        });
    }
    activeViewport()?.setTransparentView?.(
        on ? {keep: keepOpaque, opacity: CustomBatchedMesh.TRANSPARENT_VIEW_OPACITY} : null,
    );
    requestRender();
}

/** Register the modes a shell wants Transparent (or Default) by default, e.g.
 *  `{output: "transparent"}`; merges with earlier calls. Syncs the store to the active shell mode and
 *  re-applies, so the scene follows at once. A user's own pick in a mode still wins. */
export function setDefaultTopologyViewModes(defaults: Record<string, TopologyViewMode>): void {
    const store = useTopologyViewStore.getState();
    store.setDefaultModes(defaults);
    store.syncActiveMode(activeShellMode());
    reapplyTopologyTransparentView();
}

/** Pick the toolbar's View mode: syncs the active mode, records the pick for it in
 *  `useTopologyViewStore` and applies it to the scene in one call -- the one path both the mode
 *  toolbar's `<select>` and the core command use, so neither can move the store without the other. */
export function setTopologyViewMode(mode: TopologyViewMode): void {
    useTopologyViewStore.getState().syncActiveMode(activeShellMode());
    useTopologyViewStore.getState().setMode(mode);
    applyTopologyTransparentView(mode === "transparent");
}

/** Re-apply the CURRENT View mode -- called wherever a (re)compiled result or a directly loaded
 *  model lands in the scene, since a freshly loaded `CustomBatchedMesh` starts with nothing of its
 *  own even while Transparent view is already on. A no-op in "default", and gated by the SAME scope
 *  check `notifyActiveModeTopologyView` applies on a mode switch: a result landing while the active
 *  mode shows no View toolbar at all (Build, FEM Results, ...) must not turn the scene translucent
 *  with no control on screen to turn it back off -- it leaves the user's own pick untouched in
 *  `useTopologyViewStore`, ready to re-apply itself when a mode with the toolbar re-enters scope.
 *  `forceInScope` is for a mode that hosts the toolbar conditionally (not in its `toolbars` list). */
export function reapplyTopologyTransparentView(forceInScope = false): void {
    const store = useTopologyViewStore.getState();
    store.syncActiveMode(activeShellMode());
    const inScope = forceInScope || !!activeModeDef()?.toolbars?.includes("view");
    applyTopologyTransparentView(inScope && useTopologyViewStore.getState().mode === "transparent");
}

/**
 * Keep the scene in step with whether the active mode shows the View toolbar at all (`inScope`:
 * the mode's own `toolbars` names "view" -- every mode that offers the control at all, not
 * Topology Output alone any more -- `desktopShell.ts`'s own list, and each plugin shell's).
 * Called from the SAME mode-change report `notifyActiveModeSceneColor`/
 * `setFeaDeformationShown` already run from (`ComposedLayout.tsx`'s `useModeEffects`), on every
 * switch.
 *
 * The toggle used to be global: turn Transparent view on in Topology Output, switch to another
 * mode (Build, FEM Results), and the compiled model stayed translucent there too, with no View
 * toolbar left on screen to turn it back off. Leaving the scope puts the scene back to Default
 * WITHOUT touching the user's own pick (`useTopologyViewStore`), so it is never lost, only not
 * drawn where there is no control for it; returning to the scope re-applies that pick exactly as
 * it was left. A no-op whenever the stored pick is already "default". */
export function notifyActiveModeTopologyView(inScope: boolean): void {
    useTopologyViewStore.getState().syncActiveMode(activeShellMode());
    applyTopologyTransparentView(inScope && useTopologyViewStore.getState().mode === "transparent");
}
