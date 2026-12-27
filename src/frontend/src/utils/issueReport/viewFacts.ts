// Which renderer draws the view and on which graphics card, for a report about speed or the picture. A laptop can have
// two cards, and the browser picks one (see `useWebGpuAdapter`), so the card is the one in use, not the ones there are.

import {getViewerRuntime} from "@/state/viewerRuntime";
import {useWebGpuAdapter} from "@/viewport/adacpp/rendererModule";
import {activeViewport} from "@/viewport/api/viewportApi";

const GPU_MAX = 120;

export interface ViewFacts {
    renderer?: "webgpu" | "three.js";
    gpu?: string;
}

/** The card behind the three.js canvas, as the browser names it. */
function webglCard(): string | null {
    const gl = getViewerRuntime().renderer.current?.getContext() as WebGLRenderingContext | undefined;
    const names = gl?.getExtension("WEBGL_debug_renderer_info");
    return gl && names ? String(gl.getParameter(names.UNMASKED_RENDERER_WEBGL) ?? "") : null;
}

/** What draws the view on screen; nothing without a view, and no card when the browser won't name it. */
export function viewFacts(): ViewFacts {
    const kind = activeViewport()?.kind;
    if (!kind) return {};
    const isNative = kind === "native";
    let gpu: string | null = null;
    try {
        gpu = isNative ? useWebGpuAdapter.getState().label : webglCard();
    } catch {
        // a lost context: the report goes without the card
    }
    return {renderer: isNative ? "webgpu" : "three.js", ...(gpu ? {gpu: gpu.slice(0, GPU_MAX)} : {})};
}
