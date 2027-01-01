// What models are on screen, as the loads that put them there: so that switching between the three.js
// viewport and the three.js-free one (CanvasWrapper) can load the same models into the viewport that
// comes up. Neither viewport can hand its models to the other: the three.js one keeps three.js groups,
// the other keeps them inside the WebGPU renderer, and the one being left is torn down.
//
// Every load through `loadModel` is recorded here. A replace starts the list over, an overlay joins it
// (replacing an earlier load of the same source), and a model unloaded from the viewer leaves it (the
// list follows the loaded source names). No three.js here: the switch reads it without the loader.
import {holdLinksOverReload} from "@/hooks/fileUrlSync";
import {onSceneCleared} from "@/plugins/sceneCleared";
import {useModelState} from "@/state/modelState";
import {pinSceneFrame, sceneOffset} from "@/state/sceneFrameStore";
import {holdSceneRecord} from "@/state/sceneRecordHold";
import type {LoadModelSource} from "./loadModel";
import {changedByReplay, changeFor, LoadTicket, NotWanted} from "./loadTicket";

let entries: LoadModelSource[] = [];
/** The loads a replay has still to make. They are no longer on screen and not yet back, so `entries` alone
 *  would forget them if the view changes again before the replay is through. */
let toReplay: readonly LoadModelSource[] = [];
/** Replays that ran to their end, whatever came of them. One given up for another switch is not counted. */
let replaysEnded = 0;
/** Models the last replay could not load. One the user closed or replaced meanwhile is not among them. */
let missed = 0;
/** The replay running now: its load under way, and whether the scene was emptied since it began. */
interface Replay {
    source: LoadModelSource | null;
    ticket: LoadTicket | null;
    cleared: boolean;
}
let running: Replay | null = null;

/** A load of a replay that takes longer is given up on, and the replay goes on with the next: one that never ends
 *  would keep what waits for the replay (the scene's record, a measurement of both views) waiting for ever. */
export const RELOAD_LIMIT_MS = 600_000;

const outsideListeners = new Set<() => void>();

/** Called when the open models change by anything but a replay: the user, or a tool, opened or closed one. Returns
 *  the unsubscribe function. */
export function onModelsChangedOutsideReplay(listener: () => void): () => void {
    outsideListeners.add(listener);
    return () => void outsideListeners.delete(listener);
}

const tellOutside = () => outsideListeners.forEach((l) => l());

/** Take loads out of what the replay has still to make, the one under way included. Whether there was one. */
function dropFromReplay(gone: (load: LoadModelSource) => boolean, why: NotWanted["why"] = "closed"): boolean {
    const left = toReplay.filter((e) => !gone(e));
    if (left.length === toReplay.length) return false;
    toReplay = left;
    if (running?.source && !left.includes(running.source)) running.ticket?.giveUp(new NotWanted(why));
    return true;
}

/** The model of `sourceName` was closed, or is being loaded anew: one a replay has still to bring back stays away,
 *  its own load under way included. It is not among the loaded sources then, so the list can't tell. */
export function modelClosed(sourceName: string): void {
    if (dropFromReplay((e) => e.sourceName === sourceName)) tellOutside();
}

/** A load into the viewport on screen finished. */
export function recordModelLoad(source: LoadModelSource): void {
    const {placement = "replace", sourceName} = source;
    // A replay records no admin load metrics, and cancelling what made the load no longer reaches it.
    const {signal: _done, ...kept}: LoadModelSource = {...source, metrics: false};
    if (placement === "replace") entries = [kept];
    else entries = [...entries.filter((e) => !sourceName || e.sourceName !== sourceName), kept];
}

/** The loads that put the models on screen there now, and those a replay is still to bring back, oldest first. */
export function loadedModelJournal(): {entries: readonly LoadModelSource[]} {
    if (!toReplay.length) return {entries};
    // The load running now is recorded just before it counts as made.
    const waiting = new Set(toReplay.map((e) => e.bytes));
    return {entries: [...entries.filter((e) => !waiting.has(e.bytes)), ...toReplay]};
}

/** How many replays have ended on this page: one more than before a switch, and its models are in. */
export function modelReplaysEnded(): number {
    return replaysEnded;
}

/** Whether a model that was to come back with the last replay could not be loaded. */
export function modelsNotReopened(): boolean {
    return missed > 0;
}

/** Whether a replay is loading models now. */
export function modelReplayRunning(): boolean {
    return toReplay.length > 0;
}

/** Forget every load (tests). */
export function clearModelJournal(): void {
    entries = [];
    toReplay = [];
    missed = 0;
}

/** A streamed result took the place of every model without the scene being cleared, and one of them had its very name:
 *  the names alone don't tell. What a replay has still to load is replaced as well. */
export function replacedByResult(): void {
    entries = [];
    dropFromReplay(() => true, "replaced");
    tellOutside();
}

// Cleared by hand, or for another load that takes the place of everything: what a replay has still to load is not
// wanted any more.
onSceneCleared(({replacing}) => {
    if (running) running.cleared = true;
    if (changedByReplay()) return;
    dropFromReplay(() => true, replacing ? "replaced" : "closed");
    tellOutside();
});

// A model unloaded (or the scene cleared) is no longer on screen: its load is dropped. An unnamed
// load cannot be unloaded on its own; it goes when the viewer has no loaded source left.
useModelState.subscribe((s, prev) => {
    if (s.loadedSourceNames === prev.loadedSourceNames) return;
    const names = s.loadedSourceNames, before = prev.loadedSourceNames;
    entries = names.size === 0 ? [] : entries.filter((e) => !e.sourceName || names.has(e.sourceName));
    const changed = new Set([...before, ...names].filter((n) => before.has(n) !== names.has(n)));
    if (!changed.size || changedByReplay()) return;
    // Closed while a replay has still to load it, or opened anew: what the user did stands.
    dropFromReplay((e) => changed.has(e.sourceName));
    tellOutside();
});

/** An error without its message, which has the address of a failed download in it: a copy's is written nowhere. */
const kindOf = (err: unknown): string => (err instanceof Error ? err.name : "unknown error");

/** A copy shared with a report can't be opened anew by whoever looks at it, as a file can: that it is gone is said. */
function sayIfCopy({sharedCopy, bytes, sourceName}: LoadModelSource, err: unknown): void {
    if (!sharedCopy || bytes.from !== "storage") return;
    void import("@/utils/feedback/sharedCopy").then(({sayCopyLost}) => sayCopyLost(bytes.scope, sourceName, err));
}

/** The first load of a replay takes what was on screen off. This one ended without having loaded its model: see to it
 *  that nothing of what was there is left, on screen or in the list, for the loads that follow to join. */
async function finishClearing(me: Replay, ticket: LoadTicket, snapshot: readonly LoadModelSource[]): Promise<void> {
    if (!me.cleared) {
        const {clearScene} = await import("@/utils/scene/handlers/clear_scene");
        if (running === me && !me.cleared) {
            await changeFor(ticket, () => clearScene({reason: "renderer switch", replacing: true, keepQueuedLoads: true, keepProcedural: true}));
        }
    }
    // The three.js-free viewport keeps the list until its first model is in.
    const {loadedSourceNames, unregisterLoadedSource} = useModelState.getState();
    changeFor(ticket, () => {
        for (const {sourceName} of snapshot) if (loadedSourceNames.has(sourceName)) unregisterLoadedSource(sourceName);
    });
}

/** Load the models of the list again, into the viewport now on screen: the first replacing what it
 *  shows, the others beside it. Loads one at a time, in the order they were made. */
export async function replayModelJournal(snapshot: readonly LoadModelSource[], isCurrent: () => boolean): Promise<void> {
    // The models come back in the scene frame they were shown in (state/sceneFrameStore), not one
    // derived again from whichever of them is first now: what was placed, measured, boxed or kept in
    // the models' own coordinates stays where it was. Held across the first load's teardown.
    const release = sceneOffset() ? pinSceneFrame("renderer switch") : null;
    const releaseLinks = holdLinksOverReload();
    const releaseRecord = holdSceneRecord();
    // The list this replay works through; a later replay puts its own in its place, and its first load that of the
    // one before.
    running?.ticket?.giveUp(new NotWanted("replaced"));
    toReplay = [...snapshot];
    missed = 0;
    const me: Replay = (running = {source: null, ticket: null, cleared: false});
    try {
        const {loadModel} = await import("./loadModel");
        let first = true;
        for (const source of snapshot) {
            if (!isCurrent()) return;
            if (running === me && !toReplay.includes(source)) continue;
            const ticket = new LoadTicket(RELOAD_LIMIT_MS, true);
            /** Why it could not be loaded: a failure, and not that nobody wants it any more. */
            let lost: unknown = null;
            Object.assign(me, {source, ticket});
            try {
                await loadModel({...source, placement: first ? "replace" : "overlay", translate: true, metrics: false}, ticket);
            } catch (err) {
                const name = source.sourceName || "a model";
                const why = err instanceof NotWanted ? err.why : null;
                if (why === "replaced") console.warn(`[viewport switch] ${name} was not loaded into the new viewport: ${(err as Error).message}`);
                else if (!why) console.error(`[viewport switch] loading ${name} into the new viewport failed:`, source.sharedCopy ? kindOf(err) : err);
                lost = why ? null : err;
                if (running === me) {
                    if (!why) missed++;
                    // A load that takes the scene's place takes it from the models still to come too.
                    if (why === "replaced" && dropFromReplay(() => true, why)) tellOutside();
                    if (first && why !== "replaced") await finishClearing(me, ticket, snapshot);
                }
            }
            first = false;
            Object.assign(me, {source: null, ticket: null});
            // Said when it leaves the list, and so once: until then another switch loads it once more, after that none.
            if (lost && running === me && toReplay.includes(source)) sayIfCopy(source, lost);
            if (running === me) toReplay = toReplay.filter((e) => e !== source);
        }
    } finally {
        if (running === me) {
            running = null;
            toReplay = [];
        }
        if (isCurrent()) replaysEnded++;
        release?.();
        releaseLinks();
        releaseRecord();
    }
}
