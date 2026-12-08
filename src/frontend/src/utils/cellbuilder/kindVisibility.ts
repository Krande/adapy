/**
 * Topology Input's per-KIND "Show" toggles: Spaces, Equipment, Openings, and -- for a provider
 * that opts in (`BuilderRefProvider.visibilityKind`) -- a plugin's own ref kinds (Loads,
 * Supports, Modifications, in the Docked UI). Independent of hide/unhide: an item is drawn iff
 * its kind toggle is on AND it is not individually hidden (`applyCellVisibility` /
 * `applyRefVisibility`), and Hide/Unhide-all and per-item hide never touch a kind toggle, nor
 * does a kind toggle ever change the hidden set. Picking and the model tree both read the same
 * rule: a toggled-off kind is never pickable (the mesh is simply not drawn, same as a hidden
 * item -- `pickBuilderMesh`/`pickRefMesh` already filter on `mesh.visible`) but the tree keeps
 * listing it (`kindHidden` on `modelTree.ts`'s nodes), so it can still be found and its toggle
 * turned back on.
 *
 * Pure and store-free, like `include.ts`: the toggle VALUES live in `state/kindVisibilityStore.ts`
 * (a plain persisted store, not this module's concern), handed in here as a lookup. Kept apart
 * from `include.ts`'s `IncludeState` on purpose -- a kind toggle is never a reason an item reads
 * as "excluded" there, and vice versa; the two are orthogonal roles items can be in at once.
 */

import type {BuilderCell} from "@/state/cellbuilder/types";
import type {BuilderRef} from "@/state/cellbuilder/refsSlice";

/** A kind toggle's own key and the label its button/tooltip shows. */
export interface KindToggle {
  key: string;
  label: string;
}

/** The three built-in cell kinds the toggle group covers -- everything `BuilderCell.kind` can be
 *  EXCEPT `"loft"`, which has no toggle of its own (a loft band's visibility follows its own
 *  member, never gated here). Keyed by the cell's own `kind` string, so `cellKindKey` below needs
 *  no translation table of its own. */
export const CELL_KIND_LABELS: Readonly<Record<"cell" | "equipment" | "opening", string>> = {
  cell: "Spaces",
  equipment: "Equipment",
  opening: "Openings",
};

/** `cell`'s own kind-toggle key, or null for a kind this toggle group does not cover at all
 *  (`"loft"`) -- null always reads as "visible, no toggle to ask" (`isKindVisible`'s own guard). */
export function cellKindKey(cell: Pick<BuilderCell, "kind">): string | null {
  return cell.kind === "loft" ? null : cell.kind;
}

/** `ref`'s own kind-toggle key, or null when its provider never opted in
 *  (`BuilderRefProvider.visibilityKind` absent) -- an older provider's refs are simply never
 *  gated, exactly as before this feature existed. */
export function refKindKey(ref: Pick<BuilderRef, "visibilityKind">): string | null {
  return ref.visibilityKind?.key ?? null;
}

/** Is `key` visible -- `true` for `null` (no toggle covers this item at all, see `cellKindKey`/
 *  `refKindKey`) and for a key the map has no entry for (a kind never toggled off is on by
 *  default, the same convention `hiddenCellIds`/`hiddenRefIds` use for "nothing hidden yet"). */
export function isKindVisible(kindVisibility: Readonly<Record<string, boolean>>, key: string | null): boolean {
  return key === null || kindVisibility[key] !== false;
}

/** Every kind toggle the builder's own cells and refs actually call for right now, in a stable
 *  order (Spaces, Equipment, Openings, then each ref provider's own, in the order its refs were
 *  first seen) -- "include each only if the builder draws that kind": a model with no equipment
 *  placed at all offers no "Equipment" toggle, and a Docked UI with no Loads registered offers no
 *  "Loads" toggle either, even though the KEY would otherwise be known. De-duplicated by key (two
 *  providers sharing one key, or Spaces/Equipment/Openings showing only once each regardless of
 *  how many cells of that kind there are). */
export function kindToggles(cells: Readonly<Record<string, BuilderCell>>, refs: readonly BuilderRef[]): KindToggle[] {
  const seen = new Set<string>();
  const out: KindToggle[] = [];
  const add = (key: string | null, label: string | undefined) => {
    if (key === null || seen.has(key) || !label) return;
    seen.add(key);
    out.push({key, label});
  };
  // Spaces/Equipment/Openings first, in that fixed order, each only once (CELL_KIND_LABELS'
  // own key order -- Object.keys on a literal object is insertion order, which is this one).
  for (const key of Object.keys(CELL_KIND_LABELS) as (keyof typeof CELL_KIND_LABELS)[]) {
    if (Object.values(cells).some((c) => cellKindKey(c) === key)) add(key, CELL_KIND_LABELS[key]);
  }
  for (const ref of refs) add(refKindKey(ref), ref.visibilityKind?.label);
  return out;
}
