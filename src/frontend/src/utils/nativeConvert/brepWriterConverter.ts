// Main-thread wrapper for the in-browser native (no-pyodide) B-rep writer (STEP→IFC / IFC→STEP).
// Spins up the brepWriterConverter Web Worker (Comlink). Mirrors cadGlbConverter.ts.

import * as Comlink from "comlink";

import BrepWriterConverterWorker from "./brepWriterConverter.worker.ts?worker&inline";
import type {BrepWriterConverterAPI, NativeBrepWriteResult, BrepDir} from "./brepWriterConverter.worker";
import {abortable, throwIfCancelled} from "@/services/compute/browserJobs";

export type {BrepDir, NativeBrepWriteResult} from "./brepWriterConverter.worker";

let worker: Worker | null = null;
let apiRemote: Comlink.Remote<BrepWriterConverterAPI> | null = null;

function ensureApi(): Comlink.Remote<BrepWriterConverterAPI> {
    if (!apiRemote) {
        worker = new BrepWriterConverterWorker();
        apiRemote = Comlink.wrap<BrepWriterConverterAPI>(worker);
    }
    return apiRemote;
}

/** `call()` stopped by `signal` (a Kill): the worker is terminated -- a module call cannot be
 *  interrupted -- and the next call starts a fresh one. */
async function killable<T>(signal: AbortSignal | undefined, call: (api: Comlink.Remote<BrepWriterConverterAPI>) => Promise<T>): Promise<T> {
    throwIfCancelled(signal);
    const p = call(ensureApi());
    if (!signal) return p;
    const onAbort = () => {
        const w = worker;
        worker = null;
        apiRemote = null;
        w?.terminate();
    };
    signal.addEventListener("abort", onAbort, {once: true});
    try {
        return await abortable(p, signal);
    } finally {
        signal.removeEventListener("abort", onAbort);
    }
}

/** Convert a STEP/IFC buffer to the other B-rep format in the worker. The buffer is transferred. */
export async function nativeBrepWrite(
    dir: BrepDir,
    srcBytes: ArrayBuffer,
    opts?: {schema?: string; maxSolids?: number; signal?: AbortSignal},
): Promise<NativeBrepWriteResult> {
    const {signal, ...rest} = opts ?? {};
    return killable(signal, (api) => api.convert(dir, Comlink.transfer(srcBytes, [srcBytes]), rest));
}

/** Does this browser/worker support the OPFS-streaming tier for the B-rep writer? */
export async function nativeBrepWriterOpfsAvailable(): Promise<boolean> {
    try {
        return await ensureApi().opfsAvailable();
    } catch {
        return false;
    }
}

/** Convert a STEP/IFC at a (presigned, streamable) URL, streaming the source through OPFS so a large
 * B-rep file never has to fit the wasm heap. Requires nativeBrepWriterOpfsAvailable(). */
export async function nativeBrepWriteStreaming(
    dir: BrepDir,
    sourceUrl: string,
    opts?: {schema?: string; maxSolids?: number; signal?: AbortSignal},
): Promise<NativeBrepWriteResult> {
    const {signal, ...rest} = opts ?? {};
    return killable(signal, (api) => api.convertStreaming(dir, sourceUrl, rest));
}
