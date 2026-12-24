// Looks the Feedback panel's parts share. Coloured text sits on an opaque colour of its own: a UI
// shell's body palette may turn the card light, and must not leave pale text on it.

import {FIELD_CLASS} from "../ui/fieldStyle";

/** `FIELD_CLASS` with its text from the greys, which a shell's body palette follows. */
export const FEEDBACK_FIELD_CLASS = `${FIELD_CLASS} text-gray-100!`;

/** Amber on what amber-950 at 40 % gives over gray-800. */
export const NOTE_CLASS = "rounded-sm bg-[#2e2323] px-2 py-1 text-xs text-amber-200";

export const ALERT_CLASS = "rounded-sm bg-red-950 px-2 py-1 text-xs text-red-100";

export const ACTION_CLASS =
    "rounded-sm bg-gray-700 px-2 py-1 text-xs text-gray-100 hover:bg-gray-600 disabled:opacity-50 " +
    "focus-visible:outline-2 focus-visible:outline-blue-400";

export const LINK_CLASS = "text-blue-400 underline";
