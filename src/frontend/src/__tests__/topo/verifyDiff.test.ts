// Unit tests for Partition mode "Verify": volume-diff engine, exterior mesh face extraction,
// overlapping input body union, filled-in / missing detection, all 5 visualization modes, and
// Zustand verify store integration. Synthetic boxes & hex8 meshes only.

import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { decodeMeshVol, encodeMeshVol, type MeshVol } from "@/utils/partition/meshVol";
import {
  buildVerifyLayers,
  computeVerifyDiff,
  extractMeshExteriorSoup,
  signedSoupVolume,
  subdivideSoup,
  TriangleBvh,
  VERIFY_MAG_BINS,
  VERIFY_SIGNED_BINS,
  verifyLegendLabels,
  type VerifyViewOptions,
  type VerifyVisMode,
} from "@/utils/partition/verifyDiff";
import { usePartitionPanelStore } from "@/state/partition/partitionPanelStore";
import { usePartitionStore } from "@/state/partition/partitionStore";
import { useVerifyStore } from "@/state/partition/verifyStore";

import { boxSoup, cellsGlb } from "./synthetic";

/** Build a MeshVol consisting of 1 or more axis-aligned hex8 bricks sharing coincident nodes. */
function hexGridVol(bricks: readonly { box: readonly [number, number, number, number, number, number]; cell: number }[]): MeshVol {
  const nodeMap = new Map<string, number>();
  const nodes: number[] = [];
  const addNode = (x: number, y: number, z: number): number => {
    const k = `${x.toFixed(9)},${y.toFixed(9)},${z.toFixed(9)}`;
    const existing = nodeMap.get(k);
    if (existing !== undefined) return existing;
    const idx = nodes.length / 3;
    nodes.push(x, y, z);
    nodeMap.set(k, idx);
    return idx;
  };
  const byCell = new Map<number, number[]>();
  for (const { box: [x0, y0, z0, x1, y1, z1], cell } of bricks) {
    const conn = [
      addNode(x0, y0, z0),
      addNode(x1, y0, z0),
      addNode(x1, y1, z0),
      addNode(x0, y1, z0),
      addNode(x0, y0, z1),
      addNode(x1, y0, z1),
      addNode(x1, y1, z1),
      addNode(x0, y1, z1),
    ];
    (byCell.get(cell) ?? byCell.set(cell, []).get(cell)!).push(...conn);
  }
  const bytes = encodeMeshVol({
    nodes,
    blocks: [...byCell.entries()].map(([cell, conn]) => ({ type: "hex8" as const, cell, conn })),
  });
  return decodeMeshVol(bytes);
}

const DEFAULT_OPTS: VerifyViewOptions = {
  mode: "filled-missing",
  tolMm: 1.0,
  maxScaleMm: null,
  showFilled: true,
  showMissing: true,
  showGhost: true,
};

describe("extractMeshExteriorSoup", () => {
  it("strips internal faces shared between adjacent hex8 cells across different blocks", () => {
    // Two adjacent unit cubes: [0..1] and [1..2] in separate cells (0 and 1).
    // Individually: 6 + 6 = 12 quad faces (24 tris).
    // Globally: 2 shared faces cancel out -> 10 outer quad faces = 20 triangles.
    const vol = hexGridVol([
      { box: [0, 0, 0, 1, 1, 1], cell: 0 },
      { box: [1, 0, 0, 2, 1, 1], cell: 1 },
    ]);
    const soup = extractMeshExteriorSoup(vol);
    assert.equal(soup.length / 9, 20, "shared inter-cell face must be stripped");
    assert.ok(Math.abs(signedSoupVolume(soup) - 2.0) < 1e-6, "exterior soup enclosed volume must equal 2.0");
  });
});

describe("TriangleBvh & subdivideSoup", () => {
  it("computes exact point-to-triangle distance and ray intervals", () => {
    const soup = boxSoup([0, 0, 0, 1, 1, 1]);
    const bvh = new TriangleBvh(soup);
    assert.ok(Math.abs(bvh.closestDistance(0.5, 0.5, 0.5) - 0.5) < 1e-6);
    assert.ok(Math.abs(bvh.closestDistance(2.0, 0.5, 0.5) - 1.0) < 1e-6);
    assert.ok(bvh.closestDistance(0.0, 0.5, 0.5) < 1e-6);
    const hits = bvh.rayIntervals([0.37, 0.61, -1], [0, 0, 1]);
    assert.equal(hits.length, 2);
    assert.ok(Math.abs(hits[0] - 1.0) < 1e-6);
    assert.ok(Math.abs(hits[1] - 2.0) < 1e-6);
  });

  it("subdivides large triangles without exceeding maxTris", () => {
    const soup = boxSoup([0, 0, 0, 2, 2, 2]);
    const sub = subdivideSoup(soup, 0.5, 500);
    assert.ok(sub.positions.length / 9 > 12);
    assert.ok(sub.positions.length / 9 <= 500);
    assert.ok(Math.abs(signedSoupVolume(sub.positions) - 8.0) < 1e-5);
  });
});

describe("computeVerifyDiff", () => {
  it("reports near-zero diff for an identical box input and hex8 mesh", () => {
    const orig = boxSoup([0, 0, 0, 1, 1, 1]);
    const vol = hexGridVol([{ box: [0, 0, 0, 1, 1, 1], cell: 0 }]);
    const meshPositions = extractMeshExteriorSoup(vol);

    const diff = computeVerifyDiff({
      origBodies: [{ name: "plate_A", positions: orig }],
      meshPositions,
      gridRes: 64,
      maxSubdivTris: 2000,
    });

    assert.ok(Math.abs(diff.originalBodiesVolume - 1.0) < 1e-5);
    assert.ok(Math.abs(diff.originalUnionVolume - 1.0) < 1e-3);
    assert.ok(Math.abs(diff.meshVolume - 1.0) < 1e-5);
    assert.ok(diff.addedVolume < 1e-4, `expected addedVolume ~ 0, got ${diff.addedVolume}`);
    assert.ok(diff.missingVolume < 1e-4, `expected missingVolume ~ 0, got ${diff.missingVolume}`);
    assert.ok(diff.iou > 0.999, `expected IoU ~ 1, got ${diff.iou}`);
    assert.ok(diff.hausdorffMm < 1e-3, `expected Hausdorff ~ 0 mm, got ${diff.hausdorffMm}`);
    assert.equal(diff.hotspots.length, 0);
  });

  it("detects filled-in protrusion on the mesh with positive meshSign and non-empty filled layer", () => {
    // Original: [0..1] x [0..1] x [0..1] (vol = 1.0)
    // Mesh: original + protrusion [1..1.2] x [0..1] x [0..1] (vol = 1.2, added = 0.2)
    const orig = boxSoup([0, 0, 0, 1, 1, 1]);
    const vol = hexGridVol([
      { box: [0, 0, 0, 1, 1, 1], cell: 0 },
      { box: [1, 0, 0, 1.2, 1, 1], cell: 1 },
    ]);
    const meshPositions = extractMeshExteriorSoup(vol);

    const diff = computeVerifyDiff({
      origBodies: [{ name: "base", positions: orig }],
      meshPositions,
      gridRes: 64,
      maxSubdivTris: 2000,
    });

    assert.ok(Math.abs(diff.addedVolume - 0.2) < 0.01, `expected addedVolume ~ 0.2, got ${diff.addedVolume}`);
    assert.ok(diff.missingVolume < 0.01, `expected missingVolume ~ 0, got ${diff.missingVolume}`);
    assert.ok(diff.maxMeshToOrigMm > 190 && diff.maxMeshToOrigMm <= 205, `expected ~200 mm max mesh->orig dev, got ${diff.maxMeshToOrigMm}`);

    // At least some mesh triangles must be classified as outside original (+1) with large distance.
    let filledCount = 0;
    for (let i = 0; i < diff.meshDist.length; i++) {
      if (diff.meshSign[i] > 0 && diff.meshDist[i] > 0.01) filledCount++;
    }
    assert.ok(filledCount > 0, "protrusion mesh triangles must have positive meshSign");

    const layers = buildVerifyLayers(diff, DEFAULT_OPTS);
    const filled = layers.find((l) => l.id === "filled");
    assert.ok(filled && filled.positions.length > 0, "filled-missing mode must emit a non-empty filled layer");
    assert.ok(diff.hotspots.some((h) => h.kind === "filled" && h.deviationMm > 150));
  });

  it("detects missing geometry / cutout in the mesh with negative origSign and non-empty missing layer", () => {
    // Original: [0..1] x [0..1] x [0..1] (vol = 1.0)
    // Mesh: [0..0.75] x [0..1] x [0..1] (vol = 0.75, missing = 0.25)
    const orig = boxSoup([0, 0, 0, 1, 1, 1]);
    const vol = hexGridVol([{ box: [0, 0, 0, 0.75, 1, 1], cell: 0 }]);
    const meshPositions = extractMeshExteriorSoup(vol);

    const diff = computeVerifyDiff({
      origBodies: [{ name: "flange", positions: orig }],
      meshPositions,
      gridRes: 64,
      maxSubdivTris: 2000,
    });

    assert.ok(Math.abs(diff.missingVolume - 0.25) < 0.01, `expected missingVolume ~ 0.25, got ${diff.missingVolume}`);
    assert.ok(diff.addedVolume < 0.01, `expected addedVolume ~ 0, got ${diff.addedVolume}`);
    assert.ok(diff.maxOrigToMeshMm > 240 && diff.maxOrigToMeshMm <= 255, `expected ~250 mm max orig->mesh dev, got ${diff.maxOrigToMeshMm}`);

    let missingCount = 0;
    for (let i = 0; i < diff.origDist.length; i++) {
      if (diff.origSign[i] < 0 && diff.origDist[i] > 0.01) missingCount++;
    }
    assert.ok(missingCount > 0, "missing original triangles must have negative origSign");

    const layers = buildVerifyLayers(diff, DEFAULT_OPTS);
    const missing = layers.find((l) => l.id === "missing");
    assert.ok(missing && missing.positions.length > 0, "filled-missing mode must emit a non-empty missing layer");
    assert.ok(diff.hotspots.some((h) => h.kind === "missing" && h.body === "flange" && h.deviationMm > 200));
    assert.equal(diff.bodies.length, 1);
    assert.equal(diff.bodies[0].name, "flange");
    assert.ok(Math.abs(diff.bodies[0].missingVolume - 0.25) < 0.02);
  });

  it("does not double-count overlapping raw input bodies in union volume", () => {
    // Two overlapping unit boxes: [0..1] and [0.5..1.5] -> sum = 2.0, union = 1.5.
    // Mesh covers the exact union [0..1.5] x [0..1] x [0..1] (vol = 1.5).
    const bodyA = boxSoup([0, 0, 0, 1, 1, 1]);
    const bodyB = boxSoup([0.5, 0, 0, 1.5, 1, 1]);
    const vol = hexGridVol([{ box: [0, 0, 0, 1.5, 1, 1], cell: 0 }]);
    const meshPositions = extractMeshExteriorSoup(vol);

    const diff = computeVerifyDiff({
      origBodies: [
        { name: "plate_1", positions: bodyA },
        { name: "plate_2", positions: bodyB },
      ],
      meshPositions,
      gridRes: 64,
      maxSubdivTris: 2000,
    });

    assert.ok(Math.abs(diff.originalBodiesVolume - 2.0) < 1e-4, `sum of bodies should be 2.0, got ${diff.originalBodiesVolume}`);
    assert.ok(Math.abs(diff.originalUnionVolume - 1.5) < 0.02, `union volume should be 1.5 (no double-count), got ${diff.originalUnionVolume}`);
    assert.ok(Math.abs(diff.meshVolume - 1.5) < 1e-4);
    assert.ok(diff.addedVolume < 0.02, `addedVolume should be ~0, got ${diff.addedVolume}`);
    assert.ok(diff.missingVolume < 0.02, `missingVolume should be ~0, got ${diff.missingVolume}`);
    assert.ok(diff.iou > 0.98, `IoU should be ~1, got ${diff.iou}`);
  });

  it("produces valid non-empty layers and legend bins for all 5 visualization modes", () => {
    // Model with BOTH a missing cutout and a filled-in protrusion.
    const orig = boxSoup([0, 0, 0, 1, 1, 1]);
    const vol = hexGridVol([{ box: [0.2, 0, 0, 1.2, 1, 1], cell: 0 }]);
    const meshPositions = extractMeshExteriorSoup(vol);

    const diff = computeVerifyDiff({
      origBodies: [{ name: "web", positions: orig }],
      meshPositions,
      gridRes: 48,
      maxSubdivTris: 1500,
    });

    assert.equal(VERIFY_MAG_BINS.length, 7);
    assert.equal(VERIFY_SIGNED_BINS.length, 7);

    const modes: VerifyVisMode[] = [
      "filled-missing",
      "dev-on-original",
      "dev-on-mesh",
      "signed-on-original",
      "signed-on-mesh",
    ];
    for (const mode of modes) {
      const opts: VerifyViewOptions = { ...DEFAULT_OPTS, mode };
      const layers = buildVerifyLayers(diff, opts);
      assert.ok(layers.length > 0, `mode ${mode} must produce non-empty layers`);
      for (const l of layers) {
        assert.ok(l.positions.length > 0 && l.positions.length % 9 === 0, `layer ${l.id} has valid triangle soup`);
        assert.equal(l.color.length, 3);
      }
      if (mode !== "filled-missing") {
        const legend = verifyLegendLabels(diff, opts);
        assert.equal(legend.length, 7, `mode ${mode} legend must have 7 bins`);
      }
    }

    // Check layer visibility toggles in filled-missing mode.
    const filledOnly = buildVerifyLayers(diff, { ...DEFAULT_OPTS, showFilled: true, showMissing: false, showGhost: false });
    assert.deepEqual(filledOnly.map((l) => l.id), ["filled"]);
    const missingOnly = buildVerifyLayers(diff, { ...DEFAULT_OPTS, showFilled: false, showMissing: true, showGhost: false });
    assert.deepEqual(missingOnly.map((l) => l.id), ["missing"]);
  });
});

describe("useVerifyStore integration", () => {
  it("opens the verify pane, computes diff against meshVol, and resets on key change", async () => {
    const cellGlb = cellsGlb([{ name: "j/0/sweep", positions: boxSoup([0, 0, 0, 1, 1, 1]) }]);
    const volBytes = encodeMeshVol({
      nodes: [0, 0, 0, 1, 0, 0, 1, 1, 0, 0, 1, 0, 0, 0, 1, 1, 0, 1, 1, 1, 1, 0, 1, 1],
      blocks: [{ type: "hex8", cell: 0, conn: [0, 1, 2, 3, 4, 5, 6, 7] }],
    });

    usePartitionPanelStore.setState({ panes: { input: true, adjusted: true, partition: true, mesh: true, verify: false } });
    usePartitionStore.getState().open({ key: "feed:verify-test-1", glb: cellGlb, meshVol: volBytes });
    assert.equal(usePartitionPanelStore.getState().panes.verify, false);

    await useVerifyStore.getState().runVerify({ openPane: true });
    assert.equal(usePartitionPanelStore.getState().panes.verify, true);
    assert.equal(useVerifyStore.getState().status, "ready");
    assert.ok(useVerifyStore.getState().data);
    assert.ok(useVerifyStore.getState().data!.iou > 0.99);

    // Changing partition key resets verify data when verify pane is closed.
    usePartitionPanelStore.getState().setPane("verify", false);
    usePartitionStore.getState().open({ key: "feed:verify-test-2", glb: cellGlb });
    assert.equal(useVerifyStore.getState().status, "idle");
    assert.equal(useVerifyStore.getState().data, null);
  });

  it("excludes ignored input bodies (via excludes and report.bodies) so they are not reported as missing", async () => {
    const keptBox = boxSoup([0, 0, 0, 1, 1, 1]);
    const ignoredBox = boxSoup([5, 0, 0, 6, 1, 1]);
    const cellGlb = cellsGlb([{ name: "j/0/sweep", positions: keptBox }]);
    const inputGlb = cellsGlb([
      { name: "PLATE_KEPT", positions: keptBox },
      { name: "PLATE_IGNORED_BY_EXCLUDES", positions: ignoredBox },
      { name: "PLATE_IGNORED_BY_REPORT", positions: boxSoup([10, 0, 0, 11, 1, 1]) },
    ]);
    const volBytes = encodeMeshVol({
      nodes: [0, 0, 0, 1, 0, 0, 1, 1, 0, 0, 1, 0, 0, 0, 1, 1, 0, 1, 1, 1, 1, 0, 1, 1],
      blocks: [{ type: "hex8", cell: 0, conn: [0, 1, 2, 3, 4, 5, 6, 7] }],
    });

    usePartitionPanelStore.setState({ panes: { input: true, adjusted: true, partition: true, mesh: true, verify: false } });
    usePartitionStore.getState().open({
      key: "feed:verify-ignored-test",
      glb: cellGlb,
      inputGlb,
      meshVol: volBytes,
      feed: {
        runId: "verify-ignored-test",
        report: {
          bodies: [
            { name: "PLATE_KEPT", status: "kept" },
            { name: "PLATE_IGNORED_BY_REPORT", status: "excluded" },
          ],
        },
      },
    });
    usePartitionStore.getState().set({
      excludes: [{ match: "name", value: "PLATE_IGNORED_BY_EXCLUDES", reason: "ignored" }],
    });

    await useVerifyStore.getState().runVerify({ openPane: true });
    const data = useVerifyStore.getState().data;
    assert.ok(data);
    assert.deepEqual(data.bodies.map((b) => b.name), ["PLATE_KEPT"]);
    assert.ok(data.missingVolume < 1e-4, `expected no missing volume for ignored bodies, got ${data.missingVolume}`);
    assert.ok(data.hausdorffMm < 1e-2, `expected ~0 deviation, got ${data.hausdorffMm}`);
    assert.ok(data.iou > 0.99);
  });
});
