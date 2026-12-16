// Core's elements: the classic top bar's panels and the core tools, each with its job. ONE list,
// read by the classic top bar (`classicBarIds`), the Desktop UI's tool rail (`railToolsOf`) and the
// palette's Panels group (`panelElements`), so the three cannot drift apart.
//
// The order is the rail's: grouped by job (a rail draws a line where the job changes). The classic
// top bar keeps its own order (each panel's `toolbar.order`), as a placement orders its own slots.
//
// Every element here stands for a panel or a command core already registers, and takes its id:
// nothing new is registered for them. Dependency-free (ids and strings), so the facade can export
// it and a layout prototype can import it to build its own list from.

import type { ElementPlacement, ElementSpec } from "./elements";
import { CORE_COMMAND_IDS as C, cameraViewCommandId } from "./coreCommandIds";
import { CORE_PANEL_IDS as P } from "./corePanelIds";

/** Where a core panel can go: docked, floating, a rail or top-bar toggle, a phone sheet. */
const PANEL_PLACES: readonly ElementPlacement[] = ["dock", "float", "rail", "bar", "sheet"];
/** Where a core tool can go: a rail button, the marking menu, a bar. */
const TOOL_PLACES: readonly ElementPlacement[] = ["rail", "radial"];

type CoreElementInput = Pick<ElementSpec, "title" | "job" | "hint" | "reads" | "anchors">;

const panel = (id: string, e: CoreElementInput): ElementSpec => ({
  id,
  ...e,
  variants: { panel: { placements: PANEL_PLACES, panel: id } },
  defaults: { variant: "panel", state: "docked" },
  drives: [`panel:${id}`],
  mobile: { variant: "panel" },
});

const tool = (id: string, e: CoreElementInput): ElementSpec => ({
  id,
  ...e,
  variants: { button: { placements: TOOL_PLACES, command: id } },
  defaults: { variant: "button" },
  drives: [id],
});

export const CORE_ELEMENTS: readonly ElementSpec[] = [
  // Files
  tool(C.openFile, { title: "Open file", job: "files", hint: "Open a model from disk" }),
  panel(P.storage, { title: "Storage", job: "files", hint: "Browse, upload and convert the files of the scope", reads: ["scope", "models"] }),
  // Tree: what is loaded, what is selected and what is shown
  panel(P.tree, {
    title: "Selection tree",
    job: "tree",
    hint: "The loaded models as a tree; click a row to select it",
    reads: ["models", "selection", "visibility"],
    anchors: { filter: "the tree's filter field" },
  }),
  panel(P.attributeSearch, { title: "Attribute search", job: "tree", hint: "Search every collection by attribute", reads: ["models"] }),
  tool(C.selectAll, { title: "Select all", job: "tree", reads: ["selection"] }),
  tool(C.clearSelection, { title: "Clear selection", job: "tree", reads: ["selection"] }),
  tool(C.selectParent, { title: "Select parent", job: "tree", reads: ["selection"] }),
  tool(C.selectChild, { title: "Select child", job: "tree", reads: ["selection"] }),
  tool(C.selectPrevSibling, { title: "Select previous sibling", job: "tree", reads: ["selection"] }),
  tool(C.selectNextSibling, { title: "Select next sibling", job: "tree", reads: ["selection"] }),
  tool(C.hideSelected, { title: "Hide selected", job: "tree", reads: ["selection", "visibility"] }),
  tool(C.hideOthers, { title: "Hide others", job: "tree", reads: ["selection", "visibility"] }),
  tool(C.showAll, { title: "Show all", job: "tree", reads: ["visibility"] }),
  // Properties
  panel(P.objectInfo, { title: "Object info", job: "properties", hint: "The selected object's properties", reads: ["selection"] }),
  panel(P.scene, { title: "Scene info", job: "properties", hint: "Loaded models, view settings, measurements and sequences", reads: ["models"] }),
  panel(P.componentControls, { title: "Connections", job: "properties", hint: "The connections of the selected component", reads: ["selection"] }),
  // Tools: the camera, the display, building
  tool(C.fitAll, { title: "Fit all", job: "tools", reads: ["camera"] }),
  tool(C.fitSelection, { title: "Fit selection", job: "tools", reads: ["camera", "selection"] }),
  tool(C.resetCamera, { title: "Reset camera", job: "tools", reads: ["camera"] }),
  tool(cameraViewCommandId("isometric"), { title: "Isometric view", job: "tools", reads: ["camera"] }),
  tool(C.edges, { title: "Edges", job: "tools" }),
  panel(P.cellbuilder, { title: "Procedural cellbuilder", job: "tools", hint: "Build a procedural model" }),
  // Cut and measure
  tool(C.measure, { title: "Measure", job: "cut-measure", hint: "Distances, angles, paths and points", reads: ["tool"] }),
  tool(C.sectionToggle, { title: "Section", job: "cut-measure", hint: "Cut the model with a section plane", reads: ["section"] }),
  // Results
  panel(P.simulation, { title: "Simulation", job: "results", hint: "The loaded result: field, step, playback", reads: ["result"] }),
  panel(P.simulations, { title: "Simulations", job: "results", hint: "Simulation providers and the scope's runs", reads: ["result", "scope"] }),
  tool(C.colorLegend, { title: "Colour legend", job: "results", reads: ["result"] }),
  tool(C.dataDock, { title: "Result data", job: "results", reads: ["result", "selection"] }),
  tool(C.feaClearIsolation, { title: "Clear set isolation", job: "results", reads: ["result", "visibility"] }),
  // History
  tool(C.undo, { title: "Undo", job: "tools", reads: ["history"] }),
  tool(C.redo, { title: "Redo", job: "tools", reads: ["history"] }),
  // Commands: the settings drawer
  panel(P.options, { title: "Options", job: "commands", hint: "Settings and the way to the full Settings window" }),
  // Status: the connection menu at the end of the classic top bar (a menu, not a dock or rail panel)
  {
    id: P.wsStatus,
    title: "Connection",
    job: "status",
    hint: "The viewer's connection to its server",
    variants: { menu: { placements: ["bar"], panel: P.wsStatus } },
    defaults: { variant: "menu" },
    reads: ["connection"],
    mobile: { variant: "menu" },
  },
];

/** Core's element ids, in list order. */
export const CORE_ELEMENT_IDS: readonly string[] = CORE_ELEMENTS.map((e) => e.id);
