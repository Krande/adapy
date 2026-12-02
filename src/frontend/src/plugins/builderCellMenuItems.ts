// A plugin's rows in the builder's 3D right-click menu for a picked space SIDE (plugin API, see
// `@/viewer-core`'s own changelog for the version this landed in): e.g. a shell plugin's per-side
// "Add modification…". Feature-detectable: an older core has no `registerBuilderCellMenuItems`,
// so a caller checks `typeof registerBuilderCellMenuItems === "function"` (or, importing the
// whole module, `"registerBuilderCellMenuItems" in VC`) before calling it.
//
// A thin module-level registry, by owner (registering an owner again replaces its provider) --
// unlike builder REFS (`./builderRefs.ts`), this needs no store coupling: `CellBuilderContextMenu.tsx`
// asks for a face's items only once, when the menu actually opens on it, never kept live. That
// keeps this dependency-free, so `@/viewer-core` (which promises exactly that) can re-export it
// directly instead of through `@/viewer-core/app`.

import type {
  BuilderCellMenuContext,
  BuilderCellMenuItem,
  BuilderCellMenuItemProvider,
} from "./registryTypes/scene";

export type { BuilderCellMenuContext, BuilderCellMenuItem, BuilderCellMenuItemProvider };

const providers = new Map<string, BuilderCellMenuItemProvider>();

/** Offer `provider`'s items on the builder's 3D cell-side menu; returns the unregister.
 *  Registering an owner again replaces its provider. */
export function registerBuilderCellMenuItems(provider: BuilderCellMenuItemProvider): () => void {
  if (!provider.owner) {
    console.warn("[builder cell menu] provider registered without an owner -- ignored");
    return () => {};
  }
  providers.set(provider.owner, provider);
  return () => {
    if (providers.get(provider.owner) === provider) providers.delete(provider.owner);
  };
}

/** Unregister the cell-menu provider of `owner`, if any. */
export function releaseBuilderCellMenuItems(owner: string): void {
  providers.delete(owner);
}

/** Every registered provider's items for `ctx`, each paired with the owner that offered it (for
 *  a namespaced React key). A provider whose `items()` throws contributes nothing -- logged once,
 *  rather than breaking the menu for every other provider's items too. */
export function builderCellMenuItemsFor(ctx: BuilderCellMenuContext): { owner: string; item: BuilderCellMenuItem }[] {
  const out: { owner: string; item: BuilderCellMenuItem }[] = [];
  for (const provider of providers.values()) {
    try {
      for (const item of provider.items(ctx)) out.push({ owner: provider.owner, item });
    } catch (err) {
      console.warn(`[builder cell menu] "${provider.owner}" items() threw -- no items from it`, err);
    }
  }
  return out;
}

/** Clear every registered provider -- for unit tests only. */
export function resetBuilderCellMenuItems(): void {
  providers.clear();
}
