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

/** Every kind toggle the builder offers, in a stable order: Spaces, Equipment and Openings always,
 *  then the kind of every registered ref provider (`registered`: `registeredVisibilityKinds()`,
 *  handed in so that this module stays free of the store), then any other kind the refs carry. Each
 *  key once, the first label given for it. None depends on the model having an item of the kind, so
 *  a kind can be switched off before there is anything of it: what is added then is hidden, and its
 *  toggle is there to say so. (`cells` plays no part any more; it stays for callers of the two-argument
 *  form.) */
export function kindToggles(
  _cells: Readonly<Record<string, BuilderCell>>,
  refs: readonly BuilderRef[],
  registered: readonly KindToggle[] = [],
): KindToggle[] {
  const out = new Map<string, KindToggle>();
  const add = (kind: KindToggle | undefined) => {
    if (kind?.key && kind.label && !out.has(kind.key)) out.set(kind.key, {key: kind.key, label: kind.label});
  };
  for (const [key, label] of Object.entries(CELL_KIND_LABELS)) add({key, label});
  for (const kind of registered) add(kind);
  for (const ref of refs) add(ref.visibilityKind);
  return [...out.values()];
}
