/**
 * Cellbuilder DUPLICATE slice.
 *
 * Owns: Shift+D -- copy the current selection in place (cells, loft members as a whole, a
 * plugin's refs through its own `duplicate` verb), select the copies and arm the move gizmo so a
 * drag places them; one undo step for the whole thing, even a bare keypress with nothing to drag
 * yet. And the Duplicate panel's draft: when a selected space has equipment, openings or a plugin's
 * rows that are not selected themselves, `startDuplicate` opens the panel to ask which kinds come
 * along. Opening, editing and cancelling the draft is no model change.
 *
 * `duplicateSelection` and the panel's `applyDuplicate` are the same copy (`copySelection`), with and
 * without what belongs to the selected spaces.
 */

import {builderDuplicateRiders} from "@/plugins/builderDuplicateRiders";
import {structureNameToGroup} from "@/utils/cellbuilder/groups";
import {nextFreeName} from "@/utils/cellbuilder/names";
import {equipmentRiders, openingRiders} from "@/utils/cellbuilder/spaceRiders";
import {
  applyRider,
  copyLoftMember,
  nameStem,
  ownsLoftStructure,
  retargetSpaceName,
  riderCount,
  spaceStructure,
  toggleRider,
  type CopyRiderKind,
  type LoftState,
} from "./copyRiders";
import {followRefs, pairSpaceCopies} from "./refCopies";
import {builderRefId, builderRefProvider, type BuilderRef} from "./refsSlice";
import {nextId} from "./shared";
import type {CellBuilderSlice, CellBuilderState} from "./state";
import type {BuilderCell} from "./types";

const TAG = "builder duplicate";

export interface DuplicateDraft {
  /** Rider kinds the user has UNticked in the panel: the builtin "equipments"/"openings" ids, or a
   * registered plugin rider's own id. Absent while every present kind is ticked. */
  disabledRiders?: string[];
}

export interface DuplicateSlice {
  /** Non-null while the Duplicate panel is open. Never part of the undo history. */
  duplicateDraft: DuplicateDraft | null;
  /** Duplicate the current selection, asking first when there is something to ask: opens the panel
   * and returns "panel" when a selected space has something that is not selected itself, else copies
   * at once and returns what `duplicateSelection` does. */
  startDuplicate: () => string[] | "panel" | null;
  /** Tick/untick one rider kind ("equipments", "openings", or a plugin rider's id) in the open
   * draft. No-op when the panel is not open. */
  setDuplicateRiderEnabled: (id: string, enabled: boolean) => void;
  /** Close the panel without copying anything. */
  cancelDuplicate: () => void;
  /** The rider kinds the selected spaces have, each with how much of it would come along: the
   * builtin "Equipments"/"Openings" (what is not selected itself, each once) and every registered
   * plugin rider with a count. Empty when the panel is not open. */
  duplicateRiderKinds: () => CopyRiderKind[];
  /** Copy the selection and every ticked kind of what belongs to its spaces, and close the panel.
   * Selects, arms and returns as `duplicateSelection` does; null when the panel is not open. */
  applyDuplicate: () => string[] | null;
  /** Copy the current selection (selectedCellIds/selectedRefIds, or the lone primary pick when
   * neither multi-select set is populated) in place, select the copies and arm the translate
   * gizmo on them. Just the selection: what else belongs to a selected space stays behind. A copied
   * equipment or opening whose space is copied too belongs to that copy. Returns the copies' store
   * keys (cell ids / "owner:key" ref ids) in no particular order, or null when there was nothing to
   * duplicate. */
  duplicateSelection: () => string[] | null;
}

function selectedCellIdsOf(s: CellBuilderState): string[] {
  if (s.selectedCellIds.length) return s.selectedCellIds;
  return s.selection?.cellId ? [s.selection.cellId] : [];
}

function selectedRefIdsOf(s: CellBuilderState): string[] {
  if (s.selectedRefIds.length) return s.selectedRefIds;
  return s.selection?.kind === "ref" ? [s.selection.refId] : [];
}

/** The copied spaces of ONE structure: original name -> copy's name. A space's name is unique within
 * its structure only, so the names of several structures are kept apart. */
interface CopiedSpaces {
  /** The structure's STRUCTURE_NAME, or null for spaces in none. */
  structure: string | null;
  names: Map<string, string>;
}

/** The copied spaces an item of `structure` can belong to; one that names no structure (undefined)
 * can belong to any, the first that has `space`. */
function namesFor(spaces: readonly CopiedSpaces[], structure: string | undefined, space: unknown): ReadonlyMap<string, string> | undefined {
  if (typeof space !== "string") return undefined;
  return spaces.find((c) => (structure === undefined || c.structure === structure) && c.names.has(space))?.names;
}

/** The structure an equipment or opening names itself, when the model has it. */
function ownStructure(s: CellBuilderState, item: BuilderCell): string | undefined {
  const own = structureNameToGroup(item.params ?? {});
  return own !== undefined && s.groups.some((g) => g.name === own) ? own : undefined;
}

/** The equipment and openings of `spaces` that are not in `selected`, each once however many of the
 * spaces could claim it. */
function unselectedRiders(s: CellBuilderState, spaces: readonly BuilderCell[], selected: ReadonlySet<string>): {equipments: string[]; openings: string[]} {
  const equipments = new Set<string>();
  const openings = new Set<string>();
  for (const space of spaces) {
    for (const id of equipmentRiders(s, space)) if (!selected.has(id)) equipments.add(id);
    for (const id of openingRiders(s, space).keys()) {
      if (selected.has(id)) continue;
      // Another structure may have a space of the same name, or one at the same local coordinates.
      const own = ownStructure(s, s.cells[id]);
      if (own === undefined || own === space.group) openings.add(id);
    }
  }
  return {equipments: [...equipments], openings: [...openings]};
}

interface CellCopies extends LoftState {
  /** The copies' ids: of the selection in its order, then of what came along. */
  newIds: string[];
  /** The copy of the last selected cell, the new primary pick. */
  primary: string | null;
  spaces: CopiedSpaces[];
}

/** The builder's cells with a copy of each of `cellIds`, and of the rider kinds in `carry` for the
 * spaces among them. Pure but for the new ids. The selection is copied first, so what a space's copy
 * is called does not depend on `carry`. */
function copyCells(s: CellBuilderState, cellIds: readonly string[], carry: {equipments: boolean; openings: boolean}): CellCopies {
  let next: LoftState = {cells: s.cells, loftMembers: s.loftMembers, groups: s.groups};
  const newIds: string[] = [];
  const boxCopies: {source: BuilderCell; id: string}[] = [];
  const spaces: CopiedSpaces[] = [];

  const copyBox = (source: BuilderCell): void => {
    const id = nextId();
    const name = nextFreeName(nameStem(source.name), next.cells);
    next = {...next, cells: {...next.cells, [id]: {...source, id, name}}};
    newIds.push(id);
    boxCopies.push({source, id});
    if (source.kind !== "cell") return;
    const structure = spaceStructure(source);
    let group = spaces.find((c) => c.structure === structure);
    if (!group) spaces.push((group = {structure, names: new Map()}));
    group.names.set(source.name, name);
  };

  // A loft member is copied WHOLE (every bay) the first time any one of its selected bays
  // is reached; later bays of the same member are skipped (already copied).
  const copiedMembers = new Set<string>();
  const ownLoftStructure = ownsLoftStructure(s);
  const selected = [...new Set(cellIds)].map((id) => s.cells[id]).filter((c): c is BuilderCell => !!c);
  for (const cell of selected) {
    if (cell.kind !== "loft" || !cell.loft) {
      copyBox(cell);
      continue;
    }
    const memberName = cell.loft.member;
    if (copiedMembers.has(memberName)) continue;
    copiedMembers.add(memberName);
    const member = next.loftMembers.find((m) => m.NAME === memberName);
    if (!member) continue;
    const {bandIds, ...copied} = copyLoftMember(next, member, ownLoftStructure);
    next = copied;
    newIds.push(...bandIds);
  }
  const primary = newIds.length ? newIds[newIds.length - 1] : null;

  if (carry.equipments || carry.openings) {
    const riders = unselectedRiders(s, selected.filter((c) => c.kind === "cell"), new Set(cellIds));
    if (carry.equipments) for (const id of riders.equipments) copyBox(s.cells[id]);
    if (carry.openings) for (const id of riders.openings) copyBox(s.cells[id]);
  }

  // What was copied with its space belongs to that space's copy, not to the original.
  if (spaces.length) {
    const cells = {...next.cells};
    for (const {source, id} of boxCopies) {
      if (source.kind === "cell") continue;
      const names = namesFor(spaces, ownStructure(s, source), source.params?.SPACE_NAME);
      if (names) cells[id] = retargetSpaceName(cells[id], names);
    }
    next = {...next, cells};
  }
  return {...next, newIds, primary, spaces};
}

/** What the selected spaces have that could come along, `disabled` marking the unticked kinds. */
function riderKinds(s: CellBuilderState, disabled: ReadonlySet<string>): CopyRiderKind[] {
  const cellIds = selectedCellIdsOf(s);
  const spaces = cellIds.map((id) => s.cells[id]).filter((c) => c?.kind === "cell");
  if (!spaces.length) return [];
  const kinds: CopyRiderKind[] = [];
  const add = (id: string, label: string, count: number) => {
    if (count > 0) kinds.push({id, label, count, enabled: !disabled.has(id)});
  };
  const builtin = unselectedRiders(s, spaces, new Set(cellIds));
  add("equipments", "Equipments", builtin.equipments.length);
  add("openings", "Openings", builtin.openings.length);
  const plugins = builderDuplicateRiders();
  if (plugins.length) {
    // The names the copies would get, from the copy itself.
    const copied = copyCells(s, cellIds, {equipments: false, openings: false}).spaces;
    for (const rider of plugins) {
      const count = copied.reduce(
        (sum, {structure, names}) => sum + riderCount(TAG, rider, {spaceNameMap: names, structure, docExtras: s.docExtras}),
        0,
      );
      add(rider.id, rider.label, count);
    }
  }
  return kinds;
}

export const createDuplicateSlice: CellBuilderSlice<DuplicateSlice> = (set, get) => {
  const refsOf = (owner: string): BuilderRef[] => Object.values(get().refs).filter((r) => r.owner === owner);

  /** Copy the selected refs `ids`, given the refs as they were before anything was copied. A row that
   * already has its copy, made by a plugin's rider for its copied space, is not copied again. Returns
   * the ids of the copies of the selected refs. */
  const copyRefs = (ids: readonly string[], refsBefore: Readonly<Record<string, BuilderRef>>, spaces: readonly CopiedSpaces[]): string[] => {
    const byOwner = new Map<string, BuilderRef[]>();
    for (const id of new Set(ids)) {
      const ref = refsBefore[id];
      if (!ref) continue;
      const list = byOwner.get(ref.owner);
      if (list) list.push(ref);
      else byOwner.set(ref.owner, [ref]);
    }
    const copySpace = (ref: BuilderRef): {structure: string | null; name: string} | null => {
      const structure = ref.structure === undefined || ref.structure === "*" ? undefined : ref.structure;
      for (const c of spaces) {
        const name = structure === undefined || c.structure === structure ? c.names.get(ref.space ?? "") : undefined;
        if (name !== undefined) return {structure: c.structure, name};
      }
      return null;
    };

    const out: string[] = [];
    for (const [owner, selected] of byOwner) {
      const before = Object.values(refsBefore).filter((r) => r.owner === owner);
      let current = refsOf(owner);
      const {now, added} = followRefs(before, current);

      // The rows that came along with their space.
      const made = new Map<string, BuilderRef>();
      const onSpace = new Map<string, BuilderRef[]>();
      for (const ref of before) {
        const copy = copySpace(ref);
        if (copy) onSpace.set(copy.name, [...(onSpace.get(copy.name) ?? []), ref]);
      }
      for (const [name, on] of onSpace) {
        for (const [id, copy] of pairSpaceCopies(on, added.filter((r) => r.space === name))) made.set(id, copy);
      }
      let copies = selected.flatMap((r) => made.get(r.id)?.id ?? []);

      const provider = builderRefProvider({owner});
      if (provider?.duplicate) {
        // One call for the owner's whole batch, not one call per ref: a provider whose rows are keyed
        // by position inserts each copy after its source, so several calls would shift the keys from
        // under each other. Two copied spaces of one name, in different structures, do not fit in one
        // name map: only then is there a call per structure.
        const names = new Map<string, string>();
        let clash = false;
        for (const c of spaces) {
          for (const [from, to] of c.names) {
            if (names.has(from)) clash = true;
            else names.set(from, to);
          }
        }
        const batches = new Map<string | null, {refs: BuilderRef[]; names: ReadonlyMap<string, string>}>();
        for (const ref of selected) {
          if (made.has(ref.id)) continue;
          const row = now.get(ref.id);
          if (!row) {
            console.warn(`[${TAG}] "${owner}": lost track of "${ref.name}" -- not duplicated`);
            continue;
          }
          const structure = clash ? (copySpace(ref)?.structure ?? null) : null;
          const batch = batches.get(structure);
          if (batch) batch.refs.push(row);
          else batches.set(structure, {refs: [row], names: (clash && spaces.find((c) => c.structure === structure)?.names) || names});
        }
        const pending = [...batches.values()];
        while (pending.length) {
          const batch = pending.shift()!;
          let keys: string[] = [];
          try {
            keys = (spaces.length ? provider.duplicate(batch.refs, {spaceNameMap: batch.names}) : provider.duplicate(batch.refs)) ?? [];
          } catch (err) {
            console.warn(`[${TAG}] "${owner}" duplicate() threw -- its rows were not copied`, err);
          }
          get().refreshRefs();
          // The copies just made can have moved the keys of those from before, and of what is left to copy.
          const after = refsOf(owner);
          const moved = followRefs(current, after).now;
          copies = copies.map((id) => moved.get(id)?.id ?? id);
          for (const p of pending) p.refs = p.refs.map((r) => moved.get(r.id) ?? r);
          current = after;
          copies.push(...keys.map((key) => builderRefId(owner, key)));
        }
      }
      out.push(...copies);
    }
    return out;
  };

  /** Copy the selection, and what belongs to its spaces but for the kinds in `leaveOut`; null copies
   * just the selection. */
  const copySelection = (leaveOut: ReadonlySet<string> | null): string[] | null => {
    const s0 = get();
    const cellIds = selectedCellIdsOf(s0);
    const refIds = selectedRefIdsOf(s0);

    // A bare keypress with nothing ACTUALLY copyable (every cell id stale, and no selected
    // ref's own provider offers `duplicate`) must not open a transaction at all -- else it
    // adds an empty undo step and clears redo for nothing.
    const hasCell = cellIds.some((id) => s0.cells[id]);
    const hasRefDuplicate = refIds.some((id) => {
      const ref = s0.refs[id];
      return !!ref && !!builderRefProvider({owner: ref.owner})?.duplicate;
    });
    if (!hasCell && !hasRefDuplicate) return null;

    get().beginTransaction();
    try {
      const {newIds: newCellIds, primary, spaces, ...copied} = copyCells(s0, cellIds, {
        equipments: !!leaveOut && !leaveOut.has("equipments"),
        openings: !!leaveOut && !leaveOut.has("openings"),
      });
      if (newCellIds.length) set({...copied, dirty: true});

      // The plugins' riders before the selected refs: what a rider copied need not be copied again.
      if (leaveOut && spaces.length) {
        let docExtras: Readonly<Record<string, unknown>> = get().docExtras;
        for (const rider of builderDuplicateRiders()) {
          if (leaveOut.has(rider.id)) continue;
          for (const {structure, names} of spaces) {
            docExtras = applyRider(TAG, rider, {spaceNameMap: names, structure, docExtras});
          }
        }
        if (docExtras !== get().docExtras) set({docExtras, dirty: true});
      }
      const newRefIds = refIds.length ? copyRefs(refIds, s0.refs, spaces) : [];

      const newIds = [...newCellIds, ...newRefIds];
      if (!newIds.length) return null;
      set({
        selection: primary ? {kind: "cell", cellId: primary} : {kind: "ref", refId: newRefIds[newRefIds.length - 1]},
        selectedCellIds: newCellIds,
        selectedRefIds: newRefIds,
        // Armed so the user places the copies with a drag; Esc leaves them where they landed
        // (in place, on top of the originals).
        gizmoMode: "translate",
        gizmoAxisLock: null,
        // The copy sits exactly on top of its original, so the "carry contained equipment"
        // rider rule must only ever pick up equipment that is ITSELF a copy -- never the
        // original's, which would otherwise also test as "inside" the copy's box and ride away
        // with it, leaving the original empty. Cleared once the selection moves on, or the
        // placing drag ends (cellGizmo.ts).
        placingCopyIds: newCellIds,
      });
      return newIds;
    } finally {
      get().endTransaction();
    }
  };

  return {
    duplicateDraft: null,
    startDuplicate: () => {
      const s = get();
      if (!riderKinds(s, new Set()).length) return s.duplicateSelection();
      // Asked again while it is open: the choices made so far stay. One copy panel at a time.
      set({duplicateDraft: s.duplicateDraft ?? {}, mirrorDraft: null});
      return "panel";
    },
    setDuplicateRiderEnabled: (id, enabled) =>
      set((s) => {
        if (!s.duplicateDraft) return {};
        const disabledRiders = toggleRider(s.duplicateDraft.disabledRiders, id, enabled);
        return {duplicateDraft: disabledRiders ? {disabledRiders} : {}};
      }),
    cancelDuplicate: () => {
      if (get().duplicateDraft) set({duplicateDraft: null});
    },
    duplicateRiderKinds: () => {
      const s = get();
      return s.duplicateDraft ? riderKinds(s, new Set(s.duplicateDraft.disabledRiders ?? [])) : [];
    },
    applyDuplicate: () => {
      const draft = get().duplicateDraft;
      if (!draft) return null;
      set({duplicateDraft: null});
      return copySelection(new Set(draft.disabledRiders ?? []));
    },
    duplicateSelection: () => copySelection(null),
  };
};
