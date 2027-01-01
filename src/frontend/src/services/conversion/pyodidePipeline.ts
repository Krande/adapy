// In-browser conversion pipeline using Pyodide.
// Source formats supported, picked by extension (see wasmSupport.ts):
//   - .ifc                       → ifcopenshell (wasm wheel) + trimesh
//   - .step / .stp               → adacpp (wasm wheel) via adapy.cad
//   - .obj/.stl/.ply/.gltf/...   → trimesh
// Fetches source bytes from storage, runs the conversion in a Web
// Worker, then PUTs the resulting GLB back to storage so the existing
// VIEW_FILE_OBJECT path can serve it. Records a metrics-rich audit row
// (audit/local) so in-browser conversions show up in the audit panel
// exactly like worker conversions.

import type {ExecutionAuditInfo} from "@/services/compute/executionPolicy";
import {useConversionStore, ConversionJob} from "@/state/conversionStore";
import {
    convertViaPyodide,
    convertViaPyodideStream,
    convertViaPyodideFeaBakeStream,
    convertViaPyodideFeaCase,
    type FeaBakeSource,
    type FeaCaseBakeSummary,
} from "@/utils/pyodide/pyodide_converter";
import {viewerApi, ScopeUrl, TargetFormat, type FeaManifest} from "@/services/viewerApi";
import {
    resolveSourceIndex,
    sourceIndexPlan,
    type SourceIndexDeps,
    type SourceIndexRef,
} from "@/services/fea/sourceIndex";
import {preliminaryManifestFeed} from "./preliminaryManifests";
import {detectWasmFormat, isWasmFeaSource, wasmSupportsConversion} from "./wasmSupport";
import {BROWSER_BANDS, BROWSER_HINT, browserJobProgress, currentJob} from "./browserProgress";
import {lookupStoredDerived, sourceVersion, storeDerived, type BackgroundStore} from "./derivedCache";
import {isNotYours} from "@/services/api/client";
import {
    abortable,
    CANCELLED_BY_USER,
    isUserCancel,
    markCancelled,
    registerBrowserJob,
    throwIfCancelled,
} from "@/services/compute/browserJobs";

// Identifies in-browser conversions in the audit panel (worker_image_tag
// prefix "wasm:" → "WASM" badge).
const WASM_IMAGE_TAG = "wasm:pyodide-0.29.4";

export async function convertViaPyodideAndUpload(
    scope: ScopeUrl,
    sourceKey: string,
    targetFormat: TargetFormat = "glb",
    opts?: {auditRunId?: string | null; execution?: ExecutionAuditInfo} & BackgroundStore,
): Promise<string> {
    const detected = detectWasmFormat(sourceKey);
    if (!detected) {
        throw new Error(
            `pyodide pipeline does not support source extension for ${sourceKey}`,
        );
    }
    if (!wasmSupportsConversion(sourceKey, targetFormat)) {
        throw new Error(
            `pyodide pipeline does not support ${detected.format} → ${targetFormat}`,
        );
    }
    const {format, ext} = detected;
    const storeKey = `${sourceKey}::${targetFormat}`;
    const store = useConversionStore.getState();
    const startedAt = Date.now();
    const job: ConversionJob = {
        sourceKey: storeKey,
        jobId: "pyodide",
        derivedKey: "",
        status: "running",
        progress: BROWSER_BANDS.fetch,
        stage: `fetching source${BROWSER_HINT}`,
        error: null,
        startedAt,
    };
    store.setJob(storeKey, job);
    // Kill on the toast row reaches this job (services/compute/browserJobs.ts).
    const kill = registerBrowserJob({storeKey});
    const signal = kill.signal;
    // The worker's boot / install log lines and adapy's own reports move the bar from here.
    const progress = browserJobProgress(storeKey, job);
    const onLog = (msg: string) => progress.setupLog(msg);
    const onProgress = (stage: string, fraction: number) => progress.convert(stage, fraction);

    // Open the audit row first so the conversion is visible as "running"
    // in the panel. Best-effort: a DB-less deployment (or a transient
    // failure) must not block the conversion itself.
    let auditJobId: string | null = null;
    try {
        auditJobId = await viewerApi.auditLocalCreate(scope, {
            key: sourceKey,
            target_format: targetFormat,
            audit_run_id: opts?.auditRunId ?? null,
            image_tag: WASM_IMAGE_TAG,
            execution: opts?.execution,
        });
    } catch {
        /* proceed without an audit row */
    }

    const finishAudit = async (
        body: Parameters<typeof viewerApi.auditLocalUpdate>[2],
    ) => {
        if (!auditJobId) return;
        try {
            await viewerApi.auditLocalUpdate(scope, auditJobId, body);
        } catch {
            /* best-effort — a lost audit update must not surface to the user */
        }
    };

    try {
        // Streaming path: a Sesam .sin → GLB reads the source in ranges from a
        // presigned (Range-capable) URL instead of downloading the whole file,
        // so a multi-GB deck never has to be staged in wasm memory. Only the
        // presign *availability* gates this — if the backend can't mint a GET
        // URL (local-disk deployments 503), fall back to the buffered path.
        // A presigned URL that then fails mid-convert is NOT retried buffered:
        // re-downloading a huge file would just OOM.
        const sourceEtag = await sourceVersion(scope, sourceKey, targetFormat, opts?.sourceEtag);
        let downloadUrl: {url: string; size: number} | null = null;
        if (format === "fea_glb" && ext === "sin") {
            try {
                const dl = await viewerApi.requestDownloadUrl(scope, sourceKey);
                downloadUrl = {url: dl.url, size: dl.size};
            } catch {
                downloadUrl = null; // presign unavailable → buffered fallback
            }
        }
        throwIfCancelled(signal);

        let outBytes: Uint8Array;
        let readBytes: number;
        let warnings: string[] = [];
        if (downloadUrl) {
            progress.stage(`preparing browser runtime for ${format} → ${targetFormat}${BROWSER_HINT}`, BROWSER_BANDS.setup[0]);
            outBytes = await convertViaPyodideStream(format, downloadUrl.url, {
                ext,
                target: targetFormat,
                size: downloadUrl.size,
                onLog,
                onProgress,
                signal,
            });
            readBytes = downloadUrl.size; // source size; only a fraction is actually fetched
        } else {
            const sourceBuf = await abortable(viewerApi.getBlob(scope, sourceKey), signal);
            readBytes = sourceBuf.byteLength; // capture before the buffer is transferred to the worker

            progress.stage(`preparing browser runtime for ${format} → ${targetFormat}${BROWSER_HINT}`, BROWSER_BANDS.setup[0]);

            outBytes = await convertViaPyodide(format, sourceBuf, {
                ext,
                target: targetFormat,
                onWarnings: (lines) => {
                    warnings = lines;
                },
                onLog,
                onProgress,
                signal,
            });
        }
        // Killed as it finished: nothing is stored.
        throwIfCancelled(signal);

        if (!opts?.background) progress.stage(`uploading derived${BROWSER_HINT}`, BROWSER_BANDS.upload);
        progress.dispose();

        // putDerivedBlob computes the canonical derived key server-side
        // (and skips its own auto-audit via managed_audit=1). Opened for
        // viewing, the upload runs in the background after the model is shown.
        const derivedKey = await storeDerived(scope, sourceKey, targetFormat, outBytes, {...opts, sourceEtag, warnings});

        store.setJob(storeKey, {
            ...currentJob(storeKey, job),
            progress: 1.0,
            stage: "ready",
            status: "done",
            derivedKey,
            warnings: warnings.length ? warnings : undefined,
        });

        await finishAudit({
            status: "done",
            duration_ms: Date.now() - startedAt,
            read_bytes: readBytes,
            write_bytes: outBytes.byteLength,
        });
        return derivedKey;
    } catch (err) {
        progress.dispose();
        if (isUserCancel(err)) {
            await endCancelled(storeKey, finishAudit, startedAt);
            throw err;
        }
        const msg = err instanceof Error ? err.message : String(err);
        store.setJob(storeKey, {
            ...currentJob(storeKey, job),
            status: "error",
            stage: "error",
            error: msg,
        });
        await finishAudit({
            status: "error",
            duration_ms: Date.now() - startedAt,
            error: msg,
        });
        throw err;
    } finally {
        kill.done();
    }
}

/** A killed browser job: its row says "Cancelled" (not "Failed") and its audit row "cancelled".
 *  Rethrown by the caller as it is: an AbortError, so no other engine takes it up. */
async function endCancelled(
    storeKey: string,
    finishAudit: (body: Parameters<typeof viewerApi.auditLocalUpdate>[2]) => Promise<void>,
    startedAt: number,
): Promise<void> {
    markCancelled(storeKey);
    await finishAudit({status: "cancelled", duration_ms: Date.now() - startedAt, error: CANCELLED_BY_USER});
}

function feaExt(sourceKey: string): string {
    const lower = sourceKey.toLowerCase();
    const dot = lower.lastIndexOf(".");
    return dot >= 0 ? lower.slice(dot + 1) : "";
}

/** Did an upload fail because somebody else finished a bake of the source as it is now, in the meantime?
 * That one is then as good: the page reads it. The worker's own uploads name the status in their message
 * (`syncArtefactUpload`). */
export async function currentBakeStored(scope: ScopeUrl, sourceKey: string, err: unknown): Promise<boolean> {
    if (!isNotYours(err) && !/artefact upload 409\b/.test(String(err))) return false;
    return (await lookupStoredDerived(scope, sourceKey, "fea_artefacts"))?.valid === true;
}

/**
 * Bake a FEA result file (.rmed/.med/.sif/.sin/.sqlite) or a FEM input deck
 * (.inp/.fem, mesh only) into the streaming-viewer
 * artefact tree entirely in the browser, then upload the tree (as a zip)
 * to ``/fea/artefacts``. The existing streaming FEA reader then consumes
 * ``_derived/<source>.fea/`` unchanged — the WASM counterpart of
 * ``viewerApi.feaManifest`` (the server worker bake). Records a
 * metrics-rich audit row like the GLB path.
 */
export async function convertViaPyodideFeaBake(
    scope: ScopeUrl,
    sourceKey: string,
    opts?: {
        auditRunId?: string | null;
        execution?: ExecutionAuditInfo;
        /** Mesh first: each PRELIMINARY manifest the bake uploads (the model, then a
         * field at a time), as the worker bake's manifest poll hands them on. Called
         * in order, one at a time; the final manifest is not passed (the caller reads
         * it from storage once this resolves). A failing call is logged, not fatal. */
        onPartial?: (manifest: FeaManifest) => void | Promise<void>;
    },
): Promise<void> {
    if (!isWasmFeaSource(sourceKey)) {
        throw new Error(`pyodide FEA bake does not support source: ${sourceKey}`);
    }
    const ext = feaExt(sourceKey);
    const storeKey = `${sourceKey}::fea`;
    const store = useConversionStore.getState();
    const startedAt = Date.now();
    const job: ConversionJob = {
        sourceKey: storeKey,
        jobId: "pyodide",
        derivedKey: "",
        status: "running",
        progress: BROWSER_BANDS.fetch,
        stage: `fetching source${BROWSER_HINT}`,
        error: null,
        startedAt,
    };
    store.setJob(storeKey, job);
    const kill = registerBrowserJob({storeKey});
    const signal = kill.signal;
    const progress = browserJobProgress(storeKey, job);
    const onLog = (msg: string) => progress.setupLog(msg);
    const onProgress = (stage: string, fraction: number) => progress.convert(stage, fraction);

    let auditJobId: string | null = null;
    try {
        auditJobId = await viewerApi.auditLocalCreate(scope, {
            key: sourceKey,
            target_format: "fea_artefacts",
            audit_run_id: opts?.auditRunId ?? null,
            image_tag: WASM_IMAGE_TAG,
            execution: opts?.execution,
        });
    } catch {
        /* proceed without an audit row */
    }

    const finishAudit = async (
        body: Parameters<typeof viewerApi.auditLocalUpdate>[2],
    ) => {
        if (!auditJobId) return;
        try {
            await viewerApi.auditLocalUpdate(scope, auditJobId, body);
        } catch {
            /* best-effort */
        }
    };

    const cleanSrc = sourceKey.replace(/^\/+|\/+$/g, "");
    const manifestKey = `_derived/${cleanSrc}.fea/fea.manifest.json`;
    try {
        // Stream a .sin bake from a presigned Range URL so a multi-GB deck
        // never has to be staged in wasm memory (the source can exceed the
        // wasm32 ceiling outright). Falls back to the buffered getBlob path
        // when presign is unavailable (local-disk backends 503). Other FEA
        // sources (.rmed/.med/.sif) stay buffered for now.
        const sourceEtag = await sourceVersion(scope, sourceKey, "fea_artefacts");
        let downloadUrl: StreamedSource | null = null;
        if (ext === "sin") {
            try {
                downloadUrl = await streamedSource(scope, sourceKey);
            } catch {
                downloadUrl = null;
            }
        }

        const partials = opts?.onPartial ? preliminaryManifestFeed(opts.onPartial) : null;
        let readBytes: number;
        let writeBytes: number;
        if (downloadUrl || ext === "sin") {
            // Ship each baked artefact straight to the server as it lands (per-file
            // POST), then free it, so the output tree (or a zip of it) is never held
            // whole in wasm memory -- and every manifest the bake uploads reaches the
            // page as it lands: the model draws long before the bake ends. With a
            // presigned URL the source is range-streamed too (fully bounded);
            // without one (local-disk backends) it is buffered.
            const target = viewerApi.feaArtefactUploadTarget(scope, sourceKey, sourceEtag);
            let sourceBuf: ArrayBuffer | undefined;
            let sourceIndex: SourceIndexRef | null = null;
            if (downloadUrl) {
                progress.stage(`preparing browser runtime for the FEA bake (streamed)${BROWSER_HINT}`, BROWSER_BANDS.setup[0]);
                readBytes = downloadUrl.size; // source size; only a fraction is actually fetched
                // The source's record index, where the "fea_index" policy has the server keep (or
                // write) it: the bake then downloads only the ranges it reads.
                sourceIndex = await resolveSourceIndex(
                    sourceIndexDeps(scope, sourceKey, (stage) => progress.stage(`${stage}${BROWSER_HINT}`, BROWSER_BANDS.setup[0])),
                );
            } else {
                sourceBuf = await abortable(viewerApi.getBlob(scope, sourceKey), signal);
                readBytes = sourceBuf.byteLength;
                progress.stage(`preparing browser runtime for the FEA bake${BROWSER_HINT}`, BROWSER_BANDS.setup[0]);
            }
            throwIfCancelled(signal);
            // Killed mid-bake: the worker ships nothing more (pyodide_worker.js killRequested). What it
            // shipped before is a PRELIMINARY tree, which the next open bakes again
            // (conversion/index.ts browserBakedManifest), never the final manifest.
            const summary = await convertViaPyodideFeaBakeStream(downloadUrl?.url ?? null, target.url, {
                signal,
                ext,
                size: downloadUrl?.size,
                bytes: sourceBuf,
                uploadHeaders: target.headers,
                srcKey: cleanSrc,
                onLog,
                onProgress,
                onManifest: partials?.push,
                // Kept open for the cases baked after it, and its pages kept in OPFS (streamed).
                session: true,
                cacheKey: downloadUrl ? cleanSrc : undefined,
                onSourceCache: logSourceCache(cleanSrc),
                ...(downloadUrl ? downloadUrl.renewal : {}),
                sourceIndex: sourceIndex ?? undefined,
            });
            await partials?.drain();
            writeBytes = summary.bytes;
            progress.dispose();
        } else {
            // Other FEA sources without presign: buffer the source, bake to a
            // zip, and upload the whole tree at once.
            const sourceBuf = await abortable(viewerApi.getBlob(scope, sourceKey), signal);
            readBytes = sourceBuf.byteLength;

            progress.stage(`preparing browser runtime for the FEA bake${BROWSER_HINT}`, BROWSER_BANDS.setup[0]);

            // The manifest records the source's key as its `src`, as the worker's bake does:
            // the case and envelope documents built from it in the browser carry it on.
            const zip = await convertViaPyodide("fea", sourceBuf, {
                ext,
                srcKey: cleanSrc,
                onLog,
                onProgress,
                signal,
            });
            // Killed as it finished: the tree is not uploaded.
            throwIfCancelled(signal);

            progress.stage(`uploading artefacts${BROWSER_HINT}`, BROWSER_BANDS.upload);
            progress.dispose();

            await viewerApi.uploadFeaArtefacts(scope, sourceKey, zip, sourceEtag);
            writeBytes = zip.byteLength;
        }

        store.setJob(storeKey, {
            ...currentJob(storeKey, job),
            progress: 1.0,
            stage: "done",
            status: "done",
            derivedKey: manifestKey,
        });

        await finishAudit({
            status: "done",
            duration_ms: Date.now() - startedAt,
            read_bytes: readBytes,
            write_bytes: writeBytes,
        });
    } catch (err) {
        progress.dispose();
        if (isUserCancel(err)) {
            await endCancelled(storeKey, finishAudit, startedAt);
            throw err;
        }
        if (await currentBakeStored(scope, sourceKey, err)) {
            store.setJob(storeKey, {...currentJob(storeKey, job), progress: 1.0, stage: "done", status: "done", derivedKey: manifestKey});
            await finishAudit({status: "done", duration_ms: Date.now() - startedAt});
            return;
        }
        const msg = err instanceof Error ? err.message : String(err);
        store.setJob(storeKey, {
            ...currentJob(storeKey, job),
            status: "error",
            stage: "error",
            error: msg,
        });
        await finishAudit({
            status: "error",
            duration_ms: Date.now() - startedAt,
            error: msg,
        });
        throw err;
    } finally {
        kill.done();
    }
}

/**
 * Bake ONE lazy case of a base bake in the browser: a stored result case the bake left
 * out (``combination_steps[].stored``), or a load combination that needs the raw records
 * (``needs_raw``). The source is range-streamed from a presigned URL (buffered where the
 * backend cannot presign), the case is baked from its records exactly as the server's
 * ``fea_case`` job bakes it, and its single-step blobs and ``fea.case.json`` -- last -- go
 * to the server's case cache under ``cases/<n>-<hash8>/`` (the upload route validates
 * them against the base manifest, and answers 409 to a case it already holds: the first
 * writer wins, and ``already_cached`` says so). The base manifest is never rewritten.
 * Records an audit row like the other browser jobs.
 */
export async function bakeFeaCaseInBrowser(
    scope: ScopeUrl,
    sourceKey: string,
    manifest: FeaManifest,
    caseN: number,
    opts?: {
        execution?: ExecutionAuditInfo;
        onProgress?: (stage: string, fraction: number) => void;
        onLog?: (msg: string) => void;
        /** Kill: the case bake stops (services/compute/browserJobs.ts). */
        signal?: AbortSignal;
    },
): Promise<FeaCaseBakeSummary> {
    if (!isWasmFeaSource(sourceKey) || feaExt(sourceKey) !== "sin") {
        throw new Error(`the browser bakes a lazy case from a .sin only, not ${sourceKey}`);
    }
    const startedAt = Date.now();
    let auditJobId: string | null = null;
    try {
        auditJobId = await viewerApi.auditLocalCreate(scope, {
            key: sourceKey,
            target_format: "fea_case",
            image_tag: WASM_IMAGE_TAG,
            execution: opts?.execution,
        });
    } catch {
        /* proceed without an audit row */
    }
    const finishAudit = async (body: Parameters<typeof viewerApi.auditLocalUpdate>[2]) => {
        if (!auditJobId) return;
        try {
            await viewerApi.auditLocalUpdate(scope, auditJobId, body);
        } catch {
            /* best-effort */
        }
    };
    try {
        let source: FeaBakeSource;
        let readBytes: number;
        let renewal: StreamedSource["renewal"] | null = null;
        try {
            const dl = await streamedSource(scope, sourceKey);
            source = {url: dl.url, size: dl.size};
            readBytes = dl.size;
            renewal = dl.renewal;
        } catch {
            const bytes = await viewerApi.getBlob(scope, sourceKey);
            readBytes = bytes.byteLength;
            source = {bytes};
        }
        // The base bake's source: the server combines a case with that base only.
        const target = viewerApi.feaArtefactUploadTarget(scope, sourceKey, manifest.source_etag ?? null);
        const clean = sourceKey.replace(/^\/+|\/+$/g, "");
        // The source's record index the base bake wrote beside its manifest: the SIN is
        // opened from it, and only this case's records are fetched (no scan of the file).
        const si = manifest.source_index;
        const index = si?.url
            ? {url: viewerApi.blobUrl(scope, `_derived/${clean}.fea/${si.url}`), size: si.bytes, headers: target.headers}
            : undefined;
        const summary = await convertViaPyodideFeaCase(source, target.url, JSON.stringify(manifest), caseN, {
            ext: "sin",
            uploadHeaders: target.headers,
            srcKey: clean,
            onProgress: opts?.onProgress,
            onLog: opts?.onLog,
            signal: opts?.signal,
            index,
            // From the reader the base bake (or the last case) kept open, the source's pages
            // from its OPFS copy: a case then costs its own decode.
            session: true,
            cacheKey: "url" in source ? clean : undefined,
            onSourceCache: logSourceCache(clean),
            ...(renewal ?? {}),
        });
        await finishAudit({
            status: "done",
            duration_ms: Date.now() - startedAt,
            read_bytes: readBytes,
            write_bytes: summary.bytes,
        });
        return summary;
    } catch (err) {
        await finishAudit({
            status: "error",
            duration_ms: Date.now() - startedAt,
            error: err instanceof Error ? err.message : String(err),
        });
        throw err;
    }
}

/** How long a streamed source's presigned URL is asked to live: a multi-GB result file over a
 *  slow link takes most of an hour to read, and 15 minutes (the default) is not enough. The
 *  worker renews it anyway when it nears its end, or is refused (pyodide_worker.js). */
export const STREAMED_SOURCE_URL_TTL_S = 4 * 3600;

/** A presigned, range-capable source URL for a streamed browser bake, and what the worker
 *  needs to renew it: the page's own renewal (a current login) for its async reads, the API
 *  request with this job's credentials for its synchronous ones. */
export interface StreamedSource {
    url: string;
    size: number;
    renewal: {
        etag: string | null;
        urlExpiresInSeconds: number;
        renewSourceUrl: () => Promise<{url: string; expiresInSeconds: number}>;
        urlRenewal: {url: string; body: Record<string, unknown>; headers: Record<string, string>};
    };
}

export async function streamedSource(scope: ScopeUrl, sourceKey: string): Promise<StreamedSource> {
    const ttl = STREAMED_SOURCE_URL_TTL_S;
    const dl = await viewerApi.requestDownloadUrl(scope, sourceKey, {expiresInSeconds: ttl});
    return {
        url: dl.url,
        size: dl.size,
        renewal: {
            etag: dl.etag ?? null,
            urlExpiresInSeconds: dl.expires_in_seconds,
            renewSourceUrl: async () => {
                const fresh = await viewerApi.requestDownloadUrl(scope, sourceKey, {expiresInSeconds: ttl});
                return {url: fresh.url, expiresInSeconds: fresh.expires_in_seconds};
            },
            urlRenewal: viewerApi.downloadUrlRenewal(scope, sourceKey, ttl),
        },
    };
}

/** What resolveSourceIndex asks of the server, for ``sourceKey``. */
function sourceIndexDeps(scope: ScopeUrl, sourceKey: string, onProgress?: (stage: string) => void): SourceIndexDeps {
    return {
        ask: (runOnWorker) => viewerApi.feaSourceIndex(scope, sourceKey, {runOnWorker}),
        jobStatus: async (jobId) => {
            const s = await viewerApi.convertStatus(jobId);
            return {status: String(s.status), error: s.error ?? null, stage: s.stage ?? null};
        },
        read: (key) => ({url: viewerApi.blobUrl(scope, key), headers: viewerApi.feaArtefactUploadTarget(scope, sourceKey, null).headers}),
        plan: () => sourceIndexPlan(sourceKey),
        sleep: (ms) => new Promise((r) => setTimeout(r, ms)),
        now: () => Date.now(),
        onProgress,
    };
}

/** Where a browser bake read its source from (the network, or the source's OPFS copy). */
function logSourceCache(sourceKey: string) {
    return (s: {networkBytes: number; cacheBytes: number; filledBytes: number; fillMs: number}) =>
        console.info(
            `[fea] ${sourceKey}: ${(s.networkBytes / 1e6).toFixed(0)} MB from the network, ` +
                `${(s.cacheBytes / 1e6).toFixed(0)} MB from its OPFS copy` +
                (s.filledBytes ? ` (${(s.filledBytes / 1e6).toFixed(0)} MB downloaded into it first, in ${(s.fillMs / 1000).toFixed(1)}s)` : ""),
        );
}
