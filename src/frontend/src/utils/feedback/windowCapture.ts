// "Capture window" in the Feedback panel: one picture of the whole viewer, its menus and panels
// included. A page cannot draw itself, so the browser does it (getDisplayMedia): it asks first, with
// this tab offered where it knows how. The panel then steps aside and a small bar
// (`WindowCaptureBar`) waits until what the feedback is about is on screen. One frame is kept and
// the sharing ends at once.

import {setWindowCaptureState as set, windowCaptureState, NO_WINDOW_CAPTURE} from "./windowCaptureState";

/** A picture is at most this wide: enough to read the text of a large window. */
export const WINDOW_PICTURE_MAX_WIDTH = 2560;
/** Time for the page without the bar to reach the shared picture. */
const SETTLE_MS = 300;

let stream: MediaStream | null = null;
let video: HTMLVideoElement | null = null;
let timer: ReturnType<typeof setTimeout> | null = null;
let reopen: (() => void) | null = null;

function release(): void {
    if (timer !== null) clearTimeout(timer);
    timer = null;
    const s = stream;
    stream = null;
    for (const t of s?.getTracks() ?? []) t.stop();
    if (video) video.srcObject = null;
    video = null;
}

/** End the capture and hand the panel the picture, or why there is none. */
function finish(result: {picture?: string; problem?: string}): void {
    const back = reopen;
    reopen = null;
    release();
    set({...NO_WINDOW_CAPTURE, picture: result.picture ?? null, problem: result.problem ?? null});
    back?.();
}

/** Ask the browser for the window. Resolves to null once it is shared, else to why not. `done`
 *  reopens the panel when the picture is taken or given up. */
export async function startWindowCapture(done: () => void): Promise<string | null> {
    if (windowCaptureState().active) return null;
    try {
        // The last two are Chromium's: offer this tab, first.
        const options = {video: {displaySurface: "browser"}, audio: false, preferCurrentTab: true, selfBrowserSurface: "include"};
        const shared = await navigator.mediaDevices.getDisplayMedia(options as DisplayMediaStreamOptions);
        stream = shared;
        const v = document.createElement("video");
        v.muted = true;
        v.playsInline = true;
        v.srcObject = shared;
        video = v;
        await v.play();
        for (const t of shared.getVideoTracks()) t.addEventListener("ended", () => stream === shared && finish({}));
    } catch (err) {
        release();
        return (err as Error | null)?.name === "NotAllowedError"
            ? "Nothing was captured: the browser was not allowed to share the window. Press Capture window again, or add a screenshot of your own."
            : "The window could not be captured. Add a screenshot of your own instead.";
    }
    reopen = done;
    set({...NO_WINDOW_CAPTURE, active: true});
    return null;
}

const nextFrame = () => new Promise<void>((r) => requestAnimationFrame(() => r()));

async function take(): Promise<void> {
    set({countdown: null, taking: true});
    await nextFrame();
    await nextFrame();
    await new Promise((r) => setTimeout(r, SETTLE_MS));
    const v = video;
    if (!v) return;
    try {
        if (!v.videoWidth || !v.videoHeight) throw new Error("no frame");
        const scale = Math.min(1, WINDOW_PICTURE_MAX_WIDTH / v.videoWidth);
        const canvas = document.createElement("canvas");
        canvas.width = Math.round(v.videoWidth * scale);
        canvas.height = Math.round(v.videoHeight * scale);
        canvas.getContext("2d")!.drawImage(v, 0, 0, canvas.width, canvas.height);
        finish({picture: canvas.toDataURL("image/png")});
    } catch (err) {
        console.warn("feedback: no picture of the window", err);
        finish({problem: "The window could not be captured. Add a screenshot of your own instead."});
    }
}

/** Take the picture now, or after `seconds` (a menu closes when the bar is pressed: time to open it again). */
export function takeWindowPicture(seconds = 0): void {
    const {active, taking} = windowCaptureState();
    if (!active || taking) return;
    if (timer !== null) clearTimeout(timer);
    timer = null;
    if (seconds <= 0) return void take();
    set({countdown: seconds});
    timer = setTimeout(() => takeWindowPicture(seconds - 1), 1000);
}

export function cancelWindowCapture(): void {
    if (windowCaptureState().active) finish({});
}
