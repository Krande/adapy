// A procedural model compiled in the browser, stored on the server in the background.
//
// The server keeps ONE stored compile per model and variant (`_procedural/<id>/compiled.glb`)
// that every compile overwrites, and that whatever needs "the compiled model" after the
// fact reads: the model listing, a reload, another user, a later server step. A build made
// in the browser used to stay in the browser, so after a browser-first compile none of those
// found anything. Now it stores itself there the way a browser file conversion stores its
// GLB (./derivedCache.ts): after the model is shown, never blocking the view, retried on a
// network or server failure, and given up quietly (one log line) where this user may not
// write or where a newer compile has been stored meanwhile.
//
// The compile asks for a TICKET when it starts (`compiledTicket`): the server's hash of the
// doc being compiled, the revision it is based on and the server-clock time it was asked
// for. The upload hands that back, so the server orders it against every other compile of
// the model and refuses (409) one that would overwrite a newer one.

import type {ProceduralCompiledTicket} from "@/services/api/procedural";
import {putWithRetry} from "./derivedCache";

/** What this module asks of the server: the procedural capability (a fake in tests). */
export interface CompiledStoreApi {
    storeCompiled(
        scope: string,
        modelId: string,
        bytes: Uint8Array,
        ticket: ProceduralCompiledTicket,
    ): Promise<{key: string; current: boolean}>;
}

export interface CompiledUploadDeps {
    api: CompiledStoreApi;
    sleep: (ms: number) => Promise<void>;
    log: (msg: string) => void;
}

export interface CompiledUpload {
    scope: string;
    modelId: string;
    /** Name for the log line. */
    label: string;
    bytes: Uint8Array;
    /** The ticket asked for when the compile started; null when there is none (no server, or
     * the ask failed): then nothing is uploaded. */
    ticket: Promise<ProceduralCompiledTicket | null> | ProceduralCompiledTicket | null;
    attempts?: number;
}

export type CompiledUploadOutcome =
    | {outcome: "uploaded"; key: string}
    | {outcome: "skipped" | "failed" | "no-ticket"; key: null};

/** Statuses a retry cannot change. 409: the model moved on, or a newer compile is stored. */
const GIVE_UP: Record<number, string> = {
    401: "not signed in",
    403: "no write access to this scope",
    404: "the model is gone",
    409: "a newer compile of the model is already stored",
    413: "too large for a direct upload",
    415: "the server did not take it as a GLB",
};

// One upload per model+variant at a time: a newer compile's upload waits for the older one to
// settle rather than racing it (the server would refuse the older one anyway, by its ticket).
const inFlight = new Map<string, Promise<CompiledUploadOutcome>>();

/**
 * Store a browser-built compile as the model's stored compile, in the background. Never throws:
 * resolves with what happened (logged once) and, when stored, the key it was stored under --
 * the same key a server compile of the model writes.
 */
export function scheduleCompiledUpload(
    job: CompiledUpload,
    deps: Partial<CompiledUploadDeps> & Pick<CompiledUploadDeps, "api">,
): Promise<CompiledUploadOutcome> {
    const d: CompiledUploadDeps = {
        sleep: (ms) => new Promise((r) => setTimeout(r, ms)),
        log: (msg) => console.info(msg),
        ...deps,
    };
    // This upload's own promise, read inside its body only after the first await (by then set).
    const self: {run: Promise<CompiledUploadOutcome> | null} = {run: null};
    self.run = (async (): Promise<CompiledUploadOutcome> => {
        let ticket: ProceduralCompiledTicket | null = null;
        try {
            ticket = await job.ticket;
        } catch {
            ticket = null;
        }
        if (!ticket) {
            d.log(`[compiled] ${job.label}: no compile ticket from the server; the browser build stays local`);
            return {outcome: "no-ticket", key: null};
        }
        const id = `${job.scope}::${ticket.key}`;
        const before = inFlight.get(id);
        const run = self.run;
        if (run) {
            inFlight.set(id, run);
            void run.finally(() => {
                if (inFlight.get(id) === run) inFlight.delete(id);
            });
        }
        if (before) await before.catch(() => undefined);
        const t = ticket;
        const r = await putWithRetry(() => d.api.storeCompiled(job.scope, job.modelId, job.bytes, t), {
            attempts: job.attempts,
            sleep: d.sleep,
            giveUp: GIVE_UP,
        });
        const label = `[compiled] ${job.label} -> ${t.key}`;
        if (r.outcome === "uploaded") {
            d.log(`${label}: stored on the server in the background${r.attempt > 1 ? ` (attempt ${r.attempt})` : ""}`);
            return {outcome: "uploaded", key: t.key};
        }
        d.log(
            r.outcome === "skipped"
                ? `${label}: not stored on the server (${r.why})`
                : `${label}: background upload failed after ${r.attempt} attempts (${r.why})`,
        );
        return {outcome: r.outcome, key: null};
    })();
    return self.run;
}
