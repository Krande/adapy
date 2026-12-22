// "Open in FEA Studio" from the click to the open run (`openSelectionInFeaStudio.ts`): FEM > Partition
// is switched to at once and shows the selection being opened; the server is faked.

import assert from "node:assert/strict";
import { afterEach, beforeEach, test } from "node:test";

await import("../fixtures/panelRealm");

const { runtime } = await import("@/runtime/config");
const { Mode } = await import("@/layout/modes");
const { activeShellMode, setShellMode, setShellModes } = await import("@/layout/shellModes");
const { femPartitionApi } = await import("@/services/api/femPartition");
const { conversionApi } = await import("@/services/api/conversion");
const { clashCheckApi } = await import("@/services/api/clashCheck");
const { filesApi } = await import("@/services/api/files");
const { usePartitionStore } = await import("@/state/partition/partitionStore");
const { useTreeViewStore } = await import("@/state/treeViewStore");
const { endSelectionOpen, useSelectionOpenStore } = await import("@/state/partition/selectionOpenStore");
const { openSelectionInFeaStudio } = await import("@/utils/feaSetup/openSelectionInFeaStudio");

type Row = import("@/components/tree_view/CustomNode").TreeNodeData;
const plate = (id: string): Row => ({ id, name: `pl${id}`, children: [], model_key: "m2", rangeId: id, node_name: "node0" });
const rows = [plate("1"), plate("2")];
const root: Row = { id: "r", name: "deck", children: [...rows, plate("3")], model_key: "m2", rangeId: "0", source_name: "models/deck.step", top_name: "deck" };
const tree: Row = { id: "__roots__", name: "", children: [root] };

const opening = () => useSelectionOpenStore.getState().opening;
const settle = () => new Promise((r) => setTimeout(r, 5));
/** The run's files are held until `release()`. */
let release = () => {};
let opened: string[] = [];

beforeEach(() => {
  const o = opening();
  if (o) endSelectionOpen(o.token);
  (runtime as { isRestMode: () => boolean }).isRestMode = () => true;
  setShellModes([{ id: Mode.TopologyOutput, label: "Output", order: 1 }, { id: Mode.FemPartition, label: "Partition", order: 2 }], Mode.TopologyOutput);
  useTreeViewStore.setState({ treeData: tree } as never);
  clashCheckApi.listGeometryProviders = async () => [];
  conversionApi.convertStatus = async () => assert.fail("a cached run has no job");
  const held = new Promise<void>((r) => (release = r));
  filesApi.getBlob = (async (_scope: string, key: string) => {
    await held;
    return key.endsWith("topo.glb") ? new ArrayBuffer(4) : null;
  }) as never;
  opened = [];
  usePartitionStore.setState({ key: null, error: null, open: ((i: { key: string }) => (opened.push(i.key), usePartitionStore.setState({ key: i.key }))) as never });
  let n = 0;
  femPartitionApi.partitionFromSelection = (async () => ({ job_id: null, derived_key: "d", run_prefix: `runs/${++n}`, specs_key: "s", cached: true })) as never;
});

// A failed assertion must not leave a request waiting for its files.
afterEach(() => release());

test("the mode is switched to before the run is there, with the selection shown as opening", async () => {
  const done = openSelectionInFeaStudio(rows);
  await settle();
  assert.equal(activeShellMode(), Mode.FemPartition);
  assert.equal(opening()?.count, 2);
  assert.deepEqual(opened, []);
  release();
  await done;
  assert.deepEqual(opened, ["runs/1/partition.json"]);
  assert.equal(opening(), null);
});

test("leaving the mode while it loads is respected, and the run is open on return", async () => {
  const done = openSelectionInFeaStudio(rows);
  await settle();
  setShellMode(Mode.TopologyOutput);
  release();
  await done;
  assert.equal(activeShellMode(), Mode.TopologyOutput);
  assert.equal(opened.length, 1);
});

test("a newer selection keeps the older run from opening", async () => {
  const first = openSelectionInFeaStudio(rows);
  await settle();
  const second = openSelectionInFeaStudio([rows[0]]);
  await settle();
  release();
  await Promise.all([first, second]);
  assert.deepEqual(opened, ["runs/2/partition.json"]);
});

test("given up, the run is not opened; asked for again, it is", async () => {
  const first = openSelectionInFeaStudio(rows);
  await settle();
  endSelectionOpen(opening()?.token ?? -1);
  const again = openSelectionInFeaStudio(rows);
  await settle();
  assert.equal(opening()?.count, 2, "shown as opening again");
  release();
  await Promise.all([first, again]);
  assert.deepEqual(opened, ["runs/2/partition.json"]);
});

test("a second click on the same selection joins the first", async () => {
  const first = openSelectionInFeaStudio(rows);
  await settle();
  const second = openSelectionInFeaStudio(rows);
  release();
  await Promise.all([first, second]);
  assert.deepEqual(opened, ["runs/1/partition.json"]);
});
test("a failure is said in the partition mode", async () => {
  femPartitionApi.partitionFromSelection = (async () => {
    throw new Error("no solid bodies");
  }) as never;
  await openSelectionInFeaStudio(rows);
  assert.equal(activeShellMode(), Mode.FemPartition);
  assert.equal(opening()?.error, "no solid bodies");
});

test("what cannot be partitioned leaves the mode alone", async () => {
  (runtime as { isRestMode: () => boolean }).isRestMode = () => false;
  await openSelectionInFeaStudio(rows);
  assert.equal(activeShellMode(), Mode.TopologyOutput);
  assert.equal(opening(), null);
});
