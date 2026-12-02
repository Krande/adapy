import React from "react";

import {useViewerRefs} from "@/state/AdaViewerContext";
import {mountSceneAnnotations} from "@/utils/scene/sceneAnnotations";

/** Headless: mounts the plugin scene-annotations container (`registerSceneAnnotations`) into
 *  the three.js scene on screen, for as long as this viewport is. Renders nothing. */
const SceneAnnotationsController: React.FC = () => {
    const {scene: sceneRef} = useViewerRefs();
    React.useEffect(() => {
        let cleanup: (() => void) | null = null;
        let raf = 0;
        const tryInit = () => {
            const scene = sceneRef.current;
            if (!scene) {
                raf = requestAnimationFrame(tryInit); // wait for ThreeCanvas to set the ref
                return;
            }
            cleanup = mountSceneAnnotations(scene);
        };
        tryInit();
        return () => {
            cancelAnimationFrame(raf);
            cleanup?.();
        };
    }, []);

    return null;
};

export default SceneAnnotationsController;
