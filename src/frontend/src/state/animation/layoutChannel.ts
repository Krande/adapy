// The panels' arrangement as a sequence channel (./sequenceChannels.ts): which panels are where and
// open, per mode, as the layout store keeps it (layout/layoutStore.ts) -- so a sequence replays with
// the panels the recording had, and the view between them is the same size it was.
//
// The layout is the user's own preference, saved for them: a sequence that put its arrangement on
// screen gives theirs back when it is closed (`captureLayout` / `restoreLayout`, ./sequences.ts).

import type {GlobalPanelsPrefs, LayoutDoc} from "@/layout/layout";
import {layoutStore} from "@/layout/layoutStore";

import type {SequenceChannel} from "./sequenceChannels";

export interface LayoutValue {
    docs: Record<string, LayoutDoc>;
    pinned: Record<string, string[]>;
    globalPanels: Record<string, GlobalPanelsPrefs>;
}

export function captureLayout(): LayoutValue {
    const p = layoutStore.getState().prefs;
    return {docs: p.docs, pinned: (p.pinned ?? {}) as Record<string, string[]>, globalPanels: p.globalPanels ?? {}};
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
}

export const layoutChannel: SequenceChannel<LayoutValue> = {
    id: "layout",
    label: "Panels",
    order: 3,
    capture: captureLayout,
    subscribe: (onChange) =>
        layoutStore.subscribe((s, prev) => {
            if (s.prefs.docs !== prev.prefs.docs || s.prefs.pinned !== prev.prefs.pinned || s.prefs.globalPanels !== prev.prefs.globalPanels) onChange();
        }),
    apply: restoreLayout,
    describe: () => "panels",
};
