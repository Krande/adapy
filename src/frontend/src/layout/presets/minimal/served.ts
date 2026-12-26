// Whether the Minimal layout is what this page draws. It dresses core's own UI only: a composed UI
// shell brings its own header, modes and arrangement, and keeps them.

import {CORE_UI_SHELL_ID, activeUiShellId} from "@/plugins/uiShells";

import {COMPACT_QUERY, mediaMatches} from "../../breakpoints";
import {startupPreset} from "../presetFlag";

/** Core's own UI is on screen: the only one the "Layout" choice is about. */
export const layoutChoiceApplies = (): boolean => activeUiShellId() === CORE_UI_SHELL_ID;

export const minimalServed = (): boolean => layoutChoiceApplies() && startupPreset() === "minimal";

/** The tool rail is part of this page: the Minimal layout, not on a phone (which has the tab bar). */
export const railServed = (): boolean => minimalServed() && !mediaMatches(COMPACT_QUERY);
