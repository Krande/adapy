// Embed-only stub for `@/utils/pyodide/pyodide_converter`.
//
// The real module spins up `new Worker(new URL("./pyodide_worker.js", ...))`,
// which Vite emits as a separate file. Even behind a dynamic import, Vite's
// `inlineDynamicImports` build (this embed) follows the edge and emits that
// worker -- breaking paradoc's single-file `index.js` consumption. The embed
// never runs anything in Pyodide, so `vite.config.embed.ts` aliases the module
// to this worker-free stub.
//
// What would need the worker throws: a caller that gets here must hear that the
// embed can't do it. What only asks about the worker, or tidies up after it,
// answers for a worker that was never started, as the real module does then.
//
// `pyodide_converter.check.ts` compares the exports with the real module's: one
// that is missing, or that callers could not use the same way, fails
// `tsc -p tsconfig.embed.json`.

const UNAVAILABLE = "Pyodide is not available in the embed build";

async function unavailable(): Promise<never> {
    throw new Error(UNAVAILABLE);
}

export const ensurePyodideWorker = unavailable;
export const convertViaPyodide = unavailable;
export const convertIfcViaPyodide = unavailable;
export const convertViaPyodideStream = unavailable;
export const convertViaPyodideFeaBakeStream = unavailable;
export const convertViaPyodideFeaCase = unavailable;
export const compileProceduralViaPyodide = unavailable;
export const runProceduralEngineViaPyodide = unavailable;
export const runProceduralIoViaPyodide = unavailable;
export const runPluginJobViaPyodide = unavailable;
export const runAssetBuildViaPyodide = unavailable;
export const runCoreJobViaPyodide = unavailable;

/** Best effort in the real module too: a prewarm that fails is logged, not thrown. */
export function prewarmPyodide(onLog?: (msg: string) => void): void {
    onLog?.(`prewarm not started: ${UNAVAILABLE}`);
}

export function isPyodideWorkerReady(): boolean {
    return false;
}

export function pyodideActiveJobs(): number {
    return 0;
}

/** The number of jobs never changes here, so the listener is never called. */
export function onPyodideJobsChange(_listener: () => void): () => void {
    return () => {};
}

export function closePyodideFeaSession(): void {
    /* no worker, so no open session */
}

export function shutdownPyodideWorker(): void {
    /* no worker to stop */
}
