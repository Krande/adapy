import React, {useCallback, useEffect, useState} from "react";

import type {DbOverlapGroup, DbOverlaps, DbPrecedenceRule, DbResolveResult, DbResolveSpec} from "@/services/api/adminDb";
import {ApiError, viewerApi} from "@/services/viewerApi";
import {formatBytes} from "@/utils/format";

import {
    BULK_DEFAULT_THRESHOLD,
    BULK_MIN_THRESHOLD,
    type BulkPreview,
    bulkConfirmable,
    bulkConfirmLabel,
    bulkKey,
    bulkSelection,
    bulkSpecs,
    coverageInfo,
    coverageLines,
    coverageText,
    mergeResolveResults,
    newestProvider,
    overlapProviders,
    overlapsStale,
    parseThreshold,
    pct,
    resolveSpec,
    runBulkConfirm,
    runBulkPreview,
} from "./purge";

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
                            <td className="text-right" data-coverage-kind={e.coverage_kind}>
                                {pct(e.coverage)}
                                {e.coverage_kind && <span className="text-gray-500"> {e.coverage_kind}</span>}
                            </td>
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
        {(result.skipped?.length ?? 0) > 0 && (
            <ul className="ml-3 text-amber-300" data-resolve-skipped>
                {result.skipped!.map((e) => (
                    <li key={`${e.collection}|${e.provider}|${e.scope}`}>
                        {e.collection} ({e.provider} in {e.scope}) left alone: {e.reason}
                    </li>
                ))}
            </ul>
        )}
        {result.missing?.length > 0 && (
            <div className="text-gray-500" data-resolve-missing>
                Not held by {result.keep_provider} (any more): {result.missing.join(", ")}
            </div>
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
    const [preview, setPreview] = useState<{spec: DbResolveSpec; result: DbResolveResult} | null>(null);
    const [done, setDone] = useState<DbResolveResult | null>(null);
    const spec = resolveSpec(collections, provider, mode);
    const run = async (dryRun: boolean) => {
        setBusy(true);
        setError(null);
        try {
            if (dryRun) {
                setPreview({spec, result: await viewerApi.adminDbAttrResolve(spec, true)});
                setDone(null);
            } else if (preview) {
                // Exactly the previewed spec, with its token.
                const r = await viewerApi.adminDbAttrResolve(preview.spec, false, preview.result.token);
                setPreview(null);
                setDone(r);
                onDone();
            }
        } catch (e) {
            setError(errText(e));
            if (!dryRun) setPreview(null); // the token may be spent: preview again
        } finally {
            setBusy(false);
        }
    };
    const current = preview && JSON.stringify(preview.spec) === JSON.stringify(spec) ? preview.result : null;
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
                    const cov = others.map((o) => coverageText(coverageInfo(group, o, p)));
                    return (
                        <div key={p} title={`Coverage of the others in ${p}: ${cov.join(", ")} (a drop is checked on the exact count)`}>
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

/** "Keep <provider> for every collection where the other copies' coverage ≥ N%": the collection set
 *  computed here from the measured overlaps (an explicit list, never "all"), previewed batch by batch,
 *  then confirmed with exactly the previewed specs and their tokens. */
export const BulkKeepBar: React.FC<{
    overlaps: DbOverlaps;
    onDone: () => void;
    onMeasure: () => void;
    measuring?: boolean;
    now?: Date;
    initial?: {provider?: string; threshold?: string; mode?: "shadow" | "drop"; preview?: BulkPreview};
}> = ({overlaps, onDone, onMeasure, measuring = false, now, initial}) => {
    const providers = overlapProviders(overlaps.groups);
    const [pickedProvider, setProvider] = useState<string>(initial?.provider ?? "");
    const provider = providers.includes(pickedProvider) ? pickedProvider : (providers[0] ?? "");
    const [thresholdText, setThresholdText] = useState(initial?.threshold ?? String(BULK_DEFAULT_THRESHOLD * 100));
    const [mode, setMode] = useState<"shadow" | "drop">(initial?.mode ?? "shadow");
    const [busy, setBusy] = useState(false);
    const [progress, setProgress] = useState<string | null>(null);
    const [error, setError] = useState<string | null>(null);
    const [preview, setPreview] = useState<BulkPreview | null>(initial?.preview ?? null);
    const [done, setDone] = useState<DbResolveResult | null>(null);

    const threshold = parseThreshold(thresholdText);
    const sel = threshold === null || !provider ? null : bulkSelection(overlaps.groups, provider, threshold);
    const specs = sel ? bulkSpecs(sel, mode) : [];
    const key = bulkKey(specs, overlaps.computed_at);
    const stale = overlapsStale(overlaps.computed_at, now);
    const merged = preview ? mergeResolveResults(preview.previews) : null;
    const outdated = preview !== null && preview.key !== key;
    const canPreview = !busy && !measuring && specs.length > 0 && !(stale && mode === "drop");
    const canConfirm = !busy && !measuring && bulkConfirmable(preview, key, {stale, now});

    const doPreview = async () => {
        setBusy(true);
        setError(null);
        setDone(null);
        setPreview(null);
        try {
            const call = (s: DbResolveSpec, d: boolean, t?: string) => viewerApi.adminDbAttrResolve(s, d, t);
            setPreview(await runBulkPreview(specs, key, call, (n, total) => setProgress(total > 1 ? `Previewed batch ${n} of ${total}` : null)));
        } catch (e) {
            setError(errText(e));
        } finally {
            setBusy(false);
            setProgress(null);
        }
    };
    const doConfirm = async () => {
        if (!preview) return;
        setBusy(true);
        setError(null);
        const call = (s: DbResolveSpec, d: boolean, t?: string) => viewerApi.adminDbAttrResolve(s, d, t);
        const {results, error: err} = await runBulkConfirm(
            preview,
            call,
            (n, total) => setProgress(total > 1 ? `Confirmed batch ${n} of ${total}` : null),
            errText,
        );
        // The tokens are spent (or may be): whatever is left is previewed again.
        setPreview(null);
        setDone(mergeResolveResults(results));
        if (err) setError(`${err}. Preview again for the rest.`);
        setBusy(false);
        setProgress(null);
        if (results.length) onDone();
    };

    if (providers.length === 0) return null;
    const input = "bg-gray-800 border border-gray-700 rounded-sm px-1.5 py-0.5 text-[11px]";
    return (
        <div className="rounded-sm border border-gray-800 p-1.5 space-y-1 text-[11px]" data-bulk-keep>
            <div className="flex flex-wrap items-center gap-1.5 text-gray-300">
                <span>Keep</span>
                <select className={input} value={provider} onChange={(e) => setProvider(e.target.value)} aria-label="provider to keep" data-bulk-provider>
                    {providers.map((p) => (
                        <option key={p} value={p}>{p}</option>
                    ))}
                </select>
                <span>for every collection where the other copy's coverage ≥</span>
                <input
                    className={`${input} w-14`}
                    type="number"
                    min={BULK_MIN_THRESHOLD * 100}
                    max={100}
                    step={0.5}
                    value={thresholdText}
                    onChange={(e) => setThresholdText(e.target.value)}
                    aria-label="minimum coverage in percent"
                    data-bulk-threshold
                />
                <span>%</span>
                <select className={input} value={mode} onChange={(e) => setMode(e.target.value as "shadow" | "drop")} aria-label="what happens to the other copies" data-bulk-mode>
                    <option value="shadow">shadow the others</option>
                    <option value="drop">drop the others</option>
                </select>
                <button type="button" className={`${btn} bg-gray-700 hover:bg-gray-600`} disabled={!canPreview} onClick={() => void doPreview()} data-bulk-preview>
                    {busy && !preview ? "Previewing…" : "Preview"}
                </button>
            </div>
            {threshold === null && <div className="text-red-300">Coverage is a percentage from {BULK_MIN_THRESHOLD * 100} to 100.</div>}
            {sel && (
                <div className="text-gray-400" data-bulk-selection>
                    <b className="text-gray-200">{sel.picked.length}</b> collection(s), {bytes(sel.bytes)} in the other providers' copies
                    {sel.picked.some((p) => !p.exact) && (
                        <span data-bulk-sampled>
                            {" "}· {sel.picked.filter((p) => !p.exact).length} picked on sampled coverage
                            {mode === "drop" ? "; the preview counts every row and refuses what falls short" : ""}
                        </span>
                    )}
                    {sel.below.length > 0 && <span> · {sel.below.length} below {pct(sel.threshold)}, left out</span>}
                    {sel.unmeasured.length > 0 && (
                        <span className="text-amber-300" data-bulk-unmeasured>
                            {" "}· skipped, overlap not measured: {sel.unmeasured.map((u) => `${u.collection} (${u.providers.join(", ")})`).join(", ")}
                        </span>
                    )}
                </div>
            )}
            {stale && (
                <div className="flex flex-wrap items-center gap-2 text-amber-300" data-bulk-stale>
                    <span>
                        {overlaps.computed_at
                            ? `Overlap was measured ${fmtTime(overlaps.computed_at)}, more than 24 h ago.`
                            : "Overlap has not been measured."}{" "}
                        Measure overlap again before a bulk drop.
                    </span>
                    <button type="button" className={`${btn} bg-gray-700 hover:bg-gray-600`} disabled={busy || measuring} onClick={onMeasure}>
                        {measuring ? "Measuring…" : "Measure overlap again"}
                    </button>
                </div>
            )}
            {progress && <div className="text-gray-400" data-bulk-progress>{progress}</div>}
            {error && <div className="text-red-300">{error}</div>}
            {preview && merged && (
                <div className="space-y-1" data-bulk-preview-result>
                    {preview.specs.length > 1 && <div className="text-gray-500">{preview.specs.length} batches, each confirmed in turn.</div>}
                    <ResolvePreview result={merged}/>
                    {outdated && <div className="text-amber-300" data-bulk-outdated>The selection changed since this preview: preview again.</div>}
                    {merged.collections.length > 0 && (
                        <button type="button" className={`${btn} bg-red-700 hover:bg-red-600`} disabled={!canConfirm} onClick={() => void doConfirm()} data-bulk-confirm>
                            {bulkConfirmLabel(merged, bytes)}
                            {merged.grants.length ? `, grant ${merged.grants.length}` : ""}
                        </button>
                    )}
                </div>
            )}
            {done && <ResolvePreview result={done}/>}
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
                <BulkKeepBar
                    overlaps={overlaps}
                    measuring={busy}
                    onMeasure={() => void load(true)}
                    onDone={() => {
                        onDone();
                        void load(false);
                    }}
                />
            )}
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
