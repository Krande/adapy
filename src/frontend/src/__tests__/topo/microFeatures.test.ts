// Micro-features from a run's report: cell ids used as they are (unified runs) or mapped through
// attrs.partition_id (older runs), unknown ids dropped, the quick actions' journal ops.
// Synthetic boxes only.

import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { deriveTopology } from "@/topo/derive";
import { indexTopo } from "@/topo/model";
import { controlFace, microActions, microCounts, microFaces, parseMicroFeatures, resolveBody } from "@/utils/partition/microFeatures";

import { boxSoup, THREE_CELLS } from "./synthetic";

// Partition ids 10, 11, 12 for topology cells 0, 1, 2.
const index = indexTopo(deriveTopology(THREE_CELLS.map((b, i) => ({ id: i, name: `cell:${i}`, positions: boxSoup(b), attrs: { sources: [`job_plate_${i}`], partition_id: 10 + i } })), { owner: "o" }));
const smallFace = index.model.faces.find((f) => f.cells.length === 1 && f.cells[0] === 1 && f.normal && Math.abs(f.normal[1]) === 1)!;
const micro_features = [
  { kind: "face", faces: [smallFace.id], cells: [11], size: 2e-5, bodies: ["plate_1"], locator: [1.5, 0, 0.5], reason: "face 0.02 mm wide" },
  { kind: "vertex_pair", vertices: [0, 1], cells: [], faces: [], size: 5e-6, bodies: [], locator: [0, 0, 0], reason: "two vertices 5 µm apart" },
  { kind: "edge", edges: [9999], cells: [99], faces: [], locator: [0, 0, 0], reason: "unknown ids" },
];

describe("parseMicroFeatures", () => {
  it("is null without the field; maps partition cell ids (older run); drops ids not in the build", () => {
    assert.equal(parseMicroFeatures({}, index), null);
    const items = parseMicroFeatures({ micro_features } as never, index)!;
    assert.equal(items.length, 3);
    assert.deepEqual(items[0].cells, [1]);
    assert.deepEqual(items[0].faces, [smallFace.id]);
    assert.deepEqual(items[2].cells, []);
    assert.deepEqual(items[2].edges, []);
    assert.deepEqual(microCounts(items), { face: 1, vertex_pair: 1, edge: 1 });
    assert.ok(microFaces(items, index).has(smallFace.id));
    // An edge item's faces are its neighbours, not micro.
    const big = index.model.faces.find((f) => f.id !== smallFace.id)!;
    const withEdge = parseMicroFeatures({ micro_features: [{ kind: "edge", edges: [big.edges[0]], faces: [big.id], cells: [] }] } as never, index)!;
    assert.equal(microFaces(withEdge, index).size, 0);
  });

  it("a unified run uses the cell ids as they are", () => {
    const items = parseMicroFeatures({ cell_ids: { space: "topology", unified: true }, micro_features: [{ kind: "face", cells: [1], faces: [] }] } as never, index)!;
    assert.deepEqual(items[0].cells, [1]);
  });
});

describe("the quick actions", () => {
  it("Cut off and Flush act against the largest neighbouring face; Fill gap at the locator; Ignore one body", () => {
    const items = parseMicroFeatures({ micro_features } as never, index)!;
    const flagged = microFaces(items, index);
    const control = controlFace(items[0], index, flagged)!;
    assert.notEqual(control, smallFace.id);
    assert.ok(index.face(control)!.edges.some((e) => smallFace.edges.includes(e)));
    const bodies = ["job_plate_0", "job_plate_1", "job_plate_2"];
    const a = microActions("run-1", items[0], index, flagged, bodies);
    assert.equal(a.cutOff!.op, "trim_by_plane");
    assert.equal((a.cutOff!.params.control as { face: string }).face, `F${control}`);
    assert.equal(a.fuse!.op, "make_coplanar");
    assert.equal(a.fillGap, null);
    assert.equal(a.ignoreBody, "job_plate_1");
    const b = microActions("run-1", items[1], index, flagged, bodies);
    assert.equal(b.fillGap!.op, "fill_crevice");
    assert.equal(b.cutOff, null);
    assert.equal(resolveBody("plate", bodies), null);
  });
});
