import React, {useCallback, useEffect, useState} from "react";

import type {DbOverlapGroup, DbOverlaps, DbPrecedenceRule, DbResolveResult} from "@/services/api/adminDb";
import {ApiError, viewerApi} from "@/services/viewerApi";
import {formatBytes} from "@/utils/format";

import {coverageLines, coverageOf, newestProvider, pct, resolveSpec} from "./purge";

// Admin -> Database -> Attribute index -> "Duplicates across providers": the same collection
// indexed by two providers (their node ids differ by design, so the copies are matched by
// full_name, else source_ref, on a ~1% sample). Per collection: each provider's rows, bytes,
// revision and ingest date, and the measured coverage both ways. "Keep <provider>" previews
// resolving the others against it -- the grants a scope needs to read the kept copy are listed and
// created first -- and Confirm runs it. Precedence rules (which provider wins where) are edited
// below. Rules: db/attr_precedence.py.

const errText = (e: unknown) => (e instanceof ApiError ? e.detail || e.message : e instanceof Error ? e.message : String(e));
const bytes = (n: number | null | undefined) => formatBytes(n, {compact: true});
const fmtTime = (iso: string | null | undefined) => (iso ? new Date(iso).toLocaleString() : "—");
const btn = "rounded-sm px-2 py-0.5 text-xs disabled:opacity-50";

export const ResolvePreview: React.FC<{result: DbResolveResult}> = ({result}) => (
    <div className="text-[11px] text-gray-300 space-y-1" data-resolve-preview>
        <div>
            {result.dry_run ? "Would" : "Did"} {result.mode === "drop" ? "drop" : "shadow"} <b>{result.collections.length}</b> copy(ies)
            of other providers, keeping {result.keep_provider}'s — {result.rows.toLocaleString()} row(s), {bytes(result.bytes)}
            {result.mode === "drop" ? `, ${bytes(result.frees_bytes)} freed` : " (hidden; purge “Shadowed” frees them)"}.
        </div>
        {result.grants.length > 0 && (
            <div className="text-amber-200" data-resolve-grants>
                {result.dry_run ? "Grants created first" : "Grants created"} so each scope keeps reading the collection:{" "}
                {result.grants.map((g) => `${g.collection} → ${g.target_scope}`).join(", ")}
            </div>
        )}
        {result.collections.length > 0 && (
            <table className="w-full">
                <thead className="text-gray-500 text-left">
                    <tr>
                        <th>Collection</th>
                        <th>Loses</th>
                        <th>Scope</th>
                        <th>Read instead from</th>
                        <th className="text-right">Coverage</th>
                        <th className="text-right">Rows</th>
                        <th className="text-right">Size</th>
                    </tr>
                </thead>
                <tbody>
                    {result.collections.map((e) => (
                        <tr key={`${e.collection}|${e.provider}|${e.scope}`} className="border-t border-gray-800">
                            <td className="text-gray-200">{e.collection}</td>
                            <td>{e.provider}</td>
                            <td className="text-gray-500 break-all">{e.scope}</td>
                            <td className="text-gray-400">{e.keep ? `${e.keep.scope}${e.grant ? " (granted)" : ""}` : "—"}</td>
                            <td className="text-right">{pct(e.coverage)}</td>
                            <td className="text-right">{e.rows.toLocaleString()}</td>
                            <td className="text-right">{bytes(e.bytes)}</td>
                        </tr>
                    ))}
                </tbody>
            </table>
        )}
        {result.refused.length > 0 && (
            <ul className="ml-3 text-amber-300" data-resolve-refused>
                {result.refused.map((e) => (
                    <li key={`${e.collection}|${e.provider}|${e.scope}`}>
                        {e.collection} ({e.provider} in {e.scope}) left alone: {e.reason}
                    </li>
                ))}
            </ul>
        )}
        {result.errors.map((e) => (
            <div key={e} className="text-red-300">{e}</div>
        ))}
    </div>
);

/** "Keep <provider>": preview, then confirm exactly that spec. */
const KeepAction: React.FC<{collections: string[] | "all"; provider: string; onDone: () => void; label?: string}> = ({
    collections,
    provider,
    onDone,
    label,
}) => {
    const [mode, setMode] = useState<"shadow" | "drop">("shadow");
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const [preview, setPreview] = useState<DbResolveResult | null>(null);
    const [done, setDone] = useState<DbResolveResult | null>(null);
    const spec = resolveSpec(collections, provider, mode);
    const run = async (dryRun: boolean) => {
        setBusy(true);
        setError(null);
        try {
            const r = await viewerApi.adminDbAttrResolve(spec, dryRun);
            if (dryRun) {
                setPreview(r);
                setDone(null);
            } else {
                setPreview(null);
                setDone(r);
                onDone();
            }
        } catch (e) {
            setError(errText(e));
        } finally {
            setBusy(false);
        }
    };
    const current = preview && preview.mode === mode ? preview : null;
    return (
        <div className="space-y-1">
            <div className="flex flex-wrap items-center gap-2">
                <button type="button" className={`${btn} bg-gray-700 hover:bg-gray-600`} disabled={busy} onClick={() => void run(true)}>
                    {label ?? `Keep ${provider}`}
                </button>
                <select
                    className="bg-gray-800 border border-gray-700 rounded-sm text-[11px]"
                    value={mode}
                    onChange={(e) => setMode(e.target.value as "shadow" | "drop")}
                    aria-label="what happens to the other copies"
                >
                    <option value="shadow">shadow the others</option>
                    <option value="drop">drop the others</option>
                </select>
                {current && current.collections.length > 0 && (
                    <button type="button" className={`${btn} bg-red-700 hover:bg-red-600`} disabled={busy} onClick={() => void run(false)}>
                        Confirm: {mode} {current.collections.length} copy(ies)
                        {current.grants.length ? `, grant ${current.grants.length}` : ""}
                    </button>
                )}
            </div>
            {error && <div className="text-[11px] text-red-300">{error}</div>}
            {current && <ResolvePreview result={current}/>}
            {done && <ResolvePreview result={done}/>}
        </div>
    );
};

export const OverlapGroupRow: React.FC<{group: DbOverlapGroup; onDone: () => void}> = ({group, onDone}) => {
    const newest = newestProvider(group);
    return (
        <div className="border-t border-gray-800 pt-1.5 space-y-1" data-overlap-group={group.collection}>
            <div className="text-[11px] text-gray-200">
                <b>{group.collection}</b> · {group.providers.join(", ")} · {bytes(group.bytes)}
                <span className="text-gray-500"> · {coverageLines(group).join(" · ")}</span>
            </div>
            <table className="w-full text-[11px]">
                <tbody>
                    {group.members.map((m) => (
                        <tr key={`${m.provider}|${m.scope}`} className="text-gray-400">
                            <td className="text-gray-200">{m.provider}{m.provider === newest ? <span className="text-green-400"> (newest)</span> : null}</td>
                            <td className="break-all">{m.scope}</td>
                            <td className="text-right">{m.rows.toLocaleString()} rows</td>
                            <td className="text-right">{bytes(m.bytes)}</td>
                            <td>rev {m.revision ?? "—"}</td>
                            <td>{fmtTime(m.ingested_at)}</td>
                            <td className="text-amber-300">{m.shadowed_by ? `shadowed by ${m.shadowed_by}` : ""}</td>
                        </tr>
                    ))}
                </tbody>
            </table>
            {group.resolutions.length > 0 && (
                <div className="text-[11px] text-gray-500">
                    Resolved: {group.resolutions.map((r) => `${r.loser} loses to ${r.winner} (${r.mode}, ${pct(r.coverage)})`).join("; ")}
                </div>
            )}
            <div className="flex flex-wrap gap-3">
                {group.providers.map((p) => {
                    const others = group.providers.filter((o) => o !== p);
                    const cov = others.map((o) => coverageOf(group, o, p));
                    return (
                        <div key={p} title={`Coverage of the others in ${p}: ${cov.map(pct).join(", ")}`}>
                            <KeepAction collections={[group.collection]} provider={p} onDone={onDone}/>
                        </div>
                    );
                })}
            </div>
        </div>
    );
};

const RulesEditor: React.FC = () => {
    const [rules, setRules] = useState<DbPrecedenceRule[] | null>(null);
    const [error, setError] = useState<string | null>(null);
    const [busy, setBusy] = useState(false);
    const [draft, setDraft] = useState({scope: "*", collection: "", providers: "", mode: "shadow" as "shadow" | "drop", cov: "0.95"});
    useEffect(() => {
        viewerApi.adminDbAttrPrecedence().then(setRules, (e) => setError(errText(e)));
    }, []);
    const save = async (next: DbPrecedenceRule[]) => {
        setBusy(true);
        setError(null);
        try {
            setRules(await viewerApi.adminDbSetAttrPrecedence(next));
        } catch (e) {
            setError(errText(e));
        } finally {
            setBusy(false);
        }
    };
    const add = () => {
        const rule: DbPrecedenceRule = {
            scope_pattern: draft.scope.trim() || "*",
            collection: draft.collection.trim() || null,
            providers: draft.providers.split(",").map((p) => p.trim()).filter(Boolean),
            mode: draft.mode,
            min_coverage: Number(draft.cov) || 0.95,
        };
        void save([...(rules ?? []), rule]);
    };
    const input = "bg-gray-800 border border-gray-700 rounded-sm px-1.5 py-0.5 text-[11px]";
    return (
        <div className="space-y-1" data-precedence-rules>
            <h5 className="text-[11px] font-semibold text-gray-300">Provider precedence</h5>
            <p className="text-[11px] text-gray-500">
                The first provider wins. The most specific rule applies (a collection over a scope pattern over *). A rule hides a
                copy at search time only where the winner's copy is readable and covers at least its minimum, as measured above.
            </p>
            {rules && rules.length === 0 && <div className="text-[11px] text-gray-500">No rules: every provider's copy is searched.</div>}
            {rules?.map((r, i) => (
                <div key={`${r.scope_pattern}|${r.collection ?? ""}`} className="flex items-center gap-2 text-[11px] text-gray-300">
                    <span>{r.scope_pattern}{r.collection ? ` / ${r.collection}` : ""}:</span>
                    <span className="text-gray-200">{r.providers.join(" > ")}</span>
                    <span className="text-gray-500">{r.mode}, ≥ {pct(r.min_coverage)}</span>
                    <button type="button" className="text-red-300 hover:text-red-200" disabled={busy} onClick={() => void save(rules.filter((_, j) => j !== i))}>
                        remove
                    </button>
                </div>
            ))}
            <div className="flex flex-wrap items-center gap-1">
                <input className={`${input} w-28`} value={draft.scope} onChange={(e) => setDraft({...draft, scope: e.target.value})} aria-label="scope pattern" placeholder="* or projects/*"/>
                <input className={`${input} w-28`} value={draft.collection} onChange={(e) => setDraft({...draft, collection: e.target.value})} aria-label="collection" placeholder="every collection"/>
                <input className={`${input} w-48`} value={draft.providers} onChange={(e) => setDraft({...draft, providers: e.target.value})} aria-label="providers in order" placeholder="winner, loser"/>
                <select className={input} value={draft.mode} onChange={(e) => setDraft({...draft, mode: e.target.value as "shadow" | "drop"})} aria-label="mode">
                    <option value="shadow">shadow</option>
                    <option value="drop">drop</option>
                </select>
                <input className={`${input} w-14`} value={draft.cov} onChange={(e) => setDraft({...draft, cov: e.target.value})} aria-label="minimum coverage"/>
                <button type="button" className={`${btn} bg-blue-700 hover:bg-blue-600`} disabled={busy} onClick={add}>
                    Add rule
                </button>
            </div>
            {error && <div className="text-[11px] text-red-300">{error}</div>}
        </div>
    );
};

/** Value lists for keys ingested before top-N histograms: a bounded slice per call, looped. */
const ValuesBackfill: React.FC = () => {
    const [note, setNote] = useState<string | null>(null);
    const [busy, setBusy] = useState(false);
    const run = async () => {
        setBusy(true);
        try {
            let last = Number.POSITIVE_INFINITY;
            let done = 0;
            for (;;) {
                const r = await viewerApi.adminDbAttrValuesBackfill();
                done += r.done.length;
                setNote(`${done} key(s) done, ${r.remaining} left${r.errors?.length ? `, ${r.errors.length} error(s)` : ""}`);
                if (r.remaining === 0 || r.remaining >= last) break; // done, or no progress
                last = r.remaining;
            }
        } catch (e) {
            setNote(errText(e));
        } finally {
            setBusy(false);
        }
    };
    return (
        <div className="flex items-center gap-2 text-[11px]">
            <button type="button" className={`${btn} bg-gray-700 hover:bg-gray-600`} disabled={busy} onClick={() => void run()}
                title="Give high-cardinality keys of older sets their top-2000 value lists, so value suggestions stop scanning">
                {busy ? "Backfilling…" : "Backfill value lists"}
            </button>
            {note && <span className="text-gray-400">{note}</span>}
        </div>
    );
};

export const CrossProviderBody: React.FC<{overlaps: DbOverlaps; onDone: () => void}> = ({overlaps, onDone}) => (
    <>
        {overlaps.groups.length === 0 ? (
            <div className="text-[11px] text-gray-500">No collection is indexed by more than one provider{overlaps.computed_at ? "" : " (not measured yet)"}.</div>
        ) : (
            overlaps.groups.map((g) => <OverlapGroupRow key={g.collection} group={g} onDone={onDone}/>)
        )}
    </>
);

const CrossProviderSection: React.FC<{onDone: () => void}> = ({onDone}) => {
    const [overlaps, setOverlaps] = useState<DbOverlaps | null>(null);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const load = useCallback(async (refresh: boolean) => {
        setBusy(true);
        setError(null);
        try {
            setOverlaps(await viewerApi.adminDbAttrOverlaps(refresh));
        } catch (e) {
            setError(errText(e));
        } finally {
            setBusy(false);
        }
    }, []);
    useEffect(() => {
        void load(false);
    }, [load]);
    return (
        <section className="rounded-sm border border-gray-800 bg-gray-900/40 p-2 space-y-2" data-cross-provider>
            <div className="flex flex-wrap items-center gap-2">
                <h4 className="text-xs font-semibold text-gray-300">Duplicates across providers</h4>
                <span className="text-[11px] text-gray-500">
                    The same collection indexed by several providers, matched by full name on a sample.
                    {overlaps?.computed_at ? ` Measured ${fmtTime(overlaps.computed_at)}.` : ""}
                </span>
                <button type="button" className={`${btn} bg-gray-700 hover:bg-gray-600 ml-auto`} disabled={busy} onClick={() => void load(true)}>
                    {busy ? "Measuring…" : "Measure overlap"}
                </button>
            </div>
            {error && <div className="text-[11px] text-red-300">{error}</div>}
            {overlaps?.refreshed?.errors.map((e) => (
                <div key={e} className="text-[11px] text-red-300">{e}</div>
            ))}
            {overlaps && (
                <CrossProviderBody
                    overlaps={overlaps}
                    onDone={() => {
                        onDone();
                        void load(false);
                    }}
                />
            )}
            <RulesEditor/>
            <ValuesBackfill/>
        </section>
    );
};

export default CrossProviderSection;
