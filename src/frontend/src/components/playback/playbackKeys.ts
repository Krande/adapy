// The transport's keys, while a timeline is on screen: ← / → step back and on by the step size
// (Shift ×10, Alt ÷10), [ / ] go to the previous / next marker, Ctrl+. (⌘.) stops and closes an
// animated sequence (only while one is on the transport: otherwise the key is left alone). They are listed in the shortcuts
// dialog (layout/coreShortcutTable.ts, "Playback") as keys of the transport's own, and taken here,
// on the window's capture phase, before the shortcut dispatcher: Shift+← / → select a tree sibling
// everywhere else, and step ten times further while something plays. Keys typed into a field stay
// the field's; a gallery walk keeps its plain ← / →, and the cell builder its arrows AND, when a
// controls profile moves its Next/Prev face onto [ / ] (GeniE does), its markers too.

import {isTextField} from "@/layout/shortcutDispatch";
import {useGalleryStore} from "@/state/galleryStore";
import {builderCellsShown} from "@/state/cellbuilder/builderVisibility";
import {coreShortcutKeys} from "@/layout/shortcuts";
import type {ShortcutKeyEvent} from "@/layout/shortcuts";

/** A core shortcut's chord, read as the builder's own keydown handler reads it: a BARE key only
 *  (one with no modifier) -- the one shape `[`/`]` ever take, with or without a controls
 *  profile's override. Mirrors `components/viewer/cellbuilder/keyboard.ts`'s own `bareKey`. */
function bareBuilderKey(id: "core:builder-next-element" | "core:builder-prev-element"): string | undefined {
    const chord = coreShortcutKeys(id);
    return chord && !chord.includes("+") ? chord.toLowerCase() : undefined;
}

export type PlaybackKeyAction =
    | {kind: "step"; direction: 1 | -1; shift: boolean; alt: boolean}
    | {kind: "marker"; direction: 1 | -1}
    // Ctrl+. (⌘. on a Mac): the transport's Stop -- an animated sequence's, which closes it.
    | {kind: "stop"};

/** What a key press asks of the transport; null for a key that is not one of its own. */
export function playbackKeyAction(e: ShortcutKeyEvent): PlaybackKeyAction | null {
    if ((e.ctrlKey || e.metaKey) && !e.shiftKey && !e.altKey && e.key === ".") return {kind: "stop"};
    if (e.ctrlKey || e.metaKey) return null;
    if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
        return {kind: "step", direction: e.key === "ArrowRight" ? 1 : -1, shift: e.shiftKey, alt: e.altKey};
    }
    if ((e.key === "[" || e.key === "]") && !e.altKey) return {kind: "marker", direction: e.key === "]" ? 1 : -1};
    return null;
}

/** Widgets that walk with the arrow keys themselves: a press while one has focus is theirs. */
const ARROW_WIDGETS =
    '[role="tree"],[role="treeitem"],[role="listbox"],[role="option"],[role="grid"],[role="gridcell"],' +
    '[role="menu"],[role="menuitem"],[role="tablist"],[role="tab"],[role="radiogroup"],[role="slider"],input[type="range"]';

type Focused = {closest?: (selector: string) => unknown};

/** Whether another widget keeps this press: a field being typed in, a widget that walks with the
 *  arrows (a tree, a list, another slider), a gallery walk's plain arrows, the cell builder's arrows.
 *  The transport's own bar is no other widget. */
export function keyBelongsElsewhere(e: ShortcutKeyEvent, action: PlaybackKeyAction): boolean {
    if (isTextField(e.target ?? null)) return true;
    if (action.kind === "marker") {
        // The builder's own Next/Prev face (core:builder-next-element/-prev-element) is
        // rebindable, and a controls profile (GeniE) moves it onto these very keys to free F for
        // its own Fit all -- a real collision only with that profile chosen, never under the
        // default F/D. Both handlers are capture-phase `window` listeners, so without this check
        // whichever mounted first would win the race (both are "local": shown()/active() is each
        // widget's own gate, and the installer's `stopPropagation` does not stop a SIBLING
        // listener on the same target from also firing). The builder wins outright instead,
        // whenever its own binding is the one this key press would actually hit.
        const builderKey = action.direction === 1 ? bareBuilderKey("core:builder-next-element") : bareBuilderKey("core:builder-prev-element");
        if (builderKey === e.key.toLowerCase() && builderCellsShown() === true) return true;
    }
    if (action.kind !== "step") return false;
    const focused = e.target as Focused | null | undefined;
    if (typeof focused?.closest === "function" && !focused.closest("[data-playback-transport]") && focused.closest(ARROW_WIDGETS)) return true;
    if (!action.shift && !action.alt && useGalleryStore.getState().enabled) return true;
    return builderCellsShown() === true;
}

/** Take the transport's keys while `active()` holds; `run` does what they ask. Returns the undo. */
export function installPlaybackKeys(active: () => boolean, run: (action: PlaybackKeyAction) => void, canStop: () => boolean = () => false): () => void {
    if (typeof window === "undefined") return () => {};
    const onKey = (e: KeyboardEvent) => {
        if (e.defaultPrevented || !active()) return;
        const action = playbackKeyAction(e);
        if (!action || keyBelongsElsewhere(e, action)) return;
        // Stop only while there is something to stop: else the key is anyone's.
        if (action.kind === "stop" && !canStop()) return;
        e.preventDefault();
        e.stopPropagation();
        run(action);
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
}
