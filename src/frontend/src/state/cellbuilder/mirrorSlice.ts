/**
 * Cellbuilder MIRROR slice.
 *
 * Owns: the Mirror panel's draft (plane axis/mode/offset) and Apply/Cancel -- a mirrored COPY of
 * the current selection (as Duplicate makes a plain copy), plus, for a mirrored space, its own
 * equipment and openings (also mirrored) even when they were not themselves selected. Apply
 * selects the copies and arms the move gizmo, ending in Move exactly as Duplicate does; one undo
 * step for the whole thing. Cancel/Esc leaves no change (the draft is UI-only, never in the undo
 * history).
 *
 * The geometry itself (where the plane sits, reflecting a box/side/rotation) is
 * `utils/cellbuilder/mirror.ts`, pure and unit-tested on its own; this slice is the store glue.
 */

import {mirrorBox, mirrorPlanePosition, mirrorRotation, mirrorSpaceSide, unionBounds, type MirrorPlaneMode} from "@/utils/cellbuilder/mirror";
import {mirrorMember} from "@/utils/cellbuilder/loft";
import {equipmentRiders, openingRiders} from "@/utils/cellbuilder/spaceRiders";
import {nextFreeName} from "@/utils/cellbuilder/names";
import {groupToStructureName} from "@/utils/cellbuilder/groups";
import {engineLoftProfile} from "./loftProfile";
import {builderMirrorRiders, type BuilderMirrorRiderContext} from "@/plugins/builderMirrorRiders";
import type {BuilderCell} from "./types";
import type {CellBuilderSlice} from "./state";
import {regenLoftMemberCells} from "./loftCells";
import {nextId} from "./shared";

export interface MirrorDraft {
  axis: 0 | 1 | 2;
  planeMode: MirrorPlaneMode;
  /** Added to the plane's own position for `planeMode` ("custom": the plane's absolute
   * coordinate, bounds ignored). */
  offset: number;
  /** Rider kinds the user has UNticked in the panel: the builtin "equipments"/"openings" ids,
   * or a registered plugin rider's own id. Absent (or empty) while every present kind is still
   * ticked -- the default, and the shape `openMirror`/a plain axis-or-offset edit leaves a
   * freshly-opened draft in (`{axis, planeMode, offset}`, no extra key). */
  disabledRiders?: string[];
}

/** One rider kind the Mirror panel can show a checkbox for: present means it has at least one
 * row among the spaces the open draft would mirror. `mirrorRiderKinds()`'s own return shape. */
export interface MirrorRiderKind {
  /** "equipments" | "openings" | a registered plugin rider's own id. */
  id: string;
  label: string;
  count: number;
  enabled: boolean;
}

/** `name` without a trailing `_NN` -- `nextFreeName` numbers the copy again (duplicateSlice.ts's
 * own rule, repeated here: a 3-line regex is cheaper than a shared import for it). */
function nameStem(name: string): string {
  const m = /^(.*)_\d+$/.exec(name);
  return m ? m[1] : name;
}

export interface MirrorSlice {
  /** Non-null while the Mirror panel is open: the draft it edits. Never part of the undo
   * history (opening/closing/editing it is not a model change). */
  mirrorDraft: MirrorDraft | null;
  /** Open the panel for the current selection (selectedCellIds, or the lone primary pick),
   * seeded with a default draft (X axis, through the selection's centre). False (no-op) when
   * nothing selected can be mirrored (a space/equipment/opening; not a loft band or a ref). */
  openMirror: () => boolean;
  /** Patch the open draft -- a live preview reads it back (mirrorPreview.ts). No-op when the
   * panel is not open. */
  setMirrorDraft: (patch: Partial<MirrorDraft>) => void;
  /** Tick/untick one rider kind ("equipments", "openings", or a plugin rider's id) in the open
   * draft. No-op when the panel is not open. */
  setMirrorRiderEnabled: (id: string, enabled: boolean) => void;
  /** Close the panel without applying anything. */
  cancelMirror: () => void;
  /** The cells the open draft would mirror: the explicit selection plus, for each selected
   * space, its own equipment and openings (not themselves necessarily selected, and only for a
   * kind not UNticked in the draft) -- what the live preview and `applyMirror` both read. Empty
   * when the panel is not open. */
  mirrorSelection: () => BuilderCell[];
  /** The rider kinds actually present for the open draft's selection (count > 0): the builtin
   * "Equipments"/"Openings" plus every registered plugin rider (`registerBuilderMirrorRiders`)
   * with its own non-zero count -- what the Mirror panel renders one checkbox per. Empty when
   * the panel is not open, or nothing selected has riders of any kind. */
  mirrorRiderKinds: () => MirrorRiderKind[];
  /** Make the mirrored copy (the explicit selection, plus a mirrored space's own equipment and
   * openings), select it and arm the move gizmo, exactly as `duplicateSelection` does; close the
   * panel. One undo step. Returns the new ids, or null when there was nothing to mirror. */
  applyMirror: () => string[] | null;
}

/** The selected cell ids (selectedCellIds, or the lone primary pick with no multi-select) --
 * shared by `explicitSelection` (box cells) and `selectedLoftMemberNames` (loft bands), so both
 * read the SAME selection. */
function selectionIds(s: {selectedCellIds: string[]; selection: {kind: string; cellId?: string} | null}): string[] {
  return s.selectedCellIds.length
    ? s.selectedCellIds
    : s.selection?.kind === "cell" && s.selection.cellId
      ? [s.selection.cellId]
      : [];
}

/** The BOX cells (space/equipment/opening) a Mirror draft mirrors as individual copies -- never
 * a loft band, which mirrors as a whole MEMBER instead (`selectedLoftMemberNames`,
 * `mirrorMember`): a swept member's shape survives only a single whole-member reflection, not a
 * per-band AABB flip the way `mirrorBox` reflects a space/equipment/opening. */
function explicitSelection(s: {selectedCellIds: string[]; selection: {kind: string; cellId?: string} | null; cells: Record<string, BuilderCell>}): BuilderCell[] {
  return selectionIds(s).map((id) => s.cells[id]).filter((c): c is BuilderCell => !!c && c.kind !== "loft");
}

/** The DISTINCT loft member names among the selection's bands, first-seen order -- mirrored as a
 * whole member each (never per-bay), the same "reached once" rule `duplicateSlice` uses. */
function selectedLoftMemberNames(s: {selectedCellIds: string[]; selection: {kind: string; cellId?: string} | null; cells: Record<string, BuilderCell>}): string[] {
  const names: string[] = [];
  const seen = new Set<string>();
  for (const id of selectionIds(s)) {
    const c = s.cells[id];
    if (c?.kind === "loft" && c.loft && !seen.has(c.loft.member)) {
      seen.add(c.loft.member);
      names.push(c.loft.member);
    }
  }
  return names;
}

/** The post-mirror name each of `selected`'s own SPACE cells would get: the same nameStem +
 * nextFreeName rule `applyMirror` names them with, in order, run against a probe copy of
 * `cells` extended as each name is picked (so two selected spaces sharing a stem still predict
 * distinct names) -- without mirroring anything. Equipment/openings are never keyed by this
 * map; a plugin rider only ever re-targets a SPACE_NAME. Used for both the panel's rider-count
 * preview and (recomputed fresh, from the real mirror) `applyMirror` itself. */
function predictedSpaceNameMap(selected: readonly BuilderCell[], cells: Readonly<Record<string, BuilderCell>>): Map<string, string> {
  const map = new Map<string, string>();
  let probe: Record<string, {name: string}> = cells;
  let n = 0;
  for (const c of selected) {
    if (c.kind !== "cell") continue;
    const name = nextFreeName(nameStem(c.name), probe);
    map.set(c.name, name);
    probe = {...probe, [`__mirror_probe_${n++}`]: {name}};
  }
  return map;
}

/** The STRUCTURE_NAME of the first SPACE in `selected`, or null for one in the open (no
 * structure) -- `BuilderMirrorRiderContext.structure`. */
function selectionStructure(selected: readonly BuilderCell[]): string | null {
  const group = selected.find((c) => c.kind === "cell")?.group;
  return groupToStructureName(group) ?? null;
}

/** `ctx` for every registered mirror rider's `count`/`apply`: the plane geometry plus a
 * (predicted, for a live preview; real, from the actual mirror) space-name map. */
function riderContext(
  docExtras: Readonly<Record<string, unknown>>,
  spaceNameMap: ReadonlyMap<string, string>,
  selected: readonly BuilderCell[],
  draft: MirrorDraft,
  planePosition: number,
): BuilderMirrorRiderContext {
  return {
    spaceNameMap,
    axis: draft.axis,
    planePosition,
    structure: selectionStructure(selected),
    docExtras,
  };
}

export const createMirrorSlice: CellBuilderSlice<MirrorSlice> = (set, get) => {
  return {
    mirrorDraft: null,
    openMirror: () => {
      const s0 = get();
      if (!explicitSelection(s0).length && !selectedLoftMemberNames(s0).length) return false;
      set({mirrorDraft: {axis: 0, planeMode: "centre", offset: 0}});
      return true;
    },
    setMirrorDraft: (patch) => set((s) => (s.mirrorDraft ? {mirrorDraft: {...s.mirrorDraft, ...patch}} : {})),
    setMirrorRiderEnabled: (id, enabled) =>
      set((s) => {
        if (!s.mirrorDraft) return {};
        const disabled = new Set(s.mirrorDraft.disabledRiders ?? []);
        if (enabled) disabled.delete(id);
        else disabled.add(id);
        const {axis, planeMode, offset} = s.mirrorDraft;
        const next: MirrorDraft = {axis, planeMode, offset};
        if (disabled.size) next.disabledRiders = [...disabled];
        return {mirrorDraft: next};
      }),
    cancelMirror: () => set({mirrorDraft: null}),
    mirrorSelection: () => {
      const s = get();
      if (!s.mirrorDraft) return [];
      const disabled = new Set(s.mirrorDraft.disabledRiders ?? []);
      const selected = explicitSelection(s);
      const ids = new Set(selected.map((c) => c.id));
      const out = [...selected];
      for (const cell of selected) {
        if (cell.kind !== "cell") continue;
        if (!disabled.has("equipments")) {
          for (const id of equipmentRiders(s, cell)) {
            if (ids.has(id)) continue;
            const c = s.cells[id];
            if (c) {
              ids.add(id);
              out.push(c);
            }
          }
        }
        if (!disabled.has("openings")) {
          for (const id of openingRiders(s, cell).keys()) {
            if (ids.has(id)) continue;
            const c = s.cells[id];
            if (c) {
              ids.add(id);
              out.push(c);
            }
          }
        }
      }
      return out;
    },
    mirrorRiderKinds: () => {
      const s = get();
      const draft = s.mirrorDraft;
      if (!draft) return [];
      const disabled = new Set(draft.disabledRiders ?? []);
      const selected = explicitSelection(s);
      const kinds: MirrorRiderKind[] = [];

      let equipCount = 0;
      let openCount = 0;
      for (const cell of selected) {
        if (cell.kind !== "cell") continue;
        equipCount += equipmentRiders(s, cell).length;
        openCount += openingRiders(s, cell).size;
      }
      if (equipCount > 0) kinds.push({id: "equipments", label: "Equipments", count: equipCount, enabled: !disabled.has("equipments")});
      if (openCount > 0) kinds.push({id: "openings", label: "Openings", count: openCount, enabled: !disabled.has("openings")});

      const plugins = builderMirrorRiders();
      if (plugins.length && selected.some((c) => c.kind === "cell")) {
        const bounds = unionBounds(selected);
        const planePosition = mirrorPlanePosition(bounds, draft.axis, draft.planeMode, draft.offset, s.gridStep);
        const spaceNameMap = predictedSpaceNameMap(selected, s.cells);
        const ctx = riderContext(s.docExtras, spaceNameMap, selected, draft, planePosition);
        for (const rider of plugins) {
          let count = 0;
          try {
            count = rider.count(ctx);
          } catch (err) {
            console.warn(`[builder mirror] rider "${rider.id}" count() threw -- treated as 0`, err);
          }
          if (count > 0) kinds.push({id: rider.id, label: rider.label, count, enabled: !disabled.has(rider.id)});
        }
      }
      return kinds;
    },
    applyMirror: () => {
      const s0 = get();
      const draft = s0.mirrorDraft;
      const selected = explicitSelection(s0);
      const loftNames = selectedLoftMemberNames(s0);
      // An engine that owns one structure per loft member (loft_profile.owns_structure) gets a
      // FRESH structure for a mirrored copy too -- the same rule duplicateSelection applies.
      const ownsStructure = Boolean(engineLoftProfile(s0.engines, s0.selectedEngine)?.owns_structure);
      if (!draft || (!selected.length && !loftNames.length)) {
        set({mirrorDraft: null});
        return null;
      }
      // The plane sits over EVERYTHING the draft mirrors -- the explicit box selection plus every
      // named loft member's own band cells (each already carries its AABB, `bandBounds`) -- so a
      // loft-only or mixed selection still gets a sensible plane, not just the box half of it.
      const boundsCells: BuilderCell[] = [...selected];
      if (loftNames.length) {
        const names = new Set(loftNames);
        for (const c of Object.values(s0.cells)) if (c.kind === "loft" && c.loft && names.has(c.loft.member)) boundsCells.push(c);
      }
      const bounds = unionBounds(boundsCells);
      const planePos = mirrorPlanePosition(bounds, draft.axis, draft.planeMode, draft.offset, s0.gridStep);
      const disabled = new Set(draft.disabledRiders ?? []);
      // Filled in by the mirror set() below with the REAL (committed) names, for the plugin
      // riders that run right after it, in the same transaction.
      const committedSpaceNameMap = new Map<string, string>();

      get().beginTransaction();
      try {
        const newIds: string[] = [];
        set((s) => {
          let cells = s.cells;
          // original id -> its copy's id, and (for a mirrored SPACE) its original name -> the
          // copy's new name, so a mirrored rider's SPACE_NAME is retargeted to the copy, never
          // left pointing at the original.
          const idMap = new Map<string, string>();
          const spaceNameMap = committedSpaceNameMap;

          const mirrorOne = (cell: BuilderCell): void => {
            const box = mirrorBox(cell, draft.axis, planePos);
            const newId = nextId();
            const name = nextFreeName(nameStem(cell.name), cells);
            let next: BuilderCell = {...cell, id: newId, name, origin: box.origin, size: box.size};
            if (cell.kind === "equipment" && cell.rotation) next = {...next, rotation: mirrorRotation(cell.rotation, draft.axis)};
            if (cell.kind === "opening" && typeof cell.params?.SPACE_SIDE === "string") {
              const side = mirrorSpaceSide(cell.params.SPACE_SIDE, draft.axis);
              if (side !== undefined) next = {...next, params: {...next.params, SPACE_SIDE: side}};
            }
            cells = {...cells, [newId]: next};
            idMap.set(cell.id, newId);
            if (cell.kind === "cell") spaceNameMap.set(cell.name, name);
            newIds.push(newId);
          };

          for (const cell of selected) {
            mirrorOne(cell);
            // A mirrored space's own equipment and openings come along too, mirrored --
            // even when they were not themselves part of the explicit selection.
            if (cell.kind !== "cell") continue;
            const riderIds = new Set<string>([
              ...(disabled.has("equipments") ? [] : equipmentRiders(s, cell)),
              ...(disabled.has("openings") ? [] : [...openingRiders(s, cell).keys()]),
            ]);
            for (const rid of riderIds) {
              if (idMap.has(rid)) continue; // independently selected too: already copied
              const rc = s.cells[rid];
              if (rc) mirrorOne(rc);
            }
          }
          // Retarget every copy's SPACE_NAME from the original space's name to its own
          // mirrored copy's -- never left pointing at the space it did NOT come along with.
          for (const newId of idMap.values()) {
            const copy = cells[newId];
            const named = copy.params?.SPACE_NAME;
            if (typeof named === "string" && spaceNameMap.has(named)) {
              cells = {...cells, [newId]: {...copy, params: {...copy.params, SPACE_NAME: spaceNameMap.get(named)}}};
            }
          }
          if (!newIds.length) return {};
          return {cells, dirty: true};
        });

        // Loft members: mirrored WHOLE (every bay, in one `set()`), the same whole-member rule
        // Duplicate uses -- a reflection composed entirely into PLACEMENT (`mirrorMember`;
        // STATIONS/LOFT_AXIS untouched), never a per-band box flip, which would not keep the
        // swept shape.
        if (loftNames.length) {
          set((s) => {
            let loftMembers = s.loftMembers;
            let cells = s.cells;
            let groups = s.groups;
            for (const name of loftNames) {
              const source = loftMembers.find((m) => m.NAME === name);
              if (!source) continue;
              const mirrored = mirrorMember(source, draft.axis, planePos);
              const newName = nextFreeName(nameStem(name), loftMembers.map((m) => ({name: m.NAME})));
              let copy = {...mirrored, NAME: newName};
              // The new structure (when one is made) carries over the source group's origin,
              // include and any extra per-group columns another tool wrote (MODEL_INPUT,
              // LOFT_AXIS, CONDITION_NAME, ...), not only {name, blueprint} -- the same rule
              // duplicateSelection's own copy applies.
              const origGroup = source.STRUCTURE_NAME
                ? groups.find((g) => g.name === source.STRUCTURE_NAME)
                : undefined;
              if (ownsStructure && origGroup) {
                const newGroupName = nextFreeName(
                  nameStem(source.STRUCTURE_NAME as string),
                  groups.map((g) => ({name: g.name})),
                );
                groups = [...groups, {...origGroup, name: newGroupName}];
                copy = {...copy, STRUCTURE_NAME: newGroupName};
              }
              loftMembers = [...loftMembers, copy];
              cells = regenLoftMemberCells(cells, copy);
              for (const c of Object.values(cells)) if (c.kind === "loft" && c.loft?.member === newName) newIds.push(c.id);
            }
            return loftMembers === s.loftMembers
              ? {}
              : {loftMembers, cells, ...(groups !== s.groups ? {groups} : {}), dirty: true};
          });
        }

        if (!newIds.length) {
          set({mirrorDraft: null});
          return null;
        }

        // Plugin mirror riders: every TICKED one runs now, after the mirrored copies (and their
        // SPACE_NAME retargeting) are already committed above -- same transaction, so it lands
        // in the SAME undo step as the mirror itself.
        const plugins = builderMirrorRiders().filter((r) => !disabled.has(r.id));
        if (plugins.length) {
          set((s) => {
            let docExtras = s.docExtras;
            for (const rider of plugins) {
              try {
                docExtras = rider.apply(riderContext(docExtras, committedSpaceNameMap, selected, draft, planePos));
              } catch (err) {
                console.warn(`[builder mirror] rider "${rider.id}" apply() threw -- its rows were not carried over`, err);
              }
            }
            return docExtras === s.docExtras ? {} : {docExtras, dirty: true};
          });
        }

        set({
          selection: {kind: "cell", cellId: newIds[newIds.length - 1]},
          selectedCellIds: newIds,
          selectedRefIds: [],
          // Armed exactly as Duplicate arms it: a drag places the mirrored copy; Esc leaves it
          // where Apply put it (across the plane from the original).
          gizmoMode: "translate",
          gizmoAxisLock: null,
          // The copy can sit exactly on top of the original (a plane through the selection's own
          // centre), so the rider rule must only ever pick up a rider that is ITSELF a copy --
          // see duplicateSlice.ts's own placingCopyIds for why.
          placingCopyIds: newIds,
          mirrorDraft: null,
        });
        return newIds;
      } finally {
        get().endTransaction();
      }
    },
  };
};
