// P5 -- display groups: named sets of cells (and faces) shown, hidden, isolated or ghosted, with
// Abaqus's Boolean ops over what is displayed (replace / add / remove / intersect).
//
// SAVED, they are ordinary saved groups (`utils/groups/savedGroups.ts`, the scope's shared
// `_groups/groups.json`), so a display group is shared and listed like any other. A topology
// member is the saved-group wire shape as it is -- no new schema, so viewers that do not know it
// read and write it back unchanged:
//
//   { target: <the partition's SOURCE model: file or node>,
//     element: "topo:<kind>@<x>,<y>,<z>[;n=<nx>,<ny>,<nz>]",   // the entity's LOCATOR
//     path: [] }
//
// Elsewhere such a member names its source model (a group load opens that model) and an element
// no tree row has (so it is reported unplaced). In the partition mode the locator is resolved
// against the current build (`locate`), ambiguity failing loudly.
//
// No three.js, no stores: node-testable.

import type { GroupMember, GroupMemberTarget } from "@/utils/groups/savedGroups";

import type { TopoKind, TopoLocator, Vec3 } from "./ref";

export type DisplayOp = "replace" | "add" | "remove" | "intersect";

/** Which cells are hidden, and which ghosted (drawn see-through, not pickable). */
export interface CellView {
  readonly hidden: ReadonlySet<number>;
  readonly ghost: ReadonlySet<number>;
}

export const EMPTY_VIEW: CellView = { hidden: new Set(), ghost: new Set() };

/** Apply a display-group op to what is displayed (every cell not hidden). */
export function applyDisplayOp(all: readonly number[], view: CellView, group: Iterable<number>, op: DisplayOp): CellView {
  const g = new Set(group);
  const shown = new Set(all.filter((c) => !view.hidden.has(c)));
  let next: Set<number>;
  switch (op) {
    case "replace":
      next = new Set(all.filter((c) => g.has(c)));
      break;
    case "add":
      next = new Set([...shown, ...all.filter((c) => g.has(c))]);
      break;
    case "remove":
      next = new Set([...shown].filter((c) => !g.has(c)));
      break;
    case "intersect":
      next = new Set([...shown].filter((c) => g.has(c)));
      break;
  }
  return { hidden: new Set(all.filter((c) => !next.has(c))), ghost: new Set([...view.ghost].filter((c) => next.has(c))) };
}

export function isolateCells(all: readonly number[], cells: Iterable<number>): CellView {
  return applyDisplayOp(all, EMPTY_VIEW, cells, "replace");
}

export function hideCells(view: CellView, cells: Iterable<number>): CellView {
  const hidden = new Set(view.hidden);
  for (const c of cells) hidden.add(c);
  return { hidden, ghost: view.ghost };
}

export function showCells(view: CellView, cells: Iterable<number>): CellView {
  const s = new Set(cells);
  return { hidden: new Set([...view.hidden].filter((c) => !s.has(c))), ghost: new Set([...view.ghost].filter((c) => !s.has(c))) };
}

/** Ghost every cell but `cells` (Abaqus-style "ghost isolate": the rest stays as context). */
export function ghostOthers(all: readonly number[], view: CellView, cells: Iterable<number>): CellView {
  const keep = new Set(cells);
  return { hidden: new Set([...view.hidden].filter((c) => !keep.has(c))), ghost: new Set(all.filter((c) => !keep.has(c))) };
}

export function toggleGhost(view: CellView, cells: Iterable<number>): CellView {
  const ghost = new Set(view.ghost);
  for (const c of cells) {
    if (ghost.has(c)) ghost.delete(c);
    else ghost.add(c);
  }
  return { hidden: view.hidden, ghost };
}

/** Hide the cells whose centroid is nearer the eye than `depth` along the view ray (Abaqus-like
 *  "hide cells in front"); `depthOf` returns a centroid's distance along the view direction. */
export function hideInFront(view: CellView, centroids: ReadonlyMap<number, Vec3>, depthOf: (p: Vec3) => number, depth: number): CellView {
  const front: number[] = [];
  for (const [id, c] of centroids) if (depthOf(c) < depth) front.push(id);
  return hideCells(view, front);
}

export function sameView(a: CellView, b: CellView): boolean {
  const eq = (x: ReadonlySet<number>, y: ReadonlySet<number>) => x.size === y.size && [...x].every((v) => y.has(v));
  return eq(a.hidden, b.hidden) && eq(a.ghost, b.ghost);
}

// --- saved groups --------------------------------------------------------------------------------

const PREFIX = "topo:";
const KINDS: readonly TopoKind[] = ["solid", "face", "edge", "vertex"];

const num = (v: number) => String(+v.toPrecision(9));

/** The `element` string a topology member carries: its locator. */
export function encodeTopoElement(loc: TopoLocator): string {
  const p = loc.point.map(num).join(",");
  return loc.normal ? `${PREFIX}${loc.kind}@${p};n=${loc.normal.map(num).join(",")}` : `${PREFIX}${loc.kind}@${p}`;
}

/** The locator in a member's `element`, or null when it is not a topology member. */
export function decodeTopoElement(element: string | null | undefined): TopoLocator | null {
  if (!element || !element.startsWith(PREFIX)) return null;
  const m = /^topo:([a-z]+)@([^;]+)(?:;n=(.+))?$/.exec(element);
  if (!m || !KINDS.includes(m[1] as TopoKind)) return null;
  const vec = (s: string): Vec3 | null => {
    const v = s.split(",").map(Number);
    return v.length === 3 && v.every(Number.isFinite) ? [v[0], v[1], v[2]] : null;
  };
  const point = vec(m[2]);
  if (!point) return null;
  const normal = m[3] ? vec(m[3]) : null;
  if (m[3] && !normal) return null;
  return normal ? { kind: m[1] as TopoKind, point, normal } : { kind: m[1] as TopoKind, point };
}

export function topoMember(target: GroupMemberTarget, loc: TopoLocator): GroupMember {
  return { target, element: encodeTopoElement(loc), path: [] };
}

export function isTopoMember(m: GroupMember): boolean {
  return decodeTopoElement(m.element) !== null;
}

/** The locators of a saved group's topology members (others are left out). */
export function topoLocatorsOf(members: readonly GroupMember[]): TopoLocator[] {
  return members.map((m) => decodeTopoElement(m.element)).filter((l): l is TopoLocator => l !== null);
}
