// The mesh-quality inspector, mounted for real (react-dom/client over fixtures/miniDom) with a
// stand-in module, file source and view: it reads the run's mesh.vol.bin, shows the counts, the
// worst elements and the crack check, colours the view, zooms to a picked row, says plainly when the
// run has no volume mesh, and refuses to run where the execution policy routes fem_quality away from
// the browser's native module. Synthetic boxes only.
import assert from "node:assert/strict";
import { afterEach, test } from "node:test";

const dom = await import("../fixtures/miniDom");
await import("../fixtures/panelRealm");

const React = (await import("react")).default;
const { act } = await import("react");
const { createRoot } = await import("react-dom/client");
const client = await import("@/components/partition/meshQualityClient");
const Inspector = (await import("@/components/partition/MeshQualityInspector")).default;
const { meshQualityInspector } = await import("@/components/partition/qualitySeam");
const { usePartitionStore } = await import("@/state/partition/partitionStore");
const { useExecutionPolicyStore } = await import("@/state/executionPolicyStore");
const model = await import("@/services/compute/executionPolicyModel");
const { encodeMeshVol } = await import("@/utils/partition/meshVol");
const { boxSoup, cellsGlb, TWO_CELLS } = await import("./synthetic");
type MeshqEngine = import("@/utils/partition/meshQuality").MeshqEngine;
type MiniNode = import("../fixtures/miniDom").MiniNode;

/** Two hexes along x with unshared interface nodes (a crack), cells 0 and 1; SJ 0.9 and -0.3. */
function crackedRow(): Uint8Array {
  const nodes: number[] = [];
  const conn: number[][] = [];
  for (let i = 0; i < 2; i++) {
    const b = nodes.length / 3;
    for (const [x, y, z] of [[i, 0, 0], [i + 1, 0, 0], [i + 1, 1, 0], [i, 1, 0], [i, 0, 1], [i + 1, 0, 1], [i + 1, 1, 1], [i, 1, 1]]) nodes.push(x, y, z);
    conn.push([0, 1, 2, 3, 4, 5, 6, 7].map((k) => b + k));
  }
  return encodeMeshVol({ nodes, blocks: conn.map((c, i) => ({ type: "hex8" as const, cell: i, conn: c })) });
}

const engine: MeshqEngine = {
  elementTypes: () => ["hex8"],
  meshQuality: (_n, conn) => {
    const first = conn[0] === 0;
    const sj = Float64Array.of(first ? 0.9 : -0.3);
    return { sj, ar: Float64Array.of(first ? 1.2 : 4), inverted: Uint8Array.of(first ? 0 : 1) };
  },
};

const overlays: (readonly unknown[] | null)[] = [];
const framed: number[][][] = [];
client.setQualityView({
  setQualityOverlay: (m) => void overlays.push(m),
  setQualityHighlight: () => {},
  qualityRay: () => null,
  hookQualityPresses: () => () => {},
  frameQualityBox: (lo, hi) => void framed.push([[...lo], [...hi]]),
});
client.setMeshQualityBackend(() => client.inProcessBackend(engine));

function openRun(report: Record<string, unknown> | null = null) {
  usePartitionStore.getState().open({
    key: "feed:r1",
    glb: cellsGlb(TWO_CELLS.map((b, i) => ({ name: `j/${i}/sweep`, positions: boxSoup(b) }))),
    feed: { runId: "r1", report: report as never },
  });
}

const settle = () => act(async () => void (await new Promise((r) => setTimeout(r, 30))));
let host: MiniNode | null = null;
const text = () => host?.textContent ?? "";
function find(pred: (n: MiniNode) => boolean, n: MiniNode = dom.miniDocument.body): MiniNode | null {
  for (const c of n.childNodes) {
    if (pred(c)) return c;
    const f = find(pred, c);
    if (f) return f;
  }
  return null;
}
function click(n: MiniNode) {
  const el = n as unknown as Record<string, unknown>;
  const key = Object.keys(el).find((k) => k.startsWith("__reactProps$"))!;
  act(() => (el[key] as { onClick: (e: unknown) => void }).onClick({ shiftKey: false, ctrlKey: false }));
}

let root: ReturnType<typeof createRoot> | null = null;
async function mount() {
  const el = dom.container();
  host = el;
  root = createRoot(el as unknown as Element);
  await act(async () => root!.render(React.createElement(Inspector, { owner: "o", onPickCell: () => {} })));
  await settle();
}

afterEach(async () => {
  await act(async () => root?.unmount());
  root = null;
  host = null;
  client.setMeshVolSource(null);
  overlays.length = 0;
  framed.length = 0;
  useExecutionPolicyStore.setState({ policy: model.defaultExecutionPolicy() });
});

test("registers itself in the Quality tab's seam", () => {
  assert.equal(meshQualityInspector(), Inspector);
});

test("measures the run's volume mesh: counts, worst elements, the crack, the view coloured", async () => {
  client.setMeshVolSource(async (run, name) => (run === "r1" && name === "mesh.vol.bin" ? crackedRow().slice().buffer : null));
  openRun({ mesh_interfaces: [{ cells: [0, 1], face: 3, status: "crack", free_faces: 2 }] });
  await mount();
  assert.match(text(), /2 elements · 16 nodes · 2 cells meshed/);
  // Worst by SJ first: the inverted element of cell 1.
  const worstRow = find((n) => n.nodeName === "TR" && /^E1C1hex8/.test(n.textContent ?? ""));
  assert.ok(worstRow, text());
  assert.match(text(), /1 failing/);
  assert.match(text(), /The run's report \(mesh_interfaces\): 1 of 1 flagged/);
  assert.match(text(), /C0\/C1 F3: crack \(2\)/);
  // The client's own check: the two cells' interface faces have no partner.
  assert.match(text(), /Crack check[^]*F\d+: 2/);
  // Coloured: the skin by SJ bin, the pane's own objects faded.
  assert.ok(overlays.some((m) => Array.isArray(m) && m.length > 0));

  click(worstRow!);
  await settle();
  assert.match(text(), /E1 · hex8 · cell C1 · SJ -0\.3 · AR 4 · inverted/);
  assert.deepEqual(framed.at(-1), [[1, 0, 0], [2, 1, 1]]);
});

test("says when the run has no volume mesh", async () => {
  client.setMeshVolSource(async () => null);
  openRun();
  await mount();
  assert.match(text(), /No mesh\.vol\.bin in this run/);
});

test("does not run where the policy sends fem_quality away from the native module", async () => {
  client.setMeshVolSource(async () => crackedRow().slice().buffer);
  useExecutionPolicyStore.setState({ policy: { ...model.defaultExecutionPolicy(), core_job: { "*": ["pyodide", "worker"], fem_quality: ["worker"] } } });
  openRun();
  await mount();
  assert.match(text(), /only the browser's native module \(adacpp_meshq\) computes mesh quality/);
});
