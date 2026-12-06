// The widths of the partition mode's pane windows: fractions that sum to 1, changed by dragging the
// splitter between two windows, reset by a double click, and kept per user in this browser
// (localStorage, best effort: a storage that throws keeps the defaults). Pure but for load / save.

export const PANE_SIZES_KEY = "ada.partition.paneSizes.v1";
/** No window narrower than this fraction while dragging. */
export const MIN_PANE = 0.08;

export function equalSizes(n: number): number[] {
  return n > 0 ? Array.from({ length: n }, () => 1 / n) : [];
}

/** Sizes with splitter `i` (between window i and i+1) moved by `delta` (a fraction of the whole). */
export function dragSplitter(sizes: readonly number[], i: number, delta: number, min = MIN_PANE): number[] {
  const out = [...sizes];
  if (i < 0 || i + 1 >= out.length) return out;
  const pair = out[i] + out[i + 1];
  const left = Math.min(pair - min, Math.max(min, out[i] + delta));
  out[i] = left;
  out[i + 1] = pair - left;
  return out;
}

/** `sizes` made valid for `n` windows: the right count, positive, summing to 1; else equal. */
export function normaliseSizes(sizes: unknown, n: number): number[] {
  if (!Array.isArray(sizes) || sizes.length !== n || !sizes.every((s) => typeof s === "number" && s > 0 && Number.isFinite(s))) return equalSizes(n);
  const sum = (sizes as number[]).reduce((a, b) => a + b, 0);
  return (sizes as number[]).map((s) => s / sum);
}

export interface PaneLayoutPrefs {
  /** By the set of windows shown ("input,partition,mesh"): their fractions. */
  readonly sizes: Record<string, number[]>;
  /** The window shown alone, or null. */
  readonly maximised: string | null;
}

export function loadPaneLayout(storage: Pick<Storage, "getItem"> | null = safeStorage()): PaneLayoutPrefs {
  try {
    const raw = storage?.getItem(PANE_SIZES_KEY);
    const v = raw ? (JSON.parse(raw) as Partial<PaneLayoutPrefs>) : {};
    return { sizes: v.sizes && typeof v.sizes === "object" ? v.sizes : {}, maximised: typeof v.maximised === "string" ? v.maximised : null };
  } catch {
    return { sizes: {}, maximised: null };
  }
}

export function savePaneLayout(prefs: PaneLayoutPrefs, storage: Pick<Storage, "setItem"> | null = safeStorage()): void {
  try {
    storage?.setItem(PANE_SIZES_KEY, JSON.stringify(prefs));
  } catch {
    // a private window or a full store: the layout is not kept, nothing else changes
  }
}

function safeStorage(): Storage | null {
  try {
    return typeof localStorage === "undefined" ? null : localStorage;
  } catch {
    return null;
  }
}
