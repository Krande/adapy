/**
 * Cellbuilder BLUEPRINTS and GROUPS slice.
 *
 * Owns: the structural blueprint the compiler dispatches on, the whitelisted
 * blueprint options round-tripped as `doc.blueprint`, the equipment-CAD toggle,
 * and the cell groups — each a structure compiled with its own blueprint and
 * placed at its own origin, which cells reference by name. All of it
 * round-trips through the document, so every change is undoable and marks the
 * model dirty.
 */

import {capabilities} from "@/services/capabilities";
import type {ProceduralBlueprintOption} from "@/services/viewerApi";
import {resolveSelectedBlueprint} from "@/utils/cellbuilder/blueprints";
import {groupAfterRemoval, isGroupIncluded, type CellGroup} from "@/utils/cellbuilder/groups";
import type {BuilderCell} from "./types";
import type {CellBuilderSlice} from "./state";
import {currentScopePart} from "./shared";
import {makeWithHistory} from "./historySlice";
import {defaultBlueprint} from "./builderDefaults";

export interface BlueprintsSlice {
  /** Blueprint compile options round-tripped as doc.blueprint (whitelisted
   * server-side), e.g. {reinforce_internal_walls: true}. */
  blueprintOptions: Record<string, unknown>;
  /** When true, catalog equipment with a linked CAD asset render as the real
   * CAD geometry (spliced at compile) instead of a box. Round-trips as
   * doc.equipment_cad. */
  equipmentCad: boolean;
  /** Selected structural blueprint slug the compiler dispatches on; round-trips
   * as doc.blueprint_name. Null until the (engine-scoped) list is fetched. */
  selectedBlueprint: string | null;
  /** The blueprint the open doc named, or the user last picked (null: neither). The selection
   * returns to it whenever the engine offers it: a list fetched while the worker advertising it
   * was not up resolves the selection to the engine's default, and the next fetch that has it
   * (`refreshAdvertisedCatalogs`) puts it back rather than keeping the stand-in. */
  requestedBlueprint: string | null;
  /** Available structural blueprints for the Blueprint dropdown, scoped to the
   * selected engine (built-in ∪ engine-advertised). Refetched on engine change. */
  blueprints: ProceduralBlueprintOption[];
  /** Cell groups (name + per-group blueprint). A group is one structure the
   * engine compiles with its own blueprint; cells reference a group by name via
   * BuilderCell.group. Empty = single model-level blueprint (backward
   * compatible). Only meaningful for engines advertising `supports_grouping`
   * (driven off that flag, never a hardcoded engine slug). */
  groups: CellGroup[];
  /** The structure a new space goes into: the one last picked (a structure row, or any of its items
   * selected), or the one just added. Not saved; read it through `activeStructure`, which drops a
   * name no longer in `groups` (deleted, or undone away). */
  activeGroup: string | null;
  /** Make a structure the active one (null: none, new spaces go in no structure). */
  setActiveGroup: (name: string | null) => void;
  setEquipmentCad: (v: boolean) => void;
  /** Select the structural blueprint (doc.blueprint_name); marks the model dirty. */
  setSelectedBlueprint: (slug: string) => void;
  /** Set one advertised blueprint parameter into doc.blueprint (e.g. a section
   * profile like `girder_sec`); marks the model dirty so a recompile picks it up. */
  setBlueprintOption: (name: string, value: unknown) => void;
  /** Fetch the blueprints the SELECTED engine offers and reconcile the selection: the
   * requested one if offered, else the current one if still offered, else the engine's default
   * (a doc on its default: the shell's default for the engine, when offered).
   *
   * `refresh`: fetched again because what workers advertise moved (`refreshAdvertisedCatalogs`);
   * a failure then keeps the list it had, and is thrown for the caller to try again. */
  fetchBlueprints: (opts?: { refresh?: boolean }) => Promise<void>;
  /** Add a new cell group (auto-named; blueprint defaults to the engine's
   * default / current selection). It becomes the active structure. Undoable;
   * marks the model dirty. Returns the new name. */
  addGroup: () => string;
  /** Rename a group (from -> to); reassigns every cell pointing at it. A blank or
   * duplicate target is ignored. Undoable; marks the model dirty. */
  renameGroup: (from: string, to: string) => void;
  /** Delete a group; unassigns its cells (back to ungrouped). Undoable; dirty. */
  removeGroup: (name: string) => void;
  /** Set a group's structural blueprint. Undoable; marks the model dirty. */
  setGroupBlueprint: (name: string, blueprint: string) => void;
  /** Assign a cell to a group (or null to clear). Undoable; marks the model dirty. */
  setCellGroup: (cellId: string, groupName: string | null) => void;
  /** Build a group's structure, or leave it out of the next compile (saved on
   * the group as `include: false`). A document edit like a blueprint change:
   * undoable, marks the model dirty, and reaches the build through the normal
   * commit (which auto-compiles when that is on). */
  setGroupIncluded: (name: string, include: boolean) => void;
  /** Move a structure: set where it sits (saved on the group as `origin`). Its
   * items keep their stored, structure-relative coordinates, so the whole
   * structure moves with it. Undoable; marks the model dirty. */
  setGroupOrigin: (name: string, origin: readonly [number, number, number]) => void;
}

/** `params` with `STRUCTURE_NAME` renamed (`to`) or dropped (`to` undefined) when it names `from`. */
function repointStructureName(params: Record<string, unknown>, from: string, to: string | undefined): Record<string, unknown> {
  if (params?.STRUCTURE_NAME !== from) return params;
  const next = { ...params };
  if (to === undefined) delete next.STRUCTURE_NAME;
  else next.STRUCTURE_NAME = to;
  return next;
}

export const createBlueprintsSlice: CellBuilderSlice<BlueprintsSlice> = (set, get) => {
  const withHistory = makeWithHistory(set);

  return {
    blueprintOptions: {},
    equipmentCad: false,
    selectedBlueprint: null,
    requestedBlueprint: null,
    blueprints: [],
    groups: [],
    activeGroup: null,
    setActiveGroup: (name) =>
      set((s) => {
        const next = name !== null && s.groups.some((g) => g.name === name) ? name : null;
        if (next === s.activeGroup) return {};
        // With nothing selected the gizmo is the picked structure's (G): another pick drops it.
        return s.selection === null && s.gizmoMode !== "none"
          ? { activeGroup: next, gizmoMode: "none", gizmoAxisLock: null }
          : { activeGroup: next };
      }),
    setEquipmentCad: (equipmentCad) =>
      withHistory(() => ({ equipmentCad, dirty: true })),

    // Picking a blueprint changes the document (doc.blueprint_name), so it marks
    // the model dirty — unlike the compile-time engine/ruleset toggles.
    setSelectedBlueprint: (slug) =>
      set((s) =>
        slug === s.selectedBlueprint
          ? {}
          : { selectedBlueprint: slug, requestedBlueprint: slug, dirty: true, blueprintIsDefault: false },
      ),

    setBlueprintOption: (name, value) =>
      set((s) => ({
        blueprintOptions: { ...s.blueprintOptions, [name]: value },
        dirty: true,
      })),

    fetchBlueprints: async (opts) => {
      const engine = get().selectedEngine;
      try {
        const blueprints = await capabilities.procedural.listBlueprints(
          currentScopePart(),
          engine,
        );
        // The engine changed while this was in flight: its own fetch answers.
        if (get().selectedEngine !== engine) return;
        set((s) => {
          const requested =
            s.requestedBlueprint && blueprints.some((b) => b.slug === s.requestedBlueprint)
              ? s.requestedBlueprint
              : s.selectedBlueprint;
          return {
            blueprints,
            selectedBlueprint:
              // A doc that names no blueprint takes the shell's default for this engine.
              (s.blueprintIsDefault ? defaultBlueprint(s.selectedEngine, blueprints) : null) ??
              resolveSelectedBlueprint(blueprints, requested),
          };
        });
      } catch (e) {
        console.warn("cellbuilder: blueprints fetch failed", e);
        // A refresh that failed leaves the list it was refreshing (it was right a moment ago) and
        // passes the failure on, for refreshAdvertisedCatalogs to try again.
        if (opts?.refresh) throw e;
        set({ blueprints: [] });
      }
    },

    addGroup: () => {
      // Auto-name "Group N" avoiding collisions; default the new group's
      // blueprint to the current selection (else the engine's first offered).
      const groups0 = get().groups;
      const existing = new Set(groups0.map((g) => g.name));
      let n = groups0.length + 1;
      let name = `Group ${n}`;
      while (existing.has(name)) name = `Group ${++n}`;
      withHistory((s) => {
        const blueprint = s.selectedBlueprint ?? s.blueprints[0]?.slug ?? "";
        return { groups: [...s.groups, { name, blueprint }], dirty: true, activeGroup: name };
      });
      return name;
    },

    renameGroup: (from, to) =>
      withHistory((s) => {
        const name = to.trim();
        // Ignore blank / unchanged / colliding names, or a missing source.
        if (
          !name ||
          name === from ||
          s.groups.some((g) => g.name === name) ||
          !s.groups.some((g) => g.name === from)
        )
          return {};
        const groups = s.groups.map((g) => (g.name === from ? { ...g, name } : g));
        // Repoint every cell that referenced the old name, and the equipment and
        // openings that name it (their STRUCTURE_NAME says which frame they are in).
        const cells: Record<string, BuilderCell> = {};
        for (const [id, c] of Object.entries(s.cells)) {
          const params = repointStructureName(c.params, from, name);
          cells[id] = c.group === from || params !== c.params ? { ...c, group: c.group === from ? name : c.group, params } : c;
        }
        return { groups, cells, dirty: true, activeGroup: s.activeGroup === from ? name : s.activeGroup };
      }),

    removeGroup: (name) =>
      withHistory((s) => {
        if (!s.groups.some((g) => g.name === name)) return {};
        const groups = s.groups.filter((g) => g.name !== name);
        const removed = new Set([name]);
        // Unassign every cell in the deleted group (back to ungrouped).
        const cells: Record<string, BuilderCell> = {};
        for (const [id, c] of Object.entries(s.cells)) {
          const params = repointStructureName(c.params, name, undefined);
          cells[id] = { ...c, group: groupAfterRemoval(c.group, removed), ...(params !== c.params ? { params } : {}) };
        }
        return { groups, cells, dirty: true, activeGroup: s.activeGroup === name ? null : s.activeGroup };
      }),

    setGroupBlueprint: (name, blueprint) =>
      withHistory((s) => {
        if (!s.groups.some((g) => g.name === name && g.blueprint !== blueprint))
          return {};
        return {
          groups: s.groups.map((g) => (g.name === name ? { ...g, blueprint } : g)),
          dirty: true,
        };
      }),

    setCellGroup: (cellId, groupName) =>
      withHistory((s) => {
        const cell = s.cells[cellId];
        if (!cell) return {};
        const group = groupName && groupName.trim() ? groupName : undefined;
        // Accept only an existing group (or clearing to ungrouped).
        if (group && !s.groups.some((g) => g.name === group)) return {};
        if (cell.group === group) return {};
        return {
          cells: { ...s.cells, [cellId]: { ...cell, group } },
          dirty: true,
        };
      }),

    setGroupIncluded: (name, include) =>
      withHistory((s) => {
        const g = s.groups.find((x) => x.name === name);
        if (!g || isGroupIncluded(g) === include) return {};
        return {
          groups: s.groups.map((x) => {
            if (x.name !== name) return x;
            // Built = no `include` key at all (the wire default); the rest (origin) stays.
            const { include: _include, ...next }: CellGroup = x;
            return include ? next : { ...next, include: false };
          }),
          dirty: true,
        };
      }),

    setGroupOrigin: (name, origin) =>
      withHistory((s) => {
        const g = s.groups.find((x) => x.name === name);
        if (!g || !origin.every(Number.isFinite)) return {};
        const cur = g.origin;
        if (cur && cur[0] === origin[0] && cur[1] === origin[1] && cur[2] === origin[2]) return {};
        const next: [number, number, number] = [origin[0], origin[1], origin[2]];
        return {
          groups: s.groups.map((x) => (x.name === name ? { ...x, origin: next } : x)),
          dirty: true,
        };
      }),
  };
};
