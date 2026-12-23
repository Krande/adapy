// "Load project models" and what is known of the chosen collection's geometry: disabled, with the
// refusal's own words, once its roll-up is held and leaves nothing the scope may load.

import assert from "node:assert/strict";
import { beforeEach, test } from "node:test";

const dom = await import("../fixtures/miniDom");
await import("../fixtures/panelRealm");

const React = (await import("react")).default;
const { act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { runtime } = await import("@/runtime/config");
const { noGeometryShort, noGeometryYet, openProjectPlan, collectionProviders } = await import("@/assets/openProject");
const C = await import("@/layout/commands");
const { CommandButton } = await import("@/layout/CommandButton");
const { CORE_COMMAND_IDS: ID } = await import("@/layout/coreCommandIds");
const { registerCoreCommands } = await import("@/layout/coreCommands");
const { useAssetBrowserStore } = await import("@/state/assetBrowserStore");
const { useModelState } = await import("@/state/modelState");
const { useOpenProjectStore } = await import("@/state/openProjectStore");
const { readScopeGrants, useScopeGrantsStore } = await import("@/state/scopeGrantsStore");
const { useScopeStore } = await import("@/state/scopeStore");
const { ensureProjectsLoaded, openProject } = await import("@/utils/scene/openProject");
const { loaderFor } = await import("@/state/assetBrowserLoader");
const { assetsApi } = await import("@/services/api/assets");
const { sourceNodesApi } = await import("@/services/api/sourceNodes");

runtime.isRestMode = () => true;

const SCOPE = "project:p1";
const rollup = (top: Record<string, string[]>, collection = "c1") => {
  const section = (t: string[]) => ({ here: t, below: [], unplaced: [], top: t });
  return {
    schema: "ada.assets/geometry@1",
    collection,
    index_token: "t",
    providers: Object.fromEntries(Object.entries(top).map(([p, t]) => [p, section(t)])),
    any: section(Object.values(top).flat()),
  };
};
const store = () => useAssetBrowserStore.getState();
const reason = () => C.getCommand(ID.openProject)!.disabledReason!();

beforeEach(() => {
  C.resetCommands();
  registerCoreCommands();
  useScopeStore.setState({ current: { kind: "project", id: "p1", name: "P1" } });
  useScopeGrantsStore.setState({ byScope: {} });
  useOpenProjectStore.setState({ running: false });
  store().resetForScope(SCOPE);
  store().setCollections(["c1", "c2"]);
  store().setCollection("c1");
});

test("a collection with a tree and no geometry disables the command, in the refusal's words", () => {
  for (const r of [rollup({}), rollup({ "prov-a": [] })]) {
    store().setGeometryRollup(r);
    assert.equal(reason(), noGeometryShort("c1"));
    const plan = openProjectPlan("c1", collectionProviders(r, []), []);
    assert.ok("reason" in plan);
    assert.equal(plan.reason, noGeometryYet("c1"));
    assert.ok(plan.reason.startsWith(reason()!));
  }
  assert.equal(C.runCommand(ID.openProject), false);
});

test("geometry only from a provider not granted in the scope counts as none", async () => {
  const r = rollup({ "prov-a": ["s1"] });
  store().setGeometryRollup(r);
  assert.equal(reason(), null, "grants not read: nothing is claimed");
  const grants = [{ provider: "prov-b", collection: "c1", geometry: true }];
  await readScopeGrants(SCOPE, async () => grants);
  assert.equal(reason(), noGeometryShort("c1"));
  assert.ok("reason" in openProjectPlan("c1", collectionProviders(r, grants), []));
  // A failed read forgets what was kept.
  await readScopeGrants(SCOPE, async () => {
    throw new Error("503");
  });
  assert.equal(reason(), null);
});

test("a roll-up not read, failed, or another's leaves the command enabled", () => {
  assert.equal(reason(), null, "not read, or failed: the store holds null for both");
  store().setGeometryRollup(rollup({}, "c2"));
  assert.equal(reason(), null, "another collection's");
  store().setGeometryRollup(rollup({}));
  assert.ok(reason());
  store().setCollection("c2");
  assert.equal(reason(), null, "choosing another collection drops the roll-up");
  store().setGeometryRollup(rollup({}, "c2"));
  useScopeStore.setState({ current: { kind: "shared", id: null, name: "Shared" } });
  assert.equal(reason(), null, "the tab still holds the previous scope's state");
});

test("the last grants read started is the one kept", async () => {
  let finish!: (g: never[]) => void;
  const slow = readScopeGrants(SCOPE, () => new Promise((r) => (finish = r)));
  const newer = [{ provider: "prov-b", collection: null, geometry: true }];
  await readScopeGrants(SCOPE, async () => newer);
  finish([]);
  await slow;
  assert.deepEqual(useScopeGrantsStore.getState().byScope[SCOPE], newer);
});

test("no collection chosen and a running load keep their reasons; everything loaded is not disabled", () => {
  store().setGeometryRollup(rollup({ "prov-a": ["s1"] }));
  const before = useModelState.getState().loadedSourceNames;
  useModelState.setState({ loadedSourceNames: new Set(["assets:prov-a/c1/s1@r1"]) });
  assert.equal(reason(), null);
  useModelState.setState({ loadedSourceNames: before });
  store().setCollection(null);
  assert.equal(reason(), "Choose a project in the Sources tab first");
  useOpenProjectStore.setState({ running: true });
  assert.equal(reason(), "A project's models are loading");
});

test("the button turns on by itself when geometry, or a grant for it, arrives", async () => {
  const button = () => dom.miniDocument.querySelectorAll(`[data-command="${ID.openProject}"]`)[0];
  const disabled = () => button()?.getAttribute("disabled") !== null;
  const root = createRoot(dom.container() as unknown as Element);
  store().setGeometryRollup(rollup({}));
  try {
    await act(async () => root.render(React.createElement(CommandButton, { id: ID.openProject })));
    assert.ok(disabled());
    assert.ok(button()!.getAttribute("title")!.includes(noGeometryShort("c1")));
    await act(async () => store().setGeometryRollup(rollup({ "prov-a": ["s1"] })));
    assert.ok(!disabled(), "geometry published");
    await act(async () => useScopeGrantsStore.setState({ byScope: { [SCOPE]: [{ provider: "prov-b", collection: null, geometry: true }] } }));
    assert.ok(disabled(), "not granted");
    await act(async () => useScopeGrantsStore.setState({ byScope: { [SCOPE]: [{ provider: "prov-a", collection: null, geometry: true }] } }));
    assert.ok(!disabled(), "granted");
  } finally {
    await act(async () => root.unmount());
  }
});

/** The server as the Sources tab's loader reads it: `c1` has geometry, `c2` a published tree and no
 *  provider with geometry, `c3` neither. */
async function withServer(run: () => Promise<void>): Promise<void> {
  const REV = "20260101T000000Z";
  const none = { here: [], below: [], unplaced: [], top: [] };
  const rollups: Record<string, unknown> = {
    c1: { ...rollup({ "prov-a": ["s1"] }, "c1"), stats: { documents: 1, rows: 2 } },
    c2: { schema: "ada.assets/geometry@1", collection: "c2", index_token: "t", mode: "latest", providers: {}, any: none, stats: { documents: 1, rows: 2 } },
    c3: { schema: "ada.assets/geometry@1", collection: "c3", index_token: "t", mode: "latest", providers: {}, any: none, stats: { documents: 0, rows: 0 } },
  };
  const index = (c: string) => ({
    collections: {
      [c]: [
        {
          subject: c,
          revisions: [
            { revision: REV, files: ["asset.json", "hierarchy.json"], manifest: { provider: "prov-a", node: null, delivery: "none", produced_at: REV } },
          ],
        },
      ],
    },
    malformed: [],
  });
  const tree = (c: string) => ({
    schema: "ada.assets/hierarchy@1",
    provider: "prov-a",
    collection: c,
    root: null,
    produced_at: REV,
    depth: 2,
    cols: ["id", "parent", "label", "kind", "leaf", "delivery"],
    rows: [
      ["top", null, "Top", "GROUP", 0, ""],
      ["s1", "top", "Part 1", "PART", 1, ""],
    ],
  });
  const answer = (raw: string): unknown => {
    const url = new URL(raw, "http://viewer.test");
    const path = decodeURIComponent(url.pathname);
    const last = path.slice(path.lastIndexOf("/") + 1);
    if (path.endsWith("/assets/collections")) return { collections: ["c2", "c1", "c3"] };
    if (path.endsWith("/assets/index")) return index(url.searchParams.get("collection") ?? "c1");
    if (path.includes("/assets/geometry/")) return rollups[last];
    if (path.includes("/assets/tree/")) return tree(last);
    if (path.endsWith("/provider-grants")) return { grants: [] };
    if (path.endsWith("/assets/providers")) return { providers: [], provider_labels: {} };
    if (path.includes("/settings/")) return { key: last, value: null };
    return undefined;
  };
  const real = globalThis.fetch;
  globalThis.fetch = (async (input: unknown) => {
    const body = answer(String(input));
    return new Response(JSON.stringify(body ?? { detail: "not found" }), {
      status: body === undefined ? 404 : 200,
      headers: { "Content-Type": "application/json" },
    });
  }) as typeof fetch;
  try {
    await run();
  } finally {
    globalThis.fetch = real;
  }
}

test("a collection with only a tree, read by the Sources tab's loader: listed, browsable, and not loadable", async () => {
  await withServer(async () => {
    store().resetForScope(SCOPE);
    await ensureProjectsLoaded(SCOPE);
    assert.deepEqual(store().collections, ["c1", "c2"], "the one with neither tree nor geometry is left out");
    assert.equal(store().collection, "c1");
    assert.equal(reason(), null, "c1 has geometry");

    const out = await openProject("c2");
    assert.deepEqual(out, { kind: "refused", reason: noGeometryYet("c2") });
    assert.match(noGeometryYet("c2"), /tree can still be browsed/);
    assert.equal(store().collection, "c2", "chosen in the Sources tab");
    assert.deepEqual([...store().forest.nodes.keys()].sort(), ["s1", "top"], "its tree is held");
    assert.equal(reason(), noGeometryShort("c2"));
    assert.equal(C.runCommand(ID.openProject), false);

    const absent = await openProject("c3");
    assert.ok(absent.kind === "refused" && /is not a project in this scope/.test(absent.reason));
  });
});

test("choosing a tree-only collection in the picker disables the command before it is ever run", async () => {
  await withServer(async () => {
    store().resetForScope(SCOPE);
    await ensureProjectsLoaded(SCOPE);
    await loaderFor(useAssetBrowserStore, assetsApi, sourceNodesApi).chooseCollection(SCOPE, "c2");
    assert.equal(store().forest.nodes.size, 2);
    assert.equal(reason(), noGeometryShort("c2"));
  });
});
