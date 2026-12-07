// The mesh pane's drawing of a volume mesh: each cell's skin, the element edges on it (quadratic
// edges through their mid-side nodes), curved quadratic faces shaded through the mid-side nodes, the
// counts per element type, and the edges of the shown cells merged into one buffer.
import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { formatTypeCounts, meshedCells, meshPaneCells, meshTypeCounts, mergedEdges, midNode } from "@/utils/partition/meshPane";
import { decodeMeshVol, encodeMeshVol, MID_EDGES, midNodeMisfit, remapMeshCells, type MeshVol } from "@/utils/partition/meshVol";

const HEX_CORNERS = [[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [0, 0, 1], [1, 0, 1], [1, 1, 1], [0, 1, 1]];
const HEX_EDGES = [[0, 1], [0, 3], [0, 4], [1, 2], [1, 5], [2, 3], [2, 6], [3, 7], [4, 5], [4, 7], [5, 6], [6, 7]];
const WEDGE_CORNERS = [[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1], [1, 0, 1], [0, 1, 1]];
const WEDGE_EDGES = [[0, 1], [0, 2], [0, 3], [1, 2], [1, 4], [2, 5], [3, 4], [3, 5], [4, 5]];

/** Corners then gmsh-ordered mid-side nodes at the edge midpoints (`bulge` moves the first one). */
function quadratic(corners: readonly (readonly number[])[], edges: readonly (readonly number[])[], shift = [0, 0, 0], bulge = 0): number[][] {
  const mids = edges.map(([a, b]) => [0, 1, 2].map((k) => (corners[a][k] + corners[b][k]) / 2));
  mids[0][1] -= bulge;
  return [...corners, ...mids].map((p) => p.map((v, k) => v + shift[k]));
}

function vol(blocks: { type: "hex8" | "hex20" | "wedge15"; cell: number; nodes: number[][] }[]): MeshVol {
  const nodes: number[] = [];
  const out = blocks.map((b) => {
    const first = nodes.length / 3;
    for (const p of b.nodes) nodes.push(...p);
    return { type: b.type, cell: b.cell, conn: b.nodes.map((_, i) => first + i) };
  });
  return decodeMeshVol(encodeMeshVol({ nodes, blocks: out }));
}

const segments = (edges: Float32Array) => edges.length / 6;
const triangles = (pos: Float32Array) => pos.length / 9;

describe("mesh pane", () => {
  it("maps gmsh's quadratic edge order to mid-side nodes", () => {
    assert.equal(midNode("hex20", 0, 1), 8);
    assert.equal(midNode("hex20", 7, 6), 19);
    assert.equal(midNode("hex20", 0, 2), null);
    assert.equal(midNode("wedge15", 2, 5), 11);
    assert.equal(midNode("tet10", 1, 3), 9);
    assert.equal(midNode("hex8", 0, 1), null);
  });

  it("draws a hex20's 12 edges through their mid-side nodes", () => {
    const [c] = meshPaneCells(vol([{ type: "hex20", cell: 3, nodes: quadratic(HEX_CORNERS, HEX_EDGES) }]));
    assert.equal(c.cell, 3);
    assert.equal(segments(c.edges), 24);
    assert.equal(triangles(c.positions), 12); // flat faces: two triangles each
    // Edge 0-1 runs through its mid node (0.5, 0, 0): two segments end there; no segment is longer
    // than half an edge.
    let atMid = 0;
    for (let i = 0; i < c.edges.length; i += 3) if (c.edges[i] === 0.5 && c.edges[i + 1] === 0 && c.edges[i + 2] === 0) atMid++;
    assert.equal(atMid, 2);
    for (let i = 0; i < c.edges.length; i += 6) assert.equal(Math.hypot(c.edges[i + 3] - c.edges[i], c.edges[i + 4] - c.edges[i + 1], c.edges[i + 5] - c.edges[i + 2]), 0.5);
  });

  it("shades a curved quadratic face through its mid-side nodes", () => {
    const [c] = meshPaneCells(vol([{ type: "hex20", cell: 0, nodes: quadratic(HEX_CORNERS, HEX_EDGES, [0, 0, 0], 0.2) }]));
    // Edge 0-1 bulges: the two faces on it (bottom, front) get 6 triangles each, the other 4 two.
    assert.equal(triangles(c.positions), 2 * 6 + 4 * 2);
    assert.equal(segments(c.edges), 24);
  });

  it("draws a wedge15's 9 edges as 18 segments", () => {
    const [c] = meshPaneCells(vol([{ type: "wedge15", cell: 1, nodes: quadratic(WEDGE_CORNERS, WEDGE_EDGES) }]));
    assert.equal(segments(c.edges), 18);
    assert.equal(triangles(c.positions), 2 * 1 + 3 * 2);
  });

  it("drops the faces two elements of a cell share, and their edges once", () => {
    const a = HEX_CORNERS;
    const b = HEX_CORNERS.map(([x, y, z]) => [x + 1, y, z]);
    // Shared nodes: b's corners 0, 3, 4, 7 are a's 1, 2, 5, 6.
    const all = [...a, ...[b[1], b[2], b[5], b[6]]];
    const conn = [0, 1, 2, 3, 4, 5, 6, 7, 1, 8, 9, 2, 5, 10, 11, 6];
    const v = decodeMeshVol(encodeMeshVol({ nodes: all.flat(), blocks: [{ type: "hex8", cell: 0, conn }] }));
    const [c] = meshPaneCells(v);
    assert.equal(triangles(c.positions), 10 * 2);
    assert.equal(segments(c.edges), 20);
  });

  for (const [type, corners] of [["hex20", HEX_CORNERS], ["wedge15", WEDGE_CORNERS]] as const) {
    for (const order of ["gmsh", "vtk"] as const) {
      for (const declared of [true, false]) {
        it(`reads a ${type} in ${order} order (${declared ? "declared" : "detected"}) as gmsh order`, () => {
          const edges = MID_EDGES[order][type]!;
          const nodes = quadratic(corners, edges, [0, 0, 0], 0);
          const v = decodeMeshVol(encodeMeshVol({ nodes: nodes.flat(), nodeOrder: declared ? order : undefined, blocks: [{ type, cell: 0, conn: nodes.map((_, i) => i) }] }));
          const b = v.blocks[0];
          assert.equal(b.sourceOrder, order);
          // Every gmsh slot now holds its edge's midpoint.
          MID_EDGES.gmsh[type]!.forEach(([a, c], k) => {
            const m = b.conn[corners.length + k];
            for (let i = 0; i < 3; i++) assert.equal(v.nodes[m * 3 + i], (corners[a][i] + corners[c][i]) / 2);
          });
          assert.ok(midNodeMisfit(type, b.conn, v.nodes, "gmsh") < 1e-12);
          const [cell] = meshPaneCells(v);
          assert.equal(segments(cell.edges), 2 * edges.length);
          assert.equal(triangles(cell.positions), type === "hex20" ? 12 : 8); // flat: read right, no face is curved
        });
      }
    }
  }

  it("refuses an unknown node_order", () => {
    assert.throws(() => decodeMeshVol(encodeMeshVol({ nodes: HEX_CORNERS.flat(), nodeOrder: "abq" as "gmsh", blocks: [{ type: "hex8", cell: 0, conn: [0, 1, 2, 3, 4, 5, 6, 7] }] })), /node_order/);
  });

  it("numbers the blocks as the topology numbers its cells (partition id -> topology id)", () => {
    const v = vol([
      { type: "hex20", cell: 5, nodes: quadratic(HEX_CORNERS, HEX_EDGES) },
      { type: "hex20", cell: 7, nodes: quadratic(HEX_CORNERS, HEX_EDGES, [2, 0, 0]) },
    ]);
    const r = remapMeshCells(v, [[5, 0], [6, 7]]);
    assert.deepEqual(r.blocks.map((b) => b.cell), [0, -8]); // 7 is not a known partition id: never cell 7
    assert.equal(remapMeshCells(v, null), v);
    assert.equal(remapMeshCells(v, [[5, 5], [7, 7]]), v);
  });

  it("counts elements per type and merges the shown cells' edges", () => {
    const v = vol([
      { type: "hex20", cell: 0, nodes: quadratic(HEX_CORNERS, HEX_EDGES) },
      { type: "hex20", cell: 1, nodes: quadratic(HEX_CORNERS, HEX_EDGES, [2, 0, 0]) },
      { type: "wedge15", cell: 1, nodes: quadratic(WEDGE_CORNERS, WEDGE_EDGES, [4, 0, 0]) },
    ]);
    assert.deepEqual(meshTypeCounts(v), [["hex20", 2], ["wedge15", 1]]);
    assert.equal(formatTypeCounts([["hex20", 45988], ["wedge15", 13176]]), "45,988 hex20 · 13,176 wedge15");
    assert.deepEqual([...meshedCells(v)].sort(), [0, 1]);
    const cells = meshPaneCells(v);
    assert.equal(segments(mergedEdges(cells, () => true)), 24 + 24 + 18);
    assert.equal(segments(mergedEdges(cells, (c) => c !== 1)), 24);
  });
});
