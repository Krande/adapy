// Which preset the layout root draws: the classic UI, or the opt-in Minimal one.
//
// Read once at startup, from the URL (`?preset=minimal`) or, without one, the
// browser's storage (`localStorage["ada.preset"]`), which the "Layout" option writes. Anything else -- no flag, an
// unknown value, storage that cannot be read -- is the classic UI, drawn exactly
// as without this module. `?preset=classic` overrides a stored "minimal".
//
// Dependency-free, so `node --test` checks it without a browser.

/** The URL parameter that picks the preset. */
export const PRESET_PARAM = "preset";
/** The browser storage key that picks the preset when the URL does not. */
export const PRESET_STORAGE_KEY = "ada.preset";

export type PresetChoice = "classic" | "minimal";

/** The layouts, as the option and its commands name them. */
export const LAYOUT_PRESETS: readonly {value: PresetChoice; label: string}[] = [
  {value: "classic", label: "Classic"},
  {value: "minimal", label: "Minimal: tools in a rail at the left"},
];

const KNOWN: readonly PresetChoice[] = ["classic", "minimal"];

const asChoice = (v: string | null | undefined): PresetChoice | null => {
  const t = v?.trim().toLowerCase();
  return t && (KNOWN as readonly string[]).includes(t) ? (t as PresetChoice) : null;
};

type Read = Pick<Storage, "getItem">;

/** The preset a URL's query asks for; null when it asks for none that is known. */
export function presetFromAddress(search: string | null | undefined): PresetChoice | null {
  try {
    return asChoice(new URLSearchParams(search ?? "").get(PRESET_PARAM));
  } catch {
    return null;
  }
}

function presetFromStorage(storage?: Read | null): PresetChoice | null {
  try {
    return asChoice(storage?.getItem(PRESET_STORAGE_KEY));
  } catch {
    return null;
  }
}

/** The preset `search` (a URL's query) and `storage` ask for; "classic" when neither asks for a known one. */
export function readPresetFlag(search: string | null | undefined, storage?: Read | null): PresetChoice {
  return presetFromAddress(search) ?? presetFromStorage(storage) ?? "classic";
}

/** The browser's storage; null where there is none or it is denied. */
function browserStorage(): Storage | null {
  try {
    return (typeof window !== "undefined" ? window.localStorage : null) ?? null;
  } catch {
    return null;
  }
}

/** The preset this page's address asks for (it overrides the stored choice, and is never stored). */
export function addressPreset(): PresetChoice | null {
  return presetFromAddress(typeof window !== "undefined" ? window.location?.search : "");
}

const listeners = new Set<() => void>();

/** The choice kept in this browser; "classic" when nothing was chosen. */
export function storedPreset(): PresetChoice {
  return presetFromStorage(browserStorage()) ?? "classic";
}

/** Keep `choice` in this browser: pages opened from now on draw it. The page on screen stays as it is. */
export function setStoredPreset(choice: PresetChoice): void {
  try {
    browserStorage()?.setItem(PRESET_STORAGE_KEY, choice);
  } catch {
    // Storage denied: there is nowhere to keep it, and `storedPreset` goes on saying so.
  }
  for (const l of [...listeners]) l();
}

/** Called after each `setStoredPreset`; returns the unsubscribe. */
export function subscribeStoredPreset(listener: () => void): () => void {
  listeners.add(listener);
  return () => void listeners.delete(listener);
}

let startup: PresetChoice | null = null;

/** The preset of this page: read on the first call, the same answer after. */
export function startupPreset(): PresetChoice {
  startup ??= addressPreset() ?? storedPreset();
  return startup;
}

/** Forget the answer (tests). */
export function resetStartupPreset(): void {
  startup = null;
}
