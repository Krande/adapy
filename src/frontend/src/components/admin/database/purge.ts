// Admin -> Database / Storage: "Purge out-of-date" and the cross-provider duplicates, as pure
// helpers -- what the spec is, when a preview may be confirmed, what a result says -- so the flow
// is tested without React or a server (db/db_purge.py, db/attr_precedence.py hold the rules).

import type {
    DbAttributePartition,
    DbOverlapGroup,
    DbPurgeKind,
    DbPurgeResult,
    DbPurgeSpec,
    DbResolveResult,
    DbResolveSpec,
} from "@/services/api/adminDb";

export interface PurgeKindInfo {
    id: DbPurgeKind;
    label: string;
    description: string;
    /** Where it lives: the Database tab offers `db`, the Storage tab `objects`. */
    where: "db" | "objects";
}

export const PURGE_KINDS: readonly PurgeKindInfo[] = [
    {
        id: "unlisted",
        label: "Sets no longer listed",
        description: "Attribute-index sets whose collection their provider has not listed for N days.",
        where: "db",
    },
    {
        id: "shadowed",
        label: "Shadowed by another provider",
        description: "Sets another provider's readable copy outranks (resolved, or by precedence with measured coverage).",
        where: "db",
    },
    {
        id: "zombie_runs",
        label: "Stuck sweep runs",
        description: "Sweeps still 'running' with no heartbeat for a day: marked cancelled.",
        where: "db",
    },
    {
        id: "build_tables",
        label: "Build-table leftovers",
        description: "Attribute-index tables a dead ingest left unattached (never one an ingest is building).",
        where: "db",
    },
    {
        id: "asset_revisions",
        label: "Superseded asset revisions",
        description: "Published revisions older than their subject's newest complete one that no manifest names.",
        where: "objects",
    },
    {
        id: "staging",
        label: "Old staging",
        description: "assets/_staging groups untouched for N days that no live sweep or running job can own.",
        where: "objects",
    },
];

export const kindLabel = (id: string) => PURGE_KINDS.find((k) => k.id === id)?.label ?? id;

/** The spec a purge sends: kinds in a stable order, empty filters left out. */
export function purgeSpec(
    kinds: Iterable<DbPurgeKind>,
    filters: {scope?: string | null; provider?: string | null; collection?: string | null; olderThanDays?: number} = {},
): DbPurgeSpec {
    const order = PURGE_KINDS.map((k) => k.id);
    const spec: DbPurgeSpec = {kinds: [...new Set(kinds)].sort((a, b) => order.indexOf(a) - order.indexOf(b))};
    if (filters.scope) spec.scope = filters.scope;
    if (filters.provider) spec.provider = filters.provider;
    if (filters.collection) spec.collection = filters.collection.toLowerCase();
    if (filters.olderThanDays !== undefined) spec.older_than_days = filters.olderThanDays;
    return spec;
}

/** A spec as one comparable string (keys sorted, kinds sorted). */
export function specKey(spec: DbPurgeSpec): string {
    const norm: Record<string, unknown> = {
        kinds: [...spec.kinds].sort(),
        scope: spec.scope ?? null,
        provider: spec.provider ?? null,
        collection: spec.collection ? spec.collection.toLowerCase() : null,
        older_than_days: spec.older_than_days ?? 7,
    };
    return JSON.stringify(Object.keys(norm).sort().map((k) => [k, norm[k]]));
}

/** The per-collection row action: drop that set if it is out of date (unlisted, or shadowed). */
export function partitionPurgeSpec(p: DbAttributePartition): DbPurgeSpec | null {
    if (!p.scope || !p.provider || !p.collection) return null;
    return purgeSpec(["unlisted", "shadowed"], {scope: p.scope, provider: p.provider, collection: p.collection});
}

/** Why a partition is out of date, for its badge; null when it is not known to be. */
export function partitionStaleness(p: DbAttributePartition): string | null {
    if (p.shadowed_by) return `shadowed by ${p.shadowed_by}`;
    if (p.source_status === "unlisted") return "no longer listed by its provider";
    return null;
}

export type PurgePhase = "idle" | "previewing" | "preview" | "confirming" | "done" | "error";

export interface PurgeState {
    phase: PurgePhase;
    /** The spec the shown preview was made for: a confirm sends exactly this, with its token. */
    previewSpec: DbPurgeSpec | null;
    preview: DbPurgeResult | null;
    result: DbPurgeResult | null;
    error: string | null;
}

export const PURGE_IDLE: PurgeState = {phase: "idle", previewSpec: null, preview: null, result: null, error: null};

export type PurgeAction =
    | {type: "preview"}
    | {type: "previewed"; spec: DbPurgeSpec; preview: DbPurgeResult}
    | {type: "confirm"}
    | {type: "confirmed"; result: DbPurgeResult}
    | {type: "failed"; error: string}
    | {type: "close"};

export function purgeReducer(state: PurgeState, action: PurgeAction): PurgeState {
    switch (action.type) {
        case "preview":
            return {...PURGE_IDLE, phase: "previewing"};
        case "previewed":
            return {...PURGE_IDLE, phase: "preview", previewSpec: action.spec, preview: action.preview};
        case "confirm":
            return state.phase === "preview" ? {...state, phase: "confirming", error: null} : state;
        case "confirmed":
            return {...state, phase: "done", result: action.result};
        case "failed":
            // A failed confirm keeps nothing to confirm again: the token may be spent, preview anew.
            return {...state, phase: "error", error: action.error, preview: state.phase === "confirming" ? null : state.preview};
        case "close":
            return PURGE_IDLE;
    }
}

/** Whether the shown preview may be confirmed for the spec on screen: it was made for that very
 *  spec, it removes something, and its token has not expired. */
export function confirmable(state: PurgeState, spec: DbPurgeSpec, now: Date = new Date()): boolean {
    const p = state.preview;
    if (state.phase !== "preview" || !p || !state.previewSpec) return false;
    if (specKey(state.previewSpec) !== specKey(spec)) return false;
    if (p.expires_at && new Date(p.expires_at).getTime() <= now.getTime()) return false;
    return Object.values(p.kinds).some((k) => (k?.count ?? 0) > 0);
}

/** The confirm request: the preview's own spec and token -- never the form's current state. */
export function confirmRequest(state: PurgeState): {spec: DbPurgeSpec; token: string} | null {
    if (!state.preview || !state.previewSpec) return null;
    return {spec: state.previewSpec, token: state.preview.token};
}

/** One line per kind: "Sets no longer listed: 3 (1.2 GB), 2 protected". */
export function purgeLines(result: DbPurgeResult, fmtBytes: (n: number) => string): string[] {
    return PURGE_KINDS.filter((k) => result.kinds[k.id]).map((k) => {
        const r = result.kinds[k.id]!;
        const extra = [
            r.protected ? `${r.protected} protected` : null,
            r.skipped?.length ? `${r.skipped.length} changed since the preview, left alone` : null,
            r.errors?.length ? `${r.errors.length} error(s)` : null,
        ].filter(Boolean);
        return `${k.label}: ${r.count.toLocaleString()}${r.bytes ? ` (${fmtBytes(r.bytes)})` : ""}${extra.length ? `, ${extra.join(", ")}` : ""}`;
    });
}

// --- cross-provider duplicates ---------------------------------------------------------------------

/** A coverage as a percentage with one decimal where it has one (98.5% must not read as 99%: the
 *  default minimum is 95%). */
export const pct = (n: number | null | undefined) => (n === null || n === undefined ? "—" : `${(n * 100).toFixed(1).replace(/\.0$/, "")}%`);

type OverlapPair = DbOverlapGroup["pairs"][number];
export interface CoverageInfo {
    value: number;
    /** Counted over every row (as before a drop), not estimated from the sample. */
    exact: boolean;
}

/** One direction of a pair: the exact count when there is one, else the sample's estimate. */
function direction(p: OverlapPair, side: "a_in_b" | "b_in_a"): CoverageInfo | null {
    const exact = side === "a_in_b" ? p.exact_a_in_b : p.exact_b_in_a;
    if (exact !== null && exact !== undefined) return {value: exact, exact: true};
    const sampled = p[side];
    return sampled === null || sampled === undefined ? null : {value: sampled, exact: false};
}

/** "94.5% exact" / "96% sampled". */
export const coverageText = (c: CoverageInfo | null | undefined, kind?: "exact" | "sampled") =>
    c ? `${pct(c.value)} ${kind ?? (c.exact ? "exact" : "sampled")}` : pct(null);

/** "provider-b in provider-a: 98% sampled" for each measured direction of a group's pairs. */
export function coverageLines(group: DbOverlapGroup): string[] {
    const out: string[] = [];
    for (const p of group.pairs) {
        out.push(`${p.a.provider} in ${p.b.provider}: ${coverageText(direction(p, "a_in_b"))}`);
        out.push(`${p.b.provider} in ${p.a.provider}: ${coverageText(direction(p, "b_in_a"))}`);
    }
    return [...new Set(out)];
}

/** The best known coverage of `loser`'s copy in `winner`'s over the group's scope pairs, and whether
 *  it was counted exactly (a pair's exact count stands in for its sampled estimate). */
export function coverageInfo(group: DbOverlapGroup, loser: string, winner: string): CoverageInfo | null {
    let best: CoverageInfo | null = null;
    for (const p of group.pairs) {
        const v =
            p.a.provider === loser && p.b.provider === winner
                ? direction(p, "a_in_b")
                : p.b.provider === loser && p.a.provider === winner
                  ? direction(p, "b_in_a")
                  : null;
        if (v && (best === null || v.value > best.value)) best = v;
    }
    return best;
}

/** The best known coverage of `loser`'s copy in `winner`'s, over the group's scope pairs. */
export function coverageOf(group: DbOverlapGroup, loser: string, winner: string): number | null {
    return coverageInfo(group, loser, winner)?.value ?? null;
}

/** The newest copy of a group by ingest date: the default "keep" suggestion. */
export function newestProvider(group: DbOverlapGroup): string | null {
    let best: {provider: string; at: string} | null = null;
    for (const m of group.members) {
        if (m.ingested_at && (!best || m.ingested_at > best.at)) best = {provider: m.provider, at: m.ingested_at};
    }
    return best?.provider ?? null;
}

export function resolveSpec(
    collections: string[] | "all",
    keepProvider: string,
    mode: "shadow" | "drop",
    minCoverage?: number,
): DbResolveSpec {
    const spec: DbResolveSpec =
        collections === "all"
            ? {keep_provider: keepProvider, all: true, mode}
            : {keep_provider: keepProvider, collections: [...collections], mode};
    if (minCoverage !== undefined) spec.min_coverage = minCoverage;
    return spec;
}

// --- bulk "keep provider" ---------------------------------------------------------------------------

/** The lowest coverage a bulk keep may be asked for, and its default (every node covered). */
export const BULK_MIN_THRESHOLD = 0.5;
export const BULK_DEFAULT_THRESHOLD = 1;
/** Collections per resolve call: a drop counts each loser's exact coverage (a full read) in its
 *  preview and removes its partition in its confirm, so a long list is sent in batches -- smaller for
 *  a drop -- each previewed (its own token) and confirmed in turn. */
export const BULK_BATCH_SIZE = 25;
export const BULK_DROP_BATCH_SIZE = 10;
/** Overlap measured longer ago than this must be measured again before a bulk drop. */
export const OVERLAP_STALE_MS = 24 * 60 * 60 * 1000;

/** The providers seen in the measured overlaps, most collections first. */
export function overlapProviders(groups: readonly DbOverlapGroup[]): string[] {
    const n = new Map<string, number>();
    for (const g of groups) for (const p of new Set(g.providers)) n.set(p, (n.get(p) ?? 0) + 1);
    return [...n.entries()].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0])).map(([p]) => p);
}

export interface BulkPick {
    collection: string;
    /** The other providers, whose copies lose. */
    losers: string[];
    /** The lowest of their coverages in the kept copy -- an estimate unless `exact`: the server
     *  counts every row before a drop and refuses what falls short. */
    coverage: number;
    exact: boolean;
    /** Bytes of the losing copies. */
    bytes: number;
}

export interface BulkSelection {
    provider: string;
    threshold: number;
    picked: BulkPick[];
    /** Groups holding the provider where another provider's coverage in it is below the threshold. */
    below: {collection: string; coverage: number; exact: boolean}[];
    /** Groups holding the provider with an unmeasured coverage: skipped, measure first. */
    unmeasured: {collection: string; providers: string[]}[];
    bytes: number;
}

/** The collections a bulk keep of `provider` takes: each group the provider is in where EVERY other
 *  provider's measured coverage in the provider's copy is at least `threshold`. Pure; an explicit list
 *  that matches what the admin sees, never "all". */
export function bulkSelection(groups: readonly DbOverlapGroup[], provider: string, threshold: number): BulkSelection {
    const picked: BulkPick[] = [];
    const below: BulkSelection["below"] = [];
    const unmeasured: BulkSelection["unmeasured"] = [];
    for (const g of groups) {
        if (!g.providers.includes(provider)) continue;
        const losers = g.providers.filter((p) => p !== provider);
        if (losers.length === 0) continue;
        const cov = losers.map((p) => [p, coverageInfo(g, p, provider)] as const);
        const missing = cov.filter(([, c]) => c === null).map(([p]) => p);
        if (missing.length) {
            unmeasured.push({collection: g.collection, providers: missing});
            continue;
        }
        const infos = cov.map(([, c]) => c as CoverageInfo);
        const worst = Math.min(...infos.map((c) => c.value));
        const exact = infos.every((c) => c.exact);
        if (worst + 1e-9 < threshold) {
            below.push({collection: g.collection, coverage: worst, exact});
            continue;
        }
        const bytes = g.members.filter((m) => m.provider !== provider).reduce((s, m) => s + (m.bytes || 0), 0);
        picked.push({collection: g.collection, losers, coverage: worst, exact, bytes});
    }
    return {provider, threshold, picked, below, unmeasured, bytes: picked.reduce((s, p) => s + p.bytes, 0)};
}

/** A threshold typed in percent, as a fraction; null when it is not a number in [50, 100]. */
export function parseThreshold(percent: string): number | null {
    const v = Number(percent);
    if (!percent.trim() || !Number.isFinite(v) || v < BULK_MIN_THRESHOLD * 100 || v > 100) return null;
    return v / 100;
}

/** Whether overlap measured at `computedAt` is too old (or was never measured) for a bulk drop. */
export function overlapsStale(computedAt: string | null | undefined, now: Date = new Date()): boolean {
    if (!computedAt) return true;
    const t = new Date(computedAt).getTime();
    return !Number.isFinite(t) || now.getTime() - t > OVERLAP_STALE_MS;
}

export function chunk<T>(items: readonly T[], size: number): T[][] {
    const out: T[][] = [];
    for (let i = 0; i < items.length; i += size) out.push(items.slice(i, i + size));
    return out;
}

/** The resolve specs of a bulk keep: the picked collections in batches, the threshold sent as
 *  `min_coverage` so the server checks it again. */
export function bulkSpecs(
    sel: BulkSelection,
    mode: "shadow" | "drop",
    batchSize = mode === "drop" ? BULK_DROP_BATCH_SIZE : BULK_BATCH_SIZE,
): DbResolveSpec[] {
    return chunk(
        sel.picked.map((p) => p.collection),
        batchSize,
    ).map((cols) => resolveSpec(cols, sel.provider, mode, sel.threshold));
}

/** Everything on screen a bulk preview was made for: a change to any of it un-confirms the preview. */
export function bulkKey(specs: readonly DbResolveSpec[], computedAt: string | null | undefined): string {
    return JSON.stringify({specs, computedAt: computedAt ?? null});
}

/** Batch results as one: entries concatenated, totals summed. */
export function mergeResolveResults(results: readonly DbResolveResult[]): DbResolveResult | null {
    if (!results.length) return null;
    const first = results[0];
    const sum = (k: "rows" | "bytes" | "frees_bytes" | "resolved") => results.reduce((s, r) => s + (r[k] || 0), 0);
    const skipped = results.flatMap((r) => r.skipped ?? []);
    return {
        dry_run: results.every((r) => r.dry_run),
        keep_provider: first.keep_provider,
        mode: first.mode,
        collections: results.flatMap((r) => r.collections),
        refused: results.flatMap((r) => r.refused),
        missing: results.flatMap((r) => r.missing ?? []),
        grants: results.flatMap((r) => r.grants),
        resolved: sum("resolved"),
        rows: sum("rows"),
        bytes: sum("bytes"),
        frees_bytes: sum("frees_bytes"),
        errors: results.flatMap((r) => r.errors),
        ...(skipped.length ? {skipped} : {}),
    };
}

/** A bulk preview: the specs it was made for (one per batch), each batch's preview (with its token),
 *  and the on-screen key it belongs to. */
export interface BulkPreview {
    key: string;
    specs: DbResolveSpec[];
    previews: DbResolveResult[];
}

/** Whether a bulk preview may be confirmed for what is on screen now: made for this very key, every
 *  batch has a token that has not expired, overlap is fresh enough for a drop, and it resolves
 *  something. */
export function bulkConfirmable(
    p: BulkPreview | null,
    currentKey: string,
    opts: {stale: boolean; now?: Date},
): boolean {
    if (!p || p.key !== currentKey || p.previews.length !== p.specs.length) return false;
    const now = (opts.now ?? new Date()).getTime();
    for (const r of p.previews) {
        if (!r.token) return false;
        if (r.expires_at && new Date(r.expires_at).getTime() <= now) return false;
    }
    if (opts.stale && p.specs.some((s) => s.mode === "drop")) return false;
    return p.previews.some((r) => r.collections.length > 0);
}

/** The confirm requests: each batch's previewed spec and its token -- never the form's newer state.
 *  A batch whose preview resolves nothing is left out. */
export function bulkConfirmRequests(p: BulkPreview): {spec: DbResolveSpec; token: string}[] {
    return p.specs
        .map((spec, i) => ({spec, token: p.previews[i]?.token ?? "", n: p.previews[i]?.collections.length ?? 0}))
        .filter((r) => r.token && r.n > 0)
        .map(({spec, token}) => ({spec, token}));
}

/** "Confirm: drop 12 copies, free 3.4 GB" / "Confirm: shadow 12 copies". */
export function bulkConfirmLabel(merged: DbResolveResult, fmtBytes: (n: number) => string): string {
    const n = merged.collections.length;
    const copies = `${n} cop${n === 1 ? "y" : "ies"}`;
    return merged.mode === "drop" ? `Confirm: drop ${copies}, free ${fmtBytes(merged.frees_bytes)}` : `Confirm: shadow ${copies}`;
}

type ResolveCall = (spec: DbResolveSpec, dryRun: boolean, token?: string) => Promise<DbResolveResult>;

/** Preview every batch in turn. */
export async function runBulkPreview(
    specs: readonly DbResolveSpec[],
    key: string,
    call: ResolveCall,
    onProgress: (done: number, total: number) => void = () => {},
): Promise<BulkPreview> {
    const previews: DbResolveResult[] = [];
    for (const spec of specs) {
        previews.push(await call(spec, true));
        onProgress(previews.length, specs.length);
    }
    return {key, specs: [...specs], previews};
}

/** Confirm the previewed batches one by one, each with its own token. Stops at the first failure and
 *  says how far it got; the results of the batches that ran are kept. */
export async function runBulkConfirm(
    p: BulkPreview,
    call: ResolveCall,
    onProgress: (done: number, total: number) => void = () => {},
    describe: (e: unknown) => string = (e) => (e instanceof Error ? e.message : String(e)),
): Promise<{results: DbResolveResult[]; error: string | null}> {
    const reqs = bulkConfirmRequests(p);
    const results: DbResolveResult[] = [];
    for (const r of reqs) {
        try {
            results.push(await call(r.spec, false, r.token));
        } catch (e) {
            return {results, error: `batch ${results.length + 1} of ${reqs.length} failed: ${describe(e)}`};
        }
        onProgress(results.length, reqs.length);
    }
    return {results, error: null};
}
