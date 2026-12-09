// One Comlink worker, started on first use and started afresh after it crashes.
//
// A wasm abort or an out-of-memory in a worker leaves the module dead, and an uncaught error there
// answers no pending Comlink call: every call made then, and every one after, waited forever. Here
// a crash -- the worker's `error` / `messageerror` event, or a call rejected by a wasm abort --
// rejects the calls still waiting with WorkerCrashedError, terminates the worker, and the next call
// starts a new one.
import * as Comlink from "comlink";

export class WorkerCrashedError extends Error {
    constructor(readonly worker: string, readonly reason: string) {
        super(`the ${worker} worker stopped: ${reason}`);
        this.name = "WorkerCrashedError";
    }
}

/** What a rejection from inside the worker says when the wasm module itself is gone. */
const MODULE_DEAD = /\bAborted\(|\bRuntimeError\b|out of memory|unreachable executed|memory access out of bounds/i;

export function isModuleDead(err: unknown): boolean {
    if (err instanceof WorkerCrashedError) return true;
    const text = err instanceof Error ? `${err.name}: ${err.message}` : String(err);
    return MODULE_DEAD.test(text);
}

export interface RecyclableWorker<API> {
    /** Run `fn` on the worker (started now if none runs). Rejects with WorkerCrashedError when the
     *  worker dies before answering. */
    call<T>(fn: (api: Comlink.Remote<API>) => Promise<T>): Promise<T>;
    /** Terminate the worker now (a kill); the next call starts a fresh one. */
    recycle(reason?: string): void;
    /** Called after every recycle, e.g. to forget what was learnt from the old worker. */
    onRecycle(cb: () => void): () => void;
}

type WorkerLike = Pick<Worker, "terminate" | "addEventListener" | "removeEventListener">;

export function recyclableWorker<API>(
    name: string,
    make: () => WorkerLike,
    wrap: (w: WorkerLike) => Comlink.Remote<API> = (w) => Comlink.wrap<API>(w as unknown as Worker),
): RecyclableWorker<API> {
    let current: {worker: WorkerLike; api: Comlink.Remote<API>; crashed: Promise<never>; crash: (reason: string) => void} | null = null;
    const listeners = new Set<() => void>();

    function start() {
        const worker = make();
        let crash!: (reason: string) => void;
        const crashed = new Promise<never>((_, reject) => {
            crash = (reason) => reject(new WorkerCrashedError(name, reason));
        });
        crashed.catch(() => {}); // a worker that dies with nothing pending is not an unhandled rejection
        const onError = (ev: Event) => {
            const msg = (ev as ErrorEvent).message;
            recycle(msg ? String(msg) : "uncaught error in the worker");
        };
        const onMessageError = () => recycle("a message from the worker could not be read");
        worker.addEventListener("error", onError);
        worker.addEventListener("messageerror", onMessageError);
        current = {
            worker,
            api: wrap(worker),
            crashed,
            crash: (reason) => {
                worker.removeEventListener("error", onError);
                worker.removeEventListener("messageerror", onMessageError);
                crash(reason);
            },
        };
        return current;
    }

    function recycle(reason = "stopped"): void {
        const was = current;
        if (!was) return;
        current = null;
        was.crash(reason);
        try {
            was.worker.terminate();
        } catch {
            // already gone
        }
        for (const cb of listeners) cb();
    }

    async function call<T>(fn: (api: Comlink.Remote<API>) => Promise<T>): Promise<T> {
        const w = current ?? start();
        try {
            return await Promise.race([fn(w.api), w.crashed]);
        } catch (err) {
            // A module that aborted stays aborted: the next call gets a new worker.
            if (current === w && isModuleDead(err)) recycle(err instanceof Error ? err.message : String(err));
            throw err;
        }
    }

    return {
        call,
        recycle,
        onRecycle(cb) {
            listeners.add(cb);
            return () => listeners.delete(cb);
        },
    };
}
