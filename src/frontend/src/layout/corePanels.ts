// The catalogue of core's own panels: every panel the classic UI offers, in one
// readable list, each bound to the visibility flag it already has.
//
// The list used to exist only implicitly, as the toggle buttons and render
// conditions of a hand-written tree (since removed). This file states it once,
// and the layout host's classic preset (`./presets/classic`) renders the
// classic UI from it. Tests pin the catalogue to what that tree offered
// (`__tests__/layout/corePanels.test.ts`, `classicPreset.test.ts`).
//
// Each entry is an ADAPTER over today's component and flag, not a new panel:
//
//   * `body` loads the existing component, frame and all (`frame: "own"`), so
//     the classic preset mounts it without a visible change; `content` loads the
//     same panel's content without that frame, for a host that draws its own.
//   * `binding` reads and writes the existing flag, through the store's own
//     action where there is one.
//   * `available` mirrors the condition under which the classic UI offers the panel
//     (its button's `hidden`, or its render guard), read from the stores' current
//     state.
//
// Unlike `./registry`, this module imports the stores (zustand) and the runtime
// config, so it is NOT on the dependency-free facade root; it is registered at
// bootstrap by `@/plugins` `loadPlugins()`, and on first use by `./panelActions`.

import type React from "react";

import { runtime } from "@/runtime/config";
import { useAnimationStore } from "@/state/animationStore";
import { useAssetBrowserStore } from "@/state/assetBrowserStore";
import { hasEmbeddedDoc, useCellBuilderStore } from "@/state/cellBuilderStore";
import { useComponentControlsStore } from "@/state/componentControlsStore";
import { useConnectionsOfferStore } from "@/state/connectionsOfferStore";
import { useConsoleLogStore } from "@/state/consoleLogStore";
import { useCompileLogPanelStore } from "@/state/compileLogPanelStore";
import { useEquipmentCatalogStore } from "@/state/equipmentCatalogStore";
import { useFeaAnimationStore } from "@/state/feaAnimationStore";
import { useFemConceptsStore } from "@/state/femConceptsStore";
import { useObjectInfoStore } from "@/state/objectInfoStore";
import { useOptionsStore } from "@/state/optionsStore";
import { useSceneInfoStore } from "@/state/sceneInfoStore";
import { SEARCH_WINDOW_TITLE, useSearchWindowStore } from "@/state/searchWindowStore";
import { useServerInfoStore } from "@/state/serverInfoStore";
import { simulationsOffered, useSimulationStore } from "@/state/simulationStore";
import { useTableNavStore } from "@/state/tableNavStore";
import { useTreeViewStore } from "@/state/treeViewStore";
import { useViewerPanelStore, type ViewerPanel } from "@/state/viewerPanelStore";
import { useWebsocketStatusStore } from "@/state/websocketStatusStore";
import {
  feModelLoaded,
  hasFemConcepts,
  simulationButtonShown,
} from "@/components/simulation/simPanelTabs";
import AttributeSearchIcon from "@/components/icons/AttributeSearchIcon";
import CellBuilderIcon from "@/components/icons/CellBuilderIcon";
import ComponentIcon from "@/components/icons/ComponentIcon";
import InfoIcon from "@/components/icons/InfoIcon";
import SceneIcon from "@/components/icons/SceneIcon";
import ServerIcon from "@/components/icons/ServerIcon";
import SimulationRunsIcon from "@/components/icons/SimulationRunsIcon";
import StorageIcon from "@/components/icons/StorageIcon";
import ToggleControlsIcon from "@/components/icons/AnimationControlToggle";
import TreeViewIcon from "@/components/icons/TreeViewIcon";

import LayersIcon from "@/components/icons/LayersIcon";
import { layerCount, subscribeLayers } from "@/state/layerRegistry";
import { useLayersPanelStore } from "@/state/layersPanelStore";
import { playbackClock } from "@/state/playbackClock";
import { useRunConsoleStore } from "@/state/runConsoleStore";
import { useTimelinePanelStore } from "@/state/animation/timelinePanelStore";
import { usePartitionPanelStore } from "@/state/partition/partitionPanelStore";
import { useFeaSetupPanelStore } from "@/state/feaSetup/feaSetupPanelStore";
import { bindStoreFlag, watchStores } from "./bindings";
import { CLASSIC_PRESET_ID, CLASSIC_ZONES } from "./layout";
import type { PanelBinding, PanelBodyLoader, PanelPlacement, PanelProps, PanelSpec } from "./panel";
import { getPanel, registerPanel } from "./registry";
import { isMirroredWindow } from "./sceneActions";
import { Mode } from "./modes";
import { activeModeOpens, activeShellMode, builderPresence, subscribeShellModes } from "./shellModes";

import { CORE_PANEL_IDS, CORE_PANEL_OWNER, type CorePanelId } from "./corePanelIds";

export { CORE_PANEL_IDS, CORE_PANEL_OWNER, type CorePanelId };

/**
 * A panel's classic component (its content in its classic frame), or its
 * content alone. Loaded THROUGH the classic shell module (`@/app`, a chunk of its
 * own already), which resolves it from its own module graph -- statically
 * imported there, or lazily from inside it for the panels the classic UI has
 * always code-split. A dynamic import from here straight to a panel module would
 * give the bundler a second way to reach it that does not pass the shell, and it
 * would split everything the two share into chunks of their own. See
 * `./classicBodies`.
 */
function classicBody(id: CorePanelId): PanelBodyLoader {
  return () => import("@/app").then((m) => m.loadClassicPanel(id, "body"));
}

function classicContent(id: CorePanelId): PanelBodyLoader {
  return () => import("@/app").then((m) => m.loadClassicPanel(id, "content"));
}

/** The stores the Simulation button's condition reads (plus shell mode changes). */
const watchSimulation = (cb: () => void): (() => void) => {
  const offStores = watchStores(useAnimationStore, useFeaAnimationStore, useFemConceptsStore)(cb);
  const offModes = subscribeShellModes(cb);
  return () => {
    offStores();
    offModes();
  };
};

const isInPartitionOrSetup = () => {
  const m = activeShellMode();
  return m === Mode.FemPartition || m === Mode.FemSetup;
};

const isInFeaSubtab = () => {
  const m = activeShellMode();
  return m === Mode.FemPartition || m === Mode.FemSetup || m === Mode.FemResults;
};

/** A placement in the classic preset. */
const classic = (p: PanelPlacement) => ({ [CLASSIC_PRESET_ID]: p });
const column = (order: number) => classic({ zone: CLASSIC_ZONES.menuColumn, order });

// The conditions the classic UI gates its buttons and panels on, as plain reads.
const proceduralActive = () => {
  const s = useCellBuilderStore.getState();
  return s.active !== null || hasEmbeddedDoc(s);
};
const simulationOffered = () => {
  const fea = useFeaAnimationStore.getState();
  return simulationButtonShown({
    hasAnimation: useAnimationStore.getState().hasAnimation,
    sessionActive: fea.sessionActive,
    feModel: feModelLoaded({
      manifest: fea.manifest,
      femHasConcepts: hasFemConcepts(useFemConceptsStore.getState()),
    }),
  });
};

/** A run's result is on screen: the run is named and something timed is on the playback clock. */
const runConsoleOffered = () => useRunConsoleStore.getState().run !== null && playbackClock.state().tracks > 0;
/** Notifies when that changed, not on every tick of the clock. */
const watchRunConsole = (cb: () => void): (() => void) => {
  let was = runConsoleOffered();
  const check = () => {
    const now = runConsoleOffered();
    if (now !== was) {
      was = now;
      cb();
    }
  };
  const offStore = useRunConsoleStore.subscribe(check);
  const offClock = playbackClock.subscribe(check);
  return () => {
    offStore();
    offClock();
  };
};

/** An in-viewer window: admin or convert, one at a time unless the layout lets both float. */
function viewerWindowBinding(panel: ViewerPanel): PanelBinding {
  return bindStoreFlag(
    useViewerPanelStore,
    (s) => s.shown.includes(panel),
    (open, s) => {
      if (open) s.openPanel(panel);
      else if (s.shown.includes(panel)) s.closePanel(panel);
    },
  );
}

/**
 * Core's panels, in the classic UI's top-bar order and then the rest. Built on
 * call (not at module load) so importing this module touches no store.
 */
export function corePanelSpecs(): PanelSpec[] {
  return [
    {
      id: CORE_PANEL_IDS.options,
      title: "Options",
      aliases: ["options menu", "toggle options drawer", "account"],
      hint: "Account, Settings and shortcut keys",
      shortcut: "Shift+Q",
      body: classicBody(CORE_PANEL_IDS.options),
      content: classicContent(CORE_PANEL_IDS.options),
      binding: bindStoreFlag(
        useOptionsStore,
        (s) => s.isOptionsVisible,
        (open, s) => s.setIsOptionsVisible(open),
      ),
      placement: column(10),
      toolbar: { order: 10 },
    },
    {
      id: CORE_PANEL_IDS.tree,
      title: "Selection tree",
      // "Outliner" is what more than one shell has called this panel for display; findable by
      // either name even where a shell's own override title wins (basePanelTitle covers the
      // other direction -- this panel's OWN registered title staying findable under a rename).
      aliases: ["outliner", "show selection tree", "hide selection tree"],
      icon: TreeViewIcon,
      hint: "The loaded models, part by part",
      shortcut: "Shift+T",
      body: classicBody(CORE_PANEL_IDS.tree),
      content: classicContent(CORE_PANEL_IDS.tree),
      binding: bindStoreFlag(
        useTreeViewStore,
        (s) => !s.isTreeCollapsed,
        (open, s) => s.setIsTreeCollapsed(!open),
      ),
      watch: subscribeShellModes,
      available: () => !isInPartitionOrSetup(),
      // Kept mounted once opened, as the classic drawer is: reopening must not rebuild the tree.
      // In a pop-out window it shows the main window's tree (`core:scene-tree`) and acts there.
      capabilities: { stackable: false, keepAlive: true, mirrored: true },
      constraints: { requiresViewerProvider: true },
      placement: classic({ zone: CLASSIC_ZONES.tree, order: 10 }),
      toolbar: { order: 20 },
      // Scene / Systems / Sources -- the asset browser's own tab strip (`AssetBrowser.tsx`),
      // drawn INSIDE this panel, not a panel of its own. Systems and Sources only actually show
      // as tabs in REST mode (`AssetBrowser`'s own `assetsTabAvailable`); Sources also loads
      // models into a scene a mirrored (pop-out) window does not have.
      tabs: [
        { id: "files", label: "Scene" },
        { id: "systems", label: "Systems", available: () => runtime.isRestMode() },
        {
          id: "assets",
          label: "Sources",
          aliases: ["assets", "storage browser", "providers"],
          available: () => runtime.isRestMode() && !isMirroredWindow(),
        },
      ],
      selectTab: (tabId) => {
        if (tabId === "files" || tabId === "systems" || tabId === "assets") {
          useAssetBrowserStore.getState().setTab(tabId);
        } else {
          console.warn(`[layout] Selection tree panel: unknown tab "${tabId}"`);
        }
      },
    },
    {
      id: CORE_PANEL_IDS.storage,
      title: "Storage",
      aliases: ["files", "models", "project"],
      icon: StorageIcon,
      hint: "The files of this scope",
      body: classicBody(CORE_PANEL_IDS.storage),
      content: classicContent(CORE_PANEL_IDS.storage),
      binding: bindStoreFlag(
        useServerInfoStore,
        (s) => s.showServerInfoBox,
        (open, s) => s.setShowServerInfoBox(open),
      ),
      available: (env) => env.restMode !== false,
      constraints: { requiresRest: true },
      placement: column(20),
      toolbar: { order: 40 },
    },
    {
      // The same flag as Storage, on the desktop/websocket viewer, which has no
      // button for it: the classic column renders this box instead of the storage browser.
      id: CORE_PANEL_IDS.serverInfo,
      title: "Server info",
      icon: ServerIcon,
      body: classicBody(CORE_PANEL_IDS.serverInfo),
      content: classicContent(CORE_PANEL_IDS.serverInfo),
      binding: bindStoreFlag(
        useServerInfoStore,
        (s) => s.showServerInfoBox,
        (open, s) => s.setShowServerInfoBox(open),
      ),
      available: (env) => env.restMode !== true,
      placement: column(20),
    },
    {
      id: CORE_PANEL_IDS.attributeSearch,
      title: SEARCH_WINDOW_TITLE,
      icon: AttributeSearchIcon,
      hint: SEARCH_WINDOW_TITLE,
      body: classicBody(CORE_PANEL_IDS.attributeSearch),
      content: classicContent(CORE_PANEL_IDS.attributeSearch),
      binding: bindStoreFlag(
        useSearchWindowStore,
        (s) => s.open,
        (open, s) => (open ? s.show() : s.hide()),
      ),
      watch: subscribeShellModes,
      available: (env) => env.restMode !== false && !isInPartitionOrSetup(),
      constraints: { requiresRest: true },
      placement: classic({ zone: CLASSIC_ZONES.float, order: 10 }),
      toolbar: { order: 50 },
    },
    {
      id: CORE_PANEL_IDS.objectInfo,
      title: "Object info",
      icon: InfoIcon,
      aliases: ["selected object info", "toggle object info"],
      hint: "The selected object: its name, properties and actions",
      body: classicBody(CORE_PANEL_IDS.objectInfo),
      content: classicContent(CORE_PANEL_IDS.objectInfo),
      binding: bindStoreFlag(
        useObjectInfoStore,
        (s) => s.show_info_box,
        // The store's only writer is its toggle, which is what the button calls.
        (open, s) => {
          if (s.show_info_box !== open) s.toggle();
        },
      ),
      // In a pop-out window it shows the main window's selection (`windowMirrorCore`).
      capabilities: { mirrored: true },
      placement: column(30),
      toolbar: { order: 60 },
    },
    {
      id: CORE_PANEL_IDS.scene,
      title: "Scene info",
      icon: SceneIcon,
      aliases: ["toggle scene info"],
      hint: "The loaded models, groups and measurements",
      body: classicBody(CORE_PANEL_IDS.scene),
      content: classicContent(CORE_PANEL_IDS.scene),
      binding: bindStoreFlag(
        useSceneInfoStore,
        (s) => s.show_scene_info_box,
        (open, s) => s.setShowSceneInfoBox(open),
      ),
      watch: subscribeShellModes,
      available: () => !isInPartitionOrSetup(),
      // In a pop-out window: the Model tab -- loaded models, take-off, groups, selection boxes
      // (`core:scene-info`); the tabs that act on the scene stay in the main window.
      capabilities: { mirrored: true },
      placement: column(40),
      toolbar: { order: 70 },
      // The animated sequences, a tab of this panel in every mode (`sceneTabs`' `ALWAYS_OFFERED`):
      // the palette's "Sequences" opens the panel on it from anywhere.
      tabs: [{ id: "sequences", label: "Sequences", aliases: ["animated sequences", "recordings", "record sequence"] }],
      selectTab: (tabId) => {
        if (tabId === "sequences") useSceneInfoStore.getState().setMode("sequences");
        else console.warn(`[layout] Scene panel: unknown tab "${tabId}"`);
      },
    },
    {
      id: CORE_PANEL_IDS.wsStatus,
      title: "Connection",
      hint: "Viewer connection status",
      body: classicBody(CORE_PANEL_IDS.wsStatus),
      content: classicContent(CORE_PANEL_IDS.wsStatus),
      binding: bindStoreFlag(
        useWebsocketStatusStore,
        (s) => s.showInfoBox,
        (open, s) => s.setShowInfoBox(open),
      ),
      available: (env) => env.restMode !== true && env.websocketDeactivated !== true,
      placement: column(50),
      toolbar: { order: 1000 },
    },
    {
      id: CORE_PANEL_IDS.simulation,
      title: "Simulation",
      icon: ToggleControlsIcon,
      aliases: ["toggle simulation panel"],
      hint: "The result on show: fields, steps and playback",
      body: classicBody(CORE_PANEL_IDS.simulation),
      content: classicContent(CORE_PANEL_IDS.simulation),
      watch: watchSimulation,
      binding: bindStoreFlag(
        useAnimationStore,
        (s) => s.isControlsVisible,
        (open, s) => s.setIsControlsVisible(open),
      ),
      available: () => simulationOffered() && !isInPartitionOrSetup(),
      // In a pop-out window it shows the main window's result session and drives it (core:fea-controls).
      capabilities: { mirrored: true },
      constraints: { requiresCanvas: true },
      placement: column(60),
      toolbar: { order: 80 },
    },
    {
      // The data table, toggled from inside the Simulation panel.
      id: CORE_PANEL_IDS.feaTable,
      title: "Result data",
      body: classicBody(CORE_PANEL_IDS.feaTable),
      content: classicContent(CORE_PANEL_IDS.feaTable),
      watch: watchSimulation,
      binding: bindStoreFlag(
        useTableNavStore,
        (s) => s.isPanelOpen,
        (open, s) => s.setPanelOpen(open),
      ),
      available: () => simulationOffered() && !isInPartitionOrSetup(),
      // In a pop-out window it lists rows the main window sends (core:fea-table).
      capabilities: { keepAlive: true, stackable: false, mirrored: true },
      placement: classic({ zone: CLASSIC_ZONES.menuColumn, parent: CORE_PANEL_IDS.simulation, as: "section" }),
    },
    {
      // Connections: the connection builder (it replaced the baked-spec "Connection components"
      // panel), the joint workflow that was the Scene panel's Joints group (Clashes, Overlays,
      // Review) and the plugins' tabs beside them. Offered wherever one of its tabs is: the
      // builder on `ada dev connections` and wherever the scope offers specs, a plugin's tab, the
      // joints review while there are joints -- and Clashes and Overlays always, so the panel is
      // always offered and reads no state to say so (no `watch`). It used to be offered only for
      // the builder or a plugin's tab: `connectionBuilderOffered() || hasConnectionBuilderTabs()`.
      id: CORE_PANEL_IDS.componentControls,
      title: "Connections",
      icon: ComponentIcon,
      aliases: ["toggle connections", "connection components", "connection builder"],
      hint: "The connections of the model",
      body: classicBody(CORE_PANEL_IDS.componentControls),
      content: classicContent(CORE_PANEL_IDS.componentControls),
      binding: bindStoreFlag(
        useComponentControlsStore,
        (s) => s.isVisible,
        (open, s) => s.setIsVisible(open),
      ),
      watch: subscribeShellModes,
      available: () => connectionsPanelOffered() && !isInFeaSubtab(),
      placement: column(70),
      toolbar: { order: 90 },
    },
    {
      id: CORE_PANEL_IDS.cellbuilder,
      title: "Procedural cellbuilder",
      icon: CellBuilderIcon,
      aliases: ["toggle procedural cellbuilder panel", "cell builder"],
      hint: "Build a model from spaces and equipment",
      body: classicBody(CORE_PANEL_IDS.cellbuilder),
      content: classicContent(CORE_PANEL_IDS.cellbuilder),
      watch: (cb) => {
        const stores = watchStores(useCellBuilderStore)(cb);
        const modes = subscribeShellModes(cb);
        return () => {
          stores();
          modes();
        };
      },
      binding: bindStoreFlag(
        useCellBuilderStore,
        (s) => s.panelVisible,
        (open, s) => s.setPanelVisible(open),
      ),
      // Also with no model in a mode where the procedural model is edited (`ModeBehaviour.builder:
      // "edit"`), or one that opens the panel at the start: the panel is where one is started. Core's
      // own UI (no modes) offers it with a model loaded, as it always has.
      available: () => proceduralActive() || (activeShellMode() !== null && builderPresence() === "edit") || activeModeOpens(CORE_PANEL_IDS.cellbuilder),
      constraints: { requiresCanvas: true },
      placement: column(80),
      toolbar: { order: 100 },
    },
    {
      // The builder's "Cells & equipment" list on its own, for a shell that docks it apart from the
      // builder. Offered with a procedural model; no top-bar button.
      id: CORE_PANEL_IDS.componentList,
      title: "Cells & equipment",
      icon: CellBuilderIcon,
      hint: "Toggle the procedural component list",
      body: classicBody(CORE_PANEL_IDS.componentList),
      content: classicContent(CORE_PANEL_IDS.componentList),
      watch: watchStores(useCellBuilderStore),
      binding: bindStoreFlag(
        useCellBuilderStore,
        (s) => s.componentListVisible,
        (open, s) => s.setComponentListVisible(open),
      ),
      available: () => proceduralActive(),
      constraints: { requiresCanvas: true },
      placement: column(85),
    },
    {
      // Opened contextually (an equipment's "Edit properties"); no top-bar button.
      id: CORE_PANEL_IDS.equipmentAdmin,
      title: "Equipment catalog",
      body: classicBody(CORE_PANEL_IDS.equipmentAdmin),
      content: classicContent(CORE_PANEL_IDS.equipmentAdmin),
      watch: watchStores(useCellBuilderStore),
      binding: bindStoreFlag(
        useEquipmentCatalogStore,
        (s) => s.equipmentPanelOpen,
        // Through the toggle, so opening refreshes the list as it always has.
        (open, s) => {
          if (s.equipmentPanelOpen !== open) s.toggleEquipmentPanel();
        },
      ),
      available: () => proceduralActive(),
      placement: column(90),
    },
    {
      id: CORE_PANEL_IDS.systemAdmin,
      title: "System catalog",
      body: classicBody(CORE_PANEL_IDS.systemAdmin),
      content: classicContent(CORE_PANEL_IDS.systemAdmin),
      watch: watchStores(useCellBuilderStore),
      binding: bindStoreFlag(
        useEquipmentCatalogStore,
        (s) => s.systemPanelOpen,
        (open, s) => {
          if (s.systemPanelOpen !== open) s.toggleSystemPanel();
        },
      ),
      available: () => proceduralActive(),
      placement: column(100),
    },
    {
      // What the page has logged. Off by default, no top-bar button: found with Ctrl+K ("Console")
      // or View > Panels. It opens in a window of its own (the log needs room), dockable from there.
      id: CORE_PANEL_IDS.console,
      title: "Console",
      hint: "Toggle the browser console log",
      aliases: ["log", "browser console", "errors"],
      body: classicBody(CORE_PANEL_IDS.console),
      content: classicContent(CORE_PANEL_IDS.console),
      binding: bindStoreFlag(
        useConsoleLogStore,
        (s) => s.isVisible,
        (open, s) => s.setIsVisible(open),
      ),
      available: () => true,
      // The log scrolls within the room the panel is given.
      capabilities: { fill: true },
      placement: classic({
        zone: CLASSIC_ZONES.menuColumn,
        order: 110,
        startFloated: true,
        float: { w: 640, h: 380 },
        floatAt: { right: 12, top: 96, maxHeight: 0.6 },
      }),
    },
    {
      // The last procedural compile: its state and the engine's messages, fed by core's compile job
      // runner (the builder's store). No top-bar button: Ctrl+K ("Compile log") or View > Panels.
      // It starts in a window over the view, as the Console does, and docks like any panel.
      id: CORE_PANEL_IDS.compileLog,
      title: "Compile log",
      hint: "Toggle the procedural compile log",
      aliases: ["engine log", "build log", "compile errors"],
      body: classicBody(CORE_PANEL_IDS.compileLog),
      content: classicContent(CORE_PANEL_IDS.compileLog),
      binding: bindStoreFlag(
        useCompileLogPanelStore,
        (s) => s.panelOpen,
        (open, s) => s.setPanelOpen(open),
      ),
      watch: subscribeShellModes,
      available: () => !isInFeaSubtab(),
      capabilities: { fill: true },
      placement: classic({
        zone: CLASSIC_ZONES.menuColumn,
        order: 115,
        startFloated: true,
        float: { w: 560, h: 360 },
        floatAt: { right: 12, top: 120, maxHeight: 0.6 },
      }),
    },
    {
      // The in-viewer admin window (Options' "Admin panel", Shift+P).
      id: CORE_PANEL_IDS.admin,
      title: "Admin panel",
      shortcut: "Shift+P",
      // Embedded, on the tab the viewer-panel store asks for, as the in-viewer window shows it.
      body: classicBody(CORE_PANEL_IDS.admin),
      binding: viewerWindowBinding("admin"),
      available: (env) => env.restMode !== false,
      constraints: { requiresRest: true, exclusiveGroup: "classic.viewer-window" },
      content: classicContent(CORE_PANEL_IDS.admin),
      placement: classic({ zone: CLASSIC_ZONES.window, order: 10, float: { w: 1100, h: 720 } }),
      // The classic chrome is the window host's, not the admin panel's own.
      frame: "host",
    },
    {
      id: CORE_PANEL_IDS.convert,
      title: "Convert files",
      aliases: ["adapy converter", "converter"],
      body: classicBody(CORE_PANEL_IDS.convert),
      binding: viewerWindowBinding("convert"),
      available: (env) => env.restMode !== false,
      constraints: { requiresRest: true, exclusiveGroup: "classic.viewer-window" },
      content: classicContent(CORE_PANEL_IDS.convert),
      placement: classic({ zone: CLASSIC_ZONES.window, order: 20, float: { w: 1100, h: 720 } }),
      frame: "host",
    },
    {
      // Every viewer setting, one tab per section (Options' "Settings"). Not REST-only: the
      // desktop/websocket viewer has settings too (the REST-only sections hide themselves).
      id: CORE_PANEL_IDS.settings,
      title: "Settings",
      body: classicBody(CORE_PANEL_IDS.settings),
      binding: viewerWindowBinding("settings"),
      available: () => true,
      constraints: { exclusiveGroup: "classic.viewer-window" },
      content: classicContent(CORE_PANEL_IDS.settings),
      placement: classic({ zone: CLASSIC_ZONES.window, order: 30, float: { w: 820, h: 640 } }),
      frame: "host",
    },
    {
      // Simulation providers and the scope's runs. Offered once the server lists a provider, or
      // the open scope has runs the caller may see (both fetched at sign-in, the runs again on
      // every scope switch: AuthGate, state/simulationScopeSync) -- so runs whose provider has no
      // worker online can still be replayed, and a deployment with neither shows no button for it.
      id: CORE_PANEL_IDS.simulations,
      // "Simulation runs", beside "Simulation" (the result on show).
      title: "Simulation runs",
      icon: SimulationRunsIcon,
      aliases: ["simulations", "toggle simulations panel"],
      hint: "The simulation jobs of this scope, and what can be simulated",
      body: classicBody(CORE_PANEL_IDS.simulations),
      content: classicContent(CORE_PANEL_IDS.simulations),
      watch: (cb) => {
        const offStore = watchStores(useSimulationStore)(cb);
        const offModes = subscribeShellModes(cb);
        return () => {
          offStore();
          offModes();
        };
      },
      binding: bindStoreFlag(
        useSimulationStore,
        (s) => s.panelOpen,
        (open, s) => s.setPanelOpen(open),
      ),
      available: (env) => env.restMode !== false && simulationsOffered(useSimulationStore.getState()) && !isInPartitionOrSetup(),
      // Its plugin sections are given a plugin context, which reads the viewer's stores.
      constraints: { requiresRest: true, requiresViewerProvider: true },
      placement: column(110),
      toolbar: { order: 110 },
    },
    {
      // The layers drawn over the model (state/layerRegistry). Offered while something has
      // registered one. It has no button in the top bar: what draws layers opens it from beside
      // what it shows (a button of the playback transport, say), and it is in the palette and
      // the panel menus like any panel.
      id: CORE_PANEL_IDS.layers,
      title: "Layers",
      icon: LayersIcon,
      hint: "Toggle layers panel",
      body: classicBody(CORE_PANEL_IDS.layers),
      content: classicContent(CORE_PANEL_IDS.layers),
      watch: subscribeLayers,
      binding: bindStoreFlag(
        useLayersPanelStore,
        (s) => s.panelOpen,
        (open, s) => s.setPanelOpen(open),
      ),
      available: () => layerCount() > 0,
      constraints: { requiresCanvas: true },
      placement: column(120),
    },
    {
      // The console of the run whose result is on screen (state/runConsoleStore). No top-bar
      // button: the playback transport's "Console" button opens it. It starts in a window over
      // the top right of the view, where it was drawn before it was a panel, and is the user's
      // to dock or stack from there.
      id: CORE_PANEL_IDS.runConsole,
      title: "Run console",
      hint: "Toggle the console of the run on screen",
      body: classicBody(CORE_PANEL_IDS.runConsole),
      content: classicContent(CORE_PANEL_IDS.runConsole),
      watch: watchRunConsole,
      binding: bindStoreFlag(
        useRunConsoleStore,
        (s) => s.shown,
        (open, s) => s.setShown(open),
      ),
      available: () => runConsoleOffered(),
      // The log scrolls within the room the panel is given.
      capabilities: { fill: true },
      constraints: { requiresCanvas: true },
      placement: classic({
        zone: CLASSIC_ZONES.menuColumn,
        order: 130,
        startFloated: true,
        float: { w: 440, h: 480 },
        floatAt: { right: 12, top: 56, maxHeight: 0.62 },
      }),
    },
    {
      // The scene cameras and the animation timeline editor (components/timeline). Offered with a
      // view: a camera is made from it. No top-bar button: the palette, the panel menus and the
      // Animation shortcuts open it. It starts in a window over the view, wide, as a timeline is.
      id: CORE_PANEL_IDS.timeline,
      title: "Timeline",
      hint: "Toggle the cameras and animation timeline",
      body: classicBody(CORE_PANEL_IDS.timeline),
      content: classicContent(CORE_PANEL_IDS.timeline),
      binding: bindStoreFlag(
        useTimelinePanelStore,
        (s) => s.panelOpen,
        (open, s) => s.setPanelOpen(open),
      ),
      watch: subscribeShellModes,
      available: () => !isInFeaSubtab(),
      capabilities: { fill: true },
      constraints: { requiresCanvas: true },
      placement: classic({
        zone: CLASSIC_ZONES.menuColumn,
        order: 140,
        startFloated: true,
        float: { w: 760, h: 340 },
        floatAt: { right: 12, top: 56, maxHeight: 0.6 },
      }),
    },
    {
      // FEM > Partition (components/partition): the FEA partition of a joint, with its own panes
      // (Input | partitioned solid | hex mesh), journal, cell and face lists and query. The Desktop
      // UI docks it in its Partition mode; elsewhere it is in the panel column.
      id: CORE_PANEL_IDS.partition,
      title: "Partition",
      hint: "Toggle the FEA partition panel",
      body: classicBody(CORE_PANEL_IDS.partition),
      content: classicContent(CORE_PANEL_IDS.partition),
      binding: bindStoreFlag(
        usePartitionPanelStore,
        (s) => s.panelOpen,
        (open, s) => s.setPanelOpen(open),
      ),
      watch: subscribeShellModes,
      available: () => activeShellMode() === null || activeShellMode() === Mode.FemPartition,
      // Kept mounted while its dock is collapsed: it holds the panes and their binding.
      capabilities: { fill: true, keepAlive: true },
      constraints: { requiresCanvas: true },
      placement: column(150),
    },
    {
      // FEM > Partition's query (components/partition/QueryPanel): what is picked, its adjacency,
      // locator, note and the diagnostics. A panel of its own so it docks, floats and moves like
      // Object info; the Desktop UI stacks it under Object info in the Partition mode.
      id: CORE_PANEL_IDS.partitionQuery,
      title: "Query",
      hint: "Toggle the partition query panel",
      body: classicBody(CORE_PANEL_IDS.partitionQuery),
      content: classicContent(CORE_PANEL_IDS.partitionQuery),
      binding: bindStoreFlag(
        usePartitionPanelStore,
        (s) => s.queryOpen,
        (open, s) => s.setQueryOpen(open),
      ),
      watch: subscribeShellModes,
      available: () => activeShellMode() === null || activeShellMode() === Mode.FemPartition,
      capabilities: { fill: true },
      placement: column(151),
    },
    {
      // FEM > FEA Setup (components/feaSetup): assign boundary conditions, loads and couplings on
      // mesh entities or partitioned/adjusted geometry, with a unified viewport and solver export.
      id: CORE_PANEL_IDS.feaSetup,
      title: "FEA Setup",
      hint: "Toggle the FEA setup panel (loads, boundary conditions, couplings)",
      body: classicBody(CORE_PANEL_IDS.feaSetup),
      content: classicContent(CORE_PANEL_IDS.feaSetup),
      binding: bindStoreFlag(
        useFeaSetupPanelStore,
        (s) => s.panelOpen,
        (open, s) => s.setPanelOpen(open),
      ),
      watch: subscribeShellModes,
      available: () => activeShellMode() === null || activeShellMode() === Mode.FemSetup,
      capabilities: { fill: true, keepAlive: true },
      constraints: { requiresCanvas: true },
      placement: column(152),
    },
  ];
}

/** Whether the connection builder itself is offered here: on `ada dev connections`, or where the
 *  scope offers specs. The Connections panel is offered without it, for its other tabs. */
export function connectionBuilderOffered(): boolean {
  return runtime.devConnections() || useConnectionsOfferStore.getState().offered;
}

/** Whether the Connections panel is offered: it has a tab to show. Its Clashes and Overlays tabs
 *  are always offered (`components/component_view/connectionsTabs`), so it always is; the builder,
 *  a plugin's tab and the joints review only add tabs to it. */
export function connectionsPanelOffered(): boolean {
  return true;
}

/** The facts `available` reads, from the runtime config. */
export function corePanelEnv(): { restMode: boolean; websocketDeactivated: boolean } {
  return { restMode: runtime.isRestMode(), websocketDeactivated: runtime.websocketDeactivated() };
}

/**
 * Register core's panels. Idempotent: the bootstrap calls it, and so does
 * `./panelActions` before its first intent, so a caller never finds the
 * catalogue empty.
 */
export function registerCorePanels(): void {
  if (getPanel(CORE_PANEL_IDS.options)) return;
  for (const spec of corePanelSpecs()) registerPanel(spec, CORE_PANEL_OWNER);
}
