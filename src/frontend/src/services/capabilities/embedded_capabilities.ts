// The viewer capabilities of a page with no server: the static viewer page adapy writes with the
// model inlined (`window.B64GLTF`; a notebook output, or `show(runtime="static")`).
//
// There is no HTTP API behind such a page, so a capability cannot "fetch" anything: it reads what
// the artifact itself carries.
//
// For the take-off that is `asset.extras.model_stats`, written by
// `ada.visit.scene_converter.SceneConverter` whenever the rendered source is an
// `ada.Part`/`Assembly` (see `RenderParams.embed_model_stats`). It is the exact same document
// `ada.topo_model.takeoff.model_takeoff` produces for the REST worker's `.stats.json` sidecar, so
// the panel renders it unchanged. The GLB loader hands it over via `adoptEmbeddedStats` and the
// store then asks for it back through `fetchStats` -- the store never learns where it came from.
//
// The procedural document works the same way: `asset.extras.procedural_doc` is the same document
// the REST worker stores and `viewerApi.getProceduralModel` returns, so the cellbuilder's
// existing `loadFromDoc` consumes it unchanged and the procedural equipment and system panels
// render with no code of their own.
//
// Every other verb refuses with `CapabilityUnavailableError`, an honest, typed answer rather than
// a silent empty result: there is no server to ask. `supports()` is false for all of them.

import type { ModelStats } from "@/utils/stats/modelStats";
import type { ProceduralDoc } from "@/services/viewerApi";
import {
  CapabilityUnavailableError,
  type CapabilityTransport,
  type CatalogCapability,
  type ComponentsCapability,
  type ComputeCapability,
  type ConversionCapability,
  type FeaCapability,
  type FilesCapability,
  type MetricsCapability,
  type ModelStatsCapability,
  type ModelStatsResult,
  type ModelStatsSource,
  type ProceduralModelCapability,
  type ProceduralModelResult,
  type ProceduralModelSource,
  type StatsExportFormat,
  type ViewerCapabilities,
} from "./types";

const TRANSPORT: CapabilityTransport = "embedded";

/** Members that answer synchronously, so refuse by throwing. Every other method refuses with a
 * rejected promise, as the async verbs it stands in for do. */
const SYNC_VERBS: ReadonlySet<string> = new Set(["blobUrl", "fieldFetchers"]);

/** A capability whose every verb refuses. `overrides` are the members the page can answer. */
function refusing<T extends object>(overrides: Partial<Record<keyof T, unknown>> = {}): T {
  const base: Record<string, unknown> = { transport: TRANSPORT, supports: () => false, ...overrides };
  return new Proxy(base, {
    get(target, prop) {
      if (typeof prop !== "string" || prop in target) return Reflect.get(target, prop);
      // Not a thenable: an `await` on the capability itself must not call into the proxy.
      if (prop === "then") return undefined;
      return (..._args: unknown[]) => {
        const err = new CapabilityUnavailableError(prop, TRANSPORT);
        if (SYNC_VERBS.has(prop)) throw err;
        return Promise.reject(err);
      };
    },
  }) as T;
}

export class EmbeddedModelStatsCapability implements ModelStatsCapability {
  readonly transport: CapabilityTransport = TRANSPORT;

  // Take-off of the most recently loaded model. Null once a model without one is loaded, so the
  // panel drops back to "not available" instead of showing the previous model's numbers.
  private embedded: ModelStats | null = null;

  async fetchStats(_source: ModelStatsSource): Promise<ModelStatsResult> {
    if (!this.embedded) return { available: false };
    return { available: true, stats: this.embedded };
  }

  adoptEmbeddedStats(stats: ModelStats | null): boolean {
    this.embedded = stats ?? null;
    return true;
  }

  /** No backend to build the workbook. The panel hides the export button. */
  canExport(_source: ModelStatsSource): boolean {
    return false;
  }

  async exportStats(_source: ModelStatsSource, _fmt: StatsExportFormat, _tab?: string): Promise<void> {
    // Intentionally a no-op -- guarded by `canExport`.
  }
}

export class EmbeddedProceduralModelCapability {
  // Document of the most recently loaded model, or null once a model without one is loaded, so
  // the panels do not go on describing the previous model's equipment.
  private embedded: ProceduralDoc | null = null;

  /** The document the inlined GLB carried. Never throws for a model that has none. */
  async fetchModel(_source: ProceduralModelSource): Promise<ProceduralModelResult> {
    if (!this.embedded) return { available: false };
    return { available: true, doc: this.embedded };
  }

  adoptEmbeddedModel(doc: ProceduralDoc | null): boolean {
    this.embedded = doc ?? null;
    return true;
  }

  /** The page has no server to commit an edit to. */
  readonly canEdit = false;

  /** No catalogs here, so nothing for them to go stale against. */
  async advertisementRevision(): Promise<string | null> {
    return null;
  }
}

export function embeddedProceduralModelCapability(): ProceduralModelCapability {
  const model = new EmbeddedProceduralModelCapability();
  return refusing<ProceduralModelCapability>({
    canEdit: false,
    fetchModel: model.fetchModel.bind(model),
    adoptEmbeddedModel: model.adoptEmbeddedModel.bind(model),
    advertisementRevision: model.advertisementRevision.bind(model),
  });
}

export class EmbeddedCapabilities implements ViewerCapabilities {
  readonly transport: CapabilityTransport = TRANSPORT;
  readonly stats: ModelStatsCapability = new EmbeddedModelStatsCapability();
  readonly procedural: ProceduralModelCapability = embeddedProceduralModelCapability();
  readonly files: FilesCapability = refusing<FilesCapability>();
  readonly fea: FeaCapability = refusing<FeaCapability>();
  readonly compute: ComputeCapability = refusing<ComputeCapability>();
  readonly conversion: ConversionCapability = refusing<ConversionCapability>();
  readonly catalog: CatalogCapability = refusing<CatalogCapability>();
  readonly components: ComponentsCapability = refusing<ComponentsCapability>();
  readonly metrics: MetricsCapability = refusing<MetricsCapability>();
}
