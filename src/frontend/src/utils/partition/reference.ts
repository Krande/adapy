// What the query panel says about a picked entity, and the "Copy reference" text (Ctrl+Shift+C):
// a compact, unambiguous reference to the selection for pasting into a chat or an issue, e.g.
//
//   partition joint-a build 9f3c: cell C12 (plate P07) at (0.256, 0.4, 0.2) sweep
//   edge E345 mid (0.1, 0.2, 0) on faces F88, F91
//   face F91 (cells C12|C40, internal, plates P07, P09) at (0.1, 0.2, 0) n (0, 0, 1)
//
// Ids (C/F/E/V + number) are the build's (`ada.topo@1`); the coordinates are the entity's
// LOCATOR, which still finds it after a rebuild. Nothing goes in beyond what the partition asset
// holds: its name, build, ids, plates (its sources) and coordinates.
//
// No stores, no three.js: node-testable.

import type { TopoIndex } from "@/topo/model";
import { sourcesOf } from "@/topo/queries";
import type { TopoRef, Vec3 } from "@/topo/ref";

export const ID_PREFIX = { solid: "C", face: "F", edge: "E", vertex: "V" } as const;

export function entityId(ref: Pick<TopoRef, "kind" | "id">): string {
  return `${ID_PREFIX[ref.kind]}${ref.id}`;
}

const num = (v: number) => String(+v.toPrecision(6));
export const fmtPoint = (p: Vec3) => `(${p.map(num).join(", ")})`;

/** The entities adjacent to `ref`: cells <-> faces <-> edges <-> vertices. */
export interface Adjacency {
  readonly cells: number[];
  readonly faces: number[];
  readonly edges: number[];
  readonly vertices: number[];
}

export function adjacency(index: TopoIndex, ref: Pick<TopoRef, "kind" | "id">): Adjacency {
  const id = Number(ref.id);
  const m = index.model;
  const uniq = (xs: Iterable<number>) => [...new Set(xs)].sort((a, b) => a - b);
  switch (ref.kind) {
    case "solid": {
      const faces = m.faces.filter((f) => f.cells.includes(id));
      const edges = uniq(faces.flatMap((f) => f.edges));
      return {
        cells: uniq(faces.flatMap((f) => f.cells).filter((c) => c !== id)),
        faces: faces.map((f) => f.id),
        edges,
        vertices: uniq(edges.flatMap((e) => index.edge(e)?.verts ?? [])),
      };
    }
    case "face": {
      const f = index.face(id);
      return { cells: f ? [...f.cells] : [], faces: [], edges: f ? [...f.edges] : [], vertices: uniq((f?.edges ?? []).flatMap((e) => index.edge(e)?.verts ?? [])) };
    }
    case "edge": {
      const e = index.edge(id);
      const faces = e ? [...e.faces] : [];
      return { cells: uniq(faces.flatMap((f) => index.face(f)?.cells ?? [])), faces, edges: [], vertices: e ? [...e.verts] : [] };
    }
    case "vertex": {
      const edges = m.edges.filter((e) => e.verts.includes(id)).map((e) => e.id);
      const faces = uniq(edges.flatMap((e) => index.edge(e)?.faces ?? []));
      return { cells: uniq(faces.flatMap((f) => index.face(f)?.cells ?? [])), faces, edges, vertices: [] };
    }
  }
}

/** One entity's line of the reference. */
export function referenceLine(index: TopoIndex, ref: Pick<TopoRef, "kind" | "id">, technique?: (cell: number) => string | undefined): string {
  const id = Number(ref.id);
  const name = entityId(ref);
  switch (ref.kind) {
    case "solid": {
      const c = index.cell(id);
      if (!c) return `${name} (not in this build)`;
      const plates = sourcesOf(c.attrs);
      const t = technique?.(id) ?? (typeof c.attrs.technique === "string" ? c.attrs.technique : undefined);
      return `cell ${name}${plates.length ? ` (plate ${plates.join(", ")})` : ""} at ${fmtPoint(c.point)}${t ? ` ${t}` : ""}`;
    }
    case "face": {
      const f = index.face(id);
      if (!f) return `${name} (not in this build)`;
      const cells = f.cells.map((c) => `C${c}`).join("|");
      const plates = f.plates.length ? `, plates ${f.plates.join(", ")}` : "";
      return `face ${name} (cell${f.cells.length > 1 ? "s" : ""} ${cells}, ${f.kind}${plates}) at ${fmtPoint(f.point)}${f.normal ? ` n ${fmtPoint(f.normal)}` : ""}`;
    }
    case "edge": {
      const e = index.edge(id);
      if (!e) return `${name} (not in this build)`;
      return `edge ${name}${e.mid ? ` mid ${fmtPoint(e.mid)}` : ""} on face${e.faces.length > 1 ? "s" : ""} ${e.faces.map((f) => `F${f}`).join(", ")}${e.seed ? ` seed n=${e.seed.n}` : ""}`;
    }
    case "vertex": {
      const v = index.model.vertices.find((x) => x.id === id);
      return v ? `vertex ${name} at ${fmtPoint(v.p)}` : `${name} (not in this build)`;
    }
  }
}

/** The clipboard text for `refs`: a header, then one line per entity (one line in all for one). */
export function copyReference(asset: string, index: TopoIndex, refs: readonly Pick<TopoRef, "kind" | "id">[], technique?: (cell: number) => string | undefined): string {
  const head = `partition ${asset}${index.model.build ? ` build ${index.model.build}` : ""}:`;
  const lines = refs.map((r) => referenceLine(index, r, technique));
  if (lines.length === 0) return head.slice(0, -1);
  return lines.length === 1 ? `${head} ${lines[0]}` : [head, ...lines].join("\n");
}

/** The asset name a reference names: the document key's file name without the suffix. */
export function assetName(key: string): string {
  const base = key.slice(key.lastIndexOf("/") + 1);
  return base.replace(/\.partition\.json$/i, "").replace(/\.[a-z0-9]+$/i, "");
}
