// The mass overlay's selection scope: the 3D selection (`useSelectedObjectStore`'s draw-range
// ids), resolved to object NAMES through `id_hierarchy` -- the same path `@/utils/scene/colorBy.ts`
// reads a selection's values through (`paintDesignProperty`), so the mass overlay and "colour by"
// agree on what a selected draw range is called.

import {useSelectedObjectStore} from "@/state/useSelectedObjectStore";
import {useLineageStore} from "@/state/lineageStore";
import {loadedSourceGroups} from "@/state/modelState";
import {CustomBatchedMesh} from "@/utils/mesh_select/CustomBatchedMesh";
import {idHierarchyOf, resolveRangeName} from "@/utils/scene/meshLookup";

/** Every selected object's resolved name, across every loaded CAD model; empty when nothing is
 *  selected. Unresolved ranges (no `id_hierarchy` entry -- a hand-built GLB, or a range that is
 *  not a named object) fall back to the raw range id, same as `colorBy.ts`. */
export function selectedObjectNames(): ReadonlySet<string> {
    const selected = useSelectedObjectStore.getState().selectedObjects;
    const out = new Set<string>();
    if (selected.size === 0) return out;
    for (const entry of useLineageStore.getState().entries.values()) {
        const cad = entry.cad;
        if (!cad) continue;
        const group = loadedSourceGroups.get(cad.fileName);
        if (!group) continue;
        const hierarchy = idHierarchyOf(group);
        group.traverse((o) => {
            if (!(o instanceof CustomBatchedMesh)) return;
            const ids = selected.get(o);
            if (!ids || !ids.size) return;
            for (const id of ids) out.add(resolveRangeName(hierarchy, id));
        });
    }
    return out;
}

/** Whether anything at all is selected in the 3D view right now (whatever model it belongs to --
 *  a selection the loop above could not resolve to a name still means "scoped", not "whole model"). */
export function hasActiveSelection(): boolean {
    for (const ids of useSelectedObjectStore.getState().selectedObjects.values()) {
        if (ids.size) return true;
    }
    return false;
}
