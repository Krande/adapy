// The partition document: one FEA partition of one joint (a sub-model), stored as its own asset
// next to the model it partitions -- `<name>.partition.json`, schema
// `ada.hexpipe/partition-doc@1` -- and linked to that source model.
//
//   { schema: "ada.hexpipe/partition-doc@1",
//     name, created_by?, created_at?, updated_at?,
//     inputs:  { source?: {kind: "file", source_key} | {kind: "node", provider, collection, subject, ...} },
//     options: <partition@1 options: fuse / partition / mesh>,
//     journal: [ JournalFeature... ],              // feature 0 is always auto_partition
//     result:  { partition?: <partition@1 inline>, cells_glb?, topo_glb?, mesh_glb?, quality?, build? } }
//
// The result files are CACHES: rebuilt from inputs + options + journal, stale when their build no
// longer matches. The pipeline's own output, a bare `ada.hexpipe/partition@1` document, is read
// too: it is wrapped as a document with only its auto partition.
//
// Who may edit: a signed-in user their own documents; an administrator any (`useIsAdmin`).
//
// No stores, no three.js: node-testable.

import type { JournalFeature } from "@/utils/partition/journal";

export const PARTITION_DOC_SCHEMA = "ada.hexpipe/partition-doc@1";
export const PARTITION_RESULT_SCHEMA = "ada.hexpipe/partition@1";
export const PARTITION_SUFFIX = ".partition.json";

export type Technique = "sweep" | "free" | "structured" | "unmeshed";

/** One cell of a `partition@1` result. */
export interface PartitionCell {
  readonly id: number;
  readonly sources: readonly string[];
  readonly technique: Technique | string;
  /** A point inside the cell: its locator. */
  readonly point: readonly [number, number, number];
  readonly centroid?: readonly [number, number, number];
  readonly volume?: number;
  readonly sweep_dir?: readonly [number, number, number] | null;
  readonly thickness?: number | null;
  readonly n_layers?: number | null;
  /** Why the cell is not swept (empty when it is). */
  readonly reason?: string;
  readonly sliver?: boolean;
  /** The sweep path edge's locator (its midpoint). */
  readonly sweep_edge?: readonly [number, number, number] | null;
}

/** One edge seed of a `partition@1` result, located by the edge's midpoint. */
export interface PartitionSeed {
  readonly point: readonly [number, number, number];
  readonly length?: number;
  readonly n: number;
  readonly role?: string;
}

export interface PartitionMeshOptions {
  readonly element_size?: number;
  readonly min_layers?: number;
  readonly order?: number;
  readonly even_divisions?: boolean;
  /** "none": a cell that cannot be swept stays unmeshed (Abaqus orange); else a tet fallback (pink). */
  readonly fallback?: string;
  readonly [k: string]: unknown;
}

export interface PartitionOptions {
  readonly fuse?: Record<string, unknown>;
  readonly partition?: Record<string, unknown>;
  readonly mesh?: PartitionMeshOptions;
}

export interface PartitionReport {
  readonly stage: string;
  readonly items?: readonly unknown[];
  readonly stats?: Record<string, unknown>;
}

/** The partition pipeline's result. */
export interface PartitionResult {
  readonly schema: typeof PARTITION_RESULT_SCHEMA;
  readonly units: string;
  readonly cells: readonly PartitionCell[];
  readonly seeds: readonly PartitionSeed[];
  readonly options: PartitionOptions;
  readonly reports: readonly PartitionReport[];
  /** The source bodies by name: what kind each is (plate, solid). Geometry is left out. */
  readonly sources: Readonly<Record<string, { kind?: string; thickness?: number }>>;
}

export type PartitionSource =
  | { readonly kind: "file"; readonly source_key: string }
  | { readonly kind: "node"; readonly provider: string; readonly collection: string; readonly subject: string; readonly revision?: string | null; readonly node?: string | null };

export interface PartitionResultRefs {
  /** The result inline (a document read from a bare partition@1 file keeps it here). */
  readonly partition?: PartitionResult;
  /** Storage keys of the cached files beside the document. */
  readonly cells_glb?: string;
  readonly topo_glb?: string;
  readonly mesh_glb?: string;
  readonly quality?: string;
  readonly build?: string;
}

export interface PartitionDoc {
  readonly schema: typeof PARTITION_DOC_SCHEMA;
  readonly name: string;
  readonly created_by?: string;
  readonly created_at?: string;
  readonly updated_at?: string;
  readonly inputs: { readonly source?: PartitionSource };
  readonly options: PartitionOptions;
  readonly journal: readonly JournalFeature[];
  readonly result: PartitionResultRefs;
}

export class PartitionDocError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "PartitionDocError";
  }
}

type Rec = Record<string, unknown>;
const isRec = (v: unknown): v is Rec => !!v && typeof v === "object" && !Array.isArray(v);
const vec3 = (v: unknown): [number, number, number] | null =>
  Array.isArray(v) && v.length >= 3 && v.slice(0, 3).every((x) => typeof x === "number" && Number.isFinite(x)) ? [v[0], v[1], v[2]] : null;

function parseCell(raw: unknown): PartitionCell | null {
  if (!isRec(raw) || typeof raw.id !== "number") return null;
  const point = vec3(raw.point) ?? vec3(raw.centroid);
  if (!point) return null;
  return {
    id: raw.id,
    sources: Array.isArray(raw.sources) ? raw.sources.filter((s): s is string => typeof s === "string") : [],
    technique: typeof raw.technique === "string" ? raw.technique : "free",
    point,
    ...(vec3(raw.centroid) ? { centroid: vec3(raw.centroid)! } : {}),
    ...(typeof raw.volume === "number" ? { volume: raw.volume } : {}),
    sweep_dir: vec3(raw.sweep_dir),
    thickness: typeof raw.thickness === "number" ? raw.thickness : null,
    n_layers: typeof raw.n_layers === "number" ? raw.n_layers : null,
    reason: typeof raw.reason === "string" ? raw.reason : "",
    sliver: raw.sliver === true,
    sweep_edge: vec3(raw.sweep_edge),
  };
}

function parseSeed(raw: unknown): PartitionSeed | null {
  if (!isRec(raw)) return null;
  const point = vec3(raw.point);
  if (!point || typeof raw.n !== "number") return null;
  return { point, n: raw.n, ...(typeof raw.length === "number" ? { length: raw.length } : {}), role: typeof raw.role === "string" ? raw.role : "other" };
}

/** A `partition@1` result; the B-rep text is dropped (the viewer never parses B-rep). */
export function parsePartitionResult(raw: unknown): PartitionResult {
  if (!isRec(raw) || raw.schema !== PARTITION_RESULT_SCHEMA) throw new PartitionDocError(`not a ${PARTITION_RESULT_SCHEMA} document`);
  const sources: Record<string, { kind?: string; thickness?: number }> = {};
  if (isRec(raw.sources)) {
    for (const [name, s] of Object.entries(raw.sources)) {
      if (!isRec(s)) continue;
      sources[name] = {
        ...(typeof s.kind === "string" ? { kind: s.kind } : {}),
        ...(typeof s.thickness === "number" ? { thickness: s.thickness } : {}),
      };
    }
  }
  return {
    schema: PARTITION_RESULT_SCHEMA,
    units: typeof raw.units === "string" ? raw.units : "m",
    cells: (Array.isArray(raw.cells) ? raw.cells : []).map(parseCell).filter((c): c is PartitionCell => c !== null),
    seeds: (Array.isArray(raw.seeds) ? raw.seeds : []).map(parseSeed).filter((s): s is PartitionSeed => s !== null),
    options: isRec(raw.options) ? (raw.options as PartitionOptions) : {},
    reports: (Array.isArray(raw.reports) ? raw.reports : []).filter(isRec).map((r) => ({
      stage: typeof r.stage === "string" ? r.stage : "",
      ...(Array.isArray(r.items) ? { items: r.items } : {}),
      ...(isRec(r.stats) ? { stats: r.stats } : {}),
    })),
    sources,
  };
}

/** The auto partition every journal starts with. */
export function autoPartitionFeature(options: PartitionOptions): JournalFeature {
  return { id: "f0", op: "auto_partition", enabled: true, targets: [], params: { options } };
}

/**
 * A partition document from a stored or dropped file: a `partition-doc@1` as is, or a bare
 * `partition@1` result wrapped with its auto partition. Anything else throws.
 */
export function parsePartitionFile(raw: unknown, name = "partition"): PartitionDoc {
  const value = typeof raw === "string" ? (JSON.parse(raw) as unknown) : raw;
  if (!isRec(value)) throw new PartitionDocError("a partition file must hold a JSON object");
  if (value.schema === PARTITION_RESULT_SCHEMA) {
    const result = parsePartitionResult(value);
    return {
      schema: PARTITION_DOC_SCHEMA,
      name,
      inputs: {},
      options: result.options,
      journal: [autoPartitionFeature(result.options)],
      result: { partition: result },
    };
  }
  if (value.schema !== PARTITION_DOC_SCHEMA) throw new PartitionDocError(`unknown partition schema ${JSON.stringify(value.schema)}`);
  const resultRaw = isRec(value.result) ? value.result : {};
  const str = (v: unknown) => (typeof v === "string" && v ? v : undefined);
  const journal = (Array.isArray(value.journal) ? value.journal : []).filter(isRec).map((f, i) => ({
    id: typeof f.id === "string" ? f.id : `f${i}`,
    op: String(f.op ?? "") as JournalFeature["op"],
    enabled: f.enabled !== false,
    targets: Array.isArray(f.targets) ? (f.targets as JournalFeature["targets"]) : [],
    params: isRec(f.params) ? f.params : {},
  }));
  const source = isRec(value.inputs) && isRec(value.inputs.source) ? (value.inputs.source as PartitionSource) : undefined;
  return {
    schema: PARTITION_DOC_SCHEMA,
    name: str(value.name) ?? name,
    ...(str(value.created_by) ? { created_by: str(value.created_by) } : {}),
    ...(str(value.created_at) ? { created_at: str(value.created_at) } : {}),
    ...(str(value.updated_at) ? { updated_at: str(value.updated_at) } : {}),
    inputs: source ? { source } : {},
    options: isRec(value.options) ? (value.options as PartitionOptions) : {},
    journal: journal.length ? journal : [autoPartitionFeature(isRec(value.options) ? (value.options as PartitionOptions) : {})],
    result: {
      ...(isRec(resultRaw.partition) ? { partition: parsePartitionResult(resultRaw.partition) } : {}),
      ...(str(resultRaw.cells_glb) ? { cells_glb: str(resultRaw.cells_glb) } : {}),
      ...(str(resultRaw.topo_glb) ? { topo_glb: str(resultRaw.topo_glb) } : {}),
      ...(str(resultRaw.mesh_glb) ? { mesh_glb: str(resultRaw.mesh_glb) } : {}),
      ...(str(resultRaw.quality) ? { quality: str(resultRaw.quality) } : {}),
      ...(str(resultRaw.build) ? { build: str(resultRaw.build) } : {}),
    },
  };
}

/** The stored JSON text. Feature run state (`status`, `message`, `candidates`) is not stored. */
export function serialisePartitionDoc(doc: PartitionDoc): string {
  const journal = doc.journal.map(({ id, op, enabled, targets, params }) => ({ id, op, enabled, targets, params }));
  return `${JSON.stringify({ ...doc, journal }, null, 2)}\n`;
}

/** `<dir>/<base>.partition.json` beside a source key (`model.step` -> `model.partition.json`). */
export function partitionKeyFor(sourceKey: string): string {
  const slash = sourceKey.lastIndexOf("/");
  const dir = slash >= 0 ? sourceKey.slice(0, slash + 1) : "";
  const base = sourceKey.slice(slash + 1);
  const dot = base.lastIndexOf(".");
  return `${dir}${dot > 0 ? base.slice(0, dot) : base}${PARTITION_SUFFIX}`;
}

export function isPartitionKey(key: string): boolean {
  return key.toLowerCase().endsWith(PARTITION_SUFFIX);
}

export interface Editor {
  readonly sub: string | null;
  readonly email: string | null;
}

/**
 * Whether `who` may change `doc`: an administrator any document; a signed-in user a document
 * they created, or a new one nobody has saved yet. Nobody signed in edits nothing.
 */
export function canEditPartition(doc: Pick<PartitionDoc, "created_by"> | null, who: Editor, isAdmin: boolean): boolean {
  if (isAdmin) return true;
  if (!who.sub && !who.email) return false;
  if (!doc || !doc.created_by) return true;
  return doc.created_by === who.sub || (!!who.email && doc.created_by.toLowerCase() === who.email.toLowerCase());
}

/** A document stamped for saving by `who`: the creator is kept, the update time set. */
export function stampForSave(doc: PartitionDoc, who: Editor, now = new Date()): PartitionDoc {
  const at = now.toISOString();
  return {
    ...doc,
    created_by: doc.created_by ?? who.sub ?? who.email ?? undefined,
    created_at: doc.created_at ?? at,
    updated_at: at,
  };
}
