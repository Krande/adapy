// Is the object store reachable directly from this browser?
//
// A stored model loads from a presigned object-store URL first and falls back
// to the authed server relay when that load fails. But an unreachable store
// host (it resolves to an address this network can't route to, or a firewall
// silently drops the connection) doesn't make the load fail: the fetch hangs
// until the browser's connect timeout, which can take minutes, and then every
// following load in the session hangs the same way before falling back.
//
// So the first presigned load of a session is preceded by a short probe: a GET
// of the presigned URL, cancelled as soon as the headers arrive. Any HTTP
// response means the store answers (a 4xx still goes down the normal
// load-then-fallback path); a network error or timeout marks it unreachable
// and loads go straight to the relay. The verdict is cached for the session,
// and an "unreachable" verdict is re-checked after a while so a network change
// is picked up without a reload.
//
// A model does not wait those seconds out (`directStoreState`): the relay can
// serve it at once, so a load gives the probe PROBE_GRACE_MS and then goes to
// the relay, while the probe runs on and decides for the loads after it. The
// re-check of an "unreachable" verdict holds up no load at all.

export const PROBE_TIMEOUT_MS = 5_000;
/** How long loads wait for a verdict, counted from the start of the probe. A
 *  store that answers does so within a few round trips. */
export const PROBE_GRACE_MS = 500;
export const UNREACHABLE_RECHECK_MS = 5 * 60_000;

export interface ProbeDeps {
    fetchImpl?: typeof fetch;
    now?: () => number;
    timeoutMs?: number;
    graceMs?: number;
}

/** "pending": no verdict within the grace; the probe is still running. */
export type DirectStoreState = "reachable" | "unreachable" | "pending";

interface Verdict {
    reachable: boolean;
    at: number;
}

let verdict: Verdict | null = null;
let inflight: Promise<boolean> | null = null;
let probeStartedAt = 0;

/** Whether presigned URLs can be fetched directly. Probes with `url` at most
 *  once per session (concurrent callers share the probe); an unreachable
 *  verdict expires after UNREACHABLE_RECHECK_MS. */
export async function directStoreReachable(url: string, deps: ProbeDeps = {}): Promise<boolean> {
    const now = deps.now ?? Date.now;
    if (verdict && (verdict.reachable || now() - verdict.at < UNREACHABLE_RECHECK_MS)) {
        return verdict.reachable;
    }
    if (!inflight) {
        probeStartedAt = now();
        inflight = probe(url, deps).then((reachable) => {
            verdict = {reachable, at: now()};
            inflight = null;
            return reachable;
        });
    }
    return inflight;
}

/** Whether a load may read `url` directly, answered within PROBE_GRACE_MS of the
 *  probe's start -- at once when the store was unreachable last time, whose
 *  re-check (when due) runs beside the load. */
export async function directStoreState(url: string, deps: ProbeDeps = {}): Promise<DirectStoreState> {
    const wasUnreachable = verdict?.reachable === false;
    const answer = directStoreReachable(url, deps);
    if (wasUnreachable) return "unreachable";
    if (!inflight) return (await answer) ? "reachable" : "unreachable";
    const left = (deps.graceMs ?? PROBE_GRACE_MS) - ((deps.now ?? Date.now)() - probeStartedAt);
    if (left <= 0) return "pending";
    let timer: ReturnType<typeof setTimeout> | undefined;
    const grace = new Promise<DirectStoreState>((resolve) => {
        timer = setTimeout(() => resolve("pending"), left);
    });
    const verdictNow = answer.then((ok): DirectStoreState => (ok ? "reachable" : "unreachable"));
    return await Promise.race([verdictNow, grace]).finally(() => clearTimeout(timer));
}

/** The store did not answer lately and its re-check is not due: a link to it is
 *  not worth asking for. */
export function directStoreKnownUnreachable(now: () => number = Date.now): boolean {
    return verdict?.reachable === false && now() - verdict.at < UNREACHABLE_RECHECK_MS;
}

async function probe(url: string, deps: ProbeDeps): Promise<boolean> {
    const fetchImpl = deps.fetchImpl ?? fetch;
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), deps.timeoutMs ?? PROBE_TIMEOUT_MS);
    try {
        const res = await fetchImpl(url, {signal: controller.signal, cache: "no-store"});
        // Only the headers were needed; don't download the model twice.
        res.body?.cancel().catch(() => {});
        return true;
    } catch {
        return false;
    } finally {
        clearTimeout(timer);
    }
}

/** Forget the cached verdict (tests). */
export function resetDirectStoreProbe(): void {
    verdict = null;
    inflight = null;
    probeStartedAt = 0;
}
