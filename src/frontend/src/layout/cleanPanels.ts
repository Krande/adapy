// Clean panels: an optional, minimal panel chrome (off by default, the user's, `LayoutPrefs.cleanPanels`).
//
// With it on, a panel's header shows its title only (a window's title bar is then a drag strip end to
// end): the header buttons -- float, dock, move, pop out, minimise, pin, close -- are not drawn.
// Nothing becomes unreachable. Every one of them is
//
//   * in the header's right-click menu (a window's title bar, a group's tab strip or tab, a column
//     card's heading row), which is there in normal mode too, and
//   * in the command palette, as "<action>: <panel>" (`usePanelActionCommands`), while the panel's
//     header is on screen.
//
// Normal mode is unchanged apart from the right-click menu.

import { useEffect, useRef } from "react";
import { useStore } from "zustand";

import { layoutStore } from "./layoutStore";
import type { LayoutPrefs } from "./layout";
import type { PanelAction, PanelId, PanelMenuItem } from "./panel";

/** Is clean-panel mode on. */
export function cleanPanelsOn(prefs: Pick<LayoutPrefs, "cleanPanels"> = layoutStore.getState().prefs): boolean {
  return prefs.cleanPanels === true;
}

/** Turn clean-panel mode on or off (persisted with the user's layout prefs). */
export function setCleanPanels(on: boolean): void {
  layoutStore.getState().setCleanPanels(on);
}

/** `cleanPanelsOn()`, re-rendering when it changes. */
export function useCleanPanels(): boolean {
  return useStore(layoutStore, (s) => cleanPanelsOn(s.prefs));
}

const noop = () => {};

/**
 * A header's actions as the items of its right-click menu: each action an item, an action with a
 * menu (Move to...) a submenu of its items, a toggle marked when on, then Close.
 */
export function panelMenuItems(actions: readonly PanelAction[], onClose?: () => void): PanelMenuItem[] {
  const out: PanelMenuItem[] = actions.map((a) =>
    a.menu
      ? { id: a.id, label: a.label, run: noop, disabled: a.disabled, items: a.menu }
      : { id: a.id, label: a.label, run: a.run, disabled: a.disabled, current: a.pressed },
  );
  if (onClose) out.push({ id: "close", label: "Close", run: onClose });
  return out;
}

/** One palette command per runnable item (a submenu's items each as "<menu>: <item>"), for panel `title`. */
export function panelActionEntries(
  panelId: PanelId,
  title: string,
  items: readonly PanelMenuItem[],
): { id: string; label: string; run: () => void }[] {
  const out: { id: string; label: string; run: () => void }[] = [];
  for (const it of items) {
    if (it.disabled) continue;
    if (it.items) {
      let sub: readonly PanelMenuItem[] = [];
      try {
        sub = typeof it.items === "function" ? it.items() : it.items;
      } catch {
        sub = [];
      }
      for (const s of sub) {
        if (s.disabled || s.current || s.items) continue;
        out.push({ id: `panel-action:${panelId}:${it.id}:${s.id}`, label: `${it.label}: ${s.label} (${title})`, run: s.run });
      }
      continue;
    }
    out.push({ id: `panel-action:${panelId}:${it.id}`, label: `${it.label}: ${title}`, run: it.run });
  }
  return out;
}

/** The owner the panel-action commands are registered under. */
export const PANEL_ACTION_COMMANDS_OWNER = "core:panel-actions";

/**
 * While a panel's header is mounted, its actions are palette commands too ("Float in a window:
 * Console", "Move: Right of the view (Console)", "Close: Console"), so a clean header's actions are
 * reachable without the mouse. Re-registered only when the set of labels changes; removed on unmount.
 */
export function usePanelActionCommands(panelId: PanelId | undefined, title: string | undefined, items: readonly PanelMenuItem[]): void {
  const entries = panelId && title ? panelActionEntries(panelId, title, items) : [];
  const runs = useRef(new Map<string, () => void>());
  runs.current = new Map(entries.map((e) => [e.id, e.run]));
  const signature = entries.map((e) => `${e.id}\u0000${e.label}`).join("\u0001");
  useEffect(() => {
    const target = sink;
    if (!signature || !target) return;
    const ids: string[] = [];
    for (const part of signature.split("\u0001")) {
      const [id, label] = part.split("\u0000");
      ids.push(id);
      target.registerCommand(
        { id, label, group: "Panel actions", keywords: ["panel", "window", "dock", "float"], run: () => runs.current.get(id)?.() },
        PANEL_ACTION_COMMANDS_OWNER,
      );
    }
    return () => {
      for (const id of ids) target.unregisterCommand(id);
    };
  }, [signature]);
}

/** Where the panel-action commands go: the command registry, which hands itself over when it loads. */
export interface PanelActionCommandSink {
  registerCommand(spec: { id: string; label: string; group: string; keywords: readonly string[]; run(): void }, owner: string): void;
  unregisterCommand(id: string): void;
}
// Handed over by `./commands` rather than imported from here: the registry's module graph reaches the
// stores (and three.js), which a light panel's header must not pull into its chunk.
let sink: PanelActionCommandSink | null = null;

/** The command registry hands itself over (`./commands`, at load). */
export function setPanelActionCommandSink(next: PanelActionCommandSink | null): void {
  sink = next;
}
