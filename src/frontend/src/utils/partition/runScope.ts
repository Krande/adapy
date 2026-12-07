// Whether a run partitioned a SUBSET of the input (a few plates of a node) or all of it, for the
// badge in the run picker and the panel header: "Subset: 8 of 294 plates".
//
// From report.json `scope` ({kind: "subset", bodies, n_bodies, n_input_bodies}), else a `subset`
// field of the same shape, else the bodies the run built against the input bodies the viewer has.
//
// Pure.

export interface RunScopeInfo {
  readonly kind?: string;
  readonly bodies?: readonly string[];
  readonly n_bodies?: number;
  readonly n_input_bodies?: number;
}

export interface RunScope {
  readonly subset: boolean;
  readonly n: number;
  /** All input bodies; null when not known. */
  readonly of: number | null;
}

const num = (v: unknown) => (typeof v === "number" && Number.isFinite(v) ? v : null);

/** A `scope` / `subset` record as a scope, or null. */
function fromRecord(s: unknown): RunScope | null {
  if (!s || typeof s !== "object") return null;
  const r = s as RunScopeInfo;
  const n = num(r.n_bodies) ?? (Array.isArray(r.bodies) ? r.bodies.length : null);
  if (n === null) return null;
  const of = num(r.n_input_bodies);
  return { subset: r.kind === "subset" || (of !== null && n < of), n, of };
}

/** The run's scope: its report's record, else the bodies it built (`modelBodies`) against the input
 *  bodies the viewer has (`inputBodies`); null when nothing tells. */
export function runScope(report: { scope?: unknown; subset?: unknown } | null | undefined, fallback?: { modelBodies: number; inputBodies: number | null }): RunScope | null {
  const own = fromRecord(report?.scope) ?? fromRecord(report?.subset);
  if (own) return own;
  if (!fallback || !fallback.modelBodies) return null;
  const of = fallback.inputBodies;
  return { subset: of !== null && fallback.modelBodies < of, n: fallback.modelBodies, of };
}

/** The badge's text ("Subset: 8 of 294 plates"), or null for a whole run. */
export function scopeBadge(s: RunScope | null): string | null {
  if (!s?.subset) return null;
  return `Subset: ${s.n}${s.of !== null ? ` of ${s.of}` : ""} plate${(s.of ?? s.n) === 1 ? "" : "s"}`;
}
