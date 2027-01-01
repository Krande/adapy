// The Minimal preset's elements: what its rail (a tab bar on a phone) and its selection bar draw,
// as one small typed list. Fit all and Home are not among them: Shift+A and the palette have Fit all.
//
// A STAND-IN. This list is local to the Minimal preset and deliberately small: it says, per
// element, what it runs (a core command or a core panel's toggle), its label, icon, group and
// shortcut, and nothing more. It is not public API, and is meant to be replaced by a general
// element contract shared by every preset. Until then, keep it data only: no components, no
// stores, so `node --test` reads it without a browser.

import {CORE_COMMAND_IDS as C} from "../../coreCommandIds";
import {CORE_PANEL_IDS as P} from "../../corePanelIds";

/** Which of the preset's places an element is drawn in. */
export type MinimalGroup =
  /** The rail, top: getting a model in. */
  | "file"
  /** The rail: panels about the model. */
  | "panels"
  /** The rail: tools on the canvas. */
  | "tools"
  /** The rail: visibility. */
  | "visibility"
  /** The rail: server panels, where the classic UI offers them. */
  | "server"
  /** The rail, bottom. */
  | "system"
  /** The selection bar. */
  | "selection";

/** The icon an element is drawn with (`./icons`). */
export type MinimalIcon =
  | "open"
  | "tree"
  | "properties"
  | "section"
  | "measure"
  | "show-all"
  | "storage"
  | "simulations"
  | "settings"
  | "help"
  | "fit-selection"
  | "hide"
  | "isolate"
  | "clear";

export interface MinimalElement {
  /** Stable id: the `data-testid` is `minimal-tool-<id>`. */
  id: string;
  label: string;
  /** A core command it runs (`CORE_COMMAND_IDS`). */
  commandId?: string;
  /** A core panel it opens and closes (`CORE_PANEL_IDS`). */
  panelId?: string;
  /** A sheet of the preset's own it opens and closes (not a registered panel). */
  sheet?: "section" | "measure" | "help";
  icon: MinimalIcon;
  group: MinimalGroup;
  /** The core shortcut id whose keys the tooltip names (`coreShortcutKeys`); the keys follow the user's bindings. */
  shortcut?: string;
  /** Kept in the phone's tab bar (the rest go under "More"). */
  phone?: boolean;
}

/** Everything the preset draws, top to bottom within each group. */
export const MINIMAL_ELEMENTS: readonly MinimalElement[] = [
  // Rail. A panel's button has the panel's title (`corePanels`). Open offers a project, online storage and this computer where the server lists scopes;
  // elsewhere it runs the open (the upload in a viewer with a server but no scopes), as before.
  {id: "open", label: "Open a model", commandId: C.openFile, icon: "open", group: "file", shortcut: C.openFile, phone: true},
  {id: "tree", label: "Selection tree", panelId: P.tree, icon: "tree", group: "panels", shortcut: "core:tree-focus", phone: true},
  {id: "properties", label: "Object info", panelId: P.objectInfo, icon: "properties", group: "panels", phone: true},
  {id: "section", label: "Section", sheet: "section", icon: "section", group: "tools", phone: true},
  // Measure arms the Distance tool and opens the measuring options as a small sheet (not the Scene panel).
  {id: "measure", label: "Measure", sheet: "measure", icon: "measure", group: "tools", shortcut: C.measure},
  {id: "show-all", label: "Show all", commandId: C.showAll, icon: "show-all", group: "visibility", shortcut: C.showAll},
  // Not drawn where Open offers its choices (online storage is one of them).
  {id: "storage", label: "Storage", panelId: P.storage, icon: "storage", group: "server"},
  {id: "simulations", label: "Simulation runs", panelId: P.simulations, icon: "simulations", group: "server"},
  {id: "settings", label: "Settings", panelId: P.settings, icon: "settings", group: "system"},
  {id: "help", label: "Help", sheet: "help", icon: "help", group: "system"},
  // Selection bar (Object info is the rail's element, drawn there too).
  {id: "fit-selection", label: "Fit selection", commandId: C.fitSelection, icon: "fit-selection", group: "selection", shortcut: C.fitSelection},
  {id: "hide", label: "Hide", commandId: C.hideSelected, icon: "hide", group: "selection", shortcut: C.hideSelected},
  {id: "isolate", label: "Isolate (hide others)", commandId: C.hideOthers, icon: "isolate", group: "selection", shortcut: C.hideOthers},
  {id: "clear", label: "Clear selection", commandId: C.clearSelection, icon: "clear", group: "selection"},
];

/** The rail's groups, top to bottom; a line is drawn between groups. "system" sits at the rail's foot. */
export const RAIL_GROUPS: readonly MinimalGroup[] = ["file", "panels", "tools", "visibility", "server", "system"];

/** The element `id`; throws for an id the list does not have (a typo in the preset). */
export function minimalElement(id: string): MinimalElement {
  const e = MINIMAL_ELEMENTS.find((x) => x.id === id);
  if (!e) throw new Error(`minimal preset: no element "${id}"`);
  return e;
}

/** The elements of `group`, in list order. */
export function elementsIn(group: MinimalGroup): MinimalElement[] {
  return MINIMAL_ELEMENTS.filter((e) => e.group === group);
}

/** The elements of the phone's tab bar, and the rest of the rail's (under "More"). */
export function phoneTabs(): {tabs: MinimalElement[]; more: MinimalElement[]} {
  const rail = RAIL_GROUPS.flatMap(elementsIn);
  return {tabs: rail.filter((e) => e.phone), more: rail.filter((e) => !e.phone)};
}

/** The tooltip of an element: its label, and its keys when it has some ("Fit (Shift+A)"). */
export function elementTitle(e: Pick<MinimalElement, "label">, keys?: string | null): string {
  return keys ? `${e.label} (${keys})` : e.label;
}

/** How the section chip words the working plane: "Section: X @ 1.20 m" (the model's units taken as metres). */
export function sectionChipText(axisLabel: string, position: number, enabled: boolean): string {
  const at = Number.isFinite(position) ? `${position.toFixed(2)} m` : "?";
  return `Section: ${axisLabel} @ ${at}${enabled ? "" : " (off)"}`;
}

/** The selection bar's name: the object's name for one, "N selected" for more. */
export function selectionLabel(count: number, name: string | null): string {
  if (count === 1 && name) return name;
  return `${count} selected`;
}
