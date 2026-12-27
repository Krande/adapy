import {useEffect, useRef} from "react";

import {holdAddress} from "@/hooks/fileUrlSync";
import {noteRestoreMounted, pageLink, settleRestore} from "@/hooks/pageRestore";
import {pageReport} from "@/hooks/reportLink";
import {viewportUp} from "@/hooks/viewportUp";
import {runtime} from "@/runtime/config";
import {capabilities} from "@/services/capabilities";
import {useModelState} from "@/state/modelState";
import {useScopeStore} from "@/state/scopeStore";
import {restoreScene, startSceneRecording} from "@/utils/scene/sceneRestore";

// Start recording what is loaded, and restore the previous page's models, once the scope list
// (and so the API) and a viewport are ready. REST only.
//
// A page's link (useUrlParamLoad) and the restore share what they are about to do in pageRestore.ts:
// the restore opens a linked file it has on record itself, and else waits for the link's own load
// (loads share the loader) and leaves that file and its camera alone.

const DEEP_LINK_WAIT_MAX_MS = 30000;

const sleep = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));

export function useSceneRestore(): void {
    const available = useScopeStore((s) => s.available);
    const started = useRef(false);
    // In render: before any effect of this page asks (useUrlParamLoad).
    if (runtime.isRestMode() && capabilities.files.supports("blobUrl")) noteRestoreMounted();

    useEffect(() => {
        if (started.current) return;
        if (!runtime.isRestMode() || !capabilities.files.supports("blobUrl")) return;
        if (available.length === 0) return;
        started.current = true;
        if (pageReport()) {
            // A page opened on a report shows that alone, and leaves the record of the user's own scene as it is.
            settleRestore();
            return;
        }
        startSceneRecording();
        const release = holdAddress();

        void (async () => {
            try {
                await viewportUp();
            } catch (err) {
                // The record is kept: the next reload tries again.
                console.warn("scene restore: no viewport came up; nothing restored", err);
                return;
            }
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
    }, [available]);
}
