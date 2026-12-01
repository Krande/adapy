import React, {useReducer, useState} from "react";

import type {DbPurgeKind, DbPurgeResult, DbPurgeSpec} from "@/services/api/adminDb";
import {ApiError, viewerApi} from "@/services/viewerApi";
import {formatBytes} from "@/utils/format";

import {confirmable, confirmRequest, kindLabel, PURGE_IDLE, PURGE_KINDS, purgeLines, purgeReducer, purgeSpec} from "./purge";

// "Purge out-of-date": a checkbox per kind, Preview (counts and bytes per kind and per collection,
// nothing changed), then a dialog whose Confirm sends the previewed spec and its token -- the
// server runs exactly that plan (db/db_purge.py). Changing a checkbox after a preview invalidates
// it. The Database tab offers the database kinds, the Storage tab the object-store kinds; a
// partition row offers the per-collection action with its filters filled in.

const errText = (e: unknown) => (e instanceof ApiError ? e.detail || e.message : e instanceof Error ? e.message : String(e));
const bytes = (n: number | null | undefined) => formatBytes(n, {compact: true});
const btn = "rounded-sm px-2 py-0.5 text-xs disabled:opacity-50";

/** What a preview (or a confirm) says: one line per kind, then the collections it touches. */
export const PurgePreview: React.FC<{result: DbPurgeResult}> = ({result}) => (
    <div className="text-[11px] text-gray-300 space-y-1" data-purge-preview>
        <div>
            {result.dry_run ? "Would remove" : "Removed"} about <b>{bytes(result.bytes)}</b>
            {result.rows ? ` · ${result.rows.toLocaleString()} indexed row(s)` : ""}
        </div>
        <ul className="ml-3 text-gray-400">
            {purgeLines(result, (n) => bytes(n)).map((l) => (
                <li key={l}>{l}</li>
            ))}
        </ul>
        {result.collections.length > 0 && (
            <table className="w-full text-[11px]" data-purge-collections>
                <thead className="text-gray-500 text-left">
                    <tr>
                        <th>Kind</th>
                        <th>Collection</th>
                        <th>Provider</th>
                        <th>Scope</th>
                        <th className="text-right">Rows</th>
                        <th className="text-right">Size</th>
                    </tr>
                </thead>
                <tbody>
                    {result.collections.slice(0, 200).map((c) => (
                        <tr key={`${c.kind}|${c.scope}|${c.provider}|${c.collection}`} className="border-t border-gray-800">
                            <td className="text-gray-400">{kindLabel(c.kind)}</td>
                            <td className="text-gray-200">{c.collection}</td>
                            <td className="text-gray-400">{c.provider ?? "—"}</td>
                            <td className="text-gray-500 break-all">{c.scope ?? "—"}</td>
                            <td className="text-right">{c.rows ? c.rows.toLocaleString() : c.items > 1 ? `${c.items} rev.` : "—"}</td>
                            <td className="text-right">{bytes(c.bytes)}</td>
                        </tr>
                    ))}
                </tbody>
            </table>
        )}
        {Object.entries(result.kinds).flatMap(([k, r]) => (r?.errors ?? []).map((e) => (
            <div key={`${k}|${e}`} className="text-red-300">{e}</div>
        )))}
        {result.vacuum?.ran.length ? <div className="text-gray-500">VACUUM (ANALYZE) ran on {result.vacuum.ran.join(", ")}.</div> : null}
    </div>
);

/** The dialog between a preview and its confirm. */
export const PurgeConfirmDialog: React.FC<{
    preview: DbPurgeResult;
    busy: boolean;
    canConfirm: boolean;
    error: string | null;
    onConfirm: () => void;
    onCancel: () => void;
}> = ({preview, busy, canConfirm, error, onConfirm, onCancel}) => (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4" role="dialog" aria-modal="true" data-purge-dialog>
        <div className="w-full max-w-3xl max-h-[85vh] overflow-auto rounded border border-gray-700 bg-gray-900 p-3 space-y-2">
            <h3 className="text-xs font-semibold text-gray-200">Purge out-of-date — preview</h3>
            <PurgePreview result={preview}/>
            <p className="text-[11px] text-gray-500">
                Confirm runs exactly this plan. Anything that changed since (re-ingested, written again, picked up by a job) is
                left alone and reported.
            </p>
            {error && <div className="text-[11px] text-red-300">{error}</div>}
            <div className="flex gap-2 justify-end">
                <button type="button" className={`${btn} bg-gray-700 hover:bg-gray-600`} disabled={busy} onClick={onCancel}>
                    Cancel
                </button>
                <button
                    type="button"
                    className={`${btn} bg-red-700 hover:bg-red-600`}
                    disabled={busy || !canConfirm}
                    onClick={onConfirm}
                    data-purge-confirm
                >
                    {busy ? "Purging…" : `Confirm: remove ${bytes(preview.bytes)}`}
                </button>
            </div>
        </div>
    </div>
);

const PurgeSection: React.FC<{
    where: "db" | "objects";
    /** Fixed filters (a per-collection row action); the form shows them, the admin picks kinds. */
    filters?: Pick<DbPurgeSpec, "scope" | "provider" | "collection">;
    defaultKinds?: DbPurgeKind[];
    label?: string;
    onDone?: () => void;
    /** Start open (tests, and a row action opening its form at once). */
    initialOpen?: boolean;
}> = ({where, filters = {}, defaultKinds, label = "Purge out-of-date…", onDone, initialOpen = false}) => {
    const offered = PURGE_KINDS.filter((k) => where === "db" ? k.where === "db" : k.where === "objects");
    const [open, setOpen] = useState(initialOpen);
    const [kinds, setKinds] = useState<ReadonlySet<DbPurgeKind>>(new Set(defaultKinds ?? offered.map((k) => k.id)));
    const [days, setDays] = useState("7");
    const [state, dispatch] = useReducer(purgeReducer, PURGE_IDLE);
    const olderThanDays = Math.max(1, Number.parseInt(days, 10) || 7);
    const spec = purgeSpec(kinds, {...filters, olderThanDays});

    const preview = async () => {
        dispatch({type: "preview"});
        try {
            dispatch({type: "previewed", spec, preview: await viewerApi.adminDbPurge(spec)});
        } catch (e) {
            dispatch({type: "failed", error: errText(e)});
        }
    };
    const confirm = async () => {
        const req = confirmRequest(state);
        if (!req) return;
        dispatch({type: "confirm"});
        try {
            dispatch({type: "confirmed", result: await viewerApi.adminDbPurge(req.spec, req.token)});
            onDone?.();
        } catch (e) {
            dispatch({type: "failed", error: errText(e)});
        }
    };
    const toggle = (k: DbPurgeKind) => {
        const next = new Set(kinds);
        if (next.has(k)) next.delete(k);
        else next.add(k);
        setKinds(next);
    };

    if (!open) {
        return (
            <button type="button" className={`${btn} bg-gray-700 hover:bg-gray-600`} onClick={() => setOpen(true)} data-purge-open>
                {label}
            </button>
        );
    }
    const scoped = [filters.provider, filters.collection, filters.scope].filter(Boolean).join(" · ");
    return (
        <div className="rounded-sm border border-gray-800 bg-gray-900/40 p-2 space-y-1.5" data-purge-form>
            <div className="flex flex-wrap items-center gap-2">
                <h4 className="text-xs font-semibold text-gray-300">Purge out-of-date</h4>
                {scoped && <span className="text-[11px] text-gray-500">{scoped}</span>}
                <button type="button" className="ml-auto text-[11px] text-gray-500 hover:text-gray-300" onClick={() => setOpen(false)}>
                    close
                </button>
            </div>
            <div className="flex flex-wrap gap-x-4 gap-y-1">
                {offered.map((k) => (
                    <label key={k.id} className="flex items-center gap-1 text-[11px] text-gray-300" title={k.description}>
                        <input type="checkbox" checked={kinds.has(k.id)} onChange={() => toggle(k.id)} data-purge-kind={k.id}/>
                        {k.label}
                    </label>
                ))}
                {(kinds.has("unlisted") || kinds.has("staging")) && (
                    <label className="flex items-center gap-1 text-[11px] text-gray-400" title="Unlisted sets and staging must be at least this old">
                        older than
                        <input
                            className="bg-gray-800 border border-gray-700 rounded-sm px-1.5 py-0.5 text-xs w-12 text-right"
                            inputMode="numeric"
                            value={days}
                            onChange={(e) => setDays(e.target.value)}
                            aria-label="older than days"
                        />
                        d
                    </label>
                )}
            </div>
            <div className="flex items-center gap-2">
                <button
                    type="button"
                    className={`${btn} bg-blue-700 hover:bg-blue-600`}
                    disabled={!kinds.size || state.phase === "previewing" || state.phase === "confirming"}
                    onClick={() => void preview()}
                    data-purge-preview-button
                >
                    {state.phase === "previewing" ? "Previewing…" : "Preview"}
                </button>
                <span className="text-[11px] text-gray-500">nothing is changed until you confirm the preview</span>
            </div>
            {state.phase === "error" && state.error && !state.preview && <div className="text-[11px] text-red-300">{state.error}</div>}
            {(state.phase === "preview" || state.phase === "confirming" || (state.phase === "error" && state.preview)) && state.preview && (
                <PurgeConfirmDialog
                    preview={state.preview}
                    busy={state.phase === "confirming"}
                    canConfirm={confirmable({...state, phase: "preview"}, spec)}
                    error={state.error}
                    onConfirm={() => void confirm()}
                    onCancel={() => dispatch({type: "close"})}
                />
            )}
            {state.phase === "done" && state.result && <PurgePreview result={state.result}/>}
        </div>
    );
};

export default PurgeSection;
