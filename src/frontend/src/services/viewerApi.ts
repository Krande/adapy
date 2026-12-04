// Typed client for the hosted viewer's REST API. Every fetch against
// /api/* should go through this module so the URL shape, error
// handling, auth header, and types live in one place.
//
// Pure module — no React, no zustand. Callers compose with stores.
//
// The implementation lives in ./api/ as one module per domain (files,
// conversion, fea, procedural, admin*, ...), each importing only
// ./api/client.ts for the shared fetch wrapper/error type. This file
// aggregates them into the single `viewerApi` object every caller (and
// every out-of-tree plugin, via the plugin API's `viewer-core/app.ts`
// re-export) has always imported, and re-exports every DTO type so
// `@/services/viewerApi` keeps working unchanged.

import { authApi } from "./api/auth";
import { filesApi } from "./api/files";
import { conversionApi } from "./api/conversion";
import { feaApi } from "./api/fea";
import { componentsApi } from "./api/components";
import { proceduralApi } from "./api/procedural";
import { proceduralCatalogApi } from "./api/proceduralCatalog";
import { equipmentTypesApi } from "./api/equipmentTypes";
import { systemTemplatesApi } from "./api/systemTemplates";
import { pluginsApi } from "./api/plugins";
import { adminAuditApi } from "./api/adminAudit";
import { adminCorpusApi } from "./api/adminCorpus";
import { adminProjectsApi } from "./api/adminProjects";
import { assetSchedulesApi } from "./api/assetSchedules";
import { providerGrantsApi } from "./api/providerGrants";
import { pluginAccessApi } from "./api/pluginAccess";
import { attributeSearchApi } from "./api/attributeSearch";
import { searchExportApi } from "./api/searchExport";
import { adminStorageApi } from "./api/adminStorage";
import { adminDbApi } from "./api/adminDb";
import { adminUsersApi } from "./api/adminUsers";
import { workersApi } from "./api/workers";
import { metricsApi } from "./api/metrics";
import { settingsApi } from "./api/settings";
import { preferencesApi } from "./api/preferences";
export { ApiError } from "./api/client";

export const viewerApi = {
  ...authApi,
  ...filesApi,
  ...conversionApi,
  ...feaApi,
  ...componentsApi,
  ...proceduralApi,
  ...proceduralCatalogApi,
  ...equipmentTypesApi,
  ...systemTemplatesApi,
  ...pluginsApi,
  ...adminAuditApi,
  ...adminCorpusApi,
  ...adminProjectsApi,
  ...assetSchedulesApi,
  ...providerGrantsApi,
  ...pluginAccessApi,
  ...attributeSearchApi,
  ...searchExportApi,
  ...adminStorageApi,
  ...adminDbApi,
  ...adminUsersApi,
  ...workersApi,
  ...metricsApi,
  ...settingsApi,
  ...preferencesApi,
};

// ── Re-exported DTO types (unchanged import path for ~90 call sites
// and out-of-tree plugins) ────────────────────────────────────────

export type { TargetFormat, ConvertStatus, ScopeUrl } from "./api/client";
export type { ProviderGrant, ProviderGrantInput } from "@/assets/providerGrants";
export type { PluginAccessGate, PluginAccessRef, PluginAccessRow } from "./api/pluginAccess";
export type {
  ApplyCursor,
  AssetSchedulesListing,
  ChangeItem,
  ChangeRun,
  ProviderSchedule,
  ProviderScheduleJob,
  ProviderSchedules,
  ScheduleChoice,
  ScheduleSetting,
  SweepItem,
  SweepDefaults,
  CollectionSettings,
  OverridableSetting,
  RunBudget,
  SweepItemTimings,
  SweepRun,
} from "./api/assetSchedules";
export type {
  SearchCollection,
  SearchDepth,
  SearchHit,
  SearchPartitionFilter,
  SearchPathEntry,
  SearchQuery,
  SearchResponse,
  SearchValueCount,
  SearchValueList,
  SearchWhere,
} from "./api/attributeSearch";
export type {
  ExportAlso,
  ExportDoc,
  ExportFileCounts,
  ExportFileError,
  ExportHit,
  ExportItem,
  ExportItemStatus,
  ExportItemTimings,
  ExportJobTimings,
  ExportRequest,
  ExportRun,
  FileMeta,
} from "./api/searchExport";
export type {
  DbAreaStorage,
  DbAttrProviderShare,
  DbAttrShare,
  DbAttributeDuplicates,
  DbAttributePartition,
  DbDuplicateGroup,
  DbFoldResult,
  DbPruneRevisionsResult,
  DbPruneRevisionsSpec,
  DbCollectionRef,
  DbPruneArea,
  DbPruneResult,
  DbPruneSpec,
  DbRetentionLastRun,
  DbCell,
  DbStorageReport,
  DbTableColumn,
  DbTableRows,
  DbTableStorage,
  DbPurgeKind,
  DbPurgeSpec,
  DbPurgeResult,
  DbOverlapGroup,
  DbOverlaps,
  DbPrecedenceRule,
  DbResolveSpec,
  DbResolveResult,
  DbValuesBackfillResult,
} from "./api/adminDb";
export type {
  MovedKeyEntry,
  MoveKeysResult,
  UploadingFields,
  FileEntry,
  DerivedBlob,
  AdminFileEntry,
} from "./api/types/common";
export type { MeResponse } from "./api/auth";
export type { ConvertResponse, ConvertTargetsResponse } from "./api/conversion";
export type {
  ResultMetaField,
  ResultMeta,
  FeaManifestStep,
  FeaScalarRange,
  FeaFieldCategory,
  FeaManifestFieldPerType,
  FeaManifestField,
  FeaManifest,
  FeaModelInfo,
  FeaManifestLineage,
  FeaManifestLineageGroup,
  FeaHistoryRegionKind,
  FeaHistoryDomain,
  FeaHistoryRegion,
  FeaHistoryVariable,
  FeaHistoryStep,
  FeaHistorySeries,
  FeaManifestHistory,
  FeaDerivedComponent,
  FeaCombinationStep,
  FeaLazyCases,
  FeaCaseField,
  FeaCaseOverlay,
  FeaEnvelope,
} from "./api/fea";
export type {
  ComponentSpecRoleSchema,
  ComponentSpecSchema,
  ComponentSpecManifestEntry,
  ComponentSpecsResponse,
  ComponentsProfilesResponse,
  ComponentBuildPayload,
  ComponentBuildResponse,
} from "./api/components";
export type {
  AuditEntry,
  ConvertMeta,
  CppProfilePhase,
  CppProfileThread,
  CppProfile,
  AuditFilters,
  AuditCongestion,
  AuditSummary,
} from "./api/types/audit";
export type {
  WorkerPackage,
  CompressionSweepState,
  WorkerConversion,
  WorkerUtilitySpec,
  WorkerEntry,
} from "./api/workers";
export type {
  AuditRun,
  AuditCellHistoryRow,
  IssueTargetConfig,
  AuditIssue,
  AuditIssueRecheck,
  AuditIssueRecheckStart,
  AuditRunJob,
  AuditSchedule,
} from "./api/adminAudit";
export type {
  PerfCell,
  PerfHotspotRow,
  PerfHotspotsResp,
  PerfReport,
  PerfThresholdsResp,
  ProfileStatsRow,
  ProfileStatsResp,
  MetricsSample,
  MetricsHistoryResp,
} from "./api/metrics";
export type { AdminProject, CliTokenRecord, ProjectMember } from "./api/adminProjects";
export type {
  AdminExecutionPolicy,
  AdminUser,
  AdminUserExecutionPolicy,
  AdminUserProject,
  AdminUserWorkerAccess,
} from "./api/adminUsers";
export type { WorkerAccessPolicy } from "./api/auth";
export type { Corpus } from "./api/adminCorpus";
export type { PluginJobSchedule, BackendPluginSpec } from "./api/plugins";
export type {
  ProceduralModelSummary,
  ProceduralModelDetail,
  ProceduralTemplate,
  ProceduralDoc,
  ProceduralCompileResponse,
  ProceduralCompiledStatus,
  ProceduralCompiledTicket,
  ProceduralXlsxDetect,
  ProceduralRelocation,
  ProceduralRelocationResult,
} from "./api/procedural";
export type {
  TypeOrigin,
  TypePortSummary,
  ProceduralTypeOption,
  ProceduralSystemTypeOption,
  ProceduralCellTypeOption,
  ProceduralOpeningTypeOption,
  ProceduralDesignRulesetOption,
  ProceduralBlueprintOption,
  ProceduralEngineKind,
  ProceduralEngineDoc,
  ProceduralEngineSummary,
  ProceduralEngineDetail,
  ProceduralDefaultEngine,
  ProceduralEngineResolved,
  DetailingFieldSpec,
  DetailingJointTypeSpec,
  DetailingEngineSummary,
  DetailingOptionsPayload,
} from "./api/proceduralCatalog";
export type {
  PortDirection,
  PortCategory,
  CatalogPort,
  EquipmentTypeDoc,
  EquipmentTypeSummary,
  EquipmentTypeDetail,
} from "./api/equipmentTypes";
export type {
  SystemTemplateType,
  SystemTemplateDoc,
  SystemTemplateSummary,
  SystemTemplateDetail,
} from "./api/systemTemplates";
