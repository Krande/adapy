// "Create mesh" (`createMesh.ts`, the Hex mesh pane): a run opened from a selection is asked for again
// with a mesh, and the meshed run takes its place, unless there is work on it or another run is open.

import assert from "node:assert/strict";
import { afterEach, beforeEach, test } from "node:test";

const dom = await import("../fixtures/miniDom");
await import("../fixtures/panelRealm");

const React = (await import("react")).default;

const { femPartitionApi } = await import("@/services/api/femPartition");
const { conversionApi } = await import("@/services/api/conversion");
const { filesApi } = await import("@/services/api/files");
const { usePartitionStore } = await import("@/state/partition/partitionStore");
const { rememberSelectionRun, setMeshRequest, useSelectionRunStore } = await import("@/state/partition/selectionRunStore");
const { createMesh, openMeshedRun } = await import("@/utils/feaSetup/createMesh");
const { runFile } = await import("@/components/partition/meshQualityClient");
const { default: CreateMesh } = await import("@/components/partition/CreateMesh");
const { createRoot } = await import("react-dom/client");
const { act } = await import("react");

const KEY = "runs/p/partition.json";
const RUN = { scope: "user:me", body: { source_key: "models/deck.step", tag: "selection" }, label: "deck" };

let asked: { scope: string; body: Record<string, unknown> }[] = [];
let opened: { key: string; meshVol: unknown }[] = [];
let files: Record<string, ArrayBuffer>;
const request = () => useSelectionRunStore.getState().meshes[KEY];

beforeEach(() => {
  asked = [];
  opened = [];
  files = { "runs/m/topo.glb": new ArrayBuffer(4), "runs/m/mesh.vol.bin": new ArrayBuffer(8) };
  useSelectionRunStore.setState({ runs: {}, meshes: {} });
  rememberSelectionRun(KEY, RUN);
  usePartitionStore.setState({
    key: KEY,
    dirty: false,
    error: null,
    notes: new Map(),
    open: ((i: { key: string; meshVol: unknown }) => (opened.push(i), usePartitionStore.setState({ key: i.key }))) as never,
  });
  conversionApi.convertStatus = async () => assert.fail("a cached run has no job");
  filesApi.getBlob = (async (_scope: string, key: string) => files[key] ?? Promise.reject(new Error(`404 ${key}`))) as never;
  femPartitionApi.partitionFromSelection = (async (scope: string, body: Record<string, unknown>) => {
    asked.push({ scope, body });
    return { job_id: null, derived_key: "d", run_prefix: "runs/m", specs_key: "s", cached: true };
  }) as never;
});

test("the same request goes out with a mesh, and the meshed run is opened as a whole", async () => {
  await createMesh(KEY);
  assert.deepEqual(asked, [{ scope: RUN.scope, body: { ...RUN.body, mesh: true } }]);
  assert.equal(opened.length, 1);
  assert.equal(opened[0].key, "runs/m/partition.json");
  assert.ok(opened[0].meshVol);
  assert.equal(request(), undefined);
  assert.deepEqual(useSelectionRunStore.getState().runs["runs/m/partition.json"], RUN, "its mesh quality can be read");
});

test("the job's stage and progress are shown, and a second click asks for nothing more", async () => {
  femPartitionApi.partitionFromSelection = (async () => {
    asked.push({ scope: "", body: {} });
    return { job_id: "j1", derived_key: "d", run_prefix: "runs/m", specs_key: "s", cached: false };
  }) as never;
  let polls = 0;
  conversionApi.convertStatus = (async () => (++polls === 1 ? { status: "running", stage: "partition + mesh", progress: 0.4, error: null } : { status: "error", stage: "", progress: 1, error: "no hexes" })) as never;
  // The job toast polls on its own.
  const realFetch = globalThis.fetch;
  globalThis.fetch = (async () => new Response(JSON.stringify({ status: "error", stage: "", progress: 1, error: "no hexes" }), { status: 200, headers: { "Content-Type": "application/json" } })) as never;
  try {
    const done = createMesh(KEY);
    await new Promise((r) => setTimeout(r, 20));
    assert.deepEqual(request(), { stage: "partition + mesh", progress: 0.4, error: null, ready: null });
    await createMesh(KEY);
    await done;
  } finally {
    globalThis.fetch = realFetch;
  }
  assert.equal(asked.length, 1);
  assert.equal(request()?.error, "no hexes");
  assert.equal(opened.length, 0, "the partition stays");
});

test("edits and notes on the partition are not replaced unasked", async () => {
  usePartitionStore.setState({ dirty: true });
  await createMesh(KEY);
  assert.equal(opened.length, 0);
  assert.equal(request()?.ready, "runs/m");
  await openMeshedRun(KEY);
  assert.equal(opened.length, 1);
});

test("another run opened meanwhile stays, and the mesh waits for the first", async () => {
  usePartitionStore.setState({ key: "runs/other/partition.json" });
  await createMesh(KEY);
  assert.equal(opened.length, 0);
  assert.equal(request()?.ready, "runs/m");
});

test("a run that comes back without a mesh says so", async () => {
  delete files["runs/m/mesh.vol.bin"];
  await createMesh(KEY);
  assert.equal(opened.length, 0);
  assert.match(request()?.error ?? "", /without a mesh/);
});

test("the quality check reads a selection run's files from its scope", async () => {
  rememberSelectionRun("runs/m/partition.json", RUN);
  assert.equal((await runFile("runs/m/partition.json", "mesh.vol.bin"))?.byteLength, 8);
  assert.equal(await runFile("runs/m/partition.json", "absent.bin"), null);
});

type MiniNode = import("../fixtures/miniDom").MiniNode;
let root: ReturnType<typeof createRoot> | null = null;
const draw = async () => {
  const host = dom.miniDocument.createElement("div");
  dom.miniDocument.body.appendChild(host);
  root = createRoot(host as never);
  await act(async () => root!.render(React.createElement(CreateMesh)));
};
afterEach(async () => {
  await act(async () => root?.unmount());
  root = null;
});
const propsOf = (n: MiniNode) => (n as unknown as Record<string, unknown>)[Object.keys(n).find((k) => k.startsWith("__reactProps$"))!] as Record<string, unknown>;
/** The drawn element with this test id: its text and React props. */
function at(id: string, n: MiniNode = dom.miniDocument.body): { textContent: string; disabled?: boolean; title?: string } | null {
  for (const c of n.childNodes) {
    if (Object.keys(c).some((k) => k.startsWith("__reactProps$")) && propsOf(c)?.["data-testid"] === id) return { ...propsOf(c), textContent: c.textContent ?? "" };
    const f = at(id, c);
    if (f) return f;
  }
  return null;
}

test("the button: offered for a selection's run, disabled with the reason for any other", async () => {
  await draw();
  assert.equal(at("mesh-create")?.textContent, "Create mesh");
  assert.equal(at("mesh-create")?.disabled, false);
  await act(async () => usePartitionStore.setState({ key: "feed:r1" }));
  assert.equal(at("mesh-create")?.disabled, true);
  assert.match(at("mesh-create")?.title ?? "", /Open in FEA Studio/);
});

test("the button's place shows the progress, the failure, and the mesh that waits", async () => {
  await act(async () => setMeshRequest(KEY, { stage: "partition + mesh", progress: 0.4, error: null, ready: null }));
  await draw();
  assert.match(at("mesh-progress")?.textContent ?? "", /partition \+ mesh 40%/);
  assert.equal(at("mesh-create"), null);
  await act(async () => setMeshRequest(KEY, { stage: "", progress: null, error: "no hexes", ready: null }));
  assert.equal(at("mesh-error")?.textContent, "no hexes");
  assert.equal(at("mesh-create")?.textContent, "Try again");
  await act(async () => setMeshRequest(KEY, { stage: "Done", progress: 1, error: null, ready: "runs/m" }));
  assert.equal(at("mesh-show")?.textContent, "Show mesh");
});