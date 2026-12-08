/**
 * Cellbuilder UNDO/REDO slice.
 *
 * Owns: the past/future snapshot stacks, the transaction depth that coalesces a
 * burst of edits (a drag) into one step, and the `withHistory` wrapper every
 * model-mutating slice wraps its updater in. A snapshot is just the current
 * references of the undoable maps, so pushing one is cheap.
 */

import {isSequenceModel} from "@/state/animation/sequenceModel";
import {pushSnapshot, redoStep, undoStep} from "@/utils/cellbuilder/history";
import type {BuilderCell, BuilderSelection, ModelSnapshot} from "./types";
import type {CellBuilderSet, CellBuilderSlice, CellBuilderState} from "./state";

/** How many model snapshots the undo stack keeps. */
export const HISTORY_LIMIT = 100;

export function snapshot(s: CellBuilderState): ModelSnapshot {
  return {
    cells: s.cells,
    loftMembers: s.loftMembers,
    systems: s.systems,
    blueprintOptions: s.blueprintOptions,
    equipmentCad: s.equipmentCad,
    designRules: s.designRules,
    groups: s.groups,
    docExtras: s.docExtras,
  };
}

/** After an undo/redo restores a snapshot, drop a selection pointing at a cell
 * that no longer exists. A ref selection is kept here: the refs are projected again
 * from the restored doc, and that projection drops a pick of a ref that went (refsSlice). */
export function pruneSelection(
  sel: BuilderSelection | null,
  cells: Record<string, BuilderCell>,
): BuilderSelection | null {
  if (sel?.kind === "ref") return sel;
  return sel && cells[sel.cellId] ? sel : null;
}

/** Wrap a model-mutating updater so it pushes the pre-change snapshot onto the
 * undo stack. Each slice binds one of these to its own `set`. */
export function makeWithHistory(set: CellBuilderSet) {
  // A transaction owns the snapshot for its whole burst of edits, so a
  // mutation inside one adds no entry of its own.
  const withHistory = (
    updater: (s: CellBuilderState) => Partial<CellBuilderState>,
  ) =>
    set((s) => {
      // A sequence's replayed model takes no edits (state/animation/sequenceModel.ts).
      if (isSequenceModel(s.active as {modelId: string} | null)) return {};
      const partial = updater(s);
      // No-op updater (e.g. target cell gone) -> no state change, no history.
      if (!partial || Object.keys(partial).length === 0) return {};
      if (s.txDepth > 0) return partial;
      return { ...partial, ...pushSnapshot(s, snapshot(s), HISTORY_LIMIT), historyToken: s.historyToken + 1 };
    });

  return withHistory;
}

export interface HistorySlice {
  /** Undo/redo history over the model state (cells/systems/blueprintOptions). */
  past: ModelSnapshot[];
  future: ModelSnapshot[];
  /** >0 while a coalesced edit (e.g. a face drag) is in progress — mutations
   * within don't push their own history entry. */
  txDepth: number;
  /** Bumped on every ACTUAL change to the past/future stacks — a real push (withHistory,
   *  beginTransaction's own) or a real undo/redo step, never a no-op. An identity for "the
   *  history entry I just pushed", for a caller that must tell whether anything else touched
   *  the stack since (`cellsSlice.removeCell`/`blueprintsSlice.removeGroup`'s cascade-delete
   *  toast): `past.length` alone cannot, because it can come back to the SAME number after a
   *  different change -- HISTORY_LIMIT capping it at a ceiling both before and after, or an
   *  unrelated undo followed by a new edit landing back on the depth it undid from. */
  historyToken: number;
  /** Restore the previous / next model snapshot. */
  undo: () => void;
  redo: () => void;
  /** Coalesce a burst of mutations (e.g. a face drag) into one undo step. */
  beginTransaction: () => void;
  endTransaction: () => void;
}

export const createHistorySlice: CellBuilderSlice<HistorySlice> = (set) => {
  return {
    past: [],
    future: [],
    txDepth: 0,
    historyToken: 0,
    // The user's own undo stack stays theirs while a sequence replays: given back with their model.
    undo: () =>
      set((s) => {
        if (isSequenceModel(s.active as {modelId: string} | null)) return {};
        const step = undoStep(s, snapshot(s), HISTORY_LIMIT);
        if (!step) return {};
        return {
          ...step.restored,
          ...step.stacks,
          historyToken: s.historyToken + 1,
          // `open` and `commit` reset `past: []`, so an empty past means we're
          // back at the last save-point — i.e. no uncommitted changes. Undoing
          // all the way therefore clears dirty (Compile/Commit disable again),
          // instead of leaving the model perpetually dirty.
          dirty: step.stacks.past.length > 0,
          selection: pruneSelection(s.selection, step.restored.cells),
          selectedCellIds: s.selectedCellIds.filter(
            (id) => step.restored.cells[id],
          ),
        };
      }),
    redo: () =>
      set((s) => {
        if (isSequenceModel(s.active as {modelId: string} | null)) return {};
        const step = redoStep(s, snapshot(s), HISTORY_LIMIT);
        if (!step) return {};
        return {
          ...step.restored,
          ...step.stacks,
          historyToken: s.historyToken + 1,
          dirty: step.stacks.past.length > 0,
          selection: pruneSelection(s.selection, step.restored.cells),
          selectedCellIds: s.selectedCellIds.filter(
            (id) => step.restored.cells[id],
          ),
        };
      }),
    beginTransaction: () =>
      set((s) => {
        // capture the pre-burst snapshot once, at the outermost begin
        if (s.txDepth === 0)
          return { txDepth: 1, ...pushSnapshot(s, snapshot(s), HISTORY_LIMIT), historyToken: s.historyToken + 1 };
        return { txDepth: s.txDepth + 1 };
      }),
    endTransaction: () => set((s) => ({ txDepth: Math.max(0, s.txDepth - 1) })),

  };
};
