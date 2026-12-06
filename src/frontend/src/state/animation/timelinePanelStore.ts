// Whether the Timeline panel (core:timeline, components/timeline/TimelinePanel.tsx) is open: the
// flag its panel binding reads and writes (layout/corePanels.ts).

import {create} from "zustand";

interface TimelinePanelState {
    panelOpen: boolean;
    setPanelOpen: (open: boolean) => void;
}

export const useTimelinePanelStore = create<TimelinePanelState>()((set) => ({
    panelOpen: false,
    setPanelOpen: (open) => set({panelOpen: open}),
}));
