// The form-input sequence channel (./sequenceChannels.ts): what is being typed into a text field
// before it is entered. A name, a position or a size typed into a field is in the model only once
// it is entered (Enter, or the field left), so the model's channel alone replays the field empty
// while the recording shows it filling up. This one records the focused field's text as it changes
// -- the field by its label -- and puts that text back into the same field when it plays.
//
//   value  {field, text}: the focused text field and what it holds; null when none is focused.
//
// Only what shows: the text is set on the field without an input event, so no form takes it as an
// edit (the model's own channel puts the entered value back), and the field's own value is given back
// when the step after shows no field being typed into. Applied last, over the view the others put back.
//
// A password field is never recorded.
//
// No React, no three.js.

import type {SequenceChannel} from "./sequenceChannels";

export interface FormInputValue {
    /** The field: its tag and its label (`aria-label`, else `name`, `id` or `placeholder`). */
    field: string;
    text: string;
}

/** What the channel reads the page through (the document; a fake in a test). */
export interface FormInputDocument {
    activeElement: unknown;
    querySelectorAll(selector: string): ArrayLike<unknown>;
    addEventListener(type: string, listener: () => void, capture?: boolean): void;
    removeEventListener(type: string, listener: () => void, capture?: boolean): void;
}

interface TextField {
    tagName: string;
    type?: string;
    value: string;
    defaultValue: string;
    getAttribute(name: string): string | null;
}

const TEXT_TYPES = new Set(["", "text", "search", "number", "email", "url", "tel"]);

function asTextField(el: unknown): TextField | null {
    const f = el as Partial<TextField> | null;
    if (!f || typeof f.tagName !== "string" || typeof f.getAttribute !== "function") return null;
    const tag = f.tagName.toUpperCase();
    if (tag === "TEXTAREA") return f as TextField;
    if (tag !== "INPUT") return null;
    return TEXT_TYPES.has(String(f.type ?? "").toLowerCase()) ? (f as TextField) : null;
}

/** The name a field is recorded under, or null for one with nothing to find it by again. */
export function fieldName(el: unknown): string | null {
    const f = asTextField(el);
    if (!f) return null;
    const label = f.getAttribute("aria-label") || f.getAttribute("name") || f.getAttribute("id") || f.getAttribute("placeholder");
    return label ? `${f.tagName.toLowerCase()}|${label}` : null;
}

/** The form-input channel over `doc` (the page's document when left out). */
export function makeFormInputChannel(doc: () => FormInputDocument | null = () => (typeof document === "undefined" ? null : (document as unknown as FormInputDocument))): SequenceChannel<FormInputValue | null> {
    // The field this channel last wrote to, given its own value back when typing into it ends.
    let shown: TextField | null = null;
    const giveBack = () => {
        if (shown) shown.value = shown.defaultValue;
        shown = null;
    };
    return {
        id: "form-input",
        label: "Typing",
        order: 40,
        capture: () => {
            const el = doc()?.activeElement;
            const field = fieldName(el);
            return field ? {field, text: (el as TextField).value} : null;
        },
        subscribe: (onChange) => {
            const d = doc();
            if (!d) return () => {};
            // A focus change is read once it is done (during `focusout` nothing has the focus yet).
            const later = () => queueMicrotask(onChange);
            d.addEventListener("input", onChange, true);
            d.addEventListener("focusin", later, true);
            d.addEventListener("focusout", later, true);
            return () => {
                d.removeEventListener("input", onChange, true);
                d.removeEventListener("focusin", later, true);
                d.removeEventListener("focusout", later, true);
            };
        },
        apply: (value) => {
            const d = doc();
            if (!d || !value) return giveBack();
            const all = Array.from(d.querySelectorAll("input, textarea"));
            const el = all.find((e) => fieldName(e) === value.field) as TextField | undefined;
            if (!el) return giveBack(); // not on screen at this point of the replay
            if (shown && shown !== el) giveBack();
            el.value = value.text;
            shown = el;
        },
        describe: (value) => (value ? `typing "${value.text}"` : "no typing"),
    };
}

export const formInputChannel = makeFormInputChannel();
