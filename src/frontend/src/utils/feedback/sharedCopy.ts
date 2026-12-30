// Opening a copy a reporter shares with a report. The server records each opening, so this runs on a press
// only, and answers it with a scope and a key that read this one file for 12 hours. The copy is loaded under
// the file's own name and marked as one (`LoadModelSource.sharedCopy`): neither the address, the scene
// record, the history nor the storage browser learns of it.

import type {LoadModelSource} from "@/components/viewer/sceneHelpers/loadModel";
import {runtime} from "@/runtime/config";
import {ApiError} from "@/services/api/client";
import {feedbackApi, type OpenedCopy, type SharedFile} from "@/services/api/feedback";
import {viewerApi} from "@/services/viewerApi";
import {useConversionStore} from "@/state/conversionStore";
import {modelsReadableAgain} from "@/utils/scene/modelsReadable";

import {endedForAdmin} from "./shareWords";

/** A copy that can't be opened, for a reason with words of its own. */
class CopyProblem extends Error {}
/** The user stopped its conversion. */
class CopyStopped extends CopyProblem {}

const POLL_MS = 1000;
/** Questions in a row without an answer before the conversion is given up. */
const SILENCE_MAX = 30;
const sleep = (ms: number) => new Promise<void>((r) => setTimeout(r, ms));

/** The key of the copy's GLB, converted by the server when it isn't there yet. Only by the server: what a
 *  browser converts can't be stored beside a copy. */
async function convertedKey({scope, key, name}: OpenedCopy): Promise<string> {
    const there = await viewerApi.derivedStatus(scope, key, "glb");
    if (there.exists && there.valid) return there.key;
    if (!runtime.convertEnabled()) throw new CopyProblem(`The shared copy of ${name} needs a conversion, and this server doesn't convert files. Download it instead.`);
    const row = `shared copy::${name}`;
    const {setJob, clearJob} = useConversionStore.getState();
    const startedAt = Date.now();
    try {
        let job = await viewerApi.convert(scope, key, "glb");
        const derivedKey = job.derived_key;
        const jobId = job.job_id;
        for (let silent = 0; !(job.cached || job.status === "done"); ) {
            if (job.status === "error") throw new CopyProblem(`The shared copy of ${name} could not be converted. Download it instead.`);
            if (job.status === "cancelled") throw new CopyStopped(`The conversion of ${name} was stopped.`);
            if (!jobId) throw new Error("the server gave neither a conversion nor its result");
            // (under the file's name: the key is no name for anybody)
            setJob(row, {sourceKey: name, jobId, derivedKey: name, status: job.status, progress: job.progress, stage: job.stage, error: null, startedAt});
            await sleep(POLL_MS);
            try {
                job = await viewerApi.convertStatus(jobId);
                silent = 0;
            } catch (err) {
                // A refusal is the answer: the sharing may be over. Silence is asked again.
                if ((err instanceof ApiError && err.status < 500) || ++silent >= SILENCE_MAX) throw err;
            }
        }
        return job.derived_key || derivedKey;
    } catch (err) {
        if (err instanceof ApiError && err.status === 409) throw new CopyProblem(`The server has no room to convert the shared copy of ${name}. Download it instead.`);
        throw err;
    } finally {
        clearJob(row);
    }
}

/** Open `file` of report `id` and add it to the scene as `sourceName`. */
export async function loadSharedCopy(id: string, file: SharedFile, sourceName: string): Promise<void> {
    const opened = await feedbackApi.openShared(id, file.id, "view");
    const glbKey = opened.key.toLowerCase().endsWith(".glb") ? opened.key : await convertedKey(opened);
    const {loadModel} = await import("@/components/viewer/sceneHelpers/loadModel");
    await loadModel({
        sourceName,
        displayName: opened.name,
        bytes: {from: "storage", scope: opened.scope, glbKey},
        placement: "overlay",
        // (as published geometry: no sidecar to ask for, and a refusal is the answer)
        published: true,
        metrics: false,
        sharedCopy: true,
    });
}

/** Save `file` of report `id` under its own name. */
export async function downloadSharedCopy(id: string, file: SharedFile): Promise<void> {
    const {scope, key, name} = await feedbackApi.openShared(id, file.id, "download");
    await viewerApi.downloadBlobViaApi(scope, key, name);
}

/** Why a copy did not open, as a sentence: that its sharing is over, when it is. Asks without opening. */
export async function whyCopyFailed(id: string, name: string, err: unknown, what: "open" | "download" | "again" = "open"): Promise<string> {
    const share = await feedbackApi.share(id).catch(() => undefined);
    if (share ? !share.shared : err instanceof ApiError && err.status === 410) return endedForAdmin(share ?? null);
    if (err instanceof CopyProblem) return err.message;
    if (what === "again") return `The shared copy of ${name} could not be read again. Open it from the report once more.`;
    return what === "open" ? `The shared copy of ${name} could not be opened. Download it instead.` : `The shared copy of ${name} could not be downloaded. Try again.`;
}

/** Whether a copy did not open because the user stopped it; `why`: what `whyCopyFailed` says. (A conversion
 *  that ended with the sharing was not.) */
export const copyWasStopped = (err: unknown, why: string): boolean => err instanceof CopyStopped && why === err.message;

const reportOf = (scope: string): string | null => /^report:([^.]+)\./.exec(scope)?.[1] ?? null;
/** How long the server has to say whether a copy is still shared. */
const SHARE_ANSWER_MS = 5_000;

/** Why not every one of `copies`, which are on screen, could be loaded once more, or null when they could. The rest of
 *  a sentence that names none of them, as it goes into a text that is passed on. Opens nothing: the openings there
 *  are read the copies again. */
export async function whyCopiesUnreadable(copies: readonly LoadModelSource[]): Promise<string | null> {
    if (await modelsReadableAgain(copies)) return null;
    const reports = new Set(copies.map(({bytes}) => (bytes.from === "storage" ? reportOf(bytes.scope) : null)));
    const over = async (id: string | null) => {
        const share = id ? await Promise.race([feedbackApi.share(id).catch(() => null), sleep(SHARE_ANSWER_MS)]) : null;
        return !!share && !share.shared;
    };
    return (await Promise.all([...reports].map(over))).includes(true)
        ? "the sharing of a model with a report has ended"
        : "a shared copy can't be read again: open it from the report once more";
}

/** A copy that was on screen could not be read again for another viewport: said, and not tried again. */
export async function sayCopyLost(scope: string, name: string, err: unknown): Promise<void> {
    const id = reportOf(scope);
    if (!id) return;
    const why = await whyCopyFailed(id, name, err, "again");
    const {showNotice} = await import("@/state/noticeToast");
    showNotice(why, {stay: true});
}
