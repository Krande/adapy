// What Shift+H hides of a topology selection: the picked cells, the cells of picked faces (both
// cells of an internal face), and nothing for edges or vertices (they are not drawn objects of
// their own). Pure.

import type { TopoIndex } from "@/topo/model";
import type { TopoRef } from "@/topo/ref";

export function cellsToHide(index: TopoIndex, items: readonly TopoRef[]): number[] {
  const owner = index.model.owner;
  const out = new Set<number>();
  for (const r of items) {
    if (r.owner !== owner) continue;
    if (r.kind === "solid" && index.cell(Number(r.id))) out.add(Number(r.id));
    else if (r.kind === "face") for (const c of index.face(Number(r.id))?.cells ?? []) out.add(c);
  }
  return [...out].sort((a, b) => a - b);
}

/** Whether a key press is Shift+H outside a text field (what hides the selection). */
export function isHideKey(e: Pick<KeyboardEvent, "key" | "shiftKey" | "ctrlKey" | "metaKey" | "altKey" | "target">): boolean {
  const t = e.target as { tagName?: string; isContentEditable?: boolean } | null;
  if (t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.tagName === "SELECT" || t.isContentEditable)) return false;
  return e.shiftKey && !e.ctrlKey && !e.metaKey && !e.altKey && e.key.toLowerCase() === "h";
}
