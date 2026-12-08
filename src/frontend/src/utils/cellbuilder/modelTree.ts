/**
 * The Model panel's TREE: the procedural model's components arranged the way the
 * panel's "View" option asks -- flat, or as the structure tree.
 *
 * Pure: builder cells + groups in, nodes out. The panel (core's `ComponentList`
 * and a shell's own copy) renders the nodes; nothing here knows the store.
 *
 *   flat   every component, in document order (the list as it always was)
 *   tree   Structure -> space -> the equipment and openings placed in it;
 *          components in no space under "Unassigned"
 *
 * Components in no structure gather under "No structure". The structure layer is
 * left out altogether while the model defines no structure (then the tree starts
 * at the spaces).
 *
 * A group row carries the ids of everything under it (select / frame, and a
 * gathering row's cascade) and an include MARK for its checkbox: a structure's
 * and a space's are that row's OWN INCLUDE alone (the Structures sheet; the
 * workbook's INCLUDE column on the space itself) -- ticking it never touches
 * what is placed in it, which keeps its own flag and is read as
 * "excluded-by-structure"/"excluded-by-space" instead (utils/cellbuilder/include).
 * Only a gathering row with no component of its own ("No structure",
 * "Unassigned", a refs' trailing row) shows the cascade over the own flags of
 * what it holds -- on, off, or mixed.
 *
 * A plugin's refs (state/cellbuilder/refsSlice.ts), when given, hang off the group
 * rows as `refs`, not among `children`: a ref goes under its space when it names a
 * space cell, else under its structure, else (a ref for every structure, "*", or for
 * a structure the model does not have) under a trailing "All structures" row. In the
 * flat view, which has no group rows, a ref that names a space hangs off that space's
 * own row (`ItemNode.refs`), and the rest gather under a trailing "Other" row. A panel
 * that draws no refs draws the tree as it was.
 */

import type {BuilderCell} from "@/state/cellbuilder/types";
import type {BuilderRef} from "@/state/cellbuilder/refsSlice";
import {isGroupIncluded, type CellGroup} from "./groups";
import {isItemIncluded, itemCell, itemIncludeState, itemStructure, type IncludeState} from "./include";
import {cellKindKey, refKindKey} from "./kindVisibility";

export type ModelView = "flat" | "tree";

export const MODEL_VIEWS: readonly {id: ModelView; label: string; hint: string}[] = [
  {id: "flat", label: "Flat", hint: "Every component in one list"},
  {id: "tree", label: "Structure tree", hint: "Each structure, its spaces, and what is placed in each space"},
];

export const DEFAULT_MODEL_VIEW: ModelView = "flat";

export function isModelView(v: unknown): v is ModelView {
  return v === "flat" || v === "tree";
}

/** A remembered view, including the two grouped views this panel once had
 * ("structure", "cell"): both read as the structure tree. */
export function modelViewFromStored(raw: unknown): ModelView {
  if (isModelView(raw)) return raw;
  return raw === "structure" || raw === "cell" ? "tree" : DEFAULT_MODEL_VIEW;
}

/** What a group row's checkbox shows. */
export type IncludeMark = "on" | "off" | "mixed";

export interface ItemNode {
  type: "item";
  key: string;
  cell: BuilderCell;
  /** The component's effective state (own flag and its structure's). */
  state: IncludeState;
  depth: number;
  /** Topology Input's own kind toggle (Spaces/Equipment/Openings) is OFF for this item right now
   *  (`ModelTreeInput.kindVisible`, 1.48.0) -- independent of `state`: a row stays listed either
   *  way, so it can still be found and the toggle turned back on; only the 3D view and picking
   *  drop it entirely. False when `kindVisible` is not given at all (an older caller: every item
   *  reads as kind-visible, exactly as before this field existed). */
  kindHidden: boolean;
  /** The plugins' refs placed under this row (a space's, in the flat view); absent when none. */
  refs?: RefNode[];
}

export interface GroupNode {
  type: "group";
  key: string;
  /** structure: a defined structure; none: "No structure"; cell: a space;
   * unassigned: a structure's components placed in no space; all: the plugins' refs
   * for every structure or for one the model lacks; other: the refs in the flat view. */
  kind: "structure" | "none" | "cell" | "unassigned" | "all" | "other";
  label: string;
  group: CellGroup | null;
  cell: BuilderCell | null;
  /** The structure this row is in or is (undefined under "No structure"). */
  structure: string | undefined;
  /** Every component under the row, at any depth. */
  itemIds: string[];
  include: IncludeMark;
  /** For dimming: "excluded-by-structure" for everything inside a left-out structure. */
  state: IncludeState;
  /** As `ItemNode.kindHidden` -- only a `kind: "cell"` row (a space) is ever gated this way; every
   *  other group kind (structure, "No structure", "Unassigned", the trailing rows) is never an
   *  item in its own right, so always false. */
  kindHidden: boolean;
  depth: number;
  children: ModelNode[];
  /** The plugins' refs placed under this row, after its children; absent when none. */
  refs?: RefNode[];
}

/** A plugin's ref in the tree, under a group row's `refs`. */
export interface RefNode {
  type: "ref";
  key: string;
  ref: BuilderRef;
  /** As `ItemNode.kindHidden`, read off the ref's own provider (`BuilderRef.visibilityKind`). */
  kindHidden: boolean;
  depth: number;
}

export type ModelNode = ItemNode | GroupNode;

export interface ModelTreeInput {
  cells: Record<string, BuilderCell>;
  groups: readonly CellGroup[];
  loftMembers?: readonly {NAME: string; STRUCTURE_NAME?: string}[];
  /** The plugins' refs, placed as `refs` on the group rows. */
  refs?: readonly BuilderRef[];
  /** Topology Input's own kind toggles (1.48.0): is the kind `key` names on right now --
   *  `utils/cellbuilder/kindVisibility.ts`'s `isKindVisible`, usually handed a live read of
   *  `kindVisibilityStore.ts`. Omitted: every item reads as kind-visible (`kindHidden: false`
   *  throughout), exactly as before this field existed -- a caller that has not wired the toggle
   *  group in at all still gets a tree with nothing new to explain. */
  kindVisible?: (key: string) => boolean;
}

export const NO_STRUCTURE_LABEL = "No structure";
export const UNASSIGNED_LABEL = "Unassigned";
export const ALL_STRUCTURES_LABEL = "All structures";
export const OTHER_LABEL = "Other";

const KIND_RANK: Record<BuilderCell["kind"], number> = {cell: 0, loft: 1, equipment: 2, opening: 3};

/** The cascade mark over components' OWN include flags. */
export function cascadeMark(items: readonly Pick<BuilderCell, "kind" | "params" | "loft">[]): IncludeMark {
  let on = 0;
  for (const it of items) if (isItemIncluded(it)) on++;
  if (on === items.length) return "on";
  if (on === 0) return "off";
  return "mixed";
}

/** The ids of every component under a node (an item is its own). */
export function nodeItemIds(node: ModelNode): string[] {
  return node.type === "item" ? [node.cell.id] : node.itemIds;
}

function buildCellTree(view: ModelView, input: ModelTreeInput): ModelNode[] {
  const {cells, groups} = input;
  const loftMembers = input.loftMembers ?? [];
  const all = Object.values(cells);
  // `null` (a loft cell -- cellKindKey's own guard) never reads as hidden, whatever `kindVisible`
  // says: there is no toggle for it to ask.
  const kindVisible = input.kindVisible ?? (() => true);
  const cellKindHidden = (c: BuilderCell): boolean => {
    const key = cellKindKey(c);
    return key !== null && !kindVisible(key);
  };
  const item = (c: BuilderCell, depth: number): ItemNode => ({
    type: "item",
    key: `item:${c.id}`,
    cell: c,
    state: itemIncludeState(c, cells, groups, loftMembers),
    kindHidden: cellKindHidden(c),
    depth,
  });
  if (view === "flat") return all.map((c) => item(c, 0));

  const byStructure = new Map<string | undefined, BuilderCell[]>();
  for (const c of all) {
    const s = itemStructure(c, cells, groups, loftMembers);
    const list = byStructure.get(s);
    if (list) list.push(c);
    else byStructure.set(s, [c]);
  }
  const ordered = (list: BuilderCell[]) =>
    list.map((c, i) => ({c, i})).sort((a, b) => KIND_RANK[a.c.kind] - KIND_RANK[b.c.kind] || a.i - b.i).map((x) => x.c);

  const structureChildren = (members: BuilderCell[], structure: string | undefined, depth: number, dimmed: boolean): ModelNode[] => {
    const state: IncludeState = dimmed ? "excluded-by-structure" : "included";
    const spaces = members.filter((c) => c.kind === "cell");
    // A loft band is never "placed in a space" (itemCell returns null for one) -- under the
    // "one loft per structure: the structure row IS the loft" model it is a PEER of the
    // structure's spaces, not a stray component gathered under "Unassigned" the way an
    // unplaced equipment/opening is.
    const loftBands = members.filter((c) => c.kind === "loft");
    const rest = members.filter((c) => c.kind !== "cell" && c.kind !== "loft");
    const placed = new Set<string>();
    const nodes: ModelNode[] = spaces.map((space) => {
      const inside = rest.filter((c) => itemCell(c, cells)?.id === space.id);
      for (const c of inside) placed.add(c.id);
      return {
        type: "group",
        key: `cell:${space.id}`,
        kind: "cell",
        label: space.name,
        group: null,
        cell: space,
        structure,
        itemIds: [space.id, ...inside.map((c) => c.id)],
        // The space's OWN flag alone -- never a cascade over what's placed in it, as a
        // structure's checkbox already was.
        include: isItemIncluded(space) ? "on" : "off",
        state: dimmed ? "excluded-by-structure" : itemIncludeState(space, cells, groups, loftMembers),
        kindHidden: cellKindHidden(space),
        depth,
        children: ordered(inside).map((c) => item(c, depth + 1)),
      } satisfies GroupNode;
    });
    for (const band of ordered(loftBands)) nodes.push(item(band, depth));
    const loose = ordered(rest.filter((c) => !placed.has(c.id)));
    if (loose.length) {
      nodes.push({
        type: "group",
        key: `unassigned:${structure ?? ""}`,
        kind: "unassigned",
        label: UNASSIGNED_LABEL,
        group: null,
        cell: null,
        structure,
        itemIds: loose.map((c) => c.id),
        include: cascadeMark(loose),
        state,
        kindHidden: false,
        depth,
        children: loose.map((c) => item(c, depth + 1)),
      });
    }
    return nodes;
  };

  // No structure defined at all: the structure layer says nothing, leave it out.
  if (groups.length === 0) return structureChildren(all, undefined, 0, false);

  const out: ModelNode[] = [];
  for (const g of groups) {
    const members = byStructure.get(g.name) ?? [];
    const included = isGroupIncluded(g);
    out.push({
      type: "group",
      key: `structure:${g.name}`,
      kind: "structure",
      label: g.name,
      group: g,
      cell: null,
      structure: g.name,
      itemIds: members.map((c) => c.id),
      include: included ? "on" : "off",
      state: included ? "included" : "excluded-by-structure",
      kindHidden: false,
      depth: 0,
      children: structureChildren(members, g.name, 1, !included),
    });
  }
  const loose = byStructure.get(undefined) ?? [];
  if (loose.length) {
    out.push({
      type: "group",
      key: "structure:",
      kind: "none",
      label: NO_STRUCTURE_LABEL,
      group: null,
      cell: null,
      structure: undefined,
      itemIds: loose.map((c) => c.id),
      include: cascadeMark(loose),
      state: "included",
      kindHidden: false,
      depth: 0,
      children: structureChildren(loose, undefined, 1, false),
    });
  }
  return out;
}

/** Hang the plugins' refs off the rows of `nodes` (see the header). */
function placeRefs(view: ModelView, nodes: ModelNode[], refs: readonly BuilderRef[], kindVisible: (key: string) => boolean): ModelNode[] {
  if (!refs.length) return nodes;
  const refKindHidden = (ref: BuilderRef): boolean => {
    const key = refKindKey(ref);
    return key !== null && !kindVisible(key);
  };
  const add = (row: GroupNode | ItemNode, ref: BuilderRef) => {
    (row.refs ??= []).push({type: "ref", key: `ref:${ref.id}`, ref, kindHidden: refKindHidden(ref), depth: row.depth + 1});
  };
  const trailing = (kind: "all" | "other", label: string, list: readonly BuilderRef[]): GroupNode => {
    const on = list.filter((r) => r.include).length;
    const row: GroupNode = {
      type: "group",
      key: `${kind}:`,
      kind,
      label,
      group: null,
      cell: null,
      structure: undefined,
      itemIds: [],
      include: on === list.length ? "on" : on === 0 ? "off" : "mixed",
      state: "included",
      kindHidden: false,
      depth: 0,
      children: [],
    };
    for (const r of list) add(row, r);
    return row;
  };
  if (view === "flat") {
    // No group rows: a space's own row takes the refs that name it.
    const spaceRows = new Map<string, ItemNode>();
    for (const n of nodes) if (n.type === "item" && n.cell.kind === "cell" && !spaceRows.has(n.cell.name)) spaceRows.set(n.cell.name, n);
    const other: BuilderRef[] = [];
    for (const ref of refs) {
      const row = ref.space ? spaceRows.get(ref.space) : undefined;
      if (row) add(row, ref);
      else other.push(ref);
    }
    return other.length ? [...nodes, trailing("other", OTHER_LABEL, other)] : nodes;
  }

  const spaces = new Map<string, GroupNode>();
  const structures = new Map<string, GroupNode>();
  const walk = (list: readonly ModelNode[]) => {
    for (const n of list) {
      if (n.type !== "group") continue;
      if (n.kind === "cell" && n.cell && !spaces.has(n.cell.name)) spaces.set(n.cell.name, n);
      if (n.kind === "structure" && n.group) structures.set(n.group.name, n);
      walk(n.children);
    }
  };
  walk(nodes);
  const everywhere: BuilderRef[] = [];
  for (const ref of refs) {
    const row = (ref.space ? spaces.get(ref.space) : undefined)
      ?? (ref.structure && ref.structure !== "*" ? structures.get(ref.structure) : undefined);
    if (row) add(row, ref);
    else everywhere.push(ref);
  }
  return everywhere.length ? [...nodes, trailing("all", ALL_STRUCTURES_LABEL, everywhere)] : nodes;
}

export function buildModelTree(view: ModelView, input: ModelTreeInput): ModelNode[] {
  return placeRefs(view, buildCellTree(view, input), input.refs ?? [], input.kindVisible ?? (() => true));
}
