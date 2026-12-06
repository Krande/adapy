// The partition panes as ordinary Studio models: the GLB layout the Studio loader reads (id
// hierarchy, draw / face ranges, object metadata), the bodies of each pane (input solids keep their
// names and extras), cell colours, and the CPU ray behind pick-through -- synthetic boxes only.
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { describe, it } from "node:test";

import { deriveTopology } from "@/topo/derive";
import { parseGlb, readAccessor } from "@/topo/glb";
import { indexTopo } from "@/topo/model";
import { pickCandidates, pixelRay, rayHits } from "@/topo/pick";
import { encodeStudioGlb } from "@/topo/studioGlb";
import { cellColour, cellsByColour } from "@/utils/partition/cellColours";
import { pointsAlong } from "@/utils/partition/geometry";
import { cellBodies, cellIdOfName, cellsOfPlates, glbBodies, inputBodies, meshBodies, platesOfCells } from "@/utils/partition/studioPanes";
import { TECHNIQUE_COLORS } from "@/utils/partition/technique";
import { LABEL_FONT_PX, layoutLabels, TITLE_FONT_PX, type LabelItem } from "@/utils/partition/labelLayout";

import { boxSoup, glb, THREE_CELLS } from "./synthetic";

const index = indexTopo(
  deriveTopology(
    THREE_CELLS.map((b, i) => ({ id: i, name: `cell:${i}`, positions: boxSoup(b), attrs: { sources: [i < 2 ? "plate_a" : "plate_b"], technique: i === 1 ? "free" : "sweep" } })),
    { owner: "feed:r1" },
  ),
);

/** A plain GLB, one node per body with its own name and extras (what a publisher may write). */
function plainInputGlb(): Uint8Array {
  const a = boxSoup([0, 0, 0, 2, 1, 1]);
  const b = boxSoup([2, 0, 0, 3, 1, 1]);
  const bytes = [a, b].map((p) => new Uint8Array(p.buffer.slice(0)));
  return glb(
    {
      asset: { version: "2.0" },
      scene: 0,
      scenes: [{ nodes: [0, 1] }],
      nodes: [
        { name: "plate_a", mesh: 0, extras: { material: "S355" } },
        { name: "plate_b", mesh: 1 },
      ],
      meshes: [{ primitives: [{ attributes: { POSITION: 0 } }] }, { primitives: [{ attributes: { POSITION: 1 } }] }],
      accessors: [
        { bufferView: 0, componentType: 5126, count: a.length / 3, type: "VEC3" },
        { bufferView: 1, componentType: 5126, count: b.length / 3, type: "VEC3" },
      ],
      bufferViews: [
        { buffer: 0, byteOffset: 0, byteLength: bytes[0].length },
        { buffer: 0, byteOffset: bytes[0].length, byteLength: bytes[1].length },
      ],
      buffers: [{ byteLength: bytes[0].length + bytes[1].length }],
    },
    bytes,
  );
}

describe("the Studio model layout", () => {
  it("writes the id hierarchy, draw and face ranges, and the object metadata", () => {
    const bodies = cellBodies(index, new Map([[2, { technique: "structured" }]]));
    const g = parseGlb(encodeStudioGlb(bodies, { rootName: "Partitioned solid", assemblyGuid: "partition-x" }));
    const ex = g.json.scenes![0].extras as Record<string, Record<string, unknown>>;
    assert.deepEqual(ex.id_hierarchy["0"], ["Partitioned solid", "*"]);
    assert.deepEqual(ex.id_hierarchy["2"], ["cell:1", "0"]);
    const draw = ex.draw_ranges_node0 as Record<string, [number, number]>;
    assert.deepEqual(draw["1"], [0, 36]);
    assert.deepEqual(draw["2"], [36, 36]);
    const faces = ex.face_ranges_node0 as Record<string, [number, number, number, number][]>;
    assert.equal(faces["1"].reduce((s, r) => s + r[1], 0), 36);
    const internal = index.model.faces.find((f) => f.kind === "internal")!;
    // The internal face's id is in the face ranges of both of its cells.
    for (const c of internal.cells) assert.ok(faces[String(c + 1)].some((r) => r[2] === internal.id));
    const ext = (g.json as unknown as { extensions: { ADA_EXT_data: { assembly_guid: string; design_objects: { object_metadata: Record<string, Record<string, unknown>> }[] } } }).extensions.ADA_EXT_data;
    assert.equal(ext.assembly_guid, "partition-x");
    const meta = ext.design_objects[0].object_metadata;
    assert.equal(meta["cell:2"].technique, "structured");
    assert.equal(meta["cell:1"].plate, "plate_a");
    assert.equal(meta["cell:0"].id, "C0");
    const pos = readAccessor(g, 1);
    assert.equal(pos.length, 3 * 36 * 3);
  });

  it("keeps the input solids' names and extras, with type and cell count", () => {
    const result = { sources: { plate_a: { kind: "plate", thickness: 0.02 } } } as never;
    const bodies = inputBodies(plainInputGlb(), index, result);
    assert.deepEqual(bodies.map((b) => b.name), ["plate_a", "plate_b"]);
    assert.deepEqual(bodies[0].metadata, { type: "Plate", thickness: 0.02, material: "S355", partition_cells: 2 });
    assert.equal(bodies[1].metadata!.type, "Solid");
    // Without input.glb: the cells merged per plate.
    const merged = inputBodies(null, index, null);
    assert.deepEqual(merged.map((b) => [b.name, b.positions.length / 9]), [["plate_a", 24], ["plate_b", 12]]);
  });

  it("links plates and cells both ways; names map to cell ids", () => {
    assert.deepEqual(cellsOfPlates(index, ["plate_a"]), [0, 1]);
    assert.deepEqual(platesOfCells(index, [2]), ["plate_b"]);
    assert.equal(cellIdOfName("cell:12"), 12);
    assert.equal(cellIdOfName("plate_a"), null);
  });

  it("colours cells by technique (Abaqus) and groups them per colour", () => {
    const s = { index, choice: "technique" as const, overrides: new Map(), fallback: "none" };
    assert.equal(cellColour(s, 0), TECHNIQUE_COLORS.sweep);
    assert.equal(cellColour(s, 1), TECHNIQUE_COLORS.unmeshable);
    assert.deepEqual([...cellsByColour(s, [0, 1, 2]).values()], [[0, 2], [1]]);
  });
});

describe("pick-through on the topology", () => {
  it("a ray along x crosses every cell; both sides of an interface are one face", () => {
    const hits = rayHits(index, [-1, 0.3, 0.6], [1, 0, 0]);
    assert.equal(hits.length, 6);
    assert.deepEqual(pickCandidates(index, hits, "solid").map((r) => r.id), [0, 1, 2]);
    assert.equal(pickCandidates(index, hits, "face").length, 4);
    // A section plane keeping x <= 1.5 cuts the far hits away.
    assert.equal(rayHits(index, [-1, 0.3, 0.6], [1, 0, 0], undefined, (p) => p[0] <= 1.5).length, 3);
    assert.equal(rayHits(index, [-1, 0.3, 0.6], [1, 0, 0], new Set([2])).length, 2);
  });

  it("the ray through the view's centre runs from the eye to the target", () => {
    const r = pixelRay({ eye: [0, -10, 0], target: [0, 0, 0], up: [0, 0, 1], fovDeg: 40 }, 50, 50, 100, 100);
    assert.deepEqual(r.dir.map((v) => +v.toFixed(9)), [0, 1, 0]);
    const right = pixelRay({ eye: [0, -10, 0], target: [0, 0, 0], up: [0, 0, 1], fovDeg: 40 }, 100, 50, 100, 100);
    assert.ok(right.dir[0] > 0);
  });

  it("seed ticks divide an edge evenly", () => {
    assert.deepEqual(pointsAlong(new Float32Array([0, 0, 0, 4, 0, 0]), 4), [[1, 0, 0], [2, 0, 0], [3, 0, 0]]);
  });
});

describe("labels are HTML in CSS pixels (regression: world-sized sprites blew up on click / fit)", () => {
  const items: LabelItem[] = [
    { text: "C12", kind: "solid", world: [0, 0, 0] },
    { text: "E3", kind: "edge", world: [1, 0, 0] },
    { text: "Partitioned solid", kind: "title", world: [0, 1, 0] },
    { text: "behind", kind: "vertex", world: [5, 5, 5] },
  ];
  // A pinhole projection at two zoom levels; the last point is behind the camera.
  const projector = (zoom: number) => (w: Float32Array, n: number, out: Float32Array) => {
    for (let i = 0; i < n; i++) {
      const behind = w[i * 3] === 5;
      out[i * 3] = behind ? NaN : 400 + w[i * 3] * zoom;
      out[i * 3 + 1] = 300 - w[i * 3 + 1] * zoom;
      out[i * 3 + 2] = 0.5;
    }
    return { width: 800, height: 600 };
  };

  it("keep one font size whatever the zoom; only their positions move", () => {
    const near = layoutLabels(items, projector(250));
    const far = layoutLabels(items, projector(10));
    assert.deepEqual(near.map((l) => l.fontPx), [LABEL_FONT_PX, LABEL_FONT_PX, TITLE_FONT_PX]);
    assert.deepEqual(far.map((l) => l.fontPx), near.map((l) => l.fontPx));
    assert.notEqual(near[1].x, far[1].x);
    // Off the view or behind the camera: left out.
    assert.equal(near.find((l) => l.text === "behind"), undefined);
    assert.deepEqual(layoutLabels(items, projector(1000)).map((l) => l.text), ["C12"]);
  });

  it("the partition mode draws no label or title as a viewport billboard", () => {
    const dir = path.resolve(import.meta.dirname, "..", "..", "components", "partition");
    for (const f of fs.readdirSync(dir)) {
      const text = fs.readFileSync(path.join(dir, f), "utf8");
      assert.ok(!/\.billboards\(|textLabelImage/.test(text), `${f} draws labels as billboards`);
    }
  });
});
describe("publisher GLBs in the Studio layout", () => {
  const box = (b: readonly [number, number, number, number, number, number]) => boxSoup(b);

  it("input.glb: bodies by id hierarchy and draw ranges, ADA_EXT_data object metadata wins", () => {
    const bytes = encodeStudioGlb(
      [
        { name: "plate_a", positions: box([0, 0, 0, 2, 1, 1]), color: [1, 0, 0], metadata: { type: "Plate", thickness: 0.03, material: "S355" } },
        { name: "plate_b", positions: box([2, 0, 0, 3, 1, 1]), color: [0, 1, 0] },
      ],
      { rootName: "input", assemblyGuid: "g" },
    );
    assert.deepEqual(glbBodies(bytes).map((b) => [b.name, b.positions.length / 9]), [["plate_a", 12], ["plate_b", 12]]);
    const result = { sources: { plate_a: { kind: "plate", thickness: 0.02 } } } as never;
    const bodies = inputBodies(bytes, index, result);
    assert.deepEqual(bodies[0].metadata, { type: "Plate", thickness: 0.03, material: "S355", partition_cells: 2 });
    assert.equal(bodies[1].metadata!.type, "Solid");
  });

  it("mesh.glb: one block per meshed cell, named mesh:<cell id>", () => {
    const bytes = encodeStudioGlb(
      [
        { name: "mesh:0", positions: box([0, 0, 0, 1, 1, 1]), color: [0.5, 0.5, 0.5], metadata: { elements: 8 } },
        { name: "mesh:2", positions: box([2, 0, 0, 3, 1, 1]), color: [0.5, 0.5, 0.5] },
      ],
      { rootName: "mesh", assemblyGuid: "m" },
    );
    const blocks = meshBodies(bytes);
    assert.deepEqual(blocks.map((b) => b.name), ["mesh:0", "mesh:2"]);
    assert.deepEqual(blocks.map((b) => cellIdOfName(b.name)), [0, 2]);
    assert.equal(blocks[0].metadata!.elements, 8);
    assert.equal(blocks[1].metadata!.id, "C2");
  });
});