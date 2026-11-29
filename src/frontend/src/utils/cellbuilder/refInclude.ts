/**
 * Whether a plugin's REF (a load/modification/support box, `state/cellbuilder/refsSlice.ts`) is
 * taken by the build -- the ref analogue of `utils/cellbuilder/include.ts`'s `itemIncludeState`
 * for a cell/equipment/opening, and meant to be read the same way: a view that dims or hides what
 * the build leaves out reads this, not `ref.include` alone.
 *
 * `BuilderRef.structure` already names the group a ref belongs to (`"*"` for every structure, or
 * absent for none). `BuilderRef.space` names a space cell the same way a cell's own `SPACE_NAME`
 * does (`itemCell`, include.ts) -- read only when `cells` is given, since an older caller (or one
 * with no cells to hand) still gets the structure-only reading it always has.
 *
 * `setIncludeParents` is the seam for a reason core does not know the shape of at all: a plugin
 * (a plugin's "Condition" sheet, say: a ref names conditions, left out when every one it names is
 * unticked) registers a rule, and `refIncludeState` folds its answer in as "excluded-by-parent" --
 * core never reads or stores a condition itself. Pending a contract version bump at merge
 * (additive); feature-detect with `typeof setIncludeParents === "function"`.
 */

import type {BuilderCell} from "@/state/cellbuilder/types";
import {isItemIncluded, type IncludeState} from "./include";
import {isGroupIncluded, type CellGroup} from "./groups";

/** The ref fields `refIncludeState` reads. */
export type RefInclude = {
  /** `owner:key` (`BuilderRef.id`) -- not read by core itself, but handed on to a registered
   *  `setIncludeParents` rule so a plugin can look its own per-ref data up by it. */
  id?: string;
  /** Whether the build takes the ref ITSELF (drawn faint, or dropped, when not). */
  include: boolean;
  /** The structure (group) it belongs to, `"*"` for every structure, or absent for none. */
  structure?: string;
  /** The space cell it belongs to, by name (`BuilderRef.space`). */
  space?: string;
};

/** A plugin's rule for a ref's exclusion by a parent core does not know about. Read
 *  synchronously on every `refIncludeState` call -- cheap, no store of its own. At most one rule
 *  registered at a time: a later `setIncludeParents` replaces an earlier one. */
export type IncludeParentsRule = (ref: RefInclude) => boolean;

let includeParentsRule: IncludeParentsRule | null = null;

/** Register (or, with `null`, clear) the plugin's rule for `refIncludeState`'s
 *  "excluded-by-parent". Unset by default, so no ref is ever excluded this way until a plugin
 *  calls this. */
export function setIncludeParents(rule: IncludeParentsRule | null): void {
  includeParentsRule = rule;
}

/** How a ref stands in the build -- the same states as a cell's `IncludeState`
 * (`utils/cellbuilder/include.ts`), checked in this order:
 *   - `"excluded"`: the ref's own `include` is false;
 *   - `"excluded-by-structure"`: it names a structure (not `"*"`) that is left out of the build
 *     (`group.include === false`);
 *   - `"excluded-by-space"`: it names a space (`cells` given) whose own INCLUDE is false;
 *   - `"excluded-by-parent"`: `setIncludeParents`'s rule excludes it;
 *   - `"included"`: everything else -- a ref naming `"*"` or no structure/space is included
 *     regardless of any group's or cell's own state, since it belongs to none of them in
 *     particular. */
export function refIncludeState(
  ref: RefInclude,
  groups: readonly CellGroup[],
  cells?: Readonly<Record<string, BuilderCell>>,
): IncludeState {
  if (!ref.include) return "excluded";
  const name = ref.structure;
  if (name && name !== "*") {
    const group = groups.find((g) => g.name === name);
    if (!isGroupIncluded(group)) return "excluded-by-structure";
  }
  if (cells && ref.space) {
    const space = Object.values(cells).find((c) => c.kind === "cell" && c.name === ref.space);
    if (space && !isItemIncluded(space)) return "excluded-by-space";
  }
  if (includeParentsRule?.(ref)) return "excluded-by-parent";
  return "included";
}
