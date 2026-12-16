// Which command palette the user gets (`./paletteModel`): A (today's) or B (recents, jobs, settings
// behind `>`). A setting kept in the browser; `?palette=a|b` overrides it for one page load, so a
// walkthrough can compare the two without touching the user's choice. Dependency-free.

import {DEFAULT_PALETTE_VARIANT, PALETTE_VARIANTS, type PaletteVariant} from "./paletteModel";

export const PALETTE_VARIANT_STORAGE_KEY = "ada:palette-variant";
export const PALETTE_VARIANT_PARAM = "palette";

const isVariant = (v: unknown): v is PaletteVariant => typeof v === "string" && (PALETTE_VARIANTS as readonly string[]).includes(v);

let chosen: PaletteVariant | null = null;
const listeners = new Set<() => void>();

function fromUrl(): PaletteVariant | null {
  try {
    const v = new URL(globalThis.location?.href ?? "").searchParams.get(PALETTE_VARIANT_PARAM)?.toLowerCase();
    return isVariant(v) ? v : null;
  } catch {
    return null;
  }
}

function fromStorage(): PaletteVariant | null {
  try {
    const v = typeof localStorage === "undefined" ? null : localStorage.getItem(PALETTE_VARIANT_STORAGE_KEY);
    return isVariant(v) ? v : null;
  } catch {
    return null;
  }
}

/** The variant in use: the URL's, else the one chosen here, else the stored one, else the default. */
export function paletteVariant(): PaletteVariant {
  return fromUrl() ?? chosen ?? fromStorage() ?? DEFAULT_PALETTE_VARIANT;
}

/** Choose a variant (kept in the browser). */
export function setPaletteVariant(v: PaletteVariant): void {
  if (!isVariant(v)) return;
  chosen = v;
  try {
    if (typeof localStorage !== "undefined") localStorage.setItem(PALETTE_VARIANT_STORAGE_KEY, v);
  } catch {
    /* private mode: kept for this page */
  }
  for (const l of listeners) l();
}

export function subscribePaletteVariant(cb: () => void): () => void {
  listeners.add(cb);
  return () => listeners.delete(cb);
}

/** Forget the choice -- unit tests only. */
export function resetPaletteVariant(): void {
  chosen = null;
  try {
    if (typeof localStorage !== "undefined") localStorage.removeItem(PALETTE_VARIANT_STORAGE_KEY);
  } catch {
    /* ignore */
  }
  for (const l of listeners) l();
}
