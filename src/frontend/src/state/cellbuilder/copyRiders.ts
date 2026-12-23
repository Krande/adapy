/**
 * What the two COPY actions share (duplicateSlice.ts, mirrorSlice.ts).
 *
 * Owns: how a copy is named, whole-member loft copies, pointing a copied item's SPACE_NAME at the
 * copied space, the ticked/unticked rider kinds of a draft, and calling a plugin's rider so that one
 * that throws never stops the copy. Pure over the builder's state shapes; the slices own the store.
 */

import type {CellGroup} from "@/utils/cellbuilder/groups";
import {groupToStructureName} from "@/utils/cellbuilder/groups";
import type {LoftMemberDoc} from "@/utils/cellbuilder/loft";
import {nextFreeName} from "@/utils/cellbuilder/names";
import {engineLoftProfile} from "./loftProfile";
import {regenLoftMemberCells} from "./loftCells";
import type {CellBuilderState} from "./state";
import type {BuilderCell} from "./types";

/** One rider kind a panel shows a checkbox for: something the open draft could carry along. */
export interface CopyRiderKind {
  /** "equipments" | "openings" | a registered plugin rider's own id. */
  id: string;
  label: string;
  count: number;
  enabled: boolean;
}

/** `name` without a trailing `_NN` -- the stem `nextFreeName` numbers again for the copy. */
export function nameStem(name: string): string {
  const m = /^(.*)_\d+$/.exec(name);
  return m ? m[1] : name;
}

/** A draft's unticked kinds after ticking or unticking `id`; undefined when none is left. */
export function toggleRider(disabled: readonly string[] | undefined, id: string, enabled: boolean): string[] | undefined {
  const next = new Set(disabled ?? []);
  if (enabled) next.delete(id);
  else next.add(id);
  return next.size ? [...next] : undefined;
}

/** `copy` with its SPACE_NAME pointed at the copied space, when `spaceNames` (original name ->
 *  copy's name) has the space it names; else `copy` itself. */
export function retargetSpaceName(copy: BuilderCell, spaceNames: ReadonlyMap<string, string>): BuilderCell {
  const named = copy.params?.SPACE_NAME;
  const to = typeof named === "string" ? spaceNames.get(named) : undefined;
  return to === undefined ? copy : {...copy, params: {...copy.params, SPACE_NAME: to}};
}

/** The STRUCTURE_NAME of a space, or null for one in the open -- a rider context's `structure`. */
export function spaceStructure(space: Pick<BuilderCell, "group"> | undefined): string | null {
  return groupToStructureName(space?.group) ?? null;
}

interface PluginRider<C> {
  id: string;
  count(ctx: C): number;
  apply(ctx: C): Readonly<Record<string, unknown>>;
}

/** `rider.count(ctx)`; 0 when it throws. */
export function riderCount<C>(tag: string, rider: PluginRider<C>, ctx: C): number {
  try {
    return rider.count(ctx);
  } catch (err) {
    console.warn(`[${tag}] rider "${rider.id}" count() threw -- treated as 0`, err);
    return 0;
  }
}

/** The doc extras after `rider.apply(ctx)`; the ones it was given when it throws. */
export function applyRider<C extends {docExtras: Readonly<Record<string, unknown>>}>(
  tag: string,
  rider: PluginRider<C>,
  ctx: C,
): Readonly<Record<string, unknown>> {
  try {
    return rider.apply(ctx);
  } catch (err) {
    console.warn(`[${tag}] rider "${rider.id}" apply() threw -- its rows were not carried over`, err);
    return ctx.docExtras;
  }
}

/** Whether the selected engine owns one structure per loft member (`loft_profile.owns_structure`):
 *  a copied member then gets a structure of its own, since two members can never share one. */
export function ownsLoftStructure(s: Pick<CellBuilderState, "engines" | "selectedEngine">): boolean {
  return Boolean(engineLoftProfile(s.engines, s.selectedEngine)?.owns_structure);
}

export interface LoftState {
  cells: Record<string, BuilderCell>;
  loftMembers: LoftMemberDoc[];
  groups: CellGroup[];
}

/** `st` with a copy of the whole loft member `source` (every bay) under the next free name, and the
 *  ids of the copy's band cells. `reshape` changes the copied member (a mirror's reflection).
 *
 *  With `ownStructure` the copy gets a new structure, which carries over everything the source group
 *  had -- its origin, include and any extra per-group column another tool wrote -- so it is a real
 *  copy of the original's structure, not a blank one at the model origin. Without, the copy stays in
 *  the original's structure, as a copied space does. */
export function copyLoftMember(
  st: LoftState,
  source: LoftMemberDoc,
  ownStructure: boolean,
  reshape: (member: LoftMemberDoc) => LoftMemberDoc = (m) => m,
): LoftState & {bandIds: string[]} {
  const name = nextFreeName(nameStem(source.NAME), st.loftMembers.map((m) => ({name: m.NAME})));
  let copy: LoftMemberDoc = {...reshape(source), NAME: name};
  let groups = st.groups;
  const group = source.STRUCTURE_NAME ? groups.find((g) => g.name === source.STRUCTURE_NAME) : undefined;
  if (ownStructure && group) {
    const groupName = nextFreeName(nameStem(group.name), groups);
    groups = [...groups, {...group, name: groupName}];
    copy = {...copy, STRUCTURE_NAME: groupName};
  }
  const cells = regenLoftMemberCells(st.cells, copy);
  const bandIds = Object.values(cells)
    .filter((c) => c.kind === "loft" && c.loft?.member === name)
    .map((c) => c.id);
  return {cells, groups, loftMembers: [...st.loftMembers, copy], bandIds};
}
