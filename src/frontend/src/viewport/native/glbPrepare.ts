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
    | {id: number; ok: true; blob: Uint8Array | null; heap: number; ms?: {boot: number; work: number}}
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
    resolve: (blob: Uint8Array | null) => void;
}

/** A worker and the jobs sent to it, in the order it will answer them: the first is the one it is
 *  preparing, the rest wait in its own message queue. */
interface Lane {
    worker: PrepareWorker;
    tasks: Task[];
    /** Its heap grew past the limit: it gets no more jobs and ends once it has answered its last. */
    retiring: boolean;
    watchdog?: ReturnType<typeof setTimeout>;
}

/** How many jobs a worker of the page's pool has at once: the one it prepares and the one after.
 *
 *  TWO, BECAUSE THE NEXT JOB MUST NOT WAIT FOR THE MAIN THREAD. With one, a worker that finished
 *  stood idle until this thread had read its answer and posted the next file -- and during a bulk
 *  load this thread is the busy one (uploads, the tree, frames). Measured on a 144-model load, four
 *  workers held their turn for 47 s to do 29 s of work. A job already in the worker's queue starts
 *  the moment the one before it ends. */
export const JOBS_PER_WORKER = 2;

/** At most `size` workers, each given up to `depth` GLBs at a time and preparing them one after
 *  another, in the order asked. Workers are made when there is work for them, and every worker has
 *  a job before any has two. `prepare` never rejects: null means "load this one directly". */
export class GlbPreparePool {
    private readonly lanes: Lane[] = [];
    private readonly queue: Task[] = [];
    private failures = 0;
    private serial = 0;
    /** Why the pool no longer prepares anything; null while it does. */
    disabled: string | null = null;

    constructor(
        readonly size: number,
        private readonly make: () => PrepareWorker,
        private readonly recycleHeapBytes = RECYCLE_HEAP_BYTES,
        private readonly depth = 1,
    ) {}

    /** Workers alive now (idle or preparing). */
    get workers(): number {
        return this.lanes.length;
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
        for (const lane of [...this.lanes]) {
            const tasks = lane.tasks.splice(0);
            this.end(lane);
            for (const task of tasks) task.resolve(null);
        }
    }

    /** The worker the next job goes to: one with nothing to do, else a new one, else the one with
     *  the fewest jobs that still has room. */
    private next(): Lane | null {
        let best: Lane | null = null;
        for (const lane of this.lanes) {
            if (lane.retiring || lane.tasks.length >= this.depth) continue;
            if (!best || lane.tasks.length < best.tasks.length) best = lane;
        }
        if (best && !best.tasks.length) return best;
        if (this.lanes.length < this.size) return this.start();
        return best;
    }

    private pump(): void {
        while (this.queue.length) {
            if (this.queue[0].ticket?.cancelled) {
                this.queue.shift()!.resolve(null);
                continue;
            }
            const lane = this.next();
            if (!lane) return;
            const task = this.queue.shift()!;
            lane.tasks.push(task);
            if (lane.tasks.length === 1) this.arm(lane);
            try {
                lane.worker.postMessage({id: task.id, glb: task.glb, opts: task.opts});
            } catch (err) {
                // Not sent. Behind another job, only this one is loaded directly; alone, the worker
                // is taken for lost.
                if (lane.tasks.length > 1) {
                    lane.tasks.pop();
                    task.resolve(null);
                } else this.lost(lane, err instanceof Error ? err.message : String(err));
            }
        }
    }

    /** The job at the front of `lane` is the one its worker prepares from now. */
    private arm(lane: Lane): void {
        clearTimeout(lane.watchdog);
        const task = lane.tasks[0];
        if (!task) return;
        task.began = loadClock();
        lane.watchdog = setTimeout(() => this.lost(lane, "no answer"), ANSWER_WITHIN_MS);
        (lane.watchdog as {unref?: () => void}).unref?.();
    }

    private start(): Lane | null {
        let worker: PrepareWorker;
        try {
            worker = this.make();
        } catch (err) {
            this.disable(`no worker could be started: ${err instanceof Error ? err.message : String(err)}`);
            return null;
        }
        const lane: Lane = {worker, tasks: [], retiring: false};
        worker.onmessage = (ev) => this.answered(lane, ev.data);
        worker.onerror = (ev) => this.lost(lane, ev?.message || "uncaught error in the worker");
        worker.onmessageerror = () => this.lost(lane, "a message from the worker could not be read");
        this.lanes.push(lane);
        return lane;
    }

    private answered(lane: Lane, reply: PrepareReply): void {
        const task = lane.tasks[0];
        if (!task || task.id !== reply.id) return;
        lane.tasks.shift();
        loadPhase("native:prepare", task.began, task.label);
        if (reply.ok && reply.ms) {
            // The worker's own account of the job: starting its module, then reading the file. What
            // is left of `native:prepare` is the hand-over, there and back.
            const now = loadClock();
            if (reply.ms.boot >= 1) loadPhase("native:prepare:boot", now - reply.ms.work - reply.ms.boot, task.label);
            loadPhase("native:prepare:work", now - reply.ms.work, task.label);
        }
        if (reply.ok) {
            this.failures = 0;
            if (reply.heap > this.recycleHeapBytes) lane.retiring = true;
            if (lane.retiring && !lane.tasks.length) this.end(lane);
            else this.arm(lane);
            task.resolve(reply.blob);
        } else if (reply.unsupported) {
            this.requeue(lane);
            task.resolve(null);
            this.disable(reply.error);
        } else {
            // An unreadable file: the direct load reports it. A module that aborted is gone for good,
            // and from here the two cannot be told apart, so the worker is not used again.
            this.requeue(lane);
            task.resolve(null);
        }
        this.pump();
    }

    /** The worker died under its job (a crash, out of memory): the job is loaded directly. */
    private lost(lane: Lane, reason: string): void {
        if (!this.lanes.includes(lane)) return;
        const task = lane.tasks.shift();
        this.requeue(lane);
        console.warn(`[glb-prepare] a worker stopped (${reason})${task?.label ? ` on ${task.label}` : ""}: loaded directly`);
        task?.resolve(null);
        if (++this.failures >= MAX_FAILURES) this.disable(`${this.failures} workers stopped in a row (${reason})`);
        else this.pump();
    }

    /** End `lane`'s worker; the jobs it had not started go back to the front of the queue. */
    private requeue(lane: Lane): void {
        this.queue.unshift(...lane.tasks.splice(0));
        this.end(lane);
    }

    private disable(reason: string): void {
        if (this.disabled) return;
        this.disabled = reason;
        console.warn(`[glb-prepare] models are loaded on the main thread: ${reason}`);
        this.terminate();
    }

    private end(lane: Lane): void {
        const at = this.lanes.indexOf(lane);
        if (at >= 0) this.lanes.splice(at, 1);
        clearTimeout(lane.watchdog);
        lane.worker.onmessage = lane.worker.onerror = lane.worker.onmessageerror = null;
        try {
            lane.worker.terminate();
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
    /** Jobs a worker has at once (GlbPreparePool's `depth`); one when absent. */
    depth?: number;
}

const pageBackend: Backend = {
    // The inlined single-file viewer has no /wasm (nor a worker file) to start a second module from.
    supported: () =>
        typeof Worker !== "undefined" &&
        !(globalThis as {ADACPP_RENDER_INLINE?: unknown}).ADACPP_RENDER_INLINE &&
        typeof sharedRendererModule()?.prepareGlb === "function",
    size: () => prepareWorkerCount(),
    depth: JOBS_PER_WORKER,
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
    pool ??= new GlbPreparePool(size, backend.make, RECYCLE_HEAP_BYTES, backend.depth ?? 1);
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
