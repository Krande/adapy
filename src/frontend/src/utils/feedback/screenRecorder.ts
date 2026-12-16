// The optional screen recording of the Feedback panel's "Record": only when the user ticked it, and
// only what they pick in the browser's own screen picker (getDisplayMedia). No audio. Stopped at a
// size cap (the server's limit) or when the user stops sharing. The video goes to this server's
// storage with the feedback, never to the issue tracker.

export interface ScreenRecording {
    stop: () => Promise<{blob: Blob | null; truncated: boolean}>;
}

const DEFAULT_MAX = 20 * 1024 * 1024;

function mimeType(): string | undefined {
    const MR = (globalThis as unknown as {MediaRecorder?: typeof MediaRecorder}).MediaRecorder;
    for (const t of ["video/webm;codecs=vp9", "video/webm;codecs=vp8", "video/webm", "video/mp4"]) {
        if (MR?.isTypeSupported?.(t)) return t;
    }
    return undefined;
}

/** Start; `ended` runs when the user stops sharing from the browser's own bar. */
export async function startScreenRecording(maxBytes = DEFAULT_MAX, ended?: () => void): Promise<ScreenRecording> {
    const md = navigator.mediaDevices as MediaDevices & {getDisplayMedia?: MediaDevices["getDisplayMedia"]};
    if (!md?.getDisplayMedia) throw new Error("NotSupported");
    const stream = await md.getDisplayMedia({video: {frameRate: 15}, audio: false});
    const type = mimeType();
    const recorder = new MediaRecorder(stream, {...(type ? {mimeType: type} : {}), videoBitsPerSecond: 1_000_000});
    const chunks: Blob[] = [];
    let size = 0;
    let truncated = false;
    let finished: ((v: {blob: Blob | null; truncated: boolean}) => void) | null = null;
    const done = new Promise<{blob: Blob | null; truncated: boolean}>((resolve) => (finished = resolve));

    recorder.ondataavailable = (e) => {
        if (!e.data?.size) return;
        if (size + e.data.size > maxBytes) {
            truncated = true;
            if (recorder.state !== "inactive") recorder.stop();
            return;
        }
        chunks.push(e.data);
        size += e.data.size;
    };
    recorder.onstop = () => {
        for (const t of stream.getTracks()) t.stop();
        finished?.({blob: chunks.length ? new Blob(chunks, {type: (type ?? "video/webm").split(";")[0]}) : null, truncated});
    };
    for (const t of stream.getVideoTracks()) t.addEventListener("ended", () => ended?.());
    recorder.start(1000);
    return {
        stop: () => {
            if (recorder.state !== "inactive") recorder.stop();
            return done;
        },
    };
}
