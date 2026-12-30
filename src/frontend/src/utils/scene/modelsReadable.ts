// Whether models that are open could be loaded again: asked before they are taken off the screen to be loaded into
// another viewport. Each is asked for where a load would read it, and not downloaded. No three.js.
import type {LoadModelSource} from "@/components/viewer/sceneHelpers/loadModel";
import {readStoredModel} from "@/utils/scene/storedBlob";

/** A model that has not answered for this long can't be read. */
export const READ_CHECK_MS = 15_000;
const AT_ONCE = 8;

type Readable = Pick<LoadModelSource, "bytes" | "published">;

/** Ask for `url` and end the answer at its headers. Throws when it is refused. */
async function ask(url: string, headers: Record<string, string> | undefined, signal: AbortSignal): Promise<true> {
    const answer = await fetch(url, {headers, signal});
    void answer.body?.cancel().catch(() => undefined);
    if (!answer.ok) throw new Error(`${answer.status} ${answer.statusText}`);
    return true;
}

async function answers({bytes, published}: Readable, signal: AbortSignal): Promise<boolean> {
    // An address may have been good for one use.
    if (bytes.from === "url") return await ask(bytes.url, bytes.headers, signal);
    if (bytes.from === "bytes") return true;
    const read = await readStoredModel(
        {scope: bytes.scope, key: bytes.glbKey, published},
        async (from) => ("url" in from && from.transport !== "prefetched" ? await ask(from.url, from.headers, signal) : true),
        {stopped: () => signal.aborted},
    );
    return read === true;
}

/** Whether every one of `sources` can be read again. Several are asked for at a time; the first that can't is the
 *  answer. */
export async function modelsReadableAgain(sources: readonly Readable[]): Promise<boolean> {
    const waiting = sources.filter((s) => s.bytes.from !== "bytes");
    const running = new Set<AbortController>();
    let all = true;
    const check = async (source: Readable) => {
        const own = new AbortController();
        const timer = setTimeout(() => own.abort(), READ_CHECK_MS);
        const ended = new Promise<false>((done) => own.signal.addEventListener("abort", () => done(false)));
        running.add(own);
        const ok = await Promise.race([answers(source, own.signal).catch(() => false), ended]);
        clearTimeout(timer);
        running.delete(own);
        if (ok) return;
        all = false;
        running.forEach((other) => other.abort());
    };
    const next = async () => {
        while (all && waiting.length) await check(waiting.shift()!);
    };
    await Promise.all(Array.from({length: AT_ONCE}, next));
    return all;
}
