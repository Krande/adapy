// A plugin's own rider kind for the builder's Duplicate panel (twin of `./builderMirrorRiders.ts`):
// e.g. a shell plugin's per-space rows (Modifications, Supports, Loads), carried over to a
// duplicated space copy alongside the builder's own equipment/openings riders. Feature-detectable:
// a caller checks `typeof registerBuilderDuplicateRiders === "function"` before calling it.
//
// Thin module-level registry, by id (registering an id again replaces the earlier rider), kept
// dependency-free so `@/viewer-core` re-exports it directly.

import type {
  BuilderDuplicateRider,
  BuilderDuplicateRiderContext,
} from "./registryTypes/scene";

export type { BuilderDuplicateRider, BuilderDuplicateRiderContext };

const riders = new Map<string, BuilderDuplicateRider>();

/** Offer `rider`'s rows on the builder's Duplicate panel; returns the unregister. Registering the
 *  same id again replaces the earlier rider. */
export function registerBuilderDuplicateRiders(rider: BuilderDuplicateRider): () => void {
  if (!rider.id) {
    console.warn("[builder duplicate] rider registered without an id -- ignored");
    return () => {};
  }
  riders.set(rider.id, rider);
  return () => {
    if (riders.get(rider.id) === rider) riders.delete(rider.id);
  };
}

/** Unregister the duplicate rider of `id`, if any. */
export function releaseBuilderDuplicateRiders(id: string): void {
  riders.delete(id);
}

/** Every registered duplicate rider, for the Duplicate panel/duplicateSlice to query. */
export function builderDuplicateRiders(): BuilderDuplicateRider[] {
  return [...riders.values()];
}

/** Clear every registered duplicate rider -- for unit tests only. */
export function resetBuilderDuplicateRiders(): void {
  riders.clear();
}
