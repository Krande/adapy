// Scene panel "Saved groups": name the current selection -- elements and levels, across every
// loaded model -- as a group everyone in the scope sees, and act on a group later: select it
// again, clash-check its members as one model, or ask a provider for their geometry.
//
// The sibling "Groups" section lists the groups a MODEL carries (its own design/FE sets). These
// are the viewer's own, stored per scope (`@/services/savedGroups`), and so they can span models.

import React, { useCallback, useEffect, useMemo, useState } from "react";

import { requestDeps } from "@/components/asset_browser/RequestCollection";
import { assetsApi } from "@/services/api/assets";
import { sourceNodesApi } from "@/services/api/sourceNodes";
import { assetProviderCollections, type AssetNodeRequest } from "@/services/assetScopeCollections";
import { groupsAreShared } from "@/services/savedGroups";
import { viewerApi } from "@/services/viewerApi";
import { loaderFor } from "@/state/assetBrowserLoader";
import { useAssetBrowserStore } from "@/state/assetBrowserStore";
import { useClashCheckStore } from "@/state/clashCheckStore";
import { useMeStore } from "@/state/meStore";
import { useProviderName } from "@/state/providerNamesStore";
import { providerIdTitle } from "@/assets/providerNames";
import { sourcesTabAccess } from "@/assets/sourcesTabAccess";
import { useSavedGroupsStore } from "@/state/savedGroupsStore";
import { CLASHES_TAB } from "@/state/connectionBuilderTabStore";
import { openConnectionsTab } from "@/layout/connectionsTabActions";
import { scopeUrlPart, useScopeStore } from "@/state/scopeStore";
import { useSelectedObjectStore } from "@/state/useSelectedObjectStore";
import { resolveElementRows } from "@/utils/groups/groupAssetRows";
import { captureSelection, groupSceneParts, selectedRangeCount, selectSavedGroup } from "@/utils/groups/groupScene";
import { memberKinds, memberSources, type KindSummary } from "@/utils/groups/groupSummary";
import { attributeSearchApi } from "@/services/api/attributeSearch";
import { useTreeViewStore } from "@/state/treeViewStore";
import { loadGroupSource, loadSavedGroup } from "@/utils/groups/groupLoad";
import { sourceDocuments } from "@/utils/groups/groupSourceLoad";
import { SourceModelLine } from "@/components/info_box_scene/SourceModelLine";
import { groupLoadNote, listMembers } from "@/utils/groups/groupLoadNote";
import { describeRequestOutcome, planNodeCount, requestGroupGeometry } from "@/utils/groups/groupRequest";
import { realDeliveryDeps } from "@/components/asset_browser/AssetsTab";
import { getSingletonViewerStores } from "@/state/AdaViewerContext";
import {
  describeMember,
  groupNodePlan,
  sourceElementId,
  type GroupMember,
  type GroupNodePlan,
  type SavedGroup,
} from "@/utils/groups/savedGroups";
import { hasUnrecordedSources, memberSourceLines } from "@/utils/groups/groupSourceRefs";
import { hasNoStoredSource } from "@/utils/groups/localSources";
import { useIsAdmin } from "@/state/role";

const BTN =
  "rounded-sm px-1.5 py-0.5 text-[11px] bg-gray-700 hover:bg-gray-600 text-gray-100 disabled:opacity-50 disabled:cursor-not-allowed";
const BTN_PRIMARY =
  "rounded-sm px-2 py-0.5 text-[11px] bg-blue-700 hover:bg-blue-600 text-gray-100 disabled:opacity-50 disabled:cursor-not-allowed";

/** "Group selection…": capture, name, save. */
const CreateGroupForm: React.FC<{ scope: string; onDone: () => void }> = ({ scope, onDone }) => {
  const captured = useMemo(() => captureSelection(), []);
  const localCount = useMemo(
    () => captured.members.filter((m) => m.target.kind === "file" && hasNoStoredSource(m.target.source_key)).length,
    [captured],
  );
  const [name, setName] = useState("");
  const busy = useSavedGroupsStore((s) => s.busy);
  const create = useSavedGroupsStore((s) => s.create);
  const me = useMeStore((s) => s.displayName || s.email);

  const save = async () => {
    const group = await create(scope, name, captured.members, me);
    if (group) onDone();
  };

  return (
    <div className="flex flex-col gap-1 rounded-sm bg-gray-800/70 p-1.5 text-[11px]">
      {captured.members.length === 0 ? (
        <div className="text-amber-200">{captured.reason ?? "Nothing in the selection can be stored."}</div>
      ) : (
        <>
          <div className="text-gray-300">
            {captured.members.length} member{captured.members.length === 1 ? "" : "s"}:{" "}
            <span className="text-gray-400">{listMembers(captured.members)}</span>
          </div>
          {localCount > 0 && (
            <div className="text-amber-200" data-group-local-note>
              {localCount === captured.members.length ? "All" : localCount} of these member{localCount === 1 ? " is" : "s are"} in a model
              opened from a local file: no source in the store, so the group can select {localCount === 1 ? "it" : "them"} while
              that file is loaded, and nothing downstream can read {localCount === 1 ? "its" : "their"} geometry.
            </div>
          )}
          {captured.skipped.length > 0 && (
            <div className="text-amber-200">
              Left out {captured.skipped.length}: {captured.skipped[0].name} — {captured.skipped[0].reason}
              {captured.skipped.length > 1 ? " (and others)" : ""}.
            </div>
          )}
          <form
            className="flex items-center gap-1"
            onSubmit={(e) => {
              e.preventDefault();
              void save();
            }}
          >
            <input
              autoFocus
              type="text"
              aria-label="Group name"
              placeholder="Group name"
              className="flex-1 min-w-0 rounded-sm bg-gray-700 border border-gray-600 px-1 py-0.5 text-gray-100 text-base sm:text-[11px]"
              value={name}
              onChange={(e) => setName(e.target.value)}
              onKeyDown={(e) => e.key === "Escape" && onDone()}
            />
            <button type="submit" className={BTN_PRIMARY} disabled={busy || !name.trim()}>
              {busy ? "saving…" : "Save"}
            </button>
          </form>
        </>
      )}
      <div className="flex justify-end">
        <button type="button" className={BTN} onClick={onDone}>
          Cancel
        </button>
      </div>
    </div>
  );
};

interface ProviderChoice {
  readonly providerId: string;
  readonly req: AssetNodeRequest;
}

/** "Request geometry…" for one group: which nodes its members name, and which providers to ask.
 *  Jobs go to the global toast, so a request outlives this form. */
const RequestGeometryForm: React.FC<{ scope: string; group: SavedGroup; onClose: () => void }> = ({
  scope,
  group: groupAtOpen,
  onClose,
}) => {
  // The group as it was when the form opened: a list refresh hands back new objects, and
  // resolving again for each would reset the form under the user.
  const [group] = useState(groupAtOpen);
  const isAdmin = useIsAdmin();
  const pn = useProviderName();
  const [providers, setProviders] = useState<readonly ProviderChoice[] | null>(null);
  const [plan, setPlan] = useState<GroupNodePlan | null>(null);
  const [picked, setPicked] = useState<ReadonlySet<string>>(new Set());
  const [busy, setBusy] = useState(false);
  const [stage, setStage] = useState<string | null>(null);
  const [outcome, setOutcome] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    void (async () => {
      // A member saved with its source carries its row id already (`sourceElementId`); only the
      // others are walked for in the published tree.
      const unplaced = group.members.filter((m) => m.element !== null && !sourceElementId(m));
      const [plugins, rows] = await Promise.all([
        viewerApi.listBackendPlugins().catch(() => ({ plugins: [] as unknown[] })),
        unplaced.length
          ? resolveElementRows(scope, unplaced).catch(() => new Map<string, string>())
          : Promise.resolve(new Map<string, string>()),
      ]);
      if (!live) return;
      const choices: ProviderChoice[] = [];
      for (const p of assetProviderCollections(plugins.plugins ?? [])) {
        if (p.nodeRequest) choices.push({ providerId: p.providerId, req: p.nodeRequest });
      }
      setProviders(choices);
      setPicked(new Set(choices.filter((c) => !(c.req.requiresAdmin && !isAdmin)).slice(0, 1).map((c) => c.providerId)));
      setPlan(groupNodePlan(group.members, rows));
    })();
    return () => {
      live = false;
    };
  }, [scope, group, isAdmin]);

  const nodeCount = plan ? planNodeCount(plan) : 0;
  const chosen = (providers ?? []).filter((p) => picked.has(p.providerId) && !(p.req.requiresAdmin && !isAdmin));

  const run = useCallback(async () => {
    if (!plan || chosen.length === 0) return;
    setBusy(true);
    setError(null);
    setOutcome(null);
    const out = await requestGroupGeometry(requestDeps((s) => setStage(s)), scope, chosen, plan);
    setOutcome(describeRequestOutcome(out));
    if (out.failed.length) setError(`${out.failed.length} failed:\n${out.failed.join("\n")}`);
    setBusy(false);
    setStage(null);
    // The new publishes' claims reach the Sources tree, so its Load buttons enable.
    try {
      await loaderFor(useAssetBrowserStore, assetsApi, sourceNodesApi).refresh(scope);
    } catch {
      // The tree re-reads on its own next time it is opened.
    }
  }, [plan, chosen, scope]);

  return (
    <div className="mt-1 flex flex-col gap-1 rounded-sm bg-gray-800/70 p-1.5 text-[11px]">
      {providers === null || plan === null ? (
        <div className="text-gray-400">Finding the group's nodes in the published tree…</div>
      ) : (
        <>
          <div className="text-gray-300">
            {nodeCount} node{nodeCount === 1 ? "" : "s"} in {plan.byCollection.size} collection
            {plan.byCollection.size === 1 ? "" : "s"} can be requested.
          </div>
          {plan.unresolved.length > 0 && (
            <div className="text-amber-200" title={plan.unresolved.map((u) => `${describeMember(u.member)}: ${u.reason}`).join("\n")}>
              {plan.unresolved.length} member{plan.unresolved.length === 1 ? "" : "s"} cannot be requested:{" "}
              {describeMember(plan.unresolved[0].member)} — {plan.unresolved[0].reason}
              {plan.unresolved.length > 1 ? " (hover for all)" : ""}.
            </div>
          )}
          {providers.length === 0 ? (
            <div className="text-gray-400">No live provider takes node requests right now.</div>
          ) : (
            <div className="flex flex-col">
              <div className="text-gray-400">Request geometry from</div>
              {providers.map((p) => {
                const blocked = p.req.requiresAdmin && !isAdmin;
                return (
                  <label
                    key={p.providerId}
                    className={`flex items-center gap-1.5 ${blocked ? "opacity-50" : "cursor-pointer"}`}
                    title={`${blocked ? `Only an administrator can run ${p.req.pluginId}` : p.req.label}\n${providerIdTitle(p.providerId)}`}
                  >
                    <input
                      type="checkbox"
                      disabled={blocked || busy}
                      checked={picked.has(p.providerId) && !blocked}
                      onChange={() =>
                        setPicked((cur) => {
                          const next = new Set(cur);
                          if (!next.delete(p.providerId)) next.add(p.providerId);
                          return next;
                        })
                      }
                    />
                    <span className="truncate">{pn(p.providerId)}</span>
                    {p.req.onDemand && <span className="text-gray-500">(quick)</span>}
                  </label>
                );
              })}
            </div>
          )}
          {stage && <div className="text-gray-300 truncate">{stage}…</div>}
          {outcome && <div className="text-green-300">{outcome}</div>}
          {error && <div className="text-red-300 whitespace-pre-wrap break-words">{error}</div>}
        </>
      )}
      <div className="flex justify-end gap-1">
        <button type="button" className={BTN} onClick={onClose}>
          Close
        </button>
        <button
          type="button"
          className={BTN_PRIMARY}
          disabled={busy || !plan || nodeCount === 0 || chosen.length === 0}
          onClick={() => void run()}
        >
          {busy ? "requesting…" : `Request${chosen.length > 1 ? ` (${chosen.length} providers)` : ""}`}
        </button>
      </div>
    </div>
  );
};

const MEMBERS_SHOWN = 100;

/** What the group holds: its members by source and by kind, and how many are in the scene now. */
const GroupSummary: React.FC<{ scope: string; group: SavedGroup; shared: boolean }> = ({ scope, group, shared }) => {
  const treeData = useTreeViewStore((s) => s.treeData);
  const sources = useMemo(() => memberSources(group.members), [group]);
  const geometry = useMemo(() => memberSourceLines(group.members), [group]);
  const unrecorded = useMemo(() => hasUnrecordedSources(group.members), [group]);
  const busy = useSavedGroupsStore((s) => s.busy);
  const recordSources = useSavedGroupsStore((s) => s.recordSources);
  const [recordNote, setRecordNote] = useState<string | null>(null);
  const inScene = useMemo(() => {
    const out = groupSceneParts(group.members);
    return group.members.length - out.notLoaded.length - out.notFound.length;
  }, [group, treeData]); // eslint-disable-line react-hooks/exhaustive-deps
  const [kinds, setKinds] = useState<KindSummary | null>(null);

  useEffect(() => {
    let live = true;
    setKinds(null);
    if (!shared) return;
    void memberKinds(group.members, async (collection, lookup) => {
      const answer = await attributeSearchApi.collectionNodes(scope, collection, lookup);
      return answer.indexed ? answer.nodes : null;
    }).then((k) => live && setKinds(k));
    return () => {
      live = false;
    };
  }, [scope, group, shared]);

  const row = (label: string, value: React.ReactNode) => (
    <div className="table-row">
      <div className="table-cell w-24 align-top text-gray-400 pr-2">{label}</div>
      <div className="table-cell break-words">{value}</div>
    </div>
  );
  const list = (items: { label: string; count: number }[]) =>
    items.map((i) => (
      <span key={i.label} className="mr-2 whitespace-nowrap">
        {i.label} <span className="text-gray-400">{i.count}</span>
      </span>
    ));

  return (
    <div className="mt-1 flex flex-col gap-1 text-[11px]">
      <div className="table">
        {row("Members", `${group.members.length}`)}
        {row("In the scene", `${inScene} of ${group.members.length}`)}
        {row(
          "Types",
          kinds === null ? (
            <span className="text-gray-500">{shared ? "reading…" : "needs the server"}</span>
          ) : (
            <>
              {list(kinds.kinds)}
              {kinds.unknown > 0 && <span className="text-gray-500">{kinds.unknown} not in an attribute index</span>}
            </>
          ),
        )}
        {row("Sources", list(sources))}
        {row(
          "Source geometry",
          <div className="flex flex-col" data-group-source-lines>
            {geometry.map((l) => (
              <span key={l.key} className={l.stored ? "" : "text-amber-200"}>
                {l.text}
              </span>
            ))}
            {unrecorded && shared && (
              <span>
                <button
                  type="button"
                  className={BTN}
                  disabled={busy}
                  title="Look up where each member's source geometry is stored (its publish's source file, pinned to its revision) and save that with the group"
                  onClick={() =>
                    void recordSources(scope, group.id).then((n) =>
                      setRecordNote(n === null ? null : n ? `Recorded the source of ${n} member${n === 1 ? "" : "s"}.` : "No source could be recorded."),
                    )
                  }
                >
                  Record sources
                </button>
                {recordNote && <span className="ml-1 text-gray-400">{recordNote}</span>}
              </span>
            )}
          </div>,
        )}
        {(group.created_by || group.created_at) &&
          row(
            "Created",
            `${group.created_by ?? ""}${group.created_by && group.created_at ? ", " : ""}${
              group.created_at ? new Date(group.created_at).toLocaleString() : ""
            }`,
          )}
      </div>
      <details>
        <summary className="cursor-pointer text-gray-400 hover:text-gray-200">
          Member list ({group.members.length})
        </summary>
        <ul className="mt-0.5 ml-3 max-h-48 overflow-auto">
          {group.members.slice(0, MEMBERS_SHOWN).map((m, i) => (
            <li key={i} className="truncate" title={describeMember(m)}>
              {describeMember(m)}
            </li>
          ))}
          {group.members.length > MEMBERS_SHOWN && (
            <li className="text-gray-500">and {group.members.length - MEMBERS_SHOWN} more</li>
          )}
        </ul>
      </details>
    </div>
  );
};

const GroupDetails: React.FC<{ scope: string; group: SavedGroup; shared: boolean }> = ({ scope, group, shared }) => {
  const busy = useSavedGroupsStore((s) => s.busy);
  const rename = useSavedGroupsStore((s) => s.rename);
  const remove = useSavedGroupsStore((s) => s.remove);
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(group.name);
  const [requesting, setRequesting] = useState(false);
  const [note, setNote] = useState<{ tone: "info" | "warn"; text: string } | null>(null);
  const hasNodes = group.members.some((m) => m.target.kind === "node");
  // Asking a provider's workers is an admin's: a member loads what the sweeps keep current.
  const canRequest = sourcesTabAccess(useIsAdmin()).requests;

  const select = () => {
    const out = selectSavedGroup(group);
    const missing: string[] = [];
    if (out.notLoaded.length) missing.push(`not loaded: ${listMembers(out.notLoaded, 3)}`);
    if (out.notFound.length) missing.push(`not found in the loaded model: ${listMembers(out.notFound, 3)}`);
    setNote(
      missing.length
        ? { tone: "warn", text: `Selected ${out.ranges} object${out.ranges === 1 ? "" : "s"}; ${missing.join(" · ")}` }
        : { tone: "info", text: `Selected ${out.ranges} object${out.ranges === 1 ? "" : "s"}.` },
    );
  };

  const [loading, setLoading] = useState<string | null>(null);
  const documents = useMemo(() => sourceDocuments(group.members), [group]);
  const loadWith = (load: typeof loadSavedGroup) => {
    if (loading) return;
    setLoading("starting…");
    setNote(null);
    const deps = realDeliveryDeps((name) => getSingletonViewerStores().useModelState.getState().loadedSourceNames.has(name));
    void load(group, scope, deps, setLoading)
      .then((out) => setNote(groupLoadNote(out)))
      .catch((e) => setNote({ tone: "warn", text: e instanceof Error ? e.message : String(e) }))
      .finally(() => setLoading(null));
  };

  const clashCheck = () => {
    useClashCheckStore.getState().setGroupTarget(group);
    // The Clashes tab is the Connections panel's.
    openConnectionsTab(CLASHES_TAB);
  };

  return (
    <div className="py-1">
      <div className="flex items-center gap-1 min-w-0">
        {editing ? (
          <form
            className="flex flex-1 min-w-0 items-center gap-1"
            onSubmit={(e) => {
              e.preventDefault();
              void rename(scope, group.id, draft).then(() => setEditing(false));
            }}
          >
            <input
              autoFocus
              type="text"
              aria-label="New group name"
              className="flex-1 min-w-0 rounded-sm bg-gray-700 border border-gray-600 px-1 py-0.5 text-gray-100 text-base sm:text-[11px]"
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Escape") {
                  setDraft(group.name);
                  setEditing(false);
                }
              }}
            />
            <button type="submit" className={BTN_PRIMARY} disabled={busy || !draft.trim() || draft.trim() === group.name}>
              Save
            </button>
          </form>
        ) : null}
      </div>
      {/* What the group holds (members, how many are in the scene, types, sources, who made it),
          folded under "Details" until opened: the actions below are what a group is mostly used
          for, and they stay in view. */}
      {!editing && (
        <details className="mt-1" data-saved-group-details>
          <summary className="cursor-pointer text-[11px] text-gray-400 hover:text-gray-200">
            Details ({group.members.length} member{group.members.length === 1 ? "" : "s"})
          </summary>
          <GroupSummary scope={scope} group={group} shared={shared} />
        </details>
      )}
      {documents.length > 0 && (
        <div className="mt-1 flex gap-1 text-[11px]" data-group-source-models>
          <span className="shrink-0 text-gray-400">Extracted from</span>
          <div className="min-w-0">
            {documents.map((d) => (
              <SourceModelLine key={d.key} scope={scope} target={d.target} count={documents.length > 1 ? d.members.length : undefined} />
            ))}
          </div>
        </div>
      )}
      <div className="mt-1 flex flex-wrap items-center gap-1">
        <button type="button" className={BTN} onClick={select} title="Select this group's members in the loaded models">
          Select
        </button>
        <button
          type="button"
          className={BTN}
          disabled={!shared || !!loading}
          title={
            shared
              ? // Was: "Load the models this group's members live in -- from what is already published or stored, e.g. geometry requested in an earlier session -- then select the group"
                "Load this group's members -- each alone where its source delivers one node by itself, else its document with everything but the members hidden -- from what is already published or stored, then select the group"
              : "Loading published geometry needs the server, and this viewer is not connected to one"
          }
          onClick={() => loadWith(loadSavedGroup)}
        >
          {loading ? "Loading…" : "Load into scene"}
        </button>
        <button
          type="button"
          className={BTN}
          disabled={!shared || !!loading}
          title={
            shared
              ? "Load the whole model this group is extracted from, with everything but the group's members hidden. It takes the place of the members loaded by themselves; Unhide all shows the rest"
              : "Loading published geometry needs the server, and this viewer is not connected to one"
          }
          onClick={() => loadWith(loadGroupSource)}
        >
          Load source model{documents.length > 1 ? "s" : ""}
        </button>
        <button
          type="button"
          className={BTN}
          disabled={!shared}
          title={
            shared
              ? "Check this group's members together, as one model, in the Clashes tab"
              : "A clash check runs on the server, and this viewer is not connected to one"
          }
          onClick={clashCheck}
        >
          Clash check
        </button>
        {canRequest && (
          <button
            type="button"
            className={BTN}
            disabled={!shared || !hasNodes}
            title={
              !shared
                ? "Requests go to a provider through the server, and this viewer is not connected to one"
                : !hasNodes
                  ? "No member of this group comes from a published node, so there is nothing to ask a provider for"
                  : "Ask a provider for the geometry of this group's members, then publish it here"
            }
            onClick={() => setRequesting((v) => !v)}
          >
            Request geometry…
          </button>
        )}
        <button
          type="button"
          className={BTN}
          disabled={busy}
          onClick={() => {
            setDraft(group.name);
            setEditing((v) => !v);
          }}
        >
          Rename
        </button>
        <button
          type="button"
          className={`${BTN} hover:bg-red-800`}
          disabled={busy}
          onClick={() => {
            const who = shared ? " It is removed for everyone in this scope." : "";
            if (!window.confirm(`Delete the group "${group.name}"?${who}`)) return;
            void remove(scope, group.id);
          }}
        >
          Delete
        </button>
      </div>
      {loading && <div className="mt-0.5 text-[11px] text-gray-400">{loading}</div>}
      {note && (
        <div className={`mt-0.5 text-[11px] ${note.tone === "warn" ? "text-amber-200" : "text-gray-400"}`}>{note.text}</div>
      )}
      {requesting && canRequest && <RequestGeometryForm scope={scope} group={group} onClose={() => setRequesting(false)} />}
    </div>
  );
};

const SavedGroupsSection: React.FC = () => {
  const scope = scopeUrlPart(useScopeStore((s) => s.current));
  const groups = useSavedGroupsStore((s) => s.groups);
  const loading = useSavedGroupsStore((s) => s.loading);
  const error = useSavedGroupsStore((s) => s.error);
  const load = useSavedGroupsStore((s) => s.load);
  const selected = useSelectedObjectStore((s) => s.selectedObjects);
  const [creating, setCreating] = useState(false);
  const shared = groupsAreShared();

  useEffect(() => {
    void load(scope);
  }, [scope, load]);

  const count = selectedRangeCount(selected);
  const sorted = useMemo(() => [...groups].sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric: true })), [groups]);
  const [chosenId, setChosenId] = useState<string | null>(null);
  // The chosen group, else the first: a deleted or renamed-away choice falls back rather than
  // leaving the details empty.
  const chosen = sorted.find((g) => g.id === chosenId) ?? sorted[0] ?? null;

  return (
    <div className="flex flex-col gap-1 text-xs">
      <div className="flex items-center gap-1">
        <button
          type="button"
          className={BTN_PRIMARY}
          disabled={count === 0 || creating}
          title={
            count === 0
              ? "Select objects or levels first (in 3D or in the tree), from any of the loaded models"
              : "Name the current selection as a group everyone in this scope can use"
          }
          onClick={() => setCreating(true)}
        >
          Group selection…
        </button>
        <button type="button" className={BTN} disabled={loading} onClick={() => void load(scope)} title="Re-read the saved groups">
          {loading ? "reading…" : "Refresh"}
        </button>
        <span className="flex-1" />
        <span className="text-[10px] text-gray-500" title={shared ? undefined : "No server: groups are kept in this browser only"}>
          {shared ? "shared in this scope" : "this browser only"}
        </span>
      </div>
      {creating && <CreateGroupForm scope={scope} onDone={() => setCreating(false)} />}
      {error && <div className="text-[11px] text-red-300 break-words">{error}</div>}
      {sorted.length === 0 ? (
        !loading && <div className="text-[11px] text-gray-500">No saved groups yet.</div>
      ) : (
        <>
          <select
            aria-label="Saved group"
            className="h-7 rounded-md border border-gray-700 bg-gray-800 px-1 text-xs text-gray-100"
            value={chosen?.id ?? ""}
            onChange={(e) => setChosenId(e.target.value)}
          >
            {sorted.map((g) => (
              <option key={g.id} value={g.id}>
                {g.name} ({g.members.length})
              </option>
            ))}
          </select>
          {chosen && <GroupDetails key={chosen.id} scope={scope} group={chosen} shared={shared} />}
        </>
      )}
    </div>
  );
};

export default SavedGroupsSection;
