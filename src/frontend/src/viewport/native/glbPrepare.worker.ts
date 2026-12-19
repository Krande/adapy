// A worker of the GLB-prepare pool (glbPrepare.ts): an instance of the WebGPU renderer's module of
// its own, started without a GPU device, running the half of a load that needs none
// (`module.prepareGlb`). One request at a time: {id, glb, opts} in, {id, ok, blob, heap} or
// {id, ok: false, error} out, the blob handed over, not copied.
import {cachedModule, resolveModuleUrl} from "@/utils/wasm/emscriptenLoader";
import type {AdacppModule, LoadGlbOptions} from "@/viewport/adacpp/types";
import type {PrepareReply} from "./glbPrepare";

const MODULE_URL = "/wasm/adacpp_render.js";

const scope = self as unknown as {
    location?: {origin?: string};
    onmessage: ((ev: MessageEvent<{id: number; glb: ArrayBuffer; opts: LoadGlbOptions}>) => void) | null;
    postMessage(message: PrepareReply, transfer?: Transferable[]): void;
};

// One instance for the life of the worker; a start that failed is forgotten (cachedModule), so the
// next request tries again instead of failing until the page is reloaded.
function startModule(): Promise<AdacppModule> {
    return cachedModule<AdacppModule>(MODULE_URL, async (url) => {
        const mod = await import(/* @vite-ignore */ resolveModuleUrl(url, scope.location?.origin));
        return (await (mod.default ?? mod)({})) as AdacppModule;
    });
}

const message = (err: unknown) => (err instanceof Error ? err.message : String(err));

scope.onmessage = async (ev) => {
    const {id, glb, opts} = ev.data;
    const asked = performance.now();
    let module: AdacppModule;
    try {
        module = await startModule();
    } catch (err) {
        return scope.postMessage({id, ok: false, unsupported: true, error: `the renderer module did not start in a worker: ${message(err)}`});
    }
    if (typeof module.prepareGlb !== "function") {
        return scope.postMessage({id, ok: false, unsupported: true, error: "the renderer module is older than this viewer (no prepareGlb)"});
    }
    const started = performance.now();
    try {
        const p = module._malloc(glb.byteLength);
        if (!p) throw new Error("out of memory");
        let blob: Uint8Array | null;
        try {
            module.HEAPU8.set(new Uint8Array(glb), p >>> 0);
            blob = module.prepareGlb(p, glb.byteLength, opts);
        } finally {
            module._free(p);
        }
        // Its own buffer by contract; a view into the heap could not be handed over.
        if (blob && blob.buffer === module.HEAPU8.buffer) blob = blob.slice();
        const heap = module.HEAPU8.buffer.byteLength;
        const ms = {boot: started - asked, work: performance.now() - started};
        scope.postMessage({id, ok: true, blob, heap, ms}, blob ? [blob.buffer as ArrayBuffer] : []);
    } catch (err) {
        scope.postMessage({id, ok: false, error: message(err)});
    }
};
