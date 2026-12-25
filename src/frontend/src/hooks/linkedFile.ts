import {ApiError} from "@/services/api/client";
import {capabilities} from "@/services/capabilities";
import {useModelState} from "@/state/modelState";

// Opening the file a link names, and saying in plain words why it did not open.

export type LinkProblem = "scope" | "gone" | "refused" | "failed";

/** The one line shown for a link that did not open its file. */
export function linkProblemText(problem: LinkProblem, file: string, scope: string): string {
    const name = file.split("/").pop() || file;
    if (problem === "scope") return `This link is to a scope you can't open (${scope}). Ask for access to it, or check the link.`;
    if (problem === "gone") return `${name} is no longer in storage: it was deleted, moved or renamed since the link was made.`;
    if (problem === "refused") return `You don't have permission to open ${name}.`;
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

/** Why the file of a link did not open: asked only once it failed. */
export async function whyNotOpened(scope: string, file: string, error?: unknown): Promise<LinkProblem> {
    if (status(error) === 403) return "refused";
    try {
        const listed = await capabilities.files.listFiles(scope);
        return listed.some((f) => f.key === file) ? "failed" : "gone";
    } catch (e) {
        return [401, 403].includes(status(e) ?? 0) ? "refused" : "failed";
    }
}

/** Load ``file`` as Storage does (through the queue, so it is recorded for a reload), or straight
 *  from ``derived`` when the link names the converted blob. Resolves true when it is in the scene. */
export async function loadLinkedFile(file: string, derived?: string): Promise<{ok: boolean; error?: unknown; cancelled?: boolean}> {
    const loaded = () => useModelState.getState().loadedSourceNames.has(file);
    if (derived) {
        try {
            const {open_source_in_scene} = await import("@/utils/scene/handlers/open_source_in_scene");
            await open_source_in_scene(file, derived);
            return {ok: loaded()};
        } catch (error) {
            return {ok: false, error};
        }
    }
    const {loadQueuedFile} = await import("@/utils/scene/loadQueuedFile");
    const ok = await loadQueuedFile({name: file});
    if (!ok) {
        const {useLoadQueueStore} = await import("@/state/loadQueueStore");
        const q = useLoadQueueStore.getState();
        // (a load the user stopped reports no error)
        const cancelled = !q.errors.some((e) => e.name === file);
        // The one line of the link says it instead of the queue's own.
        q.clearError(file);
        return {ok, cancelled};
    }
    return {ok};
}
