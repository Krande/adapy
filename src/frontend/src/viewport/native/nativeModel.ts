// What the three.js-free viewport shows, and whether it is up. The model loader hands a model's bytes
// here instead of building a three.js scene while that viewport is the one on screen. No three.js in
// this module: the loader and the options panel read it without pulling the viewport's chunk in.
import {create} from "zustand";

import {usePerfStore} from "@/state/perfStore";
import {takePrefetchedModel} from "@/utils/scene/modelPrefetch";
import {fetchModelBytes} from "@/utils/scene/storedBlob";
import {hasPreparedGlb, takePreparedGlb, type PreparedGlb} from "./glbPrepare";

export type NativeViewportState = "off" | "starting" | "active" | "failed";

export interface NativeModel {
    bytes: Uint8Array;
    sourceName: string;
    /** What the model is called to a person, when its loader was told. */
    displayName?: string;
    /** Beside the models on screen ("overlay"), or instead of them. */
    placement: "replace" | "overlay";
    /** Its nodes are to be placed from outside (viewport/api/modelPose.ts): each is kept apart. */
    posable?: boolean;
    /** Leave the camera where it is instead of framing the model (auto-fit). */
    keepCamera?: boolean;
    /** Reuse the scene's current placement offset rather than deriving a fresh one from this
     *  model's own box. Takes over from `keepCamera` for that decision when given (see
     *  `nativeScene.load`'s `reuseOffset`); `keepCamera` is still the auto-fit decision. */
    translate?: boolean;
    /** The file as a worker prepared it for the renderer (glbPrepare.ts), when a bulk load did:
     *  handed over once, to the scene's load, and not kept here with the model. */
    takePrepared?: () => PreparedGlb | null;
    /** Bumped per load, so the same file loaded again is still a change. */
    seq: number;
}

interface NativeViewportStore {
    state: NativeViewportState;
    /** Why the viewport is not up: the three.js viewport is shown instead. */
    error: string | null;
    model: NativeModel | null;
    /** Why the last model could not be shown; the viewport stays up. */
    loadError: string | null;
    /** Objects of the models on screen. */
    objectCount: number;
}

export const useNativeViewport = create<NativeViewportStore>(() => ({state: "off", error: null, model: null, loadError: null, objectCount: 0}));

// On the document element too, for end-to-end tests (as the adacpp renderer's state is).
const rootData = typeof document !== "undefined" ? document.documentElement?.dataset : undefined;
if (rootData) {
    const publish = (s: NativeViewportStore) => {
        rootData.nativeViewport = s.state;
        // Why it is not up, when it is not: a test that needs it can say why it could not run.
        rootData.nativeViewportError = s.error ?? "";
    };
    publish(useNativeViewport.getState());
    useNativeViewport.subscribe(publish);
}

/** The native viewport is the one on screen (it is mounted and has not failed). */
export function isNativeViewportActive(): boolean {
    const state = useNativeViewport.getState().state;
    return state === "starting" || state === "active";
}

/** Whether the WebGPU viewport is the one that draws: chosen, and not given up on. For what is shown about it (the
 *  settings): it holds before the viewport is mounted too. */
export function useWebGpuView(): boolean {
    const chosen = usePerfStore((s) => s.renderBackend === "adacpp-native");
    const failed = useNativeViewport((s) => s.state === "failed");
    return chosen && !failed;
}

/** How the viewport loads a handed-over model into its scene (`NativeScene.load`'s options):
 *  "overlay" adds it beside the models on screen, and only when there are any. */
export function nativeLoadOptions(
    model: NativeModel,
    sceneHasObjects: boolean,
): {add: boolean; sourceName: string; posable?: boolean; keepCamera?: boolean; translate?: boolean} {
    return {
        add: model.placement === "overlay" && sceneHasObjects,
        sourceName: model.sourceName,
        posable: model.posable,
        keepCamera: model.keepCamera,
        translate: model.translate,
    };
}

let seq = 0;

/** Whether a mounted viewport takes the models handed over, and answers for each (`answerForModel`). */
let attached = false;
/** The model handed over and not answered for yet: one at a time, as the store holds one. */
let pending: {
    model: NativeModel;
    done: Promise<void>;
    shown: () => void;
    refused: (reason: Error) => void;
    isAbandoned?: () => boolean;
} | null = null;

/** The mounted viewport has shown `model`, or could not (`error`): the load that handed it over goes on
 *  from here, and fails with that error. */
export function answerForModel(model: NativeModel, error?: Error): void {
    if (pending?.model !== model) return;
    const {shown, refused} = pending;
    pending = null;
    if (error) refused(error);
    else shown();
}

/** Whether the load that handed `model` over has given up on it since: it is not to be shown any more. */
export function modelGivenUp(model: NativeModel): boolean {
    return pending?.model === model && pending.isAbandoned?.() === true;
}

/** The viewport is mounted and answers for the models handed to it; returns its leave-taking. */
export function attachNativeViewport(): () => void {
    attached = true;
    return () => {
        attached = false;
        if (pending) answerForModel(pending.model, new Error("the viewport was closed before the model was shown"));
    };
}

useNativeViewport.subscribe((s) => {
    if (!pending) return;
    // A viewport that fails leaves what it was given to the three.js one, which loads it in its place
    // (CanvasWrapper's fallback); a model taken back from the store is not coming either way.
    if (s.state === "failed" || s.model !== pending.model) answerForModel(pending.model);
});

function handOver(model: NativeModel, isAbandoned?: () => boolean): Promise<void> {
    if (attached) {
        let shown!: () => void;
        let refused!: (reason: Error) => void;
        const done = new Promise<void>((resolve, reject) => {
            shown = resolve;
            refused = reject;
        });
        pending = {model, done, shown, refused, isAbandoned};
    }
    const answer = pending?.done;
    useNativeViewport.setState({model});
    return answer ?? Promise.resolve();
}

/** Fetch a model, hand it to the native viewport and wait until it is on screen there; rejects when
 *  the viewport could not show it. The fetch finishes before this returns: a caller may revoke the URL
 *  right after.
 *
 * `isAbandoned`, when given, is checked again right after the fetch, before the model is swapped
 * in: a caller whose own load window (loadModel.ts's LOAD_WINDOW_MS) timed out while this fetch
 * was still running must not swap a stale model in once it finally resolves. This viewport has no
 * scene graph to remove a late group from afterwards -- the swap itself IS the point this guards. */
export async function showInNativeViewport(
    url: string,
    requestHeaders: Record<string, string> | undefined,
    sourceName: string,
    placement: "replace" | "overlay" = "replace",
    displayName?: string,
    posable?: boolean,
    keepCamera?: boolean,
    translate?: boolean,
    isAbandoned?: () => boolean,
): Promise<void> {
    const wasAttached = attached;
    // Downloaded ahead of its turn by a bulk load (utils/scene/modelPrefetch.ts), else fetched now.
    let buffer = await takePrefetchedModel(url);
    if (!buffer) {
        buffer = await fetchModelBytes(url, requestHeaders ? {headers: requestHeaders} : undefined);
    }
    const bytes = new Uint8Array(buffer);
    // Prepared for the renderer ahead of its turn too (a bulk load, glbPrepare.ts): waited for when
    // a worker is still at it, which leaves this thread free meanwhile.
    let prepared = hasPreparedGlb(url) ? await takePreparedGlb(url) : null;
    // Another load's model still to be shown: the store holds one, and this would take its place unseen.
    while (pending) await pending.done.catch(() => undefined);
    if (isAbandoned?.()) return;
    if (wasAttached && !attached) throw new Error("the viewport was closed while the model was being fetched");
    const takePrepared = prepared
        ? () => {
              const once = prepared;
              prepared = null;
              return once;
          }
        : undefined;
    await handOver({bytes, sourceName, displayName, placement, posable, keepCamera, translate, takePrepared, seq: ++seq}, isAbandoned);
}
