// Sending the Feedback draft, and how that goes. Outside the panel, so closing the panel while it
// sends loses nothing: the send goes on, and the panel shows its state when it opens again.

import {create} from "zustand";

import {feedbackApi, type FeedbackBody} from "@/services/api/feedback";
import {captureBuilder, captureConsole, captureEnv, captureTrail} from "@/utils/issueReport/collectReport";

import {imagesAdded, readAsDataUrl} from "./addImages";
import {useFeedbackConfig, useFeedbackDraft, type DraftData} from "./draftStore";
import {scrubText} from "./feedbackModel";
import {MODELS_MAX, hiddenModels, modelName, referredModels, whyNoView} from "./modelChoice";
import {openModels, openedNames} from "./openModels";
import {captureReportView} from "./reportView";
import {requestFailure, type RequestFailure} from "./sendFailure";
import {fileOf, shareState, shareWishes} from "./shareChoice";
import {startSharing, type ShareStart} from "./shareUploads";
import {hiderFor, recordedNames, traceWithout} from "./withoutModels";

export type SendState =
    | {phase: "idle"}
    | {phase: "sending"}
    | {phase: "sent"; id: string}
    | {phase: "failed"; failure: RequestFailure};

export const useFeedbackSend = create<{state: SendState}>()(() => ({state: {phase: "idle"}}));

export const isSending = () => useFeedbackSend.getState().state.phase === "sending";

/** Forget how the last send went (not one that is running). */
export function resetSend(): void {
    if (!isSending()) useFeedbackSend.setState({state: {phase: "idle"}});
}

/** The trace as it is sent, and measured against the limits. */
export const traceText = (d: Pick<DraftData, "trace">): string => (d.trace ? JSON.stringify(d.trace) : "");

/** What is captured of the viewer for `d`, as it is now: the models and the view it refers to, and the
 *  rest without a word of what the user took out. */
async function capture(d: Pick<DraftData, "about" | "trace" | "shared">) {
    const open = openModels();
    const refs = referredModels(d.about, open).slice(0, MODELS_MAX);
    const hidden = hiddenModels(d.about, open);
    const all = d.about?.leaveOut ?? false;
    const files = refs.filter((r) => r.kind !== "builder");
    const wishes = shareWishes(files, shareState(d.about, open, d.shared, useFeedbackConfig.getState().config?.share).going);
    // (the draft's own go with it, and with their tick: held here for their uploads)
    const start: ShareStart[] = wishes.map(({model}) => ({model, name: modelName(files[model]), file: files[model].kind === "local" ? fileOf(files[model]) : null}));
    // Everything left out: the models that were open earlier are named nowhere either.
    const hide = hiderFor(hidden, all ? [...openedNames(), ...recordedNames(d.trace)] : []);
    return {
        trail: captureTrail().map((s) => ({...s, label: hide(s.label)})),
        console_errors: captureConsole().map((c) => ({...c, message: hide(scrubText(c.message))})),
        env: captureEnv(),
        model: refs.some((r) => r.kind === "builder") ? {builder: captureBuilder()} : null,
        models: files.map((r) => ({...r, kind: r.kind as "stored" | "local" | "other"})),
        start,
        ...(wishes.length ? {share: wishes} : {}),
        trace: d.trace && traceWithout(d.trace, hidden, all, hide),
        ...(whyNoView(d.about, open) ? {} : {view: await captureReportView()}),
    };
}

/** What is sent for `d`: images with any category; the recording, the trail and the bug's own
 *  fields with a bug only. */
async function bodyOf(d: DraftData, {trace, ...captured}: Omit<Awaited<ReturnType<typeof capture>>, "start">): Promise<FeedbackBody> {
    const bug = d.category === "bug";
    return {
        ...captured,
        category: d.category,
        summary: d.summary,
        what_happened: d.notes,
        expected: bug ? d.expected : "",
        steps: bug ? d.steps : "",
        trail: bug && d.includeTrail ? captured.trail : [],
        images: d.images.map((i) => i.dataUrl),
        ...(bug && trace ? {trace: traceText({trace})} : {}),
        ...(bug && d.video ? {video: await readAsDataUrl(d.video)} : {}),
    };
}

/** Send the draft. It is cleared only when the server has it, but for a recording that was not
 *  sent; a failure keeps all of it. Does nothing while a send runs. */
export async function sendFeedback(): Promise<void> {
    if (isSending()) return;
    useFeedbackSend.setState({state: {phase: "sending"}});
    try {
        // As it is when Send is pressed.
        const told = useFeedbackConfig.getState().config?.logs_to_tracker === true;
        const captured = await capture(useFeedbackDraft.getState());
        await imagesAdded();
        const d = useFeedbackDraft.getState();
        const {start, ...report} = captured;
        const {id, share = []} = await feedbackApi.file({...(await bodyOf(d, report)), ...(told ? {logs_to_tracker: true} : {})});
        const {trace, video, recordingNote} = d;
        d.reset(d.category !== "bug" && (trace || video) ? {trace, video, recordingNote} : {});
        useFeedbackSend.setState({state: {phase: "sent", id}});
        if (start.length) startSharing(id, start, share);
    } catch (err) {
        useFeedbackSend.setState({state: {phase: "failed", failure: requestFailure(err)}});
    }
}
