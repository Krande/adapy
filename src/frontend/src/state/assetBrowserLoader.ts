// The Assets tab's fetch side: index -> collection indexes -> one spine LEVEL
// per expanded row.
//
// React-free and injected with its API so it can be driven under `node --test`
// against canned documents. Every writer below goes through the store's
// actions; nothing here holds state of its own except a cache of collection
// index SLICES, kept so a re-merge in the right order never refetches.
//
// ORDER MATTERS FOR THE COLLECTION INDEX. The tops of the tree are a union of
// every index the mode admits, merged OLDEST FIRST so the newest word about a
// shared node wins. When a mode change admits an index older than one already
// merged, the newer ones are re-merged after it from the cache.

import { collectionIndexRevisions, compareRevisions, defaultCollection, indexFromWire, subjectsOf } from "@/assets/assetIndex";
import type { SourceNodesAnswer } from "@/assets/changes";
import { parseHierarchySlice } from "@/assets/projection";
import { levelKey, type LevelRequest } from "@/assets/spines";
import type { TreeViewHints } from "@/assets/treeView";
import type { AssetIndex, AssetNode, WireAssetIndex, WireAssetSources, WireGeometryRollup, WireGeometrySection, WireHierarchySlice } from "@/assets/types";
import { sortProjects } from "@/utils/sortProjects";

import { localAssetTreeCache, type AssetTreeCache } from "./assetBrowserCache";
import type { AssetBrowserState } from "./assetBrowserStore";

export interface AssetsApiLike {
  getAssetIndex(scope: string, collection?: string): Promise<WireAssetIndex>;
  /** The collection names alone. Optional: without it they come from the unscoped index. */
  listCollections?(scope: string): Promise<string[]>;
  /** The names with, per name, whether it is a source. Optional, as is `sources` in its answer: a
   *  server that does not know the question answers the names alone. */
  listSources?(scope: string): Promise<WireAssetSources>;
  getAssetTree(
    scope: string,
    provider: string,
    collection: string,
    opts: { root?: string | null; revision: string; parent?: string | null },
  ): Promise<WireHierarchySlice>;
  /** The server's geometry roll-up. Optional: a server without the route (or a test that does not
   *  care) leaves the overlay to what the loaded rows can say. */
  getGeometryRollup?(scope: string, collection: string): Promise<WireGeometryRollup>;
}

/** The change feed's fetch side (`services/api/sourceNodes`), injected the
 *  same way `AssetsApiLike` is -- so this loader stays drivable under
 *  `node --test` against canned answers, and so a caller that does not care
 *  about the change feed (most of today's tests) need not supply one at all:
 *  evidence fetching is then simply a no-op, never a crash. */
export interface SourceNodesApiLike {
  /** `collection` lets the api find a provider's per-collection feed source (`asset_change_source`). */
  getSourceNodes(
    scope: string,
    source: string,
    refs: readonly string[],
    collection?: string | null,
  ): Promise<SourceNodesAnswer | null>;
}

export interface StoreLike {
  getState(): AssetBrowserState;
}

/** Phase 2 browses published collections only; live providers arrive with
 *  delivery (Phase 3) through the same route with their own id. */
const PROVIDER = "published";

function message(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

/** Whether any provider in `rollup` has geometry somewhere in the collection. */
export function hasProviderGeometry(rollup: WireGeometryRollup): boolean {
  const has = (p: WireGeometrySection | undefined) => (p?.here?.length ?? 0) > 0 || (p?.below?.length ?? 0) > 0;
  return has(rollup.any) || Object.values(rollup.providers ?? {}).some(has);
}

/** Whether the collection has a published tree: the roll-up counts the hierarchy rows it read, and
 *  it always reads the collection's own index documents. */
export function hasPublishedTree(rollup: WireGeometryRollup): boolean {
  return (rollup.stats?.rows ?? 0) > 0;
}

export function createAssetBrowserLoader(
  store: StoreLike,
  api: AssetsApiLike,
  sourceNodesApi?: SourceNodesApiLike,
  cache?: AssetTreeCache,
) {
  const indexSlices = new Map<string, readonly AssetNode[]>(); // `${collection}@${revision}`
  const indexHints = new Map<string, TreeViewHints | null>(); // same key: that index's `view`
  const drawnIndex = new Map<string, string>(); // `${scope}\n${collection}` -> the index JSON the store holds
  const unconfirmed = new Set<string>(); // same key: drawn from the cache, not yet re-read
  let generation = 0; // bumped on scope/collection change; stale responses are dropped
  let collectionsLoad = 0; // the latest loadCollections: only it clears `indexLoading`

  const alive = (gen: number, scope: string, collection: string | null) => {
    const s = store.getState();
    return gen === generation && s.scope === scope && (collection === null || s.collection === collection);
  };

  /** Ask the change feed about `refs` under `source` (a provider id), and
   *  fold the answer into the store. Best-effort: a hiccup here must not read
   *  as a hierarchy-fetch failure -- the spine or index fetch it rides along
   *  with has ALREADY SUCCEEDED by the time this runs, and the change feed is
   *  supplementary. Refs already in `evidenceAsked` are dropped before the
   *  request, the dedup `loadLevel`'s own re-fetch guard already relies on
   *  for hierarchy slices, applied here to the refs granularity instead of
   *  the level granularity. On failure nothing is marked asked, so the
   *  NEXT level load or root sync retries rather than black-holing a
   *  transient error into a permanent "no-feed". */
  async function loadEvidence(scope: string, source: string, refs: readonly string[]): Promise<void> {
    if (!sourceNodesApi || !refs.length) return;
    const gen = generation;
    const s = store.getState();
    const collection = s.collection;
    const missing = refs.filter((r) => !s.evidenceAsked.has(r));
    if (!missing.length) return;
    try {
      const answer = await sourceNodesApi.getSourceNodes(scope, source, missing, collection);
      if (!alive(gen, scope, collection)) return;
      store.getState().mergeSourceAnswer(source, answer, missing);
    } catch {
      // Best-effort; see the function comment. Nothing is marked asked.
    }
  }

  /** Every published root (a resolved subject other than the collection
   *  itself) gets asked about EAGERLY, independent of whether its row has
   *  ever been expanded -- the root-state chip must not wait on the user
   *  opening a branch. Bounded by the number of published subjects (typically
   *  tens), never by the size of any subject's own subtree, which is what
   *  keeps this "cheap and eager" rather than "ask for 41k refs". Grouped by
   *  each subject's OWN manifest provider, because `source` names an external
   *  system and core has no truer identifier for "whose feed is this" than
   *  the provider that published the subject. */
  async function loadRootEvidence(scope: string, collection: string): Promise<void> {
    if (!sourceNodesApi) return;
    const s = store.getState();
    if (!s.index) return;
    const byProvider = new Map<string, string[]>();
    for (const [subject, entry] of subjectsOf(s.index, collection)) {
      if (subject === collection) continue; // the collection's own index entry, not an export root
      const newest = [...entry.revisions].reverse().find((r) => r.manifest);
      if (!newest?.manifest) continue; // nothing complete published here yet -- nothing to ask about
      const refs = byProvider.get(newest.manifest.provider) ?? [];
      refs.push(subject);
      byProvider.set(newest.manifest.provider, refs);
    }
    for (const [provider, refs] of byProvider) await loadEvidence(scope, provider, refs);
  }

  /** A failed read. A tree drawn from the cache and not yet confirmed is taken down with it, and
   *  the cache entry dropped: the reader may no longer see this scope. */
  function failRead(scope: string, e: unknown): void {
    if (unconfirmed.delete(`${scope}\n${store.getState().collection}`)) {
      cache?.forget(scope);
      store.getState().resetForScope(scope);
    }
    store.getState().setIndexError(message(e));
  }

  /** The collection names, sorted; `all` is the unscoped index when it had to be read for them. The
   *  server says in one answer which are sources; an older one is asked for each one's roll-up
   *  instead. When it cannot answer right now every name is listed: a hiccup must not hide a project. */
  async function collectionNames(scope: string): Promise<{ names: string[]; all: AssetIndex | null }> {
    if (api.listSources) {
      let answer: WireAssetSources;
      try {
        answer = await api.listSources(scope);
      } catch (e) {
        if (!api.listCollections) throw e;
        console.warn(`assets: which collections are sources could not be read, so all stay listed: ${message(e)}`);
        return { names: sortProjects(await api.listCollections(scope)), all: null };
      }
      const names = sortProjects(answer.collections);
      const sources = answer.sources;
      return { names: sources ? names.filter((n) => sources[n]?.listed !== false) : await sourceCollections(scope, names), all: null };
    }
    if (api.listCollections) return { names: await sourceCollections(scope, sortProjects(await api.listCollections(scope))), all: null };
    const all = indexFromWire(await api.getAssetIndex(scope));
    return { names: await sourceCollections(scope, sortProjects([...all.collections.keys()])), all };
  }

  /** The Sources tab lists projects a source provider published geometry or a tree
   *  for, and nothing else kept under `assets/`: a robot library, a hand-uploaded database. Asked
   *  of each collection's geometry roll-up (the one the tab reads when it opens a collection, and
   *  which the server caches); a collection is kept when any provider has geometry in it, at a row
   *  or below one, or when it has a tree: geometry can be requested from a tree that has none yet,
   *  and only from here. A roll-up that cannot be read keeps its collection: a hiccup must not hide a
   *  project. Without the route nothing is left out. */
  async function sourceCollections(scope: string, names: string[]): Promise<string[]> {
    const rollup = api.getGeometryRollup?.bind(api);
    if (!rollup) return names;
    const keep = await Promise.all(
      names.map(async (name) => {
        try {
          const answer = await rollup(scope, name);
          return hasProviderGeometry(answer) || hasPublishedTree(answer);
        } catch (e) {
          const message = e instanceof Error ? e.message : String(e);
          console.warn(`assets: geometry roll-up of ${name} could not be read, so it stays listed: ${message}`);
          return true;
        }
      }),
    );
    return names.filter((_, i) => keep[i]);
  }

  async function loadCollections(scope: string): Promise<void> {
    const gen = ++generation;
    const load = ++collectionsLoad;
    const s = store.getState();
    s.setIndexLoading(true);
    // The last tree seen in this scope is drawn at once; what follows revalidates it.
    const cached = s.collections === null ? cache?.read(scope) ?? null : null;
    if (cached) {
      s.setCollections(cached.collections);
      s.setCollection(cached.collection);
      store.getState().setIndex(indexFromWire(cached.index));
      const key = `${scope}\n${cached.collection}`;
      drawnIndex.set(key, JSON.stringify(cached.index));
      unconfirmed.add(key);
    }
    try {
      const { names, all } = await collectionNames(scope);
      if (!alive(gen, scope, null)) return;
      store.getState().setCollections(names);
      const current = store.getState().collection;
      let keep = current && names.includes(current) ? current : null;
      // Only a first open with nothing remembered pays for the unscoped index, to pick by newest publish.
      if (!keep && names.length) {
        const newest = defaultCollection(all ?? indexFromWire(await api.getAssetIndex(scope)));
        if (!alive(gen, scope, null)) return;
        // The unscoped index walks the scope's own keys only: a collection granted from the
        // provider store is named by the names route and absent from it. With no own publish to
        // pick by, the first name opens -- else the picker shows it chosen over an empty tree.
        keep = newest && names.includes(newest) ? newest : names[0];
      }
      const cur = store.getState();
      cur.setCollection(keep);
      if (keep) await openCollection(scope, keep);
    } catch (e) {
      if (alive(gen, scope, null)) failRead(scope, e);
    } finally {
      // Not keyed on `generation`: a collection chosen meanwhile bumps it, and the flag then stuck on.
      if (load === collectionsLoad) store.getState().setIndexLoading(false);
    }
  }

  /** The collection's geometry roll-up, read beside its index (and so again on every refresh, which
   *  re-opens the collection). Best-effort: an absent route or a failure leaves `null`, and the
   *  overlay says only what the loaded rows can. */
  async function loadGeometryRollup(scope: string, collection: string): Promise<void> {
    if (!api.getGeometryRollup) return;
    let rollup: WireGeometryRollup | null = null;
    try {
      const wire = await api.getGeometryRollup(scope, collection);
      rollup = wire && wire.collection === collection && wire.any ? wire : null;
    } catch {
      rollup = null;
    }
    // Keyed on scope and collection only: an index replaced meanwhile bumps the generation, and
    // the roll-up is read per collection, not per index.
    const s = store.getState();
    if (s.scope === scope && s.collection === collection) s.setGeometryRollup(rollup);
  }

  async function openCollection(scope: string, collection: string): Promise<void> {
    let gen = generation;
    // In parallel with the index, never ahead of it: the overlay reads both, and a roll-up that
    // fails must not hold the tree up.
    const rollup = loadGeometryRollup(scope, collection);
    try {
      const wire = await api.getAssetIndex(scope, collection);
      if (!alive(gen, scope, collection)) return;
      const text = JSON.stringify(wire);
      const key = `${scope}\n${collection}`;
      const cur = store.getState();
      if (!cur.index || drawnIndex.get(key) !== text) {
        // A changed index replacing a drawn one: in-flight merges of the old one are dropped and
        // the tops rebuilt from the new one alone.
        if (cur.index) {
          gen = ++generation;
          cur.resetForest();
        }
        cur.setIndex(indexFromWire(wire));
      }
      drawnIndex.set(key, text);
      unconfirmed.delete(key);
      cache?.write(scope, store.getState().collections ?? [collection], collection, text);
      await syncCollectionIndexes(scope);
    } catch (e) {
      if (alive(gen, scope, collection)) failRead(scope, e);
    } finally {
      await rollup;
    }
  }

  /** Bring the merged collection indexes in line with what the mode admits. */
  async function syncCollectionIndexes(scope: string): Promise<void> {
    const gen = generation;
    const s = store.getState();
    const collection = s.collection;
    if (!collection || !s.index) return;
    const wanted = collectionIndexRevisions(s.index, collection, s.mode).map((r) => r.revision);
    const merged = s.mergedIndexRevisions;
    const missing = wanted.filter((r) => !merged.includes(r));
    if (!missing.length) {
      if (wanted.length !== merged.length || wanted.some((r, i) => r !== merged[i])) {
        // Nothing to fetch; only the admitted set changed (e.g. `run` narrowing).
        s.setMergedIndexRevisions(wanted);
      }
      // Root evidence is asked unconditionally on every sync, including this
      // no-new-index-to-fetch path (a `run` narrowing, or simply the first
      // sync after `openCollection` set the index): `loadRootEvidence` is
      // idempotent per ref (`evidenceAsked`), so the extra call costs nothing
      // once the refs are already known, and is the only way a fresh
      // collection's roots get asked at all.
      await loadRootEvidence(scope, collection);
      return;
    }
    const fetched = await Promise.all(
      missing.map(async (revision) => {
        const key = `${collection}@${revision}`;
        if (!indexSlices.has(key)) {
          const slice = parseHierarchySlice(await api.getAssetTree(scope, PROVIDER, collection, { revision }));
          indexSlices.set(key, slice.nodes);
          indexHints.set(key, slice.view ?? null);
        }
        return revision;
      }),
    );
    if (!alive(gen, scope, collection)) return;
    // Re-merge from the oldest newly-fetched revision upward, so a late older
    // index cannot overwrite a newer one's rows.
    const oldestNew = [...fetched].sort(compareRevisions)[0];
    const cur = store.getState();
    for (const revision of wanted) {
      if (compareRevisions(revision, oldestNew) < 0) continue;
      cur.mergeSlice(indexSlices.get(`${collection}@${revision}`) ?? [], {
        subject: collection,
        revision,
        root: null,
      });
    }
    cur.setMergedIndexRevisions(wanted);
    // The provider's drawing suggestion rides on its collection index; the
    // newest merged one speaks for the collection, as it does for its rows.
    const newest = [...wanted].sort(compareRevisions).pop();
    cur.setViewHints(newest ? indexHints.get(`${collection}@${newest}`) ?? null : null);
    await loadRootEvidence(scope, collection);
  }

  /** Fetch and merge ONE LEVEL of a spine: the direct children of `req.node`
   *  out of `req.subject`'s spine at `req.revision` (the tree route's
   *  `parent=`). Idempotent per (subject, revision, node).
   *
   *  Never the whole spine: one can be a whole site -- tens of MB, seconds to
   *  parse -- and expanding a row needs its children, a few KB. The rows land
   *  under the origin (subject @ revision) the whole spine would have given
   *  them, so freshness, drift and orphans read them the same way. */
  async function loadLevel(scope: string, req: LevelRequest): Promise<void> {
    const gen = generation;
    const s = store.getState();
    const collection = s.collection;
    if (!collection) return;
    const key = levelKey(req);
    if (s.levelLoading.has(key) || s.levelLoaded.has(key)) return;
    s.beginLevel(key);
    try {
      const wire = await api.getAssetTree(scope, PROVIDER, collection, {
        root: req.subject,
        revision: req.revision,
        parent: req.node,
      });
      if (!alive(gen, scope, collection)) return;
      const slice = parseHierarchySlice(wire);
      const cur = store.getState();
      // A level below a subject's own top belongs where its parent row still
      // is. If that row has since been re-drawn from another revision (the
      // subject's new first level retired it), this answer is about a tree no
      // longer on screen -- merging it would retire the new revision's rows in
      // turn. Recorded as asked, and dropped.
      const at = cur.forest.origins.get(req.node);
      const stale = req.node !== req.subject && (!at || at.subject !== req.subject || at.revision !== req.revision);
      if (!stale) cur.mergeLevelSlice(slice.nodes, { subject: req.subject, revision: req.revision, parent: req.node });
      cur.endLevel(key);
      if (stale) return;
      // Per-node evidence, lazily: exactly the refs this level brought in (and
      // the row that asked), never the whole tree. `wire.provider` is who
      // produced this slice -- and so who would know whether it moved.
      await loadEvidence(scope, wire.provider, [req.node, ...slice.nodes.map((n) => n.id)]);
    } catch (e) {
      if (alive(gen, scope, collection)) store.getState().failLevel(key, message(e));
    }
  }

  /** Fetch every listed level -- what "place the pending subjects" does, one
   *  first level per unopened spine. A few at a time: the point is to finish,
   *  not to race. */
  async function loadLevels(scope: string, reqs: readonly LevelRequest[], concurrency = 3): Promise<void> {
    const queue = [...reqs];
    const worker = async () => {
      for (let next = queue.shift(); next; next = queue.shift()) await loadLevel(scope, next);
    };
    await Promise.all(Array.from({ length: Math.min(concurrency, queue.length) }, worker));
  }

  /** Switch collection: invalidates in-flight responses for the old one. */
  async function chooseCollection(scope: string, collection: string): Promise<void> {
    generation++;
    store.getState().setCollection(collection);
    await openCollection(scope, collection);
  }

  /** Refresh: re-read which collections exist, then rebuild the open one's forest from nothing.
   *  The list too, because a refresh is what follows a publish -- and a publish can be the first
   *  of a new collection, which would otherwise stay out of the picker until a scope switch. */
  async function refresh(scope: string): Promise<void> {
    const s = store.getState();
    if (!s.collection) return loadCollections(scope);
    const gen = ++generation;
    let names: string[];
    try {
      names = (await collectionNames(scope)).names;
    } catch (e) {
      if (alive(gen, scope, s.collection)) store.getState().setIndexError(message(e));
      return;
    }
    if (!alive(gen, scope, s.collection)) return;
    // The open collection is gone (its last source deleted): pick as a first load would.
    if (!names.includes(s.collection)) return loadCollections(scope);
    s.setCollections(names);
    generation++;
    for (const k of [...indexSlices.keys()]) {
      if (k.startsWith(`${s.collection}@`)) {
        indexSlices.delete(k);
        indexHints.delete(k);
      }
    }
    s.resetForest();
    await openCollection(scope, s.collection);
  }

  return {
    loadCollections,
    openCollection,
    syncCollectionIndexes,
    loadLevel,
    loadLevels,
    chooseCollection,
    refresh,
    loadEvidence,
    loadRootEvidence,
  };
}

export type AssetBrowserLoader = ReturnType<typeof createAssetBrowserLoader>;

const LOADERS = new WeakMap<object, AssetBrowserLoader>();

/** One loader per store instance, so its slice cache and generation counter
 *  survive the tab being unmounted and remounted. `sourceNodesApi` is read
 *  only on the FIRST call for a given store -- the same one-loader-per-store
 *  rule the cache and generation counter already follow. */
export function loaderFor(store: StoreLike, api: AssetsApiLike, sourceNodesApi?: SourceNodesApiLike): AssetBrowserLoader {
  let loader = LOADERS.get(store);
  if (!loader) {
    loader = createAssetBrowserLoader(store, api, sourceNodesApi, localAssetTreeCache);
    LOADERS.set(store, loader);
  }
  return loader;
}
