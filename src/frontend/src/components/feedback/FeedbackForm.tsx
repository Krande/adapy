import React, {useId, useState} from "react";

import type {FeedbackCategory, FeedbackConfig} from "@/services/api/feedback";
import type {DraftData} from "@/utils/feedback/draftStore";
import {CATEGORIES, DEFAULT_LIMITS, FEEDBACK_FIELD_HINT, stepsNeeded} from "@/utils/feedback/feedbackModel";
import {SUMMARY_MAX, type ReportField} from "@/utils/issueReport/reportGate";

import {FeedbackAttachments, Optional, type FeedbackAttachmentsProps} from "./FeedbackAttachments";
import {FEEDBACK_FIELD_CLASS, NOTE_CLASS} from "./feedbackStyles";

// The Feedback form, pure markup: the few things that are needed, then what may help. A field that is
// needed carries no mark; pressing Send says which are missing.

export type FormDraft = Pick<DraftData, "category" | "summary" | "notes" | "expected" | "steps" | "includeTrail">;

export interface FeedbackFormProps extends Omit<FeedbackAttachmentsProps, "bug" | "docs" | "limits"> {
    config: FeedbackConfig;
    draft: FormDraft;
    trailSteps: number;
    missing: readonly ReportField[];
    /** Send was pressed: say what is missing. */
    touched: boolean;
    /** Fields the server asked for although the form held them for complete. */
    refused: readonly string[];
    /** Being sent: nothing can be changed. */
    locked: boolean;
    /** The models and the view it is about (`./FeedbackAbout`), under what the user writes. */
    about?: React.ReactNode;
    onChange: (patch: Partial<FormDraft>) => void;
}

/** The categories as a row of radio buttons: one tab stop, arrow keys, the browser's own. */
const CategoryChoice: React.FC<{value: FeedbackCategory; onChange: (c: FeedbackCategory) => void}> = ({value, onChange}) => {
    const id = useId();
    return (
        <div role="radiogroup" aria-label="Category" className="flex flex-wrap gap-1.5" data-field="category">
            {CATEGORIES.map((c) => (
                <React.Fragment key={c.id}>
                    <label
                        title={c.hint}
                        className={
                            "relative cursor-pointer rounded-sm border px-2 py-1 text-xs has-[:focus-visible]:outline-2 has-[:focus-visible]:outline-offset-1 has-[:focus-visible]:outline-blue-400 " +
                            (value === c.id ? "border-blue-400 bg-blue-700 text-white" : "border-gray-500 bg-gray-700 text-gray-200 hover:bg-gray-600")
                        }
                    >
                        <input
                            type="radio"
                            name={id}
                            value={c.id}
                            checked={value === c.id}
                            onChange={() => onChange(c.id)}
                            aria-describedby={`${id}-${c.id}`}
                            className="sr-only"
                        />
                        {c.label}
                    </label>
                    <span id={`${id}-${c.id}`} hidden>
                        {c.hint}
                    </span>
                </React.Fragment>
            ))}
        </div>
    );
};

export const FeedbackForm: React.FC<FeedbackFormProps> = (p) => {
    const d = p.draft;
    const bug = d.category === "bug";
    const id = useId();
    const [unfolded, setUnfolded] = useState(false);

    const hintOf = (f: ReportField): string | null => {
        if (p.touched && p.missing.includes(f)) return FEEDBACK_FIELD_HINT[f];
        if (!p.refused.includes(f)) return null;
        return f === "steps" ? "The server asks for the steps in words too." : FEEDBACK_FIELD_HINT[f];
    };
    /** What ties a field to its label and its hint. */
    const props = (f: ReportField) => ({
        id: `${id}-${f}`,
        "data-field": f,
        className: FEEDBACK_FIELD_CLASS,
        "aria-invalid": hintOf(f) ? true : undefined,
        "aria-describedby": hintOf(f) ? `${id}-${f}-hint` : undefined,
    });
    const hint = (f: ReportField) =>
        hintOf(f) && (
            <p id={`${id}-${f}-hint`} className={NOTE_CLASS} data-missing={f}>
                {hintOf(f)}
            </p>
        );
    const label = (f: ReportField, text: string, optional = false) => (
        <label htmlFor={`${id}-${f}`} className="block text-gray-300">
            {text} {optional && <Optional />}
        </label>
    );
    const area = (f: ReportField, key: "notes" | "expected" | "steps", placeholder: string) => (
        <textarea {...props(f)} rows={2} value={d[key]} placeholder={placeholder} onChange={(e) => p.onChange({[key]: e.target.value})} />
    );

    const needed = stepsNeeded({category: d.category, includeTrail: d.includeTrail, trailSteps: p.trailSteps, hasRecording: p.traceLine !== null}) || p.refused.includes("steps");
    // Open for good while it is needed or holds text; otherwise the user's to fold.
    const fixedOpen = needed || !!d.steps.trim();
    const open = fixedOpen || unfolded;

    return (
        <fieldset disabled={p.locked} aria-busy={p.locked || undefined} className={`min-w-0 space-y-3 text-sm ${p.locked ? "opacity-60" : ""}`} data-feedback-form="">
            <CategoryChoice value={d.category} onChange={(category) => p.onChange({category})} />
            <div className="space-y-1">
                {label("summary", "Title")}
                <input
                    {...props("summary")}
                    value={d.summary}
                    maxLength={SUMMARY_MAX}
                    placeholder={bug ? "One line: what went wrong" : "One line"}
                    onChange={(e) => p.onChange({summary: e.target.value})}
                />
                {hint("summary")}
            </div>
            <div className="space-y-1">
                {label("what_happened", bug ? "What happened" : "Notes")}
                {area("what_happened", "notes", bug ? "What you saw, and any message shown" : "Tell us more")}
                {hint("what_happened")}
            </div>
            {bug && (
                <div className="space-y-1">
                    {label("expected", "What you expected")}
                    {area("expected", "expected", "What should have happened instead")}
                    {hint("expected")}
                </div>
            )}

            {p.about}

            <FeedbackAttachments {...p} bug={bug} docs={d.category === "docs"} limits={p.config.limits ?? DEFAULT_LIMITS} />

            {bug && p.trailSteps > 0 && (
                <label className="flex items-center gap-2 text-xs text-gray-300" data-feedback-trail={p.trailSteps}>
                    <input type="checkbox" checked={d.includeTrail} onChange={(e) => p.onChange({includeTrail: e.target.checked})} />
                    Send my last {p.trailSteps === 1 ? "step" : `${p.trailSteps} steps`} in the viewer along
                </label>
            )}

            {bug && (
                <div className="space-y-1" data-feedback-steps={open ? "open" : "folded"}>
                    {fixedOpen ? (
                        label("steps", "Describe the steps in words", !needed)
                    ) : (
                        <button
                            type="button"
                            aria-expanded={open}
                            className="rounded-sm text-gray-300 hover:text-gray-100 focus-visible:outline-2 focus-visible:outline-blue-400"
                            onClick={() => setUnfolded(!open)}
                        >
                            <span aria-hidden="true">{open ? "▾" : "▸"} </span>
                            Describe the steps in words <Optional />
                        </button>
                    )}
                    {open && <textarea {...props("steps")} aria-label="Steps in words" rows={2} value={d.steps} placeholder="What you did, step by step" onChange={(e) => p.onChange({steps: e.target.value})} />}
                    {hint("steps")}
                </div>
            )}
        </fieldset>
    );
};
