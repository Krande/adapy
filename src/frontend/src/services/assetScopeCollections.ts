// Which of an asset provider's collections may be REQUESTED in each scope.
//
// THE MATRIX PART IS DEPRECATED: which scope uses which provider collection is the provider grants
// (`@/assets/providerGrants`, Admin ▸ Providers ▸ Access). Core migrates the setting into grants at
// startup, deletes it, refuses to store it again, and no core code reads it. Its readers stay for
// plugins built against API 1.8.0. The plugin-spec readers below (`assetProviderCollections` and
// the request/node-request declarations) are NOT deprecated: they are how core learns a provider's
// collections and jobs.
//
// Pure, on purpose: the API client reaches `auth/oidc.ts`, which touches
// `sessionStorage` at module scope, so anything importing it needs a DOM.
// Nothing here imports it. That
// keeps the reader testable under plain node, and lets a plugin resolve a value
// it already holds without pulling the client in. Exported to plugins as part
// of plugin API 1.8.0 -- see `plugins/registry.ts`.
//
// THE SHAPE, stored as JSON TEXT under one public setting (the admin settings
// route stores `str(value)`):
//
//   public.assets.scope_collections = {
//     "<scope url>": { "<provider id>": ["<collection>", ...] }
//   }
//
// It replaced the External Models tab's per-scope binding
// (`public.external_models.binding_map`, one collection a scope showed), which
// is gone along with that tab.
//
// A PICKER FILTER, NOT A PERMISSION. A provider's request dialog narrows its
// choice by this list; nothing on the server refuses a request for a
// collection left out. Published assets are not filtered by it either -- they
// are already scope-gated, and hiding some would make the tree lie about what
// the scope holds.
//
// MISSING IS NOT EMPTY. A shared or project scope, or a provider within it, that
// nobody has configured is UNRESTRICTED -- it behaves as it did before this
// existed. A stored `[]` enables NOTHING. `enabledFor` returns `null` for the
// first and `[]` for the second, and the type says so, so a caller that forgets
// the difference fails to compile rather than granting everything. A PERSONAL
// scope is the exception: missing is nothing (see `isPersonalKey`).
//
// SPELLING. A collection is stored exactly as the provider ADVERTISES it, and
// core never translates: only the provider knows whether two spellings are one
// collection.

// React-free and import-free, so this module stays DOM-free.
import { collectionChoiceDeclsOfSpec, type CollectionChoiceDecl } from "@/assets/collectionChoices";
import { declaredOptions, type PluginJobOption } from "@/components/admin/pluginOptionFields";
import { compareProjects as compare } from "@/utils/sortProjects";
import { applySplits, declaredCopies, type CollectionCopy, type CollectionSplitsMap } from "@/services/collectionSplits";

/** The public setting holding the per-scope enabled collections. */
export const ASSET_SCOPE_COLLECTIONS_KEY = "public.assets.scope_collections";

/** The enabled collections for one provider in one scope. `null` is
 *  UNRESTRICTED (nothing configured); `[]` is NOTHING ENABLED. */
export type EnabledCollections = readonly string[] | null;

/** scope url -> provider id -> collections, as stored. */
export type ScopeCollectionsMap = Readonly<
  Record<string, Readonly<Record<string, readonly string[]>>>
>;

/** Parse the stored setting. Accepts the JSON text the settings route returns,
 *  or an already-decoded object.
 *
 *  Missing or malformed reads as an EMPTY MAP -- every scope unrestricted --
 *  rather than throwing: an unconfigured deployment is the normal case, and a
 *  hand-edited row must not take a dialog down.
 *
 *  Entries that are not the known shape are dropped, not guessed at. A provider
 *  entry that is not an array is dropped WHOLE, which leaves that provider
 *  unrestricted: the direction that offers too much rather than nothing, for a
 *  list that only narrows a picker. */
export function parseScopeCollections(raw: unknown): ScopeCollectionsMap {
  if (!raw) return {};
  let parsed: unknown = raw;
  if (typeof raw === "string") {
    try {
      parsed = JSON.parse(raw);
    } catch {
      return {};
    }
  }
  if (!isRecord(parsed)) return {};
  const out: Record<string, Record<string, string[]>> = {};
  for (const [scope, providers] of Object.entries(parsed)) {
    if (!isRecord(providers)) continue;
    const row: Record<string, string[]> = {};
    for (const [provider, list] of Object.entries(providers)) {
      if (!Array.isArray(list)) continue;
      row[provider] = uniq(
        list.filter((c): c is string => typeof c === "string" && c.trim().length > 0),
      );
    }
    out[scope] = row;
  }
  return out;
}

// PERSONAL SCOPES ARE KEYED BY THEIR OWNER: `user:<sub>`, never `user:me` -- which
// names whoever is asking, so an entry under it would apply to every user's
// personal scope at once. A stored `user:me` is a leftover from a version that did
// that: it is never read (`entryKey` maps the caller's `user:me` to their own sub)
// and the Providers tab lists it as stale, to be cleared.
//
// A PERSONAL SCOPE OFFERS NOTHING UNTIL AN ADMIN TICKS IT: a missing entry there
// is `[]`, not unrestricted. Shared and projects keep "missing is everything".

/** The stored key nobody's scope is read under any more (see above). */
export const STALE_PERSONAL_KEY = "user:me";

/** Whether `key` is ONE user's personal scope (`user:<sub>`) -- not the stale `user:me`. */
export function isPersonalKey(key: string): boolean {
  return key.startsWith("user:") && key !== STALE_PERSONAL_KEY && key.length > "user:".length;
}

/** The key of `sub`'s own personal scope. */
export function personalKey(sub: string): string {
  return `user:${sub}`;
}

/** The stored key a scope URL's entry is read under, for the caller `userSub`: the
 *  caller's own `user:<sub>` for `user:me`, else the URL itself. Null for `user:me`
 *  with nobody signed in -- which reads as nothing enabled. */
export function entryKey(scope: string, userSub: string | null | undefined): string | null {
  if (scope === STALE_PERSONAL_KEY) return userSub ? personalKey(userSub) : null;
  return scope;
}

/** The enabled collections for `provider` under the STORED key `key`: the stored
 *  list (possibly empty) when there is one; otherwise `null` (unrestricted) for
 *  Shared and projects, and `[]` (nothing) for a personal scope. `user:me` is
 *  always `[]`, whatever is stored under it: it names no one scope (a caller in
 *  their personal scope asks `enabledForScope`, which reads their own key). */
export function enabledFor(
  map: ScopeCollectionsMap,
  key: string,
  provider: string,
): EnabledCollections {
  if (key === STALE_PERSONAL_KEY) return [];
  const list = map[key]?.[provider];
  if (list !== undefined) return list;
  return isPersonalKey(key) ? [] : null;
}

/** `enabledFor` for the scope a viewer is IN (a URL, `user:me` included), as the
 *  caller `userSub` -- what every picker reads. */
export function enabledForScope(
  map: ScopeCollectionsMap,
  scope: string,
  provider: string,
  userSub: string | null | undefined,
): EnabledCollections {
  const key = entryKey(scope, userSub);
  return key === null ? [] : enabledFor(map, key, provider);
}

/** Is `collection` enabled here? Always true when unrestricted. Compared
 *  EXACTLY: a provider that treats two spellings as one says so itself. */
export function isCollectionEnabled(enabled: EnabledCollections, collection: string): boolean {
  return enabled === null || enabled.includes(collection);
}

/** A copy of `map` with the `(scope, provider)` entry set to `enabled`.
 *
 *  `null` REMOVES the entry, making the pair unrestricted again, and a scope
 *  left with no provider entries is removed with it -- so resetting the last
 *  restriction leaves the setting as it was before anybody touched it, rather
 *  than an object of empty objects. `[]` is stored as `[]`. */
export function withEnabled(
  map: ScopeCollectionsMap,
  scope: string,
  provider: string,
  enabled: EnabledCollections,
): ScopeCollectionsMap {
  const out: Record<string, Record<string, readonly string[]>> = {};
  for (const [s, row] of Object.entries(map)) out[s] = { ...row };
  const row = out[scope] ?? {};
  if (enabled === null) {
    delete row[provider];
  } else {
    row[provider] = uniq(enabled);
  }
  if (Object.keys(row).length === 0) {
    delete out[scope];
  } else {
    out[scope] = row;
  }
  return out;
}

/** The stored form: JSON text, because the settings route stores a string. */
export function serialiseScopeCollections(map: ScopeCollectionsMap): string {
  return JSON.stringify(map);
}

// ---------------------------------------------------------------------------
// Which providers have collections, as the live plugin specs declare it.
//
// A backend plugin spec (GET /plugins) may carry two extra keys:
//
//   asset_provider_id        the asset provider its collections belong to
//   asset_collections_field  the name of the spec field listing them
//
// Core acts on neither beyond reading them here, and names no provider: the
// declaration travels with the worker that advertises it, so it is per machine
// and per deployment by construction. The field is expected to be one of the
// spec's union fields, so several workers serving one provider pool their
// lists before this sees them.
// ---------------------------------------------------------------------------

/** One asset provider whose collections a live plugin advertises. */
export interface AssetProviderCollections {
  providerId: string;
  /** The provider's own display name (`asset_provider_label` on a declaring spec), or null. What
   *  the viewer shows is the server's resolved answer (`@/assets/providerNames`); this is what an
   *  admin alias falls back to, shown as the alias field's placeholder. */
  label: string | null;
  /** Backend plugin ids declaring it, for the tab to say where the list came from. */
  pluginIds: readonly string[];
  /** Human titles of those plugins, where they gave one. */
  titles: readonly string[];
  /** The advertised collections, as spelled by the provider, sorted -- a split one (`splits`, see
   *  `collectionSplits`) as its chosen copies, in its place. */
  collections: readonly string[];
  /** What each multi-copy collection would split into, as the provider declares it. */
  copies: Readonly<Record<string, readonly CollectionCopy[]>>;
  /** How to ask for a fresh list, when a spec declares one: the plugin to run a
   *  job on and the options to send. `null` when nobody declares it. */
  refresh: AssetCollectionsRefresh | null;
  /** How to ask the provider for one collection, when a spec declares it. */
  request: AssetCollectionRequest | null;
  /** How to ask the provider for one NODE of a published collection, when a spec declares it. */
  nodeRequest: AssetNodeRequest | null;
  /** The provider's per-collection request options, when a spec declares them. */
  requestOptions: AssetRequestOptions | null;
  /** The `change-check` entry of the provider's `asset_schedules`, when it declares one: what the
   *  Sources tab's "Check for changes" runs (through core's `/asset-changes/check`, which builds the
   *  job options from the live declaration). */
  changeCheck: AssetChangeCheck | null;
  /** `asset_change_source`: where the provider records its change feed (`source_nodes.source`), as
   *  a template over the collection -- `{COLLECTION}` upper case, `{collection}` as published. Null
   *  when undeclared: the feed is then read under the provider id itself. See `changeFeedSource`. */
  changeSource: string | null;
}

/** The change-feed source to ask for one provider's nodes in one collection.
 *
 *  A provider whose sweep records per upstream project (one cursor each) declares a template on its
 *  spec, e.g. `"vendor:{COLLECTION}"`; without one the feed is read under the provider id, as
 *  before. The answer still belongs to the provider either way -- only the lookup key changes. */
export function changeFeedSource(template: string | null | undefined, providerId: string, collection?: string | null): string {
  if (!template || !template.trim()) return providerId;
  if (!collection) return template.includes("{") ? providerId : template.trim();
  return template.trim().replaceAll("{COLLECTION}", collection.toUpperCase()).replaceAll("{collection}", collection);
}

/** A provider's declared change check (`asset_schedules[kind == "change-check"]`). Only what the
 *  browser needs: the server reads the rest of the declaration itself. */
export interface AssetChangeCheck {
  pluginId: string;
  id: string;
  label: string;
  description: string | null;
  requiresAdmin: boolean;
}

function parseChangeCheck(pluginId: string, spec: Record<string, unknown>): AssetChangeCheck | null {
  const raw = spec.asset_schedules;
  if (!pluginId || !Array.isArray(raw)) return null;
  for (const entry of raw) {
    if (!isRecord(entry) || entry.kind !== "change-check") continue;
    if (typeof entry.id !== "string" || !entry.id.trim() || !isRecord(entry.options)) continue;
    if (typeof entry.collection_option !== "string" || !entry.collection_option.trim()) continue;
    return {
      pluginId,
      id: entry.id.trim(),
      label: typeof entry.label === "string" && entry.label.trim() ? entry.label.trim() : "Check for changes",
      description: typeof entry.description === "string" && entry.description.trim() ? entry.description.trim() : null,
      requiresAdmin: requiresAdminOf(spec),
    };
  }
  return null;
}

/** Whether running this spec's jobs takes an admin: its own `requires_admin`, and ALWAYS for an asset
 *  provider (`asset_provider_id`). Provider data lives once in the provider store and every job of a
 *  provider writes there, so members never start one -- the server answers 403 -- and the browser
 *  offers them no button for it. Scheduled jobs keep the data current. */
export function requiresAdminOf(spec: Record<string, unknown>): boolean {
  if (spec.requires_admin === true) return true;
  return typeof spec.asset_provider_id === "string" && spec.asset_provider_id.trim().length > 0;
}

/** A declared `asset_request_options`: `{options: [names], choices?: request}`.
 *
 *  `options` names entries of the same spec's `job_options`; those declarations are what the
 *  Sources tab renders, and the values set there are sent with every request for the collection
 *  (`@/assets/providerOptions`). `choices` is a request whose job answers what they can be set to
 *  for one collection, as `option_choices` on its summary. */
export interface AssetRequestOptions {
  pluginId: string;
  decls: readonly PluginJobOption[];
  choices: AssetCollectionRequest | null;
  /** How to ask the choices job to survey its source again rather than answer from what it knows
   *  (`asset_request_options.refresh`). Always set when `choices` is: see `parseChoicesRefresh`. */
  refresh: ChoicesRefresh | null;
}

/** A choices job's "survey again": `{label?, description?, options?}` on
 *  `asset_request_options.refresh`. The options are sent over the choices job's own; undeclared,
 *  they are `{refresh: true}` and the label is "Survey again" -- so every provider gets the button,
 *  and one that ignores the option simply lists again. */
export interface ChoicesRefresh {
  label: string;
  description: string;
  options: Readonly<Record<string, unknown>>;
}

export const DEFAULT_CHOICES_REFRESH: ChoicesRefresh = {
  label: "Survey again",
  description: "Asks the provider to survey its source again before listing, instead of answering from what it surveyed last. On a large source this can take minutes.",
  options: { refresh: true },
};

function parseChoicesRefresh(raw: unknown): ChoicesRefresh {
  if (!isRecord(raw)) return DEFAULT_CHOICES_REFRESH;
  return {
    label: typeof raw.label === "string" && raw.label.trim() ? raw.label.trim() : DEFAULT_CHOICES_REFRESH.label,
    description:
      typeof raw.description === "string" && raw.description.trim() ? raw.description.trim() : DEFAULT_CHOICES_REFRESH.description,
    options: isRecord(raw.options) && Object.keys(raw.options).length ? { ...raw.options } : DEFAULT_CHOICES_REFRESH.options,
  };
}

function parseRequestOptions(pluginId: string, spec: Record<string, unknown>): AssetRequestOptions | null {
  const raw = spec.asset_request_options;
  if (!pluginId || !isRecord(raw) || !Array.isArray(raw.options)) return null;
  const names = raw.options.filter((n): n is string => typeof n === "string" && n.length > 0);
  // Only options the spec actually declares: a name with no declaration has no type to render.
  const byName = new Map(declaredOptions(spec).map((d) => [d.name, d]));
  const decls = names.map((n) => byName.get(n)).filter((d): d is PluginJobOption => !!d);
  if (!decls.length) return null;
  const choices = parseRequest(pluginId, raw.choices, requiresAdminOf(spec));
  return { pluginId, decls, choices, refresh: choices ? parseChoicesRefresh(raw.refresh) : null };
}

/** A declared request: `asset_collection_request` on a plugin spec.
 *
 *  `{options, collection_option, label?}` -- the job options to send, and the
 *  name of the option that carries the chosen collection. Core adds the
 *  collection under that name and a `requested_at` stamp, and nothing else. The
 *  job is expected to STAGE what it fetched and return its `asset_staging_id`,
 *  which core then publishes under the provider's id. */
export interface AssetCollectionRequest {
  pluginId: string;
  options: Readonly<Record<string, unknown>>;
  collectionOption: string;
  label: string;
  /** The plugin's job needs an admin (`requiresAdminOf`: its spec's `requires_admin`, or any asset
   *  provider's), so anyone else is told why rather than offered a button the server refuses. */
  requiresAdmin: boolean;
  /** Per-collection choices the worker found and an admin may pin for this request (a share, say:
   *  `@/assets/collectionChoices`). Present only when the spec declares some. */
  collectionChoices?: CollectionChoiceDecl[];
}

function parseRequest(pluginId: string, raw: unknown, requiresAdmin: boolean): AssetCollectionRequest | null {
  if (!pluginId || !isRecord(raw)) return null;
  const collectionOption = raw.collection_option;
  if (typeof collectionOption !== "string" || !collectionOption.trim()) return null;
  return {
    pluginId,
    options: isRecord(raw.options) ? { ...raw.options } : {},
    collectionOption: collectionOption.trim(),
    label: typeof raw.label === "string" && raw.label.trim() ? raw.label.trim() : "Request",
    requiresAdmin,
  };
}

/** A declared node request: `asset_node_request` on a plugin spec.
 *
 *  `{options, collection_option, node_option, label?}` -- a collection request that also names
 *  one node of it: core adds the node's id, as the browser shows it, under `node_option`. The id
 *  is the one the provider published the node under, so turning it back into whatever its source
 *  calls that node is the provider's job. Staged and published exactly like a collection. */
export interface AssetNodeRequest extends AssetCollectionRequest {
  nodeOption: string;
  /** `label_option`, when declared: core also sends the node's LABEL, as the tree shows it, under
   *  this option. For a provider that must find a node published under ANOTHER provider's id --
   *  an id it cannot turn back into anything of its own -- the label is the name to look for. */
  labelOption?: string;
  /** `max_nodes`: how many nodes ONE request may name. Several selected nodes are sent in batches
   *  of this size -- one job for many is what a provider that pays a heavy start per job (opening
   *  a design project) wants. Undeclared (absent here): 1, a job per node, which every provider can
   *  take. */
  maxNodes?: number;
  /** `on_demand: true`: the request is quick and cheap enough to run as part of a LOAD -- fetching
   *  already-built geometry, not running a long export. "Load into scene" on a node this provider
   *  has not published yet then offers to request it first, publish it into the scope, and load
   *  it. Undeclared: the request is an explicit action only, as before. */
  onDemand?: boolean;
}

function parseNodeRequest(pluginId: string, raw: unknown, requiresAdmin: boolean): AssetNodeRequest | null {
  const base = parseRequest(pluginId, raw, requiresAdmin);
  if (!base || !isRecord(raw)) return null;
  const nodeOption = raw.node_option;
  if (typeof nodeOption !== "string" || !nodeOption.trim()) return null;
  const labelOption = typeof raw.label_option === "string" && raw.label_option.trim() ? raw.label_option.trim() : undefined;
  const maxNodes = typeof raw.max_nodes === "number" && Number.isInteger(raw.max_nodes) && raw.max_nodes > 1 ? raw.max_nodes : null;
  return {
    ...base,
    nodeOption: nodeOption.trim(),
    ...(labelOption ? { labelOption } : {}),
    ...(maxNodes ? { maxNodes } : {}),
    ...(raw.on_demand === true ? { onDemand: true } : {}),
  };
}

/** A declared rescan: `asset_collections_refresh` on a plugin spec, which is the
 *  job options core sends to that plugin. Core adds only a `requested_at`
 *  stamp, so a second request is a second job rather than a cache hit. */
export interface AssetCollectionsRefresh {
  pluginId: string;
  options: Readonly<Record<string, unknown>>;
}

/** Read the provider -> collections links out of `GET /plugins` specs.
 *
 *  A spec whose named field is missing or not a list of strings is still
 *  listed, with no collections: the provider exists and says it has none right
 *  now, which is different from not being declared at all. Specs naming the
 *  same provider are merged.
 *
 *  `splits` (core's `collection_splits` setting, parsed) offers each split collection as its chosen
 *  copies instead; without it every collection is listed unsplit. */
export function assetProviderCollections(
  specs: readonly unknown[],
  splits?: CollectionSplitsMap,
): AssetProviderCollections[] {
  const byProvider = new Map<
    string,
    {
      pluginIds: string[];
      titles: string[];
      label: string | null;
      collections: Set<string>;
      copies: Record<string, CollectionCopy[]>;
      refresh: AssetCollectionsRefresh | null;
      request: AssetCollectionRequest | null;
      nodeRequest: AssetNodeRequest | null;
      requestOptions: AssetRequestOptions | null;
      changeCheck: AssetChangeCheck | null;
      changeSource: string | null;
    }
  >();
  for (const spec of specs) {
    if (!isRecord(spec)) continue;
    const providerId = spec.asset_provider_id;
    const field = spec.asset_collections_field;
    if (typeof providerId !== "string" || !providerId) continue;
    const entry = byProvider.get(providerId) ?? {
      pluginIds: [],
      titles: [],
      label: null,
      collections: new Set<string>(),
      copies: {},
      refresh: null,
      request: null,
      nodeRequest: null,
      requestOptions: null,
      changeCheck: null,
      changeSource: null,
    };
    const pluginId = typeof spec.id === "string" ? spec.id : typeof spec.slug === "string" ? spec.slug : "";
    if (pluginId && !entry.pluginIds.includes(pluginId)) entry.pluginIds.push(pluginId);
    // The first declaring spec wins: several workers advertising one plugin
    // carry the same declaration, and one rescan job is what is wanted.
    if (!entry.refresh && pluginId && isRecord(spec.asset_collections_refresh)) {
      entry.refresh = { pluginId, options: { ...spec.asset_collections_refresh } };
    }
    if (!entry.request) {
      entry.request = parseRequest(pluginId, spec.asset_collection_request, requiresAdminOf(spec));
      const choices = entry.request ? collectionChoiceDeclsOfSpec(spec) : [];
      if (entry.request && choices.length) entry.request = { ...entry.request, collectionChoices: choices };
    }
    if (!entry.nodeRequest) {
      entry.nodeRequest = parseNodeRequest(pluginId, spec.asset_node_request, requiresAdminOf(spec));
    }
    if (!entry.requestOptions) entry.requestOptions = parseRequestOptions(pluginId, spec);
    if (!entry.changeCheck) entry.changeCheck = parseChangeCheck(pluginId, spec);
    if (!entry.changeSource && typeof spec.asset_change_source === "string" && spec.asset_change_source.trim()) {
      entry.changeSource = spec.asset_change_source.trim();
    }
    if (!entry.label) entry.label = declaredLabel(spec, providerId);
    if (typeof spec.title === "string" && spec.title && !entry.titles.includes(spec.title)) {
      entry.titles.push(spec.title);
    }
    const listed = typeof field === "string" ? spec[field] : undefined;
    if (Array.isArray(listed)) {
      for (const c of listed) if (typeof c === "string" && c.trim()) entry.collections.add(c);
    }
    // Every worker's copies, the first worker's list for a collection two declare (as the server merges).
    for (const [c, copies] of Object.entries(declaredCopies(spec))) entry.copies[c] ??= copies;
    byProvider.set(providerId, entry);
  }
  return [...byProvider.entries()]
    .map(([providerId, e]) => ({
      providerId,
      label: e.label,
      pluginIds: e.pluginIds,
      titles: e.titles,
      collections: applySplits([...e.collections].sort(compare), e.copies, splits?.[providerId]),
      copies: e.copies,
      refresh: e.refresh,
      request: e.request,
      nodeRequest: e.nodeRequest,
      requestOptions: e.requestOptions,
      changeCheck: e.changeCheck,
      changeSource: e.changeSource,
    }))
    .sort((a, b) => compare(a.providerId, b.providerId));
}

/** A spec's `asset_provider_label` for `providerId`: a string naming the spec's own provider, or a
 *  `{provider id: label}` map. Inner whitespace collapsed; empty is none. */
function declaredLabel(spec: Record<string, unknown>, providerId: string): string | null {
  const raw = spec.asset_provider_label;
  const value = isRecord(raw) ? raw[providerId] : raw;
  if (typeof value !== "string") return null;
  const label = value.split(/\s+/).filter(Boolean).join(" ");
  return label || null;
}

/** One checkbox in the tab. */
export interface CollectionChoice {
  collection: string;
  enabled: boolean;
  /** An online worker advertises it right now. */
  advertised: boolean;
}

/** The checkboxes for one `(scope, provider)`: every advertised collection,
 *  PLUS every enabled one nobody advertises right now.
 *
 *  A worker being offline is not a revocation. Rebuilding the list from the
 *  live advertisement alone would let the next save drop every grant served by
 *  a host that happened to be rebooting, silently. So a stored grant is always
 *  listed, and marked, and only an admin unticking it removes it.
 *
 *  Advertised first, in the provider's order; unadvertised grants after. */
export function collectionChoices(
  advertised: readonly string[],
  enabled: EnabledCollections,
): CollectionChoice[] {
  const on = new Set(enabled ?? []);
  const seen = new Set(advertised);
  const out: CollectionChoice[] = advertised.map((collection) => ({
    collection,
    enabled: enabled === null || on.has(collection),
    advertised: true,
  }));
  for (const collection of [...on].sort(compare)) {
    if (!seen.has(collection)) out.push({ collection, enabled: true, advertised: false });
  }
  return out;
}

/** `enabled` with `collection` switched on or off. A pair that was
 *  unrestricted becomes restricted to everything EXCEPT the one being switched
 *  off, over `advertised` -- the only reading of "untick one of all" that does
 *  not change anything else. */
export function toggleCollection(
  enabled: EnabledCollections,
  advertised: readonly string[],
  collection: string,
  on: boolean,
): readonly string[] {
  const base = enabled === null ? [...advertised] : [...enabled];
  const rest = base.filter((c) => c !== collection);
  return on ? uniq([...rest, collection]) : rest;
}

/** `enabled` with every one of `collections` switched on or off together;
 *  everything else stays as it was (as `toggleCollection`, for many). */
export function setCollections(
  enabled: EnabledCollections,
  advertised: readonly string[],
  collections: readonly string[],
  on: boolean,
): readonly string[] {
  const base = enabled === null ? [...advertised] : [...enabled];
  const these = new Set(collections);
  const rest = base.filter((c) => !these.has(c));
  return on ? uniq([...rest, ...collections]) : rest;
}

/** Providers the stored map mentions, whether or not a worker declares them now. */
export function storedProviders(map: ScopeCollectionsMap): string[] {
  const out = new Set<string>();
  for (const row of Object.values(map)) for (const p of Object.keys(row)) out.add(p);
  return [...out].sort(compare);
}

function isRecord(v: unknown): v is Record<string, unknown> {
  return !!v && typeof v === "object" && !Array.isArray(v);
}

function uniq(list: readonly string[]): string[] {
  return [...new Set(list)];
}
