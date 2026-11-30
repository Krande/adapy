// A plugin's own rider kind for the builder's Mirror panel (plugin API, see `@/viewer-core`'s own
// changelog for the version this landed in): e.g. a shell plugin's per-space config rows, carried
// over to a mirrored copy alongside the builder's own equipment/openings riders. Feature-detectable:
// an older core has no `registerBuilderMirrorRiders`, so a caller checks
// `typeof registerBuilderMirrorRiders === "function"` (or, importing the whole module,
// `"registerBuilderMirrorRiders" in VC`) before calling it.
//
// A thin module-level registry, by id (registering an id again replaces its rider) -- same shape
// as the builder cell-menu items (`./builderCellMenuItems.ts`): the Mirror panel asks for the
// present riders' counts only while open, never kept live, so this stays dependency-free and
// `@/viewer-core` re-exports it directly instead of through `@/viewer-core/app`.

import type {
  BuilderMirrorRider,
  BuilderMirrorRiderContext,
} from "./registryTypes/scene";

export type { BuilderMirrorRider, BuilderMirrorRiderContext };

const riders = new Map<string, BuilderMirrorRider>();

/** Offer `rider`'s rows on the builder's Mirror panel; returns the unregister. Registering the
 *  same id again replaces the earlier rider. */
export function registerBuilderMirrorRiders(rider: BuilderMirrorRider): () => void {
  if (!rider.id) {
    console.warn("[builder mirror] rider registered without an id -- ignored");
    return () => {};
  }
  riders.set(rider.id, rider);
  return () => {
    if (riders.get(rider.id) === rider) riders.delete(rider.id);
  };
}

/** Unregister the mirror rider of `id`, if any. */
export function releaseBuilderMirrorRiders(id: string): void {
  riders.delete(id);
}

/** Every registered rider, for the Mirror panel/mirrorSlice to query. */
export function builderMirrorRiders(): BuilderMirrorRider[] {
  return [...riders.values()];
}

/** Clear every registered rider -- for unit tests only. */
export function resetBuilderMirrorRiders(): void {
  riders.clear();
}
