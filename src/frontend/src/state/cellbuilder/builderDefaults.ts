// The Builder's compile defaults a UI shell may set: the engine and the blueprint a
// model gets when its document names none (a model just made in the Builder, a legacy
// doc). A doc that names its own keeps them, and so does a choice the user makes.
//
// Core's own defaults stay `adapy-default` and the engine's first blueprint; a shell
// that ships with a particular engine (one a tool registers in a local viewer, say)
// prefers it here, by what the catalogs offer, so a server without it falls back.

import type { ProceduralDoc } from "@/services/api/procedural";
import type { ProceduralBlueprintOption, ProceduralEngineSummary } from "@/services/api/proceduralCatalog";

/** What to seed a brand-new procedural model with, from `BuilderDefaults.newModelDoc`. */
export interface NewModelSeed {
  /** The engine the model is created for (`createProceduralModel`'s `opts.engine`). */
  engine: string;
  /** The doc committed once the (empty) model exists, exactly as "New model from template"
   *  commits a template's doc (`createProceduralModelFromTemplate`). */
  doc: ProceduralDoc;
}

export interface BuilderDefaults {
  /** The engine for a doc that names none, from those offered; null for core's default. */
  engine?: (engines: readonly ProceduralEngineSummary[]) => string | null;
  /** The blueprint for a doc that names none, from those `engine` offers; null for core's
   *  (the engine's first). */
  blueprint?: (engine: string, blueprints: readonly ProceduralBlueprintOption[]) => string | null;
  /** What a brand-new procedural model opens with, in place of today's empty doc
   *  (`{spaces: [], equipments: []}`). Called once per "New procedural model" (the storage
   *  browser's "+" menu and the `core:builder-new` command, both via
   *  `createAndOpenProceduralModel`); returning null/undefined keeps the empty doc, which is
   *  also what happens with no shell installed (Classic) or no hook set. A shell resolves
   *  this itself -- typically by finding its engine's own start-from template among the
   *  scope's `listProceduralTemplates` (by convention `"<engine>:new"`) -- so core carries no
   *  opinion about which engine or template that is. Async so a shell may need a server round
   *  trip; a rejection is treated the same as null (see `newModelSeed`). */
  newModelDoc?: () => Promise<NewModelSeed | null> | NewModelSeed | null;
}

let current: BuilderDefaults | null = null;

/** Set (or with null, clear) the shell's defaults. */
export function setBuilderDefaults(defaults: BuilderDefaults | null): void {
  current = defaults;
}

/** The default engine among `engines`, or null for core's. An answer not offered counts as none. */
export function defaultEngine(engines: readonly ProceduralEngineSummary[]): string | null {
  const slug = current?.engine?.(engines) ?? null;
  return slug && engines.some((e) => e.slug === slug) ? slug : null;
}

/** The default blueprint among `blueprints` for `engine`, or null for core's. */
export function defaultBlueprint(engine: string, blueprints: readonly ProceduralBlueprintOption[]): string | null {
  const slug = current?.blueprint?.(engine, blueprints) ?? null;
  return slug && blueprints.some((b) => b.slug === slug) ? slug : null;
}

/** The engine + doc to seed a new procedural model with, or null for today's empty
 *  doc. A shell's `newModelDoc` throwing or rejecting resolves to null rather than
 *  propagating -- its own lookup failing (a template fetch, say) must not block model
 *  creation, which is core's call, not the shell's. */
export async function newModelSeed(): Promise<NewModelSeed | null> {
  try {
    return (await current?.newModelDoc?.()) ?? null;
  } catch {
    return null;
  }
}
