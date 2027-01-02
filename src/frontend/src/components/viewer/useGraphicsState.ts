import React from "react";
import type * as THREE from "three";

import {requestRender} from "@/state/perfStore";
import {dropSelectionOutline} from "@/utils/scene/selectionOutline";
import {watchGraphicsContext, type GraphicsState} from "./sceneHelpers/watchGraphicsContext";

/** Whether the browser still draws with the component's renderer, which an effect before this one has made and
 *  which stays the same while the component is mounted. A context that is back is drawn with once. */
export function useGraphicsState(rendererRef: React.RefObject<THREE.WebGLRenderer | null>): GraphicsState {
    const [state, setState] = React.useState<GraphicsState>("running");
    React.useEffect(() => {
        const renderer = rendererRef.current;
        if (!renderer) return;
        return watchGraphicsContext(renderer.domElement, (next) => {
            setState(next);
            if (next !== "running") return;
            // It keeps its mask from frame to frame, and that was lost with the context.
            dropSelectionOutline(renderer);
            requestRender();
        });
    }, [rendererRef]);
    return state;
}
