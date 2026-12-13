import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { encodeStudioGlb } from "@/topo/studioGlb";
import { parseGlb, readAccessor } from "@/topo/glb";
import { meshPaneCells, midNode } from "@/utils/partition/meshPane";
import { decodeMeshVol, encodeMeshVol } from "@/utils/partition/meshVol";
import { buildMeshSurfaceIndex } from "@/utils/feaSetup/resolveTargets";

describe("Phase 3 numeric hashing & GLB encoding optimizations", () => {
  it("encodeStudioGlb uses UNSIGNED_SHORT (5123) for <= 65535 verts and UNSIGNED_INT (5125) above", () => {
    const small = encodeStudioGlb(
      [{ name: "a", positions: new Float32Array([0, 0, 0, 1, 0, 0, 0, 1, 0]), color: [0.2, 0.4, 0.6] }],
      { rootName: "Root", assemblyGuid: "g-small" },
    );
    const parsedSmall = parseGlb(small);
    assert.equal(parsedSmall.json.accessors![0].componentType, 5123);
    assert.deepEqual([...readAccessor(parsedSmall, 0)], [0, 1, 2]);
    assert.deepEqual([...readAccessor(parsedSmall, 1)], [0, 0, 0, 1, 0, 0, 0, 1, 0]);

    // 65538 vertices (21846 triangles) -> exceeds 65535 -> must use UNSIGNED_INT (5125)
    const bigPos = new Float32Array(65538 * 3);
    bigPos[0] = 1;
    bigPos[bigPos.length - 1] = 2;
    const big = encodeStudioGlb(
      [{ name: "big", positions: bigPos, color: [0.5, 0.5, 0.5] }],
      { rootName: "Root", assemblyGuid: "g-big" },
    );
    const parsedBig = parseGlb(big);
    assert.equal(parsedBig.json.accessors![0].componentType, 5125);
    assert.equal(parsedBig.json.accessors![0].count, 65538);
    const idx = readAccessor(parsedBig, 0);
    assert.equal(idx[0], 0);
    assert.equal(idx[65537], 65537);
  });

  it("precomputed midNode table and numeric/BigInt face/grid hashing match expected skin counts", () => {
    // 2x2x2 hex8 grid -> 8 elements, 6*4 = 24 exterior skin faces, 48 skin triangles
    const coords: number[] = [];
    const nid = (ix: number, iy: number, iz: number) => ix * 9 + iy * 3 + iz;
    for (let ix = 0; ix < 3; ix++) {
      for (let iy = 0; iy < 3; iy++) {
        for (let iz = 0; iz < 3; iz++) coords.push(ix, iy, iz);
      }
    }
    const conn: number[] = [];
    for (let ix = 0; ix < 2; ix++) {
      for (let iy = 0; iy < 2; iy++) {
        for (let iz = 0; iz < 2; iz++) {
          conn.push(
            nid(ix, iy, iz), nid(ix + 1, iy, iz), nid(ix + 1, iy + 1, iz), nid(ix, iy + 1, iz),
            nid(ix, iy, iz + 1), nid(ix + 1, iy, iz + 1), nid(ix + 1, iy + 1, iz + 1), nid(ix, iy + 1, iz + 1),
          );
        }
      }
    }
    const vol = decodeMeshVol(encodeMeshVol({ units: "m", nodes: coords, blocks: [{ type: "hex8", cell: 1, conn }] }));
    const [cell] = meshPaneCells(vol);
    assert.equal(cell.positions.length / 9, 48);
    const surf = buildMeshSurfaceIndex(vol);
    assert.equal(surf.skinFaces.length, 24);
    assert.equal(surf.triFaceIndex.length, 48);
    assert.equal(midNode("hex20", 0, 1), 8);
    assert.equal(midNode("hex20", 1, 0), 8);
    assert.equal(midNode("hex20", 0, 6), null);
  });
});
