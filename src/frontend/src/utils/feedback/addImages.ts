// Every way an image gets into the Feedback draft -- picked, pasted, dropped, captured -- goes through
// here, one after another, so all meet the same limits.

import type {FeedbackLimits} from "@/services/api/feedback";

import {useFeedbackDraft} from "./draftStore";
import {base64Bytes, imageProblem} from "./feedbackModel";

export function readAsDataUrl(blob: Blob): Promise<string> {
    return new Promise((resolve, reject) => {
        const r = new FileReader();
        r.onload = () => resolve(String(r.result));
        r.onerror = () => reject(r.error);
        r.readAsDataURL(blob);
    });
}

let queue: Promise<unknown> = Promise.resolve();

/** Resolves when every image added so far is in the draft: a send waits for it. */
export function imagesAdded(): Promise<unknown> {
    return queue;
}

/** Add `files` to the draft; resolves to why some were not (empty: all were added). */
export function addImageFiles(files: readonly File[], limits: FeedbackLimits): Promise<string[]> {
    const run = async () => {
        const problems = new Set<string>();
        for (const f of files) {
            let why = imageProblem(f, useFeedbackDraft.getState().images.length, limits);
            if (!why) {
                try {
                    const dataUrl = await readAsDataUrl(f);
                    const s = useFeedbackDraft.getState();
                    s.set({images: [...s.images, {dataUrl, name: f.name, bytes: f.size}]});
                } catch {
                    why = "The file could not be read.";
                }
            }
            if (why) problems.add(files.length > 1 ? `${f.name}: ${why}` : why);
        }
        return [...problems];
    };
    const done = queue.then(run);
    queue = done;
    return done;
}

/** Add a captured picture; why not, or null when it is in the draft. */
export function addCapture(dataUrl: string, limits: FeedbackLimits, name = "view.png"): string | null {
    const s = useFeedbackDraft.getState();
    const bytes = base64Bytes(dataUrl);
    const why = imageProblem({type: "image/png", size: bytes}, s.images.length, limits);
    if (!why) s.set({images: [...s.images, {dataUrl, name, bytes}]});
    return why;
}
