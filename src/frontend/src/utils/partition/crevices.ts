// Weld / grind crevice fills the partition algorithm reports (report.json `crevices`): each a
// crevice between bodies, at a locator point, filled (material added) or skipped (with why). The
// user overrides one with a journal op -- `fill_crevice` / `skip_crevice`, the crevice named by its
// locator -- which the algorithm applies on its next run. Pure.

import type { JournalFeature } from "./journal";

export type CreviceStatus = "filled" | "skipped";

export interface Crevice {
  /** Its index in the report (the list's row id). */
  readonly index: number;
  readonly bodies: readonly string[];
  readonly locator: readonly [number, number, number];
  readonly width: number | null;
  readonly addedVolume: number | null;
  readonly status: CreviceStatus;
  readonly reason: string;
}

type Rec = Record<string, unknown>;
const num = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) ? v : null);

/** The report's crevices; null when the report has no `crevices` field (the tab is hidden). */
export function parseCrevices(report: { crevices?: unknown } | null | undefined): Crevice[] | null {
  if (!report || !Array.isArray(report.crevices)) return null;
  const out: Crevice[] = [];
  report.crevices.forEach((raw, index) => {
    if (!raw || typeof raw !== "object") return;
    const r = raw as Rec;
    const loc = Array.isArray(r.locator) ? r.locator : Array.isArray(r.point) ? r.point : null;
    if (!loc || loc.length < 3 || !loc.slice(0, 3).every((v) => typeof v === "number")) return;
    out.push({
      index,
      bodies: Array.isArray(r.bodies) ? r.bodies.filter((b): b is string => typeof b === "string") : [],
      locator: [loc[0] as number, loc[1] as number, loc[2] as number],
      width: num(r.width),
      addedVolume: num(r.added_volume),
      status: r.status === "filled" ? "filled" : "skipped",
      reason: typeof r.reason === "string" ? r.reason : "",
    });
  });
  return out;
}

const near = (a: readonly number[], b: readonly number[], tol: number) => Math.hypot(a[0] - b[0], a[1] - b[1], a[2] - b[2]) <= tol;

/** The user's override of a crevice: the last enabled `fill_crevice` / `skip_crevice` at its locator. */
export function creviceOverride(c: Crevice, journal: readonly JournalFeature[], tol: number): CreviceStatus | null {
  let out: CreviceStatus | null = null;
  for (const f of journal) {
    if (!f.enabled || (f.op !== "fill_crevice" && f.op !== "skip_crevice")) continue;
    const loc = f.params.locator;
    if (Array.isArray(loc) && loc.length >= 3 && near(loc as number[], c.locator, tol)) out = f.op === "fill_crevice" ? "filled" : "skipped";
  }
  return out;
}

/** The feature that overrides `c` to `status`. */
export function creviceFeature(c: Crevice, status: CreviceStatus): Omit<JournalFeature, "id" | "enabled"> {
  return { op: status === "filled" ? "fill_crevice" : "skip_crevice", targets: [], params: { locator: [...c.locator], bodies: [...c.bodies] } };
}

/** The size a crevice marker is drawn at: its width, but never under `min` (a point would vanish). */
export function markerSize(c: Crevice, min: number): number {
  return Math.max(c.width ?? 0, min);
}

/** A cube of edge `size` round the locator: triangles (positions + indices) and its 12 edges as segments. */
export function creviceBox(c: Crevice, size: number): { positions: Float32Array; indices: Uint32Array; segments: Float32Array } {
  const h = size / 2;
  const [x, y, z] = c.locator;
  const v = [0, 1, 2, 3, 4, 5, 6, 7].map((i) => [x + (i & 1 ? h : -h), y + (i & 2 ? h : -h), z + (i & 4 ? h : -h)]);
  const quads = [[0, 2, 3, 1], [4, 5, 7, 6], [0, 1, 5, 4], [2, 6, 7, 3], [0, 4, 6, 2], [1, 3, 7, 5]];
  const indices = quads.flatMap(([a, b, cc, d]) => [a, b, cc, a, cc, d]);
  const edges = [[0, 1], [2, 3], [4, 5], [6, 7], [0, 2], [1, 3], [4, 6], [5, 7], [0, 4], [1, 5], [2, 6], [3, 7]];
  return { positions: new Float32Array(v.flat()), indices: Uint32Array.from(indices), segments: new Float32Array(edges.flatMap(([a, b]) => [...v[a], ...v[b]])) };
}

export type Box = readonly [number, number, number, number, number, number];

/** The box of a point soup (x, y, z, ...). */
export function boxOf(p: ArrayLike<number>): Box | null {
  if (p.length < 3) return null;
  const b = [Infinity, Infinity, Infinity, -Infinity, -Infinity, -Infinity];
  for (let i = 0; i + 2 < p.length; i += 3) for (let k = 0; k < 3; k++) {
    b[k] = Math.min(b[k], p[i + k]);
    b[k + 3] = Math.max(b[k + 3], p[i + k]);
  }
  return b as unknown as Box;
}

const distToBox = (p: readonly number[], b: Box) => Math.hypot(...[0, 1, 2].map((k) => Math.max(b[k] - p[k], 0, p[k] - b[k + 3])));

/**
 * What zoom-to frames for a crevice: its marker and the local neighbourhood of its bodies -- the
 * boxes of their cells (`bodyCells`) within `reach` of the locator, `reach` being a few marker sizes
 * or `floor` (a small part of the model), whichever is more. With no such cell, the marker in a box
 * of `floor` round it.
 */
export function creviceFrame(c: Crevice, bodyCells: readonly Box[], floor: number): Box {
  const m = markerSize(c, 0);
  const reach = Math.max(m * 4, floor);
  const [x, y, z] = c.locator;
  const h = Math.max(m, floor) / 2;
  const out = [x - h, y - h, z - h, x + h, y + h, z + h];
  for (const b of bodyCells) {
    if (distToBox(c.locator, b) > reach) continue;
    // Only the part of the cell near the crevice: a long plate does not pull the camera away.
    for (let k = 0; k < 3; k++) {
      out[k] = Math.min(out[k], Math.max(b[k], c.locator[k] - reach));
      out[k + 3] = Math.max(out[k + 3], Math.min(b[k + 3], c.locator[k] + reach));
    }
  }
  return out as unknown as Box;
}

export const WELD_FILL_COLOR: readonly [number, number, number] = [0.93, 0.36, 0.75];
export const WELD_FILL_HEX = "#ee5cbf";
