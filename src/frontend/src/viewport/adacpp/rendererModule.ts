// Starting the adacpp WebGPU renderer: a GPU device and the wasm module on it. No three.js here: the
// three.js-free viewport (viewport/native) starts through it.
import {create} from "zustand";
import {showNotice} from "@/state/noticeToast";
import {resolveModuleUrl} from "@/utils/wasm/emscriptenLoader";
import type {AdacppModule, GpuAdapterInfoLike, GpuAdapterLike, GpuDeviceLike, GpuLike} from "./types";

/** The GPU the WebGPU renderer actually got. The browser may not honour the "high-performance" request
 *  (Chrome on Windows ignores it, crbug.com/369219127), so on a machine with an integrated and a discrete
 *  GPU this is how to tell which one draws. Set by every renderer start, whichever viewport asked. */
export interface WebGpuAdapterState {
    label: string | null;
    vendor: string | null;
    architecture: string | null;
    description: string | null;
    fallback: boolean;
}

export const useWebGpuAdapter = create<WebGpuAdapterState>(() => ({
    label: null, vendor: null, architecture: null, description: null, fallback: false,
}));

/** The adapter as one line, e.g. "nvidia ampere" or "intel gen-12lp (software)"; "WebGPU" when the browser
 *  tells nothing (it may withhold the details). */
export function describeAdapter(info: GpuAdapterInfoLike | undefined): WebGpuAdapterState {
    const vendor = info?.vendor || null;
    const architecture = info?.architecture || null;
    const description = info?.description || null;
    const fallback = info?.isFallbackAdapter === true;
    const base = [vendor, architecture, description].filter(Boolean).join(" ") || "WebGPU";
    return {label: fallback ? `${base} (software)` : base, vendor, architecture, description, fallback};
}

const MODULE_URL = "/wasm/adacpp_render.js";

/** The renderer inlined as base64 by embed-script.cjs. The single-file viewer opens from
 *  file://, where there is no /wasm to import from. */
interface InlineRenderer {
    js: string;
    wasm: string;
}

function decodeBase64(b64: string): Uint8Array {
    const bin = atob(b64);
    const out = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
    return out;
}

type ModuleFactory = (opts: object) => Promise<AdacppModule>;

/** Start the module. A failed `instantiateWasm` never settles the factory's own promise, so it is raced
 *  against `instantiationFailed`: the caller gets the reason instead of waiting for ever. */
export function startRendererModule(
    factory: ModuleFactory,
    opts: object,
    instantiationFailed: Promise<never> | null,
): Promise<AdacppModule> {
    const started = factory(opts);
    return instantiationFailed ? Promise.race([started, instantiationFailed]) : started;
}

/** The module factory and the options it needs: from the inlined copy when the page has one
 *  (the wasm instantiated through `instantiateWasm`, since a blob-imported module cannot locate its
 *  own and this build reads no `wasmBinary`), else from /wasm. `instantiationFailed` rejects when the
 *  inlined wasm cannot be instantiated. */
async function loadRendererModule(): Promise<{factory: ModuleFactory; opts: object; instantiationFailed: Promise<never> | null}> {
    const inline = (globalThis as {ADACPP_RENDER_INLINE?: InlineRenderer}).ADACPP_RENDER_INLINE;
    if (inline) {
        const url = URL.createObjectURL(new Blob([decodeBase64(inline.js)], {type: "text/javascript"}));
        try {
            const mod = await import(/* @vite-ignore */ url);
            // Compiled here, so a bad module throws to the caller rather than hanging the factory.
            const compiled = await WebAssembly.compile(decodeBase64(inline.wasm) as BufferSource);
            let fail: (err: unknown) => void = () => {};
            const instantiationFailed = new Promise<never>((_, reject) => (fail = reject));
            instantiationFailed.catch(() => {}); // observed by the race in startRendererModule
            const instantiateWasm = (
                imports: WebAssembly.Imports,
                receive: (instance: WebAssembly.Instance, module: WebAssembly.Module) => void,
            ) => {
                void WebAssembly.instantiate(compiled, imports).then(
                    (instance) => receive(instance, compiled),
                    (err) => fail(new Error(`instantiating the inlined renderer failed: ${err instanceof Error ? err.message : String(err)}`)),
                );
                return {};
            };
            return {factory: mod.default ?? mod, opts: {instantiateWasm}, instantiationFailed};
        } finally {
            URL.revokeObjectURL(url);
        }
    }
    const mod = await import(/* @vite-ignore */ resolveModuleUrl(MODULE_URL, globalThis.location?.origin));
    return {factory: mod.default ?? mod, opts: {}, instantiationFailed: null};
}

/** The optional device features the renderer uses, those of them the adapter offers. */
export function renderFeatures(adapter: Pick<GpuAdapterLike, "features">): string[] {
    // timestamp-query: the GPU pass timing in the stats (Renderer::set_gpu_timing).
    return ["depth32float-stencil8", "timestamp-query"].filter((f) => adapter.features?.has(f) ?? false);
}

/** A device for the renderer and the module started on it. Throws, with the reason, when the browser has
 *  no WebGPU, gives no adapter, or the module cannot start -- and a device it had already asked for is
 *  destroyed first: a failed start leaves no live GPU device behind (toggling the backend kept adding
 *  them). `load` is the module loader (a test hands in its own). */
export async function startRenderer(
    label: string,
    load: typeof loadRendererModule = loadRendererModule,
): Promise<{gpu: GpuLike; adapter: GpuAdapterLike; device: GpuDeviceLike; module: AdacppModule}> {
    const gpu = (navigator as Navigator & {gpu?: GpuLike}).gpu;
    if (!gpu) throw new Error("this browser has no WebGPU (navigator.gpu is missing)");
    const adapter = await gpu.requestAdapter({powerPreference: "high-performance"});
    if (!adapter) throw new Error("no WebGPU adapter available");
    const described = describeAdapter(adapter.info);
    useWebGpuAdapter.setState(described);
    console.info(`[webgpu] ${label}: adapter ${described.label}`);
    // Large merged CAD/FEM buffers exceed the 128 MiB default storage binding: take what the adapter has.
    // A 32-bit float depth + stencil target, where the adapter has one, so section caps (the pass that
    // needs a stencil) keep the renderer's float depth precision; without it they fall back to 24-bit.
    const device = await adapter.requestDevice({
        label,
        requiredLimits: {
            maxStorageBufferBindingSize: adapter.limits.maxStorageBufferBindingSize,
            maxBufferSize: adapter.limits.maxBufferSize,
        },
        requiredFeatures: renderFeatures(adapter),
    });
    try {
        const {factory, opts, instantiationFailed} = await load();
        const module = await startRendererModule(factory, {...opts, preinitializedWebGPUDevice: device}, instantiationFailed);
        return {gpu, adapter, device, module};
    } catch (err) {
        destroyQuietly(device);
        throw err;
    }
}

function destroyQuietly(device: GpuDeviceLike): void {
    try {
        device.destroy();
    } catch (_) {
        // already lost: nothing left to free
    }
}

/** Mount `canvas` as `container`'s first child (overlays appended later stay on top) and start the
 *  renderer on it with `start`. When `start` throws, the canvas is removed and `device` destroyed, so a
 *  failed start leaves neither a dead canvas nor a live device behind. */
export function startOnCanvas<T>(container: HTMLElement, canvas: HTMLCanvasElement, device: GpuDeviceLike, start: () => T): T {
    container.insertBefore(canvas, container.firstChild);
    try {
        return start();
    } catch (err) {
        canvas.remove();
        destroyQuietly(device);
        throw err;
    }
}

export interface SharedRenderer {
    readonly gpu: GpuLike;
    readonly adapter: GpuAdapterLike;
    readonly device: GpuDeviceLike;
    readonly module: AdacppModule;
}

const OUT_OF_MEMORY =
    "The graphics card is out of memory, so parts of the model may be missing. Close other models or browser tabs, then reload the page.";
const OTHER_DEVICE_ERROR =
    "The graphics card reported an error, so the picture may be incomplete. Reload the page if something is missing.";

/** What listens to one device's errors. Each goes to the console; the user is told of the first alone, since a
 *  faulty frame repeats its errors with every redraw. One more message may follow: that memory ran out, which says
 *  more than an error before it did. */
export function tellOfDeviceErrors(): NonNullable<GpuDeviceLike["onuncapturederror"]> {
    let told: string | null = null;
    return ({error}) => {
        console.error("[adacpp-native]", error.message);
        const OutOfMemory = (globalThis as {GPUOutOfMemoryError?: new (message: string) => object}).GPUOutOfMemoryError;
        const text = OutOfMemory && error instanceof OutOfMemory ? OUT_OF_MEMORY : OTHER_DEVICE_ERROR;
        if (told === OUT_OF_MEMORY || told === text) return;
        told = text;
        showNotice(text, {stay: true});
    };
}

let sharedPromise: Promise<SharedRenderer> | null = null;
let sharedActive: SharedRenderer | null = null;

/** One shared WebGPU device + WASM renderer module across every viewport and partition pane on the
 *  page. Concurrent callers share the in-flight startup; a lost device clears the cache so the next
 *  start creates a fresh one. Callers must NOT destroy the shared device on dispose -- each
 *  `WebRenderer` instance adds and releases its own Dawn device reference. */
export function acquireSharedRenderer(
    label: string,
    load: typeof loadRendererModule = loadRendererModule,
): Promise<SharedRenderer> {
    if (sharedPromise) return sharedPromise;
    const pending = startRenderer(label, load).then(
        (started) => {
            if (sharedPromise !== pending) {
                destroyQuietly(started.device);
                return started;
            }
            sharedActive = started;
            started.device.onuncapturederror = tellOfDeviceErrors();
            void started.device.lost.then(() => {
                if (sharedActive?.device === started.device) {
                    sharedActive = null;
                    sharedPromise = null;
                }
            });
            return started;
        },
        (err) => {
            if (sharedPromise === pending) sharedPromise = null;
            throw err;
        },
    );
    sharedPromise = pending;
    return pending;
}

/** The shared renderer's module when it is up, without starting it: to ask what this build can do. */
export function sharedRendererModule(): AdacppModule | null {
    return sharedActive?.module ?? null;
}

/** Mount `canvas` as `container`'s first child and start a renderer on the shared device. When
 *  `start` throws, removes `canvas` without destroying the shared device (other viewports may still
 *  be rendering on it). */
export function startOnSharedCanvas<T>(container: HTMLElement, canvas: HTMLCanvasElement, start: () => T): T {
    container.insertBefore(canvas, container.firstChild);
    try {
        return start();
    } catch (err) {
        canvas.remove();
        throw err;
    }
}

/** Forget any cached shared renderer (tests). Does not destroy the device unless `destroy` is true. */
export function resetSharedRenderer(destroy = false): void {
    const active = sharedActive;
    sharedActive = null;
    sharedPromise = null;
    if (destroy && active) destroyQuietly(active.device);
}
