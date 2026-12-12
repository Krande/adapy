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
import type { MeshElementInfo } from "./meshQuality";

export const ID_PREFIX = { solid: "C", face: "F", edge: "E", vertex: "V" } as const;

export function entityId(ref: Pick<TopoRef, "kind" | "id">): string {
  return `${ID_PREFIX[ref.kind]}${ref.id}`;
}

const num = (v: number) => String(+v.toPrecision(6));
const numShort = (v: number) => String(Number(v.toFixed(3)));
export const fmtPoint = (p: Vec3) => `(${p.map(num).join(", ")})`;
export const fmtPointCompact = (p: Vec3) => `(${p.map(numShort).join(", ")})`;

/** Shorten a long prefixed body/plate name (e.g. `PREFIX_PART02` -> `PART02`) for compact refs. */
export function shortBodyName(name: string): string {
  const colon = name.indexOf(":");
  const body = colon >= 0 ? name.slice(0, colon) : name;
  const suffix = colon >= 0 ? name.slice(colon) : "";
  const under = body.lastIndexOf("_");
  if (under >= 6 && under < body.length - 1) return body.slice(under + 1) + suffix;
  return name;
}

/** Shorten a timestamped run/asset name (e.g. `20261211-120628_run-39` -> `run-39`). */
export function shortAssetName(asset: string): string {
  return asset.replace(/^\d{8}-\d{6}_/, "");
}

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
export function referenceLine(
  index: TopoIndex,
  ref: Pick<TopoRef, "kind" | "id">,
  technique?: (cell: number) => string | undefined,
  compact = false,
): string {
  const id = Number(ref.id);
  const name = entityId(ref);
  if (compact) {
    switch (ref.kind) {
      case "solid": {
        const c = index.cell(id);
        if (!c) return `${name} (missing)`;
        const plates = sourcesOf(c.attrs).map(shortBodyName);
        return `${name}${plates.length ? ` (${plates.join(",")})` : ""} @${fmtPointCompact(c.point)}`;
      }
      case "face": {
        const f = index.face(id);
        if (!f) return `${name} (missing)`;
        const plates = f.plates.map(shortBodyName);
        return `${name}${plates.length ? ` (${plates.join(",")})` : ""} @${fmtPointCompact(f.point)}${f.normal ? ` n${fmtPointCompact(f.normal)}` : ""}`;
      }
      case "edge": {
        const e = index.edge(id);
        if (!e) return `${name} (missing)`;
        return `${name}${e.mid ? ` mid${fmtPointCompact(e.mid)}` : ""} ${e.faces.map((f) => `F${f}`).join(",")}`;
      }
      case "vertex": {
        const v = index.model.vertices.find((x) => x.id === id);
        return v ? `${name} @${fmtPointCompact(v.p)}` : `${name} (missing)`;
      }
    }
  }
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
export function copyReference(
  asset: string,
  index: TopoIndex,
  refs: readonly Pick<TopoRef, "kind" | "id">[],
  technique?: (cell: number) => string | undefined,
  compact = false,
): string {
  const head = compact
    ? `[${shortAssetName(asset)}]`
    : `partition ${asset}${index.model.build ? ` build ${index.model.build}` : ""}:`;
  const lines = refs.map((r) => referenceLine(index, r, technique, compact));
  if (lines.length === 0) return compact ? head : head.slice(0, -1);
  return lines.length === 1 ? `${head} ${lines[0]}` : [head, ...lines].join("\n");
}

/** The asset name a reference names: the document key's file name without the suffix. */
export function assetName(key: string): string {
  const base = key.slice(key.lastIndexOf("/") + 1);
  return base.replace(/\.partition\.json$/i, "").replace(/\.[a-z0-9]+$/i, "");
}

/** A compact or full clipboard reference for a picked mesh element (with quality metrics). */
export function elementReferenceLine(asset: string, index: TopoIndex | null, el: MeshElementInfo, compact = false): string {
  const fmtQ = (v: number) => (Number.isFinite(v) ? String(+v.toPrecision(4)) : "—");
  const plates = index?.cell(el.cell) ? sourcesOf(index.cell(el.cell)!.attrs) : [];
  if (compact) {
    const pStr = plates.length ? ` ${plates.map(shortBodyName).join(",")}` : "";
    return `[${shortAssetName(asset)}] elem E${el.element} (${el.type}, C${el.cell}${pStr}) @${fmtPointCompact(el.centroid)} SJ=${fmtQ(el.sj)} AR=${fmtQ(el.ar)}${el.inverted ? " INVERTED" : ""}`;
  }
  const head = `partition ${asset}${index?.model.build ? ` build ${index.model.build}` : ""}:`;
  const lbl = el.label !== null ? ` (label ${el.label})` : "";
  const pStr = plates.length ? `, plate ${plates.join(", ")}` : "";
  return `${head} element E${el.element}${lbl} (${el.type}, cell C${el.cell}${pStr}) at ${fmtPoint(el.centroid)} SJ ${fmtQ(el.sj)} AR ${fmtQ(el.ar)}${el.inverted ? " inverted" : ""}`;
}
