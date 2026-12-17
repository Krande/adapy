// Open a stored source in the scene by its key: what a `?file=` link does (useUrlParamLoad) and what
// the viewer-control command `open_file` does (an agent, or `show()` in Python handing over what it
// uploaded to a viewer already open).
//
// Streaming-FEA sources (.sin/.sif/.rmed/...) have no legacy GLB target: they load from their baked
// `_derived/<src>.fea/` artefacts through the streaming loader. Everything else goes through the
// overlay, which converts it first when it is not a GLB.

import {isStreamingFEAResult} from "@/utils/scene/fileKinds";

export async function open_source_in_scene(file: string, derived?: string): Promise<void> {
    if (!derived && isStreamingFEAResult(file)) {
        const {load_fea_with_defaults} = await import("@/utils/scene/handlers/load_fea_streaming");
        await load_fea_with_defaults(file);
        return;
    }
    const {overlay_file_in_scene} = await import("@/utils/scene/handlers/overlay_file_in_scene");
    // ``derived`` (e.g. ``_derived/foo.step.glb``) is /convert's explicit derived-blob hand-off: the
    // loader fetches that blob directly, with no second ``/convert`` round-trip.
    await overlay_file_in_scene(file, derived);
}
