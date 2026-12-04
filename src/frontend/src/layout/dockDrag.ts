// Dragging a panel -- a floating window by its title bar, a docked panel by its
// tab or header -- onto a zone to dock it there.
//
// A zone that takes a drop renders an element carrying `DROP_ATTR` (its zone
// id) while a drag is on. Every move hit-tests the pointer with
// `document.elementsFromPoint`, which sees through the dragged window to what is
// under it; the drop docks into the zone found there. Nothing is re-parented:
// docking is a document change, and React draws the panel in its new place.
//
// A target may also carry `DROP_INDEX_ATTR`, the position a drop there inserts
// at (a tab in a strip); with an axis (`DROP_AXIS_ATTR`), past the middle of
// the target along it the position after. A node of the split grid carries
// `DROP_EDGES_ATTR` instead: the drop splits it at the edge nearest the pointer,
// or, in the middle of a group, stacks the panel in it.
//
// A vanilla zustand store, so the drop targets re-render while the window's own
// drag handlers stay plain functions.

import { createStore } from "zustand/vanilla";

import type { PanelId, ZoneId } from "./panel";
import { uiFrozen } from "./uiFreeze";

/** On a drop target: the zone a drop there docks into. */
export const DROP_ATTR = "data-layout-drop";
/** On a drop target: the position in its zone a drop there inserts at. */
export const DROP_INDEX_ATTR = "data-layout-drop-index";
/** On an indexed drop target: `x` or `y`, the axis its positions run along. */
export const DROP_AXIS_ATTR = "data-layout-drop-axis";
/**
 * On a drop target of the split grid: `"edges"` (a drop near an edge splits it
 * there; elsewhere it is no target) or `"all"` (a drop splits it at the nearest
 * edge, and its middle stacks the panel in it).
 */
export const DROP_EDGES_ATTR = "data-layout-drop-edges";

export type DropEdge = "left" | "right" | "top" | "bottom" | "center";

/** Where a drop lands: a zone, the position in it (null: at the end), and for a grid node, its edge. */
export interface DropTarget {
  zone: ZoneId;
  index: number | null;
  edge?: DropEdge;
}

export interface DockDragState {
  /** The panel whose window is being dragged. */
  panel: PanelId | null;
  /** The zone under the pointer, if it takes the drop. */
  over: ZoneId | null;
  /** The position in `over` a drop inserts at; null at the end. */
  index: number | null;
  /** The edge of `over` a drop splits at, or its middle. */
  edge?: DropEdge | null;
}

export const dockDragStore = createStore<DockDragState>()(() => ({ panel: null, over: null, index: null, edge: null }));

/** The middle of a node that stacks: this fraction of its width and height. */
const CENTER = 0.4;
/** How far in from its edges a node that only splits takes a drop, as a fraction of its size. */
const EDGE_BAND = 0.25;

/**
 * How deep a node's edge drop zones are, per kind of node: a fraction of the node's size along
 * that axis, clamped to a range in px, so a zone scales with what it splits but neither vanishes
 * on a small group nor becomes a slab across a large view.
 *
 * The conventions this follows (dockable editors and docking libraries): an edge zone of 20-25 %
 * of the TARGET panel, not of the window (dockview's default activation size is 20 %, golden-layout
 * and FlexLayout use 25 %), with the rest of a group its centre, which stacks the panel there as a
 * tab; a translucent preview of where the panel lands (half the target at an edge, all of it in
 * the centre); and a drag threshold of a few px before any of it shows.
 *
 *   - `edges`: the view, which only splits (its middle is free to float a window over). Its zones
 *     were a quarter of the view each way -- a quarter of the height across the whole width at the
 *     top and the bottom; now a fifth, and at most 96 px deep.
 *   - `all`: a group of the grid. A quarter of it each way, 24 to 120 px, and never more than 40 %,
 *     so a centre is always left to stack into.
 */
export const DOCK_ZONE_GEOMETRY = {
  edges: { fraction: 0.2, min: 32, max: 96, cap: 0.5 },
  all: { fraction: 0.25, min: 24, max: 120, cap: 0.4 },
} as const;

/** The pointer travel, in px, before dragging a window by its title bar starts docking (tabs use the same). */
export const DOCK_DRAG_THRESHOLD_PX = 5;

/** The depth of a node's edge zone along an axis `size` px long. */
export function edgeZoneDepth(size: number, mode: "edges" | "all"): number {
  const g = DOCK_ZONE_GEOMETRY[mode];
  return Math.min(Math.max(g.fraction * size, g.min), g.max, g.cap * size);
}

/**
 * Where in a node `w` x `h` px a pointer at (`x`, `y`) -- px from the node's top left -- drops.
 * An edge when the pointer is within that edge's zone (`edgeZoneDepth`); in a corner, where two
 * zones meet, the one the pointer is deeper inside, relative to its depth. Outside every zone:
 * `"all"` its middle (`"center"`), `"edges"` nowhere (null). Pure: the drop-zone geometry.
 */
export function dropEdgeIn(x: number, y: number, w: number, h: number, mode: "edges" | "all"): DropEdge | null {
  if (!(w > 0) || !(h > 0)) return null;
  const dx = edgeZoneDepth(w, mode);
  const dy = edgeZoneDepth(h, mode);
  const candidates: [DropEdge, number][] = [
    ["left", x / dx],
    ["right", (w - x) / dx],
    ["top", y / dy],
    ["bottom", (h - y) / dy],
  ];
  let best: [DropEdge, number] | null = null;
  for (const c of candidates) if (c[1] < 1 && (!best || c[1] < best[1])) best = c;
  if (best) return best[0];
  return mode === "all" ? "center" : null;
}

/**
 * Where in a node a pointer at (`rx`, `ry`) -- its position as fractions of
 * the node's width and height -- drops. `"all"`: its middle when within it,
 * else the nearest edge. `"edges"`: the nearest edge within `EDGE_BAND` of it,
 * else nowhere (null), so the rest of the node is free to float a panel over.
 *
 * Kept for callers that have only fractions; the hit test (`dropTargetAt`) now uses the node's
 * size in px (`dropEdgeIn`).
 */
export function edgeAt(rx: number, ry: number, mode: "edges" | "all"): DropEdge | null {
  if (mode === "all" && Math.abs(rx - 0.5) <= CENTER / 2 && Math.abs(ry - 0.5) <= CENTER / 2) return "center";
  const d: [DropEdge, number][] = [
    ["left", rx],
    ["right", 1 - rx],
    ["top", ry],
    ["bottom", 1 - ry],
  ];
  const [edge, dist] = d.reduce((a, b) => (b[1] < a[1] ? b : a));
  return mode === "edges" && dist > EDGE_BAND ? null : edge;
}

/** The minimal element surface the hit test reads. */
export interface DropCandidate {
  closest?(selector: string): {
    getAttribute(name: string): string | null;
    getBoundingClientRect?(): { left: number; top: number; width: number; height: number };
  } | null;
}

/** The first drop target among `elements` (topmost first, as `elementsFromPoint` lists them), at pointer `x`, `y`. */
export function dropTargetAt(elements: readonly DropCandidate[], x = 0, y = 0): DropTarget | null {
  for (const el of elements) {
    const target = el.closest?.(`[${DROP_ATTR}]`);
    const zone = target?.getAttribute(DROP_ATTR);
    if (!target || !zone) continue;
    const edges = target.getAttribute(DROP_EDGES_ATTR);
    if (edges === "edges" || edges === "all") {
      const r = target.getBoundingClientRect?.();
      if (!r || r.width <= 0 || r.height <= 0) continue;
      const edge = dropEdgeIn(x - r.left, y - r.top, r.width, r.height, edges);
      if (!edge) continue;
      return { zone, index: null, edge };
    }
    const raw = target.getAttribute(DROP_INDEX_ATTR);
    let index = raw === null ? null : Number.parseInt(raw, 10);
    if (index !== null && Number.isNaN(index)) index = null;
    const axis = index !== null ? target.getAttribute(DROP_AXIS_ATTR) : null;
    const r = axis === "x" || axis === "y" ? target.getBoundingClientRect?.() : undefined;
    if (r && index !== null && (axis === "y" ? y > r.top + r.height / 2 : x > r.left + r.width / 2)) index += 1;
    return { zone, index };
  }
  return null;
}

/** The zone of the first drop target among `elements` (topmost first, as `elementsFromPoint` lists them). */
export function dropZoneAt(elements: readonly DropCandidate[]): ZoneId | null {
  return dropTargetAt(elements)?.zone ?? null;
}

type Hit = (x: number, y: number) => ZoneId | DropTarget | null;

function hitTest(x: number, y: number): DropTarget | null {
  if (typeof document === "undefined" || !document.elementsFromPoint) return null;
  return dropTargetAt(document.elementsFromPoint(x, y), x, y);
}

const asTarget = (t: ZoneId | DropTarget | null): DropTarget | null => (typeof t === "string" ? { zone: t, index: null } : t);

/** The pointer moved while `panel`'s window is dragged. */
export function moveDockDrag(panel: PanelId, x: number, y: number, hit: Hit = hitTest): void {
  // A frozen layout (`./uiFreeze`) has no drop targets.
  if (uiFrozen()) return;
  const s = dockDragStore.getState();
  if (s.panel !== panel) {
    // The targets render on the first move; they can be hit from the next.
    dockDragStore.setState({ panel, over: null, index: null, edge: null });
    return;
  }
  const t = asTarget(hit(x, y));
  const over = t?.zone ?? null;
  const index = t?.index ?? null;
  const edge = t?.edge ?? null;
  if (over !== s.over || index !== s.index || edge !== (s.edge ?? null)) dockDragStore.setState({ over, index, edge });
}

/** The drag ended: where the window was dropped, if anywhere. */
export function endDockDragAt(x: number, y: number, hit: Hit = hitTest): DropTarget | null {
  const was = dockDragStore.getState().panel;
  const target = was && !uiFrozen() ? asTarget(hit(x, y)) : null;
  dockDragStore.setState({ panel: null, over: null, index: null, edge: null });
  return target;
}

/** The drag was abandoned. */
export function cancelDockDrag(): void {
  dockDragStore.setState({ panel: null, over: null, index: null, edge: null });
}

/** The drag ended: the zone the window was dropped on, if any. */
export function endDockDrag(x: number, y: number, hit: Hit = hitTest): ZoneId | null {
  return endDockDragAt(x, y, hit)?.zone ?? null;
}

/** A mouse or touch event's pointer position. */
export function pointerOf(e: unknown): { x: number; y: number } | null {
  const m = e as { clientX?: number; clientY?: number; changedTouches?: ArrayLike<{ clientX: number; clientY: number }> };
  if (typeof m.clientX === "number" && typeof m.clientY === "number") return { x: m.clientX, y: m.clientY };
  const t = m.changedTouches?.[0];
  return t ? { x: t.clientX, y: t.clientY } : null;
}
