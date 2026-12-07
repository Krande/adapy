// What changed between two runs of the partition, cell by cell. Ids differ between builds, so a
// cell of the new run is matched to the old one by LOCATOR (its inside point located in the old
// build), never by id:
//   new      : its point lies in no old cell, or the old cell it lies in is not the same shape
//              (volume differs by more than `rtol`) -- it was cut or merged;
//   changed  : same shape, but its technique or reason changed;
//   (absent) : unchanged.
// No stores, no three.js: node-testable.

import type { TopoIndex } from "@/topo/model";
import { locate } from "@/topo/ref";

export type CellChange = "new" | "changed";

export const DIFF_COLORS: Readonly<Record<CellChange | "same", string>> = { new: "#3b82f6", changed: "#d946ef", same: "#6b7280" };

export function diffRuns(prev: TopoIndex, next: TopoIndex, technique?: (index: TopoIndex, cell: number) => string | undefined, rtol = 1e-3): Map<number, CellChange> {
  const out = new Map<number, CellChange>();
  const tech = technique ?? ((ix, c) => ix.cell(c)?.attrs.technique as string | undefined);
  const tol = Math.max(prev.tol, next.tol);
  for (const c of next.model.cells) {
    const r = locate(prev, { kind: "solid", point: c.point }, tol);
    if (r.status !== "ok") {
      out.set(c.id, "new");
      continue;
    }
    const old = prev.cell(r.id)!;
    if (Math.abs(old.volume - c.volume) > rtol * Math.max(old.volume, c.volume, 1e-30)) {
      out.set(c.id, "new");
      continue;
    }
    if (tech(prev, old.id) !== tech(next, c.id) || (old.attrs.reason ?? "") !== (c.attrs.reason ?? "")) out.set(c.id, "changed");
  }
  return out;
}

export function diffCounts(diff: ReadonlyMap<number, CellChange>, total: number): { new: number; changed: number; same: number } {
  let n = 0;
  let ch = 0;
  for (const v of diff.values()) {
    if (v === "new") n++;
    else ch++;
  }
  return { new: n, changed: ch, same: total - n - ch };
}
