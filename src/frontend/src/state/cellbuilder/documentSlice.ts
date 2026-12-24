/**
 * Cellbuilder DOCUMENT slice — the editing SESSION and the document round-trip.
 *
 * Owns: `active` (the stored model an edit can be committed back to), the
 * dirty/committing/conflict flags, opening and closing a model, serialising the
 * live builder state to a `ProceduralDoc` (`toDoc`), loading one for viewing
 * (`loadFromDoc`) and committing a revision. `open` deliberately resets the
 * other slices' session state through the composed `set` — a fresh model must
 * not inherit the last one's history, selection or view.
 */

import {useBuilderOpenViewStore} from "@/state/builderOpenViewStore";
import {ProceduralCommitConflictError, capabilities} from "@/services/capabilities";
import type {ProceduralDoc} from "@/services/viewerApi";
import {activeShellMode} from "@/layout/shellModes";
import {closeReplay, isSequenceModel, SEQUENCE_REPLAY_REFUSAL} from "@/state/animation/sequenceModel";
import {groupToStructureName, normalizeGroups} from "@/utils/cellbuilder/groups";
import type {CellBuilderSlice} from "./state";
import {currentScopePart} from "./shared";
import {makeWithHistory} from "./historySlice";
import {runBeforeCommit} from "./beforeCommit";
import {startAdvertisementWatch, stopAdvertisementWatch} from "./advertisementWatch";
import {releaseCellBuilderFrame} from "./cellFrame";
import {BUILDER_DOC_KEYS, OPENING_SIDES, localOpeningColumns, type OpeningSide, unplacedOpeningsFromDoc, cellsFromDoc, containingCellName, DOC_SCHEMA_VERSION, docExtras, groupsFromDoc, loftMembersFromDoc, systemToDoc, systemsFromDoc} from "./docCodec";

/** Why the model now open in the builder got there, when a shell needs to tell one open from
 *  another -- today just `"restore"` (see `lastOpenOrigin` below). A plain module-level flag,
 *  not store state: it has exactly one reader (a shell's own "a model just opened" effect,
 *  which runs in the same tick as the `open()` call that set it) and putting it in
 *  `CellBuilderState` would need this slice to import the composed store back, circularly. */
export type OpenOrigin = "restore";

let openOrigin: OpenOrigin | null = null;

/** "restore" when the model now open in the builder was reopened by the page's own reload
 *  restore (`utils/scene/sceneRestore.ts`'s `restoreProcedural`, which calls `open(..., {reveal:
 *  false, origin: "restore"})`); null for every other open (a Storage row, a brand-new model, a
 *  template, the `?procedural=` deep link). A restore only wants the SAME model and mode back,
 *  never a mode switch on top of it -- unlike an explicit Storage open, which a moded shell may
 *  still want to switch for. Exported so a shell's own "a model opened" handling can tell the
 *  two apart; feature-detect with `typeof lastOpenOrigin === "function"` on an older core. */
export function lastOpenOrigin(): OpenOrigin | null {
  return openOrigin;
}

/** Is a procedural document loaded for VIEWING with no editable session behind
 * it -- the GLB-embedded document on the websocket path (`loadFromDoc`)?
 *
 * Enough to show the equipment/systems browser read-only; never enough to edit
 * or commit. Editability is a separate question answered by
 * `capabilities.procedural.canEdit`, which is false on that transport only
 * because no save verb is implemented over the websocket yet.
 *
 * Derived, not stored: it is exactly "something is loaded and there is no
 * session", and a parallel flag would have to be kept in step with `active`,
 * `cells` and `systems` by every action that touches them. Returns a boolean,
 * so it is safe as a zustand selector. */
export const hasEmbeddedDoc = (s: {
  active: unknown | null;
  cells: Record<string, unknown>;
  systems: Record<string, unknown>;
}): boolean =>
  s.active === null && (Object.keys(s.cells).length > 0 || Object.keys(s.systems).length > 0);

/** Whether `doc` compiles to nothing: no spaces (so no structure has any content -- equipment and
 *  openings are placed relative to a space, so without one there is nothing for them to attach
 *  to either) and no loft members. Matches the engine's own "document has no spaces or
 *  loft_members to compile" case -- a brand-new, still-empty procedural model commits fine, but
 *  firing a compile job for it is pointless, so `commit()`'s auto-compile skips it. A pure
 *  function over just the doc, so it needs no store access to test. */
export function docHasNothingToCompile(doc: Pick<ProceduralDoc, "spaces" | "loft_members">): boolean {
  return (doc.spaces?.length ?? 0) === 0 && (doc.loft_members?.length ?? 0) === 0;
}

export interface DocumentSlice {
  /** The procedural model open in the builder as an EDITABLE SESSION -- a stored
   * model with an id and a revision that edits can be committed back to. Null on
   * the websocket/desktop path even when a document is loaded for viewing (see
   * `hasEmbeddedDoc`), which is deliberate: `active` is what `CellBuilderController`
   * gates every editing interaction on (gizmos, click-to-place, drag-to-move) and
   * what `setupCameraControlsHandlers` reads before auto-compiling, so it must
   * mean "there is somewhere to save this", not merely "there is something to
   * look at". */
  active: {
    modelId: string;
    name: string;
    revision: number;
    /** A sequence replaying this model's recording (state/animation/sequenceModel.ts): read-only,
     *  nothing commits to it. */
    replay?: boolean;
  } | null;
  /** The loaded doc's top-level keys the builder does not own (docCodec.docExtras): written back
   *  untouched by toDoc, so a commit keeps an engine's own lists (a run tool's `modifications`). */
  docExtras: Record<string, unknown>;
  /** The loaded doc's openings the builder cannot draw (docCodec.unplacedOpeningsFromDoc): written back
   *  by toDoc as they came, so a commit never drops them. */
  unplacedOpenings: Record<string, unknown>[];
  /** Set one of those keys (`undefined` removes it), for a shell that edits an engine's own list
   *  (an engine's `modifications`, say): one undo step, marks the model dirty, and the next
   *  commit carries it. A key the builder owns (`BUILDER_DOC_KEYS`) is refused (returns false). */
  setDocExtra: (key: string, value: unknown) => boolean;
  dirty: boolean;
  /** The open model's doc named no engine / no blueprint, and the user has not picked
   *  one since: the selection is a default the shell's `builderDefaults` may set. */
  engineIsDefault: boolean;
  blueprintIsDefault: boolean;
  committing: boolean;
  conflict: string | null;
  open: (
    modelId: string,
    name: string,
    revision: number,
    doc: ProceduralDoc,
    opts?: {
      /** Show the Builder panel. Default: true in core's own UI (no shell modes); in a moded
       *  shell, the panel's state is left exactly as it was -- the shell decides whether opening
       *  a model from Storage (or restoring one from a scene restore) should switch to it. */
      reveal?: boolean;
      /** Why this open is happening, for a shell that needs to tell one open from another --
       *  see `lastOpenOrigin` above. Omitted for an ordinary open (a Storage row, a brand-new
       *  model, a template, the `?procedural=` deep link); the one caller today that passes
       *  `"restore"` is `utils/scene/sceneRestore.ts`'s `restoreProcedural`. */
      origin?: OpenOrigin;
    },
  ) => void;
  close: () => void;
  toDoc: () => ProceduralDoc;
  loadFromDoc: (doc: ProceduralDoc) => void;
  commit: () => Promise<boolean>;
}


/**
 * The view a freshly opened model starts in: its topology, cells shown. In a UI without modes (the
 * classic one) side by side as well, so a compile shows the simulation model beside the topology
 * it came from; a UI with modes has a mode of its own for the compiled model.
 */
export function openViewState() {
  return {
    repMode: "topology" as const,
    cellsVisible: true,
    superimpose: false,
    sideBySide: activeShellMode() === null && useBuilderOpenViewStore.getState().sideBySide,
  };
}
export const createDocumentSlice: CellBuilderSlice<DocumentSlice> = (set, get) => {
  const withHistory = makeWithHistory(set);
  return {
    active: null,
    docExtras: {},
    unplacedOpenings: [],
    setDocExtra: (key, value) => {
      if (BUILDER_DOC_KEYS.has(key)) return false;
      withHistory((s) => {
        if (s.docExtras[key] === value) return {};
        const docExtras = { ...s.docExtras };
        if (value === undefined) delete docExtras[key];
        else docExtras[key] = value;
        return { docExtras, dirty: true };
      });
      return true;
    },
    dirty: false,
    engineIsDefault: false,
    blueprintIsDefault: false,
    committing: false,
    conflict: null,
    open: (modelId, name, revision, doc, opts) => {
      openOrigin = opts?.origin ?? null;
      // In core's own UI (no shell modes) a model always reveals the Builder panel, as it
      // always has (every existing caller -- a Storage row click, a new-from-template, the
      // ?procedural= deep link -- passes no `opts` and keeps that). In a moded shell the
      // DEFAULT instead leaves the panel's state exactly as it is: the shell decides whether
      // opening a model from Storage should switch to it (a follow-up for shells to make their
      // own call on). A caller that must say so explicitly either way (a scene restore always
      // asks for `{reveal: false}`, so F5 never pops the panel open on top of whatever the shell shows).
      const reveal = opts?.reveal ?? activeShellMode() === null;
      // A freshly loaded model starts a new editing session — history resets.
      set({
        // A real session supersedes any view-only document that was loaded
        // before it (`hasEmbeddedDoc` is false the moment `active` is set), so
        // the header stops calling itself read-only.
        active: { modelId, name, revision },
        cells: cellsFromDoc(doc),
        loftMembers: loftMembersFromDoc(doc),
        systems: systemsFromDoc(doc),
        groups: groupsFromDoc(doc),
        activeGroup: null,
        docExtras: docExtras(doc),
        unplacedOpenings: unplacedOpeningsFromDoc(doc),
        blueprintOptions: doc.blueprint ?? {},
        equipmentCad: Boolean(doc.equipment_cad),
        designRules: doc.design_rules ?? "standard",
        // The structural blueprint the model was authored with (a legacy doc
        // without one defaults to steel_stru); reconciled against the engine's
        // offered list by fetchBlueprints below.
        selectedBlueprint: doc.blueprint_name ?? "steel_stru",
        requestedBlueprint: doc.blueprint_name ?? null,
        // Reflect the engine this model was built for in the dropdown (a
        // capability-engine example opens on that engine, not the adapy-default default).
        selectedEngine: doc.engine || "adapy-default",
        engineIsDefault: !doc.engine,
        blueprintIsDefault: !doc.blueprint_name,
        // Detailing selection now rides on the document (a template can default it
        // to adapy-default); absent = "none" (structural-only). Its per-joint
        // options are reconciled from the advertised specs by fetchDetailingEngines
        // below.
        selectedDetailing: doc.detailing ?? "none",
        detailingOptions: {},
        past: [],
        future: [],
        txDepth: 0,
        mode: "idle",
        selection: null,
        selectedCellIds: [],
        selectedRefIds: [],
        gizmoMode: "none",
        contextMenu: null,
        insertMenu: null,
        portMenu: null,
        portGizmo: null,
        extrudeRequest: null,
        mirrorDraft: null,
        duplicateDraft: null,
        cadPreviewCells: [],
        dirty: false,
        conflict: null,
        compileJob: null,
        compileLog: null,
        compileLogRunId: null,
        compileLogIsCurrentRun: false,
        panelVisible: reveal ? true : get().panelVisible,
        hiddenCellIds: [],
        hiddenRefIds: [],
        // Reset the VIEW state to a clean topology view. Without this, a session
        // that left off in a result view (repMode "simulation" sets cellsVisible
        // = superimpose||sideBySide, i.e. false) taints the next open: the reopened
        // model shows repMode "topology" but with its cells still hidden (empty
        // view) until a repMode toggle re-runs setCellsVisible(true).
        ...openViewState(),
      });
      // Center the new model from its own cells — resets any translation left
      // over from a previously-open model, so fit-all (Shift+A) and empty-space
      // cell placement use THIS model's bounds, not the last one's.
      get().recenterModel();
      // Everything workers advertise: engines, this model's engine's blueprints (reconciling the
      // selection loaded above against what the engine actually offers), the type pickers and
      // design rulesets. Fetched again while the model is open whenever the advertisements move
      // (a worker that finished starting after this, say): see advertisementWatch.
      void get().refreshAdvertisedCatalogs();
      startAdvertisementWatch(get);
      // Auto-update the catalog from code on open: if a code archetype changed
      // (new port, corrected height), refresh the scope's synced entries so a
      // recompile uses them. Quiet unless something actually changed.
      void get()
        .resyncEquipmentTypes({ quiet: true })
        .then((res) => {
          if (res && res.updated.length + res.created.length > 0)
            void get().fetchEquipmentTypes();
        });
      void get().fetchDetailingEngines();
    },
    close: () => {
      // Closing a sequence's replayed model ends the sequence: its camera, path and tracks go, and
      // the user's own model comes back (state/animation/sequenceModel.ts).
      if (isSequenceModel(get().active) && closeReplay()) return;
      openOrigin = null;
      // The builder's claim on the scene frame ends with the model (cellFrame.ts).
      releaseCellBuilderFrame();
      stopAdvertisementWatch();
      get().hideResult();
      get().hideDetail();
      set({
        active: null,
        docExtras: {},
        unplacedOpenings: [],
        cells: {},
        loftMembers: [],
        systems: {},
        past: [],
        future: [],
        txDepth: 0,
        mode: "idle",
        selection: null,
        selectedCellIds: [],
        selectedRefIds: [],
        gizmoMode: "none",
        contextMenu: null,
        insertMenu: null,
        portMenu: null,
        portGizmo: null,
        extrudeRequest: null,
        mirrorDraft: null,
        duplicateDraft: null,
        cadPreviewCells: [],
        dirty: false,
        panelVisible: false,
        compileJob: null,
        compileLog: null,
        compileLogRunId: null,
        compileLogIsCurrentRun: false,
        hiddenCellIds: [],
        hiddenRefIds: [],
        // Clean view state on close so it can't taint the next open (see open()).
        repMode: "topology",
        cellsVisible: true,
        superimpose: false,
        sideBySide: false,
      });
    },
    toDoc: () => {
      const cells = get().cells;
      const spaces = Object.values(cells)
        .filter((c) => c.kind === "cell")
        .map((c) => {
          // A grouped cell stamps its group as the space's STRUCTURE_NAME (the pm
          // engine reads it back to route the cell into that group's structure);
          // ungrouped cells omit the key entirely (backward compatible).
          const structureName = groupToStructureName(c.group);
          return {
            INCLUDE: true,
            ...c.params,
            NAME: c.name,
            X: c.origin[0],
            Y: c.origin[1],
            Z: c.origin[2],
            DX: c.size[0],
            DY: c.size[1],
            DZ: c.size[2],
            ...(structureName ? { STRUCTURE_NAME: structureName } : {}),
          };
        });
      const equipments = Object.values(cells)
        .filter((c) => c.kind === "equipment")
        .map((c) => ({
          INCLUDE: true,
          SPACE_NAME: containingCellName(cells, c),
          // Same default the Location select shows for an unset SPACE_LOC. TopoEquipment
          // requires SPACE_LOC, so the builder always writes one; FLOOR, so an equipment
          // placed without a Location is not written as ROOF.
          SPACE_LOC: "FLOOR",
          COGx: 0,
          COGy: 0,
          COGz: c.size[2] / 2,
          massDry: 0,
          massCont: 0,
          ...c.params,
          NAME: c.name,
          GLOBAL_COORDS: true,
          DESCRIPTION: c.equipmentType ?? null,
          X: c.origin[0],
          Y: c.origin[1],
          Z: c.origin[2],
          LX: c.size[0],
          LY: c.size[1],
          LZ: c.size[2],
          ROT_X: c.rotation?.[0] ?? 0,
          ROT_Y: c.rotation?.[1] ?? 0,
          ROT_Z: c.rotation?.[2] ?? 0,
        }));
      const openings = [
        ...Object.values(cells)
          .filter((c) => c.kind === "opening")
          .map((c) => {
            // A workbook's opening, placed on a side of its space, goes back in that form: its box
            // as POS / SIZE / DEPTH on the side. Its space gone, its columns stay as they were.
            if (c.openingFrame === "local") {
              const space = Object.values(cells).find((s) => s.kind === "cell" && s.name === c.params?.SPACE_NAME);
              const side = c.params?.SPACE_SIDE as OpeningSide;
              return {
                INCLUDE: true,
                ...c.params,
                NAME: c.name,
                SUBTYPE: c.subtype ?? "door",
                USE_GLOBAL_COORDS: false,
                ...(space && OPENING_SIDES.includes(side) ? localOpeningColumns(c, space, side) : {}),
              };
            }
            return {
              INCLUDE: true,
              ...c.params,
              NAME: c.name,
              SUBTYPE: c.subtype ?? "door",
              USE_GLOBAL_COORDS: true,
              X: c.origin[0],
              Y: c.origin[1],
              Z: c.origin[2],
              DX: c.size[0],
              DY: c.size[1],
              DZ: c.size[2],
            };
          }),
        // The ones the builder could not draw, as they came.
        ...get().unplacedOpenings,
      ];
      const systems = Object.values(get().systems).map(systemToDoc);
      // Loft members carry the (Phase 3a) station/placement edits — emit the
      // live array, only when present so box-only docs stay byte-identical
      // (mirrors the backend's conditional dump).
      const loftMembers = get().loftMembers;
      // Cell groups (each with its own blueprint), normalized. Emitted only when
      // present so an ungrouped model's doc stays byte-identical (a
      // grouping-unaware engine ignores the key regardless).
      const groups = normalizeGroups(get().groups);
      return {
        // What the builder does not own, as it came: the keys below override it.
        ...get().docExtras,
        // The schema this doc is written in: from 1.1 an entity's INCLUDE false leaves it out of the build.
        schema_version: DOC_SCHEMA_VERSION,
        grid: {},
        blueprint: get().blueprintOptions,
        // The selected structural blueprint (kept OUT of the whitelisted
        // `blueprint` options); a legacy/absent selection defaults to steel_stru.
        blueprint_name: get().selectedBlueprint ?? "steel_stru",
        design_rules: get().designRules,
        // Persist the fabrication-detail selection so the model (or a template)
        // carries its detailing intent across open/commit ("none" stays absent to
        // keep a structural-only doc byte-identical).
        ...(get().selectedDetailing && get().selectedDetailing !== "none"
          ? { detailing: get().selectedDetailing }
          : {}),
        equipment_cad: get().equipmentCad,
        spaces,
        equipments,
        systems,
        openings,
        ...(loftMembers.length ? { loft_members: loftMembers } : {}),
        ...(groups.length ? { groups } : {}),
      };
    },
    loadFromDoc: (doc) => {
      const cells = cellsFromDoc(doc);
      const systems = systemsFromDoc(doc);
      // Deliberately does NOT set `active` -- see that field's docstring. The
      // store is populated for reading without claiming there is a session to
      // commit to, so `CellBuilderController`'s editing surface stays off. The
      // populated cells/systems are what let the panel and the menu button
      // appear read-only rather than staying hidden entirely (`hasEmbeddedDoc`
      // derives that; there is no separate flag to keep in step).
      //
      // This is also called with an EMPTY doc to clear the panels when a model
      // with no procedural provenance loads; empty cells and systems make
      // `hasEmbeddedDoc` false again, so no empty browser is left behind.
      set({
        cells,
        loftMembers: loftMembersFromDoc(doc),
        systems,
        groups: groupsFromDoc(doc),
        activeGroup: null,
        docExtras: docExtras(doc),
        unplacedOpenings: unplacedOpeningsFromDoc(doc),
        blueprintOptions: doc.blueprint ?? {},
        equipmentCad: Boolean(doc.equipment_cad),
        designRules: doc.design_rules ?? "standard",
        selectedBlueprint: doc.blueprint_name ?? "steel_stru",
        requestedBlueprint: doc.blueprint_name ?? null,
        selectedDetailing: doc.detailing ?? "none",
        past: [],
        future: [],
        txDepth: 0,
        dirty: false,
        selection: null,
      });
    },

    commit: async () => {
      const s = get();
      if (!s.active || s.committing) return false;
      // A sequence's replayed model is its recording: there is no model of the user's to commit it to.
      if (isSequenceModel(s.active)) {
        set({ conflict: SEQUENCE_REPLAY_REFUSAL });
        return false;
      }
      set({ committing: true, conflict: null });
      try {
        // The shell's and the plugins' checks first (beforeCommit.ts): one may veto the commit.
        if (!(await runBeforeCommit({ doc: s.toDoc(), docExtras: s.docExtras }))) {
          set({ committing: false });
          return false;
        }
        // The model as it is now is committed: an edit made while the checks ran goes too.
        const cur = get();
        if (!cur.active || cur.active.modelId !== s.active.modelId) {
          set({ committing: false });
          return false;
        }
        const committedDoc = cur.toDoc();
        const res = await capabilities.procedural.commitModel(
          currentScopePart(),
          cur.active.modelId,
          committedDoc,
          cur.active.revision,
        );
        set({
          active: { ...cur.active, revision: res.revision },
          dirty: false,
          committing: false,
        });
        // Nothing to compile (a brand-new, still-empty model, or the model's last space/loft
        // member was just removed): skip the auto-compile, whatever the engine. A compile
        // starts from the doc's spaces and loft members, so an engine handed a doc with neither
        // can only report an error or an empty result; the user still has Compile to ask anyway.
        if (docHasNothingToCompile(committedDoc)) {
          // The doc just emptied out: any previously compiled result (sim or detail) is stale
          // and must not linger on screen, whether or not auto-compile itself is on.
          get().hideResult();
          get().hideDetail();
        } else if (get().autoCompile) {
          void get().compile();
        }
        return true;
      } catch (e) {
        if (e instanceof ProceduralCommitConflictError) {
          set({
            committing: false,
            conflict:
              "Commit conflict: the model changed elsewhere. Reload it to pick up the latest revision.",
          });
        } else {
          set({
            committing: false,
            conflict: e instanceof Error ? e.message : String(e),
          });
        }
        return false;
      }
    },
  };
};
