// The Feedback button's shared pieces: whether the server offers the panel (read once, in REST
// mode), the dot that pulses while a recording runs, and a top-bar button any layout can place.
// Light on purpose: the panel itself loads only when it opens (`CoreDialogsHost`).

import React from "react";

import {runtime} from "@/runtime/config";
import {openCoreDialog, useCoreDialog} from "@/layout/coreDialogs";
import {useFeedbackConfig} from "@/utils/feedback/draftStore";
import {useRecording} from "@/utils/feedback/recordingState";

/** The Feedback button's tooltip, wherever it is drawn. */
export const FEEDBACK_BUTTON_TITLE = "Send feedback, or see the status of what you sent";

/** Is the Feedback panel offered (an admin switched it on)? Reads the server's config once, in REST mode. */
export function useFeedbackOffered(): boolean {
  const offered = useFeedbackConfig((s) => s.config?.enabled === true);
  const load = useFeedbackConfig((s) => s.load);
  React.useEffect(() => {
    if (runtime.isRestMode()) void load();
  }, [load]);
  return offered;
}

/** The red dot that pulses while a recording runs; nothing otherwise. */
export const RecordingDot: React.FC = () => {
  const recording = useRecording().active;
  return recording ? <span aria-hidden="true" data-recording-dot="" className="inline-block h-2 w-2 animate-pulse rounded-full bg-red-500" /> : null;
};

const FeedbackIcon: React.FC = () => (
  <svg aria-hidden="true" viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
    <path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z" />
  </svg>
);

/** A top-bar Feedback button: drawn only while the panel is offered, pressed while it is open.
 *  `className` gives it the bar's button style (`active` = the panel is open). An icon and the
 *  label "Feedback", the label from 640 px up. */
export const FeedbackButton: React.FC<{className: (active: boolean) => string; testId?: string}> = ({className, testId}) => {
  const offered = useFeedbackOffered();
  const open = useCoreDialog()?.kind === "feedback";
  if (!offered) return null;
  return (
    <button
      type="button"
      className={`${className(open)} gap-1.5 sm:w-auto sm:px-3`}
      title={FEEDBACK_BUTTON_TITLE}
      aria-label="Send feedback"
      aria-pressed={open}
      data-feedback-button=""
      {...(testId ? {"data-testid": testId} : {})}
      onClick={() => openCoreDialog({kind: "feedback"})}
    >
      <RecordingDot />
      <FeedbackIcon />
      <span className="hidden sm:inline">Feedback</span>
    </button>
  );
};
