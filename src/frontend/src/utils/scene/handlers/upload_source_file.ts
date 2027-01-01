import {request_list_of_files_from_server} from "@/utils/server_info/handlers/request_list_of_files_from_server";
import {ensureBakedFeaManifest, ensureConvertedGlb} from "@/services/conversion";
import {runtime} from "@/runtime/config";
import {storeAskingName} from "@/services/anotherName";
import {capabilities} from "@/services/capabilities";
import type {ScopeUrl} from "@/services/viewerApi";
import {scopeUrlPart, useScopeStore} from "@/state/scopeStore";
import {useOptionsStore} from "@/state/optionsStore";
import {storedKey} from "@/utils/fileDrop/dropLogic";
import {acceptedSourceExts, extOf} from "./sourceExts";

// Mirror the server's _DIRECT_UPLOAD_THRESHOLD_BYTES. The server is
// authoritative — it 413s above this — but knowing it client-side lets
// us avoid one wasted round-trip and pick the right code path up front.
const DIRECT_UPLOAD_THRESHOLD_BYTES = 200 * 1024 * 1024;

/** Upload via a presigned URL straight to the object store. Bypasses
 * the API process so multi-hundred-MB files don't buffer through
 * Python. Caller must ensure the server side has already vended the
 * URL — we just PUT and watch progress.
 *
 * When ``contentEncoding`` is set (typically ``"gzip"`` for text-
 * heavy formats like ``.sif`` / ``.ifc`` / ``.step``), the body is
 * piped through the matching ``CompressionStream`` before the PUT,
 * and the same value goes on the request as ``Content-Encoding``.
 * SigV4 doesn't sign that header by default — it rides as opaque
 * metadata, so the signature stays valid and the object store
 * records the encoding on the object's metadata.
 *
 * Fallback: browsers without ``CompressionStream`` (or where the
 * fetch can't stream a body — i.e. Safari <17) skip compression
 * silently and PUT raw bytes. The admin compression-sweep picks it
 * up later. */
async function putToPresignedUrl(
    url: string,
    file: File,
    onProgress?: (loaded: number, total: number) => void,
    contentEncoding?: string | null,
): Promise<void> {
    // XHR doesn't support streaming a ReadableStream body. For the
    // compress-on-the-fly path we have to use fetch() — at the cost
    // of losing reliable upload-progress events on the very largest
    // files (only download-progress is exposed; upload-progress
    // doesn't fire on streamed bodies in current browsers).
    if (
        contentEncoding === "gzip" &&
        typeof (globalThis as any).CompressionStream !== "undefined"
    ) {
        const cs = new (globalThis as any).CompressionStream("gzip") as
            { readable: ReadableStream<Uint8Array>; writable: WritableStream<Uint8Array> };
        const compressedBody = file.stream().pipeThrough(cs);
        const r = await fetch(url, {
            method: "PUT",
            headers: {"Content-Encoding": "gzip"},
            body: compressedBody,
            // duplex: "half" is required by fetch when the body is a
            // ReadableStream; Chrome/Firefox enforce it.
            duplex: "half",
        } as RequestInit & {duplex: "half"});
        if (!r.ok) {
            throw new Error(`presigned PUT failed: ${r.status} ${await r.text()}`);
        }
        // Approximate progress: fetch on a streamed body doesn't fire
        // upload events; report 100% once the PUT resolves so the UI
        // doesn't sit at 0%. Better-than-nothing until streams get a
        // standard progress API.
        if (onProgress) onProgress(file.size, file.size);
        return;
    }

    // Buffered path — XHR gives us reliable upload progress.
    await new Promise<void>((resolve, reject) => {
        const xhr = new XMLHttpRequest();
        xhr.open("PUT", url);
        xhr.upload.addEventListener("progress", (e) => {
            if (e.lengthComputable && onProgress) onProgress(e.loaded, e.total);
        });
        xhr.addEventListener("load", () => {
            if (xhr.status >= 200 && xhr.status < 300) resolve();
            else reject(new Error(`presigned PUT failed: ${xhr.status} ${xhr.responseText || ""}`));
        });
        xhr.addEventListener("error", () => reject(new Error("presigned PUT network error")));
        xhr.addEventListener("abort", () => reject(new Error("presigned PUT aborted")));
        xhr.send(file);
    });
}

// The accepted extensions (built-in and worker-advertised) live in ./sourceExts, which the
// File -> Open command reads without loading this module.

// True for source extensions whose viewing path is the streaming FEA
// bake (`/fea/manifest`), not the legacy single-GLB pipeline
// (`/convert`). Server-computed from the worker registry minus the
// legacy-convertable set (so .sif, which has both paths, falls out and
// keeps its eager GLB-preview behaviour). Auto-convert routes these to
// the FEA bake instead of /convert; otherwise /convert would 415.
function isStreamingOnlyExt(ext: string): boolean {
    for (const e of runtime.streamingOnlyExts()) {
        const norm = e.startsWith(".") ? e.toLowerCase() : `.${e.toLowerCase()}`;
        if (norm === ext) return true;
    }
    return false;
}

// Design-model FEM meshes stream-load through the FEA bake (mesh + beam-solids + clickable +
// tree), same as .sif. They're also legacy-convertible (ifc/xml/step on /convert), so they're
// not "streaming-only" — but their VIEW preview should still bake, matching the load path
// (StorageBrowser.isStreamingFEAResult). On-demand /convert handles the other targets.
const FEM_STREAMING_EXTS = new Set([".inp", ".fem", ".med"]);

function isStreamingViewExt(ext: string): boolean {
    return isStreamingOnlyExt(ext) || FEM_STREAMING_EXTS.has(ext);
}

// Custom event the upload picker listens for; lets UI surfaces (menu
// button, context menu) ask the picker to open without each one
// owning its own hidden <input>.
export const UPLOAD_TRIGGER_EVENT = "ada-upload-trigger";

export function triggerUploadPicker(): void {
    window.dispatchEvent(new CustomEvent(UPLOAD_TRIGGER_EVENT));
}

export function uploadAcceptAttr(): string {
    return acceptedSourceExts().join(",");
}

interface UploadOptions {
    autoConvert?: boolean;
    onProgress?: (loaded: number, total: number) => void;
    /** Override the scope for this upload. Defaults to whatever
     * the user has selected in the scope picker. */
    scope?: ScopeUrl;
    /** Destination folder prefix within the scope; the file lands
     * at `<folder>/<file.name>`. */
    folder?: string;
}

/** Send the bytes of `file` to `key`. `onSent`: a large file's bytes are with the server, whether or not
 * it then takes them at `key`. */
async function sendFile(
    scope: ScopeUrl, key: string, file: File, opts: UploadOptions | undefined, onSent: () => void,
): Promise<void> {
    if (file.size > DIRECT_UPLOAD_THRESHOLD_BYTES) {
        // Hand the bytes straight to the object store via a presigned
        // URL. If the server side can't presign (LocalStore), it 503s
        // and the error bubbles to the caller — we don't transparently
        // fall back to the buffered path because that would silently
        // 413 on this same request anyway.
        const presigned = await capabilities.files.requestUploadUrl(scope, key, file.size);
        // The server cannot observe this PUT — that is the whole point of a
        // presigned URL — so the progress event firing right here, in THIS
        // tab, is the only place real numbers exist. Heartbeat a throttled
        // copy back so a second tab, a second user, or this same tab after a
        // reload can see them too (GET /files -> upload_progress), not just a
        // static "uploading". Throttled rather than every event: XHR fires
        // progress dozens of times a second on a fast link, and the value a
        // heartbeat exists to serve — another VIEWER's progress bar — does
        // not need finer resolution than that.
        let lastHeartbeatAt = 0;
        const HEARTBEAT_MIN_INTERVAL_MS = 1000;
        const heartbeatingOnProgress = (loaded: number, total: number) => {
            opts?.onProgress?.(loaded, total);
            const now = Date.now();
            if (loaded >= total || now - lastHeartbeatAt >= HEARTBEAT_MIN_INTERVAL_MS) {
                lastHeartbeatAt = now;
                void capabilities.files.reportUploadProgress(scope, key, loaded, total);
            }
        };
        await putToPresignedUrl(
            presigned.url, file, heartbeatingOnProgress, presigned.content_encoding,
        );
        onSent();
        await capabilities.files.completeUpload(scope, key);
    } else {
        await capabilities.files.putBlob(scope, key, file, {onProgress: opts?.onProgress});
    }
}

/**
 * Upload a user-picked file to the viewer's storage backend under the
 * caller's current scope, then refresh the file list. Non-GLB uploads
 * also enqueue a conversion job so the file is ready to view by the
 * time the user clicks it.
 *
 * Where another user's file has the name, the user is asked for another
 * one. Returns the key the file was stored at.
 */
export async function uploadFile(file: File, opts?: UploadOptions): Promise<string> {
    const ext = extOf(file.name);
    if (!acceptedSourceExts().includes(ext)) {
        throw new Error(`unsupported file type: ${ext || "(no extension)"}`);
    }

    const scope = opts?.scope ?? scopeUrlPart(useScopeStore.getState().current);
    let sentAs: string | null = null;
    const key = await storeAskingName(
        file.name,
        async (name) => {
            const at = storedKey(opts?.folder, name);
            // Refused after a large file was sent: it goes to its other name without being sent again.
            if (sentAs) await capabilities.files.completeUpload(scope, at, sentAs);
            else await sendFile(scope, at, file, opts, () => void (sentAs = at));
            return at;
        },
        (entered) => (extOf(entered) === ext ? entered : `${entered}${ext}`),
    );
    await request_list_of_files_from_server();

    // Default OFF: an upload no longer auto-spawns a GLB conversion. An explicit
    // opts.autoConvert wins; otherwise honour the "Auto-convert uploads" toggle in
    // the options panel (default false).
    const autoConvert = opts?.autoConvert ?? useOptionsStore.getState().autoConvertOnUpload;
    const convertEnabled = runtime.convertEnabled();
    if (autoConvert && convertEnabled && ext !== ".glb" && ext !== ".adafea") {
        // Two pipelines, picked by extension:
        //   * streaming-view sources (.rmed, .sif, FEM meshes .inp/.fem/.med, ...) bake via
        //     /fea/manifest — the same path the viewer loads them through, so the upload
        //     preview matches the view.
        //   * everything else takes the legacy single-GLB pipeline.
        // Both update the same useConversionStore so the bottom-right
        // toast tracks progress regardless of which path ran.
        const baker = isStreamingViewExt(ext)
            ? ensureBakedFeaManifest(scope, key)
            : ensureConvertedGlb(scope, key);
        baker.catch((err) => {
            console.warn("auto-convert after upload failed", err);
        });
    }
    return key;
}
