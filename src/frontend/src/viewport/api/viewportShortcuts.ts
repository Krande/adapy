// The core keys whose action is the viewport's: bound once here, to whichever viewport is on screen, so
// the three.js viewport and the three.js-free one answer the same keys. No three.js in this module.
import {CAMERA_VIEWS, cameraViewCommandId} from "@/layout/coreCommandIds";
import type {CoreShortcutHandler} from "@/layout/shortcuts";
import {redoViewerAction, undoViewerAction} from "@/utils/scene/viewerHistory";
import {inputTargetOr} from "./inputTarget";
import {activeViewport} from "./viewportApi";

type Run = () => void | boolean;

/** Handlers by core shortcut id. `wrap` gives each the caller's own `when` (its scope, its focus rules).
 *  A key with no viewport on screen, or for something it cannot do, is left to the browser. */
import {hideOthers, hideSelection, showAll, showComplement, showSelection} from "@/utils/scene/visibilityActions";

export function viewportShortcutHandlers(wrap: (run: Run) => CoreShortcutHandler): Record<string, CoreShortcutHandler> {
    const on = (act: (v: NonNullable<ReturnType<typeof activeViewport>>) => void | boolean): CoreShortcutHandler =>
        wrap(() => {
            // The view input acts on: the viewport on screen, or the view named instead (a partition pane).
            const viewport = inputTargetOr(activeViewport());
            return viewport ? act(viewport) : false;
        });
    return {
        // Hide / show act on the builder's selected cells while they are drawn (utils/scene/visibilityActions).
        "core:hide-selected": wrap(() => hideSelection()),
        "core:hide-others": wrap(() => hideOthers()),
        "core:show-all": wrap(() => showAll()),
        "core:show-selected": wrap(() => showSelection()),
        "core:show-complement": wrap(() => showComplement()),
        "core:fit-all": on((v) => v.fitAll()),
        "core:fit-selection": on((v) => (v.unavailable("fit-selection") ? false : v.fitSelection())),
        "core:reset-camera": on((v) => v.resetCamera()),
        ...Object.fromEntries(CAMERA_VIEWS.map((view) => [cameraViewCommandId(view), on((v) => v.setView(view))])),
        "core:orbit-left": on((v) => v.orbitStep(-1, 0)),
        "core:orbit-right": on((v) => v.orbitStep(1, 0)),
        "core:orbit-up": on((v) => v.orbitStep(0, 1)),
        "core:orbit-down": on((v) => v.orbitStep(0, -1)),
        "core:pan-left": on((v) => v.panStep(-1, 0)),
        "core:pan-right": on((v) => v.panStep(1, 0)),
        "core:pan-up": on((v) => v.panStep(0, 1)),
        "core:pan-down": on((v) => v.panStep(0, -1)),
        // Not the viewport's own action, but bound wherever a viewport is, on both: measuring is
        // done in its view. Opens the Scene panel's Measure tab (loaded when pressed).
        "core:measure": on(() => void import("@/layout/measureActions").then((m) => m.openMeasure())),
    };
}

/** Undo and Redo, by core shortcut id: the history is the same one for both viewports. `wrap` gives
 *  each the caller's own conditions (its scope; a mode with a history of its own takes the keys first). */
export function historyShortcutHandlers(wrap: (run: () => void) => CoreShortcutHandler): Record<string, CoreShortcutHandler> {
    const undo = () => void undoViewerAction();
    const redo = () => void redoViewerAction();
    return {"core:undo": wrap(undo), "core:redo": wrap(redo), "core:redo-alt": wrap(redo)};
}
