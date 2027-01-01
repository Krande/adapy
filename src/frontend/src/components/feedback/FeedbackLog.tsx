import React, {useEffect, useRef, useState} from "react";

import {feedbackApi, type FeedbackLogItem, type ShareSummary} from "@/services/api/feedback";
import {useIsAdmin} from "@/state/role";
import {CATEGORIES, STATUS_TONE, statusWords, TONE_CLASS} from "@/utils/feedback/feedbackModel";
import {failureSentence, requestFailure} from "@/utils/feedback/sendFailure";
import {useShareJobs} from "@/utils/feedback/shareUploads";

import {ACTION_CLASS, ALERT_CLASS, LINK_CLASS} from "./feedbackStyles";
import {ShareLine} from "./ShareLine";
import {ShareProgress} from "./ShareProgress";

// My feedback: what the user sent, and the failures their conversions reported on their own, each
// with the status its issue has on the tracker. Every row has the same places: status, title, issue;
// under the title the rest in small text.

export const StatusChip: React.FC<{item: Pick<FeedbackLogItem, "status">}> = ({item}) => (
    <span className={`inline-block rounded-sm px-1.5 py-0.5 text-[11px] ${TONE_CLASS[STATUS_TONE[item.status.code] ?? "muted"]}`} data-status={item.status.code}>
        {statusWords(item.status)}
    </span>
);

const CATEGORY_WORD: Record<string, string> = {...Object.fromEntries(CATEGORIES.map((c) => [c.id, c.label])), crash: "Automatic failure report"};

const IssueLink: React.FC<{issue: FeedbackLogItem["issue"]}> = ({issue}) => {
    if (!issue) return <span className="text-gray-400">No issue yet</span>;
    if (!issue.url) return <span className="text-gray-300">issue #{issue.number}</span>;
    return (
        <a href={issue.url} target="_blank" rel="noreferrer" className={LINK_CLASS}>
            issue #{issue.number}
        </a>
    );
};

export interface FeedbackLogListProps {
    items: readonly FeedbackLogItem[];
    everyone: boolean;
    onOpenAsset?: (id: string, name: string) => void;
    /** What went wrong with an item's attachment, by the item's id. */
    assetProblems?: Readonly<Record<string, string>>;
    onSendFeedback?: () => void;
    /** The sharing of an item was stopped here; without it none can be. */
    onShare?: (id: string, share: ShareSummary) => void;
}

export const FeedbackLogList: React.FC<FeedbackLogListProps> = ({items, everyone, onOpenAsset, assetProblems = {}, onSendFeedback, onShare}) => {
    if (!items.length) {
        return (
            <div className="space-y-2 text-sm text-gray-300" data-feedback-log-empty="">
                <p className="text-gray-100">Nothing here yet.</p>
                <p>Feedback you send, and failures your conversions report on their own, are listed here with their status.</p>
                {onSendFeedback && (
                    <button type="button" className={ACTION_CLASS} onClick={onSendFeedback}>
                        Send feedback
                    </button>
                )}
            </div>
        );
    }
    return (
        <ul className="divide-y divide-gray-700 text-sm" data-feedback-log={items.length}>
            {items.map((it) => {
                const facts = [
                    CATEGORY_WORD[it.category] ?? it.category,
                    it.at && (
                        <time key="at" dateTime={it.at}>
                            {new Date(it.at).toLocaleString([], {dateStyle: "medium", timeStyle: "short"})}
                        </time>
                    ),
                    it.occurrences && it.occurrences > 1 && `${it.occurrences} times`,
                    everyone && it.user && `by ${it.user}`,
                ].filter(Boolean);
                return (
                    <li key={it.id} className="grid grid-cols-[7.5rem_minmax(0,1fr)] gap-x-3 gap-y-1 py-2 sm:grid-cols-[7.5rem_minmax(0,1fr)_auto]" data-kind={it.kind}>
                        <div className="row-span-3 space-y-1 sm:row-span-2">
                            <StatusChip item={it} />
                            {it.status.release.map((r) => (
                                <div key={r} className="break-words font-mono text-[11px] text-gray-300" data-release={r}>
                                    {r}
                                </div>
                            ))}
                        </div>
                        <div className="min-w-0 break-words text-gray-100">{it.title}</div>
                        <div className="col-start-2 text-xs sm:col-start-3 sm:row-start-1 sm:text-right" data-feedback-issue="">
                            <IssueLink issue={it.issue} />
                        </div>
                        <div className="col-start-2 min-w-0 space-y-1 text-xs text-gray-400 sm:col-span-2">
                            <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                                {facts.map((f, i) => (
                                    <span key={i}>
                                        {i > 0 && <span aria-hidden="true">· </span>}
                                        {f}
                                    </span>
                                ))}
                                {it.status.tags
                                    .filter((t) => t !== it.status.label)
                                    .map((t) => (
                                        <span key={t} className="rounded-sm bg-gray-700 px-1.5 py-0.5 text-[11px] text-gray-200" data-tag="">
                                            {t}
                                        </span>
                                    ))}
                            </div>
                            {onOpenAsset && it.attachments && it.attachments.length > 0 && (
                                <div className="flex flex-wrap gap-x-3 gap-y-1">
                                    {it.attachments.map((n) => (
                                        <button key={n} type="button" className={LINK_CLASS} onClick={() => onOpenAsset(it.id, n)}>
                                            {n}
                                        </button>
                                    ))}
                                </div>
                            )}
                            {it.share && <ShareLine id={it.id} title={it.title} share={it.share} mine={!everyone} onShare={onShare && ((s) => onShare(it.id, s))} />}
                            <ShareProgress report={it.id} unfinished />
                            {assetProblems[it.id] && (
                                <p role="alert" className={ALERT_CLASS} data-asset-problem="">
                                    {assetProblems[it.id]}
                                </p>
                            )}
                        </div>
                    </li>
                );
            })}
        </ul>
    );
};

type LogState = {items: FeedbackLogItem[] | null; error: string | null};

export const FeedbackLogTab: React.FC<{onSendFeedback: () => void}> = ({onSendFeedback}) => {
    const isAdmin = useIsAdmin();
    const [everyone, setEveryone] = useState(false);
    const [attempt, setAttempt] = useState(0);
    const [state, setState] = useState<LogState>({items: null, error: null});
    const [assetProblems, setAssetProblems] = useState<Record<string, string>>({});
    const root = useRef<HTMLDivElement>(null);
    const all = everyone && isAdmin;
    useEffect(() => {
        let live = true;
        setState({items: null, error: null});
        setAssetProblems({});
        feedbackApi
            .log(all)
            .then((log) => live && setState({items: log.items, error: null}))
            .catch((err) => live && setState({items: null, error: failureSentence(requestFailure(err))}));
        return () => {
            live = false;
        };
    }, [all, attempt]);
    // A shared file arrived, or was given up: how often it was opened and what is there is read again.
    const onItsWay = useShareJobs((s) => s.jobs.filter((j) => ["waiting", "uploading", "copying"].includes(j.state)).length);
    const before = useRef(onItsWay);
    useEffect(() => {
        const less = onItsWay < before.current;
        before.current = onItsWay;
        if (!less) return;
        let live = true;
        feedbackApi.log(all).then(
            (log) => live && setState((s) => (s.items ? {items: log.items, error: null} : s)),
            () => undefined, // what is shown stays
        );
        return () => {
            live = false;
        };
    }, [onItsWay, all]);
    const onShare = (id: string, share: ShareSummary) => setState((s) => ({...s, items: s.items && s.items.map((it) => (it.id === id ? {...it, share} : it))}));
    const open = (id: string, name: string) => {
        setAssetProblems(({[id]: _, ...rest}) => rest);
        void feedbackApi
            .asset(id, name)
            .then((blob) => {
                const url = URL.createObjectURL(blob);
                window.open(url, "_blank", "noopener");
                setTimeout(() => URL.revokeObjectURL(url), 60_000);
            })
            .catch((err) => setAssetProblems((s) => ({...s, [id]: `${name} could not be opened. ${failureSentence(requestFailure(err))}`})));
    };
    return (
        <div ref={root} tabIndex={-1} className="space-y-2 outline-hidden">
            {isAdmin && (
                <label className="flex items-center gap-2 text-xs text-gray-300">
                    <input type="checkbox" checked={everyone} onChange={(e) => setEveryone(e.target.checked)} />
                    Everyone's (admin)
                </label>
            )}
            {state.error ? (
                <div className="space-y-2" data-feedback-log-error="">
                    <p role="alert" className={ALERT_CLASS}>
                        The list could not be loaded. {state.error}
                    </p>
                    <button type="button" className={ACTION_CLASS} onClick={() => {
                            // The button goes away: the focus stays in the dialog.
                            root.current?.focus();
                            setAttempt((n) => n + 1);
                        }}>
                        Retry
                    </button>
                </div>
            ) : state.items ? (
                <FeedbackLogList items={state.items} everyone={all} onOpenAsset={open} assetProblems={assetProblems} onSendFeedback={onSendFeedback} onShare={onShare} />
            ) : (
                <p role="status" className="text-sm text-gray-300">
                    Loading…
                </p>
            )}
        </div>
    );
};
