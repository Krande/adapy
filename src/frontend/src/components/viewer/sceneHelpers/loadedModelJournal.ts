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

let entries: LoadModelSource[] = [];
/** The loads a replay has still to make. They are no longer on screen and not yet back, so `entries` alone
 *  would forget them if the view changes again before the replay is through. */
let toReplay: readonly LoadModelSource[] = [];
/** Replays that ran to their end, whatever came of them. One given up for another switch is not counted. */
let replaysEnded = 0;
/** The replay running now: the sources it brings back, and its first load while that replaces what is on screen. */
let running: {names: ReadonlySet<string>; replacing: LoadModelSource | null} | null = null;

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

/** Whether the replay running now made this change of the loaded sources: its first load takes all of them off the
 *  screen, at once or as it registers its own, and each load adds one. */
function madeByReplay(names: ReadonlySet<string>, before: ReadonlySet<string>): boolean {
    if (!running || [...names].some((n) => !before.has(n) && !running!.names.has(n))) return false;
    if ([...before].every((n) => names.has(n))) return true;
    const first = running.replacing;
    if (!first) return false;
    const recorded = entries.length === 1 && entries[0].bytes === first.bytes;
    return names.size === 0 || (recorded && names.size === 1 && names.has(first.sourceName));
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

/** Whether a replay is loading models now. */
export function modelReplayRunning(): boolean {
    return toReplay.length > 0;
}

/** Forget every load (tests). */
export function clearModelJournal(): void {
    entries = [];
    toReplay = [];
}

// Cleared by hand while a replay runs: what it has still to load is not wanted any more.
onSceneCleared(({replacing}) => {
    if (replacing) return;
    toReplay = [];
    outsideListeners.forEach((l) => l());
});

// A model unloaded (or the scene cleared) is no longer on screen: its load is dropped. An unnamed
// load cannot be unloaded on its own; it goes when the viewer has no loaded source left.
useModelState.subscribe((s, prev) => {
    if (s.loadedSourceNames === prev.loadedSourceNames) return;
    const names = s.loadedSourceNames;
    const closed = [...prev.loadedSourceNames].filter((n) => !names.has(n));
    const outside = (closed.length > 0 || names.size !== prev.loadedSourceNames.size) && !madeByReplay(names, prev.loadedSourceNames);
    entries = names.size === 0 ? [] : entries.filter((e) => !e.sourceName || names.has(e.sourceName));
    if (!outside) return;
    // Closed while a replay has still to load it: it stays closed.
    if (closed.length) toReplay = toReplay.filter((e) => !closed.includes(e.sourceName));
    outsideListeners.forEach((l) => l());
});

/** `load`, or a failure when it takes longer than `ms`. */
async function within(load: Promise<unknown>, ms: number): Promise<void> {
    let timer: ReturnType<typeof setTimeout> | undefined;
    const late = new Promise<never>((_, reject) => {
        timer = setTimeout(() => reject(new Error(`not loaded within ${ms / 60_000} minutes`)), ms);
    });
    try {
        await Promise.race([load, late]);
    } finally {
        clearTimeout(timer);
    }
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
    // The list this replay works through; a later replay puts its own in its place, and takes over `running`.
    toReplay = [...snapshot];
    const me = (running = {names: new Set(snapshot.map((e) => e.sourceName)), replacing: (snapshot[0] ?? null) as LoadModelSource | null});
    const wanted = (source: LoadModelSource) => running !== me || toReplay.includes(source);
    try {
        const {loadModel} = await import("./loadModel");
        let first = true;
        for (const source of snapshot) {
            if (!isCurrent()) return;
            if (!wanted(source)) continue;
            me.replacing = first ? source : null;
            try {
                const load = loadModel({...source, placement: first ? "replace" : "overlay", translate: true, metrics: false, windowMs: RELOAD_LIMIT_MS});
                await within(load, RELOAD_LIMIT_MS);
            } catch (err) {
                console.error(`[viewport switch] loading ${source.sourceName || "a model"} into the new viewport failed:`, err);
            }
            first = false;
            me.replacing = null;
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
