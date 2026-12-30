// The box of the model on the viewport on screen, for React: null with no model loaded. It re-renders
// when a model comes, goes or is replaced and when the renderer changes. No three.js.
import {useSyncExternalStore} from "react";

import {activeViewport, subscribeModelBounds, type ModelBounds} from "./viewportApi";

const bounds = (): ModelBounds | null => activeViewport()?.modelBounds() ?? null;

export function useModelBounds(): ModelBounds | null {
    return useSyncExternalStore(subscribeModelBounds, bounds, bounds);
}
