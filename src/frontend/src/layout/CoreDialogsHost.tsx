// Draws the core dialog `openCoreDialog` opened (`./coreDialogs`): About, Export, Set colour. Mounted once by a
// composed layout, inside the viewer provider (the export reads the viewer's stores); each
// dialog's code loads the first time it opens.

import React, {Suspense} from "react";

import {useRecording} from "@/utils/feedback/recordingState";
import {useWindowCapture} from "@/utils/feedback/windowCaptureState";

import {closeCoreDialog, useCoreDialog, type CoreDialogRequest} from "./coreDialogs";

const AboutDialog = React.lazy(() => import("@/components/ui/AboutDialog"));
const ReportIssueDialog = React.lazy(() => import("@/components/ui/ReportIssueDialog"));
const FeedbackPanel = React.lazy(() => import("@/components/feedback/FeedbackPanel"));
const RecordingIndicator = React.lazy(() => import("@/components/feedback/RecordingIndicator").then((m) => ({default: m.RecordingIndicator})));
const WindowCaptureBar = React.lazy(() => import("@/components/feedback/WindowCaptureBar").then((m) => ({default: m.WindowCaptureBar})));
const ExportDialog = React.lazy(() => import("@/components/export/ExportDialog"));
const ObjectColourDialog = React.lazy(() => import("@/components/ui/ObjectColourDialog"));

/** `only`: the kinds this host draws; every kind when left out. A layout without menus has no
 *  About or Export to open, but it has the palette, whose "Set colour of selection…" opens a dialog. */
export const CoreDialogsHost: React.FC<{only?: readonly CoreDialogRequest["kind"][]}> = ({only}) => {
    const open = useCoreDialog();
    const recording = useRecording().active;
    const capturing = useWindowCapture().active;
    // The Feedback panel's bars (recording, a picture of the window) stay while the panel is closed for the user to act.
    const bar =
        recording || capturing ? (
            <Suspense fallback={null}>
                {recording && <RecordingIndicator />}
                {capturing && <WindowCaptureBar />}
            </Suspense>
        ) : null;
    if (!open || (only && !only.includes(open.kind))) return bar;
    return (
        <Suspense fallback={null}>
            {bar}
            {open.kind === "about" ? (
                <AboutDialog onClose={closeCoreDialog} />
            ) : open.kind === "report-issue" ? (
                <ReportIssueDialog onClose={closeCoreDialog} />
            ) : open.kind === "feedback" ? (
                <FeedbackPanel onClose={closeCoreDialog} tab={open.tab} category={open.category} />
            ) : open.kind === "object-colour" ? (
                <ObjectColourDialog onClose={closeCoreDialog} />
            ) : (
                <ExportDialog key={open.scope} scope={open.scope} onClose={closeCoreDialog} />
            )}
        </Suspense>
    );
};
