// Sending the Feedback draft, and how that goes. Outside the panel, so closing the panel while it
// sends loses nothing: the send goes on, and the panel shows its state when it opens again.

import {create} from "zustand";

import {feedbackApi, type FeedbackBody} from "@/services/api/feedback";
import {captureConsole, captureEnv, captureModel, captureTrail} from "@/utils/issueReport/collectReport";

import {imagesAdded, readAsDataUrl} from "./addImages";
import {useFeedbackDraft, type DraftData} from "./draftStore";
import {scrubText} from "./feedbackModel";
import {requestFailure, type RequestFailure} from "./sendFailure";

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

/** What is sent for `d`: images with any category; the recording, the trail and the bug's own
 *  fields with a bug only. */
async function bodyOf(d: DraftData, captured: Pick<FeedbackBody, "trail" | "console_errors" | "env" | "model">): Promise<FeedbackBody> {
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
        ...(bug && d.trace ? {trace: traceText(d)} : {}),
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
        const captured = {
            trail: captureTrail(),
            console_errors: captureConsole().map((c) => ({...c, message: scrubText(c.message)})),
            env: captureEnv(),
            model: captureModel(),
        };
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
