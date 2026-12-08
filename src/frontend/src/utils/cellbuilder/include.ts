/**
 * Whether a procedural component is INCLUDED in the build -- the ONE reading of
 * the document's INCLUDE flags, for the Model panel's checkboxes and for any view
 * that draws excluded components differently (dimmed, dashed, hidden).
 *
 * The flags live in the document, nowhere else:
 *   - a space / equipment / opening carries its own `INCLUDE` (the workbook's
 *     INCLUDE column), kept verbatim in `BuilderCell.params`; absent = included,
 *     only an explicit `false` excludes (mirrors `isGroupIncluded`);
 *   - a structure (group) carries `include: false` when left out (the Structures
 *     sheet), see `utils/cellbuilder/groups.ts`;
 *   - a loft member's `INCLUDE: false` still produces its band cells
 *     (`memberToBands`) -- each carries `loft.included = false`, read here the
 *     same way a box's own INCLUDE is, so an excluded loft draws dashed/ghosted
 *     instead of disappearing.
 *
 * A component is BUILT only when it is included itself AND its structure is.
 * The same structure reading (`itemStructure`) says where a component's
 * coordinates are measured from (`itemOrigin`: its structure's origin).
 * Pure functions over the builder's cells and groups -- no store, no scene.
 */

import type {BuilderCell} from "@/state/cellbuilder/types";
import {containingCell, hasStructureOrigins, isGroupIncluded, structureNameToGroup, structureOrigin, type CellGroup} from "./groups";

/** The INCLUDE key as the workbook and the doc spell it. */
export const INCLUDE_KEY = "INCLUDE";

/** The component's own INCLUDE flag: only an explicit `false` excludes. A loft band reads its
 * PARENT MEMBER's flag (carried on the band as `loft.included`, see `memberToBands`) -- a band
 * has no INCLUDE column of its own. */
export function isItemIncluded(item: Pick<BuilderCell, "kind" | "params" | "loft">): boolean {
  if (item.kind === "loft") return item.loft?.included !== false;
  return item.params?.[INCLUDE_KEY] !== false;
}

/** `params` with the INCLUDE flag set: `false` is written, `true` leaves the
 * key out (the doc writer emits `INCLUDE: true` by default, so the two read the
 * same and a never-excluded doc stays as it was). */
export function withInclude(params: Record<string, unknown>, include: boolean): Record<string, unknown> {
  const next = {...params};
  if (include) delete next[INCLUDE_KEY];
  else next[INCLUDE_KEY] = false;
  return next;
}

/** The structure (group) a component belongs to, by what the document says
 * first and by geometry last:
 *   - a space: its own group (`STRUCTURE_NAME`);
 *   - equipment / opening: its `STRUCTURE_NAME` when that names a group, else the
 *     group of the space its `SPACE_NAME` names, else the space it sits in;
 *   - a loft band: its member's `STRUCTURE_NAME`.
 * `undefined` for a component in no structure. */
export function itemStructure(
  item: BuilderCell,
  cells: Record<string, BuilderCell>,
  groups: readonly CellGroup[],
  loftMembers: readonly {NAME: string; STRUCTURE_NAME?: string}[] = [],
): string | undefined {
  if (item.kind === "cell") return item.group;
  if (item.kind === "loft") {
    const member = loftMembers.find((m) => m.NAME === item.loft?.member);
    const name = member?.STRUCTURE_NAME;
    return typeof name === "string" && groups.some((g) => g.name === name) ? name : undefined;
  }
  const own = item.params?.STRUCTURE_NAME;
  if (typeof own === "string" && own.trim() && groups.some((g) => g.name === own)) return own;
  return itemCell(item, cells)?.group;
}

/** The space a component is placed in: the one its `SPACE_NAME` names when it
 * exists IN ITS OWN STRUCTURE (a named seat is scoped the same way `containingCell`'s
 * geometry fallback already is -- a structure's origin must not let another
 * structure's cell with the same name, or at the same local coordinates, resolve
 * instead), else the space under it (the cell it is in, or stands on; among its
 * own structure's when it names one, see `containingCell`). Null for a space
 * itself, a loft band, and a component in no space. */
export function itemCell(item: BuilderCell, cells: Record<string, BuilderCell>): BuilderCell | null {
  if (item.kind === "cell" || item.kind === "loft") return null;
  const named = item.params?.SPACE_NAME;
  if (typeof named === "string" && named) {
    const structure = structureNameToGroup(item.params ?? {});
    const hit = Object.values(cells).find(
      (c) => c.kind === "cell" && c.name === named && (structure === undefined || c.group === structure),
    );
    if (hit) return hit;
  }
  return containingCell(item, Object.values(cells)) ?? null;
}

/** Where a component's coordinates are measured from: its structure's origin
 * (`structureOrigin`), [0, 0, 0] for one in no structure. Its stored box plus
 * this is where it is in the model. */
export function itemOrigin(
  item: BuilderCell,
  cells: Record<string, BuilderCell>,
  groups: readonly CellGroup[],
  loftMembers: readonly {NAME: string; STRUCTURE_NAME?: string}[] = [],
): readonly [number, number, number] {
  if (!hasStructureOrigins(groups)) return [0, 0, 0];
  return structureOrigin(groups, itemStructure(item, cells, groups, loftMembers));
}

/** The components with their boxes moved to where they are in the model (each
 * stored box plus its structure's origin), by id: what model-wide measures read
 * (extents, framing, recentring). The same map when no structure has an origin. */
export function placedCells(
  cells: Record<string, BuilderCell>,
  groups: readonly CellGroup[],
  loftMembers: readonly {NAME: string; STRUCTURE_NAME?: string}[] = [],
): Record<string, BuilderCell> {
  if (!hasStructureOrigins(groups)) return cells;
  const out: Record<string, BuilderCell> = {};
  for (const [id, c] of Object.entries(cells)) {
    const o = itemOrigin(c, cells, groups, loftMembers);
    out[id] = {...c, origin: [c.origin[0] + o[0], c.origin[1] + o[1], c.origin[2] + o[2]]};
  }
  return out;
}

/** How a component stands in the build. */
export type IncludeState =
  /** Built: included itself, in an included structure and space (or none), and -- for a ref --
   * by no plugin's parent rule either. */
  | "included"
  /** Its own INCLUDE is false. */
  | "excluded"
  /** Included itself, but its structure is left out of the build. */
  | "excluded-by-structure"
  /** Included itself and its structure, but the space it is placed in (`itemCell`) has its own
   * INCLUDE false. A space's checkbox writes only the space's own flag -- this is how what
   * is placed in it still draws left out, without its own flag ever being touched. */
  | "excluded-by-space"
  /** Included by every reading core itself does (own flag, structure, space), but a plugin's
   * rule excludes it for a reason core does not know the shape of (e.g. a condition sheet): a
   * ref's own `setIncludeParents` (`refInclude.ts`), or a cell's `setCellIncludeRule` below --
   * equipment, an opening, or any other non-structure, non-loft `BuilderCell`. */
  | "excluded-by-parent";

/** The cell fields a registered `CellIncludeRule` reads -- the cell analogue of `refInclude.ts`'s
 *  `RefInclude`, handed to a plugin's rule by `itemIncludeState` so it can look its own per-item
 *  data (e.g. a Conditions sheet row) up by id or name without this module knowing its shape. */
export interface CellInclude {
  /** The cell's own id -- not read by core itself, only handed on. */
  id?: string;
  /** Its NAME -- what a by-name sheet (a Conditions sheet, say) names it by. */
  name: string;
  kind: BuilderCell["kind"];
}

/** A plugin's rule for a CELL's exclusion by something core does not know the shape of -- the
 *  cell analogue of `refInclude.ts`'s `IncludeParentsRule`/`setIncludeParents` (equipment and
 *  openings name conditions the same way a ref can, excluded when every one they name is
 *  unticked -- this is the seam that rule is applied through, generic over whatever "a parent"
 *  turns out to mean). `true` excludes. Rules are KEYED BY OWNER (`setCellIncludeRule`'s second
 *  argument): a different owner's rule does not replace this one, only the SAME owner's later
 *  call does; every registered owner's rule is tried, and any one of them saying "excluded" is
 *  enough. A rule that throws is caught (`itemIncludeState`) and disables only its own owner,
 *  with one console warning -- never the Model panel's rendering for every other plugin. */
export type CellIncludeRule = (cell: CellInclude) => boolean;

const cellIncludeRules = new Map<string, CellIncludeRule>();

/** A registered rule's owner, when the caller does not care to coexist with another plugin's --
 *  what an old, owner-less call (`setCellIncludeRule(rule)`) is keyed under, so it still behaves
 *  exactly as the single global slot once did AMONG CALLERS THAT ALSO OMIT `owner`: the next such
 *  call still replaces it. A caller that DOES care names its own owner (the Docked UI's
 *  `conditionScope`/`BuildSceneScopeController` pass their own plugin id) to coexist with others
 *  instead. */
const DEFAULT_OWNER = "default";

/** Register (or, with `null`, clear) `owner`'s rule for `itemIncludeState`'s "excluded-by-parent"
 *  on a CELL. Unset by default, so no cell is ever excluded this way until a plugin calls this --
 *  the same default `setIncludeParents` has for refs. `owner` defaults to a shared slot so an
 *  existing one-argument call (`setCellIncludeRule(rule)`) keeps compiling and working exactly as
 *  before this had an owner at all; a caller that wants to coexist with another plugin's rule
 *  names its own. */
export function setCellIncludeRule(rule: CellIncludeRule | null, owner: string = DEFAULT_OWNER): void {
  if (rule) cellIncludeRules.set(owner, rule);
  else cellIncludeRules.delete(owner);
}

/** The component's effective include state -- what a view that dims or hides
 * excluded components should read, and what the Model panel's rows show. */
export function itemIncludeState(
  item: BuilderCell,
  cells: Record<string, BuilderCell>,
  groups: readonly CellGroup[],
  loftMembers: readonly {NAME: string; STRUCTURE_NAME?: string}[] = [],
): IncludeState {
  if (!isItemIncluded(item)) return "excluded";
  const structure = itemStructure(item, cells, groups, loftMembers);
  if (structure && !isGroupIncluded(groups.find((g) => g.name === structure))) return "excluded-by-structure";
  // The space it is placed in (null for a space itself, a loft band, and a component in no
  // space -- `itemCell`'s own doc): its OWN flag only, never cascaded onto this item's.
  const space = itemCell(item, cells);
  if (space && !isItemIncluded(space)) return "excluded-by-space";
  const cell: CellInclude = {id: item.id, name: item.name, kind: item.kind};
  for (const [owner, rule] of cellIncludeRules) {
    let excluded: boolean;
    try {
      excluded = rule(cell);
    } catch (err) {
      // A throwing rule is disabled for ITS OWN owner only -- every other plugin's rule, and
      // core's own reading of every other cell, keeps working.
      cellIncludeRules.delete(owner);
      console.warn(`setCellIncludeRule: the rule registered by "${owner}" threw and has been disabled`, err);
      continue;
    }
    if (excluded) return "excluded-by-parent";
  }
  return "included";
}

/** Is the component built by the next compile? */
export function isItemBuilt(
  item: BuilderCell,
  cells: Record<string, BuilderCell>,
  groups: readonly CellGroup[],
  loftMembers: readonly {NAME: string; STRUCTURE_NAME?: string}[] = [],
): boolean {
  return itemIncludeState(item, cells, groups, loftMembers) === "included";
}

/** How the builder draws a component in include view `view` (state/includeViewStore): hidden, or
 * drawn, faint with dashed edges when it is left out of the build and the view dims those. */
export function includeLook(
  state: IncludeState,
  view: "dimmed" | "included" | "all",
): {visible: boolean; dimmed: boolean} {
  if (state === "included" || view === "all") return {visible: true, dimmed: false};
  return view === "included" ? {visible: false, dimmed: false} : {visible: true, dimmed: true};
}
