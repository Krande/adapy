// The viewer's own core keys that are no viewport's action -- compile the builder's model, open the
// gallery, Options or Admin, focus the tree, copy names, group the selection, open a file, walk the
// tree levels. Bound by whichever viewport is on screen, so the three.js viewport and the three.js-free
// one answer the same keys: these were bound by the three.js viewport alone, so on the three.js-free
// one Shift+Enter (and every other key here) did nothing. This module imports no three.js itself, but
// what it acts on does: the three.js-free viewport's chunk must not import it (CanvasWrapper binds it).
import {bindCoreShortcuts, type CoreShortcutHandler} from "@/layout/shortcuts";
import {CORE_PANEL_IDS, toggle as togglePanel} from "@/layout/panelActions";
import {needsPreviewCompile, useCellBuilderStore} from "@/state/cellBuilderStore";
import {useGalleryStore} from "@/state/galleryStore";
import {useMeStore} from "@/state/meStore";
import {requestRender} from "@/state/perfStore";
import {useSelectedObjectStore} from "@/state/useSelectedObjectStore";
import {useTreeViewStore} from "@/state/treeViewStore";
import {useViewMetricsStore} from "@/state/viewMetricsStore";
import {copySelectionNames} from "@/utils/clipboard/copySelectionNames";
import {groupSelectionFromKeyboard} from "@/utils/groups/groupShortcut";
import {openLocalFilePicker} from "@/utils/scene/handlers/localOpenPlan";
import {selectChildLevel, selectParentLevel, selectSibling} from "@/utils/tree_view/treeNavigation";
import {toggleTreeFocus} from "@/utils/tree_view/treeKeyboard";

type Run = () => void | boolean;

const animation = () => import("@/state/animation/cameraActions");

/** The viewer's keys while the three.js-free viewport is on screen (page-wide, no scope), as
 *  CanvasWrapper binds them. Not from that viewport's own chunk: what these act on (the tree, the
 *  selection, the builder) imports three.js. Select all stays the three.js viewport's alone (it reads
 *  that viewport's batched meshes). */
export function bindViewerShortcutsUnscoped(): () => void {
    return bindCoreShortcuts(viewerShortcutHandlers((run, when) => ({run, when})));
}
type When = CoreShortcutHandler["when"];

/** Handlers by core shortcut id. `wrap(run, when?)` gives each the caller's scope; `when`, where given,
 *  is a further condition on the key's event, which the caller combines with its scope. */
export function viewerShortcutHandlers(wrap: (run: Run, when?: When) => CoreShortcutHandler): Record<string, CoreShortcutHandler> {
    const copyNames = () => {
        void copySelectionNames().then((n) => {
            if (n === 0) console.warn("Shift+C: nothing copied");
        });
    };
    // Inside a tree Shift+Arrow is the tree's own: grow or shrink the selection by a row.
    // Traversing levels as well would replace the range the tree just extended.
    const outsideTree: When = (e) => !(e?.target as HTMLElement | null | undefined)?.closest?.('[role="tree"]');
    // A view is up: the scene cameras kept from an earlier session are drawn in it.
    if (typeof window !== "undefined") void animation().then((m) => m.installIfCameras());
    // A development build lets an automated scenario record and replay animated sequences.
    if (typeof window !== "undefined" && import.meta.env?.DEV) void import("@/state/animation/sequenceDevHooks").then((m) => m.installSequenceDevHooks());
    return {
        "core:group-selection": wrap(() => void groupSelectionFromKeyboard()),
        // Shift+Enter: preview-compile the current (uncommitted) procedural model -- the fast
        // path when editing. Only when there is something to compile (mirrors the Compile
        // button's disabled state, see needsPreviewCompile); otherwise the key is not ours.
        "core:builder-compile": wrap(() => {
            const cb = useCellBuilderStore.getState();
            if (!(cb.active && needsPreviewCompile(cb))) return false;
            void cb.compilePreviewSelected();
        }),
        "core:toggle-gallery": wrap(() => useGalleryStore.getState().toggle()),
        "core:toggle-options": wrap(() => void togglePanel(CORE_PANEL_IDS.options)),
        // The admin panel, toggled -- offered to the same people as Options' "Admin panel" button;
        // for anyone else the key does nothing.
        "core:toggle-admin": wrap(() => {
            if (!useMeStore.getState().isAdmin) return false;
            togglePanel(CORE_PANEL_IDS.admin);
        }),
        // Start / end a render-profiling session (administrators only). A render is requested so
        // the profiler sees the switch at once, not on the next camera move.
        "core:render-profiling": wrap(() => {
            if (!useMeStore.getState().isAdmin) return false;
            const m = useViewMetricsStore.getState();
            m.setCollectRenderMetrics(!m.collectRenderMetrics);
            requestRender();
        }),
        // Open the tree at the selected element and focus it for the arrow keys (or, open but
        // unfocused, just focus it there). Closing is Shift+T or Esc from INSIDE the tree,
        // handled by the trees themselves -- a focused tree consumes its keys.
        "core:tree-focus": wrap(() => toggleTreeFocus()),
        "core:copy-names": wrap(copyNames),
        // Ctrl/Cmd+C copies the selection's names -- the levels' own names when levels are
        // picked in the tree -- unless the user has highlighted text, which the browser copies.
        "core:copy-names-ctrl": wrap(() => {
            if ((window.getSelection()?.toString() ?? "").length > 0) return false;
            if (useSelectedObjectStore.getState().selectedObjects.size === 0 && !useTreeViewStore.getState().tree?.selectedNodes.length) return false;
            copyNames();
        }),
        // Ctrl+O: File -> Open. The picker opens from this key press (a user gesture).
        "core:open-file": wrap(() => openLocalFilePicker()),
        // Tree-level traversal from the current selection. Never opens the tree panel -- see
        // utils/tree_view/treeNavigation.
        "core:select-parent": wrap(() => void selectParentLevel(), outsideTree),
        "core:select-child": wrap(() => void selectChildLevel(), outsideTree),
        "core:select-prev-sibling": wrap(() => void selectSibling(-1), outsideTree),
        "core:select-next-sibling": wrap(() => void selectSibling(1), outsideTree),
        // The scene cameras and their keys (state/animation/cameraActions.ts), loaded with the first key.
        "core:anim-insert-key": wrap(() => void animation().then((m) => m.insertCameraKey())),
        "core:anim-delete-key": wrap(() => void animation().then((m) => m.deleteKeys())),
        "core:anim-toggle-record": wrap(() => void animation().then((m) => m.toggleRecord())),
        "core:anim-look-through": wrap(() => void animation().then((m) => m.toggleLookThrough())),
        "core:anim-add-camera": wrap(() => void animation().then((m) => m.addCameraFromView())),
        "core:anim-next-key": wrap(() => void animation().then((m) => m.seekKey(1))),
        "core:anim-prev-key": wrap(() => void animation().then((m) => m.seekKey(-1))),
        "core:anim-timeline": wrap(() => void togglePanel(CORE_PANEL_IDS.timeline)),
    };
}
