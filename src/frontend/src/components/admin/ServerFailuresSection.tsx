import React, {useCallback, useEffect, useState} from "react";

import {adminFailuresApi, type ServerFailure, type ServerFailures} from "@/services/api/adminFailures";

// Admin > Issues: what failed in the server itself -- routes that raised or answered 5xx, and servers
// that died -- one line per failure with its issue, or why it has none.

const WHAT: Record<ServerFailure["kind"], string> = {
    route_error: "Route failed",
    server_death: "Server died",
    server_restarted: "Server restarted",
    over_cap: "Not told apart",
};

const when = (iso: string): string => new Date(iso).toLocaleString();

function details(f: ServerFailure): string[] {
    const out: string[] = [];
    if (f.rss_kb) out.push(`last memory reading ${Math.round(f.rss_kb / 1024)} MB`);
    for (const [route, n] of Object.entries(f.in_flight ?? {})) out.push(`${n}× ${route} in progress`);
    if (f.instance) out.push(f.instance);
    return out;
}

export const ServerFailuresTable: React.FC<{data: ServerFailures}> = ({data}) => {
    const {old, given_up: givenUp} = data.audit_unposted;
    return (
        <>
            {data.failures.length === 0 ? (
                <div className="text-xs text-gray-500">No failure of the server is recorded.</div>
            ) : (
                <table className="w-full text-xs text-gray-300" data-server-failures>
                    <thead className="text-gray-500 text-left">
                        <tr>
                            <th className="py-1 pr-2 font-normal">Failure</th>
                            <th className="py-1 pr-2 font-normal">Seen</th>
                            <th className="py-1 pr-2 font-normal">Users</th>
                            <th className="py-1 pr-2 font-normal">First, last</th>
                            <th className="py-1 pr-2 font-normal">Version</th>
                            <th className="py-1 font-normal">Issue</th>
                        </tr>
                    </thead>
                    <tbody>
                        {data.failures.map((f) => (
                            <tr key={f.fp} className="border-t border-gray-800 align-top">
                                <td className="py-1 pr-2" title={f.frames.join("\n")}>
                                    {WHAT[f.kind] ?? f.kind}
                                    {f.status ? ` (${f.status})` : ""}{" "}
                                    <span className="text-gray-400 break-all">
                                        {[f.method, f.route, f.exc_type].filter(Boolean).join(" ")}
                                    </span>
                                    {details(f).map((d) => (
                                        <div key={d} className="text-[11px] text-gray-500 break-all">{d}</div>
                                    ))}
                                </td>
                                <td className="py-1 pr-2 tabular-nums">{f.count}×</td>
                                <td className="py-1 pr-2 whitespace-nowrap">{f.users ? `about ${f.users}` : "—"}</td>
                                <td className="py-1 pr-2 text-gray-400">
                                    <div>{when(f.first_seen)}</div>
                                    <div>{when(f.last_seen)}</div>
                                </td>
                                <td className="py-1 pr-2">{f.version ?? "—"}</td>
                                <td className="py-1">
                                    {f.issue_number === null ? (
                                        <span className="text-gray-500">{f.no_issue}</span>
                                    ) : f.issue_url ? (
                                        <a href={f.issue_url} target="_blank" rel="noreferrer" className="text-blue-300 hover:underline">
                                            #{f.issue_number}
                                        </a>
                                    ) : `#${f.issue_number}`}
                                </td>
                            </tr>
                        ))}
                    </tbody>
                </table>
            )}
            {old + givenUp > 0 && (
                <p className="text-[11px] text-gray-500">
                    Not posted and not tried again by themselves: {old + givenUp} failed audit rows or runs
                    {old > 0 ? ` (${old} from before the bot tried again)` : ""}. Their sync can be started by hand
                    in the audit log.
                </p>
            )}
        </>
    );
};

const ServerFailuresSection: React.FC = () => {
    const [data, setData] = useState<ServerFailures | null>(null);
    const [err, setErr] = useState<string | null>(null);

    const load = useCallback(async () => {
        try {
            setData(await adminFailuresApi.list());
            setErr(null);
        } catch (e) {
            setErr((e as Error).message || "load failed");
        }
    }, []);

    useEffect(() => { void load(); }, [load]);

    return (
        <div className="px-4 py-3 max-w-5xl space-y-3 border-t border-gray-700">
            <div className="flex items-center gap-3">
                <h2 className="text-sm font-semibold text-gray-100 flex-1">Server failures</h2>
                <button
                    type="button"
                    onClick={() => void load()}
                    className="text-xs text-gray-400 hover:text-gray-200"
                >
                    Refresh
                </button>
            </div>
            <p className="text-xs text-gray-400">
                Routes that raised or answered with a server error, and servers that died. Who met one is never
                stored, only about how many users.
            </p>
            {err && <div className="text-xs text-red-400" role="alert">{err}</div>}
            {data === null && !err && <div className="text-xs text-gray-500 italic">Loading…</div>}
            {data && <ServerFailuresTable data={data}/>}
        </div>
    );
};

export default ServerFailuresSection;
