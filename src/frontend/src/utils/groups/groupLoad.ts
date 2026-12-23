// "Load into scene" for a saved group: put the group's MEMBERS in the scene from what is ALREADY
// published or stored -- the case of geometry requested in an earlier session -- then select the
// group. Nothing is requested from a provider here; that is "Request geometry…", a separate action,
// and a member with nothing published is reported, not fetched.
//
// ONLY THE MEMBERS, not the documents they live in (`./groupLoadRun`, `./groupSources`): an element
// of a published node is loaded alone -- its own row, built by itself, which is what the Sources
// tab's Load does for a row -- and a source that can only be delivered whole (a mesh, a file) is
// loaded once with everything but its members hidden. This file assembles the live environment.

import { loadGroupModel, LoadCancelled, loadPrepared, NothingToDraw, parseDeliveryClaim, prepareNode, type LoadNodeDeps, type NodeRef, type PreparedNode } from "@/assets/delivery";
import type { WireDeliveryClaim } from "@/assets/types";
import { assetsApi } from "@/services/api/assets";
import { attributeSearchApi } from "@/services/api/attributeSearch";
import type { ScopeUrl } from "@/services/api/client";
import { getSingletonViewerStores } from "@/state/AdaViewerContext";
import { requestRender } from "@/state/perfStore";
import { providerName } from "@/state/providerNamesStore";
import { activeViewport } from "@/viewport/api/viewportApi";

import { memberKey, type GroupMember, type SavedGroup } from "./savedGroups";
import { runGroupLoad, type GroupLoadOutcome, type StartedLoad } from "./groupLoadRun";
import { candidatesFromIndex, rowsFromIndex, type IndexedName } from "./groupSources";
import { loadedModelOf, memberExtracts, nodePathInScene, selectSavedGroup, showOnlyMembers, whenSourcesInTree } from "./groupScene";
import { memberInDocument, runSourceLoad } from "./groupSourceLoad";

export type { GroupLoadOutcome } from "./groupLoadRun";

type NodeTarget = Extract<GroupMember["target"], { kind: "node" }>;

export async function loadSavedGroup(
  group: SavedGroup,
  scope: string,
  deps: LoadNodeDeps,
  onStage?: (stage: string) => void,
): Promise<GroupLoadOutcome> {
  // One delivery claim per published subject, shared by the question "per node?" and the loads.
  const claims = new Map<string, Promise<WireDeliveryClaim>>();
  const claimOf = (t: NodeTarget): Promise<WireDeliveryClaim> => {
    const key = `${t.provider}\u0000${t.collection}\u0000${t.subject}\u0000${t.revision ?? ""}`;
    let claim = claims.get(key);
    if (!claim) {
      claim = deliveryOf(scope, t);
      // Each reader handles the failure itself; this keeps an unread one from being unhandled.
      claim.catch(() => undefined);
      claims.set(key, claim);
    }
    return claim;
  };
  const out = await runGroupLoad(group, {
    onStage,
    reasonFor,
    select: selectSavedGroup,
    deliversPerNode: async (t) => (await claimOf(t)).kind === "build",
    resolveRows: (members) => resolveMemberRows(scope, members),
    candidateRows: (members) => rowsByIndex(scope, members, candidatesFromIndex),
    startMember: (load) => startAssetNodeLoad(scope, deps, load.target, load.label, claimOf(load.target)),
    loadTogether: ({ target, loads, check }, label) => {
      const nodes = loads.map((l) => ({ node: l.target.node as string, label: l.label, ...(check ? { called: l.label } : {}) }));
      return loadNodesTogether(scope, deps, target, nodes, label, claimOf(target));
    },
    loadWhole: (t) => loadDocument(scope, deps, t),
    showOnly: showOnlyMembers,
    settle: async (names) => {
      await whenSourcesInTree(names);
    },
    sceneEmpty: () => getSingletonViewerStores().useModelState.getState().loadedSourceNames.size === 0,
    holdCamera: () => holdCamera(scope),
    frameSelection,
  });
  requestRender();
  return out;
}

/** "Load source model": the documents the group's members are extracted from, whole, showing only
 *  the members (`runSourceLoad`). */
export async function loadGroupSource(
  group: SavedGroup,
  scope: string,
  deps: LoadNodeDeps,
  onStage?: (stage: string) => void,
): Promise<GroupLoadOutcome> {
  const out = await runSourceLoad(group, {
    onStage,
    reasonFor,
    select: selectSavedGroup,
    inDocument: async (members) => {
      const paths = members.map((m) => (m.element === null ? nodePathInScene(m.target) : null));
      const ask = members.filter((m, i) => !paths[i] && memberInDocument(m) === null);
      const names = await nodeNames(scope, ask);
      return members.map((m, i) => {
        const name = m.target.kind === "node" ? names.get(`${m.target.collection}\u0000${m.target.node}`) : undefined;
        return memberInDocument(m, paths[i] ?? (name ? [name] : null));
      });
    },
    loadedAs: loadedModelOf,
    loadWhole: (t) => loadDocument(scope, deps, t),
    showOnly: (name, members) => showOnlyMembers(name, members, true),
    extracts: memberExtracts,
    unload: async (name) => {
      const { unload_any_source } = await import("@/utils/scene/handlers/unload_any_source");
      await unload_any_source(name);
    },
    sceneEmpty: () => getSingletonViewerStores().useModelState.getState().loadedSourceNames.size === 0,
    holdCamera: () => holdCamera(scope),
    frameSelection,
  });
  requestRender();
  return out;
}

/** What the collections' attribute indexes call whole nodes, by `collection\0node`; a node none
 *  names is absent. */
export async function nodeNames(scope: string, members: readonly GroupMember[]): Promise<Map<string, string>> {
  const byCollection = new Map<string, Set<string>>();
  for (const { target: t } of members) {
    if (t.kind !== "node") continue;
    const ids = byCollection.get(t.collection) ?? new Set<string>();
    byCollection.set(t.collection, ids.add(t.node ?? t.subject));
  }
  const out = new Map<string, string>();
  await Promise.all(
    [...byCollection].map(async ([collection, ids]) => {
      try {
        const answer = await attributeSearchApi.collectionNodes(scope as ScopeUrl, collection, { nodeIds: [...ids] });
        for (const n of answer.nodes) if (n.full_name) out.set(`${collection}\u0000${n.node_id}`, n.full_name);
      } catch {
        // Not indexed: the nodes stay unnamed.
      }
    }),
  );
  return out;
}

async function loadDocument(scope: string, deps: LoadNodeDeps, t: GroupMember["target"]): Promise<string | null> {
  if (t.kind === "file") {
    const { overlay_file_in_scene } = await import("@/utils/scene/handlers/overlay_file_in_scene");
    await overlay_file_in_scene(t.source_key, undefined, { scope });
    return t.source_key;
  }
  return startAssetNodeLoad(scope, deps, t).finish();
}

/** A bulk-load session that holds the camera: the three.js loader then skips its fit after each
 *  model (the viewport without a three.js scene only ever frames the first model of an empty scene,
 *  and the frame at the end comes after it). Imported on use: it pulls three.js in. */
async function holdCamera(scope: string): Promise<() => void> {
  const { beginBulkLoad, endBulkLoad } = await import("@/utils/scene/loadingView");
  const session = beginBulkLoad(scope, "assets:group", { hold: true, save: false });
  return () => endBulkLoad(session);
}

function frameSelection(): void {
  activeViewport()?.fitSelection();
  requestRender();
}

/** Each element member's row in the published tree, by `memberKey`: from the collection's attribute
 *  index where it names the element exactly once (one request per collection, nothing opened),
 *  else by walking the Sources tree down the member's path (`resolveElementRows`, which may switch
 *  that tab to the member's collection). Members neither places are absent. */
export async function resolveMemberRows(scope: string, members: readonly GroupMember[]): Promise<Map<string, string>> {
  const out = await rowsByIndex(scope, members, rowsFromIndex);
  const unplaced = members.filter((m) => m.target.kind === "node" && m.element !== null && !out.has(memberKey(m)));
  if (unplaced.length) {
    const { resolveElementRows } = await import("./groupAssetRows");
    for (const [key, row] of await resolveElementRows(scope, unplaced)) out.set(key, row);
  }
  return out;
}

/** The element members' rows as `place` reads them from their collections' attribute indexes. */
async function rowsByIndex(
  scope: string,
  members: readonly GroupMember[],
  place: (members: readonly GroupMember[], nodes: readonly IndexedName[]) => Map<string, string>,
): Promise<Map<string, string>> {
  const out = new Map<string, string>();
  const byCollection = new Map<string, GroupMember[]>();
  for (const m of members) {
    if (m.target.kind !== "node" || m.element === null) continue;
    byCollection.set(m.target.collection, [...(byCollection.get(m.target.collection) ?? []), m]);
  }
  await Promise.all(
    [...byCollection].map(async ([collection, list]) => {
      try {
        const names = [...new Set(list.map((m) => m.element as string))];
        const answer = await attributeSearchApi.collectionNodes(scope as ScopeUrl, collection, { fullNames: names });
        if (!answer.indexed) return;
        for (const [key, row] of place(list, answer.nodes)) out.set(key, row);
      } catch {
        // No index to ask: the published tree places what it can.
      }
    }),
  );
  return out;
}

/** The name a node's model is shown under: `label` when the caller knows it, else the node's label
 *  in the Sources tree when that collection is open there. Never the bare id -- a model's root row
 *  falls back to its own root's name, then its source name, by itself. With more than one provider
 *  naming the node, the provider is added, as the Sources tab's own Load does. */
export function nodeDisplayName(
  target: NodeTarget,
  label?: string | null,
): string | undefined {
  const node = target.node ?? target.subject;
  const browser = getSingletonViewerStores().useAssetBrowserStore.getState();
  const known = browser.collection === target.collection ? browser.forest.nodes.get(node) : undefined;
  const base = label?.trim() || known?.label?.trim();
  if (!base) return undefined;
  const several = (browser.forest.namedBy.get(node)?.size ?? 0) > 1;
  return several && !label ? `${base} · ${providerName(target.provider)}` : base;
}

/** The delivery claim AS PUBLISHED by the target's provider -- the revision pinned, or the latest
 *  when none is. Asked of the SUBJECT, the node that owns the manifest (the route reads it by its
 *  own key); `node` scopes the build below it, as the Sources tab's own load does. */
function deliveryOf(scope: string, target: NodeTarget): Promise<WireDeliveryClaim> {
  return assetsApi.getAssetDelivery(scope as ScopeUrl, target.provider, target.collection, target.subject, {
    ...(target.revision ? { revision: target.revision } : {}),
  });
}

/** Put one published node in the scene from `target.provider`'s claim -- shared by a group's load,
 *  the Scene tree's "Load from <provider>" and the scene restore, and registered with the asset
 *  browser as its own Load is. `label` names the model's root row (`nodeDisplayName`). A build
 *  that finds nothing to draw is recorded, not thrown. */
export async function loadAssetNode(
  scope: string,
  deps: LoadNodeDeps,
  target: NodeTarget,
  label?: string | null,
): Promise<void> {
  await startAssetNodeLoad(scope, deps, target, label).finish();
}

/** `loadAssetNode` in its two halves: the network half (the claim, and the build when it needs
 *  one) starts at once, so a caller loading several nodes can have the next ones building while
 *  the scene takes one model at a time; `finish()` puts it in the scene and resolves the source
 *  name it is loaded under (`null`: nothing to draw). `wire` is the subject's claim when the caller
 *  already asked for it. */
export function startAssetNodeLoad(
  scope: string,
  deps: LoadNodeDeps,
  target: NodeTarget,
  label?: string | null,
  wire?: Promise<WireDeliveryClaim>,
): StartedLoad {
  const node = target.node ?? target.subject;
  // Registered with the asset browser the way its own Load is, so the Sources tab shows it loaded
  // and "Select" resolves the members against it.
  const store = getSingletonViewerStores().useAssetBrowserStore;
  const key = `${node}\u0000${target.provider}`;
  let ref: NodeRef | null = null;
  const prepared: Promise<PreparedNode> = (async () => {
    const claim = parseDeliveryClaim(await (wire ?? deliveryOf(scope, target)));
    ref = {
      provider: target.provider,
      collection: target.collection,
      subject: target.subject,
      revision: claim.revision,
      ...(node !== target.subject ? { node } : {}),
    };
    store.getState().beginLoad(key);
    return prepareNode(deps, scope, ref, claim);
  })();
  const ready = prepared.then(
    () => undefined,
    () => undefined,
  );
  const finish = async (): Promise<string | null> => {
    try {
      const p = await prepared;
      const asset = await loadPrepared(deps, ref as unknown as NodeRef, Promise.resolve(p), nodeDisplayName(target, label));
      store.getState().endLoad(key, asset);
      return asset.sourceName;
    } catch (e) {
      // No claim to load from: the row never became busy, and there is nothing to record on it.
      if (!ref) throw e;
      if (e instanceof LoadCancelled) {
        // Stopped by request: neither loaded nor failed. Thrown on, so a caller's loop stops too.
        store.getState().cancelLoad(key);
        throw e;
      }
      // A member whose build found nothing to draw is an answer, not a failure of the group's load.
      if (e instanceof NothingToDraw) {
        store.getState().emptyLoad(key, e.message);
        return null;
      }
      store.getState().failLoad(key, reasonFor(e));
      throw e;
    }
  };
  return { ready, finish };
}

/** Put several nodes of one published subject in the scene as ONE model, `label` (`loadGroupModel`),
 *  each registered with the asset browser as the node it is. Resolves the model's source name;
 *  rejects, with nothing loaded, where they cannot come together. */
export async function loadNodesTogether(
  scope: string,
  deps: LoadNodeDeps,
  target: NodeTarget,
  nodes: readonly { readonly node: string; readonly label?: string; readonly called?: string }[],
  label: string,
  wire?: Promise<WireDeliveryClaim>,
): Promise<string> {
  const claim = parseDeliveryClaim(await (wire ?? deliveryOf(scope, target)));
  if (claim.kind !== "build") throw new Error("its geometry is one published document");
  const { provider, collection, subject } = target;
  const done = await loadGroupModel(deps, scope, { provider, collection, subject, revision: claim.revision }, claim.capability, nodes, label);
  const store = getSingletonViewerStores().useAssetBrowserStore.getState();
  for (const asset of done.assets) store.endLoad(`${asset.ref.node ?? subject}\u0000${provider}`, asset);
  for (const { node, reason } of done.empty) store.emptyLoad(`${node}\u0000${provider}`, reason);
  return done.sourceName;
}

/** A load failure in words a person can act on: nothing published is the common case. */
function reasonFor(e: unknown): string {
  const msg = e instanceof Error ? e.message : String(e);
  if (/\b(404|409)\b|not found|no published|delivery 'none'|nothing to deliver/i.test(msg)) {
    return `nothing published to load (${msg}) -- use Request geometry first`;
  }
  return msg;
}
