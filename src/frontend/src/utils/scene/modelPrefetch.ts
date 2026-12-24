// A model's bytes, downloaded AHEAD of its turn in the scene.
//
// A bulk load puts its models into the scene one at a time (several parsed at once held the main
// thread for all of them together), and each model's download used to start only when its turn
// came: the network sat idle while a model was parsed, and the parser sat idle while the next one
// was downloaded. The bulk load now downloads the models it has prepared while the one before them
// goes in (bulkLoad.ts `prepareWindow` bounds how many), and the loaders ask here first.
//
// KEYED BY URL, TAKEN ONCE. The loaders are still handed the model's URL, so everything that reads
// it -- the load journal a switch of viewport replays, the sidecar fetcher, the load metrics -- is
// as it was; only where the bytes come from changes. A download that failed is not an error here:
// the loader finds nothing (or a rejected promise) and fetches the URL itself, so the failure is
// reported by the path that always reported it.
//
// No three.js and no stores: the three.js loader, the three.js-free viewport and the Sources tab
// all import it.

const pending = new Map<string, Promise<ArrayBuffer>>();

type Fetch = (url: string, init?: RequestInit) => Promise<Response>;

/** Start downloading `url` for a load that is about to ask for it. Resolves when the bytes are here
 *  or the download failed -- never rejects, so a caller can wait for "ready to load" either way. A
 *  URL already being downloaded is not downloaded twice. */
export function prefetchModel(
    url: string,
    opts: {
        headers?: Record<string, string>;
        signal?: AbortSignal;
        fetch?: Fetch;
        /** How the bytes are got, for a stored model whose `url` only names it (storedBlob.ts
         *  `downloadStoredModel`: by a link first). Absent, `url` is fetched. */
        download?: () => Promise<ArrayBuffer>;
    } = {},
): Promise<void> {
    let bytes = pending.get(url);
    if (!bytes) {
        const doFetch = opts.fetch ?? ((u: string, init?: RequestInit) => fetch(u, init));
        const headers = opts.headers && Object.keys(opts.headers).length ? opts.headers : undefined;
        const {download} = opts;
        bytes = (async () => {
            if (download) return await download();
            const response = await doFetch(url, {...(headers ? {headers} : {}), ...(opts.signal ? {signal: opts.signal} : {})});
            if (!response.ok) throw new Error(`prefetch of ${url} failed: ${response.status} ${response.statusText}`);
            return await response.arrayBuffer();
        })();
        pending.set(url, bytes);
        // A failed download is forgotten at once, so the loader fetches the URL itself.
        bytes.catch(() => {
            if (pending.get(url) === bytes) pending.delete(url);
        });
    }
    return bytes.then(
        () => undefined,
        () => undefined,
    );
}

/** The bytes downloaded ahead for `url`, handed over ONCE: null when there are none (never asked
 *  for, already taken, or the download failed -- the caller then fetches the URL itself). */
export async function takePrefetchedModel(url: string): Promise<ArrayBuffer | null> {
    const bytes = pending.get(url);
    if (!bytes) return null;
    pending.delete(url);
    try {
        return await bytes;
    } catch {
        return null;
    }
}

/** The bytes downloaded ahead for `url`, LEFT where they are for the load to take: for work done
 *  on them ahead of the load too (viewport/native/glbPrepare.ts). Null as `takePrefetchedModel`. */
export async function peekPrefetchedModel(url: string): Promise<ArrayBuffer | null> {
    try {
        return (await pending.get(url)) ?? null;
    } catch {
        return null;
    }
}

/** Forget what was downloaded ahead for `urls` and never loaded (a bulk load cancelled part-way):
 *  the bytes are otherwise held for as long as the page lives. */
export function dropPrefetchedModels(urls: Iterable<string>): void {
    for (const url of urls) pending.delete(url);
}

/** How many downloads are held or under way. For tests. */
export function prefetchedModelCount(): number {
    return pending.size;
}
