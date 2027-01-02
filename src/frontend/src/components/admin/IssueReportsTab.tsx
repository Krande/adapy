import React, {useCallback, useEffect, useRef, useState} from "react";

import {
    issueReportsApi,
    RECORD_ASSET,
    SCREENSHOT_ASSET,
    SEQUENCE_ASSET,
    type IssueReport,
    type IssueReportListRow,
    type AdminReportShare,
    type ReportedModel,
} from "@/services/api/issueReports";
import {notePressed, reportViewerUrl} from "@/hooks/reportLink";
import {hide} from "@/layout/reveal";
import type {SharedFile} from "@/services/api/feedback";
import {modelName} from "@/utils/feedback/modelChoice";
import {logsInWords} from "@/utils/feedback/logsWords";
import {canOpen, copiesOver, copyInWords, copyOf, ENGINE_WORDS, sourceOf, stateInWords, whyNoneOpens} from "@/utils/feedback/reportedModels";
import {sizeInWords, timeInWords} from "@/utils/feedback/shareWords";
import {ShareLine} from "../feedback/ShareLine";

// Admin > Reports: the issues users reported from the viewer (Help > Report an issue), newest first.
// An entry shows the user's account, the action trail that led up to it, console errors, versions,
// the open models, and the attachments: the screenshot inline, the recorded sequence and the whole
// record as downloads, and the sequence replayed in place when the admin panel is open inside the
// viewer. The issue tracker's copy links here (`/admin#reports?id=<id>`).

const STATUS_STYLE: Record<string, string> = {
    posted: "text-green-300",
    pending: "text-gray-400",
    skipped: "text-gray-400",
    failed: "text-red-300",
};

function saveBlob(blob: Blob, name: string): void {
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = name;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
}

const Section: React.FC<{title: string; children: React.ReactNode}> = ({title, children}) => (
    <section className="space-y-1">
        <h3 className="text-xs uppercase tracking-wide text-gray-400">{title}</h3>
        {children}
    </section>
);

/** The models a report refers to, each with whether it can be opened, and the button that opens them. */
export const ReportedModels: React.FC<{
    models: readonly ReportedModel[];
    engine: unknown;
    opening: boolean;
    problem: string | null;
    onOpen: () => void;
    /** What the reporter shares of them. */
    share?: AdminReportShare | null;
    /** The copy (its id) being downloaded. */
    downloading?: string | null;
    onDownload?: (file: SharedFile) => void;
}> = ({models, engine, opening, problem, onOpen, share = null, downloading = null, onDownload}) => {
    const none = whyNoneOpens(models, share);
    const theirs = typeof engine === "string" ? ENGINE_WORDS[engine] : undefined;
    return (
        <div className="space-y-2 text-xs" data-reported-models="">
            <ul className="space-y-1">
                {models.map((m, i) => {
                    const copy = copyOf(m, share);
                    return (
                        <li key={`${m.path}-${i}`} data-model-state={m.state} data-model-source={sourceOf(m, copy) ?? "none"} className="space-y-1 [overflow-wrap:anywhere]">
                            <span className="font-semibold" title={m.path}>
                                {modelName(m)}
                            </span>{" "}
                            <span className={m.state === "ok" ? "text-green-300" : canOpen(m) ? "text-amber-300" : "text-red-300"}>{stateInWords(m)}.</span>
                            {m.path !== modelName(m) && <div className="text-gray-400">{m.path}</div>}
                            {copy && (
                                <div className="flex flex-wrap items-center gap-x-3 gap-y-1" data-shared-copy="">
                                    <span className="min-w-0 text-green-300">
                                        {copyInWords(m, copy)}
                                        {copy.size !== null && <span className="text-gray-400"> {sizeInWords(copy.size)}.</span>}
                                    </span>
                                    {onDownload && (
                                        <button
                                            type="button"
                                            className="min-h-6 rounded-sm bg-gray-700 px-2 py-1 hover:bg-gray-600 disabled:text-gray-400 pointer-coarse:min-h-11"
                                            disabled={downloading !== null}
                                            aria-label={`Download the copy of ${copy.name}`}
                                            onClick={() => onDownload(copy)}
                                            data-download-copy=""
                                        >
                                            {downloading === copy.id ? "Downloading…" : "Download the copy"}
                                        </button>
                                    )}
                                </div>
                            )}
                        </li>
                    );
                })}
            </ul>
            {theirs && <p className="text-gray-400">Seen with the {theirs} engine.</p>}
            <button
                type="button"
                className="min-h-6 rounded-sm bg-blue-700 px-3 py-1 hover:bg-blue-600 disabled:bg-gray-700 disabled:text-gray-300 pointer-coarse:min-h-11"
                disabled={none !== null || opening}
                aria-describedby={none ? "reported-models-why" : undefined}
                onClick={onOpen}
                data-open-as-reported=""
            >
                {opening ? "Opening…" : "Open as reported"}
            </button>
            {none && (models.length > 0 || !problem) && (
                <p id="reported-models-why" className="text-gray-300">
                    {models.length === 1 && !copiesOver(share) ? "The only model can't be opened." : none}
                </p>
            )}
            {problem && problem !== none && (
                <p role="alert" className="text-red-300">
                    {problem}
                </p>
            )}
        </div>
    );
};

/** How a report's sharing stands, "Stop sharing", and who opened a copy and when. */
export const ReportSharing: React.FC<{id: string; title: string; share: AdminReportShare; onStopped: () => void}> = ({id, title, share, onStopped}) => {
    const names = new Map(share.files.map((f) => [f.id, f.name]));
    return (
        <div className="space-y-2 text-xs" data-report-sharing="">
            <ShareLine id={id} title={title} share={share} mine={false} onShare={onStopped} />
            {share.openings.length > 0 && (
                <ul className="max-h-48 space-y-1 overflow-y-auto" aria-label="Openings of the shared models" data-share-openings={share.openings.length}>
                    {share.openings.map((o) => (
                        <li key={o.id} className="[overflow-wrap:anywhere]">
                            <span className="text-gray-100">{o.user_name || o.user_sub}</span> {o.kind === "download" ? "downloaded" : "opened"} {names.get(o.file) ?? "a file"},{" "}
                            <time dateTime={o.at} className="text-gray-400">
                                {timeInWords(o.at)}
                            </time>
                        </li>
                    ))}
                </ul>
            )}
        </div>
    );
};

/** One report in full. Exported for its markup test. */
export const IssueReportDetail: React.FC<{
    report: IssueReport;
    screenshotUrl: string | null;
    onDownload: (name: string) => void;
    onReplay: (() => void) | null;
    onRepost: () => void;
    /** What the report says of the models in words (`ReportedModels`), above the data itself. */
    models?: React.ReactNode;
    /** What its reporter shares (`ReportSharing`). */
    sharing?: React.ReactNode;
}> = ({report, screenshotUrl, onDownload, onReplay, onRepost, models, sharing}) => {
    const seq = report.assets[SEQUENCE_ASSET];
    const logs = logsInWords(report.tracker_logs);
    return (
        <div className="space-y-4 text-sm" data-report={report.id}>
            <header className="space-y-1">
                <h2 className="text-base font-semibold">{report.summary}</h2>
                <p className="text-xs text-gray-400">
                    {report.created_at} · {report.user_name || report.user_sub}
                    {report.user_email ? ` <${report.user_email}>` : ""} · <span className="font-mono">{report.id}</span>
                </p>
                <p className="text-xs">
                    Tracker: <span className={STATUS_STYLE[report.post_status] ?? ""}>{report.post_status}</span>
                    {report.issue_url && (
                        <>
                            {" "}
                            <a className="text-blue-300 hover:underline" href={report.issue_url} target="_blank" rel="noopener noreferrer">
                                #{report.issue_number}
                            </a>
                        </>
                    )}
                    {report.post_error && <span className="text-red-300"> ({report.post_error})</span>}
                    {report.post_status !== "posted" && (
                        <button type="button" className="ml-2 rounded-sm bg-gray-700 px-2 py-0.5 hover:bg-gray-600" onClick={onRepost}>
                            Post to the tracker
                        </button>
                    )}
                </p>
                {logs && (
                    <p className="text-xs text-gray-300" data-tracker-logs="">
                        Console lines and trace: {logs}
                    </p>
                )}
            </header>
            <Section title="What happened">
                <p className="whitespace-pre-wrap">{report.what_happened}</p>
            </Section>
            <Section title="Expected">
                <p className="whitespace-pre-wrap">{report.expected}</p>
            </Section>
            {report.steps && (
                <Section title="Steps">
                    <p className="whitespace-pre-wrap">{report.steps}</p>
                </Section>
            )}
            {models && <Section title="Models and view">{models}</Section>}
            {sharing && <Section title="Shared with the admins">{sharing}</Section>}
            <Section title={`Action trail (${report.trail.length})`}>
                {report.trail.length ? (
                    <ol className="list-decimal pl-5 text-xs">
                        {report.trail.map((s, i) => (
                            <li key={i} className={s.state === "undone" ? "text-gray-500 line-through" : ""}>
                                {s.label}
                                {s.state === "undone" ? " (undone)" : ""}
                            </li>
                        ))}
                    </ol>
                ) : (
                    <p className="text-xs text-gray-500">None captured.</p>
                )}
            </Section>
            <Section title="Attachments">
                <div className="flex flex-wrap gap-2 text-xs">
                    {seq && (
                        <>
                            <button type="button" className="rounded-sm bg-gray-700 px-2 py-1 hover:bg-gray-600" onClick={() => onDownload(SEQUENCE_ASSET)}>
                                Download sequence{seq.name ? ` "${seq.name}"` : ""}
                            </button>
                            {onReplay && (
                                <button type="button" className="rounded-sm bg-blue-700 px-2 py-1 hover:bg-blue-600" onClick={onReplay}>
                                    Replay the sequence
                                </button>
                            )}
                        </>
                    )}
                    {report.assets[SCREENSHOT_ASSET] && (
                        <button type="button" className="rounded-sm bg-gray-700 px-2 py-1 hover:bg-gray-600" onClick={() => onDownload(SCREENSHOT_ASSET)}>
                            Download screenshot
                        </button>
                    )}
                    <button type="button" className="rounded-sm bg-gray-700 px-2 py-1 hover:bg-gray-600" onClick={() => onDownload(RECORD_ASSET)}>
                        Download the whole report (JSON)
                    </button>
                </div>
                {seq && !onReplay && (
                    <p className="text-xs text-gray-500">To replay the sequence, open the admin panel from inside the viewer, or open the downloaded file from the Timeline.</p>
                )}
                {screenshotUrl && <img src={screenshotUrl} alt="The reporter's view" className="max-w-full rounded-sm border border-gray-700" />}
            </Section>
            <Section title={`Console (${report.console_errors.length})`}>
                <pre className="max-h-64 overflow-auto whitespace-pre-wrap rounded-sm bg-gray-950 p-2 text-xs">
                    {report.console_errors.map((c) => `${(c.level ?? "").toUpperCase()} ${c.message}`).join("\n") || "None captured."}
                </pre>
            </Section>
            <Section title="Versions and execution path">
                <pre className="max-h-64 overflow-auto rounded-sm bg-gray-950 p-2 text-xs">{JSON.stringify(report.env, null, 2)}</pre>
            </Section>
            <Section title="Open models">
                <pre className="max-h-48 overflow-auto rounded-sm bg-gray-950 p-2 text-xs">{report.model ? JSON.stringify(report.model, null, 2) : "None."}</pre>
            </Section>
        </div>
    );
};

const IssueReportsTab: React.FC<{initialReportId?: string; embedded?: boolean}> = ({initialReportId, embedded = false}) => {
    const [rows, setRows] = useState<IssueReportListRow[]>([]);
    const [selected, setSelected] = useState<string | null>(initialReportId ?? null);
    const [report, setReport] = useState<IssueReport | null>(null);
    const [screenshotUrl, setScreenshotUrl] = useState<string | null>(null);
    const [error, setError] = useState<string | null>(null);
    const [linkable, setLinkable] = useState(true);
    const [models, setModels] = useState<ReportedModel[]>([]);
    const [share, setShare] = useState<AdminReportShare | null>(null);
    const [downloading, setDownloading] = useState<string | null>(null);
    const [opening, setOpening] = useState(false);
    const [openProblem, setOpenProblem] = useState<string | null>(null);

    const refresh = useCallback(() => {
        issueReportsApi
            .list()
            .then((r) => {
                setRows(r.reports);
                setLinkable(r.public_url_configured);
            })
            .catch((e) => setError(String(e?.message ?? e)));
    }, []);
    useEffect(refresh, [refresh]);
    useEffect(() => setSelected(initialReportId ?? null), [initialReportId]);

    useEffect(() => {
        setReport(null);
        setScreenshotUrl(null);
        setModels([]);
        setShare(null);
        setOpenProblem(null);
        if (!selected) return;
        let live = true;
        issueReportsApi
            .share(selected)
            .then((s) => live && setShare(s))
            .catch((e) => live && setOpenProblem(`Whether a copy is shared is not known: ${String(e?.message ?? e)}`));
        issueReportsApi
            .models(selected)
            .then((r) => live && setModels(r.models))
            // The report itself still shows.
            .catch((e) => live && setOpenProblem(`Whether its models can be opened is not known: ${String(e?.message ?? e)}`));
        let url: string | null = null;
        issueReportsApi
            .get(selected)
            .then(async (r) => {
                if (!live) return;
                setReport(r);
                if (r.assets[SCREENSHOT_ASSET]) {
                    const blob = await issueReportsApi.asset(r.id, SCREENSHOT_ASSET);
                    url = URL.createObjectURL(blob);
                    if (live) setScreenshotUrl(url);
                }
            })
            .catch((e) => live && setError(String(e?.message ?? e)));
        return () => {
            live = false;
            if (url) URL.revokeObjectURL(url);
        };
    }, [selected]);

    const download = (name: string) =>
        report &&
        issueReportsApi
            .asset(report.id, name)
            .then((b) => saveBlob(b, `report-${report.id.slice(0, 8)}-${name}`))
            .catch((e) => setError(String(e?.message ?? e)));

    const replay =
        embedded && report?.assets[SEQUENCE_ASSET]
            ? () =>
                  void issueReportsApi
                      .asset(report.id, SEQUENCE_ASSET)
                      .then(async (b) => {
                          const {openSequenceText} = await import("@/state/animation/sequences");
                          openSequenceText(await b.text());
                      })
                      .catch((e) => setError(String(e?.message ?? e)))
            : null;

    const shown = useRef(selected);
    useEffect(() => void (shown.current = selected), [selected]);
    /** What is shared, and who opened it, read again after something was done with it. */
    const readShare = (id: string) =>
        issueReportsApi
            .share(id)
            .then((s) => shown.current === id && setShare(s))
            .catch((e) => console.warn("[IssueReportsTab] what is shared could not be read again", e));
    const downloadCopy = (file: SharedFile) => {
        if (!report) return;
        const id = report.id;
        setDownloading(file.id);
        setOpenProblem(null);
        void import("@/utils/feedback/sharedCopy")
            .then(async ({downloadSharedCopy, whyCopyFailed}) => {
                try {
                    await downloadSharedCopy(id, file);
                } catch (err) {
                    const why = await whyCopyFailed(id, file.name, err, "download");
                    if (shown.current === id) setOpenProblem(why);
                }
            })
            .finally(() => {
                setDownloading(null);
                void readShare(id);
            });
    };
    /** In the viewer in place; from a page of its own, the viewer on an address with the report's id alone. */
    const openAsReported = () => {
        if (!report) return;
        if (!embedded) {
            notePressed(report.id);
            return window.location.assign(reportViewerUrl(report.id));
        }
        const id = report.id;
        setOpening(true);
        setOpenProblem(null);
        void import("@/utils/feedback/openReport")
            .then(({openReport}) => openReport(id))
            .then(({opened, problem}) => {
                // (another report may be looked at by now)
                if (shown.current === id) setOpenProblem(problem);
                // On a phone this window covers the view.
                if (opened && window.innerWidth < 640) hide("core:admin");
            })
            .catch((e) => shown.current === id && setOpenProblem(String(e?.message ?? e)))
            .finally(() => {
                setOpening(false);
                void readShare(id);
            });
    };

    const repost = () =>
        report &&
        issueReportsApi
            .repost(report.id)
            .then(() => issueReportsApi.get(report.id).then(setReport))
            .then(refresh)
            .catch((e) => setError(String(e?.message ?? e)));

    return (
        <div className="flex h-full min-h-0 flex-col sm:flex-row">
            <aside className="max-h-40 w-full shrink-0 overflow-y-auto border-b border-gray-800 sm:max-h-none sm:w-72 sm:border-b-0 sm:border-r">
                {!linkable && (
                    <p className="p-2 text-xs text-amber-300">
                        No public URL configured (Issues tab, or ADA_VIEWER_PUBLIC_URL): tracker issues carry the report id but no link.
                    </p>
                )}
                {rows.length === 0 && <p className="p-3 text-sm text-gray-400">No reports yet.</p>}
                <ul>
                    {rows.map((r) => (
                        <li key={r.id}>
                            <button
                                type="button"
                                onClick={() => setSelected(r.id)}
                                className={"w-full px-3 py-2 text-left text-sm hover:bg-gray-800 " + (selected === r.id ? "bg-gray-800" : "")}
                            >
                                <div className="truncate">{r.summary}</div>
                                <div className="text-xs text-gray-400">
                                    {r.created_at?.slice(0, 16).replace("T", " ")} · {r.user_name || r.user_sub} ·{" "}
                                    <span className={STATUS_STYLE[r.post_status] ?? ""}>{r.post_status}</span>
                                </div>
                            </button>
                        </li>
                    ))}
                </ul>
            </aside>
            <main className="flex-1 min-w-0 overflow-y-auto p-4">
                {error && <p className="mb-2 text-sm text-red-300">{error}</p>}
                {report ? (
                    <IssueReportDetail
                        report={report}
                        screenshotUrl={screenshotUrl}
                        onDownload={download}
                        onReplay={replay}
                        onRepost={repost}
                        models={
                            (models.length > 0 || openProblem) && (
                                <ReportedModels models={models} engine={report.env.renderer} opening={opening} problem={openProblem} onOpen={openAsReported} share={share} downloading={downloading} onDownload={downloadCopy} />
                            )
                        }
                        sharing={share && <ReportSharing id={report.id} title={report.summary} share={share} onStopped={() => void readShare(report.id)} />}
                    />
                ) : (
                    <p className="text-sm text-gray-400">{selected ? "Loading…" : "Pick a report."}</p>
                )}
            </main>
        </div>
    );
};

export default IssueReportsTab;
