import {useModelState} from "@/state/modelState";
import type {LoadTask} from "@/state/loadQueueStore";

/** Load one stored file through the storage browser's queue; true when it is in the scene. */
export async function loadQueuedFile(task: LoadTask): Promise<boolean> {
    // (lazily: the queue pulls in the streaming loaders)
    const {useLoadQueueStore} = await import("@/state/loadQueueStore");
    const settled = () => {
        const q = useLoadQueueStore.getState();
        return q.current?.name !== task.name && !q.queued.some((t) => t.name === task.name);
    };
    await new Promise<void>((resolve) => {
        const unsub = useLoadQueueStore.subscribe(() => {
            if (!settled()) return;
            unsub();
            resolve();
        });
        useLoadQueueStore.getState().enqueue(task);
        if (settled()) {
            unsub();
            resolve();
        }
    });
    if (useLoadQueueStore.getState().errors.some((e) => e.name === task.name)) return false;
    return useModelState.getState().loadedSourceNames.has(task.name);
}
