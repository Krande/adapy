// What the section planes can cut now, and its box: the one answer to "can a plane be added, and
// where". Every control of the planes reads it (the Section planes panel, the section strip, the
// Minimal chip, the commands, a new plane's position), so none keeps a rule of its own about which
// loader or which renderer put the model on screen. No three.js.
//
// It is the viewport on screen that answers (`ViewportApi.modelBounds`): a CAD model, a FEA model or a
// FEA result, on either renderer. A tool that draws something of its own that the planes cut while no
// model is loaded (the cell builder's cells) registers it here; the model's box is the one used while
// there is one.
import {useSyncExternalStore} from "react";

import {activeViewport, subscribeModelBounds, type ModelBounds} from "./viewportApi";

/** Something a tool draws that the section planes cut, with no loaded model behind it. */
export interface SectionContent {
    /** Its box in the world, null while it draws nothing. */
    bounds(): ModelBounds | null;
    /** Called when it starts or stops drawing something. Returns the unsubscribe function. */
    onChange(listener: () => void): () => void;
}

const contents = new Set<SectionContent>();
const contentListeners = new Set<() => void>();
const tellContent = () => contentListeners.forEach((l) => l());

/** Have the section planes offered for `content` while no model is loaded; returns its withdrawal. */
export function registerSectionContent(content: SectionContent): () => void {
    contents.add(content);
    const off = content.onChange(tellContent);
    tellContent();
    return () => {
        off();
        if (contents.delete(content)) tellContent();
    };
}

let last: ModelBounds | null = null;

/** The box of what the planes can cut (world, min xyz then max xyz); null with nothing to cut. The same
 *  object for as long as its numbers are the same. */
export function sectionBounds(): ModelBounds | null {
    let box = activeViewport()?.modelBounds() ?? null;
    if (!box) {
        for (const content of contents) {
            box = content.bounds();
            if (box) break;
        }
    }
    if (!box || !last || box.some((v, i) => v !== last![i])) last = box;
    return last;
}

/** Called when `sectionBounds` may answer differently: a model came, went or was replaced, the renderer
 *  changed, or a tool's content did. Never for a frame, a step or a field. */
export function subscribeSectionBounds(listener: () => void): () => void {
    const offModel = subscribeModelBounds(listener);
    contentListeners.add(listener);
    return () => {
        offModel();
        contentListeners.delete(listener);
    };
}

/** `sectionBounds` for React: the component re-renders when it changes. */
export function useSectionBounds(): ModelBounds | null {
    return useSyncExternalStore(subscribeSectionBounds, sectionBounds, sectionBounds);
}
