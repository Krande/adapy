// The cells a partition-mode pick may hit, in one place for every pick (click, Alt pick-through,
// hover, box, the plane tool) and both topology panes (partition cells, input bodies).
//
// A cell is out when it is not drawn: hidden by the partition view (`view.hidden`, the cells'
// own Shift+H), ghosted (faded, unpickable by design), hidden in the pane's viewport (the input
// pane's Shift+H, the Scene tree's eye, Hide others / Show complement: the viewport's state, not
// the store's), or the cell of an ignored body while "Select ignored" is off.

import type { TopoIndex } from "@/topo/model";
import type { ObjectRef, ObjectVisibilityReader } from "@/viewport/api/viewportApi";

export interface PickableOptions {
  /** Cells hidden by the partition view. */
  readonly hidden?: ReadonlySet<number>;
  /** Cells drawn faded (ghosts): not picked. */
  readonly ghost?: ReadonlySet<number>;
  /** The viewport object that draws a cell (a partition cell's, an input cell's body). */
  readonly refOf?: (cell: number) => ObjectRef | undefined;
  /** The pane viewport's visibility; null / absent when nothing in it is hidden. */
  readonly visibility?: ObjectVisibilityReader | null;
  /** Whether a cell belongs to an ignored body that is not selectable now. */
  readonly ignored?: (cell: number) => boolean;
}

export function pickableCells(cells: Iterable<number>, o: PickableOptions = {}): Set<number> {
  const out = new Set<number>();
  // Many cells share one body (an input body's faces): ask the viewport once per object.
  const seen = new Map<string, boolean>();
  const shownInViewport = (cell: number): boolean => {
    if (!o.visibility || !o.refOf) return true;
    const ref = o.refOf(cell);
    if (!ref) return true;
    const key = `${ref.model}\u0000${ref.id}`;
    let v = seen.get(key);
    if (v === undefined) {
      v = o.visibility(ref.model, ref.id, ref.node) !== "hidden";
      seen.set(key, v);
    }
    return v;
  };
  for (const c of cells) {
    if (o.hidden?.has(c) || o.ghost?.has(c)) continue;
    if (o.ignored?.(c)) continue;
    if (!shownInViewport(c)) continue;
    out.add(c);
  }
  return out;
}

/** The edges an edge / vertex pick may take: those on a face of a pickable cell (an edge a hidden
 *  cell shares with a shown one stays, as it is still drawn). */
export function pickableEdges(index: TopoIndex, cells: ReadonlySet<number>): number[] {
  return index.model.edges.filter((ed) => ed.faces.some((f) => (index.face(f)?.cells ?? []).some((c) => cells.has(c)))).map((ed) => ed.id);
}
