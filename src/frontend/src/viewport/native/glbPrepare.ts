// A GLB PREPARED FOR THE WEBGPU RENDERER OFF THE MAIN THREAD.
//
// `renderer.loadGlb` reads a GLB, finds its feature edges and builds its meshlets before anything
// is uploaded, all of it on the main thread: a bulk load of 144 models held the thread for 36 of
// its 46 seconds. The renderer module splits that call in two: `module.prepareGlb` (no GPU device,
// so it runs in a module instance of its own inside a Web Worker) answers a blob, and
// `renderer.loadPreparedGlb` uploads the blob. A bulk load prepares the models it has downloaded
// in a small pool of workers while the ones before them go into the scene.
//
// A BLOB IS ONLY GOOD FOR THE PLACEMENT IT WAS MADE FOR. The scene frame's offset is baked into
// its vertices (in double precision, before they become 32-bit), and so is the feature-edge
// angle. Each blob says what it was made with, and the scene (nativeScene.ts `load`) takes it only
// when that is what it would load the file with now; anything else -- no frame yet, a frame that
// moved, an older module, a worker that failed -- is loaded as before, through `loadGlb`.
//
// No three.js: the model loader and the Sources tab import this without the viewport's chunk.
import {usePerfStore} from "@/state/perfStore";
import {useSceneFrameStore} from "@/state/sceneFrameStore";
import {glbNamesAnimations} from "@/utils/glb/glbBufferView";
import {loadClock, loadPhase} from "@/utils/scene/loadTimeline";
import type {LoadGlbOptions} from "@/viewport/adacpp/types";
import {sharedRendererModule} from "@/viewport/adacpp/rendererModule";

export const FEATURE_EDGE_ANGLE_DEG = 30;
const EDGE_COLOR: [number, number, number, number] = [0, 0, 0, 1];

type Offset = [number, number, number];

/** The feature-edge angle a model is loaded with unless its load says otherwise: the WebGPU
 *  viewport's feature-edges switch (Performance options). */
export function nativeFeatureEdgeAngle(): number {
    return usePerfStore.getState().nativeFeatureEdges ? FEATURE_EDGE_ANGLE_DEG : 0;
}

/** How the three.js-free viewport reads a GLB: the one set of options for `loadGlb` on the main
 *  thread and `prepareGlb` in a worker, so a prepared model is the model a direct load gives. */
export function glbReadOptions(featureEdgeAngleDeg: number, offset: Offset, animations: boolean): LoadGlbOptions {
    return {featureEdgeAngleDeg, lineColor: EDGE_COLOR, sectionCaps: true, offset, animations};
}

/** A model as `module.prepareGlb` answered it, and what it was prepared with. */
export interface PreparedGlb {
    blob: Uint8Array;
    /** The scene-frame offset baked into its vertices. */
    offset: Offset;
    featureEdgeAngleDeg: number;
}

// --- the workers ---------------------------------------------------------------------------------

/** What a worker answers (glbPrepare.worker.ts). `blob` null: this file goes through `loadGlb`. */
export type PrepareReply =
    | {id: number; ok: true; blob: Uint8Array | null; heap: number}
    | {id: number; ok: false; error: string; unsupported?: boolean};

/** The slice of a Worker the pool uses (a test hands in its own). */
export interface PrepareWorker {
    postMessage(message: {id: number; glb: ArrayBuffer; opts: LoadGlbOptions}): void;
    terminate(): void;
    onmessage: ((ev: {data: PrepareReply}) => void) | null;
    onerror: ((ev: {message?: string}) => void) | null;
    onmessageerror: (() => void) | null;
}

/** A worker whose wasm heap grew past this is ended after its job: a wasm heap never shrinks, and
 *  one large model would otherwise keep its peak for as long as the pool lives. */
export const RECYCLE_HEAP_BYTES = 384 * 1024 * 1024;
/** This many workers lost in a row and the pool stops: every model is then loaded directly. */
const MAX_FAILURES = 3;
/** A worker that has not answered a job after this long is taken for lost. */
const ANSWER_WITHIN_MS = 120_000;

interface Task {
    id: number;
    glb: ArrayBuffer;
    opts: LoadGlbOptions;
    label?: string;
    ticket?: {cancelled: boolean};
    began: number;
    watchdog?: ReturnType<typeof setTimeout>;
    resolve: (blob: Uint8Array | null) => void;
}

/** At most `size` workers, each preparing one GLB at a time, in the order asked. Workers are made
 *  when there is work for them. `prepare` never rejects: null means "load this one directly". */
export class GlbPreparePool {
    private readonly idle: PrepareWorker[] = [];
    private readonly busy = new Map<PrepareWorker, Task>();
    private readonly queue: Task[] = [];
    private failures = 0;
    private serial = 0;
    /** Why the pool no longer prepares anything; null while it does. */
    disabled: string | null = null;

    constructor(
        readonly size: number,
        private readonly make: () => PrepareWorker,
        private readonly recycleHeapBytes = RECYCLE_HEAP_BYTES,
    ) {}

    /** Workers alive now (idle or preparing). */
    get workers(): number {
        return this.idle.length + this.busy.size;
    }

    /** `glb` is copied to the worker, not handed over: the load still reads it on this thread.
     *  A `ticket` cancelled before its turn is never sent. */
    prepare(glb: ArrayBuffer, opts: LoadGlbOptions, label?: string, ticket?: {cancelled: boolean}): Promise<Uint8Array | null> {
        if (this.disabled) return Promise.resolve(null);
        return new Promise((resolve) => {
            this.queue.push({id: ++this.serial, glb, opts, label, ticket, began: 0, resolve});
            this.pump();
        });
    }

    /** End every worker; what was being prepared, or waited for it, is answered null. */
    terminate(): void {
        for (const task of this.queue.splice(0)) task.resolve(null);
        for (const [worker, task] of [...this.busy]) {
            this.end(worker);
            task.resolve(null);
        }
        for (const worker of this.idle.splice(0)) this.end(worker);
    }

    private pump(): void {
        while (this.queue.length) {
            if (this.queue[0].ticket?.cancelled) {
                this.queue.shift()!.resolve(null);
                continue;
            }
            const worker = this.idle.pop() ?? (this.busy.size < this.size ? this.start() : null);
            if (!worker) return;
            const task = this.queue.shift()!;
            task.began = loadClock();
            this.busy.set(worker, task);
            task.watchdog = setTimeout(() => this.lost(worker, "no answer"), ANSWER_WITHIN_MS);
            (task.watchdog as {unref?: () => void}).unref?.();
            try {
                worker.postMessage({id: task.id, glb: task.glb, opts: task.opts});
            } catch (err) {
                this.lost(worker, err instanceof Error ? err.message : String(err));
            }
        }
    }

    private start(): PrepareWorker | null {
        let worker: PrepareWorker;
        try {
            worker = this.make();
        } catch (err) {
            this.disable(`no worker could be started: ${err instanceof Error ? err.message : String(err)}`);
            return null;
        }
        worker.onmessage = (ev) => this.answered(worker, ev.data);
        worker.onerror = (ev) => this.lost(worker, ev?.message || "uncaught error in the worker");
        worker.onmessageerror = () => this.lost(worker, "a message from the worker could not be read");
        return worker;
    }

    private answered(worker: PrepareWorker, reply: PrepareReply): void {
        const task = this.busy.get(worker);
        if (!task || task.id !== reply.id) return;
        clearTimeout(task.watchdog);
        this.busy.delete(worker);
        loadPhase("native:prepare", task.began, task.label);
        if (reply.ok) {
            this.failures = 0;
            if (reply.heap > this.recycleHeapBytes) this.end(worker);
            else this.idle.push(worker);
            task.resolve(reply.blob);
        } else if (reply.unsupported) {
            this.end(worker);
            task.resolve(null);
            this.disable(reply.error);
        } else {
            // An unreadable file: the direct load reports it. A module that aborted is gone for good,
            // and from here the two cannot be told apart, so the worker is not used again.
            this.end(worker);
            task.resolve(null);
        }
        this.pump();
    }

    /** The worker died under its job (a crash, out of memory): the job is loaded directly. */
    private lost(worker: PrepareWorker, reason: string): void {
        const task = this.busy.get(worker);
        clearTimeout(task?.watchdog);
        this.busy.delete(worker);
        const at = this.idle.indexOf(worker);
        if (at >= 0) this.idle.splice(at, 1);
        this.end(worker);
        console.warn(`[glb-prepare] a worker stopped (${reason})${task?.label ? ` on ${task.label}` : ""}: loaded directly`);
        task?.resolve(null);
        if (++this.failures >= MAX_FAILURES) this.disable(`${this.failures} workers stopped in a row (${reason})`);
        else this.pump();
    }

    private disable(reason: string): void {
        if (this.disabled) return;
        this.disabled = reason;
        console.warn(`[glb-prepare] models are loaded on the main thread: ${reason}`);
        this.terminate();
    }

    private end(worker: PrepareWorker): void {
        clearTimeout(this.busy.get(worker)?.watchdog);
        this.busy.delete(worker);
        worker.onmessage = worker.onerror = worker.onmessageerror = null;
        try {
            worker.terminate();
        } catch {
            // already gone
        }
    }
}

// --- prepared ahead of a load, by the model's URL ---------------------------------------------------

/** The storage key of the pool-size override: "0" turns preparing off, "1".."8" sets the count. */
export const PREPARE_WORKERS_KEY = "ada.glbPrepareWorkers";
const MAX_WORKERS = 4;

/** How many workers prepare models: half the logical processors, four at most (each is a wasm
 *  module with a heap of its own, beside the asset-build workers a bulk load may also run). */
export function prepareWorkerCount(processors: number = globalThis.navigator?.hardwareConcurrency || 2, override: string | null = storedWorkerCount()): number {
    const asked = override === null || override.trim() === "" ? NaN : Number(override);
    if (Number.isInteger(asked) && asked >= 0) return Math.min(asked, 8);
    return Math.max(1, Math.min(MAX_WORKERS, Math.floor(processors / 2)));
}

function storedWorkerCount(): string | null {
    try {
        return globalThis.localStorage?.getItem(PREPARE_WORKERS_KEY) ?? null;
    } catch {
        return null;
    }
}

interface Backend {
    /** The page's renderer module prepares and takes prepared models, and workers can run it. */
    supported: () => boolean;
    size: () => number;
    make: () => PrepareWorker;
}

const pageBackend: Backend = {
    // The inlined single-file viewer has no /wasm (nor a worker file) to start a second module from.
    supported: () =>
        typeof Worker !== "undefined" &&
        !(globalThis as {ADACPP_RENDER_INLINE?: unknown}).ADACPP_RENDER_INLINE &&
        typeof sharedRendererModule()?.prepareGlb === "function",
    size: () => prepareWorkerCount(),
    make: () => new Worker(new URL("./glbPrepare.worker.ts", import.meta.url), {type: "module"}) as unknown as PrepareWorker,
};
let backend = pageBackend;

/** Put a backend in place of the page's workers (tests); null puts them back. */
export function setGlbPrepareBackend(b: Backend | null): void {
    backend = b ?? pageBackend;
    disabled = null;
}

interface Ahead {
    result: Promise<PreparedGlb | null>;
    resolve: (prepared: PreparedGlb | null) => void;
    /** Waiting for a scene frame to be prepared in: its bytes and name. */
    parked: {glb: ArrayBuffer; label?: string} | null;
    ticket: {cancelled: boolean};
}

const ahead = new Map<string, Ahead>();
let pool: GlbPreparePool | null = null;
let sessions = 0;
let unwatch: (() => void) | null = null;
/** Why nothing is prepared any more on this page (the workers cannot run the module). */
let disabled: string | null = null;

function frameOffset(): Offset | null {
    const o = useSceneFrameStore.getState().offset;
    return o ? [o[0], o[1], o[2]] : null;
}

function start(entry: Ahead, glb: ArrayBuffer, label: string | undefined, offset: Offset): void {
    entry.parked = null;
    const size = backend.size();
    pool ??= new GlbPreparePool(size, backend.make);
    const featureEdgeAngleDeg = nativeFeatureEdgeAngle();
    void pool.prepare(glb, glbReadOptions(featureEdgeAngleDeg, offset, false), label, entry.ticket).then((blob) => {
        if (pool?.disabled) disabled = pool.disabled;
        entry.resolve(blob ? {blob, offset, featureEdgeAngleDeg} : null);
    });
}

/** Models that arrived before the scene had a frame are prepared once it has one. */
function watchFrame(): void {
    unwatch ??= useSceneFrameStore.subscribe(() => {
        const offset = frameOffset();
        if (!offset) return;
        for (const entry of ahead.values()) if (entry.parked) start(entry, entry.parked.glb, entry.parked.label, offset);
    });
}

/** Whether models can be prepared in workers on this page, now. */
export function glbPreparingAvailable(): boolean {
    return sessions > 0 && !disabled && backend.size() > 0 && backend.supported();
}

/** A bulk load starts: models may be prepared until the returned end is called (once). The workers
 *  are ended with the last bulk load, and what was prepared and never loaded is let go. */
export function beginGlbPreparing(): () => void {
    sessions++;
    let ended = false;
    return () => {
        if (ended) return;
        ended = true;
        if (--sessions > 0) return;
        dropPreparedGlbs([...ahead.keys()]);
        unwatch?.();
        unwatch = null;
        pool?.terminate();
        pool = null;
    };
}

/** Prepare the model at `url`, whose bytes are `glb`, for the load that will ask for it by that
 *  URL (`takePreparedGlb`). Resolves when it is prepared or will not be -- and AT ONCE while the
 *  scene has no frame to prepare it in: the first model of an empty scene establishes the frame by
 *  being loaded, so nothing may wait for a blob before it; the model is prepared when the frame is
 *  there. Never rejects. */
export function prepareGlbAhead(url: string, glb: ArrayBuffer, label?: string): Promise<void> {
    if (ahead.has(url) || !glbPreparingAvailable()) return Promise.resolve();
    // A file with animations keeps its moving nodes apart, which only `loadGlb` does.
    if (glbNamesAnimations(new Uint8Array(glb))) return Promise.resolve();
    let resolve!: (prepared: PreparedGlb | null) => void;
    const result = new Promise<PreparedGlb | null>((r) => (resolve = r));
    const entry: Ahead = {result, resolve, parked: null, ticket: {cancelled: false}};
    ahead.set(url, entry);
    const offset = frameOffset();
    if (offset) {
        start(entry, glb, label, offset);
        return result.then(() => undefined);
    }
    entry.parked = {glb, label};
    watchFrame();
    return Promise.resolve();
}

/** A model is being prepared, or is prepared, for `url`. */
export function hasPreparedGlb(url: string): boolean {
    return ahead.has(url);
}

/** The model prepared for `url`, handed over ONCE: waited for when it is still being prepared,
 *  null when there is none (never asked for, failed, or still waiting for a scene frame -- that one
 *  is then loaded directly, and establishes the frame). */
export async function takePreparedGlb(url: string): Promise<PreparedGlb | null> {
    const entry = ahead.get(url);
    if (!entry) return null;
    ahead.delete(url);
    if (entry.parked) {
        entry.parked = null;
        entry.resolve(null);
    }
    return entry.result;
}

/** Forget what was prepared for `urls` and never loaded. */
export function dropPreparedGlbs(urls: Iterable<string>): void {
    for (const url of urls) {
        const entry = ahead.get(url);
        if (!entry) continue;
        ahead.delete(url);
        entry.ticket.cancelled = true;
        if (entry.parked) {
            entry.parked = null;
            entry.resolve(null);
        }
    }
}

/** How many models are prepared or being prepared ahead, and how many workers are alive. For tests. */
export function glbPreparingState(): {ahead: number; workers: number; sessions: number} {
    return {ahead: ahead.size, workers: pool?.workers ?? 0, sessions};
}
