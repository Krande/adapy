import React, {useEffect, useMemo, useState} from "react";

import {closeCoreDialog, openCoreDialog} from "@/layout/coreDialogs";
import {feedbackApi, type FeedbackBody, type FeedbackConfig, type FeedbackLogItem} from "@/services/api/feedback";
import {ReportRefused} from "@/services/api/issueReports";
import {useIsAdmin} from "@/state/role";
import {captureConsole, captureEnv, captureModel, captureScreenshot, captureTrail} from "@/utils/issueReport/collectReport";
import {SUMMARY_MAX, type ReportField} from "@/utils/issueReport/reportGate";
import {useFeedbackConfig, useFeedbackDraft, type DraftImage} from "@/utils/feedback/draftStore";
import {
    attachmentsProblem,
    base64Bytes,
    CATEGORIES,
    DEFAULT_LIMITS,
    FEEDBACK_FIELD_HINT,
    imageProblem,
    mb,
    missingFeedbackFields,
    scrubText,
    STATUS_TONE,
    TONE_CLASS,
} from "@/utils/feedback/feedbackModel";
import {startRecording, useRecording} from "@/utils/feedback/recording";
import {traceSummary} from "@/utils/feedback/traceBuilder";

import {FIELD_CLASS} from "../ui/fieldStyle";
import {ModalButton, ModalFrame} from "../ui/ModalFrame";
import {MarkupEditor} from "./MarkupEditor";

// The Feedback panel: send feedback (a bug, a feature request, a question, performance, docs / UX)
// and look at what you sent before -- and at the failures your conversions reported on their own --
// with the status their issue has on the tracker.
//
// Offered only when the server says so (`GET /api/feedback/config`: an admin switched it on and an
// issue tracker is set up). What is sent: `ada.comms.rest.feedback`'s docstring. The title always
// goes to the issue tracker; the notes only when its repository is private -- the form says which.
// Images, the recorded trace and any screen recording stay on this server.

export type FeedbackTab = "send" | "log";

function readAsDataUrl(blob: Blob): Promise<string> {
    return new Promise((resolve, reject) => {
        const r = new FileReader();
        r.onload = () => resolve(String(r.result));
        r.onerror = () => reject(r.error);
        r.readAsDataURL(blob);
    });
}

// ── The form (pure markup for the tests) ───────────────────────────────────────────────────────

export interface FeedbackFormProps {
    config: FeedbackConfig;
    draft: {category: FeedbackBody["category"]; summary: string; notes: string; expected: string; steps: string; includeTrail: boolean};
    images: readonly DraftImage[];
    traceLine: string | null;
    hasVideo: boolean;
    recordingNote: string | null;
    trailSteps: number;
    missing: readonly ReportField[];
    touched: boolean;
    problem: string | null;
    withScreen: boolean;
    onChange: (patch: Partial<FeedbackFormProps["draft"]>) => void;
    onAddFiles: (files: FileList) => void;
    onCapture: () => void;
    onRemoveImage: (i: number) => void;
    onRecord: () => void;
    onDropRecording: () => void;
    onWithScreen: (on: boolean) => void;
}

export const FeedbackForm: React.FC<FeedbackFormProps> = (p) => {
    const d = p.draft;
    const bug = d.category === "bug";
    const limits = p.config.limits ?? DEFAULT_LIMITS;
    const hint = (id: ReportField) =>
        p.touched && p.missing.includes(id) ? (
            <span className="block text-xs text-amber-300" data-missing={id}>
                {FEEDBACK_FIELD_HINT[id]}
            </span>
        ) : null;
    const area = (id: ReportField, key: "notes" | "expected" | "steps", label: string, rows: number, placeholder: string) => (
        <label className="block space-y-1">
            <span className="text-gray-300">{label}</span>
            <textarea
                data-field={id}
                className={FIELD_CLASS}
                rows={rows}
                value={d[key]}
                placeholder={placeholder}
                onChange={(e) => p.onChange({[key]: e.target.value})}
            />
            {hint(id)}
        </label>
    );
    return (
        <div className="space-y-3 text-sm" data-feedback-form="">
            <label className="block space-y-1">
                <span className="text-gray-300">Category</span>
                <select
                    data-field="category"
                    className={FIELD_CLASS}
                    value={d.category}
                    onChange={(e) => p.onChange({category: e.target.value as FeedbackBody["category"]})}
                >
                    {CATEGORIES.map((c) => (
                        <option key={c.id} value={c.id}>
                            {c.label}
                        </option>
                    ))}
                </select>
                <span className="block text-xs text-gray-500">{CATEGORIES.find((c) => c.id === d.category)?.hint}</span>
            </label>
            <label className="block space-y-1">
                <span className="text-gray-300">Title</span>
                <input
                    data-field="summary"
                    className={FIELD_CLASS}
                    value={d.summary}
                    maxLength={SUMMARY_MAX}
                    placeholder={bug ? "One line: what went wrong" : "One line"}
                    onChange={(e) => p.onChange({summary: e.target.value})}
                />
                {hint("summary")}
            </label>
            {area("what_happened", "notes", bug ? "What happened" : "Notes", 3, bug ? "What you saw, and any message shown" : "Tell us more")}
            {bug && area("expected", "expected", "What you expected", 2, "What should have happened instead")}
            {bug && area("steps", "steps", "Steps to get there", 2, "Optional when you record them, or the action trail is included")}

            {bug && (
                <fieldset className="space-y-2 rounded-sm border border-gray-700 p-2 text-xs text-gray-300" data-feedback-attachments="">
                    <legend className="px-1 text-gray-400">Show us</legend>
                    <div className="flex flex-wrap items-center gap-2">
                        <button type="button" className="rounded-sm bg-gray-700 px-2 py-1 hover:bg-gray-600" onClick={p.onCapture} disabled={p.images.length >= limits.images}>
                            Capture the view and mark it up
                        </button>
                        <label className="cursor-pointer rounded-sm bg-gray-700 px-2 py-1 hover:bg-gray-600">
                            Upload images…
                            <input
                                type="file"
                                accept="image/png,image/jpeg,image/webp"
                                multiple
                                className="hidden"
                                onChange={(e) => {
                                    if (e.target.files) p.onAddFiles(e.target.files);
                                    e.target.value = "";
                                }}
                            />
                        </label>
                        <span className="text-gray-500">
                            up to {limits.images}, {mb(limits.image_bytes)} each
                        </span>
                    </div>
                    {p.images.length > 0 && (
                        <ul className="flex flex-wrap gap-2" data-feedback-images={p.images.length}>
                            {p.images.map((im, i) => (
                                <li key={`${im.name}-${i}`} className="relative">
                                    <img src={im.dataUrl} alt={im.name} className="h-16 w-24 rounded-sm border border-gray-600 object-cover" />
                                    <button
                                        type="button"
                                        title="Remove"
                                        className="absolute right-0 top-0 rounded-bl bg-black/70 px-1 text-white"
                                        onClick={() => p.onRemoveImage(i)}
                                    >
                                        ×
                                    </button>
                                </li>
                            ))}
                        </ul>
                    )}
                    <div className="space-y-1 border-t border-gray-700 pt-2">
                        {p.traceLine ? (
                            <div className="flex items-center gap-2" data-feedback-recording="">
                                <span className="text-emerald-300">Recorded: {p.traceLine}</span>
                                {p.hasVideo && <span className="text-emerald-300">+ screen video</span>}
                                <button type="button" className="ml-auto rounded-sm px-2 py-0.5 text-gray-300 hover:bg-white/10" onClick={p.onDropRecording}>
                                    Remove
                                </button>
                            </div>
                        ) : (
                            <p className="text-gray-400">
                                Press Record, then do the steps that lead to the problem again. The viewer notes what you do, the camera and the console; the
                                models are referred to where they are stored, not uploaded again.
                            </p>
                        )}
                        {p.recordingNote && <p className="text-amber-300">{p.recordingNote}</p>}
                        <div className="flex flex-wrap items-center gap-3">
                            <button type="button" className="rounded-sm bg-red-800 px-2 py-1 text-white hover:bg-red-700" onClick={p.onRecord} data-feedback-record="">
                                ● {p.traceLine ? "Record again" : "Record"}
                            </button>
                            <label className="flex items-center gap-1">
                                <input type="checkbox" checked={p.withScreen} onChange={(e) => p.onWithScreen(e.target.checked)} />
                                Also record my screen (you pick what; up to {mb(limits.video_bytes)}, kept on this server)
                            </label>
                        </div>
                    </div>
                    <label className="flex items-center gap-2">
                        <input type="checkbox" checked={d.includeTrail} disabled={!p.trailSteps} onChange={(e) => p.onChange({includeTrail: e.target.checked})} />
                        Include the action trail ({p.trailSteps} step{p.trailSteps === 1 ? "" : "s"} of undo history)
                    </label>
                </fieldset>
            )}

            {p.problem && <p className="text-xs text-red-300">{p.problem}</p>}
        </div>
    );
};

/** What becomes public and what stays on this server, for the server's setting: the frame's notice,
 *  so it is read before Send wherever the form is scrolled to. */
export const FeedbackPrivacyNote: React.FC<{notesToTracker?: boolean}> = ({notesToTracker}) => (
    <p className="rounded-sm bg-amber-950/40 px-2 py-1 text-xs text-amber-200" data-feedback-privacy="">
        {notesToTracker
            ? "Your title and notes go to the issue tracker, where the maintainers see them. Don't write secrets, customer or project names you would not put there. "
            : "Your title goes to the issue tracker, where the maintainers see it; your notes stay on this server. Keep secrets and customer or project names out of the title. "}
        Images, recordings, console lines and the open models stay on this server, visible to you and its administrators.
    </p>
);

// ── The log (pure markup for the tests) ────────────────────────────────────────────────────────

export const StatusChip: React.FC<{item: Pick<FeedbackLogItem, "status">}> = ({item}) => (
    <span className={`rounded-sm px-1.5 py-0.5 text-[11px] ${TONE_CLASS[STATUS_TONE[item.status.code] ?? "muted"]}`} data-status={item.status.code}>
        {item.status.label}
    </span>
);

const CATEGORY_WORD: Record<string, string> = {...Object.fromEntries(CATEGORIES.map((c) => [c.id, c.label])), crash: "Automatic failure report"};

export const FeedbackLogList: React.FC<{items: readonly FeedbackLogItem[]; everyone: boolean; onOpenAsset?: (id: string, name: string) => void}> = ({items, everyone, onOpenAsset}) => {
    if (!items.length) return <p className="text-sm text-gray-400" data-feedback-log-empty="">Nothing yet: feedback you send, and failures your conversions report on their own, are listed here.</p>;
    return (
        <ul className="divide-y divide-gray-700 text-sm" data-feedback-log={items.length}>
            {items.map((it) => (
                <li key={it.id} className="space-y-1 py-2" data-kind={it.kind}>
                    <div className="flex items-center gap-2">
                        <span className="text-[11px] uppercase tracking-wide text-gray-400">{CATEGORY_WORD[it.category] ?? it.category}</span>
                        <span className="ml-auto text-[11px] text-gray-500">{it.at ? new Date(it.at).toLocaleString() : ""}</span>
                    </div>
                    <div className="text-gray-100">{it.title}</div>
                    <div className="flex flex-wrap items-center gap-1">
                        <StatusChip item={it} />
                        {it.status.tags
                            .filter((t) => t !== it.status.label)
                            .map((t) => (
                                <span key={t} className="rounded-sm bg-gray-800 px-1.5 py-0.5 text-[11px] text-gray-300">
                                    {t}
                                </span>
                            ))}
                        {it.status.release.map((r) => (
                            <span key={r} className="rounded-sm bg-emerald-950 px-1.5 py-0.5 font-mono text-[11px] text-emerald-200" data-release={r}>
                                {r}
                            </span>
                        ))}
                        {it.issue &&
                            (it.issue.url ? (
                                <a href={it.issue.url} target="_blank" rel="noreferrer" className="text-[11px] text-sky-300 underline">
                                    issue #{it.issue.number}
                                </a>
                            ) : (
                                <span className="text-[11px] text-gray-500">issue #{it.issue.number}</span>
                            ))}
                        {it.occurrences && it.occurrences > 1 ? <span className="text-[11px] text-gray-500">{it.occurrences}×</span> : null}
                        {everyone && it.user ? <span className="text-[11px] text-gray-500">by {it.user}</span> : null}
                    </div>
                    {onOpenAsset && it.attachments && it.attachments.length > 0 && (
                        <div className="flex flex-wrap gap-2 text-[11px]">
                            {it.attachments.map((n) => (
                                <button key={n} type="button" className="text-sky-300 underline" onClick={() => onOpenAsset(it.id, n)}>
                                    {n}
                                </button>
                            ))}
                        </div>
                    )}
                </li>
            ))}
        </ul>
    );
};

const FeedbackLogTab: React.FC = () => {
    const isAdmin = useIsAdmin();
    const [everyone, setEveryone] = useState(false);
    const [state, setState] = useState<{items: FeedbackLogItem[] | null; error: string | null}>({items: null, error: null});
    useEffect(() => {
        let live = true;
        setState((s) => ({items: s.items, error: null}));
        feedbackApi
            .log(everyone)
            .then((log) => live && setState({items: log.items, error: null}))
            .catch((err) => live && setState({items: null, error: err instanceof Error ? err.message : String(err)}));
        return () => {
            live = false;
        };
    }, [everyone]);
    const open = (id: string, name: string) =>
        void feedbackApi
            .asset(id, name)
            .then((blob) => {
                const url = URL.createObjectURL(blob);
                window.open(url, "_blank", "noopener");
                setTimeout(() => URL.revokeObjectURL(url), 60_000);
            })
            .catch((err) => setState((s) => ({...s, error: err instanceof Error ? err.message : String(err)})));
    return (
        <div className="space-y-2">
            {isAdmin && (
                <label className="flex items-center gap-2 text-xs text-gray-300">
                    <input type="checkbox" checked={everyone} onChange={(e) => setEveryone(e.target.checked)} />
                    Everyone's (admin)
                </label>
            )}
            {state.error && <p className="text-xs text-red-300">{state.error}</p>}
            {state.items === null && !state.error ? <p className="text-sm text-gray-400">Loading…</p> : null}
            {state.items && <FeedbackLogList items={state.items} everyone={everyone} onOpenAsset={open} />}
        </div>
    );
};

// ── The panel ──────────────────────────────────────────────────────────────────────────────────

const FeedbackPanel: React.FC<{onClose: () => void; tab?: FeedbackTab; category?: FeedbackBody["category"]}> = ({onClose, tab: initialTab, category}) => {
    const config = useFeedbackConfig((s) => s.config);
    const load = useFeedbackConfig((s) => s.load);
    const draft = useFeedbackDraft();
    const recording = useRecording();
    const [tab, setTab] = useState<FeedbackTab>(initialTab ?? "send");
    const [markup, setMarkup] = useState<string | null>(null);
    const [touched, setTouched] = useState(false);
    const [withScreen, setWithScreen] = useState(false);
    const [problem, setProblem] = useState<string | null>(null);
    const [sent, setSent] = useState<{busy: boolean; id: string | null; error: string | null}>({busy: false, id: null, error: null});
    const [trailSteps] = useState(() => captureTrail().length);

    useEffect(() => {
        void load();
    }, [load]);
    useEffect(() => {
        if (category) useFeedbackDraft.getState().set({category});
    }, [category]);

    const traceLine = useMemo(() => (draft.trace ? traceSummary(draft.trace) : null), [draft.trace]);
    const missing = useMemo(
        () =>
            missingFeedbackFields({
                category: draft.category,
                summary: draft.summary,
                notes: draft.notes,
                expected: draft.expected,
                steps: draft.steps,
                trailSteps: draft.includeTrail ? trailSteps : 0,
                hasRecording: !!draft.trace,
            }),
        [draft.category, draft.summary, draft.notes, draft.expected, draft.steps, draft.includeTrail, trailSteps, draft.trace],
    );

    if (!config) {
        return (
            <ModalFrame title="Feedback" onClose={onClose} testId="feedback-panel">
                <p className="text-sm text-gray-400">Loading…</p>
            </ModalFrame>
        );
    }
    if (!config.enabled) {
        return (
            <ModalFrame title="Feedback" onClose={onClose} testId="feedback-panel">
                <p className="text-sm text-gray-300">Feedback is not switched on for this server.</p>
            </ModalFrame>
        );
    }
    const limits = config.limits ?? DEFAULT_LIMITS;

    const addImage = (img: DraftImage) => {
        const now = useFeedbackDraft.getState().images;
        if (now.length >= limits.images) return setProblem(`At most ${limits.images} images.`);
        setProblem(null);
        useFeedbackDraft.getState().set({images: [...now, img]});
    };
    const onAddFiles = (files: FileList) => {
        for (const f of Array.from(files)) {
            const why = imageProblem(f, useFeedbackDraft.getState().images.length, limits);
            if (why) {
                setProblem(why);
                continue;
            }
            void readAsDataUrl(f).then((dataUrl) => addImage({dataUrl, name: f.name, bytes: f.size}));
        }
    };
    const onRecord = () => {
        closeCoreDialog();
        void startRecording(
            withScreen,
            (trace, video, note) => {
                useFeedbackDraft.getState().set({trace, video, recordingNote: note});
                openCoreDialog({kind: "feedback", tab: "send"});
            },
            limits.video_bytes,
        );
    };

    const send = async () => {
        setTouched(true);
        if (missing.length) return;
        const traceText = draft.trace ? JSON.stringify(draft.trace) : undefined;
        const why = attachmentsProblem({images: draft.images.map((i) => base64Bytes(i.dataUrl)), trace: traceText?.length ?? 0, video: draft.video?.size ?? 0}, limits);
        if (why) return setProblem(why);
        const bug = draft.category === "bug";
        setSent({busy: true, id: null, error: null});
        try {
            const body: FeedbackBody = {
                category: draft.category,
                summary: draft.summary,
                what_happened: draft.notes,
                expected: bug ? draft.expected : "",
                steps: bug ? draft.steps : "",
                trail: bug && draft.includeTrail ? captureTrail() : [],
                console_errors: captureConsole().map((c) => ({...c, message: scrubText(c.message)})),
                env: captureEnv(),
                model: captureModel(),
                images: bug ? draft.images.map((i) => i.dataUrl) : [],
                ...(bug && traceText ? {trace: traceText} : {}),
                ...(bug && draft.video ? {video: await readAsDataUrl(draft.video)} : {}),
            };
            const {id} = await feedbackApi.file(body);
            useFeedbackDraft.getState().reset();
            setSent({busy: false, id, error: null});
        } catch (err) {
            setSent({busy: false, id: null, error: err instanceof ReportRefused || err instanceof Error ? err.message : String(err)});
        }
    };

    const tabs = (
        <div className="flex gap-1 border-b border-gray-700 text-sm" role="tablist">
            {(["send", "log"] as const).map((t) => (
                <button
                    key={t}
                    type="button"
                    role="tab"
                    aria-selected={tab === t}
                    className={`px-3 py-1 ${tab === t ? "border-b-2 border-sky-400 text-white" : "text-gray-400 hover:text-gray-200"}`}
                    onClick={() => setTab(t)}
                >
                    {t === "send" ? "Send feedback" : "My feedback"}
                </button>
            ))}
        </div>
    );

    if (tab === "log") {
        return (
            <ModalFrame title="Feedback" onClose={onClose} testId="feedback-panel" width="max-w-xl" header={tabs}>
                <FeedbackLogTab />
            </ModalFrame>
        );
    }

    if (sent.id) {
        return (
            <ModalFrame
                title="Feedback"
                onClose={onClose}
                testId="feedback-panel"
                header={tabs}
                footer={
                    <>
                        <ModalButton onClick={() => setSent({busy: false, id: null, error: null})}>Send more</ModalButton>
                        <ModalButton onClick={() => setTab("log")}>My feedback</ModalButton>
                        <ModalButton onClick={onClose} primary>
                            Close
                        </ModalButton>
                    </>
                }
            >
                <p className="text-sm text-gray-200">
                    Thank you. It was stored as <span className="font-mono">{sent.id.slice(0, 8)}</span>; follow its status under My feedback.
                </p>
            </ModalFrame>
        );
    }

    return (
        <ModalFrame
            title="Feedback"
            onClose={onClose}
            testId="feedback-panel"
            width="max-w-xl"
            header={tabs}
            notice={markup ? null : <FeedbackPrivacyNote notesToTracker={config.notes_to_tracker} />}
            footer={
                <>
                    {/* Capped, so a long answer from the server never pushes the buttons out of a low window. */}
                    {sent.error && <span className="mr-auto max-h-[15dvh] min-w-0 overflow-y-auto break-words text-xs text-red-300">{sent.error}</span>}
                    <ModalButton onClick={onClose}>Close</ModalButton>
                    <ModalButton
                        onClick={() => void send()}
                        primary
                        disabled={sent.busy || recording.active || (touched && missing.length > 0)}
                        title={missing.length ? missing.map((m) => FEEDBACK_FIELD_HINT[m]).join(" ") : undefined}
                    >
                        {sent.busy ? "Sending…" : "Send"}
                    </ModalButton>
                </>
            }
        >
            {markup ? (
                <MarkupEditor
                    src={markup}
                    onCancel={() => setMarkup(null)}
                    onAttach={(dataUrl) => {
                        addImage({dataUrl, name: "view.png", bytes: base64Bytes(dataUrl)});
                        setMarkup(null);
                    }}
                />
            ) : (
                <FeedbackForm
                    config={config}
                    draft={draft}
                    images={draft.images}
                    traceLine={traceLine}
                    hasVideo={!!draft.video}
                    recordingNote={draft.recordingNote}
                    trailSteps={trailSteps}
                    missing={missing}
                    touched={touched}
                    problem={problem}
                    withScreen={withScreen}
                    onChange={(patch) => useFeedbackDraft.getState().set(patch)}
                    onAddFiles={onAddFiles}
                    onCapture={() =>
                        void captureScreenshot().then((url) => (url ? setMarkup(url) : setProblem("There is no 3D view to capture.")))
                    }
                    onRemoveImage={(i) => useFeedbackDraft.getState().set({images: draft.images.filter((_, j) => j !== i)})}
                    onRecord={onRecord}
                    onDropRecording={() => useFeedbackDraft.getState().set({trace: null, video: null, recordingNote: null})}
                    onWithScreen={setWithScreen}
                />
            )}
        </ModalFrame>
    );
};

export default FeedbackPanel;
