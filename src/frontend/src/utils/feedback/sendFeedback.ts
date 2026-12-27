// Sending the Feedback draft, and how that goes. Outside the panel, so closing the panel while it
// sends loses nothing: the send goes on, and the panel shows its state when it opens again.

import {create} from "zustand";

import {feedbackApi, type FeedbackBody} from "@/services/api/feedback";
import {captureBuilder, captureConsole, captureEnv, captureTrail} from "@/utils/issueReport/collectReport";

import {imagesAdded, readAsDataUrl} from "./addImages";
import {useFeedbackDraft, type DraftData} from "./draftStore";
import {scrubText} from "./feedbackModel";
import {MODELS_MAX, hiddenModels, referredModels, whyNoView} from "./modelChoice";
import {openModels, openedNames} from "./openModels";
import {captureReportView} from "./reportView";
import {requestFailure, type RequestFailure} from "./sendFailure";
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
async function capture(d: Pick<DraftData, "about" | "trace">) {
    const open = openModels();
    const refs = referredModels(d.about, open).slice(0, MODELS_MAX);
    const hidden = hiddenModels(d.about, open);
    const all = d.about?.leaveOut ?? false;
    // Everything left out: the models that were open earlier are named nowhere either.
    const hide = hiderFor(hidden, all ? [...openedNames(), ...recordedNames(d.trace)] : []);
    return {
        trail: captureTrail().map((s) => ({...s, label: hide(s.label)})),
        console_errors: captureConsole().map((c) => ({...c, message: hide(scrubText(c.message))})),
        env: captureEnv(),
        model: refs.some((r) => r.kind === "builder") ? {builder: captureBuilder()} : null,
        models: refs.flatMap((r) => (r.kind === "builder" ? [] : [{...r, kind: r.kind}])),
        trace: d.trace && traceWithout(d.trace, hidden, all, hide),
        ...(whyNoView(d.about, open) ? {} : {view: await captureReportView()}),
    };
}

/** What is sent for `d`: images with any category; the recording, the trail and the bug's own
 *  fields with a bug only. */
async function bodyOf(d: DraftData, {trace, ...captured}: Awaited<ReturnType<typeof capture>>): Promise<FeedbackBody> {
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
        const captured = await capture(useFeedbackDraft.getState());
        await imagesAdded();
        const d = useFeedbackDraft.getState();
        const {id} = await feedbackApi.file(await bodyOf(d, captured));
        const {trace, video, recordingNote} = d;
        d.reset(d.category !== "bug" && (trace || video) ? {trace, video, recordingNote} : {});
        useFeedbackSend.setState({state: {phase: "sent", id}});
    } catch (err) {
        useFeedbackSend.setState({state: {phase: "failed", failure: requestFailure(err)}});
    }
}
