import {runtime} from "@/runtime/config";
import {ApiError} from "@/services/api/client";
import {capabilities} from "@/services/capabilities";
import {isUserCancel} from "@/services/compute/browserJobs";
import {useModelState} from "@/state/modelState";
import {isStreamingFEAResult} from "@/utils/scene/fileKinds";

// Opening the file a link names, and saying in plain words why it did not open.

export type LinkProblem = "scope" | "gone" | "refused" | "viewport" | "convert" | "failed";

/** What a failed load gave as its reason, as the end of a sentence; empty when it gave none. Of a
 *  Python traceback (a conversion's), the message before it, or else its last line. */
function reasonText(error: unknown): string {
    const said = error instanceof Error ? error.message : typeof error === "string" ? error : "";
    const [before, trace] = said.split("Traceback (most recent call last)", 2);
    const line = (trace === undefined || before.trim() ? before : (trace.trim().split("\n").pop() ?? "")).replace(/\s+/g, " ").trim();
    return /[!?\u2026]$/.test(line) ? line : line.replace(/[\s.]+$/, "").replace(/.$/, "$&.");
}

/** The one line shown for a link that did not open its file. ``error``: what its load failed with, said
 *  when the problem is only that it failed. */
export function linkProblemText(problem: LinkProblem, file: string, scope: string, error?: unknown): string {
    const name = file.split("/").pop() || file;
    if (problem === "scope") return `This link is to a scope you can't open (${scope}). Ask for access to it, or check the link.`;
    if (problem === "gone") return `${name} is no longer in storage: it was deleted, moved or renamed since the link was made.`;
    if (problem === "refused") return `You don't have permission to open ${name}.`;
    if (problem === "viewport") return `${name} was not opened: the 3D view did not start. Open the link again to retry.`;
    if (problem === "convert") return `${name} was not opened: it needs a conversion, and this server does not convert files.`;
    const reason = reasonText(error);
    if (reason) return `${name} could not be opened: ${reason}`;
    return `${name} could not be opened. It is still in storage: open it from there to see what is wrong.`;
}

const status = (e: unknown): number | null => (e instanceof ApiError ? e.status : null);

/** Whether the server lets this user list ``scope``: "yes", "no", or "unknown" when it did not answer. */
export async function scopeReadable(scope: string): Promise<"yes" | "no" | "unknown"> {
    try {
        await capabilities.files.listFiles(scope);
        return "yes";
    } catch (e) {
        return [400, 401, 403, 404, 422].includes(status(e) ?? 0) ? "no" : "unknown";
    }
}

/** Whether the file needs a conversion this server does not do. The overlay then returns without a
 *  load and without an error (overlay_file_in_scene). */
function needsMissingConversion(file: string, derived?: string): boolean {
    if (runtime.convertEnabled()) return false;
    return derived ? !/\.(glb|gltf)$/i.test(derived) : !/\.glb$/i.test(file) && !isStreamingFEAResult(file);
}

/** Why the file of a link did not open: asked only once it failed. */
export async function whyNotOpened(scope: string, file: string, error?: unknown, derived?: string): Promise<LinkProblem> {
    if (status(error) === 403) return "refused";
    const otherwise = error === undefined && needsMissingConversion(file, derived) ? "convert" : "failed";
    try {
        const listed = await capabilities.files.listFiles(scope);
        return listed.some((f) => f.key === file) ? otherwise : "gone";
    } catch (e) {
        return [401, 403].includes(status(e) ?? 0) ? "refused" : otherwise;
    }
}

/** Why the load queue could not load ``file``, taken off its list: the one line of the link says it
 *  instead of the queue's own. Undefined when it reports nothing (a load the user stopped). */
export async function takeQueueError(file: string): Promise<string | undefined> {
    const {useLoadQueueStore} = await import("@/state/loadQueueStore");
    const q = useLoadQueueStore.getState();
    const message = q.errors.find((e) => e.name === file)?.message;
    q.clearError(file);
    return message;
}

/** Load ``file`` as Storage does (through the queue, so it is recorded for a reload), or straight
 *  from ``derived`` when the link names the converted blob. ``ok`` when it is in the scene;
 *  ``cancelled`` when the user stopped it. */
export async function loadLinkedFile(file: string, derived?: string): Promise<{ok: boolean; error?: unknown; cancelled?: boolean}> {
    if (derived) {
        try {
            const {open_source_in_scene} = await import("@/utils/scene/handlers/open_source_in_scene");
            await open_source_in_scene(file, derived);
            return {ok: useModelState.getState().loadedSourceNames.has(file)};
        } catch (error) {
            if (isUserCancel(error)) return {ok: false, cancelled: true};
            console.warn("[useUrlParamLoad] load failed for", file, error);
            return {ok: false, error};
        }
    }
    const {loadQueuedFile} = await import("@/utils/scene/loadQueuedFile");
    if (await loadQueuedFile({name: file})) return {ok: true};
    const error = await takeQueueError(file);
    return {ok: false, error, cancelled: error === undefined && !needsMissingConversion(file)};
}
