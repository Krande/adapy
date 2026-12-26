import {useEffect, useRef} from "react";

import {holdAddress} from "@/hooks/fileUrlSync";
import {noteRestoreMounted, pageLink, settleRestore} from "@/hooks/pageRestore";
import {pollUntilTerminal} from "@/hooks/useJobPoll";
import {runtime} from "@/runtime/config";
import {capabilities} from "@/services/capabilities";
import {useViewerRefs} from "@/state/AdaViewerContext";
import {useModelState} from "@/state/modelState";
import {useScopeStore} from "@/state/scopeStore";
import {restoreScene, startSceneRecording} from "@/utils/scene/sceneRestore";

// Start recording what is loaded, and restore the previous page's models, once the scope list
// (and so the API) and the scene are ready. REST only.
//
// A page's link (useUrlParamLoad) and the restore share what they are about to do in pageRestore.ts:
// the restore opens a linked file it has on record itself, and else waits for the link's own load
// (loads share the loader) and leaves that file and its camera alone.

const SCENE_WAIT_MAX_MS = 15000;
const DEEP_LINK_WAIT_MAX_MS = 30000;

const sleep = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));

export function useSceneRestore(): void {
    const {scene: sceneRef} = useViewerRefs();
    const available = useScopeStore((s) => s.available);
    const started = useRef(false);
    // In render: before any effect of this page asks (useUrlParamLoad).
    if (runtime.isRestMode() && capabilities.files.supports("blobUrl")) noteRestoreMounted();

    useEffect(() => {
        if (started.current) return;
        if (!runtime.isRestMode() || !capabilities.files.supports("blobUrl")) return;
        if (available.length === 0) return;
        started.current = true;
        startSceneRecording();
        const release = holdAddress();

        void (async () => {
            const scene = await pollUntilTerminal({
                fetch: async () => sceneRef.current,
                terminal: (s) => s != null,
                fetchFirst: true,
                intervalMs: 100,
                deadlineMs: SCENE_WAIT_MAX_MS,
            });
            if (scene.outcome !== "terminal") return;
            const link = pageLink();
            // The file of a link that opened, or that is still loading: a link that failed leaves
            // the restore as it is without one.
            let linked: string | null = null;
            if (link) {
                await link.decided;
                if (!link.byRestore) {
                    const settled = await Promise.race([link.done.then(() => true), sleep(DEEP_LINK_WAIT_MAX_MS).then(() => false)]);
                    if (!settled || useModelState.getState().loadedSourceNames.has(link.file)) linked = link.file;
                }
            }
            await restoreScene(linked !== null ? new Set([linked]) : undefined);
        })()
            .catch((e) => console.warn("scene restore: stopped", e))
            .finally(() => {
                settleRestore();
                release();
            });
    }, [available, sceneRef]);
}
