import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { decodeMeshVol, encodeMeshVol, type MeshVol } from "@/utils/partition/meshVol";
import { buildMeshSurfaceIndex } from "@/utils/feaSetup/resolveTargets";
import { pickMeshElementFaces, pickMeshNode, type ClipPlane } from "@/utils/feaSetup/meshPick";
import { buildFeaSetupGlyphs, buildFeaSetupHoverGlyphs } from "@/utils/feaSetup/glyphs";
import { createEmptyFeaSetupDoc } from "@/utils/feaSetup/types";
import { NativeScene, objectKey } from "@/viewport/native/nativeScene";
import type { Vec3 } from "@/topo/ref";

/** Build an Nx x Ny x Nz grid of hex8 elements spanning [0, Nx] x [0, Ny] x [0, Nz]. */
function makeGridHexMesh(nx: number, ny: number, nz: number): MeshVol {
  const coords: number[] = [];
  const nid = (ix: number, iy: number, iz: number) => (ix * (ny + 1) + iy) * (nz + 1) + iz;
  for (let ix = 0; ix <= nx; ix++) {
    for (let iy = 0; iy <= ny; iy++) {
      for (let iz = 0; iz <= nz; iz++) {
        coords.push(ix, iy, iz);
      }
    }
  }
  const conn: number[] = [];
  for (let ix = 0; ix < nx; ix++) {
    for (let iy = 0; iy < ny; iy++) {
      for (let iz = 0; iz < nz; iz++) {
        conn.push(
          nid(ix, iy, iz),
          nid(ix + 1, iy, iz),
          nid(ix + 1, iy + 1, iz),
          nid(ix, iy + 1, iz),
          nid(ix, iy, iz + 1),
          nid(ix + 1, iy, iz + 1),
          nid(ix + 1, iy + 1, iz + 1),
          nid(ix, iy + 1, iz + 1),
        );
      }
    }
  }
  return decodeMeshVol(
    encodeMeshVol({
      units: "m",
      nodes: coords,
      blocks: [{ type: "hex8", cell: 1, conn }],
    }),
  );
}

/** Reference brute-force ray-triangle picker to verify BVH equivalence. */
function bruteForcePickFaces(
  idx: ReturnType<typeof buildMeshSurfaceIndex>,
  origin: Vec3,
  dir: Vec3,
  clips: readonly ClipPlane[],
  maxHits: number,
): Array<{ skinIndex: number; t: number }> {
  const pos = idx.triPositions;
  const faceIdx = idx.triFaceIndex;
  const bestPerFace = new Map<number, number>();
  for (let ti = 0; ti < faceIdx.length; ti++) {
    const off = ti * 9;
    const ax = pos[off], ay = pos[off + 1], az = pos[off + 2];
    const e1x = pos[off + 3] - ax, e1y = pos[off + 4] - ay, e1z = pos[off + 5] - az;
    const e2x = pos[off + 6] - ax, e2y = pos[off + 7] - ay, e2z = pos[off + 8] - az;
    const px = dir[1] * e2z - dir[2] * e2y;
    const py = dir[2] * e2x - dir[0] * e2z;
    const pz = dir[0] * e2y - dir[1] * e2x;
    const det = e1x * px + e1y * py + e1z * pz;
    if (Math.abs(det) < 1e-10) continue;
    const inv = 1 / det;
    const tx = origin[0] - ax, ty = origin[1] - ay, tz = origin[2] - az;
    const u = (tx * px + ty * py + tz * pz) * inv;
    if (u < -1e-6 || u > 1 + 1e-6) continue;
    const qx = ty * e1z - tz * e1y;
    const qy = tz * e1x - tx * e1z;
    const qz = tx * e1y - ty * e1x;
    const v = (dir[0] * qx + dir[1] * qy + dir[2] * qz) * inv;
    if (v < -1e-6 || u + v > 1 + 1e-6) continue;
    const t = (e2x * qx + e2y * qy + e2z * qz) * inv;
    if (t <= 1e-6) continue;
    const hx = origin[0] + dir[0] * t, hy = origin[1] + dir[1] * t, hz = origin[2] + dir[2] * t;
    if (clips.some((c) => c.normal[0] * hx + c.normal[1] * hy + c.normal[2] * hz + c.constant < 0)) continue;
    const fi = faceIdx[ti];
    const prev = bestPerFace.get(fi);
    if (prev === undefined || t < prev) bestPerFace.set(fi, t);
  }
  return [...bestPerFace.entries()]
    .map(([skinIndex, t]) => ({ skinIndex, t }))
    .sort((a, b) => a.t - b.t)
    .slice(0, maxHits);
}

describe("Phase 2 responsiveness optimizations", () => {
  it("BVH-accelerated pickMeshElementFaces matches brute-force on multi-cell mesh, clips, and misses", () => {
    const vol = makeGridHexMesh(6, 5, 4); // 120 hexes, 148 skin faces, 296 skin tris (multi-level BVH)
    const idx = buildMeshSurfaceIndex(vol);
    assert.ok(idx.triFaceIndex.length > 200);

    const rays: Array<{ origin: Vec3; dir: Vec3; clips: ClipPlane[] }> = [
      { origin: [-2, 2.3, 1.7], dir: [1, 0, 0], clips: [] },
      { origin: [3.2, -3, 2.4], dir: [0, 1, 0], clips: [] },
      { origin: [1.5, 1.5, 10], dir: [0.1, 0.05, -1], clips: [] },
      { origin: [-2, 2.3, 1.7], dir: [1, 0, 0], clips: [{ normal: [1, 0, 0], constant: -1 }] }, // clips x < 1
      { origin: [100, 100, 100], dir: [1, 0, 0], clips: [] }, // miss
    ];

    for (const r of rays) {
      // Nearest-only fast path (maxHits = 1)
      const bvh1 = pickMeshElementFaces(idx, r.origin, r.dir, r.clips, 1);
      const ref1 = bruteForcePickFaces(idx, r.origin, r.dir, r.clips, 1);
      assert.equal(bvh1.length, ref1.length);
      if (bvh1.length) {
        assert.equal(bvh1[0].skinIndex, ref1[0].skinIndex);
        assert.ok(Math.abs(bvh1[0].t - ref1[0].t) < 1e-5);
      }

      // Multi-hit pick-through (maxHits = 16)
      const bvhAll = pickMeshElementFaces(idx, r.origin, r.dir, r.clips, 16);
      const refAll = bruteForcePickFaces(idx, r.origin, r.dir, r.clips, 16);
      assert.equal(bvhAll.length, refAll.length);
      for (let i = 0; i < bvhAll.length; i++) {
        assert.equal(bvhAll[i].skinIndex, refAll[i].skinIndex);
        assert.ok(Math.abs(bvhAll[i].t - refAll[i].t) < 1e-5);
      }
    }
  });

  it("pickMeshNode finds front-surface and fallback nodes with zero-allocation scratch projection", () => {
    const vol = makeGridHexMesh(3, 3, 2);
    const idx = buildMeshSurfaceIndex(vol);
    // Orthographic projection along -Z looking at XY plane: x -> x*100, y -> y*100, depth = -z/10
    const project = (p: Vec3) => ({ x: p[0] * 100, y: p[1] * 100, z: -p[2] / 10 });
    // Aim at corner (1, 1, 2) from z=10 looking -Z
    const hit = pickMeshNode(idx, [1.02, 1.01, 10], [0, 0, -1], project, 102, 101, 14);
    assert.ok(hit);
    assert.deepEqual(hit.point, [1, 1, 2]);

    // Ray misses the mesh slightly, fallback skin-node scan still picks corner (0, 0, 2)
    const fallback = pickMeshNode(idx, [-0.05, -0.05, 10], [0, 0, -1], project, -5, -5, 14);
    assert.ok(fallback);
    assert.deepEqual(fallback.point, [0, 0, 2]);
  });

  it("buildFeaSetupHoverGlyphs builds hover overlay decoupled from buildFeaSetupGlyphs", () => {
    const vol = makeGridHexMesh(2, 1, 1);
    const mesh = buildMeshSurfaceIndex(vol);
    const doc = createEmptyFeaSetupDoc();

    const base = buildFeaSetupGlyphs({
      doc,
      ctx: { mesh, partitionTopo: null, adjustedTopo: null },
      showBcs: true,
      showLoads: true,
      showCouplings: true,
      selectedItemId: null,
      pickedNodes: [],
      pickedElements: [],
      pickedFaces: [],
      pickedGeoRefs: [],
      geoTopoForPicks: null,
    });
    assert.equal(base.triPositions.length, 0);
    assert.equal(base.linePositions.length, 0);

    const hoverEmpty = buildFeaSetupHoverGlyphs({
      mesh,
      hoveredNode: null,
      hoveredElement: null,
      hoveredFace: null,
    });
    assert.equal(hoverEmpty.triPositions.length, 0);

    const hoverNode = buildFeaSetupHoverGlyphs({
      mesh,
      hoveredNode: 0,
      hoveredElement: null,
      hoveredFace: null,
    });
    assert.ok(hoverNode.triPositions.length > 0);

    const hoverElem = buildFeaSetupHoverGlyphs({
      mesh,
      hoveredNode: null,
      hoveredElement: 0,
      hoveredFace: null,
    });
    assert.ok(hoverElem.linePositions.length > 0);
  });

  it("NativeScene.hiddenIdsForModel extracts only hidden IDs for the requested model in O(|hidden|)", () => {
    const fakeScene = Object.create(NativeScene.prototype) as NativeScene;
    (fakeScene as unknown as { hidden: Set<string> }).hidden = new Set([
      objectKey("fea:run1", "E10"),
      objectKey("fea:run1", "E42"),
      objectKey("fea:run2", "E99"),
      objectKey("other-model", "part-1"),
    ]);
    const r1 = fakeScene.hiddenIdsForModel("fea:run1");
    assert.deepEqual([...r1].sort(), ["E10", "E42"]);
    const r2 = fakeScene.hiddenIdsForModel("fea:run2");
    assert.deepEqual([...r2], ["E99"]);
    const r3 = fakeScene.hiddenIdsForModel("fea:run3");
    assert.equal(r3.size, 0);
  });
});
