// Admin -> Database / Storage: "Purge out-of-date" and the cross-provider duplicates, as pure
// helpers -- what the spec is, when a preview may be confirmed, what a result says -- so the flow
// is tested without React or a server (db/db_purge.py, db/attr_precedence.py hold the rules).

import type {
    DbAttributePartition,
    DbOverlapGroup,
    DbPurgeKind,
    DbPurgeResult,
    DbPurgeSpec,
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

/** "provider-b in provider-a: 98%" for each measured direction of a group's pairs. */
export function coverageLines(group: DbOverlapGroup): string[] {
    const out: string[] = [];
    for (const p of group.pairs) {
        out.push(`${p.a.provider} in ${p.b.provider}: ${pct(p.a_in_b)}`);
        out.push(`${p.b.provider} in ${p.a.provider}: ${pct(p.b_in_a)}`);
    }
    return [...new Set(out)];
}

/** The best measured coverage of `loser`'s copy in `winner`'s, over the group's scope pairs. */
export function coverageOf(group: DbOverlapGroup, loser: string, winner: string): number | null {
    let best: number | null = null;
    for (const p of group.pairs) {
        const v = p.a.provider === loser && p.b.provider === winner ? p.a_in_b : p.b.provider === loser && p.a.provider === winner ? p.b_in_a : null;
        if (v !== null && v !== undefined && (best === null || v > best)) best = v;
    }
    return best;
}

/** The newest copy of a group by ingest date: the default "keep" suggestion. */
export function newestProvider(group: DbOverlapGroup): string | null {
    let best: {provider: string; at: string} | null = null;
    for (const m of group.members) {
        if (m.ingested_at && (!best || m.ingested_at > best.at)) best = {provider: m.provider, at: m.ingested_at};
    }
    return best?.provider ?? null;
}

export function resolveSpec(collections: string[] | "all", keepProvider: string, mode: "shadow" | "drop"): DbResolveSpec {
    return collections === "all"
        ? {keep_provider: keepProvider, all: true, mode}
        : {keep_provider: keepProvider, collections: [...collections], mode};
}
