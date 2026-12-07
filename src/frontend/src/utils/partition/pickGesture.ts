// The partition panes' pick rule, one for every mode: the CAMERA has every press (a drag orbits,
// pans or zooms -- the viewport's own controller, the same as the main viewer's), and only a CLICK
// (released within the viewport's tap slop) picks. A click goes to the topology (faces, edges,
// vertices; Alt+click pick-through in any mode) before the viewport's own object selection, which
// keeps cell / body clicks.
//
// No stores, no DOM: node-testable.

import type { TopoKind } from "@/topo/ref";

/** Whether a click in `filter` mode (Alt held or not) is resolved on the topology. */
export function clickGoesToTopology(filter: TopoKind, alt: boolean): boolean {
  return alt || filter !== "solid";
}

/** A click on empty space clears the selection (cells, faces, edges, vertices, input bodies and
 *  ids), as in the main viewer; with Shift / Ctrl (additive) or Alt (pick-through) it keeps it. */
export function emptyClickClears(additive: boolean, alt: boolean, somethingUnder: boolean): boolean {
  return !additive && !alt && !somethingUnder;
}