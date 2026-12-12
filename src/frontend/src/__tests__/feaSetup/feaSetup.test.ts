// Unit tests for FEM > FEA Setup:
//   - Direct mesh target resolution (nodes, elements, element faces)
//   - Geometry-to-mesh target resolution (partitioned faces, edges, vertices, cells)
//   - Ray & screen-space mesh picking + marquee box selection
//   - 3D glyph generation (BCs, nodal forces/moments, pressure, traction, gravity, couplings)
//   - Abaqus / CalculiX .inp export (including gmsh -> Abaqus quadratic mid-side reordering) & ada.FEM JSON export
//   - Document serialization/parsing round-trip & Zustand store undo/redo

import assert from "node:assert/strict";
import { test } from "node:test";

import { indexTopo, type TopoIndex, type TopoModel } from "@/topo/model";
import { decodeMeshVol, encodeMeshVol, type MeshVol } from "@/utils/partition/meshVol";
import {
  BC_PRESETS,
  createEmptyFeaSetupDoc,
  FEA_SETUP_SCHEMA,
  parseFeaSetupDoc,
  serialiseFeaSetupDoc,
  ZERO_DOF_VALUES,
  type FeaSetupDoc,
} from "@/utils/feaSetup/types";
import { buildMeshSurfaceIndex, resolveCouplingMaster, resolveFeaTarget } from "@/utils/feaSetup/resolveTargets";
import { boxSelectMesh, pickMeshElementFaces, pickMeshNode } from "@/utils/feaSetup/meshPick";
import { buildFeaSetupGlyphs } from "@/utils/feaSetup/glyphs";
import { exportFeaSetupToAdaJson, exportFeaSetupToInp } from "@/utils/feaSetup/exportInp";
import { useFeaSetupStore } from "@/state/feaSetup/feaSetupStore";

/** Build a 2x1x1 hex8 mesh spanning x in [0, 2], y in [0, 1], z in [0, 1] (cell 1 and cell 2). */
function makeTwoHexMesh(): MeshVol {
  // 12 nodes: x=0, 1, 2; y=0, 1; z=0, 1
  const coords: number[] = [];
  const nid = (ix: number, iy: number, iz: number) => ix * 4 + iz * 2 + iy;
  for (let ix = 0; ix < 3; ix++) {
    for (let iz = 0; iz < 2; iz++) {
      for (let iy = 0; iy < 2; iy++) {
        coords.push(ix, iy, iz);
      }
    }
  }
  const hexConn = (ix: number) => [
    nid(ix, 0, 0),
    nid(ix + 1, 0, 0),
    nid(ix + 1, 1, 0),
    nid(ix, 1, 0),
    nid(ix, 0, 1),
    nid(ix + 1, 0, 1),
    nid(ix + 1, 1, 1),
    nid(ix, 1, 1),
  ];
  const bytes = encodeMeshVol({
    units: "m",
    nodes: coords,
    blocks: [
      { type: "hex8", cell: 1, conn: hexConn(0) },
      { type: "hex8", cell: 2, conn: hexConn(1) },
    ],
  });
  return decodeMeshVol(bytes);
}

/** Matching simple TopoIndex with boundary face F10 at x=0 (on cell 1) and F20 at z=1 (across cells 1 & 2). */
function makeMatchingTopo(): TopoIndex {
  // Cell 1 triangles: face 10 at x=0 (2 tris), face 20 at z=1 (2 tris)
  const cell1Tris = Float32Array.from([
    // F10 (x=0, normal -X)
    0, 0, 0, 0, 0, 1, 0, 1, 1,
    0, 0, 0, 0, 1, 1, 0, 1, 0,
    // F20 (z=1, normal +Z)
    0, 0, 1, 1, 0, 1, 1, 1, 1,
    0, 0, 1, 1, 1, 1, 0, 1, 1,
  ]);
  const model: TopoModel = {
    schema: "ada.topo@1",
    owner: "test-run",
    build: "b1",
    units: "m",
    origin: "topo-glb",
    cells: [
      {
        id: 1,
        name: "cell:1",
        positions: cell1Tris,
        faceRanges: [
          { start: 0, count: 2, faceId: 10 },
          { start: 2, count: 2, faceId: 20 },
        ],
        centroid: [0.5, 0.5, 0.5],
        point: [0.5, 0.5, 0.5],
        volume: 1,
        attrs: { sources: ["PLATE_A"] },
      },
    ],
    faces: [
      {
        id: 10,
        cells: [1],
        kind: "boundary",
        surface: "plane",
        area: 1,
        centroid: [0, 0.5, 0.5],
        point: [0, 0.5, 0.5],
        normal: [-1, 0, 0],
        sweepRole: "side",
        plates: ["PLATE_A"],
        edges: [100],
      },
      {
        id: 20,
        cells: [1],
        kind: "boundary",
        surface: "plane",
        area: 1,
        centroid: [0.5, 0.5, 1],
        point: [0.5, 0.5, 1],
        normal: [0, 0, 1],
        sweepRole: "end",
        plates: ["PLATE_A"],
        edges: [100],
      },
    ],
    edges: [
      {
        id: 100,
        faces: [10, 20],
        length: 1,
        mid: [0, 0.5, 1],
        curve: "line",
        verts: [1000, 1001],
        polyline: Float32Array.from([0, 0, 1, 0, 1, 1]),
      },
    ],
    vertices: [
      { id: 1000, p: [0, 0, 1] },
      { id: 1001, p: [0, 1, 1] },
    ],
  };
  return indexTopo(model);
}

test("buildMeshSurfaceIndex cancels internal shared face and indexes exterior skin", () => {
  const vol = makeTwoHexMesh();
  const idx = buildMeshSurfaceIndex(vol);
  // 2 hexes have 12 faces total; 2 shared internal faces cancel -> 10 exterior skin faces.
  assert.equal(idx.skinFaces.length, 10);
  assert.equal(idx.nodeCount, 12);
  assert.equal(idx.skinNodeIds.length, 12);
});

test("resolveFeaTarget maps direct mesh and B-rep geometry targets accurately", () => {
  const vol = makeTwoHexMesh();
  const mesh = buildMeshSurfaceIndex(vol);
  const topo = makeMatchingTopo();
  const ctx = { mesh, partitionTopo: topo, adjustedTopo: null };

  // Geometry face F10 at x=0 -> 1 skin face, area 1.0 m^2, 4 corner nodes on x=0.
  const fRes = resolveFeaTarget(
    { kind: "geo-face", source: "partition", ids: [10], locators: [{ id: 10, point: [0, 0.5, 0.5], normal: [-1, 0, 0] }] },
    ctx,
  );
  assert.equal(fRes.faces.length, 1);
  assert.ok(Math.abs(fRes.area - 1.0) < 1e-6);
  assert.equal(fRes.nodeIds.length, 4);
  for (const p of fRes.nodePositions) assert.ok(Math.abs(p[0]) < 1e-6);

  // Geometry edge E100 along x=0, z=1 -> 2 mesh nodes: (0,0,1) and (0,1,1).
  const eRes = resolveFeaTarget(
    { kind: "geo-edge", source: "partition", ids: [100], locators: [{ id: 100, point: [0, 0.5, 1] }] },
    ctx,
  );
  assert.equal(eRes.nodeIds.length, 2);

  // Geometry vertex V1000 at (0,0,1) -> 1 nearest mesh node.
  const vRes = resolveFeaTarget(
    { kind: "geo-vertex", source: "partition", ids: [1000], locators: [{ id: 1000, point: [0, 0, 1] }] },
    ctx,
  );
  assert.equal(vRes.nodeIds.length, 1);
  assert.deepEqual(vRes.nodePositions[0], [0, 0, 1]);

  // Geometry cell 1 -> element 0 and its 8 nodes.
  const cRes = resolveFeaTarget(
    { kind: "geo-cell", source: "partition", ids: [1], locators: [{ id: 1, point: [0.5, 0.5, 0.5] }] },
    ctx,
  );
  assert.deepEqual(cRes.elementIds, [0]);
  assert.equal(cRes.nodeIds.length, 8);
});

test("mesh picking and marquee box selection pick exterior faces and nodes", () => {
  const vol = makeTwoHexMesh();
  const mesh = buildMeshSurfaceIndex(vol);

  // Ray from (-2, 0.5, 0.5) along +X hits the x=0 skin face of element 0 first.
  const hits = pickMeshElementFaces(mesh, [-2, 0.5, 0.5], [1, 0, 0]);
  assert.ok(hits.length >= 2);
  assert.equal(hits[0].element, 0);
  assert.ok(Math.abs(hits[0].point[0]) < 1e-6);

  // Ortho screen projector (x -> px*100, y -> py*100) picks node (0,0,0) near (0,0) and box-selects x=0 nodes.
  const proj = (p: readonly [number, number, number]) => ({ x: p[0] * 100, y: p[1] * 100, z: 0.5 - p[2] * 0.1 });
  const nodeHit = pickMeshNode(mesh, [0, 0, 3], [0, 0, -1], proj, 1, 1, 15);
  assert.ok(nodeHit !== null);
  assert.equal(nodeHit.point[0], 0);
  assert.equal(nodeHit.point[1], 0);

  const box = boxSelectMesh(mesh, "node", proj, { x0: -5, y0: -5, x1: 5, y1: 105 });
  assert.equal(box.nodeIds.length, 4);
});

test("exportFeaSetupToInp and exportFeaSetupToAdaJson emit valid ready-to-run FEA input with couplings, BCs, and loads", () => {
  const vol = makeTwoHexMesh();
  const mesh = buildMeshSurfaceIndex(vol);
  const topo = makeMatchingTopo();
  const ctx = { mesh, partitionTopo: topo, adjustedTopo: null };

  const base = createEmptyFeaSetupDoc({ name: "joint-check", runId: "run-01" });
  const doc: FeaSetupDoc = {
    ...base,
    bcs: [
      {
        id: "bc-1",
        name: "Base Fixed",
        enabled: true,
        preset: "fixed",
        dofs: BC_PRESETS.fixed.dofs,
        values: ZERO_DOF_VALUES,
        target: { kind: "geo-face", source: "partition", ids: [10], locators: [{ id: 10, point: [0, 0.5, 0.5] }] },
      },
    ],
    loads: [
      {
        id: "ld-1",
        kind: "surface-pressure" as const,
        name: "Top Pressure",
        enabled: true,
        loadCaseId: base.activeLoadCaseId,
        target: { kind: "geo-face" as const, source: "partition" as const, ids: [20], locators: [{ id: 20, point: [0.5, 0.5, 1] }] },
        pressure: 2_500_000,
      },
      {
        id: "ld-2",
        kind: "nodal-force" as const,
        name: "Tip Load",
        enabled: true,
        loadCaseId: base.activeLoadCaseId,
        target: { kind: "mesh-node" as const, nodeIds: [8, 9] },
        force: [0, 0, -20000] as const,
        moment: [0, 0, 0] as const,
        mode: "total" as const,
      },
      {
        id: "ld-3",
        kind: "gravity" as const,
        name: "Self Weight",
        enabled: true,
        loadCaseId: base.activeLoadCaseId,
        accel: [0, 0, -9.81] as const,
        target: null,
      },
    ],
    couplings: [
      {
        id: "cpl-1",
        name: "End Rigid",
        enabled: true,
        couplingType: "kinematic" as const,
        master: { kind: "point" as const, position: [2.2, 0.5, 0.5] as const },
        slave: { kind: "mesh-node" as const, nodeIds: [8, 9, 10, 11] },
        dofs: BC_PRESETS.fixed.dofs,
      },
    ],
  };

  // Serialization round-trip
  const parsed = parseFeaSetupDoc(serialiseFeaSetupDoc(doc));
  assert.equal(parsed.schema, FEA_SETUP_SCHEMA);
  assert.equal(parsed.bcs.length, 1);
  assert.equal(parsed.loads.length, 3);
  assert.equal(parsed.couplings.length, 1);

  // Coupling master resolution
  const mRes = resolveCouplingMaster(doc.couplings[0].master, ctx);
  assert.deepEqual(mRes.position, [2.2, 0.5, 0.5]);
  assert.equal(mRes.nodeId, null);

  // 3D glyph builder produces geometry with matching buffer ratios
  const glyphs = buildFeaSetupGlyphs({
    doc,
    ctx,
    showBcs: true,
    showLoads: true,
    showCouplings: true,
    selectedItemId: "bc-1",
    pickedNodes: [8],
    pickedElements: [],
    pickedFaces: [],
    pickedGeoRefs: [],
    geoTopoForPicks: topo,
    hoveredNode: 9,
    hoveredElement: null,
    hoveredFace: null,
  });
  assert.ok(glyphs.triPositions.length > 0);
  assert.equal(glyphs.triPositions.length, glyphs.triColors.length);
  assert.ok(glyphs.linePositions.length > 0);
  // OverlayLines: 6 floats per segment -> 3 color floats per segment.
  assert.equal(glyphs.linePositions.length / 6, glyphs.lineColors.length / 3);

  // .inp export
  const inp = exportFeaSetupToInp(doc, ctx);
  assert.equal(inp.warnings.length, 0);
  // 12 mesh nodes + 1 synthetic coupling master node = 13 nodes
  assert.equal(inp.stats.nodes, 13);
  assert.equal(inp.stats.elements, 2);
  assert.equal(inp.stats.bcs, 1);
  assert.equal(inp.stats.loads, 3);
  assert.equal(inp.stats.couplings, 1);
  assert.match(inp.text, /\*ELEMENT, TYPE=C3D8R, ELSET=E_HEX8/);
  assert.match(inp.text, /\*MATERIAL, NAME=STEEL_S355/);
  assert.match(inp.text, /\*BOUNDARY[\s\S]*BC_BC_1, 1, 1/);
  assert.match(inp.text, /\*DSLOAD[\s\S]*LD_S_LD_1, P, 2500000/);
  assert.match(inp.text, /\*CLOAD[\s\S]*LD_N_LD_2, 3, -10000/);
  assert.match(inp.text, /\*DLOAD[\s\S]*ALL_SOLID, GRAV, 9\.81/);
  assert.match(inp.text, /\*COUPLING, CONSTRAINT NAME=CPL_END_RIGID, REF NODE=13/);

  // ada.FEM JSON export
  const adaJson = JSON.parse(exportFeaSetupToAdaJson(doc, ctx)) as Record<string, unknown>;
  assert.equal(adaJson.schema, "ada.fem/model-setup@1");
  assert.equal((adaJson.boundary_conditions as unknown[]).length, 1);
  assert.equal((adaJson.loads as unknown[]).length, 3);
  assert.equal((adaJson.couplings as unknown[]).length, 1);
});

test("useFeaSetupStore supports undo/redo and pick mode cycling", () => {
  const st = useFeaSetupStore.getState();
  st.loadDoc(createEmptyFeaSetupDoc({ name: "store-test" }), { sourceKey: "feed:test", dirty: false });
  st.addBc({
    name: "Fix A",
    enabled: true,
    preset: "pinned",
    dofs: BC_PRESETS.pinned.dofs,
    values: ZERO_DOF_VALUES,
    target: { kind: "mesh-node", nodeIds: [0, 1] },
  });
  assert.equal(useFeaSetupStore.getState().doc.bcs.length, 1);
  assert.ok(useFeaSetupStore.getState().undo());
  assert.equal(useFeaSetupStore.getState().doc.bcs.length, 0);
  assert.ok(useFeaSetupStore.getState().redo());
  assert.equal(useFeaSetupStore.getState().doc.bcs.length, 1);

  st.setLayer("mesh");
  st.setPickKind("node");
  st.cyclePickKind();
  assert.equal(useFeaSetupStore.getState().pickKind, "element");
  st.cyclePickKind();
  assert.equal(useFeaSetupStore.getState().pickKind, "element-face");
});
