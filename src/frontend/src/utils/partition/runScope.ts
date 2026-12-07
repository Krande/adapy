// Whether a run partitioned a SUBSET of the input (a few plates of a node) or all of it, for the
// badge in the run picker and the panel header: "Subset: 8 of 54 plates".
//
// The denominator is what the full node would partition: the input bodies less the ignored ones
// (the excludes). In order:
//   - a count the algorithm publishes with the excludes applied: report.json `scope.n_eligible_bodies`,
//     or `scope.n_input_bodies` when `scope.excludes_applied` is true;
//   - else `scope.n_input_bodies` less the run's excludes: `scope.n_excluded` (the run list sends
//     it), else the bodies the report's `excludes` rules resolved to.
// The hover says how many bodies the model has and how many are ignored. A `subset` field of the
// same shape is read when there is no `scope`; with neither, the bodies the run built are compared
// with the input bodies the viewer has.
//
// Pure.

export interface RunScopeInfo {
  readonly kind?: string;
  readonly bodies?: readonly string[];
  readonly n_bodies?: number;
  readonly n_input_bodies?: number;
  readonly n_eligible_bodies?: number;
  readonly excludes_applied?: boolean;
  readonly n_excluded?: number;
}

export interface RunScope {
  readonly subset: boolean;
  readonly n: number;
  /** The bodies the full node partitions (input less ignored); null when not known. */
  readonly of: number | null;
  /** All input bodies, ignored ones included; null when not known. */
  readonly model: number | null;
  /** Ignored bodies; null when not known. */
  readonly ignored: number | null;
}

const num = (v: unknown) => (typeof v === "number" && Number.isFinite(v) ? v : null);

/** The bodies a report's `excludes` rules resolved to (their union). */
export function excludedBodies(excludes: unknown): number | null {
  if (!Array.isArray(excludes)) return null;
  const out = new Set<string>();
  for (const e of excludes) if (e && typeof e === "object" && Array.isArray((e as { resolved?: unknown }).resolved)) for (const b of (e as { resolved: unknown[] }).resolved) out.add(String(b));
  return out.size;
}

/** A `scope` / `subset` record as a scope, or null. `excluded` is the run's ignored-body count. */
function fromRecord(s: unknown, excluded: number | null): RunScope | null {
  if (!s || typeof s !== "object") return null;
  const r = s as RunScopeInfo;
  const n = num(r.n_bodies) ?? (Array.isArray(r.bodies) ? r.bodies.length : null);
  if (n === null) return null;
  const input = num(r.n_input_bodies);
  let of: number | null = num(r.n_eligible_bodies) ?? (r.excludes_applied === true ? input : null);
  let model = r.excludes_applied === true ? null : input;
  let ignored: number | null = null;
  if (of !== null) {
    if (model !== null) ignored = model - of;
  } else if (input !== null) {
    ignored = num(r.n_excluded) ?? excluded;
    of = ignored !== null ? Math.max(n, input - ignored) : input;
    model = input;
  }
  return { subset: r.kind === "subset" || (of !== null && n < of), n, of, model, ignored };
}

/** The run's scope: its report's record, else the bodies it built (`modelBodies`) against the input
 *  bodies the viewer has (`inputBodies`); null when nothing tells. */
export function runScope(report: { scope?: unknown; subset?: unknown; excludes?: unknown } | null | undefined, fallback?: { modelBodies: number; inputBodies: number | null }): RunScope | null {
  const excluded = excludedBodies(report?.excludes);
  const own = fromRecord(report?.scope, excluded) ?? fromRecord(report?.subset, excluded);
  if (own) return own;
  if (!fallback || !fallback.modelBodies) return null;
  const of = fallback.inputBodies;
  return { subset: of !== null && fallback.modelBodies < of, n: fallback.modelBodies, of, model: of, ignored: null };
}

/** The badge's text ("Subset: 8 of 54 plates"), or null for a whole run. */
export function scopeBadge(s: RunScope | null): string | null {
  if (!s?.subset) return null;
  return `Subset: ${s.n}${s.of !== null ? ` of ${s.of}` : ""} plate${(s.of ?? s.n) === 1 ? "" : "s"}`;
}

/** The badge's hover: "(294 in the model, 240 ignored)". */
export function scopeHover(s: RunScope | null): string {
  if (!s?.subset) return "";
  const parts = [s.model !== null ? `${s.model} in the model` : null, s.ignored !== null ? `${s.ignored} ignored` : null].filter(Boolean);
  return `This run partitioned only some of the bodies${parts.length ? ` (${parts.join(", ")})` : ""}`;
}
