import React, {useRef} from "react";

import type {FeedbackLimits} from "@/services/api/feedback";
import type {DraftImage} from "@/utils/feedback/draftStore";
import {mb} from "@/utils/feedback/feedbackModel";

import {ACTION_CLASS, ALERT_CLASS, NOTE_CLASS} from "./feedbackStyles";
import {Tip} from "./Tip";

// "Show us" in the Feedback form: capture the view or the whole window, add images, record the steps (a bug only), and
// what is attached so far. Pure markup; the panel does the work.

export interface FeedbackAttachmentsProps {
    bug: boolean;
    /** Docs / UX: about the interface, so a picture of the whole window comes first. */
    docs: boolean;
    limits: FeedbackLimits;
    images: readonly DraftImage[];
    /** The recording in one line; null without one. */
    traceLine: string | null;
    hasVideo: boolean;
    recordingNote: string | null;
    /** A recording runs now. */
    recording: boolean;
    problems: readonly string[];
    withScreen: boolean;
    /** Files are being dragged over the dialog. */
    dropping: boolean;
    onAddFiles: (files: File[]) => void;
    onCapture: () => void;
    /** Absent where the browser cannot share a window. */
    onCaptureWindow?: () => void;
    onRemoveImage: (i: number) => void;
    onRecord: () => void;
    onDropRecording: () => void;
    onWithScreen: (on: boolean) => void;
}

export const FeedbackAttachments: React.FC<FeedbackAttachmentsProps> = (p) => {
    const fileRef = useRef<HTMLInputElement>(null);
    const upTo = `Up to ${p.limits.images} images, ${mb(p.limits.image_bytes)} each.`;
    const recorded = p.traceLine !== null || p.hasVideo;
    const captureWindow = p.onCaptureWindow && (
        <Tip key="window" text={`Takes a picture of the whole window: menus, panels and the 3D view. Your browser asks first; pick this tab. ${upTo}`}>
            {(tip) => (
                <button type="button" className={ACTION_CLASS} onClick={p.onCaptureWindow} disabled={p.recording} aria-describedby={tip} data-feedback-capture-window="">
                    Capture window
                </button>
            )}
        </Tip>
    );
    return (
        <fieldset
            className={`min-w-0 space-y-2 rounded-sm border p-2 text-xs text-gray-300 ${p.dropping ? "border-blue-400 ring-2 ring-blue-400" : "border-gray-700"}`}
            data-feedback-attachments=""
        >
            <legend className="px-1 text-sm text-gray-300">
                Show us <Optional />
            </legend>
            <div className="flex flex-wrap items-center gap-2">
                {p.docs && captureWindow}
                <Tip text={`Takes a picture of the 3D view, for you to draw on. ${upTo}`}>
                    {(tip) => (
                        <button type="button" className={ACTION_CLASS} onClick={p.onCapture} aria-describedby={tip} data-feedback-capture="">
                            Capture view
                        </button>
                    )}
                </Tip>
                {!p.docs && captureWindow}
                <Tip text={`PNG, JPEG or WebP. ${upTo}`}>
                    {(tip) => (
                        <button type="button" className={ACTION_CLASS} onClick={() => fileRef.current?.click()} aria-describedby={tip} data-feedback-add-image="">
                            Add image…
                        </button>
                    )}
                </Tip>
                <input
                    ref={fileRef}
                    type="file"
                    accept="image/png,image/jpeg,image/webp"
                    multiple
                    tabIndex={-1}
                    aria-hidden="true"
                    className="hidden"
                    onChange={(e) => {
                        const files = Array.from(e.target.files ?? []);
                        e.target.value = "";
                        if (files.length) p.onAddFiles(files);
                    }}
                />
                {p.bug && (
                    <Tip text="Closes this form while you do the steps again. The viewer notes what you do, the camera and the console. The open models are referred to where they are stored, not uploaded again.">
                        {(tip) => (
                            <button
                                type="button"
                                className="rounded-sm bg-red-800 px-2 py-1 text-xs text-red-50 hover:bg-red-700 focus-visible:outline-2 focus-visible:outline-blue-400 disabled:opacity-50"
                                onClick={p.onRecord}
                                disabled={p.recording}
                                aria-describedby={tip}
                                data-feedback-record=""
                            >
                                <span aria-hidden="true">● </span>
                                {p.recording ? "Recording…" : recorded ? "Record again" : "Record"}
                            </button>
                        )}
                    </Tip>
                )}
                <span className="text-gray-400">or paste or drop an image</span>
            </div>
            {p.docs && !p.onCaptureWindow && (
                <p className={NOTE_CLASS}>This browser cannot take a picture of the menus and panels. Take a screenshot with your device and add it here.</p>
            )}
            {p.bug && (
                <Tip text={`Used when you press Record: you pick what is filmed. Up to ${mb(p.limits.video_bytes)}, kept on this server.`}>
                    {(tip) => (
                        <label className="flex items-center gap-2">
                            <input type="checkbox" checked={p.withScreen} onChange={(e) => p.onWithScreen(e.target.checked)} aria-describedby={tip} />
                            Record my screen too
                        </label>
                    )}
                </Tip>
            )}
            {p.images.length > 0 && (
                <ul className="flex flex-wrap gap-2" data-feedback-images={p.images.length}>
                    {p.images.map((im, i) => (
                        <li key={`${im.name}-${i}`} className="relative">
                            <img src={im.dataUrl} alt={im.name} className="h-16 w-24 rounded-sm border border-gray-600 object-cover" />
                            <button
                                type="button"
                                title="Remove"
                                aria-label={`Remove image ${i + 1}, ${im.name}`}
                                className="absolute right-0 top-0 h-6 w-6 rounded-bl bg-black/80 text-white focus-visible:outline-2 focus-visible:outline-blue-400"
                                onClick={() => p.onRemoveImage(i)}
                            >
                                ×
                            </button>
                        </li>
                    ))}
                </ul>
            )}
            {p.problems.length > 0 && (
                <div role="alert" tabIndex={-1} className={ALERT_CLASS} data-feedback-problem="">
                    {p.problems.map((t) => (
                        <p key={t}>{t}</p>
                    ))}
                </div>
            )}
            {recorded && (
                <div className="space-y-1" data-feedback-recording="">
                    <div className="flex items-center gap-2 text-gray-100">
                        <span className="min-w-0">
                            Recorded{p.traceLine ? `: ${p.traceLine}` : ""}
                            {p.hasVideo && " + screen video"}
                        </span>
                        <button type="button" className={`ml-auto shrink-0 ${ACTION_CLASS}`} onClick={p.onDropRecording} aria-label="Remove the recording">
                            Remove
                        </button>
                    </div>
                    {!p.bug && <p className={NOTE_CLASS}>The recording is only sent with a bug. It is kept here if you change back.</p>}
                    {p.recordingNote && <p className={NOTE_CLASS}>{p.recordingNote}</p>}
                </div>
            )}
        </fieldset>
    );
};

export const Optional: React.FC = () => <span className="text-xs text-gray-400">(optional)</span>;
