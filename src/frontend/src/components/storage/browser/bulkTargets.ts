import type {LoadTask} from "@/state/loadQueueStore";
import {isFeaObjectKey} from "@/services/simulations/feaObject";
import {canLoadIntoSceneLegacy, canOpenInScene, isStreamingFEAResult} from "@/utils/scene/fileKinds";

/** From this many models on they go in as one bulk load. */
const BULK_FROM = 2;

/** Whether the file goes into the scene beside others: a streamed result replaces the scene, and an
 *  FEA object opens in FEA Studio. */
const isAddedToScene = (name: string) => canOpenInScene(name) && !isStreamingFEAResult(name) && !isFeaObjectKey(name);

/** The files anywhere under `folder` that "Load all" brings into the scene: those that can be added to
 *  it and aren't in it. `isModel`: a procedural model, which has a load of its own. */
export function folderLoadTargets(
    names: readonly string[],
    folder: string,
    loaded: ReadonlySet<string>,
    isModel: (name: string) => boolean = () => false,
): string[] {
    return names.filter((n) => n.startsWith(`${folder}/`) && !loaded.has(n) && !isModel(n) && isAddedToScene(n));
}

/** The queue's tasks that load `names`: what core loads itself as one bulk load, the rest a load each.
 *  What replaces the scene or opens elsewhere comes first, so that nothing loaded here is lost to it. */
export function loadTasksFor(names: readonly string[], scope: string, folder?: string): LoadTask[] {
    const bulk = names.filter((n) => isAddedToScene(n) && canLoadIntoSceneLegacy(n));
    if (bulk.length < BULK_FROM) return names.map((name) => ({name}));
    const isBulk = new Set(bulk);
    const others = names.filter((n) => !isBulk.has(n));
    return [
        ...others.filter((n) => !isAddedToScene(n)).map((name) => ({name})),
        {name: folder ? `${folder}/` : `${bulk.length} selected models`, bulk: {scope, names: bulk, ...(folder ? {folder} : {})}},
        ...others.filter(isAddedToScene).map((name) => ({name})),
    ];
}
