// The server's store of derived products, as a browser conversion uses it.
//
// Before converting a file for viewing, ask the server whether it already holds the product
// (lookupStoredDerived): the copy whoever opened the file before stored, still the product of the
// source as it is now. After converting, store the product there for whoever opens it next
// (scheduleDerivedUpload) -- in the background, after the model is shown, so the view never waits
// on the upload: skipped when the server already holds a valid copy, retried on a network or
// server failure, and given up quietly (one log line) where this user may not write.
//
// The key is the one the next open looks up: the server derives it from (source, target), the
// same derived_key_for the worker writes through. The upload names the source revision the
// conversion read (`source_etag`); the server refuses a copy of a source that has changed since.

import {ApiError, isNotYours, type ScopeUrl, type TargetFormat} from "@/services/api/client";
import type {DerivedStatus} from "@/services/api/files";
import {viewerApi} from "@/services/viewerApi";
import {derivedShown, dropLocalDerived, keepLocalDerivedUnstored, putLocalDerived} from "./localDerived";

/** What the server can be asked for a stored copy of: a conversion's product, or an FEA bake. */
export type StoredTarget = TargetFormat | "fea_artefacts";

/** What this module asks of the server (viewerApi; a fake in tests). */
export interface DerivedStoreApi {
    derivedStatus(scope: ScopeUrl, sourceKey: string, target: StoredTarget): Promise<DerivedStatus>;
    putDerivedBlob(
        scope: ScopeUrl,
        sourceKey: string,
        target: TargetFormat,
        body: BodyInit,
        opts?: {sourceEtag?: string | null; warnings?: readonly string[]},
    ): Promise<string>;
}

export interface DerivedCacheDeps {
    api: DerivedStoreApi;
    sleep: (ms: number) => Promise<void>;
    log: (msg: string) => void;
}

const defaultDeps = (): DerivedCacheDeps => ({
    api: viewerApi,
    sleep: (ms) => new Promise((r) => setTimeout(r, ms)),
    log: (msg) => console.info(msg),
});

/** The derived key the server stores (source, target) under: `_derived/<source>.<target>`
 * (ada.comms.rest.converters.keys.derived_key_for, for a plain conversion). */
export function derivedKeyFor(sourceKey: string, target: TargetFormat): string {
    return `_derived/${sourceKey.replace(/^\/+|\/+$/g, "")}.${String(target).replace(/^\./, "").toLowerCase()}`;
}

export interface StoredDerived {
    key: string;
    /** The server holds a copy made from the source as it is now. */
    valid: boolean;
    /** The source revision a conversion made now reads: handed back with its upload. */
    sourceEtag: string | null;
    /** What the stored copy lacks of its source. */
    warnings?: string[];
}

/** The server's derived copy of (source, target), or null when it cannot say (an older server
 * without the lookup, a network failure): the caller converts, as it would on a miss. */
export async function lookupStoredDerived(
    scope: ScopeUrl,
    sourceKey: string,
    target: StoredTarget,
    deps: Partial<DerivedCacheDeps> = {},
): Promise<StoredDerived | null> {
    const {api, log} = {...defaultDeps(), ...deps};
    try {
        const s = await api.derivedStatus(scope, sourceKey, target);
        // Bytes this browser made and could not store may be of an earlier source.
        if (s.valid) dropLocalDerived(scope, s.key);
        return {key: s.key, valid: Boolean(s.valid), sourceEtag: s.source_etag ?? null, ...(s.valid && s.warnings?.length ? {warnings: s.warnings} : {})};
    } catch (err) {
        log(`[derived] ${sourceKey} -> ${target}: stored-copy lookup unavailable (${reason(err)}); converting`);
        return null;
    }
}

/** The version of the source a browser conversion is about to read, to name with its product: the
 * caller's, when it looked already. Asked BEFORE the source is read, so it is never newer than the
 * bytes. Null when the server cannot say; what is stored without one is not used again. */
export async function sourceVersion(
    scope: ScopeUrl,
    sourceKey: string,
    target: StoredTarget,
    known?: string | null,
): Promise<string | null> {
    return known ?? (await lookupStoredDerived(scope, sourceKey, target))?.sourceEtag ?? null;
}

export type UploadOutcome = "uploaded" | "present" | "skipped" | "failed";

export interface DerivedUpload {
    scope: ScopeUrl;
    sourceKey: string;
    target: TargetFormat;
    bytes: Uint8Array;
    /** The source revision the conversion read (lookupStoredDerived's `sourceEtag`). */
    sourceEtag?: string | null;
    /** What the product lacks of its source: told to whoever opens the stored copy. */
    warnings?: readonly string[];
}

export interface ScheduleOptions {
    /** Start the upload this long after scheduling even when no load has shown the model (a
     * conversion nobody views, e.g. auto-convert after an upload). */
    startAfterMs?: number;
    /** Attempts in all, a network or server failure retried after 2 s, 4 s, 8 s, ... */
    attempts?: number;
}

const START_AFTER_MS = 10_000;
const ATTEMPTS = 4;
const BACKOFF_MS = 2_000;

const inFlight = new Map<string, Promise<UploadOutcome>>();

/** Statuses a retry cannot change: who may write, what the server takes. */
const GIVE_UP: Record<number, string> = {
    401: "not signed in",
    403: "no write access to this scope",
    404: "the source is gone",
    409: "the source changed since it was converted, or a current copy is stored",
    413: "too large for a direct upload",
    415: "the server does not take this source",
};

export function reason(err: unknown): string {
    if (err instanceof ApiError) return `HTTP ${err.status}${err.detail ? `: ${err.detail}` : ""}`;
    return err instanceof Error ? err.message : String(err);
}

export function mib(n: number): string {
    return `${(n / (1024 * 1024)).toFixed(1)} MiB`;
}

export interface RetryOutcome {
    /** "uploaded"; "skipped": a status a retry cannot change (`giveUp`); "failed": out of attempts. */
    outcome: "uploaded" | "skipped" | "failed";
    /** 1-based attempt that settled it. */
    attempt: number;
    /** Why it was skipped or failed. */
    why: string;
}

/** The background-upload discipline every browser-made product shares: `put` retried on a network
 * or server failure after 2 s, 4 s, 8 s, ...; given up at once, quietly, on a status in `giveUp`
 * (no write access, refused as out of date, ...). Never throws. */
export async function putWithRetry(
    put: () => Promise<unknown>,
    opts: {attempts?: number; sleep: (ms: number) => Promise<void>; giveUp: Record<number, string>},
): Promise<RetryOutcome> {
    const attempts = Math.max(1, opts.attempts ?? ATTEMPTS);
    let last: unknown = null;
    for (let i = 0; i < attempts; i++) {
        if (i > 0) await opts.sleep(BACKOFF_MS * 2 ** (i - 1));
        try {
            await put();
            return {outcome: "uploaded", attempt: i + 1, why: ""};
        } catch (err) {
            last = err;
            const why = err instanceof ApiError ? opts.giveUp[err.status] : undefined;
            if (why) return {outcome: "skipped", attempt: i + 1, why};
        }
    }
    return {outcome: "failed", attempt: attempts, why: reason(last)};
}

/**
 * Store a browser conversion's product on the server in the background. The bytes are left for
 * the viewer first (localDerived.ts), so a storage load of the derived key shows them at once; the
 * upload starts once that load has shown the model (or after ``startAfterMs``). Never throws:
 * resolves with what happened, which is also logged, once.
 */
export function scheduleDerivedUpload(
    job: DerivedUpload,
    opts: ScheduleOptions = {},
    deps: Partial<DerivedCacheDeps> = {},
): Promise<UploadOutcome> {
    const key = derivedKeyFor(job.sourceKey, job.target);
    const id = `${job.scope}::${key}`;
    putLocalDerived(job.scope, key, job.bytes);
    const running = inFlight.get(id);
    // One upload per key at a time: a second conversion of the same source (two opens in quick
    // succession) waits for the first and then checks the server again before uploading its own.
    const run = (running ?? Promise.resolve<UploadOutcome>("skipped"))
        .catch(() => "failed" as const)
        .then(() => uploadWhenShown(job, key, opts, {...defaultDeps(), ...deps}));
    inFlight.set(id, run);
    void run.finally(() => {
        if (inFlight.get(id) === run) inFlight.delete(id);
    });
    return run;
}

/** How a browser pipeline hands its product to the server. */
export interface BackgroundStore {
    /** Opened for viewing: leave the product for the viewer and store it in the background
     * (scheduleDerivedUpload) instead of waiting for the upload. Off for an explicit
     * conversion, whose caller reads the stored product next. */
    background?: boolean;
    /** The source revision the conversion read (lookupStoredDerived). */
    sourceEtag?: string | null;
    /** What the product lacks of its source. */
    warnings?: readonly string[];
}

/** A browser pipeline's last step: the product's derived key, stored now (awaited) or in the
 * background (``opts.background``). */
export async function storeDerived(
    scope: ScopeUrl,
    sourceKey: string,
    target: TargetFormat,
    bytes: Uint8Array,
    opts?: BackgroundStore,
    deps: Partial<DerivedCacheDeps> = {},
): Promise<string> {
    if (opts?.background) {
        void scheduleDerivedUpload({scope, sourceKey, target, bytes, sourceEtag: opts.sourceEtag, warnings: opts.warnings}, {}, deps);
        return derivedKeyFor(sourceKey, target);
    }
    const {api, log} = {...defaultDeps(), ...deps};
    try {
        return await api.putDerivedBlob(scope, sourceKey, target, bytes as BodyInit, {
            sourceEtag: opts?.sourceEtag ?? null,
            ...(opts?.warnings?.length ? {warnings: opts.warnings} : {}),
        });
    } catch (err) {
        // Somebody else's copy, which is of the source as it is now: the caller reads that one.
        if (!isNotYours(err)) throw err;
        log(`[derived] ${sourceKey} -> ${target}: a current copy is stored already; using it`);
        return derivedKeyFor(sourceKey, target);
    }
}

async function uploadWhenShown(
    job: DerivedUpload,
    key: string,
    opts: ScheduleOptions,
    deps: DerivedCacheDeps,
): Promise<UploadOutcome> {
    const {api, sleep, log} = deps;
    const label = `[derived] ${job.sourceKey} -> ${key}`;
    await Promise.race([derivedShown(job.scope, key), sleep(opts.startAfterMs ?? START_AFTER_MS)]);

    // Someone else may have stored it meanwhile (another user opening the same file).
    try {
        const s = await api.derivedStatus(job.scope, job.sourceKey, job.target);
        if (s.valid) {
            dropLocalDerived(job.scope, key);
            log(`${label}: the server already holds a valid copy; not uploading`);
            return "present";
        }
    } catch {
        // No lookup (an older server): upload, as before the lookup existed.
    }

    const r = await putWithRetry(
        () =>
            api.putDerivedBlob(job.scope, job.sourceKey, job.target, job.bytes as BodyInit, {
                sourceEtag: job.sourceEtag ?? null,
                ...(job.warnings?.length ? {warnings: job.warnings} : {}),
            }),
        {attempts: opts.attempts, sleep, giveUp: GIVE_UP},
    );
    if (r.outcome === "uploaded") {
        dropLocalDerived(job.scope, key);
        log(`${label}: stored on the server in the background (${mib(job.bytes.byteLength)}${r.attempt > 1 ? `, attempt ${r.attempt}` : ""})`);
        return "uploaded";
    }
    keepLocalDerivedUnstored(job.scope, key);
    if (r.outcome === "skipped") {
        log(`${label}: not stored on the server (${r.why}); the next open converts again`);
        return "skipped";
    }
    log(`${label}: background upload failed after ${r.attempt} attempts (${r.why}); the next open converts again`);
    return "failed";
}
