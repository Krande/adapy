// The cell builder's claim on the scene frame (state/sceneFrameStore). While a model is open, its cells
// are drawn by the frame's offset whether or not any geometry is loaded, and its compile results are
// placed in the same frame: the builder pins it, centred on its cells, and lets go when the model is
// closed. An open model with no cells holds nothing: the frame follows what is loaded.
import {pinSceneFrame, type SceneOffset} from "@/state/sceneFrameStore";

let release: (() => void) | null = null;

/** Centre the frame on the open model's cells (`offset`), or let it go (null: no cells). */
export function holdCellBuilderFrame(offset: SceneOffset | null): void {
    const previous = release;
    release = offset ? pinSceneFrame("cell builder", {offset}) : null;
    // Released after the new pin is in, so the frame never passes through "unheld" in between.
    previous?.();
}

/** The model was closed: the builder no longer holds the frame. */
export function releaseCellBuilderFrame(): void {
    release?.();
    release = null;
}
