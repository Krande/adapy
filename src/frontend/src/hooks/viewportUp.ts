import {waitForViewport} from "@/state/viewerRuntime";
import {useNativeViewport} from "@/viewport/native/nativeModel";

/** Wait until a viewport of either kind can take a model: the three.js one has its scene, or the
 *  three.js-free one has started. "Starting" is not enough: it may yet fail, and the three.js viewport
 *  comes up in its place. Rejects when neither is up after `timeoutMs`. */
export function viewportUp(timeoutMs?: number): Promise<void> {
    return waitForViewport(() => useNativeViewport.getState().state === "active", timeoutMs);
}
