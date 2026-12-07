// Topology edits made in the viewer, as a DRAFT over the published run: the journal's
// `remove_partition_face` features replayed on the run's own topology give the model the panes
// show. The published topology is never changed; dropping the features (revert) gives it back.
//
// remove_partition_face: the internal face between two cells goes and the cells merge into one
// (the lower id stays). Faces of the merged cell left meeting at an edge of the removed face in one
// plane become one face (their edges: the symmetric difference); edges and vertices no face uses
// any more go. The merged cell's technique is the check's (`cellClassify.ts`).
//
// Pure: node-testable.

import type { CellFaceRange, TopoCell, TopoEdge, TopoFace, TopoIndex, TopoModel } from "@/topo/model";
import { indexTopo } from "@/topo/model";
import { facesBetweenCells, sourcesOf } from "@/topo/queries";
import { locate, type Vec3 } from "@/topo/ref";

import { cellTopology, classifyCell } from "./cellClassify";
import { entityId } from "./reference";
import type { FeatureOutcome, JournalFeature } from "./journal";
import { PLANE_CUT_OP, splitCellsByPlane } from "./planeSplit";

export const REMOVE_FACE_OP = "remove_partition_face";

/** Why `faceId` cannot be removed, or null when it can. */
export function removeFaceRefusal(model: Pick<TopoModel, "faces">, faceId: number): string | null {
  const f = model.faces.find((x) => x.id === faceId);
  if (!f) return `face ${faceId} is not in this build`;
  if (f.kind !== "internal" || f.cells.length !== 2) return `F${faceId} is a boundary face: only a face between two cells can be removed`;
  if (f.cells[0] === f.cells[1]) return `F${faceId} has the same cell on both sides`;
  return null;
}

export interface RemoveFaceResult {
  readonly model: TopoModel;
  /** The cell that stays (the merged one) and the one merged into it. */
  readonly keep: number;
  readonly gone: number;
  /** Faces dropped (the removed one, and any other between the two cells) and faces joined into another. */
  readonly removedFaces: readonly number[];
  readonly joined: ReadonlyMap<number, number>;
}

const dot = (a: Vec3, b: Vec3) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
const sameSet = (a: readonly number[], b: readonly number[]) => a.length === b.length && a.every((x) => b.includes(x));

/** The model with internal face `faceId` removed and its two cells merged. */
export function removePartitionFace(model: TopoModel, faceId: number): RemoveFaceResult | { readonly error: string } {
  const why = removeFaceRefusal(model, faceId);
  if (why) return { error: why };
  const face = model.faces.find((x) => x.id === faceId)!;
  const keep = Math.min(face.cells[0], face.cells[1]);
  const gone = Math.max(face.cells[0], face.cells[1]);
  const pair = [keep, gone];
  // Every face between the two cells goes (the merged cell has no face inside it).
  const removed = new Set(model.faces.filter((f) => f.cells.length === 2 && sameSet(f.cells, pair)).map((f) => f.id));
  const removedEdges = new Set(model.faces.filter((f) => removed.has(f.id)).flatMap((f) => f.edges));
  const remap = (cells: readonly number[]) => [...new Set(cells.map((c) => (c === gone ? keep : c)))];
  let faces = new Map<number, TopoFace>();
  for (const f of model.faces) if (!removed.has(f.id)) faces.set(f.id, f.cells.includes(gone) ? { ...f, cells: remap(f.cells) } : f);

  // Join faces left meeting in one plane at an edge of the removed face.
  const joined = new Map<number, number>();
  for (;;) {
    const use = new Map<number, number[]>();
    for (const f of faces.values()) for (const e of f.edges) (use.get(e) ?? use.set(e, []).get(e)!).push(f.id);
    let done = true;
    for (const e of removedEdges) {
      const fs = use.get(e);
      if (!fs || fs.length !== 2) continue;
      const fa = faces.get(Math.min(fs[0], fs[1]))!;
      const fb = faces.get(Math.max(fs[0], fs[1]))!;
      if (!fa.normal || !fb.normal || Math.abs(dot(fa.normal, fb.normal)) < 1 - 1e-6 || !sameSet(fa.cells, fb.cells) || !fa.cells.includes(keep)) continue;
      const edges = [...fa.edges.filter((x) => !fb.edges.includes(x)), ...fb.edges.filter((x) => !fa.edges.includes(x))].sort((x, y) => x - y);
      const area = fa.area + fb.area;
      const w = (k: number) => (area > 0 ? (fa.centroid[k] * fa.area + fb.centroid[k] * fb.area) / area : fa.centroid[k]);
      faces.set(fa.id, { ...fa, edges, area, centroid: [w(0), w(1), w(2)], plates: [...new Set([...fa.plates, ...fb.plates])] });
      faces.delete(fb.id);
      joined.set(fb.id, fa.id);
      for (const [k, v] of joined) if (v === fb.id) joined.set(k, fa.id);
      done = false;
      break;
    }
    if (done) break;
  }
  faces = new Map([...faces].sort((a, b) => a[0] - b[0]));

  // Edges no face uses go; the rest name their faces after the joins.
  const faceOf = (id: number) => joined.get(id) ?? id;
  const used = new Set<number>();
  for (const f of faces.values()) for (const e of f.edges) used.add(e);
  const edges: TopoEdge[] = model.edges
    .filter((e) => used.has(e.id))
    .map((e) => {
      const fs = [...new Set(e.faces.filter((f) => !removed.has(f)).map(faceOf))].filter((f) => faces.has(f));
      return fs.length === e.faces.length && fs.every((f, i) => f === e.faces[i]) ? e : { ...e, faces: fs };
    });
  const usedVerts = new Set(edges.flatMap((e) => e.verts));
  const vertices = model.vertices.filter((v) => usedVerts.has(v.id));

  // Cells: the merged one from both soups (less the removed faces), and any neighbour whose faces
  // were joined, its triangles regrouped.
  const a = model.cells.find((c) => c.id === keep)!;
  const b = model.cells.find((c) => c.id === gone)!;
  const cells: TopoCell[] = [];
  for (const c of model.cells) {
    if (c.id === gone) continue;
    if (c.id === keep) {
      const vol = a.volume + b.volume;
      const w = (k: number) => (vol > 0 ? (a.centroid[k] * a.volume + b.centroid[k] * b.volume) / vol : a.centroid[k]);
      const merged = regroup([a, b], removed, faceOf);
      const prevMerged = (x: TopoCell) => (Array.isArray(x.attrs.merged_from) ? (x.attrs.merged_from as number[]) : [x.id]);
      cells.push({
        ...a,
        ...merged,
        volume: vol,
        centroid: [w(0), w(1), w(2)],
        attrs: { ...a.attrs, sources: [...new Set([...sourcesOf(a.attrs), ...sourcesOf(b.attrs)])], merged_from: [...prevMerged(a), ...prevMerged(b)], edited: true },
      });
    } else if (c.faceRanges.some((r) => removed.has(r.faceId) || joined.has(r.faceId))) {
      cells.push({ ...c, ...regroup([c], removed, faceOf) });
    } else cells.push(c);
  }
  let out: TopoModel = { ...model, cells, faces: [...faces.values()], edges, vertices };
  // The merged cell's technique: what the check gives it.
  const topo = cellTopology(out, keep);
  if (topo) {
    const cls = classifyCell(topo);
    const technique = cls.technique === "structured" ? "structured" : cls.technique === "sweep" ? "sweep" : "free";
    out = { ...out, cells: out.cells.map((c) => (c.id === keep ? { ...c, attrs: { ...c.attrs, technique, reason: cls.reasons.join(", ") } } : c)) };
  }
  return { model: out, keep, gone, removedFaces: [...removed], joined };
}

export const MERGE_OP = "merge_cells";

/** Why `cells` cannot be merged into one, or null: two or more cells, connected through shared faces. */
export function mergeRefusal(model: Pick<TopoModel, "cells" | "faces">, cells: readonly number[]): string | null {
  const set = new Set(cells);
  if (set.size < 2) return "Select two or more cells";
  for (const c of set) if (!model.cells.some((x) => x.id === c)) return `C${c} is not in this build`;
  const adj = new Map<number, number[]>();
  for (const f of model.faces) {
    if (f.cells.length !== 2 || !set.has(f.cells[0]) || !set.has(f.cells[1]) || f.cells[0] === f.cells[1]) continue;
    (adj.get(f.cells[0]) ?? adj.set(f.cells[0], []).get(f.cells[0])!).push(f.cells[1]);
    (adj.get(f.cells[1]) ?? adj.set(f.cells[1], []).get(f.cells[1])!).push(f.cells[0]);
  }
  const start = [...set][0];
  const seen = new Set([start]);
  const todo = [start];
  while (todo.length) for (const n of adj.get(todo.pop()!) ?? []) if (!seen.has(n)) (seen.add(n), todo.push(n));
  if (seen.size === set.size) return null;
  const apart = [...set].filter((c) => !seen.has(c));
  return `not connected through shared faces: ${apart.map((c) => `C${c}`).join(", ")} ${apart.length === 1 ? "is" : "are"} apart from C${start}`;
}

/** The model with `cells` merged into one (the lowest id stays): every face between two of them
 *  removed, one after another. */
export function mergeCells(model: TopoModel, cells: readonly number[]): { model: TopoModel; keep: number; removedFaces: number[] } | { error: string } {
  const why = mergeRefusal(model, cells);
  if (why) return { error: why };
  const set = new Set(cells);
  let m = model;
  const removedFaces: number[] = [];
  for (;;) {
    const f = m.faces.find((x) => x.cells.length === 2 && x.cells[0] !== x.cells[1] && set.has(x.cells[0]) && set.has(x.cells[1]));
    if (!f) break;
    const out = removePartitionFace(m, f.id);
    if ("error" in out) return { error: out.error };
    m = out.model;
    set.delete(out.gone);
    removedFaces.push(...out.removedFaces);
  }
  return { model: m, keep: Math.min(...cells), removedFaces };
}

/** The journal feature of merging `cells` (of the model shown now): ONE entry naming every face
 *  between them by locator. */
export function mergeCellsFeature(run: string, index: TopoIndex, cells: readonly number[]): Omit<JournalFeature, "id" | "enabled"> {
  const ids = [...new Set(cells)].sort((a, b) => a - b);
  return {
    op: MERGE_OP as JournalFeature["op"],
    targets: [],
    params: {
      run,
      cells: ids.map((c) => ({ cell: entityId({ kind: "solid", id: c }), locator: [...(index.cell(c)?.point ?? [0, 0, 0])] })),
      faces: facesBetweenCells(index.model, ids).map((id) => {
        const f = index.face(id)!;
        return { face: entityId({ kind: "face", id }), locator: [...f.point], normal: f.normal ? [...f.normal] : null };
      }),
    },
  };
}

/** A `merge_cells` feature on `index`: each face found by its locator and removed; one already
 *  gone (an earlier removal took it) is skipped. */
function applyMerge(index: TopoIndex, p: Readonly<Record<string, unknown>>): { index?: TopoIndex; outcome: Omit<FeatureOutcome, "id"> } {
  // The cells first (a point inside each): every face between them goes, whatever ids they have now.
  const cellRefs = Array.isArray(p.cells) ? (p.cells as { locator?: unknown }[]) : [];
  const ids = [
    ...new Set(
      cellRefs.flatMap((r) => {
        const hit = isVec3(r?.locator) ? locate(index, { kind: "solid", point: r.locator }, index.tol) : null;
        return hit?.status === "ok" ? [hit.id] : [];
      }),
    ),
  ];
  if (ids.length >= 2 && !mergeRefusal(index.model, ids)) {
    const out = mergeCells(index.model, ids);
    if (!("error" in out)) return { index: indexTopo(out.model), outcome: { status: "ok", message: `${ids.length} cells merged into C${out.keep}` } };
  }
  // Else the faces, one by one (one already gone is skipped).
  const faces = Array.isArray(p.faces) ? (p.faces as { face?: unknown; locator?: unknown; normal?: unknown }[]) : [];
  let model = index.model;
  let ix = index;
  let done = 0;
  const merged = new Set<number>();
  for (const f of faces) {
    if (!isVec3(f?.locator)) continue;
    const r = locate(ix, { kind: "face", point: f.locator, ...(isVec3(f.normal) ? { normal: f.normal } : {}) }, index.tol);
    if (r.status !== "ok") continue;
    const out = removePartitionFace(model, r.id);
    if ("error" in out) continue;
    model = out.model;
    ix = indexTopo(model);
    merged.add(out.keep);
    merged.add(out.gone);
    done++;
  }
  if (!done) return { outcome: { status: "failed", message: faces.length ? "no face between the cells matches this build" : "needs the faces between the cells" } };
  const keep = Math.min(...merged);
  return { index: ix, outcome: { status: "ok", message: `${merged.size} cells merged into C${keep}` } };
}

export const TRIM_OP = "trim_by_plane";

/** The model without `ids` (cells the trim removes): a face they shared with a kept cell becomes
 *  that cell's boundary (its normal outward from it), faces, edges and vertices nothing uses go. */
export function removeCells(model: TopoModel, ids: Iterable<number>): TopoModel {
  const gone = new Set(ids);
  const faces: TopoFace[] = [];
  for (const f of model.faces) {
    const keep = f.cells.filter((c) => !gone.has(c));
    if (!keep.length) continue;
    if (keep.length === f.cells.length) {
      faces.push(f);
      continue;
    }
    const flip = f.cells[0] !== keep[0] && f.normal;
    faces.push({ ...f, cells: keep, kind: "boundary", normal: flip ? [0 - f.normal![0] || 0, 0 - f.normal![1] || 0, 0 - f.normal![2] || 0] : f.normal });
  }
  const faceIds = new Set(faces.map((f) => f.id));
  const used = new Set(faces.flatMap((f) => f.edges));
  const edges = model.edges.filter((e) => used.has(e.id)).map((e) => (e.faces.every((f) => faceIds.has(f)) ? e : { ...e, faces: e.faces.filter((f) => faceIds.has(f)) }));
  const usedVerts = new Set(edges.flatMap((e) => e.verts));
  return { ...model, cells: model.cells.filter((c) => !gone.has(c.id)), faces, edges, vertices: model.vertices.filter((v) => usedVerts.has(v.id)) };
}

/** Each cell's largest distance from a plane (n unit, n.x = d), in model units, and on which side
 *  of it the cell lies mostly ("+" along n). */
export function cellPlaneDistances(index: TopoIndex, cells: readonly number[], n: Vec3, d: number): { cell: number; max: number; side: "+" | "-" }[] {
  return cells.flatMap((id) => {
    const c = index.cell(id);
    if (!c) return [];
    let lo = Infinity;
    let hi = -Infinity;
    for (let i = 0; i + 2 < c.positions.length; i += 3) {
      const s = n[0] * c.positions[i] + n[1] * c.positions[i + 1] + n[2] * c.positions[i + 2] - d;
      lo = Math.min(lo, s);
      hi = Math.max(hi, s);
    }
    const side = hi >= -lo ? "+" : "-";
    return [{ cell: id, max: side === "+" ? hi : -lo, side }];
  });
}

/** A `trim_by_plane` feature on `index`: the remove side's cells found by their locators and dropped. */
function applyTrim(index: TopoIndex, p: Readonly<Record<string, unknown>>): { index?: TopoIndex; outcome: Omit<FeatureOutcome, "id"> } {
  const side = p.remove_side as { cells?: unknown } | undefined;
  const refs = Array.isArray(side?.cells) ? (side!.cells as { cell?: unknown; locator?: unknown }[]) : [];
  const ids: number[] = [];
  const lost: string[] = [];
  for (const r of refs) {
    const hit = isVec3(r?.locator) ? locate(index, { kind: "solid", point: r.locator }, index.tol) : null;
    if (hit?.status === "ok") ids.push(hit.id);
    else lost.push(String(r?.cell ?? "?"));
  }
  if (!ids.length) return { outcome: { status: "failed", message: refs.length ? `no cell locator matches this build (${lost.join(", ")})` : "needs the cells to remove" } };
  const message = `removed ${ids.map((c) => `C${c}`).join(", ")}${lost.length ? `; not found: ${lost.join(", ")}` : ""}`;
  return { index: indexTopo(removeCells(index.model, ids)), outcome: { status: "ok", message } };
}

/** The triangles of `parts` without the `removed` faces, grouped by face (after `faceOf`). */
function regroup(parts: readonly TopoCell[], removed: ReadonlySet<number>, faceOf: (id: number) => number): { positions: Float32Array; faceRanges: CellFaceRange[] } {
  const byFace = new Map<number, Float32Array[]>();
  for (const c of parts) {
    for (const r of c.faceRanges) {
      if (removed.has(r.faceId)) continue;
      const id = faceOf(r.faceId);
      (byFace.get(id) ?? byFace.set(id, []).get(id)!).push(c.positions.subarray(r.start * 9, (r.start + r.count) * 9));
    }
  }
  const ids = [...byFace.keys()].sort((x, y) => x - y);
  const total = ids.reduce((n, id) => n + byFace.get(id)!.reduce((m, s) => m + s.length, 0), 0);
  const positions = new Float32Array(total);
  const faceRanges: CellFaceRange[] = [];
  let at = 0;
  for (const id of ids) {
    const start = at / 9;
    for (const s of byFace.get(id)!) {
      positions.set(s, at);
      at += s.length;
    }
    faceRanges.push({ start, count: at / 9 - start, faceId: id });
  }
  return { positions, faceRanges };
}

/** The journal feature of removing `faceId` (of the model shown now). */
export function removeFaceFeature(run: string, index: TopoIndex, faceId: number): Omit<JournalFeature, "id" | "enabled"> {
  const f = index.face(faceId)!;
  return {
    op: REMOVE_FACE_OP as JournalFeature["op"],
    targets: [],
    params: {
      run,
      face: entityId({ kind: "face", id: faceId }),
      locator: [...f.point],
      normal: f.normal ? [...f.normal] : null,
      cells: f.cells.map((c) => entityId({ kind: "solid", id: c })),
    },
  };
}

const isVec3 = (v: unknown): v is Vec3 => Array.isArray(v) && v.length === 3 && v.every((x) => typeof x === "number" && Number.isFinite(x));

export interface DraftResult {
  /** The model the panes show (the published one when there is nothing to apply). */
  readonly index: TopoIndex;
  readonly outcomes: ReadonlyMap<string, FeatureOutcome>;
  /** How many topology edits applied. */
  readonly applied: number;
}

/** The journal's topology edits replayed over the published `base`. */
export function applyTopologyEdits(base: TopoIndex, journal: readonly JournalFeature[]): DraftResult {
  const outcomes = new Map<string, FeatureOutcome>();
  let index = base;
  let applied = 0;
  for (const f of journal) {
    if (f.op !== REMOVE_FACE_OP && f.op !== PLANE_CUT_OP && f.op !== TRIM_OP && f.op !== MERGE_OP) continue;
    if (!f.enabled) {
      outcomes.set(f.id, { id: f.id, status: "suppressed" });
      continue;
    }
    const p = f.params;
    if (f.op === PLANE_CUT_OP || f.op === TRIM_OP || f.op === MERGE_OP) {
      const out = f.op === TRIM_OP ? applyTrim(index, p) : f.op === MERGE_OP ? applyMerge(index, p) : applyPlaneCut(index, p);
      if (out.index) {
        index = out.index;
        applied++;
      }
      outcomes.set(f.id, { id: f.id, ...out.outcome });
      continue;
    }
    if (!isVec3(p.locator)) {
      outcomes.set(f.id, { id: f.id, status: "failed", message: "needs the face's locator [x, y, z]" });
      continue;
    }
    const r = locate(index, { kind: "face", point: p.locator, ...(isVec3(p.normal) ? { normal: p.normal } : {}) }, base.tol);
    if (r.status !== "ok") {
      outcomes.set(f.id, { id: f.id, status: "failed", message: r.status === "ambiguous" ? `the face locator is ambiguous: ${r.candidates.length} candidates` : "the face locator matches nothing in this build", problems: [{ target: 0, status: r.status, candidates: r.candidates }] });
      continue;
    }
    const out = removePartitionFace(index.model, r.id);
    if ("error" in out) {
      outcomes.set(f.id, { id: f.id, status: "failed", message: out.error });
      continue;
    }
    index = indexTopo(out.model);
    applied++;
    outcomes.set(f.id, { id: f.id, status: "ok", message: `C${out.gone} merged into C${out.keep}` });
  }
  return { index, outcomes, applied };
}

/** A `partition_cells_by_plane` feature on `index`: its cells found by their locators and split. */
function applyPlaneCut(index: TopoIndex, p: Readonly<Record<string, unknown>>): { index?: TopoIndex; outcome: Omit<FeatureOutcome, "id"> } {
  if (!isVec3(p.point) || !isVec3(p.normal) || Math.hypot(...p.normal) === 0) return { outcome: { status: "failed", message: "needs the plane: point [x, y, z] and normal [x, y, z]" } };
  const refs = Array.isArray(p.cells) ? (p.cells as { cell?: unknown; locator?: unknown }[]) : [];
  const ids: number[] = [];
  const lost: string[] = [];
  for (const r of refs) {
    const hit = isVec3(r?.locator) ? locate(index, { kind: "solid", point: r.locator }, index.tol) : null;
    if (hit?.status === "ok") ids.push(hit.id);
    else lost.push(String(r?.cell ?? "?"));
  }
  if (!ids.length) return { outcome: { status: "failed", message: refs.length ? `no cell locator matches this build (${lost.join(", ")})` : "needs at least one cell" } };
  const out = splitCellsByPlane(index.model, ids, { point: p.point, normal: p.normal });
  const later = (s: readonly { cell: number; status: string }[]) => s.filter((x) => x.status === "curved" || x.status === "complex").map((x) => `C${x.cell}`);
  const missed = out.skipped.filter((x) => x.status === "miss").map((x) => `C${x.cell}`);
  if ("error" in out) {
    const engine = later(out.skipped);
    if (engine.length) return { outcome: { status: "pending", message: `${engine.join(", ")} cut queued (the section does not close here: split on the next run)` } };
    return { outcome: { status: "failed", message: missed.length ? `the plane misses ${missed.join(", ")}: nothing to cut` : out.error } };
  }
  const parts = [out.split.map((s) => `C${s.cell} cut into C${s.cell} + C${s.minus}`).join(", ")];
  if (missed.length) parts.push(`the plane misses ${missed.join(", ")}`);
  const engine = later(out.skipped);
  if (engine.length) parts.push(`${engine.join(", ")} on the next run`);
  if (lost.length) parts.push(`not found: ${lost.join(", ")}`);
  return { index: indexTopo(out.model), outcome: { status: "ok", message: parts.join("; ") } };
}

/** The topology features of a journal, as a key: the draft is rebuilt only when it changes. */
export function topologyKey(journal: readonly JournalFeature[]): string {
  return JSON.stringify(
    journal
      .filter((f) => f.op === REMOVE_FACE_OP || f.op === PLANE_CUT_OP || f.op === TRIM_OP || f.op === MERGE_OP)
      .map((f) =>
        f.op === PLANE_CUT_OP
          ? [f.id, f.enabled, f.params.point, f.params.normal, f.params.cells]
          : f.op === TRIM_OP
            ? [f.id, f.enabled, f.params.remove_side]
            : f.op === MERGE_OP
              ? [f.id, f.enabled, f.params.faces]
              : [f.id, f.enabled, f.params.locator, f.params.normal],
      ),
  );
}

/** How many features of `journal` are not the published journal's (added, changed or dropped). */
export function pendingEdits(journal: readonly JournalFeature[], published: readonly JournalFeature[]): number {
  const ids = new Set(journal.map((f) => f.id));
  return journal.filter((f) => !published.includes(f)).length + published.filter((f) => !ids.has(f.id)).length;
}
