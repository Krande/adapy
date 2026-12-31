// A component in a module of its own that may be loaded before it is drawn.
//
// `React.lazy` suspends the first time it is drawn, even when its module is there already, and React
// holds a boundary that comes out of its fallback back for up to 300 ms after the last fallback it
// showed: parts nested in one another add those waits up. A late part whose module is loaded
// (`load()` has resolved) is drawn as the plain component, in the same render. One whose module is
// not loaded yet, or failed to load, is drawn through `React.lazy` as ever: it suspends, or throws
// the load's error to the error boundary around it.

import React from "react";

/** What a module of a late part exports. */
export type PartModule<P> = {default: React.ComponentType<P>};

export interface LatePart<P> {
  (props: P): React.ReactElement;
  /** Load the module, once a page. Rejects with the load's error, which drawing the part throws too. */
  load(): Promise<unknown>;
  /** Is the module there, so that drawing the part does not suspend. */
  isLoaded(): boolean;
}

const known = new WeakMap<object, unknown>();

/** The loader of a component that is there already, for an interface that takes loaders. */
export function loadedPart<P>(component: React.ComponentType<P>): () => Promise<PartModule<P>> {
  const load = () => Promise.resolve({default: component});
  known.set(load, component);
  return load;
}

/** The part `load` loads. Make it once, outside a render: a new one is another component type. */
export function latePart<P extends object>(load: () => Promise<PartModule<P>>): LatePart<P> {
  let loaded = (known.get(load) as React.ComponentType<P> | undefined) ?? null;
  let loading: Promise<PartModule<P>> | null = null;
  const start = () =>
    // Async, so that a loader that throws rejects as one whose file is missing does.
    (loading ??= (async () => {
      const m = await load();
      loaded = m.default;
      return m;
    })());
  const Lazy = React.lazy(start) as unknown as React.ComponentType<P>;
  const Part = (props: P) => {
    // Kept for the mount's life: a module that arrives later must not change the type and remount it.
    const [Shown] = React.useState<React.ComponentType<P>>(() => loaded ?? Lazy);
    return <Shown {...props} />;
  };
  return Object.assign(Part, {load: start, isLoaded: () => loaded !== null});
}

const loadedOf = new WeakMap<object, LatePart<object>>();

/**
 * The part of a loader someone else owns (a shell's header): the one `loadPartOf` loaded, or is still
 * loading, else a new one. One that is not there yet is given out once and kept again only when it has
 * loaded: a load that failed shows its error where it is drawn, and is tried again the next time.
 */
export function partOf<P extends object>(load: () => Promise<PartModule<P>>): LatePart<P> {
  const part = loadedOf.get(load) as unknown as LatePart<P> | undefined;
  if (!part) return latePart(load);
  if (!part.isLoaded()) {
    loadedOf.delete(load);
    void part.load().then(
      () => loadedOf.set(load, part as unknown as LatePart<object>),
      () => undefined,
    );
  }
  return part;
}

/** Load the part of `load` early; `partOf(load)` then has it. */
export function loadPartOf<P extends object>(load: () => Promise<PartModule<P>>): Promise<unknown> {
  const part = latePart(load);
  loadedOf.set(load, part as unknown as LatePart<object>);
  return part.load();
}
