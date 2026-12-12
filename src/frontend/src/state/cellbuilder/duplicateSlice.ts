/**
 * Cellbuilder DUPLICATE slice.
 *
 * Owns: Shift+D and the Duplicate panel -- copy the current selection in place (cells, loft
 * members as a whole, a plugin's refs through its own `duplicate` verb), retargeting `SPACE_NAME`
 * on copied openings/equipments/refs whenever their parent space was duplicated in the same batch,
 * select the copies and arm the move gizmo so a drag places them; one undo step for the whole
 * thing.
 *
 * When ONLY space(s) are selected and those space(s) carry riders (equipments, openings, or
 * registered plugin riders such as modifications/supports/loads), `startDuplicate()` /
 * `openDuplicate()` opens the Mirror-like Duplicate panel with "Also copy" checkboxes so the user
 * can tick on/off what to duplicate alongside the space. Otherwise `startDuplicate()` runs
 * `duplicateSelection()` immediately.
 */

import {nextFreeName} from "@/utils/cellbuilder/names";
import {groupToStructureName} from "@/utils/cellbuilder/groups";
import {equipmentRiders, openingRiders} from "@/utils/cellbuilder/spaceRiders";
import {builderDuplicateRiders, type BuilderDuplicateRiderContext} from "@/plugins/builderDuplicateRiders";
import {engineLoftProfile} from "./loftProfile";
import {builderRefId, builderRefProvider, type BuilderRef} from "./refsSlice";
import {regenLoftMemberCells} from "./loftCells";
import {nextId} from "./shared";
import type {BuilderCell} from "./types";
import type {CellBuilderSlice, CellBuilderState} from "./state";

export interface DuplicateDraft {
  /** Rider kinds the user has UNticked in the Duplicate panel: builtin "equipments"/"openings",
   *  or a registered plugin duplicate rider's id. Absent while every present kind is ticked. */
  disabledRiders?: string[];
}

export interface DuplicateRiderKind {
  /** "equipments" | "openings" | a registered plugin duplicate rider's id. */
  id: string;
  label: string;
  count: number;
  enabled: boolean;
}

export interface DuplicateSlice {
  /** Non-null while the Duplicate panel ("Also copy") is open. UI-only, never in undo history. */
  duplicateDraft: DuplicateDraft | null;
  /** Open the Duplicate panel when ONLY space(s) are selected and at least one rider kind is
   *  present on them. False (no-op) otherwise. */
  openDuplicate: () => boolean;
  /** Open the Duplicate panel when space-only with riders, else duplicate immediately in place.
   *  Returns `"panel"` if the panel opened, the copied ids if duplicated immediately, or `null`
   *  when nothing was copyable. */
  startDuplicate: () => string[] | "panel" | null;
  /** Tick/untick one rider kind in the open Duplicate panel. No-op when closed. */
  setDuplicateRiderEnabled: (id: string, enabled: boolean) => void;
  /** Close the Duplicate panel without applying anything. */
  cancelDuplicate: () => void;
  /** Rider kinds present for the open Duplicate panel's selected space(s) (count > 0). Empty
   *  when closed or no riders exist. */
  duplicateRiderKinds: () => DuplicateRiderKind[];
  /** Apply the open Duplicate panel: copy the selected space(s) plus every ticked rider kind,
   *  retarget SPACE_NAME, select the copies, arm the move gizmo, and close the panel. One undo
   *  step. */
  applyDuplicate: () => string[] | null;
  /** Copy the current selection (selectedCellIds/selectedRefIds, or the lone primary pick when
   * neither multi-select set is populated) in place, retargeting SPACE_NAME on copied cells and
   * passing spaceNameMap to ref providers, select the copies and arm the translate gizmo on them.
   * Returns the copies' store keys (cell ids / "owner:key" ref ids), or null when nothing copied. */
  duplicateSelection: () => string[] | null;
}

/** `name` without a trailing `_NN` -- the stem `nextFreeName` numbers again for the copy. */
function nameStem(name: string): string {
  const m = /^(.*)_\d+$/.exec(name);
  return m ? m[1] : name;
}

function selectedCellIdsOf(s: Pick<CellBuilderState, "selectedCellIds" | "selection">): string[] {
  return s.selectedCellIds.length
    ? s.selectedCellIds
    : s.selection?.cellId
      ? [s.selection.cellId]
      : [];
}

function selectedRefIdsOf(s: Pick<CellBuilderState, "selectedRefIds" | "selection">): string[] {
  return s.selectedRefIds.length
    ? s.selectedRefIds
    : s.selection?.kind === "ref"
      ? [s.selection.refId]
      : [];
}

/** Selected cells when the selection is strictly space(s) only (no refs, no non-space cells). */
function selectedSpacesOnly(s: Pick<CellBuilderState, "selectedCellIds" | "selectedRefIds" | "selection" | "cells">): BuilderCell[] {
  if (selectedRefIdsOf(s).length) return [];
  const ids = selectedCellIdsOf(s);
  if (!ids.length) return [];
  const out: BuilderCell[] = [];
  for (const id of ids) {
    const c = s.cells[id];
    if (!c || c.kind !== "cell") return [];
    out.push(c);
  }
  return out;
}

/** Predicted post-duplicate name map for `spaces` (same nextFreeName order as applyDuplicate). */
function predictedSpaceNameMap(spaces: readonly BuilderCell[], cells: Readonly<Record<string, BuilderCell>>): Map<string, string> {
  const map = new Map<string, string>();
  let probe: Record<string, {name: string}> = cells;
  let n = 0;
  for (const c of spaces) {
    const name = nextFreeName(nameStem(c.name), probe);
    map.set(c.name, name);
    probe = {...probe, [`__dup_probe_${n++}`]: {name}};
  }
  return map;
}

function selectionStructure(spaces: readonly BuilderCell[]): string | null {
  const group = spaces.find((c) => c.kind === "cell")?.group;
  return groupToStructureName(group) ?? null;
}

function riderContext(
  docExtras: Readonly<Record<string, unknown>>,
  spaceNameMap: ReadonlyMap<string, string>,
  spaces: readonly BuilderCell[],
): BuilderDuplicateRiderContext {
  return {
    spaceNameMap,
    structure: selectionStructure(spaces),
    docExtras,
  };
}

function riderKindsForSpaces(
  s: CellBuilderState,
  spaces: readonly BuilderCell[],
  disabled: ReadonlySet<string>,
): DuplicateRiderKind[] {
  if (!spaces.length) return [];
  const kinds: DuplicateRiderKind[] = [];
  const equipIds = new Set<string>();
  const openIds = new Set<string>();
  for (const space of spaces) {
    for (const id of equipmentRiders(s, space)) equipIds.add(id);
    for (const id of openingRiders(s, space).keys()) openIds.add(id);
  }
  if (equipIds.size > 0) {
    kinds.push({id: "equipments", label: "Equipments", count: equipIds.size, enabled: !disabled.has("equipments")});
  }
  if (openIds.size > 0) {
    kinds.push({id: "openings", label: "Openings", count: openIds.size, enabled: !disabled.has("openings")});
  }

  const plugins = builderDuplicateRiders();
  if (plugins.length) {
    const spaceNameMap = predictedSpaceNameMap(spaces, s.cells);
    const ctx = riderContext(s.docExtras, spaceNameMap, spaces);
    for (const rider of plugins) {
      let count = 0;
      try {
        count = rider.count(ctx);
      } catch (err) {
        console.warn(`[builder duplicate] rider "${rider.id}" count() threw -- treated as 0`, err);
      }
      if (count > 0) kinds.push({id: rider.id, label: rider.label, count, enabled: !disabled.has(rider.id)});
    }
  }
  return kinds;
}

/** Retarget `params.SPACE_NAME` on every copied cell whose original space was also copied. */
function retargetSpaceNames(
  cells: Record<string, BuilderCell>,
  newCellIds: Iterable<string>,
  spaceNameMap: ReadonlyMap<string, string>,
): Record<string, BuilderCell> {
  if (!spaceNameMap.size) return cells;
  let out = cells;
  for (const newId of newCellIds) {
    const copy = out[newId];
    const named = copy?.params?.SPACE_NAME;
    if (typeof named === "string" && spaceNameMap.has(named)) {
      out = {...out, [newId]: {...copy, params: {...copy.params, SPACE_NAME: spaceNameMap.get(named)}}};
    }
  }
  return out;
}

export const createDuplicateSlice: CellBuilderSlice<DuplicateSlice> = (set, get) => {
  return {
    duplicateDraft: null,
    openDuplicate: () => {
      const s0 = get();
      const spaces = selectedSpacesOnly(s0);
      if (!spaces.length) return false;
      if (!riderKindsForSpaces(s0, spaces, new Set()).length) return false;
      set({duplicateDraft: {}});
      return true;
    },
    startDuplicate: () => {
      if (get().openDuplicate()) return "panel";
      return get().duplicateSelection();
    },
    setDuplicateRiderEnabled: (id, enabled) =>
      set((s) => {
        if (!s.duplicateDraft) return {};
        const disabled = new Set(s.duplicateDraft.disabledRiders ?? []);
        if (enabled) disabled.delete(id);
        else disabled.add(id);
        const next: DuplicateDraft = {};
        if (disabled.size) next.disabledRiders = [...disabled];
        return {duplicateDraft: next};
      }),
    cancelDuplicate: () => set({duplicateDraft: null}),
    duplicateRiderKinds: () => {
      const s = get();
      if (!s.duplicateDraft) return [];
      const spaces = selectedSpacesOnly(s);
      if (!spaces.length) return [];
      return riderKindsForSpaces(s, spaces, new Set(s.duplicateDraft.disabledRiders ?? []));
    },
    applyDuplicate: () => {
      const s0 = get();
      const draft = s0.duplicateDraft;
      const spaces = selectedSpacesOnly(s0);
      if (!draft || !spaces.length) {
        set({duplicateDraft: null});
        return null;
      }
      const disabled = new Set(draft.disabledRiders ?? []);
      const committedSpaceNameMap = new Map<string, string>();

      get().beginTransaction();
      try {
        const newCellIds: string[] = [];
        set((s) => {
          let cells = s.cells;
          const idMap = new Map<string, string>();

          const copyOne = (cell: BuilderCell): void => {
            const newId = nextId();
            const name = nextFreeName(nameStem(cell.name), cells);
            cells = {...cells, [newId]: {...cell, id: newId, name}};
            idMap.set(cell.id, newId);
            if (cell.kind === "cell") committedSpaceNameMap.set(cell.name, name);
            newCellIds.push(newId);
          };

          for (const space of spaces) {
            copyOne(space);
            const riderIds = new Set<string>([
              ...(disabled.has("equipments") ? [] : equipmentRiders(s, space)),
              ...(disabled.has("openings") ? [] : [...openingRiders(s, space).keys()]),
            ]);
            for (const rid of riderIds) {
              if (idMap.has(rid)) continue;
              const rc = s.cells[rid];
              if (rc) copyOne(rc);
            }
          }

          cells = retargetSpaceNames(cells, idMap.values(), committedSpaceNameMap);
          if (!newCellIds.length) return {};
          return {cells, dirty: true};
        });

        if (!newCellIds.length) {
          set({duplicateDraft: null});
          return null;
        }

        const plugins = builderDuplicateRiders().filter((r) => !disabled.has(r.id));
        if (plugins.length) {
          set((s) => {
            let docExtras = s.docExtras;
            for (const rider of plugins) {
              try {
                docExtras = rider.apply(riderContext(docExtras, committedSpaceNameMap, spaces));
              } catch (err) {
                console.warn(`[builder duplicate] rider "${rider.id}" apply() threw -- its rows were not carried over`, err);
              }
            }
            return docExtras === s.docExtras ? {} : {docExtras, dirty: true};
          });
        }

        set({
          selection: {kind: "cell", cellId: newCellIds[newCellIds.length - 1]},
          selectedCellIds: newCellIds,
          selectedRefIds: [],
          gizmoMode: "translate",
          gizmoAxisLock: null,
          placingCopyIds: newCellIds,
          duplicateDraft: null,
        });
        return newCellIds;
      } finally {
        get().endTransaction();
      }
    },
    duplicateSelection: () => {
      const s0 = get();
      const cellIds = selectedCellIdsOf(s0);
      const refIds = selectedRefIdsOf(s0);
      if (!cellIds.length && !refIds.length) return null;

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
        const newCellIds: string[] = [];
        const spaceNameMap = new Map<string, string>();
        // A loft member is copied WHOLE (every bay) the first time any one of its selected bays
        // is reached; later bays of the same member are skipped (already copied).
        const copiedMembers = new Set<string>();
        // An engine that owns one structure per loft member (loft_profile.owns_structure) gets a
        // FRESH structure for the copy -- under "the structure row IS the loft", two members can
        // never share one. Other engines (or none advertising the capability) keep today's
        // behaviour: the copy stays in the original's structure, like a duplicated space does.
        const ownsStructure = Boolean(engineLoftProfile(s0.engines, s0.selectedEngine)?.owns_structure);
        set((s) => {
          let cells = s.cells;
          let loftMembers = s.loftMembers;
          let groups = s.groups;
          const copiedBoxIds: string[] = [];
          for (const id of cellIds) {
            const cell = s.cells[id];
            if (!cell) continue;
            if (cell.kind === "loft" && cell.loft) {
              const memberName = cell.loft.member;
              if (copiedMembers.has(memberName)) continue;
              copiedMembers.add(memberName);
              const member = loftMembers.find((m) => m.NAME === memberName);
              if (!member) continue;
              const name = nextFreeLoftName(nameStem(memberName), loftMembers);
              let clone = {...member, NAME: name};
              const origGroup = member.STRUCTURE_NAME
                ? groups.find((g) => g.name === member.STRUCTURE_NAME)
                : undefined;
              if (ownsStructure && origGroup) {
                // The copy's structure carries over everything the source group had -- its
                // origin, include and any extra per-group columns another tool wrote
                // (MODEL_INPUT, LOFT_AXIS, CONDITION_NAME, ...) -- not just {name, blueprint},
                // so a duplicated structure is a real copy of the original, not a blank one at
                // the model origin.
                const newGroupName = nextFreeName(nameStem(member.STRUCTURE_NAME as string), groups.map((g) => ({name: g.name})));
                groups = [...groups, {...origGroup, name: newGroupName}];
                clone = {...clone, STRUCTURE_NAME: newGroupName};
              }
              cells = regenLoftMemberCells(cells, clone);
              loftMembers = [...loftMembers, clone];
              for (const c of Object.values(cells)) {
                if (c.kind === "loft" && c.loft?.member === name) newCellIds.push(c.id);
              }
              continue;
            }
            const newId = nextId();
            const name = nextFreeName(nameStem(cell.name), cells);
            cells = {...cells, [newId]: {...cell, id: newId, name}};
            if (cell.kind === "cell") spaceNameMap.set(cell.name, name);
            copiedBoxIds.push(newId);
            newCellIds.push(newId);
          }
          // Retarget SPACE_NAME on every copied opening/equipment whose parent space was also
          // duplicated in this batch, so it belongs to the new space instead of the old one.
          cells = retargetSpaceNames(cells, copiedBoxIds, spaceNameMap);
          if (cells === s.cells && loftMembers === s.loftMembers && groups === s.groups) return {};
          return {cells, loftMembers, ...(groups !== s.groups ? {groups} : {}), dirty: true};
        });

        // Each provider's own refs, duplicated in one call per owner (a batch, not one call per
        // ref): a provider whose rows are keyed by position inserts each copy after its source,
        // so several per-ref calls would shift the keys from under each other.
        const newRefIds: string[] = [];
        const byOwner = new Map<string, {id: string; ref: BuilderRef}[]>();
        for (const id of refIds) {
          const ref = get().refs[id];
          if (!ref) continue;
          const list = byOwner.get(ref.owner) ?? [];
          list.push({id, ref});
          byOwner.set(ref.owner, list);
        }
        const dupContext = spaceNameMap.size ? {spaceNameMap} : undefined;
        for (const [owner, entries] of byOwner) {
          const provider = builderRefProvider({owner});
          if (!provider?.duplicate) continue;
          const keys = provider.duplicate(entries.map((e) => e.ref), dupContext);
          for (const key of keys ?? []) newRefIds.push(builderRefId(owner, key));
        }
        if (newRefIds.length) get().refreshRefs();

        const newIds = [...newCellIds, ...newRefIds];
        if (!newIds.length) return null;
        const primary = newCellIds.length ? newCellIds[newCellIds.length - 1] : newRefIds[newRefIds.length - 1];
        set({
          selection: newCellIds.length ? {kind: "cell", cellId: primary} : {kind: "ref", refId: primary},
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
    },
  };
};

/** `nextFreeName`'s own rule (the first free `_NN`), for loft member names instead of cells. */
function nextFreeLoftName(stem: string, members: readonly {NAME: string}[]): string {
  return nextFreeName(stem, members.map((m) => ({name: m.NAME})));
}
