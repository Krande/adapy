// Mesh quality of a run's volume mesh: the mesh.vol.bin contract (meshVol.ts), what the inspector
// derives from the module's per-element metrics (meshQuality.ts, meshQualitySession.ts), and the
// real native adacpp_meshq module when it is installed in public/wasm (skipped when not). Synthetic
// boxes only.
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { describe, it } from "node:test";
import { pathToFileURL } from "node:url";

import {
  binOf,
  COLOUR_BINS,
  computeQuality,
  crackFaces,
  failing,
  freeFaces,
  inspectElement,
  parseMeshInterfaces,
  perCell,
  pickElement,
  worst,
  type MeshqEngine,
} from "@/utils/partition/meshQuality";
import { elementSurfaceTriangles, elementWireframeEdges, meshPaneCells, pickMeshElements } from "@/utils/partition/meshPane";
import { elementReferenceLine } from "@/utils/partition/reference";
import { MeshQualitySession } from "@/utils/partition/meshQualitySession";
import { decodeMeshVol, encodeMeshVol, type ElementType } from "@/utils/partition/meshVol";

/** Hexes along x, unit cubes; cell i is hex i. `shared`: neighbours share their interface nodes. */
function hexRow(n: number, shared = true) {
  const nodes: number[] = [];
  const conn: number[][] = [];
  const corner = (x: number, y: number, z: number) => {
    nodes.push(x, y, z);
    return nodes.length / 3 - 1;
  };
  let left: number[] | null = null;
  for (let i = 0; i < n; i++) {
    const l = shared && left ? left : [corner(i, 0, 0), corner(i, 1, 0), corner(i, 1, 1), corner(i, 0, 1)];
    const r = [corner(i + 1, 0, 0), corner(i + 1, 1, 0), corner(i + 1, 1, 1), corner(i + 1, 0, 1)];
    // gmsh hex8: bottom 0 1 2 3 (z=0), top 4 5 6 7.
    conn.push([l[0], r[0], r[1], l[1], l[3], r[3], r[2], l[2]]);
    left = r;
  }
  return { nodes, blocks: conn.map((c, i) => ({ type: "hex8" as ElementType, cell: i, conn: c })) };
}

/** A stand-in module: SJ falls by 0.4 per element of a block, AR rises by 1. */
const fakeEngine: MeshqEngine = {
  elementTypes: () => ["hex8", "hex20", "wedge6", "wedge15", "tet4", "tet10"],
  meshQuality: (_nodes, conn, type) => {
    const n = conn.length / ({ hex8: 8, hex20: 20, wedge6: 6, wedge15: 15, tet4: 4, tet10: 10 } as Record<string, number>)[type];
    const sj = Float64Array.from({ length: n }, (_, i) => 1 - 0.4 * i);
    return { sj, ar: Float64Array.from({ length: n }, (_, i) => 1 + i), inverted: Uint8Array.from(sj, (v) => (v <= 0 ? 1 : 0)) };
  },
};

describe("mesh.vol.bin", () => {
  it("round-trips nodes, blocks, cells and labels", () => {
    const row = hexRow(3);
    const bytes = encodeMeshVol({ ...row, build: "b1", blocks: row.blocks.map((b, i) => ({ ...b, ids: i === 1 ? [101] : undefined })) });
    const vol = decodeMeshVol(bytes);
    assert.equal(vol.elementCount, 3);
    assert.equal(vol.build, "b1");
    assert.deepEqual(Array.from(vol.nodes), row.nodes);
    assert.deepEqual(vol.blocks.map((b) => [b.type, b.cell, b.first, b.count]), [["hex8", 0, 0, 1], ["hex8", 1, 1, 1], ["hex8", 2, 2, 1]]);
    assert.deepEqual(Array.from(vol.blocks[0].conn), row.blocks[0].conn);
    assert.equal(vol.blocks[1].ids?.[0], 101);
    assert.equal(vol.blocks[0].ids, null);
  });

  it("refuses what is not one, with the reason", () => {
    assert.throws(() => decodeMeshVol(new Uint8Array(20)), /magic/);
    const bytes = encodeMeshVol({ nodes: [0, 0, 0], blocks: [{ type: "tet4", cell: 0, conn: [0, 0, 0, 5] }] });
    assert.throws(() => decodeMeshVol(bytes), /names node 5 of 1/);
  });
});

describe("the quality the inspector shows", () => {
  const row = hexRow(1);
  // One block of three elements (cell 7): SJ 1, 0.6, 0.2.
  const vol = decodeMeshVol(encodeMeshVol({ nodes: row.nodes, blocks: [{ type: "hex8", cell: 7, conn: [...row.blocks[0].conn, ...row.blocks[0].conn, ...row.blocks[0].conn] }] }));
  const r = computeQuality(vol, fakeEngine);

  it("per element, per cell, worst first, past a threshold", () => {
    assert.deepEqual(Array.from(r.sj).map((v) => +v.toFixed(2)), [1, 0.6, 0.2]);
    assert.deepEqual(worst(r, "sj", 2), [2, 1]);
    assert.deepEqual(worst(r, "ar", 1), [2]);
    assert.deepEqual(failing(r, "sj", 0.5), [2]);
    assert.deepEqual(failing(r, "ar", 1.5), [1, 2]);
    const c = perCell(vol, r).get(7)!;
    assert.equal(c.elements, 3);
    assert.ok(Math.abs(c.minSj - 0.2) < 1e-12);
    assert.equal(c.maxAr, 3);
  });

  it("bins colours, inverted elements apart", () => {
    assert.equal(COLOUR_BINS.sj[binOf("sj", -0.5)].label, "<= 0 (inverted)");
    assert.equal(COLOUR_BINS.sj[binOf("sj", 0)].label, "<= 0 (inverted)");
    assert.equal(COLOUR_BINS.sj[binOf("sj", 0.95)].label, ">= 0.8");
    assert.equal(COLOUR_BINS.ar[binOf("ar", 12)].label, ">= 10");
  });

  it("names the block a module refuses", () => {
    const bad: MeshqEngine = { ...fakeEngine, meshQuality: () => { throw new Error("conn length is not a multiple of 8 (hex8)"); } };
    assert.throws(() => computeQuality(vol, bad), /cell 7, hex8: conn length/);
  });

  it("decodes pyramid5/pyramid13 and computes pyramid quality when the WASM module omits pyramids", () => {
    const nodes = [0, 0, 0, 1, 0, 0, 1, 1, 0, 0, 1, 0, 0.5, 0.5, 1];
    const pVol = decodeMeshVol(encodeMeshVol({ nodes, blocks: [{ type: "pyramid5", cell: 3, conn: [0, 1, 2, 3, 4] }] }));
    assert.equal(pVol.elementCount, 1);
    assert.equal(freeFaces(pVol).length, 5);
    const pq = computeQuality(pVol, fakeEngine);
    assert.ok(pq.sj[0] > 0.6 && pq.sj[0] <= 1.0);
    assert.ok(pq.ar[0] >= 1.0 && pq.ar[0] < 2.0);
    assert.equal(pq.inverted[0], 0);
  });
});

describe("the skin, picking and the crack check", () => {
  it("a connected row has only its skin free; a row with unshared nodes has a crack at each interface", () => {
    const ok = decodeMeshVol(encodeMeshVol(hexRow(3, true)));
    assert.equal(freeFaces(ok).length, 3 * 6 - 2 * 2);
    const cracked = decodeMeshVol(encodeMeshVol(hexRow(3, false)));
    const free = freeFaces(cracked);
    assert.equal(free.length, 3 * 6);
    // The partition's internal faces at x = 1 and x = 2 (two triangles each; face ids 11 and 12).
    const quad = (x: number) => [x, 0, 0, x, 1, 0, x, 1, 1, x, 0, 0, x, 1, 1, x, 0, 1];
    const internal = { soup: new Float32Array([...quad(1), ...quad(2)]), faceOf: new Int32Array([11, 11, 12, 12]) };
    assert.deepEqual([...crackFaces(cracked, free, internal, 1e-6)].sort(), [[11, 2], [12, 2]]);
    assert.equal(crackFaces(ok, freeFaces(ok), internal, 1e-6).size, 0);
  });

  it("picks the element a ray meets first", () => {
    const vol = decodeMeshVol(encodeMeshVol(hexRow(3)));
    const hit = pickElement(vol, freeFaces(vol), [-5, 0.5, 0.5], [1, 0, 0]);
    assert.equal(hit?.element, 0);
    assert.equal(pickElement(vol, freeFaces(vol), [1.5, 0.5, 5], [0, 0, -1])?.element, 1);
    assert.equal(pickElement(vol, freeFaces(vol), [1.5, 5, 5], [0, 0, -1]), null);
  });

  it("a session answers the inspector: summary, worst rows, a pick, a box", () => {
    const s = new MeshQualitySession(encodeMeshVol(hexRow(3, false)), fakeEngine, {
      cells: [0, 1, 2, 3],
      internal: { soup: new Float32Array([1, 0, 0, 1, 1, 0, 1, 1, 1]), faceOf: new Int32Array([11]) },
      tol: 1e-6,
    });
    const sum = s.summary();
    assert.equal(sum.elements, 3);
    assert.deepEqual(sum.unmeshedCells, [3]);
    assert.deepEqual(sum.cracks, [[11, 2]]);
    assert.equal(s.query("sj", 0.5, 2).worst[0].cell, 0);
    assert.equal(s.pick([2.5, 0.5, 5], [0, 0, -1], "sj", null)?.cell, 2);
    assert.deepEqual(s.box([1]), [[1, 0, 0], [2, 1, 1]]);
    const d = s.draw("sj", 0.5);
    assert.equal(d.bins.length, COLOUR_BINS.sj.length);
    // Every block here is one element at SJ 1: nothing fails, so the failing set draws nothing.
    assert.equal(d.failing?.length, 0);
    assert.equal(s.draw("sj", null).failing, null);
  });

  it("reads the run's own interface report", () => {
    assert.equal(parseMeshInterfaces({}), null);
    assert.deepEqual(parseMeshInterfaces({ mesh_interfaces: [{ cells: [1, 2], face: 9, status: "crack", free_faces: 4, reason: "nodes not merged" }] }), [
      { cells: [1, 2], face: 9, status: "crack", freeFaces: 4, reason: "nodes not merged" },
    ]);
  });

  it("inspects single element geometry & quality and picks individual elements along a ray (respecting visibility and clip planes)", () => {
    const row = hexRow(3, true);
    const vol = decodeMeshVol(encodeMeshVol({
      nodes: row.nodes,
      blocks: [
        { ...row.blocks[0], ids: [101] },
        { ...row.blocks[1], ids: [102] },
        { ...row.blocks[2], ids: [103] },
      ],
    }));
    const info = inspectElement(vol, 1);
    assert.ok(info);
    assert.equal(info!.element, 1);
    assert.equal(info!.label, 102);
    assert.equal(info!.cell, 1);
    assert.equal(info!.type, "hex8");
    assert.equal(info!.nodeCount, 8);
    assert.equal(info!.cornerCount, 8);
    assert.ok(Math.abs(info!.sj - 1) < 1e-9);
    assert.ok(Math.abs(info!.maxSj - 1) < 1e-9);
    assert.ok(Math.abs(info!.ar - 1) < 1e-9);
    assert.ok(Math.abs(info!.volume - 1) < 1e-9);
    assert.ok(Math.abs(info!.minEdgeLength - 1) < 1e-9);
    assert.ok(Math.abs(info!.maxEdgeLength - 1) < 1e-9);
    assert.equal(info!.inverted, false);
    assert.deepEqual(info!.centroid, [1.5, 0.5, 0.5]);

    // Inverted element reports negative SJ, negative volume and inverted = true.
    const f = row.blocks[1].conn;
    const invConn = [f[0], f[3], f[2], f[1], f[4], f[7], f[6], f[5]];
    const invVol = decodeMeshVol(encodeMeshVol({ nodes: row.nodes, blocks: [{ type: "hex8", cell: 1, conn: invConn }] }));
    const invInfo = inspectElement(invVol, 0)!;
    assert.ok(invInfo.sj <= -0.99);
    assert.ok(invInfo.volume < 0);
    assert.equal(invInfo.inverted, true);

    // Ray picking across mesh pane cells (front-to-back, cell hiding, clip plane).
    const cells = meshPaneCells(vol);
    const hits = pickMeshElements(cells, [-1, 0.5, 0.5], [1, 0, 0]);
    assert.deepEqual(hits.map((h) => h.element), [0, 1, 2]);
    // Hiding cell 0 exposes cell 1 first.
    const hiddenHits = pickMeshElements(cells, [-1, 0.5, 0.5], [1, 0, 0], (c) => c !== 0);
    assert.deepEqual(hiddenHits.map((h) => h.element), [1, 2]);
    // Clipping x < 1.5 skips element 0 and hits element 1 / 2.
    const clippedHits = pickMeshElements(cells, [-1, 0.5, 0.5], [1, 0, 0], () => true, (p) => p[0] >= 1.5);
    assert.deepEqual(clippedHits.map((h) => h.element), [1, 2]);

    // Single-element surface triangles and wireframe edges.
    assert.equal(elementSurfaceTriangles(vol, 1).length, 12 * 9); // 6 quads -> 12 triangles
    assert.equal(elementWireframeEdges(vol, 1).length, 12 * 6); // 12 edges

    // Reference line formatting (compact and full).
    const shortRef = elementReferenceLine("20261212-100005_run-1", null, info!, true);
    assert.match(shortRef, /^\[run-1\] elem E1 \(hex8, C1\) @\(1\.5, 0\.5, 0\.5\) SJ=1 AR=1$/);
    const fullRef = elementReferenceLine("run-1", null, info!, false);
    assert.match(fullRef, /element E1 \(label 102\) \(hex8, cell C1\) at \(1\.5, 0\.5, 0\.5\) SJ 1 AR 1$/);
  });
});

// The native module itself, when public/wasm has it (the adacpp_meshq-wasm artifact; gitignored).
const WASM_DIR = process.env.ADA_MESHQ_DIR ?? path.resolve(import.meta.dirname, "../../../public/wasm");
const haveModule = fs.existsSync(path.join(WASM_DIR, "adacpp_meshq.js"));

describe("the native adacpp_meshq module", { skip: haveModule ? false : `no adacpp_meshq.js in ${WASM_DIR}` }, () => {
  it("measures a valid and an inverted hex, and refuses bad input with the reason", async () => {
    const mod = await import(pathToFileURL(path.join(WASM_DIR, "adacpp_meshq.js")).href);
    const engine = (await mod.default({ locateFile: (p: string) => path.join(WASM_DIR, p) })) as MeshqEngine;
    assert.deepEqual(engine.elementTypes(), ["hex8", "hex20", "wedge6", "wedge15", "tet4", "tet10"]);
    const row = hexRow(2);
    const flipped = row.blocks[1].conn;
    const inverted = [flipped[0], flipped[3], flipped[2], flipped[1], flipped[4], flipped[7], flipped[6], flipped[5]];
    const vol = decodeMeshVol(encodeMeshVol({ nodes: row.nodes, blocks: [row.blocks[0], { ...row.blocks[1], conn: inverted }] }));
    const r = computeQuality(vol, engine);
    assert.ok(Math.abs(r.sj[0] - 1) < 1e-9);
    assert.ok(r.sj[1] <= 0);
    assert.deepEqual(Array.from(r.inverted), [0, 1]);
    assert.ok(Math.abs(r.ar[0] - 1) < 1e-9);
    assert.throws(() => engine.meshQuality(vol.nodes, new Int32Array([0, 1, 2]), "hex8"), /multiple of 8/);
  });
});
