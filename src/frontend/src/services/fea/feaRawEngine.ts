// Lazy cases that need the source records, baked in the browser where the policy allows.
//
// Two kinds of ``combination_steps`` entry cannot be superposed from the baked strides
// (``needs_raw``): a STORED result case the bake left out on purpose (``stored`` -- the
// browser's bake holds the mesh and the first stored case only, see
// ada.cadit.wasm_convert.BROWSER_BAKE_STEPS), and a load combination over cases that are
// not baked (or over a complex case at a non-zero phase). Either is baked from the source
// records, one case: on the server by the ``fea_case`` job, or here, in the browser's
// Pyodide worker, from the range-streamed source (pyodidePipeline.bakeFeaCaseInBrowser).
//
// Which one runs is the execution policy's "fea_bake" order for the source, as for the base
// bake: Pyodide first where the browser can bake it, and the worker as the explicit, judged
// fallback (``X-Ada-Run-On: worker``) when the policy lists it and the browser bake fails.
//
// The browser bake writes where the server's job would: single-step blobs, then
// ``fea.case.json`` LAST, under ``_derived/<src>.fea/cases/<n>-<hash8>/``. The base manifest
// is never rewritten -- the overlay is the unit a viewer merges (caseFieldView), so there is
// no manifest update to race. Concurrency:
//
//   * in this page, ``resolveCase`` shares one request per (source, case, recipe);
//   * across viewers, the case cache is read first, and the upload route answers 409 to a
//     case it already holds: the first writer wins, and a later one reads that copy.

import type {AttemptContext, ExecutionPlan, FallbackResult, EngineRunners} from "@/services/compute/executionPolicy";
import type {FeaCaseOverlay} from "../viewerApi";
import type {CaseEngine, CaseRequest, CaseStatusInfo} from "./feaCaseResolver";
import {caseDirName, CASE_OVERLAY_NAME} from "./feaCasePlan";

export interface RawEngineDeps {
    /** The "fea_bake" plan for the source. */
    plan(sourceKey: string): ExecutionPlan;
    runWithFallback<T>(
        plan: ExecutionPlan,
        runners: EngineRunners<T>,
        opts?: {label?: string},
    ): Promise<FallbackResult<T>>;
    /** The case's overlay from the server's case cache, or null when it is not there. */
    cached(req: CaseRequest): Promise<FeaCaseOverlay | null>;
    /** Bake the case in the browser and upload it; ``alreadyCached``: the server held it. */
    bake(
        req: CaseRequest,
        ctx: AttemptContext,
        onProgress: (stage: string, fraction: number) => void,
    ): Promise<{overlay: FeaCaseOverlay; alreadyCached: boolean}>;
    /** The server engine; ``explicitWorker``: the worker was chosen over the browser. */
    server(explicitWorker: boolean): CaseEngine;
}

/** What the step picker says while a lazy case is being baked. */
export function bakingStage(req: Pick<CaseRequest, "step">, where: "browser" | "server" = "browser"): string {
    const what = req.step.stored ? `step ${req.step.n}` : `case ${req.step.n}`;
    return where === "browser" ? `baking ${what} in the browser` : `baking ${what} on the server`;
}

/** An overlay that belongs to ``req``: the right case, recipe and bake. */
export function overlayMatches(overlay: FeaCaseOverlay | null | undefined, req: CaseRequest): boolean {
    if (!overlay || overlay.kind !== "fea_case" || !Array.isArray(overlay.fields)) return false;
    if (overlay.case?.n !== req.step.n || overlay.case?.recipe_hash !== req.step.recipe_hash) return false;
    const bv = req.manifest.bake_version;
    return bv === undefined || overlay.bake_version === undefined || overlay.bake_version === bv;
}

export function makeRawCaseEngine(deps: RawEngineDeps): CaseEngine {
    return {
        kind: "local",
        async resolve(req, onStatus: (info: CaseStatusInfo) => void) {
            const hit = await deps.cached(req).catch(() => null);
            if (overlayMatches(hit, req)) return {overlay: hit!, computed: false, engine: "server" as const};

            const {value} = await deps.runWithFallback<{overlay: FeaCaseOverlay; computed: boolean; engine: "server" | "local"}>(
                deps.plan(req.sourceKey),
                {
                    pyodide: async (ctx) => {
                        onStatus({status: "computing", stage: bakingStage(req), progress: 0});
                        const {overlay, alreadyCached} = await deps.bake(req, ctx, (stage, fraction) =>
                            onStatus({status: "computing", stage: `${bakingStage(req)}: ${stage}`, progress: fraction}),
                        );
                        if (!alreadyCached) return {overlay, computed: true, engine: "local" as const};
                        // Another viewer (or the server) stored it first: that copy is the case.
                        const theirs = await deps.cached(req);
                        if (!overlayMatches(theirs, req)) throw new Error(`case ${req.step.n} is cached but unreadable`);
                        return {overlay: theirs!, computed: false, engine: "server" as const};
                    },
                    worker: async (ctx) => ({
                        ...(await deps.server(ctx.explicitWorker).resolve(req, (info) =>
                            onStatus(info.status === "computing" ? {...info, stage: info.stage ?? bakingStage(req, "server")} : info),
                        )),
                        engine: "server" as const,
                    }),
                },
                {label: `fea_case ${req.sourceKey} #${req.step.n}`},
            );
            return value;
        },
    };
}

/** The case cache key of ``req``'s overlay, relative to the bake directory. */
export function cachedOverlayPath(req: Pick<CaseRequest, "step">): string {
    return `cases/${caseDirName(req.step)}/${CASE_OVERLAY_NAME}`;
}

/** The real wiring: the "fea_bake" plan, the scope's storage, the Pyodide worker. */
export async function defaultRawEngineDeps(server: (explicitWorker: boolean) => CaseEngine): Promise<RawEngineDeps> {
    const [{planExecution, runWithFallback, executionAudit}, {sourceQualifier}, {isWasmFeaSource}] = await Promise.all([
        import("@/services/compute/executionPolicy"),
        import("@/services/compute/executionPolicyModel"),
        import("@/services/conversion/wasmSupport"),
    ]);
    return {
        plan: (sourceKey) =>
            planExecution("fea_bake", sourceQualifier(sourceKey), (engine) =>
                engine === "pyodide" ? isWasmFeaSource(sourceKey) && /\.sin$/i.test(sourceKey) : engine === "worker",
            ),
        runWithFallback: (plan, runners, opts) => runWithFallback(plan, runners, opts),
        async cached(req) {
            const {viewerApi} = await import("../viewerApi");
            const key = `_derived/${req.sourceKey.replace(/^\/+|\/+$/g, "")}.fea/${cachedOverlayPath(req)}`;
            try {
                return JSON.parse(new TextDecoder().decode(await viewerApi.getBlob(req.scope, key))) as FeaCaseOverlay;
            } catch {
                return null;
            }
        },
        async bake(req, ctx, onProgress) {
            const {bakeFeaCaseInBrowser} = await import("@/services/conversion/pyodidePipeline");
            const summary = await bakeFeaCaseInBrowser(req.scope, req.sourceKey, req.manifest, req.step.n, {
                execution: executionAudit(ctx),
                onProgress,
            });
            return {overlay: summary.overlay as FeaCaseOverlay, alreadyCached: summary.already_cached};
        },
        server,
    };
}
