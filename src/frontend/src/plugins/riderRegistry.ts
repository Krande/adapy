// The registry behind a builder rider hook (`./builderMirrorRiders.ts`, `./builderDuplicateRiders.ts`):
// riders by id, kept in a plain module-level map so that `@/viewer-core` can re-export the hooks
// without pulling in the store or the DOM.

/** What a registry needs to know of a rider. */
interface RiderLike {
  id: string;
}

export interface RiderRegistry<R extends RiderLike> {
  /** Add `rider`, replacing an earlier one of the same id; returns the unregister, which removes
   *  only this registration. A rider without an id is refused with a warning. */
  register(rider: R): () => void;
  /** Remove the rider of `id`, if any. */
  release(id: string): void;
  /** Every registered rider, in the order their ids were first registered. */
  all(): R[];
  /** Remove every rider -- for unit tests only. */
  reset(): void;
}

/** A registry of its own; `tag` names it in its warnings. */
export function createRiderRegistry<R extends RiderLike>(tag: string): RiderRegistry<R> {
  const riders = new Map<string, R>();
  return {
    register: (rider) => {
      if (!rider.id) {
        console.warn(`[${tag}] rider registered without an id -- ignored`);
        return () => {};
      }
      riders.set(rider.id, rider);
      return () => {
        if (riders.get(rider.id) === rider) riders.delete(rider.id);
      };
    },
    release: (id) => void riders.delete(id),
    all: () => [...riders.values()],
    reset: () => riders.clear(),
  };
}
