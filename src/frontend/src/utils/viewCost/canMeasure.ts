// Whether both viewports can be measured now, and if not, why: what the button says while it is disabled.
import {useBulkLoadStore} from "@/state/bulkLoadStore";
import {useCellBuilderStore} from "@/state/cellBuilderStore";
import {useFeaSetupStore} from "@/state/feaSetup/feaSetupStore";
import {useLoadQueueStore} from "@/state/loadQueueStore";
import {useModelState} from "@/state/modelState";
import {usePartitionStore} from "@/state/partition/partitionStore";
import {activeViewport, onActiveViewportChange} from "@/viewport/api/viewportApi";

/** The first reason not to start, or null. The switch loads the models again and may, on a weak device, take the
 *  page with it: nothing unsaved is put at risk. */
export function whyNotMeasure(): string | null {
    const viewport = activeViewport();
    if (!viewport?.measurer) return "There is no 3D view to measure.";
    if (useBulkLoadStore.getState().active || useLoadQueueStore.getState().current) return "Wait until everything is loaded.";
    if (!useModelState.getState().loadedSourceNames.size) return "Open a model first.";
    const builder = useCellBuilderStore.getState();
    if (builder.active && builder.dirty) return "Save the model in the builder first: its changes could be lost.";
    if (usePartitionStore.getState().dirty) return "Save the partition first: its changes could be lost.";
    if (useFeaSetupStore.getState().dirty) return "Save the analysis setup first: its changes could be lost.";
    return null;
}

/** Called when the answer may have changed. Returns the unsubscribe function. */
export function onMeasurableChange(listener: () => void): () => void {
    const offs = [
        onActiveViewportChange(listener),
        useBulkLoadStore.subscribe(listener),
        useLoadQueueStore.subscribe(listener),
        useModelState.subscribe(listener),
        useCellBuilderStore.subscribe(listener),
        usePartitionStore.subscribe(listener),
        useFeaSetupStore.subscribe(listener),
    ];
    return () => offs.forEach((off) => off());
}
