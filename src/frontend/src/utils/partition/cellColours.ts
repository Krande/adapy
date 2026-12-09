// What colour a cell is drawn in, by the partition mode's colour choice: technique (Abaqus
// colours), plate, layers, sliver, or the diff against the previous feed run. Pure.

import type { TopoIndex } from "@/topo/model";
import { sourcesOf } from "@/topo/queries";

import type { CellOverride } from "./journal";
import { CHECK_COLORS, checkColour, type CellClass } from "./cellClassify";
import { DIFF_COLORS, type CellChange } from "./runDiff";
import { cellOutcome, type OutcomeContext } from "./cellOutcome";
import { TECHNIQUE_COLORS } from "./technique";

export type ColourChoice = "technique" | "check" | "source" | "layers" | "sliver" | "diff" | "contacts" | "crevices" | `algo:${string}`;

/** The trace modes' colours: cells the picked row touched, cells any row touched, the rest. */
export const TRACE_COLORS = { picked: "#22d3ee", touched: "#f59e0b", rest: "#5b6068" } as const;

const PALETTE = ["#5b8def", "#e07b39", "#4fb286", "#c05ec9", "#d6b43a", "#47b5c9", "#e05a6b", "#8c8c3e", "#7a6be0", "#5fa04e"];
const GREY = "#9aa0a6";

/** A stable colour per plate name. */
export function sourceColour(name: string | undefined): string {
  if (!name) return GREY;
  let h = 0;
  for (let i = 0; i < name.length; i++) h = (h * 31 + name.charCodeAt(i)) >>> 0;
  return PALETTE[h % PALETTE.length];
}

/** The effective technique of a cell after the journal. */
export function cellTechnique(index: TopoIndex, overrides: ReadonlyMap<number, CellOverride>, id: number): string | undefined {
  return overrides.get(id)?.technique ?? (index.cell(id)?.attrs.technique as string | undefined);
}

export interface CellColourInput {
  readonly index: TopoIndex;
  readonly choice: ColourChoice;
  readonly overrides: ReadonlyMap<number, CellOverride>;
  readonly fallback: string | undefined;
  readonly diff?: ReadonlyMap<number, CellChange> | null;
  /** Each cell's check (`cellClassify.ts`), for the "check" colouring. */
  readonly classes?: ReadonlyMap<number, CellClass> | null;
  /** Where each cell's technique comes from (cellOutcome.ts): the mesh, the partition or the draft
   *  check. Without it, the partition's verdict. */
  readonly outcome?: OutcomeContext | null;
  /** The trace modes (contacts, crevices, an algorithm): the cells their rows touched. */
  readonly highlight?: { readonly cells: ReadonlySet<number>; readonly picked: ReadonlySet<number> } | null;
}

export function cellColour(s: CellColourInput, id: number): string {
  const cell = s.index.cell(id);
  if (!cell) return GREY;
  if (s.choice === "contacts" || s.choice === "crevices" || s.choice.startsWith("algo:"))
    return s.highlight?.picked.has(id) ? TRACE_COLORS.picked : s.highlight?.cells.has(id) ? TRACE_COLORS.touched : TRACE_COLORS.rest;
  switch (s.choice) {
    case "source":
      return sourceColour(sourcesOf(cell.attrs)[0]);
    case "sliver":
      return cell.attrs.sliver === true ? "#e05a6b" : GREY;
    case "layers": {
      const n = s.overrides.get(id)?.nLayers ?? (cell.attrs.n_layers as number | null | undefined) ?? 0;
      return n > 0 ? PALETTE[Math.min(n, PALETTE.length - 1)] : GREY;
    }
    case "check": {
      const k = s.classes?.get(id);
      return k ? CHECK_COLORS[checkColour(k)] : GREY;
    }
    case "diff":
      return DIFF_COLORS[s.diff?.get(id) ?? "same"];
    default:
      return TECHNIQUE_COLORS[cellOutcome(s.index, s.overrides, s.fallback, s.outcome, id).display];
  }
}

/** Cells grouped by their colour: one call per colour paints them. */
export function cellsByColour(s: CellColourInput, cells: Iterable<number>): Map<string, number[]> {
  const out = new Map<string, number[]>();
  for (const id of cells) {
    const c = cellColour(s, id);
    (out.get(c) ?? out.set(c, []).get(c)!).push(id);
  }
  return out;
}
