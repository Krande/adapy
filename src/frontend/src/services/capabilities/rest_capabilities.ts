// REST implementations of the viewer capabilities (hosted viewer mode).
//
// These are thin adapters over `services/viewerApi` — the HTTP client stays the
// implementation detail and the seam in `types.ts` is what domain code sees.
// Behaviour here is deliberately identical to what `statsStore` used to call
// directly, so the hosted viewer is unchanged by the introduction of the seam.
//
// `viewerApi` is pulled in with a dynamic import rather than a static one: it
// transitively initialises browser-only state (the OIDC client reads
// sessionStorage at module scope), and the websocket build has no business
// evaluating the REST HTTP client just because the capability index names both
// implementations. The module is cached after the first call.

import { runtime } from "@/runtime/config";
// Not viewerApi: `makeViewerApiFetcher` imports it lazily on the first fetch.
import { makeViewerApiFetcher } from "@/services/feaFieldBlob";
import type { ExpandedBeamSolids } from "@/services/feaBeamSolidsCompact";
import type { ModelStats } from "@/utils/stats/modelStats";
import type {
  ComponentSpecsResponse,
  ConvertResponse,
  EquipmentTypeDetail,
  EquipmentTypeDoc,
  EquipmentTypeSummary,
  FeaManifest,
  ProceduralBlueprintOption,
  ProceduralCompileResponse,
  ProceduralCompiledTicket,
  ProceduralDoc,
  ProceduralEngineDetail,
  ProceduralEngineDoc,
  ProceduralEngineResolved,
  ProceduralModelDetail,
  ProceduralRelocationResult,
  ProceduralXlsxDetect,
  ScopeUrl,
  SystemTemplateDetail,
  SystemTemplateDoc,
  SystemTemplateSummary,
} from "@/services/viewerApi";
import {
  CapabilityUnavailableError,
  ProceduralCommitConflictError,
  type CapabilityTransport,
  type ModelStatsCapability,
  type ModelStatsResult,
  type ModelStatsSource,
  type ProceduralBuildOptions,
  type ProceduralCatalogKind,
  type ProceduralCatalogSyncResult,
  type ProceduralCatalogs,
  type ProceduralCompileLog,
  type ProceduralCommitResult,
  type ProceduralExportFormat,
  type ProceduralExportOptions,
  type ProceduralModelCapability,
  type ProceduralModelEntry,
  type ProceduralModelResult,
  type ProceduralModelSource,
  type ProceduralRelocationResponse,
  type ProceduralResyncResult,
  type ProceduralSyncableCatalogKind,
  type ProceduralVerb,
  type ProceduralXlsxImportRequest,
  type ProceduralXlsxImportResponse,
  type StatsExportFormat,
  type ViewerCapabilities,
  // ---- seams 3 ----
  type CatalogCapability,
  type CatalogEntryFields,
  type CatalogJobHandle,
  type CatalogRevision,
  type CatalogVerb,
  type ComponentsCapability,
  type ComponentsVerb,
  type ConversionCapability,
  type ConversionVerb,
  type ComputeCapability,
  type ComputeVerb,
  type FeaCapability,
  type FeaFetchers,
  type FeaManifestOptions,
  type FeaVerb,
  type FilesCapability,
  type FilesVerb,
  type MetricsCapability,
  type MetricsVerb,
  type PresignedDownload,
  type PresignedUpload,
  type RenderProfileRecord,
  type UploadProgressHandler,
  type ViewLoadRecord,
} from "./types";

type ViewerApiModule = typeof import("@/services/viewerApi");

/** The cached dynamic import shared by the REST capabilities (see the module comment). */
async function api(): Promise<ViewerApiModule> {
  return await import("@/services/viewerApi");
}

/** `<derived>.glb` -> `<derived>.stats.json`: the take-off a conversion writes beside its GLB.
 *  The same rule the worker applies (`converters/keys.stats_sidecar_key`), so the two cannot
 *  drift; stated in both places because neither side can import the other's. */
export function statsSidecarKey(glbKey: string): string {
  return glbKey.endsWith(".glb") ? `${glbKey.slice(0, -".glb".length)}.stats.json` : `${glbKey}.stats.json`;
}

/** Read that sibling. A model with no take-off (a streamed STEP, an FEA result, anything whose
 *  conversion yields no Part) simply has no such blob, which is a 404 and an unavailable
 *  take-off -- never an error the panel has to render. */
async function fetchStatsSidecar(scope: string, derivedKey: string): Promise<ModelStatsResult> {
  try {
    const { filesApi } = await import("@/services/api/files");
    const { authedFetch } = await import("@/services/api/client");
    const r = await authedFetch(filesApi.blobUrl(scope as never, statsSidecarKey(derivedKey)));
    if (!r.ok) return { available: false };
    const stats = (await r.json()) as ModelStats;
    return { available: true, stats };
  } catch {
    return { available: false };
  }
}

export class RESTModelStatsCapability implements ModelStatsCapability {
  readonly transport: CapabilityTransport = "rest";

  async fetchStats(source: ModelStatsSource): Promise<ModelStatsResult> {
    const { scope, modelId, derivedKey } = source;
    if (!scope || !derivedKey) return { available: false };
    // A PROCEDURAL model answers through its own route, which knows the model id and can also
    // export. An ordinary uploaded file has no model id and used to get no take-off at all --
    // `Stats` and `Take-off` sat empty for every IFC anyone loaded, although the conversion had
    // the structured model in its hands. It now writes the same document beside the GLB
    // (`stats_sidecar_key`), so the answer here is to read that sibling.
    if (!modelId) return await fetchStatsSidecar(scope, derivedKey);
    const { viewerApi } = await api();
    return await viewerApi.fetchModelStats(scope, modelId, derivedKey);
  }

  /** The server-side sidecar is the authority in REST mode — see the interface
   * docstring. Always false. */
  adoptEmbeddedStats(_stats: ModelStats | null): boolean {
    return false;
  }

  canExport(source: ModelStatsSource): boolean {
    return Boolean(source.scope && source.modelId && source.derivedKey);
  }

  async exportStats(source: ModelStatsSource, fmt: StatsExportFormat, tab?: string): Promise<void> {
    const { scope, modelId, derivedKey } = source;
    if (!scope || !modelId || !derivedKey) return;
    const { viewerApi } = await api();
    await viewerApi.downloadStatsExport(scope, modelId, derivedKey, fmt, tab);
  }
}


export class RESTProceduralModelCapability implements ProceduralModelCapability {
  readonly transport: CapabilityTransport = "rest";

  /** The stored model is editable and committable, so the panels stay interactive. */
  readonly canEdit = true;

  /** Every verb on this interface is implemented over REST -- this capability predates
   * `supports` and none of its behaviour is conditional on it -- except `listModels`: that verb
   * addresses a local-disk directory the hosted viewer has no equivalent of (a per-scope model
   * listing is a different, already-existing REST endpoint the panels reach some other way), so it
   * is the one verb REST reports as NOT supported rather than growing a REST implementation with
   * nothing to list. */
  supports(verb: ProceduralVerb): boolean {
    return verb !== "listModels";
  }

  /** Unreachable behind `supports("listModels") === false` -- see that method's docstring. Throws
   * rather than resolving to `[]` so a caller that skips the `supports` gate fails loudly instead
   * of rendering a local-models browser that is permanently, silently empty. */
  async listModels(_scope: string): Promise<ProceduralModelEntry[]> {
    throw new CapabilityUnavailableError("listModels", this.transport);
  }

  async listTemplates(scope: string): Promise<{ id: string; engine: string; doc: ProceduralDoc }[]> {
    const { viewerApi } = await api();
    return viewerApi.listProceduralTemplates(scope as never);
  }

  async fetchModel(source: ProceduralModelSource): Promise<ProceduralModelResult> {
    const { scope, modelId } = source;
    if (!scope || !modelId) return { available: false };
    const { viewerApi, ApiError } = await api();
    try {
      const detail = await viewerApi.getProceduralModel(scope, modelId);
      // id/name/revision: already read above, passed on for a consumer that must REOPEN the
      // model (a scene restore), not merely show its document.
      return {
        available: Boolean(detail?.doc),
        doc: detail?.doc ?? null,
        ...(detail ? { id: detail.id, name: detail.name, revision: detail.revision } : {}),
      };
    } catch (e) {
      // A model that cannot be fetched is reported absent rather than thrown: the panels degrade
      // to empty, exactly as they do for an assembly that never had a procedural document. But
      // `gone` only goes on a genuine 404 -- a transport failure (a slow server at startup, a
      // dropped connection, a 500) gets no such label, so a caller keeping its own "is this still
      // around" record (a scene restore) can tell "it is not there" from "could not ask".
      return { available: false, ...(e instanceof ApiError && e.status === 404 ? { gone: true } : {}) };
    }
  }

  /** The stored model is the authority here; an embedded copy must not race it. */
  adoptEmbeddedModel(_doc: ProceduralDoc | null): boolean {
    return false;
  }

  // ---- Catalogs -----------------------------------------------------------------------------

  async listCatalog<K extends ProceduralCatalogKind>(scope: string, kind: K, engine?: string): Promise<ProceduralCatalogs[K]> {
    const { viewerApi } = await api();
    // One endpoint per catalog on the REST side; the seam keys them by kind. Typed through the
    // `ProceduralCatalogs` map so a consumer asking for `"engines"` gets `ProceduralEngineSummary[]`.
    // `cellTypes`/`openingTypes` are engine-scoped (like `listBlueprints`); every other kind
    // ignores the extra argument.
    const byKind: { [P in ProceduralCatalogKind]: (scope: string, engine?: string) => Promise<ProceduralCatalogs[P]> } = {
      equipmentTypes: (s) => viewerApi.proceduralEquipmentTypes(s),
      cellTypes: (s, e) => viewerApi.proceduralCellTypes(s, e),
      openingTypes: (s, e) => viewerApi.proceduralOpeningTypes(s, e),
      systemTypes: (s) => viewerApi.proceduralSystemTypes(s),
      designRulesets: (s) => viewerApi.proceduralDesignRulesets(s),
      engines: (s) => viewerApi.listProceduralEngines(s),
      detailingEngines: (s) => viewerApi.listDetailingEngines(s),
    };
    return await byKind[kind](scope, engine);
  }

  async listBlueprints(scope: string, engine: string): Promise<ProceduralBlueprintOption[]> {
    const { viewerApi } = await api();
    return await viewerApi.proceduralBlueprints(scope, engine);
  }

  async advertisementRevision(): Promise<string | null> {
    const { viewerApi } = await api();
    return await viewerApi.advertisementRevision();
  }

  async syncCatalogEntry(
    scope: string,
    kind: ProceduralSyncableCatalogKind,
    slug: string,
  ): Promise<ProceduralCatalogSyncResult> {
    const { viewerApi } = await api();
    return kind === "equipmentTypes"
      ? await viewerApi.syncProceduralEquipmentType(scope, slug)
      : await viewerApi.syncProceduralSystemType(scope, slug);
  }

  async resyncEquipmentTypes(scope: string): Promise<ProceduralResyncResult> {
    const { viewerApi } = await api();
    return await viewerApi.resyncProceduralEquipmentTypes(scope);
  }

  // ---- Model revisions ----------------------------------------------------------------------

  async commitModel(
    scope: string,
    modelId: string,
    doc: ProceduralDoc,
    baseRevision: number,
  ): Promise<ProceduralCommitResult> {
    const { viewerApi, ApiError } = await api();
    try {
      return await viewerApi.commitProceduralModel(scope, modelId, doc, baseRevision);
    } catch (e) {
      // The REST client reports a stale base revision as HTTP 409; the seam names it.
      if (e instanceof ApiError && e.status === 409) {
        throw new ProceduralCommitConflictError(modelId, baseRevision);
      }
      throw e;
    }
  }

  // ---- Build jobs ---------------------------------------------------------------------------

  async compileModel(
    scope: string,
    modelId: string,
    opts: ProceduralBuildOptions,
  ): Promise<ProceduralCompileResponse> {
    const { viewerApi } = await api();
    return await viewerApi.compileProceduralModel(
      scope,
      modelId,
      opts.force ?? false,
      opts.lod ?? "sim",
      opts.engine,
      opts.detailing,
      opts.detailingOptions,
      opts.runOnWorker,
    );
  }

  async previewModel(
    scope: string,
    modelId: string,
    doc: unknown,
    opts: ProceduralBuildOptions,
  ): Promise<ProceduralCompileResponse> {
    const { viewerApi } = await api();
    return await viewerApi.previewProceduralModel(scope, modelId, doc, opts);
  }

  async jobStatus(jobId: string): Promise<ConvertResponse> {
    const { viewerApi } = await api();
    return await viewerApi.convertStatus(jobId);
  }

  async compiledTicket(
    scope: string,
    modelId: string,
    doc: unknown,
    opts: { lod: "sim" | "detail"; engine?: string | null },
  ): Promise<ProceduralCompiledTicket> {
    const { viewerApi } = await api();
    return await viewerApi.proceduralCompiledTicket(scope, modelId, doc, opts);
  }

  async storeCompiled(
    scope: string,
    modelId: string,
    bytes: Uint8Array,
    ticket: ProceduralCompiledTicket,
  ): Promise<{ key: string; current: boolean }> {
    const { viewerApi } = await api();
    return await viewerApi.putProceduralCompiled(scope, modelId, bytes, ticket);
  }

  async fetchCompileLog(
    scope: string,
    modelId: string,
    derivedKey: string,
    runId?: string | null,
  ): Promise<ProceduralCompileLog> {
    const { viewerApi } = await api();
    return await viewerApi.proceduralCompileLog(scope, modelId, derivedKey, runId);
  }

  async resolveEngine(scope: string, engineId: string): Promise<ProceduralEngineResolved> {
    const { viewerApi } = await api();
    return await viewerApi.resolveProceduralEngine(scope, engineId);
  }

  // ---- Export -------------------------------------------------------------------------------

  async exportModel(
    scope: string,
    modelId: string,
    format: ProceduralExportFormat,
    opts?: ProceduralExportOptions,
  ): Promise<ProceduralCompileResponse> {
    const { viewerApi } = await api();
    // The workbook has its own endpoint (it is engine-specific); the CAD/analysis formats share
    // one. Both answer with the same job contract, which is why the seam has a single verb.
    if (format === "xlsx") {
      return await viewerApi.exportProceduralModelXlsx(scope, modelId, {
        engine: opts?.engine,
        force: opts?.force,
        runOnWorker: opts?.runOnWorker,
      });
    }
    return await viewerApi.exportProceduralModel(
      scope,
      modelId,
      format,
      opts ? { force: opts.force, cad: opts.cad, runOnWorker: opts.runOnWorker } : undefined,
    );
  }

  async downloadArtifact(scope: string, key: string, suggestedName: string): Promise<void> {
    const { viewerApi } = await api();
    await viewerApi.downloadBlob(scope, key, suggestedName);
  }

  // ---- Import -------------------------------------------------------------------------------

  async stageXlsxImport(scope: string, data: Blob | ArrayBuffer): Promise<ProceduralXlsxDetect> {
    const { viewerApi } = await api();
    return await viewerApi.uploadProceduralImportXlsx(scope, data);
  }

  async importXlsx(
    scope: string,
    body: ProceduralXlsxImportRequest,
    opts?: { runOnWorker?: boolean },
  ): Promise<ProceduralXlsxImportResponse> {
    const { viewerApi } = await api();
    return await viewerApi.importProceduralModelXlsx(scope, body, opts);
  }

  async createModelWithDoc(scope: string, name: string, doc: unknown): Promise<ProceduralModelDetail> {
    const { viewerApi } = await api();
    // The two ordinary calls a template uses: create the row, commit the document.
    // A doc that names its engine is created for it; one that does not gets the deployment's
    // default (the server records it on create, and the commit keeps it).
    const engine = (doc as { engine?: unknown } | null)?.engine;
    const created = await viewerApi.createProceduralModel(
      scope,
      name,
      typeof engine === "string" && engine ? { engine } : undefined,
    );
    await viewerApi.commitProceduralModel(scope, created.id, doc as ProceduralDoc, created.revision);
    return await viewerApi.getProceduralModel(scope, created.id);
  }

  async fetchImportedModel(scope: string, derivedKey: string): Promise<ProceduralModelDetail> {
    const { viewerApi } = await api();
    // The import job's result artifact is a small JSON naming the model it created.
    const result = await viewerApi.fetchProceduralImportResult(scope, derivedKey);
    return await viewerApi.getProceduralModel(scope, result.model_id);
  }

  // ---- Relocations --------------------------------------------------------------------------

  async proposeRelocations(
    scope: string,
    modelId: string,
    opts?: { runOnWorker?: boolean },
  ): Promise<ProceduralRelocationResponse> {
    const { viewerApi } = await api();
    return await viewerApi.proposeProceduralRelocations(scope, modelId, opts);
  }

  async fetchRelocations(scope: string, key: string): Promise<ProceduralRelocationResult> {
    const { viewerApi } = await api();
    return await viewerApi.fetchProceduralRelocations(scope, key);
  }

  // ---- Equipment preview --------------------------------------------------------------------

  async fetchEquipmentPreviewGlb(scope: string, typeId: string): Promise<ArrayBuffer | null> {
    const { viewerApi } = await api();
    const detail = await viewerApi.getEquipmentType(scope, typeId);
    if (!detail.preview_glb_key) return null;
    return await viewerApi.getBlob(scope, detail.preview_glb_key);
  }
}

// =============================================================================
// Store- and scene-layer capabilities (seams 3). Every verb here is a one-line
// delegation to the `viewerApi` method the consumer used to call directly, so
// the hosted viewer's behaviour is unchanged; `supports()` is true throughout.
// =============================================================================

export class RESTFilesCapability implements FilesCapability {
  readonly transport: CapabilityTransport = "rest";

  supports(_verb: FilesVerb): boolean {
    return true;
  }

  async listFiles(scope: ScopeUrl) {
    const { viewerApi } = await api();
    return await viewerApi.listFiles(scope);
  }

  async fetchBlob(scope: ScopeUrl, key: string): Promise<ArrayBuffer> {
    const { viewerApi } = await api();
    return await viewerApi.getBlob(scope, key);
  }

  /** Synchronous by contract (a URL is a string, not a request), so it cannot
   * await the dynamic import. `viewerApi.blobUrl` is pure string formatting
   * over `runtime.apiBase()`, mirrored here verbatim rather than imported so
   * the module keeps the isolation its header describes. */
  blobUrl(scope: ScopeUrl, key: string): string {
    return `${runtime.apiBase()}/scopes/${encodeURIComponent(scope)}/blobs/${encodeURIComponent(key)}`;
  }

  async requestDownloadUrl(scope: ScopeUrl, key: string): Promise<PresignedDownload> {
    const { viewerApi } = await api();
    return await viewerApi.requestDownloadUrl(scope, key);
  }

  async requestUploadUrl(scope: ScopeUrl, key: string, size?: number): Promise<PresignedUpload> {
    const { viewerApi } = await api();
    return await viewerApi.requestUploadUrl(scope, key, size);
  }

  async reportUploadProgress(scope: ScopeUrl, key: string, loaded: number, total: number): Promise<void> {
    const { viewerApi } = await api();
    await viewerApi.uploadProgress(scope, key, loaded, total);
  }

  async completeUpload(scope: ScopeUrl, key: string, uploadedAs?: string): Promise<{ key: string; size: number }> {
    const { viewerApi } = await api();
    return await viewerApi.completeUpload(scope, key, uploadedAs);
  }

  async putBlob(
    scope: ScopeUrl,
    key: string,
    body: BodyInit,
    opts?: { onProgress?: UploadProgressHandler },
  ): Promise<void> {
    const { viewerApi } = await api();
    await viewerApi.putBlob(scope, key, body, opts);
  }
}

export class RESTFeaCapability implements FeaCapability {
  readonly transport: CapabilityTransport = "rest";

  supports(_verb: FeaVerb): boolean {
    return true;
  }

  async fetchManifest(scope: ScopeUrl, sourceKey: string, opts?: FeaManifestOptions): Promise<FeaManifest> {
    const { viewerApi } = await api();
    return await viewerApi.feaManifest(scope, sourceKey, opts);
  }

  fieldFetchers(scope: ScopeUrl, sourceKey: string): FeaFetchers {
    return makeViewerApiFetcher(scope, sourceKey);
  }
}

/** Compute in the browser: the adacpp WebAssembly modules the REST viewer serves at /wasm/. */
export class RESTComputeCapability implements ComputeCapability {
  readonly transport: CapabilityTransport = "rest";

  supports(_verb: ComputeVerb): boolean {
    return true;
  }

  async expandBeamSolids(compact: ArrayBuffer, mainPositions: Float32Array): Promise<ExpandedBeamSolids> {
    // Lazily: the inline worker and the module loader only load when a bake has compact beams.
    const { expandBeamSolidsInBrowser } = await import("@/services/compute/browserBeamSolids");
    return expandBeamSolidsInBrowser(compact, mainPositions);
  }
}

export class RESTConversionCapability implements ConversionCapability {
  readonly transport: CapabilityTransport = "rest";

  supports(_verb: ConversionVerb): boolean {
    return true;
  }

  async jobStatus(jobId: string): Promise<ConvertResponse> {
    const { viewerApi } = await api();
    return await viewerApi.convertStatus(jobId);
  }
}

export class RESTCatalogCapability implements CatalogCapability {
  readonly transport: CapabilityTransport = "rest";

  supports(_verb: CatalogVerb): boolean {
    return true;
  }

  // equipment types

  async listEquipmentTypes(scope: ScopeUrl): Promise<EquipmentTypeSummary[]> {
    const { viewerApi } = await api();
    return await viewerApi.listEquipmentTypes(scope);
  }

  async createEquipmentType(scope: ScopeUrl, name: string): Promise<EquipmentTypeDetail> {
    const { viewerApi } = await api();
    return await viewerApi.createEquipmentType(scope, name);
  }

  async getEquipmentType(scope: ScopeUrl, typeId: string): Promise<EquipmentTypeDetail> {
    const { viewerApi } = await api();
    return await viewerApi.getEquipmentType(scope, typeId);
  }

  async updateEquipmentType(
    scope: ScopeUrl,
    typeId: string,
    fields: CatalogEntryFields<EquipmentTypeDoc>,
    baseRevision: number,
  ): Promise<CatalogRevision> {
    const { viewerApi } = await api();
    return await viewerApi.updateEquipmentType(scope, typeId, fields, baseRevision);
  }

  async deleteEquipmentType(scope: ScopeUrl, typeId: string): Promise<void> {
    const { viewerApi } = await api();
    await viewerApi.deleteEquipmentType(scope, typeId);
  }

  async uploadEquipmentCad(
    scope: ScopeUrl,
    typeId: string,
    filename: string,
    data: Blob | ArrayBuffer,
  ): Promise<{ cad_key: string }> {
    const { viewerApi } = await api();
    return await viewerApi.uploadEquipmentCad(scope, typeId, filename, data);
  }

  async copyEquipmentCadFromScope(scope: ScopeUrl, typeId: string, sourceKey: string): Promise<{ cad_key: string }> {
    const { viewerApi } = await api();
    return await viewerApi.copyEquipmentCadFromScope(scope, typeId, sourceKey);
  }

  async inferEquipmentBbox(scope: ScopeUrl, typeId: string): Promise<CatalogJobHandle> {
    const { viewerApi } = await api();
    return await viewerApi.inferEquipmentBbox(scope, typeId);
  }

  // system templates

  async listSystemTemplates(scope: ScopeUrl): Promise<SystemTemplateSummary[]> {
    const { viewerApi } = await api();
    return await viewerApi.listSystemTemplates(scope);
  }

  async createSystemTemplate(scope: ScopeUrl, name: string): Promise<SystemTemplateDetail> {
    const { viewerApi } = await api();
    return await viewerApi.createSystemTemplate(scope, name);
  }

  async getSystemTemplate(scope: ScopeUrl, templateId: string): Promise<SystemTemplateDetail> {
    const { viewerApi } = await api();
    return await viewerApi.getSystemTemplate(scope, templateId);
  }

  async updateSystemTemplate(
    scope: ScopeUrl,
    templateId: string,
    fields: CatalogEntryFields<SystemTemplateDoc>,
    baseRevision: number,
  ): Promise<CatalogRevision> {
    const { viewerApi } = await api();
    return await viewerApi.updateSystemTemplate(scope, templateId, fields, baseRevision);
  }

  async deleteSystemTemplate(scope: ScopeUrl, templateId: string): Promise<void> {
    const { viewerApi } = await api();
    await viewerApi.deleteSystemTemplate(scope, templateId);
  }

  // procedural engines

  async createEngine(scope: ScopeUrl, name: string): Promise<ProceduralEngineDetail> {
    const { viewerApi } = await api();
    return await viewerApi.createProceduralEngine(scope, name);
  }

  async getEngine(scope: ScopeUrl, engineId: string): Promise<ProceduralEngineDetail> {
    const { viewerApi } = await api();
    return await viewerApi.getProceduralEngine(scope, engineId);
  }

  async updateEngine(
    scope: ScopeUrl,
    engineId: string,
    fields: CatalogEntryFields<ProceduralEngineDoc>,
    baseRevision: number,
  ): Promise<CatalogRevision> {
    const { viewerApi } = await api();
    return await viewerApi.updateProceduralEngine(scope, engineId, fields, baseRevision);
  }

  async deleteEngine(scope: ScopeUrl, engineId: string): Promise<void> {
    const { viewerApi } = await api();
    await viewerApi.deleteProceduralEngine(scope, engineId);
  }
}

export class RESTComponentsCapability implements ComponentsCapability {
  readonly transport: CapabilityTransport = "rest";

  supports(_verb: ComponentsVerb): boolean {
    return true;
  }

  async fetchSpecs(scope: ScopeUrl): Promise<ComponentSpecsResponse> {
    const { viewerApi } = await api();
    return await viewerApi.componentsSpecs({ scope });
  }
}

export class RESTMetricsCapability implements MetricsCapability {
  readonly transport: CapabilityTransport = "rest";

  supports(_verb: MetricsVerb): boolean {
    return true;
  }

  async recordViewLoad(scope: ScopeUrl, record: ViewLoadRecord): Promise<void> {
    const { viewerApi } = await api();
    await viewerApi.recordViewLoad(scope, record);
  }

  async recordRenderProfile(scope: ScopeUrl, record: RenderProfileRecord): Promise<void> {
    const { viewerApi } = await api();
    await viewerApi.recordRenderProfile(scope, record);
  }
}

export class RESTCapabilities implements ViewerCapabilities {
  readonly transport: CapabilityTransport = "rest";
  readonly stats: ModelStatsCapability = new RESTModelStatsCapability();
  readonly procedural: ProceduralModelCapability = new RESTProceduralModelCapability();
  // ---- seams 3 ----
  readonly files: FilesCapability = new RESTFilesCapability();
  readonly fea: FeaCapability = new RESTFeaCapability();
  readonly compute: ComputeCapability = new RESTComputeCapability();
  readonly conversion: ConversionCapability = new RESTConversionCapability();
  readonly catalog: CatalogCapability = new RESTCatalogCapability();
  readonly components: ComponentsCapability = new RESTComponentsCapability();
  readonly metrics: MetricsCapability = new RESTMetricsCapability();
}
