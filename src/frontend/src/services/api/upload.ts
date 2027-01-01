// A file sent with its progress: XMLHttpRequest, as `fetch` tells nothing of an upload under way.

import {getAccessToken, isAuthEnabled, refreshAccessToken} from "@/services/auth/oidc";

import {ApiError, authHeader} from "./client";

export interface UploadOptions {
    /** Send the sign-in along (this server); off for a link of the object store, which carries its own. */
    signedIn: boolean;
    onProgress?: (sent: number) => void;
    signal?: AbortSignal;
}

function put(url: string, body: Blob, {signedIn, onProgress, signal}: UploadOptions): Promise<string> {
    return new Promise((resolve, reject) => {
        const stopped = () => new DOMException("the upload was stopped", "AbortError");
        if (signal?.aborted) return reject(stopped());
        const xhr = new XMLHttpRequest();
        const abort = () => xhr.abort();
        const done = (settle: () => void) => () => {
            signal?.removeEventListener("abort", abort);
            settle();
        };
        xhr.open("PUT", url);
        if (signedIn) {
            xhr.setRequestHeader("Content-Type", "application/octet-stream");
            for (const [k, v] of Object.entries(authHeader())) xhr.setRequestHeader(k, v);
        }
        xhr.upload.onprogress = (e) => onProgress?.(e.loaded);
        xhr.onload = done(() =>
            xhr.status >= 200 && xhr.status < 300 ? resolve(xhr.responseText) : reject(new ApiError(`upload failed: ${xhr.status}`, xhr.status, xhr.responseText)),
        );
        xhr.onerror = done(() => reject(new ApiError("the upload did not get through", 0)));
        xhr.onabort = done(() => reject(stopped()));
        signal?.addEventListener("abort", abort);
        xhr.send(body);
    });
}

/** PUT `body` to `url`; the answer's text. Rejects with an ApiError (status 0: it did not get through), or
 *  an AbortError when `signal` stopped it. */
export async function putWithProgress(url: string, body: Blob, options: UploadOptions): Promise<string> {
    const renewable = options.signedIn && isAuthEnabled();
    if (renewable && !getAccessToken()) await refreshAccessToken();
    try {
        return await put(url, body, options);
    } catch (err) {
        if (!renewable || !(err instanceof ApiError) || err.status !== 401 || !(await refreshAccessToken())) throw err;
        return put(url, body, options);
    }
}
