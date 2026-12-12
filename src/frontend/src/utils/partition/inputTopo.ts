// The input bodies' topology (a feed run's `input_topo.glb`, `ada.topo@1` with one cell per input
// body) and its STABLE ids: `<body>:F<k>` / `<body>:E<k>` / `<body>:V<k>`, k the entity's index after
// sorting that body's faces / edges / vertices by a rounded geometric key (`ada.cadit.topo_glb.
// assign_input_ids`). The same body gives the same ids in every run, so they can be quoted in
// feedback before anything is partitioned (`params.input_refs` of a journal op).
//
// The input pane picks on this index the way the partition pane picks on the cells' topology; its
// refs carry the owner `inputOwner(key)`, so both live in the one topology selection.
//
// No stores, no three.js: node-testable.

import { isTopoGlb, TOPO_EXTRAS_KEY, topoModelFromGlb } from "@/topo/adapters/topoGlb";
import { parseGlb } from "@/topo/glb";
import { indexTopo, type TopoIndex } from "@/topo/model";
import type { TopoKind, TopoRef, Vec3 } from "@/topo/ref";

import { fmtPoint, fmtPointCompact, shortBodyName } from "./reference";

export const INPUT_TOPO_FILE = "input_topo.glb";
export const ADJUSTED_TOPO_FILE = "input_adjusted_topo.glb";
const TAG = { face: "F", edge: "E", vertex: "V" } as const;
type EntityKind = keyof typeof TAG;

export interface InputTopo {
  readonly owner: string;
  readonly index: TopoIndex;
  /** Stable id by kind and table id. */
  readonly sid: Readonly<Record<EntityKind, ReadonlyMap<number, string>>>;
  /** Table ref by stable id. */
  readonly byId: ReadonlyMap<string, TopoRef>;
  /** The body (input.glb object name) of each cell. */
  readonly bodyOfCell: ReadonlyMap<number, string>;
}

/** The owner of input-pane refs for the partition document `key`. */
export function inputOwner(key: string): string {
  return `input:${key}`;
}

/** The owner of adjusted-pane refs for the partition document `key`. */
export function adjustedOwner(key: string): string {
  return `adjusted:${key}`;
}

export function isInputRef(ref: Pick<TopoRef, "owner"> | null | undefined): boolean {
  return !!ref && (String(ref.owner).startsWith("input:") || String(ref.owner).startsWith("adjusted:"));
}

export function isAdjustedRef(ref: Pick<TopoRef, "owner"> | null | undefined): boolean {
  return !!ref && String(ref.owner).startsWith("adjusted:");
}

type Rec = Record<string, unknown>;

/** Read an `input_topo.glb` (or `input_adjusted_topo.glb`); null when it is not a topology GLB. */
export function loadInputTopo(glb: ArrayBuffer | Uint8Array, key: string, owner: string = inputOwner(key)): InputTopo | null {
  const parsed = parseGlb(glb);
  if (!isTopoGlb(parsed)) return null;
  const model = topoModelFromGlb(parsed, owner);
  const table = (parsed.json.scenes?.[parsed.json.scene ?? 0]?.extras as Rec)[TOPO_EXTRAS_KEY] as Rec;
  const bodyOfCell = new Map<number, string>();
  for (const c of model.cells) {
    const src = c.attrs.sources;
    const body = typeof c.attrs.body === "string" ? c.attrs.body : Array.isArray(src) && typeof src[0] === "string" ? src[0] : `cell${c.id}`;
    bodyOfCell.set(c.id, body);
  }
  const sid = { face: new Map<number, string>(), edge: new Map<number, string>(), vertex: new Map<number, string>() };
  const byId = new Map<string, TopoRef>();
  const rows: Record<EntityKind, unknown> = { face: table.faces, edge: table.edges, vertex: table.vertices };
  for (const kind of Object.keys(TAG) as EntityKind[]) {
    for (const r of (Array.isArray(rows[kind]) ? rows[kind] : []) as Rec[]) {
      const s = (r.attrs as Rec | undefined)?.sid;
      if (typeof s !== "string") continue;
      sid[kind].set(Number(r.id), s);
      byId.set(s, { owner, kind, id: Number(r.id) });
    }
  }
  for (const c of model.cells) byId.set(bodyOfCell.get(c.id)!, { owner, kind: "solid", id: c.id });
  return { owner, index: indexTopo(model), sid, byId, bodyOfCell };
}

/** The body an input ref is on. */
export function bodyOf(it: InputTopo, ref: Pick<TopoRef, "kind" | "id">): string | null {
  const id = Number(ref.id);
  const ix = it.index;
  let cell: number | undefined;
  if (ref.kind === "solid") cell = id;
  else if (ref.kind === "face") cell = ix.face(id)?.cells[0];
  else if (ref.kind === "edge") cell = ix.face(ix.edge(id)?.faces[0] ?? -1)?.cells[0];
  else {
    const e = ix.model.edges.find((x) => x.verts.includes(id));
    cell = e ? ix.face(e.faces[0])?.cells[0] : undefined;
  }
  return cell === undefined ? null : (it.bodyOfCell.get(cell) ?? null);
}

/** The stable id of an input ref (`<body>:F<k>`); the body name for a cell. */
export function inputEntityId(it: InputTopo, ref: Pick<TopoRef, "kind" | "id">): string {
  if (ref.kind === "solid") return it.bodyOfCell.get(Number(ref.id)) ?? `cell${ref.id}`;
  return it.sid[ref.kind as EntityKind].get(Number(ref.id)) ?? `${bodyOf(it, ref) ?? "?"}:${TAG[ref.kind as EntityKind]}?${ref.id}`;
}

/** An input id (`base_plate:F3`, or a body name) -> the ref, or null. Surrounding spaces and a
 *  leading `input ` are ignored. */
export function parseInputId(it: InputTopo, text: string): TopoRef | null {
  const t = text.trim().replace(/^input\s+/i, "");
  return it.byId.get(t) ?? null;
}

/** Every input id in `text` (several separated by spaces, commas or new lines). */
export function parseInputIds(it: InputTopo, text: string): TopoRef[] {
  const out: TopoRef[] = [];
  for (const tok of text.split(/[\s,;]+/)) {
    const r = tok ? parseInputId(it, tok) : null;
    if (r) out.push(r);
  }
  return out;
}

/** A planar face's plane: unit normal n and offset d with n . x = d. */
export function facePlane(it: InputTopo, faceId: number): { n: Vec3; d: number } | null {
  const f = it.index.face(faceId);
  if (!f?.normal) return null;
  const l = Math.hypot(...f.normal) || 1;
  const n: Vec3 = [f.normal[0] / l, f.normal[1] / l, f.normal[2] / l];
  return { n, d: n[0] * f.point[0] + n[1] * f.point[1] + n[2] * f.point[2] };
}

const num = (v: number) => String(+v.toPrecision(6));

/** What Object info shows for an input ref: label / value rows. */
export function inputInfoRows(it: InputTopo, ref: Pick<TopoRef, "kind" | "id">): [string, string][] {
  const id = Number(ref.id);
  const rows: [string, string][] = [["id", inputEntityId(it, ref)], ["body", bodyOf(it, ref) ?? "—"]];
  if (ref.kind === "face") {
    const f = it.index.face(id);
    if (f) {
      rows.push(["surface", f.surface], ["area", num(f.area)]);
      const pl = facePlane(it, id);
      if (pl) rows.push(["normal", fmtPoint(pl.n)], ["plane", `n·x = ${num(pl.d)}`]);
      rows.push(["point", fmtPoint(f.point)]);
    }
  } else if (ref.kind === "edge") {
    const e = it.index.edge(id);
    if (e) {
      rows.push(["length", num(e.length)], ["curve", e.curve]);
      if (e.mid) rows.push(["mid", fmtPoint(e.mid)]);
    }
  } else if (ref.kind === "vertex") {
    const v = it.index.model.vertices.find((x) => x.id === id);
    if (v) rows.push(["xyz", fmtPoint(v.p)]);
  }
  return rows;
}

/** One line of a copied reference for an input ref. */
export function inputReferenceLine(it: InputTopo, ref: Pick<TopoRef, "kind" | "id">, compact = false): string {
  const rows = new Map(inputInfoRows(it, ref));
  const sid = rows.get("id")!;
  if (compact) {
    const id = Number(ref.id);
    const shortSid = shortBodyName(sid);
    const prefix = isAdjustedRef({ owner: it.owner }) ? "adj" : "in";
    if (ref.kind === "face") {
      const f = it.index.face(id);
      const pl = f ? facePlane(it, id) : null;
      return `${prefix} ${shortSid}${f ? ` @${fmtPointCompact(f.point)}` : ""}${pl ? ` n${fmtPointCompact(pl.n)}` : ""}`;
    }
    if (ref.kind === "edge") {
      const e = it.index.edge(id);
      return `${prefix} ${shortSid}${e ? ` L=${Number(e.length.toFixed(3))}` : ""}${e?.mid ? ` mid${fmtPointCompact(e.mid)}` : ""}`;
    }
    if (ref.kind === "vertex") {
      const v = it.index.model.vertices.find((x) => x.id === id);
      return `${prefix} ${shortSid}${v ? ` @${fmtPointCompact(v.p)}` : ""}`;
    }
    return `${prefix} ${shortSid}`;
  }
  const kind: Record<TopoKind, string> = { solid: "body", face: "face", edge: "edge", vertex: "vertex" };
  const extra =
    ref.kind === "face" ? ` area ${rows.get("area") ?? "?"}${rows.has("normal") ? ` n ${rows.get("normal")} ${rows.get("plane")}` : ` at ${rows.get("point") ?? "?"}`}`
    : ref.kind === "edge" ? ` length ${rows.get("length") ?? "?"}${rows.has("mid") ? ` mid ${rows.get("mid")}` : ""}`
    : ref.kind === "vertex" ? ` at ${rows.get("xyz") ?? "?"}`
    : "";
  return `input ${kind[ref.kind]} ${sid}${extra}`;
}

/** The stable ids of the input refs among `refs` (for `params.input_refs`). */
export function inputRefIds(it: InputTopo | null, refs: readonly TopoRef[]): string[] {
  if (!it) return [];
  return refs.filter((r) => r.owner === it.owner).map((r) => inputEntityId(it, r));
}

const PART_KIND: Record<string, TopoKind> = { C: "solid", F: "face", E: "edge", V: "vertex" };

/** The refs `text` names: partition ids (`C3`, `F12`, `E7`, `V2`, of `index`) and input ids
 *  (`base_plate:F3`, or a body name, of `input`), separated by spaces, commas or new lines. Ids
 *  that name nothing are skipped. */
export function parseQueryIds(text: string, index: TopoIndex, input: InputTopo | null): TopoRef[] {
  const out: TopoRef[] = [];
  for (const tok of text.split(/[\s,;]+/)) {
    if (!tok) continue;
    const m = /^([CFEV])(\d+)$/i.exec(tok);
    if (m) {
      const kind = PART_KIND[m[1].toUpperCase()];
      const id = Number(m[2]);
      const ok = kind === "solid" ? !!index.cell(id) : kind === "face" ? !!index.face(id) : kind === "edge" ? !!index.edge(id) : index.model.vertices.some((v) => v.id === id);
      if (ok) out.push({ owner: index.model.owner, kind, id });
      continue;
    }
    const r = input ? parseInputId(input, tok) : null;
    if (r) out.push(r);
  }
  return out;
}