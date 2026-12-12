// The partition view's trace modes -- "contacts", "crevices" and one per algorithm ("algo:<id>",
// "algo:user") in the display-mode dropdown: the rows the side panel lists, the cells they colour
// and what the 3D view draws for them. Pure.

import type { ContactItem, CreviceItem, Vec3 } from "./contactCheck";
import { algorithmLabel, changesOf, paramsText, type TraceChange } from "./algorithmTrace";

export type TraceMode = { readonly kind: "contacts" } | { readonly kind: "crevices" } | { readonly kind: "algo"; readonly group: string };

export const ALGO_PREFIX = "algo:";

/** The trace mode a display mode is, or null (a plain colouring). */
export function traceModeOf(colourBy: string): TraceMode | null {
  if (colourBy === "contacts" || colourBy === "crevices") return { kind: colourBy };
  if (colourBy.startsWith(ALGO_PREFIX) && colourBy.length > ALGO_PREFIX.length) return { kind: "algo", group: colourBy.slice(ALGO_PREFIX.length) };
  return null;
}

export function traceModeLabel(m: TraceMode): string {
  return m.kind === "contacts" ? "Contacts" : m.kind === "crevices" ? "Crevices" : algorithmLabel(m.group);
}

/** What `cellsOf` needs to find the cells of an item: named cells, else its bodies' cells near it. */
export interface Locatable {
  readonly bodies: readonly string[];
  readonly cells: readonly number[];
  readonly locator: Vec3 | null;
  readonly size: number;
}

export interface TraceRow {
  readonly id: string;
  readonly title: string;
  readonly detail: string;
  readonly bodies: readonly string[];
  readonly cells: readonly number[];
  readonly location: Vec3 | null;
  /** Its extent (model units), for framing. */
  readonly size: number;
  /** Shown when the row is picked: every parameter. */
  readonly params: string;
}

export interface TraceData {
  readonly contacts: readonly ContactItem[];
  readonly crevices: readonly CreviceItem[];
  readonly changes: readonly TraceChange[];
}

const mm = (v: number, u: number) => `${+(v * u).toPrecision(3)} mm`;
const area = (v: number, u: number) => (u === 1000 ? `${+v.toPrecision(3)} m²` : `${+(v * u * u).toPrecision(3)} mm²`);

/** The rows of a trace mode. `u` is mm per model unit. */
export function traceRows(mode: TraceMode, data: TraceData, cellsOf: (x: Locatable) => readonly number[], u: number): TraceRow[] {
  if (mode.kind === "contacts")
    return data.contacts.map((c) => {
      const size = Math.sqrt(Math.max(c.area, 0));
      return {
        id: c.id,
        title: `${c.kind} ${c.bodies[0]} | ${c.bodies[1]}`,
        detail: `${c.distance < 0 ? `depth ${mm(-c.distance, u)}, ` : ""}area ${area(c.area, u)}`,
        bodies: c.bodies,
        cells: cellsOf({ bodies: c.bodies, cells: [], locator: c.location, size }),
        location: c.location,
        size,
        params: `distance ${mm(c.distance, u)}; area ${area(c.area, u)}; at ${c.location.map((x) => +x.toPrecision(6)).join(", ")}`,
      };
    });
  if (mode.kind === "crevices")
    return data.crevices.map((c) => {
      const size = c.kind === "gap" ? Math.sqrt(c.area ?? 0) : (c.length ?? 0);
      const what = c.kind === "gap" ? `gap ${mm(c.gap, u)}, area ${area(c.area ?? 0, u)}` : `opening ${+c.angleDeg.toPrecision(3)}°, length ${mm(c.length ?? 0, u)}`;
      return {
        id: c.id,
        title: `${c.kind === "gap" ? "gap" : "acute"} ${c.bodies[0]} | ${c.bodies[1]}`,
        detail: what,
        bodies: c.bodies,
        cells: cellsOf({ bodies: c.bodies, cells: [], locator: c.location, size: Math.max(size / 2, c.gap) }),
        location: c.location,
        size,
        params: `kind ${c.kind}; ${what}; at ${c.location.map((x) => +x.toPrecision(6)).join(", ")}`,
      };
    });
  return changesOf(data.changes, mode.group).map((c) => {
    const cells = cellsOf({ bodies: c.bodies, cells: c.cells, locator: c.locator, size: c.size });
    return {
      id: c.id,
      title: `${c.id} ${c.kind}`,
      detail: [c.bodies.length ? c.bodies.join(" | ") : "", cells.length ? `cells ${cells.slice(0, 8).join(", ")}${cells.length > 8 ? ` +${cells.length - 8}` : ""}` : "", c.status].filter(Boolean).join(" · "),
      bodies: c.bodies,
      cells,
      location: c.locator,
      size: c.size,
      params: `algorithm ${c.algorithm}; origin ${c.origin}; ${paramsText(c, u)}`,
    };
  });
}

/** Cells to colour: every row's, and the picked row's apart. */
export function traceHighlight(rows: readonly TraceRow[], picked: string | null): { cells: Set<number>; picked: Set<number> } {
  const cells = new Set<number>();
  const hot = new Set<number>();
  for (const r of rows) for (const c of r.cells) (r.id === picked ? hot : cells).add(c);
  return { cells, picked: hot };
}

export interface TraceOverlay {
  points: number[];
  pickedPoints: number[];
  triangles: number[];
  pickedTriangles: number[];
  segments: number[];
  pickedSegments: number[];
}

/** What the 3D view draws: a point per row, a crevice's overlap / line, a contact's patch outline. */
export function traceOverlay(mode: TraceMode, data: TraceData, rows: readonly TraceRow[], picked: string | null): TraceOverlay {
  const o: TraceOverlay = { points: [], pickedPoints: [], triangles: [], pickedTriangles: [], segments: [], pickedSegments: [] };
  for (const r of rows) if (r.location) (r.id === picked ? o.pickedPoints : o.points).push(...r.location);
  if (mode.kind === "crevices")
    for (const c of data.crevices) {
      const hot = c.id === picked;
      (hot ? o.pickedTriangles : o.triangles).push(...c.triangles);
      (hot ? o.pickedSegments : o.segments).push(...c.segment);
    }
  if (mode.kind === "contacts") for (const c of data.contacts) (c.id === picked ? o.pickedSegments : o.segments).push(...c.segment);
  return o;
}

/** The joints a run recorded (filled crevices / V-crevices): an acute crevice at one is not reported. */
export function reportJoints(report: Record<string, unknown> | null | undefined): { bodies: string[]; locator: Vec3 }[] {
  const out: { bodies: string[]; locator: Vec3 }[] = [];
  const vc = (report?.vcrevices as { records?: unknown } | undefined)?.records;
  for (const r of [...(Array.isArray(report?.crevices) ? report.crevices : []), ...(Array.isArray(vc) ? vc : [])]) {
    if (!r || typeof r !== "object" || (r as Record<string, unknown>).status !== "filled") continue;
    const x = r as Record<string, unknown>;
    const b = Array.isArray(x.bodies) ? x.bodies.map(String) : typeof x.bodies === "string" ? x.bodies.split(/\s+/).filter(Boolean) : [];
    const l = Array.isArray(x.locator) ? x.locator.map(Number) : typeof x.locator === "string" ? x.locator.trim().split(/\s+/).map(Number) : [];
    if (b.length >= 2 && l.length >= 3 && l.slice(0, 3).every(Number.isFinite)) out.push({ bodies: b, locator: [l[0], l[1], l[2]] });
  }
  return out;
}
