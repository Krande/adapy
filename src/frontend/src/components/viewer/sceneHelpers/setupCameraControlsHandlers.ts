import * as THREE from "three";
import {CustomBatchedMesh} from "@/utils/mesh_select/CustomBatchedMesh";
import {centerViewOnSelection} from "@/utils/scene/centerViewOnSelection";
import {OrbitControls} from "three/examples/jsm/controls/OrbitControls";
import CameraControls from "camera-controls";
import {applyAdaptiveClipping} from "@/components/viewer/sceneHelpers/adaptiveClipping";
import {frameBox, zoomToAll} from "@/components/viewer/sceneHelpers/cameraFit";
import {DEFAULT_VIEW} from "@/viewport/api/cameraFrame";

// The camera fits live in ./cameraFit (light enough for the plugin verbs and tests to import);
// re-exported here, where their callers have always found them.
export {frameBox, zoomToAll};
import {useCellBuilderStore} from "@/state/cellBuilderStore";
import {frameCells} from "@/utils/scene/frameCells";
import {requestRender} from "@/state/perfStore";
import {historyShortcutHandlers, viewportShortcutHandlers} from "@/viewport/api/viewportShortcuts";
import {viewerShortcutHandlers} from "./viewerShortcuts";
import {bindCoreShortcuts, type CoreShortcutHandler} from "@/layout/shortcuts";
import {installShortcutDispatcher} from "@/layout/shortcutDispatch";
import {bindViewerHistoryReset} from "@/utils/scene/viewerHistoryBindings";
import {anyShownRange} from "@/utils/mesh_select/selectionSets";
import {selectAllRanges} from "@/utils/scene/selectionCommands";

export function setupCameraControlsHandlers(
    scene: THREE.Scene,
    camera: THREE.PerspectiveCamera,
    controls: CameraControls | OrbitControls,
    /**
     * Optional scope element. When provided, the Shift+key shortcuts
     * only fire while the pointer is over (or keyboard focus is
     * inside) this element. Without a scope, behaves as before:
     * window-global, fires from anywhere on the page.
     *
     * The standalone viewer (full-page app) passes nothing — the
     * whole tab is the viewer, so global scope is correct. The
     * paradoc embed passes its mount element so the shortcuts don't
     * leak into the host page (Shift+T would otherwise toggle the
     * adapy tree while the reader user was typing in a paradoc
     * search box, etc.).
     */
    scopeEl?: HTMLElement,
) {
    // Treat the listener as in-scope by default when no element is
    // given (preserves the standalone's global behavior). Otherwise
    // track pointer-over + focus-inside on the scope element.
    let inScope = !scopeEl;
    let onEnter: (() => void) | null = null;
    let onLeave: (() => void) | null = null;
    let onFocusIn: (() => void) | null = null;
    let onFocusOut: ((e: FocusEvent) => void) | null = null;
    if (scopeEl) {
        onEnter = () => { inScope = true; };
        onLeave = () => { inScope = false; };
        onFocusIn = () => { inScope = true; };
        onFocusOut = (e) => {
            // Focus moved out of the scope subtree → leave scope. But
            // related target may be null on tab-out; treat that as out.
            const next = e.relatedTarget as Node | null;
            if (!next || !scopeEl.contains(next)) inScope = false;
        };
        scopeEl.addEventListener("mouseenter", onEnter);
        scopeEl.addEventListener("mouseleave", onLeave);
        scopeEl.addEventListener("focusin", onFocusIn);
        scopeEl.addEventListener("focusout", onFocusOut as EventListener);
    }

    // The viewer's keys are core's registered shortcuts (layout/coreShortcutTable): this gives
    // them their handlers for as long as the viewer is mounted, scoped to `inScope`, and makes
    // sure the registry's one listener is running (the layout may not be, in an embed). The
    // listener ignores keys typed into a field and keys a widget already handled.
    const live = () => inScope;
    const shortcut = (run: () => void | boolean, when: CoreShortcutHandler["when"] = live): CoreShortcutHandler => ({run, when});
    // The viewer's keys share the viewport's scope; one with a condition of its own (the tree-level
    // keys, outside a tree) needs both.
    const scoped = (run: () => void | boolean, when?: CoreShortcutHandler["when"]): CoreShortcutHandler =>
        shortcut(run, when ? (e) => live() && when(e) : live);
    // The procedural cell builder has its own history and takes Ctrl+Z / Ctrl+Y first.
    const history = (step: () => void) => () => {
        if (useCellBuilderStore.getState().active !== null) return false;
        step();
    };
    const unbindShortcuts = bindCoreShortcuts({
        ...historyShortcutHandlers((step) => shortcut(history(step))),
        // Hide / show, fit, the named views and the camera keys are the viewport's, three.js or not.
        ...viewportShortcutHandlers(shortcut),
        // Compile, gallery, Options, tree focus, copy names, ... -- the viewer's, three.js or not.
        ...viewerShortcutHandlers(scoped),
        // Ctrl+A selects every shown element; with nothing to select the key is the browser's.
        // (Reads this viewport's batched meshes.)
        "core:select-all": shortcut(() => {
            if (!anyShownRange(scene)) return false;
            selectAllRanges();
        }),
    });
    const releaseDispatcher = installShortcutDispatcher();

    // An undo must never reach into a scene that has since been replaced.
    const unbindHistoryReset = bindViewerHistoryReset();

    // An emptied scene returning the camera to its starting pose is shared by every viewport now
    // (./cameraHomeOnEmpty, through ViewportApi.resetCamera, which is resetCameraHome here).

    return () => {
        unbindHistoryReset();
        releaseDispatcher();
        unbindShortcuts();
        if (scopeEl) {
            if (onEnter) scopeEl.removeEventListener("mouseenter", onEnter);
            if (onLeave) scopeEl.removeEventListener("mouseleave", onLeave);
            if (onFocusIn) scopeEl.removeEventListener("focusin", onFocusIn);
            if (onFocusOut) scopeEl.removeEventListener("focusout", onFocusOut as EventListener);
        }
    };
}

/** Shift+F: frame the selection. Shared with the 3D mouse's buttons. */
export function fitSelectionView(camera: THREE.PerspectiveCamera, controls: CameraControls | OrbitControls): void {
    // Builder cells are __excludeFromFit (they're a tool overlay), so
    // centerViewOnSelection finds nothing for a cell selection — frame
    // the selected cells directly, same as the mobile "Go to object"
    // button. Falls through to the draw-range selection otherwise.
    const cb = useCellBuilderStore.getState();
    if (cb.active !== null && cb.selection !== null && frameCells(cb.selectedCellIds, controls, camera)) {
        requestRender();
    } else {
        centerViewOnSelection(controls, camera);
    }
}

/** Shift+A: frame everything. Shared with the 3D mouse's buttons. */
export function fitAllView(
    scene: THREE.Scene,
    camera: THREE.PerspectiveCamera,
    controls: CameraControls | OrbitControls,
): void {
    // Likewise "fit all": a procedural model in the cellbuilder shows
    // only excluded cell boxes until it's compiled, so zoomToAll would
    // frame nothing — frame all cells instead when the builder is active.
    const cb = useCellBuilderStore.getState();
    if (cb.active !== null && Object.keys(cb.cells).length > 0 && frameCells("all", controls, camera)) {
        requestRender();
    } else {
        zoomToAll(scene, camera, controls);
    }
}

/** The pose `setupCamera` starts every viewer at, and the clipping it starts
 *  with: the empty-scene view every viewport shares (viewport/api/cameraFrame). */
const HOME_POSITION = new THREE.Vector3(...DEFAULT_VIEW.eye);
const HOME_TARGET = new THREE.Vector3(...DEFAULT_VIEW.target);
const HOME_NEAR = DEFAULT_VIEW.near;
const HOME_FAR = DEFAULT_VIEW.far;

/** Put the camera back where the viewer started.
 *
 * WHY THIS IS NEEDED AT ALL. `zoomToAll` returns early on a scene with no
 * meshes -- correctly, since there is nothing to frame -- so unloading the last
 * model leaves the camera wherever the user had dragged it, and "fit all" then
 * does nothing because there is still nothing to fit. The viewer is empty and
 * unrecoverable except by reloading the page.
 *
 * NEAR AND FAR ARE RESET TOO, and that is the part that is easy to miss.
 * `applyAdaptiveClipping` scales them to the model being framed, so after a
 * large model they are left wide -- and the next small model loads clipped into
 * invisibility, which reads as "the load failed" rather than "the clipping is
 * stale". Position without clipping would be a half reset. */
export const resetCameraHome = (
    camera: THREE.PerspectiveCamera,
    controls: OrbitControls | CameraControls,
) => {
    camera.near = HOME_NEAR;
    camera.far = HOME_FAR;
    camera.position.copy(HOME_POSITION);
    camera.updateProjectionMatrix();
    if (controls instanceof CameraControls) {
        // setLookAt with no transition already applies the pose; CameraControls'
        // own update() takes a frame delta and is driven by the render loop.
        void controls.setLookAt(
            HOME_POSITION.x, HOME_POSITION.y, HOME_POSITION.z,
            HOME_TARGET.x, HOME_TARGET.y, HOME_TARGET.z,
            false,
        );
    } else {
        controls.target.copy(HOME_TARGET);
        controls.update();
    }
    requestRender();
};

