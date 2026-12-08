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
 *  provider-specific knowledge of SPACE_NAME vs. a face/side id.
 *
 *  A space's NAME is unique only within its own structure, not across the whole doc -- two
 *  structures may each have a space called "deck". `structureName` (the space being deleted
 *  owns -- `BuilderCell.group`) disambiguates: a ref whose own `.structure` names a DIFFERENT,
 *  specific structure is left alone even when its `.space` happens to match; one that leaves
 *  `.structure` blank or `"*"` resolves to whichever structure is asked for, same as before this
 *  field existed. */
export function refIdsForSpace(
  refs: Readonly<Record<string, BuilderRef>>,
  spaceName: string,
  structureName?: string,
): readonly string[] {
  return Object.values(refs)
    .filter((r) => r.space === spaceName && (!r.structure || r.structure === "*" || r.structure === structureName))
    .map((r) => r.id);
}

/** Orders `refIds` for cascade removal: grouped per provider (`ref.owner`), each group in
 *  DESCENDING position -- the provider's own `project()` order, i.e. a ref's index among that
 *  one provider's current refs -- so that removing refs one at a time (`removeRef`, which hands
 *  each to its provider and lets the store re-project before the next) never shifts a later
 *  target's identity out from under a still-pending id.
 *
 *  A positional-key provider (one whose doc rows have no name of their own, so it keys each ref
 *  by its array position, e.g. "#0", "#1", ...) re-projects fresh from whatever rows remain
 *  after every single removal. Deleting ascending hits this: `removeRef("p:#0")` removes row 0,
 *  so row 1 re-projects AS "p:#0"; the next call, `removeRef("p:#1")`, now finds nothing (or
 *  worse, a different row that has shifted into slot 1) -- the second delete silently keeps the
 *  row it meant to remove and may remove the wrong one instead. Deleting from the END backwards
 *  never has this problem: removing the last row never moves any earlier row's position.
 *
 *  Groups are otherwise left in `refIds`' own order (whichever provider's cascade computed them
 *  in); a stale id with no matching ref is left where it was. */
export function orderRefIdsForCascadeRemoval(
  refs: Readonly<Record<string, BuilderRef>>,
  refIds: readonly string[],
): readonly string[] {
  const byOwner = new Map<string, string[]>();
  const noOwner: string[] = [];
  for (const id of refIds) {
    const owner = refs[id]?.owner;
    if (!owner) {
      noOwner.push(id);
      continue;
    }
    const list = byOwner.get(owner);
    if (list) list.push(id);
    else byOwner.set(owner, [id]);
  }

  const out: string[] = [];
  for (const [owner, ids] of byOwner) {
    if (ids.length < 2) {
      out.push(...ids);
      continue;
    }
    // This provider's OWN refs, in projection order, give each ref's current position --
    // the only order a positional-key provider's array index actually follows.
    const ownRefs = Object.values(refs).filter((r) => r.owner === owner);
    const position = new Map(ownRefs.map((r, i) => [r.id, i]));
    const sorted = [...ids].sort((a, b) => (position.get(b) ?? -1) - (position.get(a) ?? -1));
    out.push(...sorted);
  }
  out.push(...noOwner);
  return out;
}

/** Every ref scoped to `structureName` directly (`ref.structure`, never `"*"` -- a ref for
 *  EVERY structure must survive the deletion of just one), OR placed in one of
 *  `spaceNamesInStructure` (the same `.space` rule `refIdsForSpace` uses) -- a ref's own
 *  `structure` column is independently filled in by its provider (e.g. left blank / `"*"`
 *  even while its `space` names a space that happens to belong to the structure being
 *  deleted), so both checks are needed; neither alone would catch every ref the structure's
 *  own cascade (`cellIdsForStructure`) already removes the cells of.
 *
 *  `spaceNamesInStructure` is already scoped to ONE structure's own spaces, but a space NAME is
 *  only unique within its structure -- another structure can have a same-named space of its
 *  own. A ref whose `.space` matches by name but whose `.structure` explicitly names that OTHER
 *  structure is left alone; blank/`"*"` still resolves to `structureName` (same as the
 *  direct-scope check above). */
export function refIdsForStructure(
  refs: Readonly<Record<string, BuilderRef>>,
  structureName: string,
  spaceNamesInStructure: ReadonlySet<string>,
): readonly string[] {
  return Object.values(refs)
    .filter((r) => {
      if (r.structure === structureName && r.structure !== "*") return true;
      if (!r.space || !spaceNamesInStructure.has(r.space)) return false;
      return !r.structure || r.structure === "*" || r.structure === structureName;
    })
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
