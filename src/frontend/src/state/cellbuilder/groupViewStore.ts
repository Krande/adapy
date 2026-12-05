/**
 * How the cellbuilder's GROUPS are SHOWN -- colour by group, per-group colours,
 * which groups are hidden. A viewer/session preference, deliberately NOT part of
 * the procedural document: it changes nothing that is built, so it must not
 * mark the model dirty, enter its undo history or ride along on a commit. (What
 * IS built -- a group's blueprint and whether it is included -- lives on the
 * group in the document; see `utils/cellbuilder/groups.ts`.)
 *
 * The scene side that applies this state to the cell boxes and the compiled
 * result is `utils/cellbuilder/groupView.ts`.
 */

import {create} from "zustand";

interface GroupViewState {
    /** Tint the cell boxes and the compiled structures by group. */
    colourByGroup: boolean;
    /** Per-model colour overrides: modelId -> group name -> "#rrggbb". A group
     *  without one draws with its palette colour (`groupColor`). */
    colours: Record<string, Record<string, string>>;
    /** Groups whose cells and compiled structure are hidden (the eye). */
    hiddenGroups: string[];
    setColourByGroup: (on: boolean) => void;
    setGroupColour: (modelId: string, name: string, colour: string) => void;
    setHiddenGroups: (names: string[]) => void;
    /** Carry a group's colour and hidden state across a rename. */
    renameGroup: (modelId: string, from: string, to: string) => void;
}

export const useGroupViewStore = create<GroupViewState>()((set) => ({
    colourByGroup: false,
    colours: {},
    hiddenGroups: [],
    setColourByGroup: (colourByGroup) => set({colourByGroup}),
    setGroupColour: (modelId, name, colour) =>
        set((s) => ({colours: {...s.colours, [modelId]: {...(s.colours[modelId] ?? {}), [name]: colour}}})),
    setHiddenGroups: (hiddenGroups) => set({hiddenGroups}),
    renameGroup: (modelId, from, to) =>
        set((s) => {
            const mine = {...(s.colours[modelId] ?? {})};
            if (from in mine) {
                mine[to] = mine[from];
                delete mine[from];
            }
            return {
                colours: {...s.colours, [modelId]: mine},
                hiddenGroups: s.hiddenGroups.map((g) => (g === from ? to : g)),
            };
        }),
}));

/** The colour overrides of model `modelId` (stable empty object when none). */
const NONE: Record<string, string> = {};
export const coloursOf = (s: {colours: Record<string, Record<string, string>>}, modelId: string | null | undefined) =>
    (modelId && s.colours[modelId]) || NONE;

// ── read-only seam for a shell drawing its own copy of a structure's colour ──
//
// A shell's own grid overlay (the Docked UI's `gridOverlay.ts`) has always had `groupColor`'s
// PALETTE-by-position fallback (a structure's stable colour by its place in `groups`), but never
// the user's own per-group swatch ("Colour by group" -> pick a colour, core's `GroupsSection.tsx`):
// that lives in THIS store, which nothing outside core could read or watch at all, so the grid
// always drew the palette colour even for a group the user had explicitly repainted.
// `groupColorOverrides`/`onGroupColorOverrideChange` are that read -- additive, viewer-core 1.51.0
// (see viewer-core/index.ts's own changelog). Feature-detect with
// `typeof groupColorOverrides === "function"` against a core pinned before this existed;
// `groupColor`'s own `overrides` parameter already reads exactly the shape `groupColorOverrides`
// returns, so a caller just passes it straight through.

/** The user's own colour overrides for model `modelId` ("Colour by group"'s per-group swatch),
 *  read-only -- group name -> "#rrggbb". A group with none is simply absent (the caller's own
 *  palette fallback applies, e.g. `groupColor`'s `overrides` parameter). Nothing on this seam can
 *  SET one; only core's own Groups panel does (`setGroupColour`, not exported here). */
export function groupColorOverrides(modelId: string | null | undefined): Readonly<Record<string, string>> {
    return coloursOf(useGroupViewStore.getState(), modelId);
}

/** Notify `cb` whenever any group's colour override changes for ANY model (picked, cleared, or
 *  carried across a rename, `renameGroup`) -- so a caller holding its own copy of a structure's
 *  colour (a grid overlay, say) knows to re-read `groupColorOverrides` and redraw. Returns the
 *  unsubscribe. */
export function onGroupColorOverrideChange(cb: () => void): () => void {
    return useGroupViewStore.subscribe((s, prev) => {
        if (s.colours !== prev.colours) cb();
    });
}
