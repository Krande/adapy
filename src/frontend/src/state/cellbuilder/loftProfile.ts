// What a procedural engine understands about `loft_members`: the station TYPEs it resolves,
// whether a member always owns exactly one structure, and which additive station/member fields
// it actually acts on (as opposed to merely round-tripping them unread). Advertised per engine in
// the catalog (`ProceduralEngineSummary.loft_profile`, served by /procedural-engines) the same
// way `supports_grouping` is -- absent means no loft capability: `loft_members` round-trip only.
// Mirrors `fieldHelp.ts`'s own engine-lookup pair exactly (pure helper + a plain and a `use*` read
// against the engine the builder compiles with now).

import type { ProceduralEngineSummary } from "@/services/viewerApi";
import { useCellBuilderStore } from "@/state/cellBuilderStore";

/** `ProceduralEngineSummary.loft_profile`'s shape, named for reuse outside the summary type. */
export type LoftProfile = NonNullable<ProceduralEngineSummary["loft_profile"]>;

/** The loft capability engine `slug` advertises among `engines` (undefined when it has none, or
 *  is not listed) -- what the loft editing UI feature-detects against, never a hardcoded slug. */
export function engineLoftProfile(
  engines: readonly Pick<ProceduralEngineSummary, "slug" | "loft_profile">[],
  slug: string,
): LoftProfile | undefined {
  return engines.find((e) => e.slug === slug)?.loft_profile;
}

/** The loft profile of the engine the builder compiles with now. */
export function loftProfile(): LoftProfile | undefined {
  const st = useCellBuilderStore.getState();
  return engineLoftProfile(st.engines, st.selectedEngine);
}

/** `loftProfile`, following the engine catalog and the engine picked. */
export function useLoftProfile(): LoftProfile | undefined {
  return useCellBuilderStore((st) => engineLoftProfile(st.engines, st.selectedEngine));
}
