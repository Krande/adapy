// Whether the Minimal layout's tool rail is shown, kept per browser. Shown unless the user hid it.
//
// Dependency-free apart from zustand, so the commands and Options read it without the layout.

import {create} from "zustand";
import {persist} from "zustand/middleware";

/** The command that hides the rail and brings it back. */
export const RAIL_COMMAND_ID = "core:toggle-minimal-rail";

interface RailState {
  hidden: boolean;
  setRailHidden: (hidden: boolean) => void;
}

export const useRailStore = create<RailState>()(
  persist((set) => ({hidden: false, setRailHidden: (hidden) => set({hidden})}), {
    name: "ada.minimal.rail",
    partialize: (s) => ({hidden: s.hidden}),
    // A malformed stored value shows the rail.
    merge: (stored, current) => ({...current, hidden: (stored as {hidden?: unknown} | undefined)?.hidden === true}),
  }),
);
