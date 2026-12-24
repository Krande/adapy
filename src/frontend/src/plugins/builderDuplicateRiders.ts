// A plugin's own rider kind for the builder's Duplicate panel, the counterpart of
// `./builderMirrorRiders.ts`: rows a plugin keeps per space, carried over to the space's copy
// alongside the builder's own equipment and openings. Feature-detectable: an older core has no
// `registerBuilderDuplicateRiders`, so a caller checks
// `typeof registerBuilderDuplicateRiders === "function"` before calling it.

import type {BuilderDuplicateRider, BuilderDuplicateRiderContext} from "./registryTypes/scene";
import {createRiderRegistry} from "./riderRegistry";

export type {BuilderDuplicateRider, BuilderDuplicateRiderContext};

const registry = createRiderRegistry<BuilderDuplicateRider>("builder duplicate");

/** Offer `rider`'s rows on the builder's Duplicate panel; returns the unregister. Registering the
 *  same id again replaces the earlier rider. */
export function registerBuilderDuplicateRiders(rider: BuilderDuplicateRider): () => void {
  return registry.register(rider);
}

/** Unregister the duplicate rider of `id`, if any. */
export function releaseBuilderDuplicateRiders(id: string): void {
  registry.release(id);
}

/** Every registered rider, for duplicateSlice to query. */
export function builderDuplicateRiders(): BuilderDuplicateRider[] {
  return registry.all();
}

/** Clear every registered rider -- for unit tests only. */
export function resetBuilderDuplicateRiders(): void {
  registry.reset();
}
