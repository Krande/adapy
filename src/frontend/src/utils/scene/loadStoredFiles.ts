// Many files of the storage into the scene as one bulk load: the same pipeline the Sources tab's
// "Load all" runs on (assetsTab/runBulkLoad.ts). Each file is converted when it needs it, downloaded
// and prepared for the renderer while the ones before it go into the scene. A file that fails is told
// on its own (`failed`) and the rest carry on.
//
// Run by the load queue (state/loadQueueStore.ts), so no single load touches the scene meanwhile.
// Imported when run: it pulls the scene loaders in.
import {runBulkLoad, type BulkModel} from "@/components/asset_browser/assetsTab/runBulkLoad";
import {loadModel} from "@/components/viewer/sceneHelpers/loadModel";
import {capabilities} from "@/services/capabilities";
import {isUserCancel} from "@/services/compute/browserJobs";
import {ensureConvertedGlb} from "@/services/conversion";
import {beginOperation, type Operation} from "@/services/operationTracking";
import {useModelState} from "@/state/modelState";
import {hasNoStoredSource} from "@/utils/groups/localSources";
import {derivedKeyForGlb} from "@/utils/scene/handlers/overlay_file_in_scene";
import {activeViewport} from "@/viewport/api/viewportApi";

export interface StoredFilesLoad {
    scope: string;
    names: readonly string[];
    /** The folder they lie in, as the load is named by; absent for a selection. */
    folder?: string;
}

class NotWantedAnyMore extends Error {}

const messageOf = (e: unknown) => (e instanceof Error ? e.message : String(e));

/** The files' sizes as the listing has them: only what the downloads ahead are budgeted by, so a
 *  listing that cannot be read is no reason not to load. */
async function sizesIn(scope: string): Promise<Map<string, number>> {
    if (!capabilities.files.supports("listFiles")) return new Map();
    try {
        return new Map((await capabilities.files.listFiles(scope)).map((f) => [f.key, f.size]));
    } catch {
        return new Map();
    }
}

export async function loadStoredFiles(
    {scope, names, folder}: StoredFilesLoad,
    failed: (name: string, message: string) => void,
    /** Asked before a file is fetched and before it goes in: false once the user has unticked it. */
    wanted: (name: string) => boolean = () => true,
): Promise<void> {
    if (!capabilities.files.supports("blobUrl")) return;
    // (a model of its name that came from elsewhere is not the stored file)
    const isIn = (name: string) => useModelState.getState().loadedSourceNames.has(name) && !hasNoStoredSource(name);
    const wasEmpty = useModelState.getState().loadedSourceNames.size === 0;
    const label = `${names.length} ${names.length === 1 ? "model" : "models"}${folder ? ` · ${folder}` : ""}`;
    const op = beginOperation(`Loading ${label}`);
    const release = op.hold();
    try {
        const sizes = await sizesIn(scope);
        const controls = names.map((name) => ({
            name,
            prepare: async (o?: Operation): Promise<BulkModel> => {
                o?.signal.throwIfAborted();
                if (!wanted(name)) throw new NotWantedAnyMore();
                const key = derivedKeyForGlb(name);
                if (key !== name) await ensureConvertedGlb(scope, name);
                return {url: capabilities.files.blobUrl(scope, key), stored: {scope, key}, glbSize: key === name ? sizes.get(name) : undefined};
            },
            // Never throws: the bulk load goes on with the next one.
            load: async (prepared?: Promise<BulkModel>, o?: Operation): Promise<void> => {
                try {
                    const {stored} = (await prepared)!;
                    if (o?.signal.aborted || !wanted(name) || isIn(name)) return;
                    await loadModel({
                        sourceName: name,
                        bytes: {from: "storage", scope, glbKey: stored!.key},
                        placement: "overlay",
                        prefetched: true,
                        signal: o?.signal,
                        presignFallbackWarning: "bulk load: presigned GLB load failed, falling back to authed streaming GET",
                    });
                } catch (e) {
                    if (o?.signal.aborted || e instanceof NotWantedAnyMore || isUserCancel(e)) return;
                    console.error("bulk load failed", name, e);
                    failed(name, messageOf(e));
                }
            },
        }));
        await runBulkLoad<BulkModel, (typeof controls)[number]>({
            scope,
            project: `storage:${folder ?? ""}`,
            label,
            controls,
            op,
            idOf: (c) => c.name,
            arrived: (c) => isIn(c.name),
            // The first model is framed and the whole at the end; beside what is there already the
            // camera stays where it is. No loading view is kept: a folder's files change.
            camera: {view: null, save: false, hold: !wasEmpty},
        });
        if (wasEmpty && !op.signal.aborted) activeViewport()?.fitAll();
    } finally {
        release();
    }
}
