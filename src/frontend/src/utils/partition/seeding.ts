// Edge seeding, Abaqus's way: a seed is a number of divisions on an edge, set by number or by a
// target size, with a constraint the mesher must respect when it adjusts it --
//
//   free  : the mesher may change it;
//   min   : the mesher may increase it, never decrease (Abaqus "allow the number of elements to
//           increase only");
//   fixed : the mesher may not change it ("do not allow the number of elements to change").
//
// Plus one rule of our own for hex20 (second-order) sweeps: an EVEN count through the thickness
// (the edges along a swept cell's sweep direction, seed role "sweep"), so mid-side nodes land on
// the mid-surface.

import type { EdgeSeed, SeedConstraint } from "@/topo/model";

export const SEED_CONSTRAINTS: readonly SeedConstraint[] = ["free", "min", "fixed"];

export const SEED_CONSTRAINT_LABELS: Readonly<Record<SeedConstraint, string>> = {
  free: "Free",
  min: "Can increase only",
  fixed: "Cannot change",
};

/** Divisions for a target element size (at least one). */
export function seedCountFromSize(length: number, size: number): number {
  if (!(size > 0) || !(length > 0)) return 1;
  return Math.max(1, Math.ceil(length / size - 1e-9));
}

export function makeEven(n: number): number {
  return n % 2 === 0 ? n : n + 1;
}

/** Whether an edge is a through-thickness edge (where the hex20 even rule applies). */
export function isThroughThickness(seed: Pick<EdgeSeed, "role"> | undefined): boolean {
  return seed?.role === "sweep";
}

/** Whether a mesher's division count `n` honours `seed`'s constraint. */
export function admissibleCount(n: number, seed: Pick<EdgeSeed, "n" | "constraint">): boolean {
  if (seed.constraint === "fixed") return n === seed.n;
  if (seed.constraint === "min") return n >= seed.n;
  return n >= 1;
}

/** The count a mesher proposing `proposed` must use under `seed`'s constraint. */
export function constrainedCount(proposed: number, seed: Pick<EdgeSeed, "n" | "constraint">): number {
  if (seed.constraint === "fixed") return seed.n;
  if (seed.constraint === "min") return Math.max(seed.n, proposed);
  return Math.max(1, proposed);
}

export interface SeedRequest {
  /** By number. */
  readonly n?: number;
  /** By size (used when `n` is not given). */
  readonly size?: number;
  readonly constraint?: SeedConstraint;
  /** Even divisions through the thickness (hex20). */
  readonly even?: boolean;
}

/** The seed an edge gets from a request: `n`, else from `size`; even when asked and the edge is
 *  a through-thickness one (or `forceEven`). */
export function seedFor(edgeLength: number, current: EdgeSeed | undefined, req: SeedRequest, forceEven = false): EdgeSeed {
  let n = req.n !== undefined ? Math.max(1, Math.round(req.n)) : seedCountFromSize(edgeLength, req.size ?? 0);
  if ((req.even && isThroughThickness(current)) || forceEven) n = makeEven(n);
  return { n, role: current?.role ?? "other", source: "user", constraint: req.constraint ?? current?.constraint ?? "free" };
}
