import React, {useEffect, useMemo, useRef, useState} from "react";

import {closeCoreDialog, openCoreDialog} from "@/layout/coreDialogs";
import {confirmDialog} from "@/plugins/dialogs";
import type {FeedbackBody} from "@/services/api/feedback";
import {captureScreenshot, captureTrail} from "@/utils/issueReport/collectReport";
import {addCapture, addImageFiles} from "@/utils/feedback/addImages";
import {keepFeedbackDraft} from "@/utils/feedback/draftKeeper";
import {isEmptyDraft, useFeedbackConfig, useFeedbackDraft, type DraftKeeping} from "@/utils/feedback/draftStore";
import {attachmentsProblem, base64Bytes, DEFAULT_LIMITS, missingFeedbackFields} from "@/utils/feedback/feedbackModel";
import {modelName} from "@/utils/feedback/modelChoice";
import {openModels} from "@/utils/feedback/openModels";
import {startRecording, useRecording} from "@/utils/feedback/recording";
import {startWindowCapture} from "@/utils/feedback/windowCapture";
import {canCaptureWindow, setWindowCaptureState, windowCaptureState} from "@/utils/feedback/windowCaptureState";
import {failureSentence, type RequestFailure} from "@/utils/feedback/sendFailure";
import {isSending, resetSend, sendFeedback, traceText, useFeedbackSend} from "@/utils/feedback/sendFeedback";
import {shareState} from "@/utils/feedback/shareChoice";
import {traceSummary} from "@/utils/feedback/traceBuilder";
import {activeViewport} from "@/viewport/api/viewportApi";
import {dragCarriesFiles, dragDepthStep, type DragDepthEvent} from "@/utils/fileDrop/dropLogic";

import {ModalButton, ModalFrame} from "../ui/ModalFrame";
import {PanelBodyPalette} from "../ui/PanelBodyPalette";
import {FeedbackAbout} from "./FeedbackAbout";
import {FeedbackForm} from "./FeedbackForm";
import {FeedbackLogTab} from "./FeedbackLog";
import {ALERT_CLASS, NOTE_CLASS} from "./feedbackStyles";
import {ShareProgress} from "./ShareProgress";
import {MarkupEditor, type MarkupHandle, type Stroke} from "./MarkupEditor";

export {FeedbackForm} from "./FeedbackForm";
export {FeedbackLogList, StatusChip} from "./FeedbackLog";

// The Feedback panel: send feedback (a bug, a feature request, a question, performance, docs / UX)
// and look at what you sent before -- and at the failures your conversions reported on their own --
// with the status their issue has on the tracker.
//
// Offered only when the server says so (`GET /api/feedback/config`: an admin switched it on and an
// issue tracker is set up). What is sent: `ada.comms.rest.feedback`'s docstring. The title always
// goes to the issue tracker; the notes only when its repository is private -- the form says which.
// Images and any screen recording stay on this server; so do the recorded trace and the console lines,
// unless an admin has them attached to the issue: the notice then says so, and the report carries that it did.
//
// The panel may close at any time without losing anything: the draft (`draftStore`, kept in the
// browser by `draftKeeper`) and a running send (`sendFeedback`) live outside it. Only a drawing on a
// capture lives here, and leaving it asks first.

export type FeedbackTab = "send" | "log";

/** What becomes public and what stays on this server, for the server's setting: the frame's notice,
 *  so it is read before Send wherever the form is scrolled to. */
export const FeedbackPrivacyNote: React.FC<{notesToTracker?: boolean; logsToTracker?: boolean}> = ({notesToTracker, logsToTracker}) => (
    <p className={NOTE_CLASS} data-feedback-privacy="">
        {notesToTracker
            ? "Your title and notes go to the issue tracker, where the maintainers see them. Don't write secrets, customer or project names you would not put there. "
            : "Your title goes to the issue tracker, where the maintainers see it; your notes stay on this server. Keep secrets and customer or project names out of the title. "}
        {logsToTracker
            ? "The console lines and the recording's trace are attached to the issue too, without the names of the models your feedback refers to. Images, screen recordings and the model's name and path stay on this server, visible to you and its administrators."
            : "Images, recordings, console lines and the model's name and path stay on this server, visible to you and its administrators."}
    </p>
);

/** The last send failed: why, and that nothing is lost. */
export const SendFailedAlert: React.FC<{failure: RequestFailure; perHour?: number}> = ({failure, perHour}) => (
    // Capped, so a long answer from the server never pushes the buttons out of a low window.
    <p role="alert" className={`mb-2 max-h-[15dvh] overflow-y-auto break-words ${ALERT_CLASS}`} data-feedback-failed="">
        <strong>Not sent.</strong> {failureSentence(failure, perHour)} Everything you wrote and attached is kept.
    </p>
);

/** Where the draft is kept -- said only when it is known -- in words short enough for a phone. */
const KEPT_WORDS: Record<DraftKeeping, {long: string; short: string}> = {
    pending: {long: "Draft", short: "Draft"},
    browser: {long: "Draft kept in this browser", short: "Draft kept"},
    memory: {long: "Draft kept until this page closes", short: "Draft"},
};

export const DraftLine: React.FC<{keeping: DraftKeeping; onClear: () => void}> = ({keeping, onClear}) => (
    <span className="mr-auto min-w-0 text-xs text-gray-300" data-feedback-draft={keeping}>
        <span className="hidden sm:inline">{KEPT_WORDS[keeping].long}</span>
        <span className="sm:hidden">{KEPT_WORDS[keeping].short}</span>
        <span aria-hidden="true"> · </span>
        <button type="button" className="underline hover:text-gray-100" onClick={onClear} aria-label="Clear the draft">
            Clear
        </button>
    </span>
);

const editable = (el: EventTarget | null) => ["INPUT", "TEXTAREA"].includes((el as Element | null)?.tagName ?? "");

const FeedbackPanel: React.FC<{onClose: () => void; tab?: FeedbackTab; category?: FeedbackBody["category"]}> = ({onClose, tab: initialTab, category}) => {
    const config = useFeedbackConfig((s) => s.config);
    const configFailed = useFeedbackConfig((s) => s.failed);
    const load = useFeedbackConfig((s) => s.load);
    const draft = useFeedbackDraft();
    const send = useFeedbackSend((s) => s.state);
    const recording = useRecording().active;
    const [tab, setTab] = useState<FeedbackTab>(initialTab ?? "send");
    // A picture of the window was taken while the panel stood aside: straight to drawing on it.
    const [markup, setMarkup] = useState<string | null>(() => windowCaptureState().picture);
    const [markupName, setMarkupName] = useState(() => (windowCaptureState().picture ? "window.png" : "view.png"));
    const [strokes, setStrokes] = useState<readonly Stroke[]>([]);
    const [touched, setTouched] = useState(false);
    const [withScreen, setWithScreen] = useState(false);
    const [problems, setProblems] = useState<readonly string[]>(() => [windowCaptureState().problem].filter((p) => p !== null));
    const [dragDepth, setDragDepth] = useState(0);
    const [trailSteps] = useState(() => captureTrail().length);
    const root = useRef<HTMLDivElement>(null);
    const sendButton = useRef<HTMLButtonElement>(null);
    const editor = useRef<MarkupHandle>(null);

    const limits = config?.limits ?? DEFAULT_LIMITS;
    const sending = send.phase === "sending";
    const view = !config
        ? configFailed
            ? "unread"
            : "loading"
        : !config.enabled
          ? "off"
          : tab === "log"
            ? "log"
            : send.phase === "sent"
              ? "sent"
              : markup
                ? "markup"
                : "form";

    useEffect(() => {
        keepFeedbackDraft();
        void load();
    }, [load]);
    // Taken over above.
    useEffect(() => setWindowCaptureState({picture: null, problem: null}), []);
    useEffect(() => {
        if (category && !isSending()) useFeedbackDraft.getState().set({category});
    }, [category]);

    // ── Focus: it follows what is shown, and never falls to the page behind ──
    const focus = (selector: string) => root.current?.querySelector<HTMLElement>(selector)?.focus();
    const focusField = (field: string) => focus(`[data-field="${field}"]`);
    const seen = useRef<typeof view | null>(null);
    useEffect(() => {
        const was = seen.current;
        seen.current = view;
        const inside = !!root.current?.contains(document.activeElement);
        if (view === "form") {
            if (was === "markup") focus("[data-feedback-capture]");
            else if (was !== "log" || !inside) {
                if (isSending()) sendButton.current?.focus();
                else focusField("summary");
            }
        } else if (view === "markup") focus("[data-markup-tool]");
        else if (view === "sent") focus("[data-feedback-sent]");
        else if (!inside) focus(view === "log" ? '[data-feedback-tab="log"]' : "[data-feedback-message]");
    }, [view]);
    useEffect(() => {
        if (send.phase === "failed") sendButton.current?.focus();
        if (send.phase !== "sent") return;
        setTouched(false);
        setProblems([]);
    }, [send]);
    // A reopened panel starts on the title even when the send before it failed.
    useEffect(() => {
        if (useFeedbackSend.getState().state.phase === "failed") focusField("summary");
    }, []);

    // ── Attachments: picked, pasted, dropped or captured ──
    const canAttach = view === "form" && !sending;
    const addFiles = (files: File[]) => void addImageFiles(files, limits).then(setProblems);
    const addFilesRef = useRef(addFiles);
    addFilesRef.current = addFiles;
    useEffect(() => {
        if (!canAttach) return;
        // On the window: a paste goes to the page's body when nothing in the dialog has the focus.
        const onPaste = (e: ClipboardEvent) => {
            const target = e.target as Node | null;
            if (target !== document.body && !root.current?.contains(target)) return;
            const files = Array.from(e.clipboardData?.files ?? []);
            // Copied from a document, text often comes with a picture of itself: a field wants the text.
            if (!files.length || (editable(target) && e.clipboardData?.types.includes("text/plain"))) return;
            e.preventDefault();
            addFilesRef.current(files);
        };
        window.addEventListener("paste", onPaste);
        return () => window.removeEventListener("paste", onPaste);
    }, [canAttach]);

    /** Files dragged over the dialog are the dialog's: the viewer's own drop (open as a model) must not
     *  see them, and where none can be attached the browser must not open them either. */
    const onDrag = (step: DragDepthEvent | "over") => (e: React.DragEvent) => {
        if (!dragCarriesFiles(e.dataTransfer?.types)) return;
        e.preventDefault();
        e.stopPropagation();
        if (step === "over") e.dataTransfer.dropEffect = canAttach ? "copy" : "none";
        else setDragDepth((n) => dragDepthStep(n, step));
        if (step === "end" && canAttach) addFiles(Array.from(e.dataTransfer.files));
    };

    const onCapture = () =>
        void captureScreenshot().then((url) => {
            if (isSending()) return;
            if (!url) return setProblems([activeViewport() ? "The 3D view could not be captured. Paste or add a screenshot of your own instead." : `There is no 3D view to capture.${canCaptureWindow() ? " Capture window takes a picture of everything else." : ""}`]);
            if (useFeedbackDraft.getState().images.length >= limits.images) return setProblems([`At most ${limits.images} images.`]);
            setProblems([]);
            setStrokes([]);
            setMarkupName("view.png");
            setMarkup(url);
        });
    const onCaptureWindow = async () => {
        if (useFeedbackDraft.getState().images.length >= limits.images) return setProblems([`At most ${limits.images} images.`]);
        const why = await startWindowCapture(() => openCoreDialog({kind: "feedback", tab: "send"}));
        if (why) setProblems([why]);
        else closeCoreDialog();
    };
    const attachPicture = () => {
        const why = addCapture(editor.current?.picture() ?? markup!, limits, markupName);
        setProblems(why ? [why] : []);
        if (!why) setMarkup(null);
    };
    /** Leave the capture without attaching it, after a question when something is drawn on it. */
    const leaveMarkup = async (then?: () => void) => {
        if (
            strokes.length &&
            !(await confirmDialog({title: "Throw your drawing away?", confirmLabel: "Throw away", cancelLabel: "Keep drawing", tone: "danger"}))
        ) {
            return;
        }
        setProblems([]);
        setMarkup(null);
        then?.();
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

    // ── Sending ──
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
    const onSend = () => {
        setTouched(true);
        if (missing.length) return focusField(missing[0]);
        const bug = draft.category === "bug";
        const why = attachmentsProblem(
            {images: draft.images.map((i) => base64Bytes(i.dataUrl)), trace: bug ? traceText(draft).length : 0, video: bug ? (draft.video?.size ?? 0) : 0},
            limits,
        );
        setProblems(why ? [why] : []);
        if (why) {
            // Drawn first, then shown: it may be out of sight in a low window.
            setTimeout(() => focus("[data-feedback-problem]"));
            return;
        }
        // A file from disk that is ticked and no longer here: never left out without a word.
        const toPick = shareState(draft.about, openModels(), draft.shared, config?.share).toPick;
        if (toPick.length) {
            setProblems([`Not sent yet: pick ${modelName(toPick[0])} again, or don't share it.`]);
            setTimeout(() => focus("[data-share-pick] button"));
            return;
        }
        sendButton.current?.focus();
        void sendFeedback();
    };
    const onClear = async () => {
        const yes = await confirmDialog({
            title: "Clear this draft?",
            body: "The text, the images, the recording and what you changed of the model are removed.",
            confirmLabel: "Clear",
            cancelLabel: "Keep",
            tone: "danger",
        });
        if (!yes || isSending()) return;
        draft.reset();
        resetSend();
        setTouched(false);
        setProblems([]);
        // After the question has given the focus back to a button that is gone now.
        setTimeout(() => focusField("summary"));
    };
    const close = () => {
        if (send.phase === "sent" && view === "sent") resetSend();
        onClose();
    };

    const tabs = (
        <div className="flex gap-1 border-b border-gray-700 text-sm" role="tablist">
            {(["send", "log"] as const).map((t) => (
                <button
                    key={t}
                    type="button"
                    role="tab"
                    aria-selected={tab === t}
                    data-feedback-tab={t}
                    className={`px-3 py-1 ${tab === t ? "border-b-2 border-sky-400 text-gray-100" : "text-gray-400 hover:text-gray-200"}`}
                    onClick={() => (view === "markup" && t !== tab ? void leaveMarkup(() => setTab(t)) : setTab(t))}
                >
                    {t === "send" ? "Send feedback" : "My feedback"}
                </button>
            ))}
        </div>
    );

    let body: React.ReactNode;
    let notice: React.ReactNode = null;
    let footer: React.ReactNode;
    if (view === "loading") {
        body = (
            <p role="status" tabIndex={-1} className="text-gray-300 outline-hidden" data-feedback-message="">
                Loading…
            </p>
        );
    } else if (view === "unread") {
        body = (
            <p role="alert" tabIndex={-1} className={ALERT_CLASS} data-feedback-message="">
                Feedback could not be loaded from the server.
            </p>
        );
        footer = (
            <>
                <ModalButton onClick={close}>Close</ModalButton>
                <ModalButton onClick={() => void load()} primary>
                    Retry
                </ModalButton>
            </>
        );
    } else if (view === "off") {
        body = (
            <p tabIndex={-1} className="text-gray-300 outline-hidden" data-feedback-message="">
                Feedback is not switched on for this server.
            </p>
        );
    } else if (view === "log") {
        body = <FeedbackLogTab onSendFeedback={() => setTab("send")} />;
    } else if (view === "sent" && send.phase === "sent") {
        body = (
            <div className="space-y-3">
                <p role="status" tabIndex={-1} className="text-gray-200 outline-hidden" data-feedback-sent="">
                    Thank you. It was stored as <span className="font-mono">{send.id.slice(0, 8)}</span>; follow its status under My feedback.
                </p>
                <ShareProgress report={send.id} />
            </div>
        );
        footer = (
            <>
                <ModalButton onClick={resetSend}>Send more</ModalButton>
                <ModalButton
                    onClick={() => {
                        resetSend();
                        setTab("log");
                    }}
                >
                    My feedback
                </ModalButton>
                <ModalButton onClick={close} primary>
                    Close
                </ModalButton>
            </>
        );
    } else if (view === "markup") {
        body = (
            <div className="space-y-2">
                <MarkupEditor ref={editor} src={markup!} strokes={strokes} onStrokes={setStrokes} />
                {problems.length > 0 && (
                    <p role="alert" className={ALERT_CLASS} data-feedback-problem="">
                        {problems.join(" ")}
                    </p>
                )}
            </div>
        );
        footer = (
            <>
                <ModalButton onClick={() => void leaveMarkup()}>Back</ModalButton>
                <ModalButton onClick={attachPicture} primary>
                    Attach picture
                </ModalButton>
            </>
        );
    } else {
        body = (
            <FeedbackForm
                config={config!}
                draft={draft}
                images={draft.images}
                traceLine={draft.trace ? traceSummary(draft.trace) : null}
                hasVideo={!!draft.video}
                recordingNote={draft.recordingNote}
                recording={recording}
                trailSteps={trailSteps}
                missing={missing}
                touched={touched}
                refused={send.phase === "failed" ? (send.failure.fields ?? []) : []}
                locked={sending}
                about={
                    <FeedbackAbout
                        choice={draft.about}
                        hasPictures={draft.images.length > 0 || (draft.category === "bug" && !!draft.video)}
                        share={config!.share}
                        shared={draft.shared}
                        onChange={(about, shared) => draft.set({about, shared})}
                    />
                }
                problems={problems}
                withScreen={withScreen}
                dropping={dragDepth > 0 && canAttach}
                onChange={draft.set}
                onAddFiles={addFiles}
                onCapture={onCapture}
                onCaptureWindow={canCaptureWindow() ? () => void onCaptureWindow() : undefined}
                onRemoveImage={(i) => {
                    draft.set({images: draft.images.filter((_, j) => j !== i)});
                    setProblems([]);
                    // The button pressed is gone.
                    focus("[data-feedback-add-image]");
                }}
                onRecord={onRecord}
                onDropRecording={() => {
                    draft.set({trace: null, video: null, recordingNote: null});
                    focus("[data-feedback-add-image]");
                }}
                onWithScreen={setWithScreen}
            />
        );
        notice = (
            <>
                {send.phase === "failed" && <SendFailedAlert failure={send.failure} perHour={limits.per_hour} />}
                <FeedbackPrivacyNote notesToTracker={config!.notes_to_tracker} logsToTracker={config!.logs_to_tracker} />
            </>
        );
        footer = (
            <>
                {!sending && !isEmptyDraft(draft) && <DraftLine keeping={draft.keeping} onClear={() => void onClear()} />}
                <ModalButton onClick={close}>Close</ModalButton>
                <ModalButton ref={sendButton} onClick={onSend} primary busy={sending} disabled={recording} title={recording ? "Stop the recording first" : undefined}>
                    {sending ? "Sending…" : send.phase === "failed" ? "Retry" : "Send"}
                </ModalButton>
            </>
        );
    }

    return (
        <PanelBodyPalette onDragEnter={onDrag("enter")} onDragLeave={onDrag("leave")} onDragOver={onDrag("over")} onDrop={onDrag("end")}>
            <div ref={root} className="contents">
                <ModalFrame
                    title="Feedback"
                    onClose={view === "markup" ? () => void leaveMarkup() : close}
                    testId="feedback-panel"
                    width="max-w-xl"
                    header={config?.enabled ? tabs : undefined}
                    notice={notice}
                    footer={footer}
                >
                    {body}
                </ModalFrame>
            </div>
        </PanelBodyPalette>
    );
};

export default FeedbackPanel;
