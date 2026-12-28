import React from "react";

import {holdLinksOverReload} from "@/hooks/fileUrlSync";
import {useViewerRefs} from "@/state/AdaViewerContext";
import {useFeaAnimationStore} from "@/state/feaAnimationStore";
import {useNativeViewport} from "@/viewport/native/nativeModel";
import {loadedModelJournal, replayModelJournal} from "./sceneHelpers/loadedModelJournal";
import type {LoadModelSource} from "./sceneHelpers/loadModel";

/** The loads that bring back what the failed viewport showed, in their order. The model handed to it
 *  last is still in memory: it is read from there, and not from where it came. */
function modelsShown(): LoadModelSource[] {
    const last = useNativeViewport.getState().model;
    const {entries} = loadedModelJournal();
    return entries.map((entry, i) =>
        last && i === entries.length - 1 && entry.sourceName === last.sourceName
            ? {...entry, bytes: {from: "bytes", bytes: last.bytes}}
            : entry,
    );
}

/** The native viewport failed after models were handed to it: once the three.js viewport is up, load
 *  them there, so the fallback shows them and not an empty scene. A result it was showing is opened
 *  again the same way, from its source. */
export function useNativeFallbackReload(nativeFailed: boolean): void {
    const {scene} = useViewerRefs();
    React.useEffect(() => {
        if (!nativeFailed) return;
        const fea = useFeaAnimationStore.getState();
        const result = fea.resultLayer ? fea.sourceName : null;
        let cancelled = false;
        const tryLoad = () => {
            if (cancelled) return;
            if (!scene.current) return void setTimeout(tryLoad, 100);
            // Read now, not when it failed: a model it was still to show has joined the list since.
            const models = modelsShown();
            if (models.length) return void replayModelJournal(models, () => !cancelled);
            if (!result) return;
            const releaseLinks = holdLinksOverReload();
            void import("@/utils/scene/handlers/load_fea_streaming").then((m) => {
                // The session that drew through the failed viewport's layers ends; the load starts over.
                m.clearActiveFeaStreaming();
                return m.load_fea_with_defaults(result);
            }).catch((err) => console.error("[adacpp-native] opening the result in the three.js viewport failed:", err)).finally(releaseLinks);
        };
        tryLoad();
        return () => {
            cancelled = true;
        };
    }, [nativeFailed, scene]);
}
