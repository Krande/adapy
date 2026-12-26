// The load behind a `?file=` link: wait for a viewport, open the file, and say so on screen when it
// does not open. The link's parameters are gone from the address by then (useUrlParamLoad), so
// without a message nothing on the page tells that there was a file to open.

import {viewportUp} from "@/hooks/viewportUp";
import {runtime} from "@/runtime/config";
import {isUserCancel} from "@/services/compute/browserJobs";
import {useModelState} from "@/state/modelState";

/** Listed with the other loads that failed, in the activity toast, until dismissed. */
async function reportFailure(file: string, message: string): Promise<void> {
    const {useLoadQueueStore} = await import("@/state/loadQueueStore");
    useLoadQueueStore.getState().addError(file, message);
}

/** Open `file` in the viewport that comes up. Never throws. */
export async function openLinkedFile(file: string, derived?: string, waitMs?: number): Promise<void> {
    try {
        await viewportUp(waitMs);
    } catch (err) {
        console.warn("[useUrlParamLoad] no viewport came up; giving up on", file, err);
        await reportFailure(file, "The linked file was not opened: the 3D view did not start. Open the link again to retry.");
        return;
    }
    try {
        // The same open as the viewer-control `open_file` (open_source_in_scene.ts):
        // a streaming-FEA source through its bake, anything else through the overlay.
        const {open_source_in_scene} = await import("@/utils/scene/handlers/open_source_in_scene");
        await open_source_in_scene(file, derived);
    } catch (err) {
        if (isUserCancel(err)) return;
        console.warn("[useUrlParamLoad] load failed for", file, err);
        await reportFailure(file, err instanceof Error ? err.message : String(err));
        return;
    }
    // The overlay returns without a load, and without an error, when the file needs a conversion and
    // this server does none.
    const needsConversion = !/\.(glb|gltf)$/i.test(derived ?? file);
    if (needsConversion && !runtime.convertEnabled() && !useModelState.getState().loadedSourceNames.has(file)) {
        await reportFailure(file, "The linked file was not opened: it needs a conversion, and this server does not convert files.");
    }
}
