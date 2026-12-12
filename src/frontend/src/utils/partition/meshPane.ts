// What the "Hex mesh" pane draws from a run's volume mesh (`mesh.vol.bin`, meshVol.ts): per meshed
// cell, the skin of its elements (the element faces no other element of the same cell shares) as
// one body of shaded triangles, and the element edges on that skin as one merged set of line
// segments. Quadratic elements (hex20, wedge15, tet10) draw each edge through its mid-side node
// (two segments), and a curved quadratic face is shaded through its mid-side nodes too, so the
// lines lie on the shading. Plus the element counts per type for the pane's header. Pure.

import type { TopoIndex } from "@/topo/model";
import type { StudioBody } from "@/topo/studioGlb";
import { CORNERS, MID_EDGES, type ElementType, type MeshBlock, type MeshVol } from "./meshVol";
import { meshNodeName } from "./studioPanes";
import { entityId } from "./reference";

type Family = "hex" | "wedge" | "pyramid" | "tet";
const familyOf = (t: ElementType): Family =>
  t.startsWith("hex") ? "hex" : t.startsWith("wedge") ? "wedge" : t.startsWith("pyramid") ? "pyramid" : "tet";
const NPE: Readonly<Record<ElementType, number>> = { hex8: 8, hex20: 20, wedge6: 6, wedge15: 15, pyramid5: 5, pyramid13: 13, tet4: 4, tet10: 10 };

/** Each family's faces by local corner, outward for a valid element (gmsh order). */
const FACES: Readonly<Record<Family, readonly (readonly number[])[]>> = {
  hex: [[0, 3, 2, 1], [4, 5, 6, 7], [0, 1, 5, 4], [1, 2, 6, 5], [2, 3, 7, 6], [3, 0, 4, 7]],
  wedge: [[0, 2, 1], [3, 4, 5], [0, 1, 4, 3], [1, 2, 5, 4], [2, 0, 3, 5]],
  pyramid: [[0, 3, 2, 1], [0, 1, 4], [1, 2, 4], [2, 3, 4], [3, 0, 4]],
  tet: [[0, 2, 1], [0, 1, 3], [1, 2, 3], [2, 0, 3]],
};

/** The local node in the middle of the edge between local corners `a` and `b` (null on a linear
 *  element, or when a-b is not an edge). */
export function midNode(type: ElementType, a: number, b: number): number | null {
  if (NPE[type] === CORNERS[type]) return null;
  const k = (MID_EDGES.gmsh[type] ?? []).findIndex(([x, y]) => (x === a && y === b) || (x === b && y === a));
  return k < 0 ? null : CORNERS[type] + k;
}

/** Partition cell id -> topology cell id, from the topology cells' `attrs.partition_id` (what the
 *  loader matched by locator); null when every cell keeps its id. */
export function partitionIdMap(index: TopoIndex): [number, number][] | null {
  const out: [number, number][] = [];
  let moved = false;
  for (const c of index.model.cells) {
    const pid = c.attrs.partition_id;
    if (typeof pid !== "number") continue;
    out.push([pid, c.id]);
    if (pid !== c.id) moved = true;
  }
  return moved ? out : null;
}

/** Element counts per type, in the order the types first appear. */
export function meshTypeCounts(vol: MeshVol): [ElementType, number][] {
  const out = new Map<ElementType, number>();
  for (const b of vol.blocks) out.set(b.type, (out.get(b.type) ?? 0) + b.count);
  return [...out];
}

/** "45,988 hex20 · 13,176 wedge15" */
export function formatTypeCounts(counts: readonly [string, number][]): string {
  return counts.map(([t, n]) => `${n.toLocaleString("en-US")} ${t}`).join(" · ");
}

/** The cells the mesh has elements for. */
export function meshedCells(vol: MeshVol): Set<number> {
  return new Set(vol.blocks.filter((b) => b.count > 0).map((b) => b.cell));
}

export interface MeshPaneCell {
  readonly cell: number;
  /** Shaded skin, triangle soup (9 floats per triangle), model coordinates. */
  readonly positions: Float32Array;
  /** Element edges on the skin, 6 floats per segment. */
  readonly edges: Float32Array;
  readonly elements: number;
  readonly types: readonly ElementType[];
}

/** One skin face: the block, the element's local index and the face's local corners. */
interface SkinFace {
  readonly block: MeshBlock;
  readonly local: number;
  readonly face: readonly number[];
}

/** Per meshed cell: its skin's triangles and the element edges on it. */
export function meshPaneCells(vol: MeshVol): MeshPaneCell[] {
  const byCell = new Map<number, MeshBlock[]>();
  for (const b of vol.blocks) if (b.count) (byCell.get(b.cell) ?? byCell.set(b.cell, []).get(b.cell)!).push(b);
  const out: MeshPaneCell[] = [];
  for (const [cell, blocks] of byCell) {
    const skin = cellSkin(blocks);
    out.push({
      cell,
      positions: skinTriangles(vol.nodes, skin),
      edges: skinEdges(vol.nodes, skin),
      elements: blocks.reduce((n, b) => n + b.count, 0),
      types: [...new Set(blocks.map((b) => b.type))],
    });
  }
  return out;
}

function cellSkin(blocks: readonly MeshBlock[]): SkinFace[] {
  const seen = new Map<string, SkinFace | null>();
  for (const block of blocks) {
    const npe = NPE[block.type];
    const faces = FACES[familyOf(block.type)];
    for (let i = 0; i < block.count; i++) {
      const base = i * npe;
      for (const face of faces) {
        const key = face.map((k) => block.conn[base + k]).sort((x, y) => x - y).join(",");
        seen.set(key, seen.has(key) ? null : { block, local: i, face });
      }
    }
  }
  return [...seen.values()].filter((f): f is SkinFace => f !== null);
}

/** The global node of local node `k` of a face's element. */
const nodeOf = (f: SkinFace, k: number) => f.block.conn[f.local * NPE[f.block.type] + k];

/** The face's boundary loop, global nodes: corner, mid, corner, mid... (corners only when linear). */
function boundary(f: SkinFace): number[] {
  const out: number[] = [];
  const n = f.face.length;
  for (let j = 0; j < n; j++) {
    const a = f.face[j];
    const b = f.face[(j + 1) % n];
    out.push(nodeOf(f, a));
    const m = midNode(f.block.type, a, b);
    if (m !== null) out.push(nodeOf(f, m));
  }
  return out;
}

function skinEdges(nodes: Float64Array, skin: readonly SkinFace[]): Float32Array {
  const seen = new Set<string>();
  const seg: number[] = [];
  const put = (a: number, b: number) => seg.push(nodes[a * 3], nodes[a * 3 + 1], nodes[a * 3 + 2], nodes[b * 3], nodes[b * 3 + 1], nodes[b * 3 + 2]);
  for (const f of skin) {
    const n = f.face.length;
    for (let j = 0; j < n; j++) {
      const a = f.face[j];
      const b = f.face[(j + 1) % n];
      const ga = nodeOf(f, a);
      const gb = nodeOf(f, b);
      const key = ga < gb ? `${ga},${gb}` : `${gb},${ga}`;
      if (seen.has(key)) continue;
      seen.add(key);
      const m = midNode(f.block.type, a, b);
      if (m === null) put(ga, gb);
      else {
        const gm = nodeOf(f, m);
        put(ga, gm);
        put(gm, gb);
      }
    }
  }
  return new Float32Array(seg);
}

/** Whether a quadratic face's mid-side nodes sit off the straight corner-to-corner chords. */
function curved(nodes: Float64Array, loop: readonly number[]): boolean {
  for (let j = 1; j < loop.length; j += 2) {
    const a = loop[j - 1];
    const m = loop[j];
    const b = loop[(j + 1) % loop.length];
    let d2 = 0;
    let l2 = 0;
    for (let k = 0; k < 3; k++) {
      const mid = (nodes[a * 3 + k] + nodes[b * 3 + k]) / 2;
      d2 += (nodes[m * 3 + k] - mid) ** 2;
      l2 += (nodes[b * 3 + k] - nodes[a * 3 + k]) ** 2;
    }
    if (d2 > 1e-6 * l2) return true;
  }
  return false;
}

function skinTriangles(nodes: Float64Array, skin: readonly SkinFace[]): Float32Array {
  const out: number[] = [];
  const tri = (a: number, b: number, c: number) => {
    for (const n of [a, b, c]) out.push(nodes[n * 3], nodes[n * 3 + 1], nodes[n * 3 + 2]);
  };
  for (const f of skin) {
    const quadratic = midNode(f.block.type, f.face[0], f.face[1]) !== null;
    const loop = quadratic ? boundary(f) : f.face.map((k) => nodeOf(f, k));
    if (quadratic && curved(nodes, loop)) {
      // A corner triangle at each corner, then the polygon of the mid-side nodes as a fan.
      const n = loop.length;
      for (let j = 0; j < n; j += 2) tri(loop[(j - 1 + n) % n], loop[j], loop[j + 1]);
      for (let j = 3; j + 2 < n; j += 2) tri(loop[1], loop[j], loop[j + 2]);
    } else {
      const c = quadratic ? loop.filter((_, j) => j % 2 === 0) : loop;
      for (let k = 1; k + 1 < c.length; k++) tri(c[0], c[k], c[k + 1]);
    }
  }
  return new Float32Array(out);
}

/** The mesh pane's bodies: one per meshed cell, `mesh:<cell id>`, in a neutral grey. */
export function meshPaneBodies(cells: readonly MeshPaneCell[]): StudioBody[] {
  return cells.map((c) => ({
    name: meshNodeName(c.cell),
    positions: c.positions,
    color: [0.72, 0.74, 0.77] as const,
    metadata: { type: "Mesh block", id: entityId({ kind: "solid", id: c.cell }), elements: c.elements, element_types: c.types.join(", "), source: "mesh.vol.bin" },
  }));
}

/** The element edges of the cells in `keep` (all when null), merged into one buffer. */
export function mergedEdges(cells: readonly MeshPaneCell[], keep: (cell: number) => boolean): Float32Array {
  let n = 0;
  for (const c of cells) if (keep(c.cell)) n += c.edges.length;
  const out = new Float32Array(n);
  let at = 0;
  for (const c of cells) {
    if (!keep(c.cell)) continue;
    out.set(c.edges, at);
    at += c.edges.length;
  }
  return out;
}
