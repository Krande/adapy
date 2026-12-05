import React, {useEffect, useMemo, useState} from "react";

import {issueReportsApi, ReportRefused, type IssueReportBody, type ReportConsoleEntry, type TrailStep} from "@/services/api/issueReports";
import {runtime} from "@/runtime/config";
import {
    captureConsole,
    captureEnv,
    captureModel,
    captureScreenshot,
    captureSequence,
    captureTrail,
} from "@/utils/issueReport/collectReport";
import {missingReportFields, REPORT_FIELD_HINT, SUMMARY_MAX, type ReportField} from "@/utils/issueReport/reportGate";

import {ModalButton, ModalFrame} from "./ModalFrame";

// Help > Report an issue. The user says what happened, what they expected and how to get there; the
// viewer adds what it captured (the action trail, console errors, versions, the open models) and,
// if the user keeps them ticked, a screenshot and the sequence on the clock. Send is held back until
// the minimum information is there (utils/issueReport/reportGate.ts, the server's own rule too).
//
// The report goes to this server's admin-only issue-report log; the issue tracker gets a short
// summary and a link back to it, never the text, the trail or the attachments.

interface Captured {
    trail: TrailStep[];
    console: ReportConsoleEntry[];
    model: Record<string, unknown> | null;
    sequence: {text: string; name: string; duration: number} | null;
    screenshot: string | null;
}

/** The form's markup for given state: what the dialog and its tests render. */
export const ReportIssueForm: React.FC<{
    summary: string;
    whatHappened: string;
    expected: string;
    steps: string;
    onChange: (field: ReportField, value: string) => void;
    missing: readonly ReportField[];
    touched: boolean;
    captured: Captured | null;
    includeTrail: boolean;
    includeScreenshot: boolean;
    includeSequence: boolean;
    onToggle: (what: "trail" | "screenshot" | "sequence", on: boolean) => void;
}> = (p) => {
    const field = (id: ReportField, label: string, value: string, rows: number, placeholder: string) => (
        <label className="block space-y-1" key={id}>
            <span className="text-gray-300">{label}</span>
            {rows === 1 ? (
                <input
                    data-field={id}
                    className="w-full rounded-sm bg-gray-800 px-2 py-1 text-white"
                    value={value}
                    maxLength={SUMMARY_MAX}
                    placeholder={placeholder}
                    onChange={(e) => p.onChange(id, e.target.value)}
                />
            ) : (
                <textarea
                    data-field={id}
                    className="w-full rounded-sm bg-gray-800 px-2 py-1 text-white"
                    rows={rows}
                    value={value}
                    placeholder={placeholder}
                    onChange={(e) => p.onChange(id, e.target.value)}
                />
            )}
            {p.touched && p.missing.includes(id) && (
                <span className="block text-xs text-amber-300" data-missing={id}>
                    {REPORT_FIELD_HINT[id]}
                </span>
            )}
        </label>
    );
    const c = p.captured;
    return (
        <div className="space-y-3 text-sm">
            {field("summary", "Summary", p.summary, 1, "One line: what went wrong")}
            {field("what_happened", "What happened", p.whatHappened, 3, "What you saw, and any message shown")}
            {field("expected", "What you expected", p.expected, 2, "What should have happened instead")}
            {field("steps", "Steps to get there", p.steps, 3, "Optional when the action trail or a sequence is included")}
            <fieldset className="space-y-1 text-xs text-gray-300">
                <legend className="text-gray-400">Captured by the viewer</legend>
                <label className="flex items-center gap-2">
                    <input type="checkbox" checked={p.includeTrail} disabled={!c?.trail.length} onChange={(e) => p.onToggle("trail", e.target.checked)} />
                    Action trail ({c ? `${c.trail.length} step${c.trail.length === 1 ? "" : "s"}` : "…"})
                </label>
                <label className="flex items-center gap-2">
                    <input type="checkbox" checked={p.includeScreenshot} disabled={!c?.screenshot} onChange={(e) => p.onToggle("screenshot", e.target.checked)} />
                    Screenshot of the view{c && !c.screenshot ? " (no view to capture)" : ""}
                </label>
                <label className="flex items-center gap-2">
                    <input type="checkbox" checked={p.includeSequence} disabled={!c?.sequence} onChange={(e) => p.onToggle("sequence", e.target.checked)} />
                    {c?.sequence ? `Recorded sequence "${c.sequence.name}" (${c.sequence.duration.toFixed(1)} s)` : "Recorded sequence (none on the timeline)"}
                </label>
                <p className="text-gray-500">
                    Always included: versions, the execution path, {c ? c.console.length : "…"} console warning(s) and error(s)
                    {c?.model ? ", the open models" : ""}. Everything stays on this server, visible to its administrators; the
                    issue tracker only gets the summary and a link.
                </p>
            </fieldset>
        </div>
    );
};

const ReportIssueDialog: React.FC<{onClose: () => void}> = ({onClose}) => {
    const [text, setText] = useState({summary: "", what_happened: "", expected: "", steps: ""});
    const [captured, setCaptured] = useState<Captured | null>(null);
    const [include, setInclude] = useState({trail: true, screenshot: true, sequence: true});
    const [touched, setTouched] = useState(false);
    const [state, setState] = useState<{busy: boolean; error: string | null; sentId: string | null}>({busy: false, error: null, sentId: null});

    useEffect(() => {
        let live = true;
        // Captured when the dialog opens: what the user saw when they decided to report it.
        void (async () => {
            const [sequence, screenshot] = await Promise.all([captureSequence().catch(() => null), captureScreenshot()]);
            if (live) setCaptured({trail: captureTrail(), console: captureConsole(), model: captureModel(), sequence, screenshot});
        })();
        return () => {
            live = false;
        };
    }, []);

    const trailSteps = include.trail ? captured?.trail.length ?? 0 : 0;
    const hasSequence = include.sequence && !!captured?.sequence;
    const missing = useMemo(
        () => missingReportFields({summary: text.summary, whatHappened: text.what_happened, expected: text.expected, steps: text.steps, trailSteps, hasSequence}),
        [text, trailSteps, hasSequence],
    );

    const send = async () => {
        setTouched(true);
        if (missing.length || !captured) return;
        const body: IssueReportBody = {
            ...text,
            trail: include.trail ? captured.trail : [],
            console_errors: captured.console,
            env: captureEnv(),
            model: captured.model,
            ...(include.screenshot && captured.screenshot ? {screenshot: captured.screenshot} : {}),
            ...(include.sequence && captured.sequence ? {sequence: captured.sequence.text} : {}),
        };
        setState({busy: true, error: null, sentId: null});
        try {
            const {id} = await issueReportsApi.file(body);
            setState({busy: false, error: null, sentId: id});
        } catch (err) {
            const msg = err instanceof ReportRefused ? `${err.message}` : err instanceof Error ? err.message : String(err);
            setState({busy: false, error: msg, sentId: null});
        }
    };

    if (!runtime.isRestMode()) {
        return (
            <ModalFrame title="Report an issue" onClose={onClose} testId="report-issue-dialog">
                <p className="text-sm text-gray-300">Reports go to a server, and this viewer is not connected to one.</p>
            </ModalFrame>
        );
    }

    if (state.sentId) {
        return (
            <ModalFrame title="Report an issue" onClose={onClose} testId="report-issue-dialog" footer={<ModalButton onClick={onClose} primary>Close</ModalButton>}>
                <p className="text-sm text-gray-200">
                    Thank you. Your report was stored as <span className="font-mono">{state.sentId.slice(0, 8)}</span>; an administrator
                    will look at it.
                </p>
            </ModalFrame>
        );
    }

    const blocked = missing.length > 0;
    return (
        <ModalFrame
            title="Report an issue"
            onClose={onClose}
            testId="report-issue-dialog"
            width="max-w-lg"
            footer={
                <>
                    {state.error && <span className="mr-auto text-xs text-red-300">{state.error}</span>}
                    <ModalButton onClick={onClose}>Cancel</ModalButton>
                    <ModalButton
                        onClick={() => void send()}
                        primary
                        disabled={state.busy || !captured || (touched && blocked)}
                        title={blocked ? missing.map((m) => REPORT_FIELD_HINT[m]).join(" ") : undefined}
                    >
                        {state.busy ? "Sending…" : "Send report"}
                    </ModalButton>
                </>
            }
        >
            <ReportIssueForm
                summary={text.summary}
                whatHappened={text.what_happened}
                expected={text.expected}
                steps={text.steps}
                onChange={(f, v) => setText((t) => ({...t, [f]: v}))}
                missing={missing}
                touched={touched}
                captured={captured}
                includeTrail={include.trail}
                includeScreenshot={include.screenshot}
                includeSequence={include.sequence}
                onToggle={(what, on) => setInclude((i) => ({...i, [what]: on}))}
            />
        </ModalFrame>
    );
};

export default ReportIssueDialog;
