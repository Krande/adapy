// Transport-agnostic *capability* interfaces for the viewer.
//
// `utils/comms` already abstracts the two transports at the BYTE level: a
// `Comms` implementation moves serialized flatbuffer Messages, and `comms/index`
// picks `WSComms` or `RESTComms` at runtime. What it does not abstract is
// everything the viewer needs that is NOT a flatbuffer Message — the take-off,
// compile logs, blobs, exports. Those grew as `services/viewerApi.ts`, which is
// REST-only, so any feature built on it silently does not exist on the
// websocket (`assembly.show()`) path even when the data is right there.
//
// A capability is that missing layer: ONE consumer-facing method, two
// transport-specific implementations, runtime-selected exactly like `comms`.
// Consumers (stores, panels) depend on the interface and never learn which
// transport answered.
//
// Adding a capability:
//   1. declare its interface here and add it to `ViewerCapabilities`,
//   2. implement it in `rest_capabilities.ts` (usually delegating to
//      `viewerApi`) and in `ws_capabilities.ts`,
//   3. export both from `index.ts`'s runtime-selected singleton,
//   4. move consumers off the direct `viewerApi` call.
// `viewerApi` stays the REST implementation detail — the seam is what domain
// code is allowed to see. Migration is incremental and by design: only the
// capabilities that actually have to work on both transports need to move.

import type {
  ComponentSpecsResponse,
  ConvertResponse,
  DetailingEngineSummary,
  EquipmentTypeDetail,
  EquipmentTypeDoc,
  EquipmentTypeSummary,
  FeaManifest,
  DetailingOptionsPayload,
  ProceduralBlueprintOption,
  ProceduralCellTypeOption,
  ProceduralCompileResponse,
  ProceduralCompiledTicket,
  ProceduralDesignRulesetOption,
  ProceduralDoc,
  ProceduralEngineDetail,
  ProceduralEngineDoc,
  ProceduralEngineResolved,
  ProceduralEngineSummary,
  ProceduralModelDetail,
  ProceduralOpeningTypeOption,
  ProceduralRelocationResult,
  ProceduralSystemTypeOption,
  ProceduralTypeOption,
  ProceduralXlsxDetect,
  ScopeUrl,
  SystemTemplateDetail,
  SystemTemplateDoc,
  SystemTemplateSummary,
} from "@/services/viewerApi";
import type { FileEntry } from "@/services/api/types/common";
import type { FeaFetcher, FeaRangeFetcher } from "@/services/fea/feaFetcher";
import type { ExpandedBeamSolids } from "@/services/feaBeamSolidsCompact";
import type { ModelStats } from "@/utils/stats/modelStats";

/** Thrown by a transport for a verb it has no implementation of.
 *
 * This is the honest answer, not a stand-in: the websocket transport has request correlation
 * (`Comms.request()`, `utils/comms/wsRequests.ts`) but no procedural verbs riding on it yet, so
 * every store method that needs a backend must fail visibly there rather than pretend. Consumers
 * that already tolerate a failed backend call (the cellbuilder store's catalog fetches fall back
 * to an empty list and warn) need no special handling; the ones that gate UI should read `canEdit`
 * instead of catching this. */
export class CapabilityUnavailableError extends Error {
  constructor(
    public readonly verb: string,
    public readonly transport: CapabilityTransport,
  ) {
    super(`${verb} is not available over the ${transport} transport`);
    this.name = "CapabilityUnavailableError";
  }
}

/** Thrown by `commitModel` when the stored model moved on since `baseRevision` was read.
 *
 * Optimistic concurrency is a property of the model store, not of HTTP, so the seam names it
 * rather than leaking the REST client's 409 to the cellbuilder. */
export class ProceduralCommitConflictError extends Error {
  constructor(
    public readonly modelId: string,
    public readonly baseRevision: number,
  ) {
    super(`commit of ${modelId} conflicts with a newer revision than ${baseRevision}`);
    this.name = "ProceduralCommitConflictError";
  }
}

/** Which transport answered. Consumers should not branch on this — it exists
 * for diagnostics and for tests that assert the right implementation was
 * selected. */
export type CapabilityTransport = "rest" | "ws";

/** Scope sentinel for a model that lives on local disk rather than in a per-scope store.
 *
 * `cellBuilderStore`'s `currentScopePart()` falls back to `"user:me"` when no real scope is
 * selected, which is the REST-oriented default and happens to be exactly what a websocket session
 * sees too (there is no `/api/me` to populate a scope there). Passing `"user:me"` in that case
 * would *work by accident* and quietly mean something real the day a local model is synced to a
 * server. This sentinel is what the
 * websocket transport passes instead: recognisable as "no real scope" on sight, and never produced
 * or interpreted by the REST path, so passing it there fails the same way any other unrecognised
 * scope segment would -- rejected by absence of support, not by a special-cased guard. */
export const LOCAL_MODEL_SCOPE = "local:disk";

/** Identifies the model whose take-off is wanted.
 *
 * REST fills all three (they address the `.stats.json` sidecar of a compiled
 * GLB). The websocket path has none of them — the model was pushed straight
 * into the viewer and the take-off rides inside the GLB — so all three are
 * nullable and the WS implementation ignores them entirely. */
export interface ModelStatsSource {
  scope?: string | null;
  modelId?: string | null;
  derivedKey?: string | null;
}

export interface ModelStatsResult {
  available: boolean;
  stats?: ModelStats | null;
}

export type StatsExportFormat = "xlsx" | "csv";

/** The viewer "Stats"/take-off capability. */
export interface ModelStatsCapability {
  readonly transport: CapabilityTransport;

  /** Resolve the take-off for `source`. Never throws for a model that simply
   * has none — it resolves to `{available:false}` so the panel can degrade to
   * its muted "take-off not available" state. */
  fetchStats(source: ModelStatsSource): Promise<ModelStatsResult>;

  /** Offer a take-off found embedded in a freshly-loaded GLB
   * (`asset.extras.model_stats`, written by `ada.visit.scene_converter`).
   *
   * Returns true if this transport is the one that sources stats that way, in
   * which case the caller should refresh the store. The REST implementation
   * returns false — the hosted viewer's authority is the server-side sidecar
   * (it can be refreshed and exported), so an embedded copy must not race it. */
  adoptEmbeddedStats(stats: ModelStats | null): boolean;

  /** Whether a server-rendered xlsx/csv export can be produced for `source`.
   * False on the websocket path: building the workbook is a backend job and
   * there is no backend. */
  canExport(source: ModelStatsSource): boolean;

  /** Download the take-off export. Only meaningful when `canExport` is true. */
  exportStats(source: ModelStatsSource, fmt: StatsExportFormat, tab?: string): Promise<void>;
}

/** Identifies the procedural model wanted, addressed the same way the take-off is.
 *
 * REST fills these to reach the stored model; the websocket path has none of them, because the
 * document rides inside the GLB that was pushed into the viewer. */
export interface ProceduralModelSource {
  scope?: string | null;
  modelId?: string | null;
}

export interface ProceduralModelResult {
  available: boolean;
  doc?: ProceduralDoc | null;
  /** The stored model's id, name and revision -- present on REST (it already reads the full
   * detail to answer this), absent on the websocket transport (there is no numeric revision
   * there; see `commitModel`'s docstring). A scene restore needs these to REOPEN a model, not
   * merely show its document, so it is the one consumer that must check they are there rather
   * than just `available`. */
  id?: string;
  name?: string;
  revision?: number;
  /** True only when the model is POSITIVELY confirmed not to exist any more (REST's 404) --
   * never set for `available: true`. Absent (or false) alongside `available: false` means the
   * fetch simply did not succeed for some other reason (a slow server at startup, a dropped
   * connection, a 500, the websocket transport's own disconnected/unknown-id case, which does
   * not distinguish the two): a caller that keeps its own "is this still around" record (a scene
   * restore) treats THAT case as "try again next time", the same as a stored file this scope's
   * server could not be asked about, and only drops the record once `gone` says so. `fetchModel`
   * itself never throws either way -- this is how the one resolved shape still carries the
   * difference. */
  gone?: boolean;
}

/** One entry in a local-disk model browser listing (``LIST_PROCEDURAL_MODELS``).
 * ``contentHash`` is the same sha256 hex digest
 * ``commitModel``/``fetchModel`` traffic in, so a browser row can be compared against a hash
 * already held (e.g. the currently-open model's ``knownHashes`` entry) without a round trip.
 * ``modifiedAt`` is Unix milliseconds -- display/sort only, never a concurrency token. */
export interface ProceduralModelEntry {
  modelId: string;
  contentHash: string;
  modifiedAt: number;
  sizeBytes: number;
}

/** Verb names `supports` can be asked about -- one per write/build verb on
 * `ProceduralModelCapability`, named for the method it gates. Deliberately a
 * closed union rather than `string`: adding a verb here is the reminder to
 * decide what each transport says about it. */
export type ProceduralVerb =
  | "commitModel"
  | "compileModel"
  | "previewModel"
  | "resyncEquipmentTypes"
  | "syncCatalogEntry"
  | "proposeRelocations"
  | "importXlsx"
  | "exportModel"
  | "listModels"
  | "storeCompiled";

/** The procedural model behind a compiled assembly.
 *
 * This is what the "Procedural equipment" and "Procedural system" panels read: which equipment a
 * clicked body belongs to, what space it stands in, its size, masses and rotation, and which
 * systems touch which of its ports. None of that is in the GLB's geometry, and all of it is in the
 * document the compiler was given.
 *
 * Those panels already existed and already worked -- over REST, because the only way to reach the
 * document was `viewerApi.getProceduralModel`. On the websocket path they rendered nothing at all,
 * which is exactly the failure this seam exists to stop. */
export interface ProceduralModelCapability {
  readonly transport: CapabilityTransport;

  /** Resolve the procedural document for `source`. Never throws for a model that simply has none
   * (an IFC import, a hand-built assembly) -- it resolves to `{available:false}`.
   *
   * This is the hook the websocket save/load verbs will plug into (see the ws/REST parity plan
   * in the docs); today it has NO consumer -- the embedded-document path goes through
   * `adoptEmbeddedModel` below, and the hosted viewer opens models through its own store. */
  fetchModel(source: ProceduralModelSource): Promise<ProceduralModelResult>;

  /** The scope's start-from templates (id, engine, document): on REST the server's list
   *  (`listProceduralTemplates`); a transport without them answers none. Never throws for a scope
   *  that has none. Optional: an older capability set has no such verb. */
  listTemplates?(scope: string): Promise<{id: string; engine: string; doc: ProceduralDoc}[]>;

  /** List the models this transport can `fetchModel` by id (LIST_PROCEDURAL_MODELS -- ws/REST
   * parity plan, step 6). Gated by `supports("listModels")`: the websocket transport lists the
   * local-disk directory `save`/`load` read and write; REST has no equivalent concept (a per-scope
   * model listing is a different, already-existing endpoint the panels reach some other way), so
   * its implementation is unreachable behind `supports` returning false rather than silently
   * returning an empty list. */
  listModels(scope: string): Promise<ProceduralModelEntry[]>;

  /** Offer a document found embedded in a freshly-loaded GLB
   * (`asset.extras.procedural_doc`, written by `ada.visit.scene_converter`).
   *
   * Returns true if this transport sources the model that way, in which case the caller should
   * load it into the cellbuilder store. REST returns false: the hosted viewer's authority is the
   * stored model, which can be edited and committed, and an embedded copy must not race it. */
  adoptEmbeddedModel(doc: ProceduralDoc | null): boolean;

  /** Whether the model this transport serves can be edited and committed back.
   *
   * False on the websocket path -- but note carefully what that does and does not mean. It is NOT
   * that nothing is listening: there is a live adapy process on the other end of the socket, and it
   * is what pushed this model into the viewer in the first place. It is that **no save verb is
   * implemented over the websocket transport yet**, so there is nowhere for an edit to go. That is a
   * gap in the protocol, not a property of the transport, and it is expected to close.
   *
   * Consumers should therefore gate editing UI on this flag rather than on "is this the websocket
   * path", so that when the verb lands, flipping this to true restores those controls with no other
   * change. `CellBuilderPanel` does exactly that. */
  readonly canEdit: boolean;

  /** Whether `verb` has a working implementation on THIS transport, independent of `canEdit`.
   *
   * `canEdit` answers one question -- "is there anywhere at all to commit an edit" -- and it
   * flips for the FIRST write verb that lands (save). Every verb after that lands on its own
   * schedule, so a control that calls a
   * *different* verb cannot infer "this works" from `canEdit` alone without either lying about
   * verbs that aren't there yet or reintroducing a second all-or-nothing flag next to it. `supports`
   * is the per-verb answer instead: REST supports every verb unconditionally (nothing here changes
   * REST behaviour); the websocket transport supports only the verbs it has actually implemented.
   * A control that would otherwise call a verb that only throws `CapabilityUnavailableError` should
   * gate on this rather than on `canEdit` or `transport`. */
  supports(verb: ProceduralVerb): boolean;

  // ---- Catalogs -----------------------------------------------------------------------------
  //
  // The dropdown catalogs the cellbuilder panel is built from. Over REST these are the per-scope
  // database catalog unioned with the code archetypes; the ws/REST parity plan notes a local
  // process serves the same lists from the in-process registries, so the seam keys them by kind
  // rather than by endpoint.

  /** List one catalog for `scope`. The result type follows `kind`. `engine` scopes the
   * cell/opening-type catalogs (that engine's own types first, then the built-ins); ignored
   * for every other kind. */
  listCatalog<K extends ProceduralCatalogKind>(scope: string, kind: K, engine?: string): Promise<ProceduralCatalogs[K]>;

  /** Blueprints are engine-scoped, so they take the engine the compile will dispatch to. */
  listBlueprints(scope: string, engine: string): Promise<ProceduralBlueprintOption[]>;

  /** A fingerprint of what the catalogs above are built from (workers' advertisements): it moves
   *  when they do. Null when this transport has none to report -- nothing then tells the catalogs
   *  went stale, and they are fetched only when a model opens. */
  advertisementRevision(): Promise<string | null>;

  /** Upsert one code archetype (`slug`) into the scope's database catalog. */
  syncCatalogEntry(scope: string, kind: ProceduralSyncableCatalogKind, slug: string): Promise<ProceduralCatalogSyncResult>;

  /** Upsert every equipment archetype into the scope's database catalog and report what moved. */
  resyncEquipmentTypes(scope: string): Promise<ProceduralResyncResult>;

  // ---- Model revisions ----------------------------------------------------------------------

  /** Commit `doc` as the next revision of `modelId`, given that the caller last read
   * `baseRevision`. Rejects with `ProceduralCommitConflictError` if the model moved on. */
  commitModel(scope: string, modelId: string, doc: ProceduralDoc, baseRevision: number): Promise<ProceduralCommitResult>;

  /** Create a model named `name` and commit `doc` as its first revision (an import the
   * browser parsed). Resolves to the stored model. */
  createModelWithDoc(scope: string, name: string, doc: unknown): Promise<ProceduralModelDetail>;

  // ---- Build jobs ---------------------------------------------------------------------------
  //
  // Compile, preview and export all answer with a `ProceduralCompileResponse`: either the
  // artifact is already cached (`cached`, no `job_id`) or a job was queued whose progress the
  // caller polls with `jobStatus` until it reports the `derived_key` of the finished artifact.

  /** Build the COMMITTED revision of `modelId`. */
  compileModel(scope: string, modelId: string, opts: ProceduralBuildOptions): Promise<ProceduralCompileResponse>;

  /** Build the given (uncommitted) `doc` as an ephemeral preview -- no revision bump. */
  previewModel(scope: string, modelId: string, doc: unknown, opts: ProceduralBuildOptions): Promise<ProceduralCompileResponse>;

  /** Poll a queued job. */
  jobStatus(jobId: string): Promise<ConvertResponse>;

  /** The stamp a compile of `doc` built OUTSIDE the server (in the browser) stores itself
   * with -- asked for when that compile starts, so the server orders it against every
   * other compile of the model. Gated by `supports("storeCompiled")`. */
  compiledTicket(
    scope: string,
    modelId: string,
    doc: unknown,
    opts: { lod: "sim" | "detail"; engine?: string | null },
  ): Promise<ProceduralCompiledTicket>;

  /** Store such a compile as the model's one stored compile of its variant, overwriting
   * it. Rejects (ApiError 409) when a newer compile is stored or the model moved on. */
  storeCompiled(
    scope: string,
    modelId: string,
    bytes: Uint8Array,
    ticket: ProceduralCompiledTicket,
  ): Promise<{ key: string; current: boolean }>;

  /** The engine's compile log for a finished (or failed) build, addressed by artifact key or by
   * the run that produced it. Resolves to an empty text for a build that has none. */
  fetchCompileLog(scope: string, modelId: string, derivedKey: string, runId?: string | null): Promise<ProceduralCompileLog>;

  /** Resolve a non-builtin engine to something the in-browser compiler can load. */
  resolveEngine(scope: string, engineId: string): Promise<ProceduralEngineResolved>;

  // ---- Export -------------------------------------------------------------------------------

  /** Produce a downloadable artifact of the COMMITTED revision in `format`. Same job contract
   * as `compileModel`; fetch the result with `downloadArtifact`. */
  exportModel(scope: string, modelId: string, format: ProceduralExportFormat, opts?: ProceduralExportOptions): Promise<ProceduralCompileResponse>;

  /** Hand the artifact stored under `key` to the user as a file download named `suggestedName`. */
  downloadArtifact(scope: string, key: string, suggestedName: string): Promise<void>;

  // ---- Import -------------------------------------------------------------------------------

  /** Stage an uploaded workbook and read which engine (if any) it declares. */
  stageXlsxImport(scope: string, data: Blob | ArrayBuffer): Promise<ProceduralXlsxDetect>;

  /** Queue the import of a staged workbook as a new model. Poll with `jobStatus`. */
  importXlsx(
    scope: string,
    body: ProceduralXlsxImportRequest,
    opts?: ProceduralWorkerChoice,
  ): Promise<ProceduralXlsxImportResponse>;

  /** Resolve the model an import job produced (its result artifact names the model). */
  fetchImportedModel(scope: string, derivedKey: string): Promise<ProceduralModelDetail>;

  // ---- Relocations --------------------------------------------------------------------------

  /** Ask for equipment relocation proposals for `modelId`. A null `job_id` means the analysis
   * was already cached under `derived_key`; otherwise poll with `jobStatus`. */
  proposeRelocations(
    scope: string,
    modelId: string,
    opts?: ProceduralWorkerChoice,
  ): Promise<ProceduralRelocationResponse>;

  /** Read the proposals an analysis stored under `key`. */
  fetchRelocations(scope: string, key: string): Promise<ProceduralRelocationResult>;

  // ---- Equipment preview --------------------------------------------------------------------

  /** The CAD preview GLB (possibly gzipped) of the equipment type `typeId`, or null if the type
   * has none. Used by the cellbuilder controller to show real equipment shapes in the cells. */
  fetchEquipmentPreviewGlb(scope: string, typeId: string): Promise<ArrayBuffer | null>;
}

/** The typed catalogs `listCatalog` serves, keyed by the kind a consumer asks for. */
export interface ProceduralCatalogs {
  equipmentTypes: ProceduralTypeOption[];
  cellTypes: ProceduralCellTypeOption[];
  openingTypes: ProceduralOpeningTypeOption[];
  systemTypes: ProceduralSystemTypeOption[];
  designRulesets: ProceduralDesignRulesetOption[];
  engines: ProceduralEngineSummary[];
  detailingEngines: DetailingEngineSummary[];
}

export type ProceduralCatalogKind = keyof ProceduralCatalogs;

/** The catalogs whose entries can be upserted one at a time from a code archetype. */
export type ProceduralSyncableCatalogKind = "equipmentTypes" | "systemTypes";

export interface ProceduralCatalogSyncResult {
  id: string;
  slug: string;
  revision: number;
}

export interface ProceduralResyncResult {
  created: string[];
  updated: string[];
  unchanged: string[];
  skipped: string[];
  /** Per-slug human-readable "what changed" (created/updated slugs only). */
  changes: Record<string, string[]>;
}

export interface ProceduralCommitResult {
  id: string;
  revision: number;
}

export type ProceduralLod = "sim" | "detail";

export interface ProceduralBuildOptions {
  /** Recompile even if the artifact for this document is cached. */
  force?: boolean;
  lod?: ProceduralLod;
  /** Procedural engine slug; null/undefined lets the server pick its default. */
  engine?: string | null;
  /** Fabrication-detail engine slug applied after the structural build; "none" = structural only. */
  detailing?: string | null;
  detailingOptions?: DetailingOptionsPayload | null;
  /** The user chose the worker over the in-browser compile (X-Ada-Run-On). */
  runOnWorker?: boolean;
}

export interface ProceduralCompileLog {
  text: string;
  runId: string;
}

export type ProceduralExportFormat = "xlsx" | "ifc" | "gxml" | "gnx";

export interface ProceduralExportOptions {
  force?: boolean;
  /** xlsx only: the engine whose workbook layout to write. */
  engine?: string | null;
  /** ifc only: include CAD geometry. */
  cad?: boolean;
  /** The user chose the worker over the browser (X-Ada-Run-On). */
  runOnWorker?: boolean;
}

/** A worker job the browser could also have run: `runOnWorker` says the worker was
 * chosen over it (X-Ada-Run-On), which the server judges by the execution policy. */
export interface ProceduralWorkerChoice {
  runOnWorker?: boolean;
}

export interface ProceduralXlsxImportRequest {
  source_key: string;
  engine: string;
  name: string;
}

export interface ProceduralXlsxImportResponse {
  job_id: string;
  derived_key: string;
}

export interface ProceduralRelocationResponse {
  job_id: string | null;
  derived_key: string;
}

// =============================================================================
// Store- and scene-layer capabilities (seams 3)
//
// The domains below are what the stores (`state/**`) and the scene/loader layer
// (`utils/scene/**`, `components/viewer/sceneHelpers/**`) used to reach straight
// through `viewerApi` for. Each is one cohesive interface with a per-verb
// `supports()`, exactly like `ProceduralModelCapability`: REST answers every
// verb by delegating to `viewerApi`; the websocket transport answers the ones
// it has a wire verb for and refuses the rest with `CapabilityUnavailableError`.
// Today that is only FEA (GET_FEA_MANIFEST / GET_FEA_BLOB, for a bake
// `FEAResult.show()` registered); LIST_FILE_OBJECTS / VIEW_FILE_OBJECT push a
// whole file into the scene, they do not serve a blob by key -- so every other
// `supports()` here is false over the websocket, and the scene handlers that
// used to branch on `runtime.isRestMode()` now ask the verb they need instead.
//
// Kept in one block after the procedural seam so the two can be merged
// independently. `scripts/check-capability-seam.mjs` is what keeps the stores
// and the scene layer from growing a runtime `viewerApi` import again.
// =============================================================================

// ---- Files --------------------------------------------------------------------------------
//
// Stored blobs, addressed by scope + key: read them (whole, or as a URL the
// browser can stream), and the two upload paths (buffered through the API, or
// presigned straight to the object store with progress heartbeats).

export type FilesVerb =
  | "listFiles"
  | "fetchBlob"
  | "blobUrl"
  | "requestDownloadUrl"
  | "requestUploadUrl"
  | "reportUploadProgress"
  | "completeUpload"
  | "putBlob";

/** A presigned GET the browser can stream a stored object from directly. */
export interface PresignedDownload {
  url: string;
  key: string;
  method: string;
  expires_in_seconds: number;
  size: number;
}

/** A presigned PUT for a direct-to-store upload. `content_encoding` is the
 * server's hint to compress the body (see `upload_source_file.ts`). */
export interface PresignedUpload {
  url: string;
  key: string;
  method: string;
  expires_in_seconds: number;
  content_encoding?: string | null;
}

export type UploadProgressHandler = (loaded: number, total: number) => void;

export interface FilesCapability {
  readonly transport: CapabilityTransport;
  supports(verb: FilesVerb): boolean;
  /** The scope's stored files (keys and sizes), as the storage browser lists them. */
  listFiles(scope: ScopeUrl): Promise<FileEntry[]>;

  /** The whole object under `key`, decoded (the server forwards Content-Encoding). */
  fetchBlob(scope: ScopeUrl, key: string): Promise<ArrayBuffer>;

  /** An authed, streamable URL for the object under `key`. Only meaningful when
   * `supports("blobUrl")`: over the websocket there is no URL to hand out. */
  blobUrl(scope: ScopeUrl, key: string): string;

  /** Ask the backend to presign a direct download. Rejects when the store
   * cannot presign (a local backend 503s); callers fall back to `blobUrl`. */
  requestDownloadUrl(scope: ScopeUrl, key: string): Promise<PresignedDownload>;

  /** Ask the backend to presign a direct upload of `size` bytes to `key`. */
  requestUploadUrl(scope: ScopeUrl, key: string, size?: number): Promise<PresignedUpload>;

  /** Heartbeat the progress of a presigned upload so other viewers can see it. */
  reportUploadProgress(scope: ScopeUrl, key: string, loaded: number, total: number): Promise<void>;

  /** Finalise a presigned upload once the PUT succeeded. */
  completeUpload(scope: ScopeUrl, key: string): Promise<{ key: string; size: number }>;

  /** Buffered upload through the API, with upload progress. */
  putBlob(scope: ScopeUrl, key: string, body: BodyInit, opts?: { onProgress?: UploadProgressHandler }): Promise<void>;
}

// ---- FEA results --------------------------------------------------------------------------
//
// The streaming FEA viewer's entry point: the baked manifest of a result file,
// and the fetchers its mesh, field and sidecar files are read through. Over
// REST those are the blobs under `_derived/<src>.fea/` (`makeViewerApiFetcher`);
// over the websocket, the bake `FEAResult.show()` registered with the local
// server (GET_FEA_MANIFEST / GET_FEA_BLOB). The loader in
// `utils/scene/handlers/load_fea_streaming` only ever sees the fetchers.

export type FeaVerb = "fetchManifest" | "fieldFetchers";

/** What the streaming loader reads one source's bake through. `cacheKey` keys the
 * parsed-blob caches, so two bakes of a source (a result shown again) never share
 * entries. */
export interface FeaFetchers {
  fetcher: FeaFetcher;
  rangeFetcher: FeaRangeFetcher;
  cacheKey: string;
}

export interface FeaManifestProgress {
  jobId: string;
  stage: string;
  progress: number;
  status: "queued" | "running" | "done";
}

export interface FeaManifestOptions {
  onProgress?: (info: FeaManifestProgress) => void;
  signal?: AbortSignal;
  /** Mesh first: each preliminary manifest a running bake ships (the mesh, then
   *  fields as they land), before the call resolves with the final one. A
   *  transport without partial results never calls it. */
  onPartial?: (manifest: FeaManifest, info: {jobId: string}) => void | Promise<void>;
  /** The user chose the worker over an in-browser bake (X-Ada-Run-On). */
  runOnWorker?: boolean;
}

export interface FeaCapability {
  readonly transport: CapabilityTransport;
  supports(verb: FeaVerb): boolean;

  /** The manifest of `sourceKey`'s FEA bake, baking it first if needed --
   * `onProgress` reports the queue/bake and `signal` aborts the poll. */
  fetchManifest(scope: ScopeUrl, sourceKey: string, opts?: FeaManifestOptions): Promise<FeaManifest>;

  /** The fetchers for the files of `sourceKey`'s bake (manifest-relative filenames:
   * `fea.mesh.glb`, `fea.<field>.bin`, ...). */
  fieldFetchers(scope: ScopeUrl, sourceKey: string): FeaFetchers;
}

// ---- Compute ------------------------------------------------------------------------------
//
// The adacpp kernels the viewer runs on data it already holds. In the browser they are
// WebAssembly modules served from `/wasm/` (the REST viewer); the websocket viewer opens
// from `file://`, where there is no `/wasm/` to load them from, so its implementation asks
// the Python process on the other end of the socket to run the same adacpp function
// (CALL_KERNEL, `ada.comms.msg_handling.kernel_calls`). Same inputs, same arrays back.
// One verb per kernel, added as each one is moved behind the seam.

export type ComputeVerb = "expandBeamSolids";

export interface ComputeCapability {
  readonly transport: CapabilityTransport;
  supports(verb: ComputeVerb): boolean;

  /** Sweep the compact beam-solid artefact (AFBS bytes, `beam_solids_compact_url`) into the
   * beam mesh, its per-beam draw ranges and its warp mapping. `mainPositions` is the main FEA
   * mesh's position buffer: the artefact's node indices point into it. */
  expandBeamSolids(compact: ArrayBuffer, mainPositions: Float32Array): Promise<ExpandedBeamSolids>;
}

// ---- Conversion jobs ----------------------------------------------------------------------
//
// The worker job queue behind conversions and catalog inference. Only the poll
// lives here today; the ensure-converted orchestration stays in
// `services/conversion` (it owns the conversion store's toast rows).

export type ConversionVerb = "jobStatus";

export interface ConversionCapability {
  readonly transport: CapabilityTransport;
  supports(verb: ConversionVerb): boolean;

  /** Poll a queued worker job. */
  jobStatus(jobId: string): Promise<ConvertResponse>;
}

// ---- Per-scope catalogs -------------------------------------------------------------------
//
// The editable equipment-type, system-template and procedural-engine catalogs
// (`equipmentCatalogStore`, `engineCatalogStore`). The read-only unions with the
// code archetypes, and the sync of one archetype into the catalog, are already
// `ProceduralModelCapability.listCatalog` / `syncCatalogEntry`; this is the
// draft-based CRUD next to them.

export type CatalogVerb =
  | "listEquipmentTypes"
  | "createEquipmentType"
  | "getEquipmentType"
  | "updateEquipmentType"
  | "deleteEquipmentType"
  | "uploadEquipmentCad"
  | "copyEquipmentCadFromScope"
  | "inferEquipmentBbox"
  | "listSystemTemplates"
  | "createSystemTemplate"
  | "getSystemTemplate"
  | "updateSystemTemplate"
  | "deleteSystemTemplate"
  | "createEngine"
  | "getEngine"
  | "updateEngine"
  | "deleteEngine";

/** The editable fields of a catalog entry, committed under optimistic concurrency. */
export interface CatalogEntryFields<Doc> {
  name: string;
  slug?: string;
  description?: string | null;
  doc: Doc;
}

export interface CatalogRevision {
  id: string;
  revision: number;
}

/** A worker job handle: poll `job_id` with `ConversionCapability.jobStatus`. */
export interface CatalogJobHandle {
  /** The worker job to poll; null when the server did the work in the
   * request (a local viewer has no worker) and answered ``status: "done"``. */
  job_id: string | null;
  derived_key: string;
  status?: "done";
}

export interface CatalogCapability {
  readonly transport: CapabilityTransport;
  supports(verb: CatalogVerb): boolean;

  // equipment types
  listEquipmentTypes(scope: ScopeUrl): Promise<EquipmentTypeSummary[]>;
  createEquipmentType(scope: ScopeUrl, name: string): Promise<EquipmentTypeDetail>;
  getEquipmentType(scope: ScopeUrl, typeId: string): Promise<EquipmentTypeDetail>;
  updateEquipmentType(
    scope: ScopeUrl,
    typeId: string,
    fields: CatalogEntryFields<EquipmentTypeDoc>,
    baseRevision: number,
  ): Promise<CatalogRevision>;
  deleteEquipmentType(scope: ScopeUrl, typeId: string): Promise<void>;
  /** Attach a CAD asset to the type; the bbox and preview are inferred from it. */
  uploadEquipmentCad(scope: ScopeUrl, typeId: string, filename: string, data: Blob | ArrayBuffer): Promise<{ cad_key: string }>;
  /** Attach an already-stored file of the scope as the type's CAD asset. */
  copyEquipmentCadFromScope(scope: ScopeUrl, typeId: string, sourceKey: string): Promise<{ cad_key: string }>;
  /** Queue the bbox + preview inference from the linked CAD asset. */
  inferEquipmentBbox(scope: ScopeUrl, typeId: string): Promise<CatalogJobHandle>;

  // system templates
  listSystemTemplates(scope: ScopeUrl): Promise<SystemTemplateSummary[]>;
  createSystemTemplate(scope: ScopeUrl, name: string): Promise<SystemTemplateDetail>;
  getSystemTemplate(scope: ScopeUrl, templateId: string): Promise<SystemTemplateDetail>;
  updateSystemTemplate(
    scope: ScopeUrl,
    templateId: string,
    fields: CatalogEntryFields<SystemTemplateDoc>,
    baseRevision: number,
  ): Promise<CatalogRevision>;
  deleteSystemTemplate(scope: ScopeUrl, templateId: string): Promise<void>;

  // procedural engines (the list is `ProceduralModelCapability.listCatalog(scope, "engines")`)
  createEngine(scope: ScopeUrl, name: string): Promise<ProceduralEngineDetail>;
  getEngine(scope: ScopeUrl, engineId: string): Promise<ProceduralEngineDetail>;
  updateEngine(
    scope: ScopeUrl,
    engineId: string,
    fields: CatalogEntryFields<ProceduralEngineDoc>,
    baseRevision: number,
  ): Promise<CatalogRevision>;
  deleteEngine(scope: ScopeUrl, engineId: string): Promise<void>;
}

// ---- Components ---------------------------------------------------------------------------
//
// The published component specs of a scope (`componentSpecsStore`), which gate
// the Component-view toggle and feed the component controls panel.

export type ComponentsVerb = "fetchSpecs";

export interface ComponentsCapability {
  readonly transport: CapabilityTransport;
  supports(verb: ComponentsVerb): boolean;

  fetchSpecs(scope: ScopeUrl): Promise<ComponentSpecsResponse>;
}

// ---- Metrics ------------------------------------------------------------------------------
//
// Admin-only load and render telemetry (`loadMetrics`, `renderProfiler`).
// Best-effort by contract: the REST client already swallows its own errors,
// and the recorders gate on `supports()` so a transport with nowhere to send
// a record pays nothing.

export type MetricsVerb = "recordViewLoad" | "recordRenderProfile";

export interface ViewLoadRecord {
  key: string;
  status?: "ok" | "error";
  duration_ms?: number | null;
  read_bytes?: number | null;
  write_bytes?: number | null;
  peak_rss_kb?: number | null;
  error?: string | null;
  traceback?: string | null;
  client_metrics?: Record<string, unknown> | null;
}

export interface RenderProfileRecord {
  key: string;
  duration_ms?: number | null;
  client_metrics?: Record<string, unknown> | null;
}

export interface MetricsCapability {
  readonly transport: CapabilityTransport;
  supports(verb: MetricsVerb): boolean;

  recordViewLoad(scope: ScopeUrl, record: ViewLoadRecord): Promise<void>;
  recordRenderProfile(scope: ScopeUrl, record: RenderProfileRecord): Promise<void>;
}

/** The runtime-selected capability set. One instance per transport; see
 * `index.ts`. */
export interface ViewerCapabilities {
  readonly transport: CapabilityTransport;
  readonly stats: ModelStatsCapability;
  readonly procedural: ProceduralModelCapability;
  // ---- seams 3: store- and scene-layer domains (see the block above) ----
  readonly files: FilesCapability;
  readonly fea: FeaCapability;
  readonly compute: ComputeCapability;
  readonly conversion: ConversionCapability;
  readonly catalog: CatalogCapability;
  readonly components: ComponentsCapability;
  readonly metrics: MetricsCapability;
}
