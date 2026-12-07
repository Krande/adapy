// Adapter: a GLB with ONE NODE PER CELL (what the partition pipeline writes next to its
// `partition@1` document) -> per-cell triangle soups for `deriveTopology`.
//
// A cell node is named `<anything>/<cellId>/<technique>` (the pipeline's naming), or
// `cell:<cellId>` (the topology GLB's); any other name gets the node's order as its id.

import type { CellMeshInput } from "../derive";
import { primitiveSoup, walkNodes, type Glb } from "../glb";

export interface ParsedCellName {
  readonly id: number | null;
  readonly technique: string | null;
}

export function parseCellNodeName(name: string | undefined): ParsedCellName {
  if (!name) return { id: null, technique: null };
  const tagged = /^cell:(\d+)$/.exec(name);
  if (tagged) return { id: Number(tagged[1]), technique: null };
  const parts = name.split("/");
  if (parts.length >= 2) {
    const last = parts[parts.length - 1];
    const prev = parts[parts.length - 2];
    if (/^\d+$/.test(prev) && /^[a-z_]+$/i.test(last)) return { id: Number(prev), technique: last.toLowerCase() };
    if (/^\d+$/.test(last)) return { id: Number(last), technique: null };
  }
  return { id: null, technique: null };
}

/** Every node that draws triangles, as one cell. Primitives of a node are concatenated. */
export function cellMeshesFromGlb(glb: Glb): CellMeshInput[] {
  const out: CellMeshInput[] = [];
  const taken = new Set<number>();
  let order = 0;
  for (const { node, world } of walkNodes(glb)) {
    if (node.mesh === undefined) continue;
    const mesh = glb.json.meshes?.[node.mesh];
    if (!mesh) continue;
    const soups = mesh.primitives.filter((p) => (p.mode ?? 4) === 4 && p.attributes.POSITION !== undefined).map((p) => primitiveSoup(glb, p, world));
    if (!soups.length) continue;
    const total = soups.reduce((s, a) => s + a.length, 0);
    const positions = new Float32Array(total);
    let at = 0;
    for (const s of soups) {
      positions.set(s, at);
      at += s.length;
    }
    const parsed = parseCellNodeName(node.name ?? mesh.name);
    let id = parsed.id ?? order;
    while (taken.has(id)) id = Math.max(...taken) + 1;
    taken.add(id);
    order++;
    out.push({ id, name: node.name ?? mesh.name ?? `cell ${id}`, positions, attrs: parsed.technique ? { technique: parsed.technique } : {} });
  }
  return out;
}
