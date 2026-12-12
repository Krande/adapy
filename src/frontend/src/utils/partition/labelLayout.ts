// Id labels and pane titles of the partition mode: PLAIN HTML over the view, placed in CSS pixels
// from where their anchor projects -- never sprites sized in the world, so they keep one size
// whatever the zoom, the selection or a fit does, on the WebGL and the WebGPU viewport alike.
// Pure: the projection is handed in (`ViewportApi.projectToScreen`).

/** Every label's font size, CSS px: constant by design. */
export const LABEL_FONT_PX = 11;
/** A pane title's font size, CSS px. */
export const TITLE_FONT_PX = 12;

export interface LabelItem {
  readonly text: string;
  /** World position of the anchor. */
  readonly world: readonly [number, number, number];
  readonly kind: "solid" | "face" | "edge" | "vertex" | "title";
}

export interface PlacedLabel {
  readonly text: string;
  readonly kind: LabelItem["kind"];
  /** CSS px from the view's top-left corner. */
  readonly x: number;
  readonly y: number;
  readonly fontPx: number;
}

export type Projector = (world: Float32Array, count: number, out: Float32Array) => { width: number; height: number };

/** Where each label goes on screen; labels behind the camera or off the view are left out. */
export function layoutLabels(items: readonly LabelItem[], project: Projector, max = 400): PlacedLabel[] {
  const n = Math.min(items.length, max);
  if (!n) return [];
  const world = new Float32Array(n * 3);
  for (let i = 0; i < n; i++) world.set(items[i].world, i * 3);
  const out = new Float32Array(n * 3);
  const { width, height } = project(world, n, out);
  const placed: PlacedLabel[] = [];
  for (let i = 0; i < n; i++) {
    const x = out[i * 3];
    const y = out[i * 3 + 1];
    const d = out[i * 3 + 2];
    if (!Number.isFinite(x) || !Number.isFinite(y) || !(d >= 0 && d <= 1)) continue;
    if (x < 0 || y < 0 || x > width || y > height) continue;
    placed.push({ text: items[i].text, kind: items[i].kind, x, y, fontPx: items[i].kind === "title" ? TITLE_FONT_PX : LABEL_FONT_PX });
  }
  return placed;
}

const BG: Record<LabelItem["kind"], string> = {
  solid: "rgba(14,116,144,0.92)",
  face: "rgba(67,56,202,0.92)",
  edge: "rgba(17,24,39,0.85)",
  vertex: "rgba(180,83,9,0.92)",
  title: "rgba(17,24,39,0.75)",
};

/** Draw `placed` into `layer` (an absolutely positioned, pointer-transparent div over the view).
 *  Reuses existing child DOM nodes across frames so orbiting with labels on avoids createElement /
 *  replaceChildren churn, and short-circuits when both `placed` and `layer` are empty. */
export function renderLabels(layer: HTMLElement, placed: readonly PlacedLabel[]): void {
  const n = placed.length;
  const existing = layer.children;
  if (n === 0) {
    if (existing.length > 0) layer.replaceChildren();
    return;
  }
  const doc = layer.ownerDocument;
  // Shrink excess pooled nodes from the end.
  while (existing.length > n) {
    existing[existing.length - 1].remove();
  }
  for (let i = 0; i < n; i++) {
    const l = placed[i];
    let d = existing[i] as HTMLElement | undefined;
    if (!d) {
      d = doc.createElement("div");
      Object.assign(d.style, {
        position: "absolute",
        padding: "0 4px",
        borderRadius: "3px",
        color: "#fff",
        whiteSpace: "nowrap",
        pointerEvents: "none",
      });
      layer.appendChild(d);
    }
    if (d.textContent !== l.text) d.textContent = l.text;
    if (d.dataset.partitionLabel !== l.kind) {
      d.dataset.partitionLabel = l.kind;
      d.style.transform = l.kind === "title" ? "translate(-50%, -100%)" : "translate(-50%, -50%)";
      d.style.background = BG[l.kind];
    }
    const fontSize = `${l.fontPx}px`;
    if (d.style.fontSize !== fontSize) {
      d.style.fontSize = fontSize;
      d.style.lineHeight = `${l.fontPx + 4}px`;
    }
    const left = `${l.x}px`;
    const top = `${l.y}px`;
    if (d.style.left !== left) d.style.left = left;
    if (d.style.top !== top) d.style.top = top;
  }
}
