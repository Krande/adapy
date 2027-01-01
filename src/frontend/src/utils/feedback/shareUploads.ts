// What becomes of the models shared with a report once it is sent: the uploads of files from disk and the
// server's own copying. Outside the panel, so closing it breaks nothing off; leaving the page asks first
// while a file is on its way. The report is there whatever happens here.

import {create} from "zustand";

import {ApiError, detailText} from "@/services/api/client";
import {feedbackApi, shareFileUrl, type ShareAnswer, type SharedFile} from "@/services/api/feedback";
import {putWithProgress} from "@/services/api/upload";

import {reasonInWords} from "./shareWords";

/** One wanted model: its place in the body's list, and the file when it comes from disk. */
export interface ShareStart {
    model: number;
    name: string;
    file: File | null;
}

export interface ShareJob {
    report: string;
    /** The server's id of the shared file; null when it took none. */
    id: string | null;
    name: string;
    /** `waiting`: its turn comes; `broken`: the upload failed or was stopped, and can be made again. */
    state: "copying" | "waiting" | "uploading" | "shared" | "failed" | "broken";
    /** Why it isn't shared, as a sentence. */
    why: string | null;
    sent: number;
    file: File | null;
    /** The object store's link, while it works; else the file goes through this server. */
    direct: {url: string; until: number} | null;
}

/** How often the server is asked about a copy under way: soon at first, then less. */
const POLL_MS = [1000, 2000, 3000, 5000, 10_000];
const pause = (i: number) => POLL_MS[Math.min(i, POLL_MS.length - 1)];
const POLLS_MAX = 360;

export const useShareJobs = create<{jobs: readonly ShareJob[]}>()(() => ({jobs: []}));

const same = (a: ShareJob, b: Pick<ShareJob, "report" | "id" | "name">) => a.report === b.report && a.id === b.id && a.name === b.name;
const current = (job: ShareJob) => useShareJobs.getState().jobs.find((j) => same(j, job));

function update(job: ShareJob, patch: Partial<ShareJob>): void {
    const before = current(job);
    if (!before) return;
    useShareJobs.setState((s) => ({jobs: s.jobs.map((j) => (same(j, job) ? {...j, ...patch} : j))}));
    const lost = (state: ShareJob["state"]) => state === "failed" || state === "broken";
    if (patch.state && lost(patch.state) && !lost(before.state)) tell({...before, ...patch});
}

// ── Said where the user is ──

const watched: string[] = [];
/** The page shows `report`'s jobs until the returned stop is called; otherwise a failure is said in a notice.
 *  Whether the server still waits for the ones that broke off is asked again. */
export function watchShareJobs(report: string): () => void {
    watched.push(report);
    for (const job of useShareJobs.getState().jobs) if (job.report === report && job.state === "broken") void recheck(job);
    return () => void watched.splice(watched.indexOf(report), 1);
}

function tell(job: ShareJob): void {
    if (watched.includes(job.report)) return;
    const again = job.state === "broken" ? " Try again in Feedback, under My feedback." : "";
    void import("@/state/noticeToast").then(({showNotice}) => showNotice(`${job.name} isn't shared. ${job.why ?? ""}${again} The report was sent.`, {stay: true}));
}

// ── Leaving the page ──

const onLeave = (e: BeforeUnloadEvent) => {
    e.preventDefault();
    // (for browsers that ask only when this is set)
    e.returnValue = "";
};
const onItsWay = (j: ShareJob) => j.state === "waiting" || j.state === "uploading";
useShareJobs.subscribe((s, prev) => {
    if (typeof window === "undefined") return;
    const [now, before] = [s.jobs.some(onItsWay), prev.jobs.some(onItsWay)];
    if (now && !before) window.addEventListener("beforeunload", onLeave);
    if (!now && before) window.removeEventListener("beforeunload", onLeave);
});

// ── The work ──

let stops = new Map<string, AbortController>();
const keyOf = (job: ShareJob) => `${job.report}/${job.id}`;
const sleep = (ms: number) => new Promise<void>((r) => setTimeout(r, ms));

/** What the server says of the file: shared, given up, or still on its way. */
function settle(job: ShareJob, f: FileState): void {
    if (f.state === "shared") update(job, {state: "shared", why: null, file: null});
    else if (f.state === "failed") update(job, {state: "failed", why: job.file && f.reason === "not_a_file" ? "The file is empty." : reasonInWords(f.reason), file: null});
    else if (f.state === "copying") {
        update(job, {state: "copying", why: null});
        void follow(job);
    } else update(job, {state: "broken", why: NOT_THROUGH, direct: null});
}
const NOT_THROUGH = "The upload did not get through.";

type FileState = Pick<SharedFile, "state" | "reason">;

/** The state the server has of it now. */
async function ask(job: ShareJob): Promise<FileState> {
    const share = await feedbackApi.share(job.report);
    if (share.ended_at) return {state: "failed", reason: "ended"};
    return share.files.find((x) => x.id === job.id) ?? {state: "failed", reason: null};
}

/** A job that was cancelled, or broke off and is shown again: the server may have had all of it, or have
 *  stopped waiting for it since. Meanwhile it can be tried again. */
async function recheck(broken: ShareJob): Promise<void> {
    for (let i = 0; i < POLLS_MAX; i++) {
        const f = await ask(broken).catch(() => null);
        // (tried again in the meantime, or taken off the list)
        if (!f || f.state === "uploading" || current(broken) !== broken) return;
        if (f.state !== "copying") return settle(broken, f);
        await sleep(pause(i));
    }
}

/** What the server says of the file in the body of a refusal, or null when it says nothing of it. */
function saidOfFile(err: unknown): FileState | null {
    if (!(err instanceof ApiError) || !err.detail) return null;
    try {
        const {state, reason} = JSON.parse(err.detail) as Partial<SharedFile>;
        return state && ["copying", "uploading", "shared", "failed"].includes(state) ? {state, reason: reason ?? null} : null;
    } catch {
        return null; // (a proxy's page)
    }
}

/** Ask until the server has settled the file, or waits for it (again): it is "copying" while a stream runs, and
 *  for a while after one broke off. */
async function follow(job: ShareJob): Promise<void> {
    for (let i = 0; i < POLLS_MAX; i++) {
        await sleep(pause(i));
        if (current(job)?.state !== "copying") return;
        try {
            const f = await ask(job);
            if (f.state !== "copying") return settle(job, f);
        } catch (err) {
            // No answer now: asked again. That there is no such thing stays so.
            if (err instanceof ApiError && err.status === 404) return settle(job, {state: "failed", reason: null});
        }
    }
    if (current(job)?.state === "copying" && job.file) settle(job, {state: "uploading", reason: null});
}

async function upload(job: ShareJob): Promise<void> {
    const {file, id, direct} = job;
    if (!file || !id) return;
    const stop = new AbortController();
    stops.set(keyOf(job), stop);
    update(job, {state: "uploading", why: null, sent: 0});
    const onProgress = (sent: number) => update(job, {sent: Math.min(sent, file.size)});
    try {
        if (direct && Date.now() < direct.until) {
            let sent = false;
            try {
                await putWithProgress(direct.url, file, {signedIn: false, onProgress, signal: stop.signal});
                sent = true;
                return settle(job, await feedbackApi.completeShared(job.report, id));
            } catch (err) {
                const notArrived = err instanceof ApiError && err.status === 409 && !saidOfFile(err);
                if (stop.signal.aborted || (sent && !notArrived)) throw err;
                // The store can't be reached from here, or has nothing: the same bytes go through this server.
                console.warn("[shareUploads] the upload by link failed; sending the file through the server", err);
                update(job, {direct: null, sent: 0});
            }
        }
        const answer = await putWithProgress(shareFileUrl(job.report, id), file, {signedIn: true, onProgress, signal: stop.signal});
        settle(job, JSON.parse(answer) as SharedFile);
    } catch (err) {
        await failed(job, err, stop.signal.aborted);
    } finally {
        if (stops.get(keyOf(job)) === stop) stops.delete(keyOf(job));
    }
}

async function failed(job: ShareJob, err: unknown, stopped: boolean): Promise<void> {
    if (stopped) {
        update(job, {state: "broken", why: "You cancelled the upload."});
        const now = current(job);
        return void (now && recheck(now));
    }
    const status = err instanceof ApiError ? err.status : null;
    let f = saidOfFile(err);
    // A sharing that is over takes nothing, whatever became of the file.
    if (status === 410) f = {state: "failed", reason: "ended"};
    else if (!f && status === 413) f = {state: "failed", reason: "too_large"};
    else if (!f && status === 404) f = {state: "failed", reason: null};
    // (the connection broke: it can be sent again)
    else if (!f && status === 400) f = {state: "uploading", reason: null};
    // Over, under way, or still waited for. No answer: asked until there is one.
    f ??= await ask(job).catch((): FileState => ({state: "copying", reason: null}));
    if (f.state !== "uploading") return settle(job, f);
    const said = err instanceof ApiError && err.status >= 500 ? detailText(err.detail ?? "") : "";
    if (said) console.warn("[shareUploads] the server refused the upload:", said);
    // (the next try goes through this server: the link got nowhere)
    update(job, {state: "broken", why: status ? "The server could not take the upload." : NOT_THROUGH, direct: null});
}

let line: Promise<void> = Promise.resolve();
/** One upload after another: each has the whole connection, and shows a progress that means something. */
function enqueue(job: ShareJob): void {
    line = line.then(async () => {
        const now = current(job);
        if (now?.state === "waiting") await upload(now);
    });
}

/** Take up what the server answered to the report `report` that wanted `start` shared. */
export function startSharing(report: string, start: readonly ShareStart[], answers: readonly ShareAnswer[]): void {
    const now = Date.now();
    const jobs = start.map(({model, name, file}): ShareJob => {
        const a = answers.find((x) => x.model === model);
        const common = {report, id: a?.id ?? null, name, sent: 0, direct: null};
        if (a?.state === "copying") return {...common, state: "copying", why: null, file: null};
        if (a?.state !== "uploading" || !a.upload || !file) return {...common, state: "failed", why: reasonInWords(a?.reason), file: null};
        const {via, url, expires_in} = a.upload;
        // (a minute less than it works: the upload has to have begun by then)
        const direct = via === "direct" ? {url, until: now + (expires_in - 60) * 1000} : null;
        return {...common, state: "waiting", why: null, file, direct};
    });
    useShareJobs.setState((s) => ({jobs: [...s.jobs, ...jobs]}));
    for (const job of jobs) {
        if (job.state === "waiting") enqueue(job);
        else if (job.state === "copying") void follow(job);
        else if (job.state === "failed") tell(job);
    }
}

/** By what the server last said, not by a clock: how long it waits depends on when the last bytes came. */
export const canRetry = (job: ShareJob): boolean => job.state === "broken" && !!job.file;

export function retryUpload(job: ShareJob): void {
    if (!canRetry(job)) return;
    update(job, {state: "waiting", why: null, sent: 0});
    enqueue(job);
}

export function cancelUpload(job: ShareJob): void {
    const stop = stops.get(keyOf(job));
    if (stop) stop.abort();
    else if (current(job)?.state === "waiting") update(job, {state: "broken", why: "You cancelled the upload."});
}

/** The sharing of `report` was stopped: nothing of it goes on here. */
export function dropShareJobs(report: string): void {
    const gone = useShareJobs.getState().jobs.filter((j) => j.report === report);
    // (out of the list first: a stopped upload has nobody left to tell)
    useShareJobs.setState((s) => ({jobs: s.jobs.filter((j) => j.report !== report)}));
    for (const job of gone) stops.get(keyOf(job))?.abort();
}

/** For tests: a page just opened. */
export function resetShareJobs(): void {
    for (const stop of stops.values()) stop.abort();
    stops = new Map();
    line = Promise.resolve();
    useShareJobs.setState({jobs: []});
}
