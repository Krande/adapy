// What models are on screen, as the loads that put them there: so that switching between the three.js
// viewport and the three.js-free one (CanvasWrapper) can load the same models into the viewport that
// comes up. Neither viewport can hand its models to the other: the three.js one keeps three.js groups,
// the other keeps them inside the WebGPU renderer, and the one being left is torn down.
//
// Every load through `loadModel` is recorded here. A replace starts the list over, an overlay joins it
// (replacing an earlier load of the same source), and a model unloaded from the viewer leaves it (the
// list follows the loaded source names). No three.js here: the switch reads it without the loader.
import {holdLinksOverReload} from "@/hooks/fileUrlSync";
import {useModelState} from "@/state/modelState";
import {pinSceneFrame, sceneOffset} from "@/state/sceneFrameStore";
import type {LoadModelSource} from "./loadModel";

let entries: LoadModelSource[] = [];

/** A load into the viewport on screen finished. */
export function recordModelLoad(source: LoadModelSource): void {
    const {placement = "replace", sourceName} = source;
    // A replay records no admin load metrics, and cancelling what made the load no longer reaches it.
    const {signal: _done, ...kept}: LoadModelSource = {...source, metrics: false};
    if (placement === "replace") entries = [kept];
    else entries = [...entries.filter((e) => !sourceName || e.sourceName !== sourceName), kept];
}

/** The loads that put the models on screen there now, oldest first. */
export function loadedModelJournal(): {entries: readonly LoadModelSource[]} {
    return {entries};
}

/** Forget every load: a streamed result took the place of them all. */
export function clearModelJournal(): void {
    entries = [];
}

// A model unloaded (or the scene cleared) is no longer on screen: its load is dropped. An unnamed
// load cannot be unloaded on its own; it goes when the viewer has no loaded source left.
useModelState.subscribe((s, prev) => {
    if (s.loadedSourceNames === prev.loadedSourceNames || !entries.length) return;
    const names = s.loadedSourceNames;
    entries = names.size === 0 ? [] : entries.filter((e) => !e.sourceName || names.has(e.sourceName));
});

/** Load the models of the list again, into the viewport now on screen: the first replacing what it
 *  shows, the others beside it. Loads one at a time, in the order they were made. */
export async function replayModelJournal(snapshot: readonly LoadModelSource[], isCurrent: () => boolean): Promise<void> {
    // The models come back in the scene frame they were shown in (state/sceneFrameStore), not one
    // derived again from whichever of them is first now: what was placed, measured, boxed or kept in
    // the models' own coordinates stays where it was. Held across the first load's teardown.
    const release = sceneOffset() ? pinSceneFrame("renderer switch") : null;
    const releaseLinks = holdLinksOverReload();
    try {
        const {loadModel} = await import("./loadModel");
        for (let i = 0; i < snapshot.length; i++) {
            if (!isCurrent()) return;
            const source = snapshot[i];
            try {
                await loadModel({...source, placement: i === 0 ? "replace" : "overlay", translate: true, metrics: false});
            } catch (err) {
                console.error(`[viewport switch] loading ${source.sourceName || "a model"} into the new viewport failed:`, err);
                if (source.sharedCopy && source.bytes.from === "storage") {
                    const {bytes: {scope}, sourceName} = source;
                    void import("@/utils/feedback/sharedCopy").then(({sayCopyLost}) => sayCopyLost(scope, sourceName, err));
                }
            }
        }
    } finally {
        release?.();
        releaseLinks();
    }
}
