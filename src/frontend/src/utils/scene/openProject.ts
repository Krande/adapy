// "Load project models" (`core:open-project`): a project's published models into the scene in one
// step. A project is a collection of the Sources tab in the active scope; which of its models, from
// which of its providers, is `@/assets/openProject`'s plan. This module brings the Sources tab to
// the collection, reads what the plan needs, and runs it through the tab's own bulk load.
//
// THE RUN is the Sources tab's "Load all" machinery (`assetsTab/loads.ts` `loadSelection`, its
// scheduling in `assetsTab/bulkLoad.ts`): one operation in the job toast, the loading screen with
// its "n of m" for a large load, the models prepared side by side and put in the scene one at a
// time, cancellable from the toast or the screen. A node that fails is listed in the operation's
// error and the rest carry on. When it is over the view is framed on everything -- unless the
// project has a saved loading view, which the bulk load already applied.
//
// Imported when run: it pulls the scene loaders in.

import { carriesContent } from "@/assets/assetView";
import {
  collectionProviders,
  NO_PROJECT_CHOSEN,
  openProjectPlan,
  OPEN_ORDER_KEY,
  parseOpenOrder,
  plainFailure,
  type OpenProjectNode,
} from "@/assets/openProject";
import { resolveCollection } from "@/assets/resolve";
import type { WireGeometryRollup } from "@/assets/types";
import { assetsApi } from "@/services/api/assets";
import type { ScopeUrl } from "@/services/api/client";
import { providerGrantsApi } from "@/services/api/providerGrants";
import { settingsApi } from "@/services/api/settings";
import { sourceNodesApi } from "@/services/api/sourceNodes";
import { beginOperation } from "@/services/operationTracking";
import { loaderFor } from "@/state/assetBrowserLoader";
import { getSingletonViewerStores } from "@/state/AdaViewerContext";
import { useOpenProjectStore } from "@/state/openProjectStore";
import { requestRender } from "@/state/perfStore";
import { providerName, useProviderNamesStore } from "@/state/providerNamesStore";
import { readScopeGrants } from "@/state/scopeGrantsStore";
import { scopeUrlPart, useScopeStore } from "@/state/scopeStore";
import { activeViewport } from "@/viewport/api/viewportApi";

/** A node that could not be loaded: `reason` in plain words, `detail` the technical message. */
export interface OpenProjectFailure {
  readonly node: string;
  readonly reason: string;
  readonly detail: string;
}

/** What happened. Every `reason` is a sentence for the user -- what could not be done and what to
 *  try (`plainFailure`); the technical message, when there was one, is `detail`. */
export type OpenProjectOutcome =
  | { readonly kind: "refused"; readonly reason: string; readonly detail?: string }
  | {
      readonly kind: "loaded";
      readonly collection: string;
      readonly provider: string;
      /** Nodes handed to the bulk load. */
      readonly started: number;
      readonly alreadyLoaded: number;
      readonly failed: readonly OpenProjectFailure[];
      readonly cancelled: boolean;
    };

const store = () => getSingletonViewerStores().useAssetBrowserStore;
const loader = () => loaderFor(store(), assetsApi, sourceNodesApi);
const activeScope = (): ScopeUrl => scopeUrlPart(useScopeStore.getState().current) as ScopeUrl;

/** Make the Sources tab's state follow the active scope, and read its collections when it has
 *  not yet -- what the tab itself does when it is first shown. */
export async function ensureProjectsLoaded(scope: string = activeScope()): Promise<void> {
  const s = store().getState();
  if (s.scope !== scope) {
    s.resetForScope(scope);
    await loader().loadCollections(scope);
  } else if (s.collections === null && !s.indexLoading) {
    await loader().loadCollections(scope);
  }
}

/** Choose `collection` in the Sources tab and load its published models. */
export async function openProject(collection: string): Promise<OpenProjectOutcome> {
  return guarded(() => run(collection));
}

/** Load the models of the project the Sources tab has chosen. */
export async function openChosenProject(): Promise<OpenProjectOutcome> {
  return guarded(() => run(null));
}

/** A refusal from a failed step, in plain words; the technical message goes to the console. */
function refusedBy(step: Parameters<typeof plainFailure>[0], what: string, error: unknown): OpenProjectOutcome {
  const { text, detail } = plainFailure(step, what, error);
  console.warn(`[open project] ${text}\n${detail}`);
  return { kind: "refused", reason: text, detail };
}

/** One project load at a time; resolves with what happened, never rejects. */
async function guarded(fn: () => Promise<OpenProjectOutcome>): Promise<OpenProjectOutcome> {
  if (useOpenProjectStore.getState().running) {
    return { kind: "refused", reason: "A project's models are already loading. Wait for that load to finish (see the job list), then try again." };
  }
  useOpenProjectStore.setState({ running: true });
  try {
    return await fn();
  } catch (e) {
    return refusedBy("open", (store().getState().collection ?? "the project").toUpperCase(), e);
  } finally {
    useOpenProjectStore.setState({ running: false });
  }
}

async function run(wanted: string | null): Promise<OpenProjectOutcome> {
  const scope = activeScope();
  await ensureProjectsLoaded(scope);
  const listed = store().getState();
  if (listed.collections === null) return refusedBy("projects", "", listed.indexError ?? "the project list was not read");
  const collection = wanted ?? listed.collection;
  if (!collection) return { kind: "refused", reason: NO_PROJECT_CHOSEN };
  const label = collection.toUpperCase();
  if (!listed.collections.includes(collection)) {
    return {
      kind: "refused",
      reason: `${label} is not a project in this scope. Choose another scope, or pick a project from the Sources tab's list.`,
    };
  }
  // The Sources tab shows the project being opened: its index, tree and roll-up are read.
  const s0 = store().getState();
  if (s0.collection !== collection || !s0.index) await loader().chooseCollection(scope, collection);
  const s = store().getState();
  if (s.collection !== collection || !s.index) {
    return refusedBy("project", label, s.indexError ?? "the project's index was not read");
  }
  let rollup: WireGeometryRollup | null = s.geometryRollup;
  if (!rollup) {
    try {
      rollup = await assetsApi.getGeometryRollup(scope, collection);
    } catch (e) {
      return refusedBy("geometry", label, e);
    }
    // Kept for the tab and the command's state, as the tab's own read is -- unless another
    // collection or scope was chosen meanwhile.
    const now = store().getState();
    if (now.scope === scope && now.collection === collection && rollup.collection === collection && rollup.any) {
      now.setGeometryRollup(rollup);
    }
  }

  const [grants, order] = await Promise.all([
    // A server without grants (no database) has none: the collection is the scope's own.
    readScopeGrants(scope, () => providerGrantsApi.scopeProviderGrants(scope)),
    settingsApi.getPublicSetting(OPEN_ORDER_KEY).catch(() => null),
    useProviderNamesStore.getState().load(scope),
  ]);
  const providers = collectionProviders(rollup, grants, providerName);
  const { useModelState } = getSingletonViewerStores();
  const plan = openProjectPlan(collection, providers, parseOpenOrder(order), useModelState.getState().loadedSourceNames);
  if ("reason" in plan) return { kind: "refused", reason: plan.reason };
  if (!plan.nodes.length) {
    frame();
    return { kind: "loaded", collection, provider: plan.provider, started: 0, alreadyLoaded: plan.alreadyLoaded, failed: [], cancelled: false };
  }
  return loadNodes(scope, collection, plan.provider, plan.nodes, plan.alreadyLoaded);
}

async function loadNodes(
  scope: ScopeUrl,
  collection: string,
  provider: string,
  nodes: readonly OpenProjectNode[],
  alreadyLoaded: number,
): Promise<OpenProjectOutcome> {
  const [{ assetLoadControl, assetLoadStateNow, loadKey, loadSelection, plural }, { readLoadingView }] = await Promise.all([
    import("@/components/asset_browser/assetsTab/loads"),
    import("@/utils/scene/loadingView"),
  ]);
  const s = store().getState();
  // The revision each node resolves to for the provider, as the tree's badges do (the tab's mode).
  const resolution = resolveCollection(s.index!, collection, s.mode, { carriesContent });
  const state = assetLoadStateNow();
  const failed: OpenProjectFailure[] = [];
  const controls = [];
  const nameOf = (subject: string) => store().getState().forest.nodes.get(subject)?.label || subject;
  // The job's error lists each failed node in plain words; the technical message goes to the console.
  const describeFailure = (label: string, e: unknown) => {
    const { text, detail } = plainFailure("node", label, e);
    console.warn(`[open project] ${text}\n${detail}`);
    return text;
  };
  for (const n of nodes) {
    const rev = resolution.subjects.get(n.subject)?.byProvider.get(provider);
    if (!rev?.manifest) {
      failed.push({
        node: n.subject,
        reason: `Could not load ${nameOf(n.subject)}: the server lists no published version of it. Refresh the Sources tab, then try again.`,
        detail: `no complete revision of ${n.subject} by ${provider} in the index of ${collection}`,
      });
      continue;
    }
    const badge = { weight: "solid" as const, delivery: rev.manifest.delivery, at: n.subject, revision: rev.revision, provider };
    const ref = { provider, collection, subject: n.subject, revision: rev.revision };
    const control = assetLoadControl(scope, n.subject, badge, ref, state, () => nameOf(n.subject), describeFailure);
    if (!control.loaded && !control.busy) controls.push(control);
  }
  const hadView = readLoadingView(scope, `assets:${collection}`) !== null;
  const op = beginOperation(`Loading ${plural(controls.length, "model")} · ${collection.toUpperCase()} · ${providerName(provider)}`);
  const release = op.hold();
  try {
    for (const f of failed) op.fail(f.reason);
    await loadSelection(scope, collection, controls, op);
  } catch (e) {
    op.fail(describeFailure(collection.toUpperCase(), e));
  } finally {
    release();
  }
  const cancelled = op.signal.aborted;
  const errors = store().getState().loadErrors;
  for (const c of controls) {
    const error = errors.get(loadKey(c.rowId, c.provider));
    if (error) failed.push({ node: c.rowId, ...reasonOf(plainFailure("node", nameOf(c.rowId), error)) });
  }
  if (!cancelled && !hadView) frame();
  return { kind: "loaded", collection, provider, started: controls.length, alreadyLoaded, failed, cancelled };
}

const reasonOf = (f: { text: string; detail: string }) => ({ reason: f.text, detail: f.detail });

function frame(): void {
  activeViewport()?.fitAll();
  requestRender();
}

/** The command's run: the chosen project's load, and a dialog when it could not start (no
 *  project chosen, nothing published). What it loaded and what failed are in the job toast. */
export async function runOpenProjectCommand(): Promise<OpenProjectOutcome> {
  const out = await openChosenProject();
  if (out.kind === "refused") {
    const { alertDialog } = await import("@/plugins/dialogs");
    await alertDialog({ title: "Load project models", body: out.reason });
  }
  return out;
}
