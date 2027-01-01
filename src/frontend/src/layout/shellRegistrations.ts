// What a UI shell's plugin has registered: commands, shortcuts, HUDs over the view. The layout keeps what
// it had before its shell came up apart from what the shell's own chrome registers as its modules load,
// which goes when the shell does (`installShell` in `./ComposedLayout`).

import type {RegisteredUiShell, UiShellSpec} from "@/plugins/uiShells";

import {commandsOwnedBy, type RegisteredCommand} from "./commands";
import {CORE_PANEL_OWNER} from "./corePanelIds";
import {shortcutsOwnedBy, type RegisteredShortcut} from "./shortcuts";
import {viewportOverlaysOwnedBy, type ViewportOverlaySpec} from "./viewportOverlays";

export interface ShellRegistrations {
  commands: RegisteredCommand[];
  shortcuts: RegisteredShortcut[];
  overlays: (ViewportOverlaySpec & {owner: string})[];
}

/** The plugin a shell's own registrations are kept under; null for core's shells. */
export function shellOwner(spec: UiShellSpec | null): string | null {
  const owner = (spec as Partial<RegisteredUiShell> | null)?.pluginId;
  return owner && owner !== CORE_PANEL_OWNER ? owner : null;
}

export function registrationsOf(owner: string): ShellRegistrations {
  return {
    commands: commandsOwnedBy(owner),
    // A command's own key is the command's: it comes back with it.
    shortcuts: shortcutsOwnedBy(owner).filter((s) => !s.id.startsWith("cmd:")),
    overlays: viewportOverlaysOwnedBy(owner),
  };
}

/** What `spec`'s plugin has registered now: a shell's baseline, read without changing anything. */
export function shellBaseline(spec: UiShellSpec | null): ShellRegistrations | null {
  const owner = shellOwner(spec);
  return owner ? registrationsOf(owner) : null;
}

let boot: {spec: UiShellSpec; regs: ShellRegistrations | null} | null = null;

/** Note the baseline of the shell the page opens in, before its chrome loads. */
export function noteBootBaseline(spec: UiShellSpec): void {
  boot = {spec, regs: shellBaseline(spec)};
}

/** The baseline noted for `spec`, once: a later mount of the same shell takes its own. */
export function bootBaseline(spec: UiShellSpec | null): ShellRegistrations | null | undefined {
  if (!boot || boot.spec !== spec) return undefined;
  const {regs} = boot;
  boot = null;
  return regs;
}
