// The mass overlay's selection scope: the selection of the viewport on screen, resolved to the object
// NAMES the per-object metadata is keyed by. Through the viewport interface, so a selection scopes the
// take-off the same on either viewport. No three.js.

import {useLineageStore} from "@/state/lineageStore";
import {activeViewport} from "@/viewport/api/viewportApi";
import type {SourceObjects} from "@/viewport/api/sourceObjects";

/** Every selected object's name, across every loaded CAD model; empty when nothing is selected. An
 *  object its model has no name for goes by its id; one of a model without metadata is left out. */
export function selectedObjectNames(): ReadonlySet<string> {
    const out = new Set<string>();
    const viewport = activeViewport();
    if (!viewport || !hasActiveSelection()) return out;
    const models = new Map<string, SourceObjects>();
    for (const {cad} of useLineageStore.getState().entries.values()) {
        const objects = cad && viewport.sourceObjects?.(cad.fileName);
        if (objects) models.set(objects.model, objects);
    }
    for (const {model, id} of viewport.selection()) {
        const objects = models.get(model);
        if (objects) out.add(objects.nameOf(id) ?? id);
    }
    return out;
}

/** Whether anything at all is selected in the 3D view right now (whatever model it belongs to --
 *  a selection the loop above could not resolve to a name still means "scoped", not "whole model"). */
export function hasActiveSelection(): boolean {
    return (activeViewport()?.selectionCount() ?? 0) > 0;
}
