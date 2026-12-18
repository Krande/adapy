import { runtime } from "@/runtime/config";
import { RESTCapabilities } from "./rest_capabilities";
import { EmbeddedCapabilities } from "./embedded_capabilities";
import type { ViewerCapabilities } from "./types";

export type {
  CapabilityTransport,
  ModelStatsCapability,
  ModelStatsResult,
  ModelStatsSource,
  ProceduralBuildOptions,
  ProceduralCatalogKind,
  ProceduralCatalogSyncResult,
  ProceduralCatalogs,
  ProceduralCommitResult,
  ProceduralCompileLog,
  ProceduralExportFormat,
  ProceduralExportOptions,
  ProceduralLod,
  ProceduralModelCapability,
  ProceduralModelEntry,
  ProceduralModelResult,
  ProceduralModelSource,
  ProceduralRelocationResponse,
  ProceduralResyncResult,
  ProceduralSyncableCatalogKind,
  ProceduralVerb,
  ProceduralXlsxImportRequest,
  ProceduralXlsxImportResponse,
  StatsExportFormat,
  ViewerCapabilities,
  // ---- seams 3 ----
  CatalogCapability,
  CatalogEntryFields,
  CatalogJobHandle,
  CatalogRevision,
  CatalogVerb,
  ComponentsCapability,
  ComponentsVerb,
  ComputeCapability,
  ComputeVerb,
  ConversionCapability,
  ConversionVerb,
  FeaCapability,
  FeaFetchers,
  FeaManifestOptions,
  FeaManifestProgress,
  FeaVerb,
  FilesCapability,
  FilesVerb,
  MetricsCapability,
  MetricsVerb,
  PresignedDownload,
  PresignedUpload,
  RenderProfileRecord,
  UploadProgressHandler,
  ViewLoadRecord,
} from "./types";
export { CapabilityUnavailableError, LOCAL_MODEL_SCOPE, ProceduralCommitConflictError } from "./types";
export {
  RESTCapabilities,
  RESTModelStatsCapability,
  RESTProceduralModelCapability,
} from "./rest_capabilities";
export { EmbeddedCapabilities, EmbeddedModelStatsCapability, embeddedProceduralModelCapability } from "./embedded_capabilities";
// ---- seams 3 ----
export {
  RESTCatalogCapability,
  RESTComponentsCapability,
  RESTComputeCapability,
  RESTConversionCapability,
  RESTFeaCapability,
  RESTFilesCapability,
  RESTMetricsCapability,
} from "./rest_capabilities";

// Singleton capability set: REST for a page a server serves (it injects window.COMMS_MODE = "rest"),
// the embedded set for the static page with the model inlined, which has no server.
//
// Selection is deferred to first use rather than done at module evaluation:
// `runtime.isRestMode()` reads `window`, and this module sits under stores that
// are imported in plain-Node unit tests where no DOM exists. Importing a seam
// must not require a browser.
let selected: ViewerCapabilities | null = null;

export function getCapabilities(): ViewerCapabilities {
  if (selected === null) {
    selected = runtime.isRestMode() ? new RESTCapabilities() : new EmbeddedCapabilities();
  }
  return selected;
}

// Depend on `capabilities.<name>` from stores and panels — never on
// `viewerApi` directly for anything that must also work on the static page.
export const capabilities: ViewerCapabilities = {
  get transport() {
    return getCapabilities().transport;
  },
  get stats() {
    return getCapabilities().stats;
  },
  get procedural() {
    return getCapabilities().procedural;
  },
  // ---- seams 3 ----
  get files() {
    return getCapabilities().files;
  },
  get fea() {
    return getCapabilities().fea;
  },
  get compute() {
    return getCapabilities().compute;
  },
  get conversion() {
    return getCapabilities().conversion;
  },
  get catalog() {
    return getCapabilities().catalog;
  },
  get components() {
    return getCapabilities().components;
  },
  get metrics() {
    return getCapabilities().metrics;
  },
};
