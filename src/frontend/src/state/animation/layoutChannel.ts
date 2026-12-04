// The panels' arrangement as a sequence channel (./sequenceChannels.ts): which panels are where and
// open, per mode, as the layout store keeps it (layout/layoutStore.ts) -- so a sequence replays with
// the panels the recording had, and the view between them is the same size it was.
//
// Where the panels show is the layout store's; whether each is open is the panel's own (its binding,
// or the active layout's controller: layout/reveal.ts), so the top-level panels open at a moment are
// recorded too and opened or closed to match. Applied after the mode (the panels open are the shown
// mode's).
//
// The layout is the user's own preference, saved for them: a sequence that put its arrangement on
// screen gives theirs back when it is closed (`captureLayout` / `restoreLayout`, ./sequences.ts).

import type {GlobalPanelsPrefs, LayoutDoc} from "@/layout/layout";
import {layoutStore} from "@/layout/layoutStore";
import {activeShellMode} from "@/layout/shellModes";
import {listPanels, listTopLevelPanels} from "@/layout/registry";
import {hide, isPanelOpen, reveal} from "@/layout/reveal";

import type {SequenceChannel} from "./sequenceChannels";

export interface LayoutValue {
    docs: Record<string, LayoutDoc>;
    pinned: Record<string, string[]>;
    globalPanels: Record<string, GlobalPanelsPrefs>;
    /** The top-level panels open (a sequence recorded before this: left as they are), in the mode
     *  `openMode` (null: a UI without modes): put back only while that mode is the one shown, so one
     *  mode's panels are never opened in another's arrangement. */
    open?: string[];
    openMode?: string | null;
}

function openPanels(): string[] {
    try {
        return listTopLevelPanels()
            .filter((p) => isPanelOpen(p.id))
            .map((p) => p.id)
            .sort();
    } catch {
        return [];
    }
}

export function captureLayout(): LayoutValue {
    const p = layoutStore.getState().prefs;
    return {docs: p.docs, pinned: (p.pinned ?? {}) as Record<string, string[]>, globalPanels: p.globalPanels ?? {}, open: openPanels(), openMode: activeShellMode()};
}

export function restoreLayout(value: LayoutValue): void {
    const s = layoutStore.getState();
    s.putDocs(value.docs);
    const before = s.prefs;
    for (const shell of new Set([...Object.keys(before.globalPanels ?? {}), ...Object.keys(value.globalPanels)])) {
        s.setGlobalPanels(shell, value.globalPanels[shell] ?? null);
    }
    for (const shell of new Set([...Object.keys(before.pinned ?? {}), ...Object.keys(value.pinned)])) {
        const now = new Set((before.pinned?.[shell] ?? []) as string[]);
        const want = new Set(value.pinned[shell] ?? []);
        for (const panel of now) if (!want.has(panel)) s.setPinned(shell, panel, false);
        for (const panel of want) if (!now.has(panel)) s.setPinned(shell, panel, true);
    }
    if (value.open && (value.openMode ?? null) === activeShellMode()) {
        const want = new Set(value.open);
        for (const p of listTopLevelPanels()) {
            const open = isPanelOpen(p.id);
            if (want.has(p.id) && !open) reveal(p.id);
            else if (!want.has(p.id) && open) hide(p.id);
        }
    }
}

export const layoutChannel: SequenceChannel<LayoutValue> = {
    id: "layout",
    label: "Panels",
    order: 6,
    capture: captureLayout,
    subscribe: (onChange) => {
        const offs = [
            layoutStore.subscribe((s, prev) => {
                if (s.prefs.docs !== prev.prefs.docs || s.prefs.pinned !== prev.prefs.pinned || s.prefs.globalPanels !== prev.prefs.globalPanels) onChange();
            }),
        ];
        // A panel opened or closed through its own flag (one the layout store does not hold).
        for (const p of listPanels()) if (p.binding) offs.push(p.binding.subscribe(onChange));
        return () => offs.forEach((off) => off());
    },
    apply: restoreLayout,
    describe: () => "panels",
};
