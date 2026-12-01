// Attribute search over the scope's attribute index -- the `ada.assets/attribute-index@1` rows a
// provider stages beside (or instead of) its tree, ingested by core into one partition per
// (provider, collection) of this scope (`ada/comms/rest/routes/assets.py`, `/assets/search*`).
//
//   search       POST  one page of matching nodes, every hit with its path root-first, and the
//                      total per partition for the WHOLE query (not just the page)
//   collections  GET   what has been ingested in this scope, one entry per (provider, collection)
//   keys         GET   the attribute keys present, sorted -- what a filter row's key offers
//   values       GET   a key's values with counts, optionally by prefix -- what a value offers
//   node         GET   one node's row, by node id or exact full name
//   request            whether a provider can be asked to index attributes (GET), the ask -- its
//                      sweep with `sweep_target: attributes` (POST) -- and the run (GET .../{run})
//
// Provider-neutral on purpose: keys, kinds and values are whatever the provider wrote, case kept.
// Nothing here knows one provider's vocabulary from another's.
//
// SHARED PARTITIONS. An admin can share one scope's partition into another (Admin -> Database);
// a search of the target scope then reads it where it lies, beside the scope's own -- for a caller
// who can reach the scope it came from. So a hit or a collection says its ORIGIN (`scope`, the
// storage prefix; `scope_wire`, the path segment naming it to this caller, null when there is
// none; `shared`). All three are optional: a server from before shares sends none, and then
// everything is the scope's own. An admin may also search every provider scope (`all_scopes`);
// what is read that way without a share says `admin` too.

import { runtime } from "@/runtime/config";

import type { SweepRun } from "./assetSchedules";
import { authedFetch, jsonOrThrow, type ScopeUrl } from "./client";

/** One filter on an attribute: exactly one operator beside `key`. `ne` / `not_in` are the exact
 *  complement of `eq` / `in` -- a node without the key matches them too; `exists` / `missing` test
 *  the key alone. A query of only negative / presence filters cannot use the server's index (it
 *  scans every chosen collection, under the search's statement timeout). */
export type SearchWhere =
  | { key: string; eq: string | number | boolean }
  | { key: string; ne: string | number | boolean }
  | { key: string; in: (string | number | boolean)[] }
  | { key: string; not_in: (string | number | boolean)[] }
  | { key: string; prefix: string }
  | { key: string; exists: true }
  | { key: string; missing: true };

export type SearchDepth = { eq: number } | { min?: number; max?: number };

/** A match on the node's NAME -- its `full_name`, which is a column of the index, not an attribute
 *  (`refs: true` also matches `source_ref`). `ignore_case` defaults to true for `contains`, false
 *  otherwise. A case-sensitive `eq` / `prefix` of the name uses the server's name index; anything
 *  else scans, so the server refuses it (400) unless the query names its providers, collections or
 *  partitions (or carries an `eq` / `in` attribute filter). */
export type SearchName = ({ eq: string } | { prefix: string } | { contains: string }) & {
  ignore_case?: boolean;
  refs?: boolean;
};

/** The search body (contract `POST /api/scopes/{scope}/assets/search`). `null` = no constraint;
 *  `select: null` = every attribute of each hit. The `exclude_*` lists leave those providers /
 *  collections out whatever the includes say (optional: a query stored before they existed has
 *  none). */
export interface SearchQuery {
  providers: string[] | null;
  collections: string[] | null;
  exclude_providers?: string[] | null;
  exclude_collections?: string[] | null;
  /** Partitions by their `counts` key (`key` on a collection entry) -- the filter that tells two
   *  scopes' partitions of one collection name apart. Optional, like the exclusions. */
  partitions?: string[] | null;
  exclude_partitions?: string[] | null;
  /** An admin's search of every provider scope, shared here or not (403 for anyone else). */
  all_scopes?: boolean;
  kind: string[] | null;
  depth: SearchDepth | null;
  where: SearchWhere[];
  /** Optional, like the exclusions: a query stored before it existed has none. */
  name?: SearchName | null;
  select: string[] | null;
  limit: number;
  cursor: string | null;
}

/** One ancestor on a hit's path, root first. */
export interface SearchPathEntry {
  node_id: string;
  full_name: string;
  kind: string | null;
  depth: number | null;
}

/** Where a partition lies (see the module comment). */
export interface SearchOrigin {
  /** The origin scope's storage prefix: `shared`, `projects/<id>`, `users/<sub>`. */
  scope?: string;
  /** The origin as an API path segment (`project:<id>`, `user:me`, ...), null when it has none. */
  scope_wire?: string | null;
  /** Read from another scope: through a share, or (`admin`) an admin's `all_scopes`. */
  shared?: boolean;
  /** Read only because an admin searched every scope -- there is no share into this one. */
  admin?: boolean;
  /** Read from the provider store (`scope: "providers"`, no `scope_wire`) through a grant an admin
   *  gave the searched scope: its tree and geometry are served by the searched scope's own routes. */
  granted?: boolean;
}

/** One matching node. `node_id` is the id the provider's published tree uses for it, which is what
 *  lets a hit be revealed in the Sources tree -- the ORIGIN scope's tree, for a shared hit. */
export interface SearchHit extends SearchOrigin {
  provider: string;
  collection: string;
  node_id: string;
  parent_id: string | null;
  full_name: string;
  source_ref: string | null;
  kind: string | null;
  depth: number | null;
  attrs: Record<string, string | number | boolean>;
  path: SearchPathEntry[];
}

/** One partition's total for the whole query, its `counts` key spelled out. */
export interface SearchPartition extends SearchOrigin {
  key: string;
  provider: string;
  collection: string;
  count: number;
}

export interface SearchResponse {
  rows: SearchHit[];
  next_cursor: string | null;
  /** Partition -> total matches in it for the whole query. Keyed `<provider>/<collection>` for the
   *  scope's own, `<provider>/<collection>@<origin scope>` for a shared one; read `partitions`
   *  rather than splitting the keys. */
  counts: Record<string, number>;
  /** `counts` spelled out (absent from a server from before shares). */
  partitions?: SearchPartition[];
  took_ms: number;
}

export interface SearchCollection extends SearchOrigin {
  /** The partition's `counts` key, what `partitions` / `exclude_partitions` name (absent from an
   *  older server: `partitionKey` derives the same). */
  key?: string;
  provider: string;
  collection: string;
  revision: string | null;
  rows: number;
  source_etag: string | null;
  ingested_at: string | null;
}

export interface SearchValueCount {
  value: string | number | boolean;
  count: number;
}

/** `browse`: the key's values can be listed and scrolled. `search`: a per-element key (names,
 *  ids) or one too varied to list -- nothing comes back until something is typed. */
export type SearchValueMode = "browse" | "search";

/** One page of a key's values, most frequent first, and how far they can be trusted
 *  (`routes/attribute_search.py`). */
export interface SearchValueList {
  values: SearchValueCount[];
  /** The next page's cursor; null on the last page. */
  next_cursor: string | null;
  mode: SearchValueMode;
  /** Every matching value was counted exactly: paging reaches all of them. */
  complete: boolean;
  /** Some partition keeps only its commonest values of this key (a high-cardinality key). */
  truncated: boolean;
  /** Some partition was sampled, or not read within the server's time budget. */
  partial: boolean;
}

/** What a value page asks for, beside the partition filter. */
export interface SearchValuePageOpts {
  /** Matched case-insensitively at the value's start (or anywhere, with `match: "contains"`). */
  prefix?: string;
  match?: "prefix" | "contains";
  /** 50 by default, at most 200. */
  limit?: number;
  /** The previous page's `next_cursor`. */
  cursor?: string | null;
}

/** Narrow a key/value lookup to one partition; both optional. */
export interface SearchPartitionFilter {
  provider?: string | null;
  collection?: string | null;
  /** An admin's listing over every provider scope (as `all_scopes` on a search). */
  allScopes?: boolean;
}

/** One node's indexed row (`GET /assets/search/node`): a hit without its `path`, with the
 *  partition's revision. */
export interface IndexedNode extends Omit<SearchHit, "path"> {
  revision: string | null;
}

/** `indexed`: a partition of the (provider, collection) is readable here. `node` is null when none
 *  matches, or when the name names several (`ambiguous`). */
export interface NodeAttributesResponse {
  indexed: boolean;
  node: IndexedNode | null;
  ambiguous: boolean;
}

/** Whether a provider can be asked to index attributes here, and by this user. */
export interface AttributesRequestPermission {
  provider: string;
  available: boolean;
  allowed: boolean;
  reason: string | null;
}

/** Ids and names per `POST .../search/nodes`: the server's `NODES_LOOKUP_MAX`. */
export const NODES_LOOKUP_MAX = 5000;

/** One row of `POST .../search/nodes`. */
export interface IndexedNodeRow {
  node_id: string;
  parent_id: string | null;
  full_name: string | null;
  kind: string | null;
  provider?: string;
  attrs: Record<string, unknown>;
}

function searchBase(scope: ScopeUrl): string {
  return `${runtime.apiBase()}/scopes/${encodeURIComponent(scope)}/assets/search`;
}

function partitionParams(q: URLSearchParams, filter: SearchPartitionFilter): URLSearchParams {
  if (filter.provider) q.set("provider", filter.provider);
  if (filter.collection) q.set("collection", filter.collection);
  if (filter.allScopes) q.set("all_scopes", "true");
  return q;
}

export const attributeSearchApi = {
  /** One page of hits. Pass the previous page's `next_cursor` (same query otherwise) for the next. */
  async searchAssetAttributes(scope: ScopeUrl, query: SearchQuery, signal?: AbortSignal): Promise<SearchResponse> {
    const r = await authedFetch(searchBase(scope), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(query),
      signal,
    });
    return jsonOrThrow(r, "searchAssetAttributes");
  },

  /** Every ingested (provider, collection) in this scope -- with `allScopes`, an admin's: every
   *  provider scope's. */
  async searchCollections(scope: ScopeUrl, opts: { allScopes?: boolean } = {}): Promise<SearchCollection[]> {
    const r = await authedFetch(`${searchBase(scope)}/collections${opts.allScopes ? "?all_scopes=true" : ""}`);
    return (await jsonOrThrow<{ collections: SearchCollection[] }>(r, "searchCollections")).collections;
  },

  /** The attribute keys present (sorted), in the scope or one partition of it. */
  async searchKeys(scope: ScopeUrl, filter: SearchPartitionFilter = {}): Promise<string[]> {
    const q = partitionParams(new URLSearchParams(), filter);
    const r = await authedFetch(`${searchBase(scope)}/keys${q.toString() ? `?${q}` : ""}`);
    return (await jsonOrThrow<{ keys: string[] }>(r, "searchKeys")).keys;
  },

  /** One page of a key's values with their counts, most frequent first; those matching `prefix`
   *  when given. Pass the previous page's `next_cursor` for the next one. */
  async searchValues(
    scope: ScopeUrl,
    key: string,
    opts: SearchPartitionFilter & SearchValuePageOpts = {},
    signal?: AbortSignal,
  ): Promise<SearchValueList> {
    const q = partitionParams(new URLSearchParams({ key }), opts);
    if (opts.prefix) q.set("prefix", opts.prefix);
    if (opts.prefix && opts.match && opts.match !== "prefix") q.set("match", opts.match);
    if (opts.limit) q.set("limit", String(opts.limit));
    if (opts.cursor) q.set("cursor", opts.cursor);
    const r = await authedFetch(`${searchBase(scope)}/values?${q}`, { signal });
    const body = await jsonOrThrow<Partial<SearchValueList> & { values: SearchValueCount[] }>(r, "searchValues");
    // A server from before paging: one page, browsable, never known to be complete.
    return {
      values: body.values,
      next_cursor: typeof body.next_cursor === "string" ? body.next_cursor : null,
      mode: body.mode === "search" ? "search" : "browse",
      complete: body.complete === true,
      truncated: body.truncated === true,
      partial: body.partial === true,
    };
  },

  /** One node of one (provider, collection), by its node id or its exact full name. */
  async nodeAttributes(
    scope: ScopeUrl,
    provider: string,
    collection: string,
    by: { nodeId: string } | { name: string },
    signal?: AbortSignal,
  ): Promise<NodeAttributesResponse> {
    const q = new URLSearchParams({ provider, collection });
    if ("nodeId" in by) q.set("node_id", by.nodeId);
    else q.set("name", by.name);
    const r = await authedFetch(`${searchBase(scope)}/node?${q}`, { signal });
    return jsonOrThrow(r, "nodeAttributes");
  },

  /** Many nodes of one collection, by node ids and/or exact full names (at most
   *  {@link NODES_LOOKUP_MAX} per request; this sends as many requests as that takes), with only
   *  the attributes `keys` names (none: an empty list). */
  async collectionNodes(
    scope: ScopeUrl,
    collection: string,
    by: { nodeIds?: readonly string[]; fullNames?: readonly string[] },
    keys: readonly string[] = [],
    signal?: AbortSignal,
  ): Promise<{ indexed: boolean; nodes: IndexedNodeRow[] }> {
    const items: { id?: string; name?: string }[] = [
      ...(by.nodeIds ?? []).map((id) => ({ id })),
      ...(by.fullNames ?? []).map((name) => ({ name })),
    ];
    const out: { indexed: boolean; nodes: IndexedNodeRow[] } = { indexed: false, nodes: [] };
    for (let i = 0; i < Math.max(items.length, 1); i += NODES_LOOKUP_MAX) {
      const chunk = items.slice(i, i + NODES_LOOKUP_MAX);
      const r = await authedFetch(`${searchBase(scope)}/nodes`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          collection,
          node_ids: chunk.filter((c) => c.id).map((c) => c.id),
          full_names: chunk.filter((c) => c.name).map((c) => c.name),
          keys,
        }),
        signal,
      });
      const page = await jsonOrThrow<{ indexed: boolean; nodes: IndexedNodeRow[] }>(r, "collectionNodes");
      out.indexed ||= page.indexed;
      out.nodes.push(...page.nodes);
      if (!page.indexed) break;
    }
    return out;
  },

  async attributesRequestPermission(scope: ScopeUrl, provider: string): Promise<AttributesRequestPermission> {
    const r = await authedFetch(`${attributesRequestBase(scope)}?provider=${encodeURIComponent(provider)}`);
    return jsonOrThrow(r, "attributesRequestPermission");
  },

  /** The provider's sweep with `sweep_target: attributes` over `collections`. */
  async requestAttributes(scope: ScopeUrl, provider: string, collections: readonly string[]): Promise<SweepRun> {
    const r = await authedFetch(attributesRequestBase(scope), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ provider, collections }),
    });
    return jsonOrThrow(r, "requestAttributes");
  },

  async attributesRequestRun(scope: string, runId: string): Promise<SweepRun> {
    const r = await authedFetch(`${attributesRequestBase(scope as ScopeUrl)}/${encodeURIComponent(runId)}`);
    return jsonOrThrow(r, "attributesRequestRun");
  },
};

function attributesRequestBase(scope: ScopeUrl): string {
  return `${runtime.apiBase()}/scopes/${encodeURIComponent(scope)}/assets/attributes/request`;
}
