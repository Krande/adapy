import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { tableRowIndices } from "@/utils/scene/fea/feaTableRows";
import { cachedMeshPaneCells } from "@/utils/partition/meshPane";
import { decodeMeshVol, encodeMeshVol, type MeshVol } from "@/utils/partition/meshVol";
import { buildMeshSurfaceIndex, resolveFeaTarget, type ResolveContext } from "@/utils/feaSetup/resolveTargets";
import type { FeaTarget } from "@/utils/feaSetup/types";
import { setOverlayRunAppearance, resolveElementIdsForGeometry } from "@/utils/scene/fea/feaOverlayRuns";
import { indexTopo, type TopoModel } from "@/topo/model";
import { usePartitionStore } from "@/state/partition/partitionStore";

function makeUnitHexMesh(): MeshVol {
  const coords = [
    0, 0, 0, 1, 0, 0, 1, 1, 0, 0, 1, 0,
    0, 0, 1, 1, 0, 1, 1, 1, 1, 0, 1, 1,
  ];
  return decodeMeshVol(
    encodeMeshVol({
      units: "m",
      nodes: coords,
      blocks: [{ type: "hex8", cell: 1, conn: [0, 1, 2, 3, 4, 5, 6, 7] }],
    }),
  );
}

describe("Phase 1 responsiveness optimizations", () => {
  it("tableRowIndices sorts unfiltered and filtered rows accurately in-place without object wrappers", () => {
    // 5 nodes x 3 components (vector field)
    // Node 1 (row 0): [3, 4, 0] -> mag 5
    // Node 2 (row 1): [1, 0, 0] -> mag 1
    // Node 3 (row 2): [NaN, 2, 0] -> col1=0, mag=2
    // Node 4 (row 3): [-2, 0, 0] -> mag 2
    // Node 5 (row 4): [0, 0, 10] -> mag 10
    const values = new Float32Array([
      3, 4, 0,
      1, 0, 0,
      Number.NaN, 2, 0,
      -2, 0, 0,
      0, 0, 10,
    ]);

    // Natural order
    assert.deepEqual([...tableRowIndices(5, "", null, values, 3, true)], [0, 1, 2, 3, 4]);
    // Col 0 asc / desc
    assert.deepEqual([...tableRowIndices(5, "", { col: 0, dir: "asc" }, values, 3, true)], [0, 1, 2, 3, 4]);
    assert.deepEqual([...tableRowIndices(5, "", { col: 0, dir: "desc" }, values, 3, true)], [4, 3, 2, 1, 0]);
    // Component 0 asc: -2 (row 3), 0 (row 2 NaN->0, row 4), 1 (row 1), 3 (row 0) — stability preserves row 2 before row 4
    assert.deepEqual([...tableRowIndices(5, "", { col: 1, dir: "asc" }, values, 3, true)], [3, 2, 4, 1, 0]);
    // Magnitude desc: 10 (row 4), 5 (row 0), 2 (row 2 & row 3), 1 (row 1)
    assert.deepEqual([...tableRowIndices(5, "", { col: 4, dir: "desc" }, values, 3, true)], [4, 0, 2, 3, 1]);

    // Filtered subset: nodes containing "1" or "4" -> use 12 nodes, filter "1" -> nodes 1, 10, 11, 12 (rows 0, 9, 10, 11)
    const big = new Float32Array(12 * 2);
    big[0 * 2] = 50;
    big[9 * 2] = 10;
    big[10 * 2] = 30;
    big[11 * 2] = 20;
    assert.deepEqual([...tableRowIndices(12, "1", { col: 1, dir: "asc" }, big, 2, false)], [9, 11, 10, 0]);
    assert.deepEqual([...tableRowIndices(12, "1", { col: 1, dir: "desc" }, big, 2, false)], [0, 10, 11, 9]);
    assert.deepEqual([...tableRowIndices(12, "1", { col: 0, dir: "desc" }, big, 2, false)], [11, 10, 9, 0]);
  });

  it("cachedMeshPaneCells reuses cached skin cells per MeshVol instance", () => {
    const vol = makeUnitHexMesh();
    const first = cachedMeshPaneCells(vol);
    const second = cachedMeshPaneCells(vol);
    assert.equal(first, second);
    assert.equal(first.length, 1);

    const other = makeUnitHexMesh();
    const third = cachedMeshPaneCells(other);
    assert.notEqual(first, third);
  });

  it("resolveFeaTarget caches results per (ResolveContext, FeaTarget) pair while staying pure across contexts", () => {
    const vol = makeUnitHexMesh();
    const mesh = buildMeshSurfaceIndex(vol);
    const ctx1: ResolveContext = { mesh, partitionTopo: null, adjustedTopo: null };
    const ctx2: ResolveContext = { mesh: null, partitionTopo: null, adjustedTopo: null };
    const target: FeaTarget = { kind: "mesh-node", nodeIds: [0, 3, 1] };

    const r1 = resolveFeaTarget(target, ctx1);
    const r2 = resolveFeaTarget(target, ctx1);
    assert.equal(r1, r2);
    assert.deepEqual(r1.nodeIds, [0, 1, 3]);

    const r3 = resolveFeaTarget(target, ctx2);
    assert.notEqual(r1, r3);
    assert.deepEqual(r3.nodeIds, []);
  });

  it("setOverlayRunAppearance returns false for unmounted id and resolveElementIdsForGeometry caches plate lookup", () => {
    assert.equal(setOverlayRunAppearance("non-existent-overlay", { visible: false, opacity: 0.5 }), false);

    const vol = makeUnitHexMesh();
    const model: TopoModel = {
      schema: "ada.topo@1",
      owner: "perf-test",
      build: "1",
      units: "m",
      origin: "topo-glb",
      cells: [
        {
          id: 1,
          name: "cell:1",
          positions: new Float32Array(0),
          faceRanges: [],
          centroid: [0.5, 0.5, 0.5],
          point: [0.5, 0.5, 0.5],
          volume: 1,
          attrs: { sources: ["WebPlate"] },
        },
      ],
      faces: [],
      edges: [],
      vertices: [],
    };
    const index = indexTopo(model);
    const prev = usePartitionStore.getState();
    usePartitionStore.setState({ meshVol: vol, index });
    try {
      const a = resolveElementIdsForGeometry(["webplate"]);
      const b = resolveElementIdsForGeometry(["WebPlate"]);
      assert.deepEqual(a.elemIds, [1]);
      assert.deepEqual(b.elemIds, [1]);
    } finally {
      usePartitionStore.setState({ meshVol: prev.meshVol, index: prev.index });
    }
  });
});
