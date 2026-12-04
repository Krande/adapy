import { create } from 'zustand';

// `GroupInfo` keeps its semantic name — it still describes a single group.
// The store name moved to `SceneInfo*` because the panel that consumes it
// now spans both Stats and Groups sub-sections; groups are one part of the
// scene metadata, not the whole panel.
export interface GroupInfo {
  name: string;
  description?: string;
  members?: string[];
  type: 'design' | 'simulation';
  fe_object_type?: 'node' | 'element';
  parent_name: string;
  /** Storage key of the loaded file this group came from. Disambiguates
   * groups across multi-model overlays (shown in the picker, and scopes
   * the member-mesh lookup to the owning model's scene group). Absent
   * for streaming-FEA groups pushed by load_fea_streaming — there's
   * only ever one streaming model in the scene. */
  source?: string;
  /** A set of a streamed FEA result: its members are element (`EL{id}`) and node (`P{id}`) ids,
   * which are the result's objects, not names to look up in a model's hierarchy. */
  streamed?: boolean;
  /** A pop-out's copy of a group has no member list (it stays in the main window): this many. */
  member_count?: number;
}

// One kwarg in a utility's input form (mirrors the worker @utility spec).
export interface UtilityKwarg {
  // 'ref' renders a published-build (branch/commit) picker in the frontend.
  name: string;
  type: 'string' | 'int' | 'float' | 'bool' | 'enum' | 'ref';
  default?: string | number | boolean | null;
  description?: string;
  enum?: string[];
}

// A worker-advertised utility (from GET /api/config["utilities"]).
export interface UtilitySpec {
  name: string;
  description: string;
  kwargs: UtilityKwarg[];
  inputs: string[];
  affects: string[];
  returns: string;
}

// Result summary shown in the panel after a utility run.
export interface UtilityResult {
  legend?: { label: string; color: string; count?: number }[];
  summary?: Record<string, unknown>;
}

// `joints`, `clashes`, `connection` and `jointOverlays` name tabs that moved to the Connections
// panel: still accepted, and an opener that sets one is sent to that panel's tab
// (`layout/connectionsTabActions`' `redirectMovedSceneModes`). `measure` is the Measure tab.
export type SceneInfoMode = 'info' | 'source' | 'utilities' | 'section' | 'fem' | 'mesh' | 'joints' | 'clashes' | 'overlays' | 'connection' | 'jointOverlays' | 'measure' | 'sequences';

interface SceneInfoState {
  /** @deprecated The Scene panel's flag. Ask `isPanelOpen("core:scene")` (`@/viewer-core`); open and close it with `reveal` / `hide`. */
  show_scene_info_box: boolean;
  mode: SceneInfoMode;
  /** A plugin's tab of the Scene panel on show (a `scene-info` panel with `asTab`, by its id), in
   *  place of the tab `mode` names; null for core's. `setMode` clears it, so an opener of one of
   *  core's tabs lands there. */
  pluginTab: string | null;
  selectedGroup: GroupInfo | null;
  availableGroups: GroupInfo[];
  // Utilities panel state
  utilities: UtilitySpec[];
  selectedUtility: string | null;
  utilityKwargs: Record<string, string | number | boolean | null>;
  running: boolean;
  lastResult: UtilityResult | null;
  /** @deprecated Use `reveal("core:scene")` / `hide("core:scene")` from `@/viewer-core`, which the layout controls. */
  setShowSceneInfoBox: (show: boolean) => void;
  setMode: (mode: SceneInfoMode) => void;
  setPluginTab: (panelId: string | null) => void;
  setSelectedGroup: (group: GroupInfo | null) => void;
  setAvailableGroups: (groups: GroupInfo[]) => void;
  setUtilities: (u: UtilitySpec[]) => void;
  setSelectedUtility: (name: string | null) => void;
  setUtilityKwargs: (kw: Record<string, string | number | boolean | null>) => void;
  setRunning: (r: boolean) => void;
  setLastResult: (r: UtilityResult | null) => void;
  /** @deprecated Use `toggle("core:scene")` from `@/viewer-core`, which the layout controls. */
  toggle: () => void;
}

export const useSceneInfoStore = create<SceneInfoState>((set, get) => ({
  show_scene_info_box: false,
  mode: 'info',
  pluginTab: null,
  selectedGroup: null,
  availableGroups: [],
  utilities: [],
  selectedUtility: null,
  utilityKwargs: {},
  running: false,
  lastResult: null,
  setShowSceneInfoBox: (show) => set({ show_scene_info_box: show }),
  setMode: (mode) => set({ mode, pluginTab: null }),
  setPluginTab: (pluginTab) => set({ pluginTab }),
  setSelectedGroup: (group) => set({ selectedGroup: group }),
  setAvailableGroups: (groups) => set({ availableGroups: groups }),
  setUtilities: (utilities) => set({ utilities }),
  setSelectedUtility: (selectedUtility) => set({ selectedUtility }),
  setUtilityKwargs: (utilityKwargs) => set({ utilityKwargs }),
  setRunning: (running) => set({ running }),
  setLastResult: (lastResult) => set({ lastResult }),
  toggle: () => set((state) => ({ show_scene_info_box: !state.show_scene_info_box })),
}));
