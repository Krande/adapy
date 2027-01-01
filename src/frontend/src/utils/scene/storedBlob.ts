// Reading a stored blob: the object store by a link first, the API server when that does not work.
//
// The one implementation of that order, for a model loaded into the scene (loadModel.ts) and for
// one downloaded ahead of its turn (modelPrefetch.ts). `read` is given a URL and the headers it
// needs, and must finish with the bytes: an error from it on the link sends the same read through
// the server, once.
//
// The fallback covers the READ as well as the link: a local store offers no links, a link can end
// or be refused by the store, and an object stored without the Content-Encoding metadata the
// browser needs arrives still compressed from the store but correctly through the server, which
// labels it. A store this browser cannot reach doesn't fail the read, it hangs it, so the link is
// only taken once the store has been seen to answer (directStoreProbe.ts).
//
// No three.js: the Sources tab's bulk load imports it.
import {capabilities} from "@/services/capabilities";
import type {PresignedDownload} from "@/services/capabilities/types";
import {localDerivedBytes} from "@/services/conversion/localDerived";
import {isGzipped} from "@/services/externalModelUpload";
import {directStoreKnownUnreachable, directStoreState} from "@/utils/scene/directStoreProbe";
import {peekPrefetchedModel} from "@/utils/scene/modelPrefetch";

/** Where one attempt reads from. */
export interface StoredBlobSource {
    transport: "presigned" | "relayed";
    url: string;
    /** The relay's authorization; a link carries its own. */
    headers?: Record<string, string>;
}

export interface ReadStoredBlobOptions {
    /** Why the read left the link for the server: "presign_failed", "store_unreachable",
     *  "store_pending" (no answer yet, not waited for) or "direct_load_failed". */
    onFallback?: (reason: string, detail?: unknown) => void;
    /** Asked before each attempt: true ends the read with undefined. May throw to end it with an error. */
    stopped?: () => boolean;
    /** The server refusing the link (401, 403, 404, 410) ends the read: the blob route is not asked as
     *  well. Off, the blob route is asked too, which serves some keys the store does not hold. */
    refusalIsFinal?: boolean;
}

/** The server's refusal of a link in the words a refused model load has always had, or null when
 *  `e` is no refusal (no links offered, a server fault, the network). */
function refusal(e: unknown): Error | null {
    const status = (e as {status?: unknown} | null)?.status;
    if (status !== 401 && status !== 403 && status !== 404 && status !== 410) return null;
    const message = e instanceof Error ? e.message : "";
    const said = message.indexOf(" failed: ");
    return new Error(`loading the model failed: ${said >= 0 ? message.slice(said + " failed: ".length) : status}`);
}

/** `read` the blob `key` of `scope`, by a link first and through the server when that fails. */
export async function readStoredBlob<T>(
    scope: string,
    key: string,
    read: (from: StoredBlobSource) => Promise<T>,
    {onFallback, stopped, refusalIsFinal}: ReadStoredBlobOptions = {},
): Promise<T | undefined> {
    const {files} = capabilities;
    let link: PresignedDownload | null = null;
    if (directStoreKnownUnreachable()) {
        onFallback?.("store_unreachable");
    } else {
        try {
            link = await files.requestDownloadUrl(scope, key);
        } catch (e) {
            const refused = refusalIsFinal ? refusal(e) : null;
            if (refused) throw refused;
            onFallback?.("presign_failed", e);
        }
    }
    if (link) {
        const store = await directStoreState(link.url);
        if (store !== "reachable") {
            onFallback?.(store === "pending" ? "store_pending" : "store_unreachable");
            link = null;
        }
    }
    // The link (and the probe) is an async gap: asked again right before each read.
    if (stopped?.()) return undefined;
    if (link) {
        try {
            return await read({transport: "presigned", url: link.url});
        } catch (e) {
            onFallback?.("direct_load_failed", e);
        }
    }
    if (stopped?.()) return undefined;
    const {getAccessToken} = await import("@/services/auth/oidc");
    const token = getAccessToken();
    return await read({
        transport: "relayed",
        url: files.blobUrl(scope, key),
        ...(token ? {headers: {Authorization: `Bearer ${token}`}} : {}),
    });
}

/** Where a stored model is read from: this browser, or as any stored blob. */
export type StoredModelSource =
    /** Converted in this browser and not yet stored (its upload runs once a load has shown it). */
    | {transport: "held"; bytes: Uint8Array}
    /** Downloaded ahead of its turn (modelPrefetch.ts), under the blob route's address: the loaders take it by that. */
    | {transport: "prefetched"; url: string}
    | StoredBlobSource;

/** `read` the stored model `key` of `scope` from where a load of it takes it: the bytes this browser holds, else the
 *  stored blob. The one way for the load itself and for the look whether it could be loaded again. `published`: it is
 *  part of a publish, whose refused link is final. `prefetched`: it may have been downloaded ahead, as a publish's is. */
export async function readStoredModel<T>(
    {scope, key, published, prefetched}: {scope: string; key: string; published?: boolean; prefetched?: boolean},
    read: (from: StoredModelSource) => Promise<T>,
    options: Omit<ReadStoredBlobOptions, "refusalIsFinal"> = {},
): Promise<T | undefined> {
    const held = localDerivedBytes(scope, key);
    if (held) return options.stopped?.() ? undefined : await read({transport: "held", bytes: held});
    if (published || prefetched) {
        const url = capabilities.files.blobUrl(scope, key);
        if (await peekPrefetchedModel(url)) return options.stopped?.() ? undefined : await read({transport: "prefetched", url});
    }
    return await readStoredBlob(scope, key, read, {...options, refusalIsFinal: published});
}

/** A model's bytes from `url`. Bytes that are still gzip are an error: no model file is one, and a
 *  store that does not label a compressed object hands it over as it lies. */
export async function fetchModelBytes(
    url: string,
    init?: {headers?: Record<string, string>; signal?: AbortSignal},
): Promise<ArrayBuffer> {
    const response = await fetch(url, init);
    if (!response.ok) throw new Error(`loading the model failed: ${response.status} ${response.statusText}`);
    const bytes = await response.arrayBuffer();
    if (isGzipped(new Uint8Array(bytes, 0, Math.min(2, bytes.byteLength)))) {
        throw new Error("loading the model failed: it arrived compressed, without a Content-Encoding saying so");
    }
    return bytes;
}

/** The bytes of the published model `key` of `scope`, for a load that is about to ask for them. */
export async function downloadStoredModel(scope: string, key: string, signal?: AbortSignal): Promise<ArrayBuffer> {
    const bytes = await readStoredBlob(
        scope,
        key,
        ({url, headers}) => fetchModelBytes(url, {...(headers ? {headers} : {}), ...(signal ? {signal} : {})}),
        {
            refusalIsFinal: true,
            stopped: () => {
                signal?.throwIfAborted();
                return false;
            },
        },
    );
    return bytes!;
}
