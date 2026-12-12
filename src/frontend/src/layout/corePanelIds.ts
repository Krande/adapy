// The ids of core's own panels, apart from their catalogue (`./corePanels`,
// which imports the stores), so the dependency-free facade root can export them:
// a shell names core panels in its default layout without loading them.

/** The owner id core registers its panels under. */
export const CORE_PANEL_OWNER = "core";

/** Stable ids of core's panels. */
export const CORE_PANEL_IDS = {
  options: "core:options",
  tree: "core:tree",
  storage: "core:storage",
  serverInfo: "core:server-info",
  attributeSearch: "core:attribute-search",
  objectInfo: "core:object-info",
  scene: "core:scene",
  wsStatus: "core:ws-status",
  simulation: "core:simulation",
  feaTable: "core:fea-table",
  componentControls: "core:component-controls",
  cellbuilder: "core:cellbuilder",
  /** The procedural model's cells, lofts, openings and equipment, as a list of their own. */
  componentList: "core:component-list",
  equipmentAdmin: "core:equipment-admin",
  systemAdmin: "core:system-admin",
  /** What the page has logged (Ctrl+K "Console"). */
  console: "core:console",
  /** The last procedural compile's state and engine messages (Ctrl+K "Compile log"). */
  compileLog: "core:compile-log",
  admin: "core:admin",
  convert: "core:convert",
  /** Every viewer setting, one tab per section (Options' "Settings"). */
  settings: "core:settings",
  /** Simulation providers and the scope's simulation runs. */
  simulations: "core:simulations",
  /** The layers drawn over the model: a switch and an opacity slider each. */
  layers: "core:layers",
  /** The console of the run whose result is on screen: what its actors are doing, and its log. */
  runConsole: "core:run-console",
  /** The scene cameras and the animation timeline editor: keys, recording, stepping into a camera. */
  timeline: "core:timeline",
  /** FEM > Partition: the FEA partition of a joint (panes, journal, cells, faces, query). */
  partition: "core:partition",
  /** FEM > Partition's query: the picked entity, its adjacency and locator, notes, diagnostics. */
  partitionQuery: "core:partition-query",
  /** FEM > FEA Setup: assign boundary conditions, loads, couplings and export solver inputs. */
  feaSetup: "core:fea-setup",
} as const;

export type CorePanelId = (typeof CORE_PANEL_IDS)[keyof typeof CORE_PANEL_IDS];
