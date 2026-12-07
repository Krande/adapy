// Hide / show the partition mode's left-hand panel (core:partition): its dock column narrowed to a
// strip, so the Studio view -- and the three pane windows in it -- take the width. Narrowed, not
// collapsed: a collapsed group unmounts its panels, and this one holds the panes and their binding
// (the panel shows only a "show" button while narrow). Remembered per viewer in localStorage. A
// toolbar button and the "\" key toggle it.

import { useSyncExternalStore } from "react";

import { CORE_PANEL_IDS } from "@/layout/corePanelIds";
import { classicDoc, updateClassic } from "@/layout/presets/classicShell";
import { gridOf, updateGrid } from "@/layout/reducers";
import { COLLAPSED_PX, groupOf, type FixedSize, type GridNode } from "@/layout/splitTree";
import { layoutStore } from "@/layout/layoutStore";

export const SIDE_HIDDEN_KEY = "ada.partition.sideHidden.v1";
export const SIDE_TOGGLE_KEY = "\\";

/** The partition panel's dock group in the current layout, or null (floated, or not docked). */
function group() {
  try {
    return groupOf(gridOf(classicDoc()), CORE_PANEL_IDS.partition);
  } catch {
    return null;
  }
}

/** The column's width while hidden: the layout's collapsed-strip width. */
export const SIDE_STRIP_PX = COLLAPSED_PX;
/** The width it comes back to when nothing better is known (the Desktop partition grid's). */
const SHOWN: FixedSize = { px: 360, min: 260, max: 640 };
const SHOWN_KEY = "ada.partition.sideShown.v1";

/** Is a column this wide the hidden strip? */
export const isStrip = (f: FixedSize | undefined) => !!f && f.px <= SIDE_STRIP_PX + 2;

export function sideHidden(): boolean {
  return isStrip(group()?.fixed);
}

/** `node` with group `id`'s fixed size replaced. */
export function withFixed(node: GridNode, id: string, fixed: FixedSize): GridNode {
  if (node.kind === "group") return node.id === id ? { ...node, fixed } : node;
  if (node.kind === "split") return { ...node, children: node.children.map((c) => withFixed(c, id, fixed)) };
  return node;
}

function shownSize(): FixedSize {
  try {
    const v = JSON.parse(localStorage.getItem(SHOWN_KEY) ?? "null") as FixedSize | null;
    if (v && v.px > SIDE_STRIP_PX + 2) return v;
  } catch {
    // none kept
  }
  return SHOWN;
}

/** Narrow (or widen back) the panel's dock column; false when it is not in a fixed-width dock. */
export function setSideHidden(hidden: boolean, remember = true): boolean {
  const g = group();
  if (!g?.fixed) return false;
  if (hidden === isStrip(g.fixed)) return true;
  if (hidden) {
    try {
      localStorage.setItem(SHOWN_KEY, JSON.stringify(g.fixed));
    } catch {
      // not kept
    }
  }
  const fixed = hidden ? { px: SIDE_STRIP_PX, min: SIDE_STRIP_PX, max: g.fixed.max } : shownSize();
  updateClassic((d) => updateGrid(d, (grid) => withFixed(grid, g.id, fixed)));
  if (remember) {
    try {
      localStorage.setItem(SIDE_HIDDEN_KEY, hidden ? "1" : "0");
    } catch {
      // not kept
    }
  }
  return true;
}

export function toggleSide(): boolean {
  return setSideHidden(!sideHidden());
}

/** What this viewer chose last, or null. */
export function savedSideHidden(): boolean | null {
  try {
    const v = localStorage.getItem(SIDE_HIDDEN_KEY);
    return v === "1" ? true : v === "0" ? false : null;
  } catch {
    return null;
  }
}

/** Whether the panel is hidden now, re-rendering when the layout changes. */
export function useSideHidden(): boolean {
  return useSyncExternalStore(
    (cb) => layoutStore.subscribe(cb),
    sideHidden,
    () => false,
  );
}

/** Is `e` the toggle key ("\" alone), outside text fields? */
export function isSideToggleKey(e: Pick<KeyboardEvent, "key" | "ctrlKey" | "metaKey" | "altKey" | "target">): boolean {
  const t = e.target as { tagName?: string; isContentEditable?: boolean } | null;
  if (t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.tagName === "SELECT" || t.isContentEditable)) return false;
  return e.key === SIDE_TOGGLE_KEY && !e.ctrlKey && !e.metaKey && !e.altKey;
}
