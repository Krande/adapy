// What the partition pane's overlay draws (the toolbar's Show group): sweep arrows, seed ticks,
// B-rep edges, id labels and the cell-check colours; the mesh pane's element edges and unmeshed ghost. Each is a switch on the overlay (or the
// colouring), never a scene rebuild. Remembered per viewer in localStorage. Pure but for storage.

export interface ShowLayers {
  readonly arrows: boolean;
  readonly seeds: boolean;
  readonly edges: boolean;
  readonly labels: boolean;
  readonly checkColours: boolean;
  /** The mesh pane: element edges over the shaded elements. */
  readonly meshEdges: boolean;
  /** The mesh pane: the cells without elements as a faint ghost. */
  readonly unmeshed: boolean;
  /** The run's micro-features, bright on the partition pane. */
  readonly micro: boolean;
}

/** Sweep arrows are off by default (noisy); the rest on. */
export const SHOW_DEFAULTS: ShowLayers = { arrows: false, seeds: true, edges: true, labels: true, checkColours: false, meshEdges: true, unmeshed: true, micro: true };

export const SHOW_LABELS: Readonly<Record<keyof ShowLayers, string>> = {
  arrows: "Sweep arrows",
  seeds: "Seeds",
  edges: "Edges",
  labels: "Labels",
  checkColours: "Check",
  meshEdges: "Mesh edges",
  unmeshed: "Unmeshed",
  micro: "Micro-features",
};

const KEY = "ada.partition.show.v1";

export function loadShow(): ShowLayers {
  try {
    const raw = globalThis.localStorage?.getItem(KEY);
    if (!raw) return SHOW_DEFAULTS;
    const v = JSON.parse(raw) as Partial<Record<keyof ShowLayers, unknown>>;
    const pick = (k: keyof ShowLayers) => (typeof v[k] === "boolean" ? (v[k] as boolean) : SHOW_DEFAULTS[k]);
    return { arrows: pick("arrows"), seeds: pick("seeds"), edges: pick("edges"), labels: pick("labels"), checkColours: pick("checkColours"), meshEdges: pick("meshEdges"), unmeshed: pick("unmeshed"), micro: pick("micro") };
  } catch {
    return SHOW_DEFAULTS;
  }
}

export function saveShow(s: ShowLayers): void {
  try {
    globalThis.localStorage?.setItem(KEY, JSON.stringify(s));
  } catch {
    // (private window, blocked storage: the choice lasts this session only)
  }
}

/** The cells that get a sweep arrow: every swept cell when arrows are on; with them off, while the
 *  cell check colours the cells, only the selected cells that sweep. */
export function arrowCells(cells: Iterable<{ id: number; swept: boolean }>, opts: { arrows: boolean; checking: boolean; selected: ReadonlySet<number> }): number[] {
  const out: number[] = [];
  for (const c of cells) {
    if (!c.swept) continue;
    if (opts.arrows || (opts.checking && opts.selected.has(c.id))) out.push(c.id);
  }
  return out;
}
