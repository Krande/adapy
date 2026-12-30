// The user interfaces a user can pick from, as one list: every registered UI shell, with core's own
// UI listed once per layout it can be drawn in (Classic, Minimal). The picker in the top bar and the
// tool rail, the Options select, the palette and the Desktop menu bar all read this list, so an
// interface is found in the same place under the same name everywhere.

import {
  CORE_UI_SHELL_ID,
  activeUiShellId,
  canSwitchInPlace,
  listUiShells,
  reloadForUiSwitch,
  setActiveUiShell,
  type UiShellSwitchReason,
} from "@/plugins/uiShells";

import {PRESET_PARAM, setStoredPreset, startupPreset, storedPreset, type PresetChoice} from "./presets/presetFlag";

export interface UiChoice {
  /** Stable: the shell's id, and `core:minimal` for core's own UI in the Minimal layout. */
  key: string;
  shellId: string;
  /** The layout of core's own UI; absent for every other shell, which has a layout of its own. */
  preset?: PresetChoice;
  label: string;
  description?: string;
}

export const MINIMAL_UI_KEY = `${CORE_UI_SHELL_ID}:minimal`;

/** Every interface on offer, in the shells' order; Minimal follows Classic. */
export function listUiChoices(): UiChoice[] {
  return listUiShells().flatMap((s): UiChoice[] =>
    s.id === CORE_UI_SHELL_ID
      ? [
          {key: s.id, shellId: s.id, preset: "classic", label: s.label, description: s.description},
          {
            key: MINIMAL_UI_KEY,
            shellId: s.id,
            preset: "minimal",
            label: "Minimal",
            description: "A calm layout: tools in a rail at the left, panels over the 3D view.",
          },
        ]
      : [{key: s.id, shellId: s.id, label: s.label, description: s.description}],
  );
}

/** The key of the interface on screen. */
export function activeUiChoiceKey(): string {
  const shell = activeUiShellId();
  return shell === CORE_UI_SHELL_ID && startupPreset() === "minimal" ? MINIMAL_UI_KEY : shell;
}

/** Does picking `choice` reload the page? The layout of core's own UI is built around the 3D view, so changing it does. */
export function uiChoiceReloads(choice: UiChoice): boolean {
  if (choice.key === activeUiChoiceKey()) return false;
  if (choice.preset && choice.preset !== startupPreset()) return true;
  return choice.shellId !== activeUiShellId() && !canSwitchInPlace(activeUiShellId(), choice.shellId);
}

/** Show the interface `key` from now on. The one on screen and an unknown key change nothing. */
export function pickUiChoice(key: string, reason: UiShellSwitchReason): void {
  const choice = listUiChoices().find((c) => c.key === key);
  if (!choice || key === activeUiChoiceKey()) return;
  if (!choice.preset) {
    setActiveUiShell(choice.shellId, {reason});
    return;
  }
  setStoredPreset(choice.preset);
  if (choice.preset === startupPreset()) {
    setActiveUiShell(choice.shellId, {reason, label: choice.label});
    return;
  }
  setActiveUiShell(choice.shellId, {reload: false});
  // The address's `?preset=` comes before the stored choice, so it goes; where nothing can be
  // stored, the address is the only place that can carry the pick.
  reloadForUiSwitch({[PRESET_PARAM]: storedPreset() === choice.preset ? null : choice.preset});
}
