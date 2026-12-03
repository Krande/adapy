/**
 * Model panel delete, CASCADING: deleting a Space also deletes every item placed in it
 * (equipment, openings, and a plugin's own loads/supports/modifications that name it);
 * deleting a Structure deletes its spaces, its loft members, and through them all of their
 * own children, plus anything scoped directly to the structure. The point is no orphans:
 * nothing is left "Unassigned" (or, for a ref, un-owned) by a delete that removed the thing
 * it was placed in or scoped to.
 *
 * Pure and store-free, like `include.ts`/`groups.ts`: cells/groups/loftMembers/refs in,
 * the ids to remove out. The caller (`cellsSlice.ts`'s `removeCell`/`blueprintsSlice.ts`'s
 * `removeGroup`) does the actual removal, inside one `beginTransaction`/`endTransaction`
 * pair so the whole cascade is one undo step.
 *
 * Shared definitions a doc sheet row only REFERENCES by name (a blueprint, a condition, a
 * config, a section in the Whitelist) are never touched here at all -- this module only ever
 * names cells (`BuilderCell.id`) and refs (`BuilderRef.id`), never a sheet row.
 */

import type {BuilderCell} from "@/state/cellbuilder/types";
import type {BuilderRef} from "@/state/cellbuilder/refsSlice";
import type {CellGroup} from "./groups";
import {itemCell, itemStructure} from "./include";

/** Every cell placed IN `space` (by `SPACE_NAME`, or geometrically -- `itemCell`'s own rule),
 *  plus `space` itself. `space` must itself be a `"cell"`-kind cell; anything else returns
 *  just its own id (nothing can be "placed in" a non-space). */
export function cellIdsForSpace(cells: Readonly<Record<string, BuilderCell>>, space: BuilderCell): ReadonlySet<string> {
  const ids = new Set<string>([space.id]);
  if (space.kind !== "cell") return ids;
  for (const c of Object.values(cells)) {
    if (c.id !== space.id && itemCell(c, cells)?.id === space.id) ids.add(c.id);
  }
  return ids;
}

/** Every cell `itemStructure` calls part of `structureName` -- its spaces, the equipment and
 *  openings placed in them (geometric or `SPACE_NAME`), anything scoped to the structure
 *  directly (`STRUCTURE_NAME`, in no space), and its loft bands (via their own member's
 *  `STRUCTURE_NAME`). One pass: `itemStructure` already resolves a component scoped to a
 *  structure's own SPACE back to that structure (`itemCell(item, cells)?.group`), so a space
 *  and everything placed in it both match in the SAME filter -- no separate "cascade through
 *  the space" step is needed on top of this one. */
export function cellIdsForStructure(
  cells: Readonly<Record<string, BuilderCell>>,
  groups: readonly CellGroup[],
  loftMembers: readonly {NAME: string; STRUCTURE_NAME?: string}[],
  structureName: string,
): ReadonlySet<string> {
  const ids = new Set<string>();
  for (const c of Object.values(cells)) {
    if (itemStructure(c, cells, groups, loftMembers) === structureName) ids.add(c.id);
  }
  return ids;
}

/** The loft members (by `NAME`, for `removeLoftMember`) whose own `STRUCTURE_NAME` names
 *  `structureName` -- removed as members (their doc entry, not just their band cells, which
 *  `cellIdsForStructure` already covers) alongside the structure itself. */
export function loftMemberNamesForStructure(
  loftMembers: readonly {NAME: string; STRUCTURE_NAME?: string}[],
  structureName: string,
): readonly string[] {
  return loftMembers.filter((m) => m.STRUCTURE_NAME === structureName).map((m) => m.NAME);
}

/** Every ref (a load, a support, a modification, ...) placed in `space`'s name, by its own
 *  `space` field -- set by its provider whenever a space resolved at all, whether the ref is
 *  drawn as the space's own volume or a face/side slab on it (`loadsRefs.ts`/`supportsRefs.ts`'s
 *  own header notes): the one field every provider already keys placement by, so this needs no
 *  provider-specific knowledge of SPACE_NAME vs. a face/side id. */
export function refIdsForSpace(refs: Readonly<Record<string, BuilderRef>>, spaceName: string): readonly string[] {
  return Object.values(refs)
    .filter((r) => r.space === spaceName)
    .map((r) => r.id);
}

/** Every ref scoped to `structureName` directly (`ref.structure`, never `"*"` -- a ref for
 *  EVERY structure must survive the deletion of just one), OR placed in one of
 *  `spaceNamesInStructure` (the same `.space` rule `refIdsForSpace` uses) -- a ref's own
 *  `structure` column is independently filled in by its provider (e.g. left blank / `"*"`
 *  even while its `space` names a space that happens to belong to the structure being
 *  deleted), so both checks are needed; neither alone would catch every ref the structure's
 *  own cascade (`cellIdsForStructure`) already removes the cells of. */
export function refIdsForStructure(
  refs: Readonly<Record<string, BuilderRef>>,
  structureName: string,
  spaceNamesInStructure: ReadonlySet<string>,
): readonly string[] {
  return Object.values(refs)
    .filter((r) => (r.structure === structureName && r.structure !== "*") || (r.space && spaceNamesInStructure.has(r.space)))
    .map((r) => r.id);
}

/** The space NAMEs (not ids) a structure's own cells name, for `refIdsForStructure`'s own
 *  `.space` check. */
export function spaceNamesInStructure(cells: Readonly<Record<string, BuilderCell>>, structureName: string): ReadonlySet<string> {
  const names = new Set<string>();
  for (const c of Object.values(cells)) {
    if (c.kind === "cell" && c.group === structureName) names.add(c.name);
  }
  return names;
}
