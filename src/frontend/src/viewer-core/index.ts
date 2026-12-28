// `@/viewer-core` — the stable surface a UI shell is allowed to depend on.
//
// WHY THIS EXISTS
// ---------------
// A UI shell (see `@/plugins/uiShells`) replaces the whole viewer UI. Without a
// named contract it would import whatever core file it happened to need, and
// every internal rename would become a breaking change for an out-of-tree UI
// repo we cannot grep. This facade turns that implicit, unbounded coupling into
// an explicit one: a shell imports ONLY from `@/viewer-core*`, and everything it
// depends on is listed here in one reviewable file.
//
// It is a CURATED RE-EXPORT BARREL, not a new abstraction layer. Nothing is
// wrapped, adapted or re-implemented — core's own modules are the
// implementation, and this file is the promise about which of them are public.
// That is deliberate: wrapping the viewer would mean refactoring exactly the
// files a UI rewrite is already churning, for no gain in swappability.
//
// THE ENTRY POINTS, split by dependency weight — so a canvas-less shell profile
// (a /convert or /admin page) does not drag the 3D + FEA code into its chunk,
// and a plugin that merely declares itself stays testable without a DOM:
//
//   `@/viewer-core`          this file. DEPENDENCY-FREE: the contract version,
//                            plugin declaration + every slot type, the
//                            UI-shell registry APIs, and the panel registry
//                            and panel intents. Imports no DOM, no store,
//                            no three — so `node --test` can import it, which is
//                            the same property `@/plugins/registry` is written
//                            for and the reason that rule is tested, not hoped.
//   `@/viewer-core/app`      providers, stores/refs, REST client, runtime
//                            config, scope, theme, file classification.
//   `@/viewer-core/scene`    the canvas, model loading, camera / selection /
//                            visibility ops, and the reusable scene chrome.
//   `@/viewer-core/plugins`  the slot HOSTS a shell mounts so OTHER plugins'
//                            panels appear in its chrome. Separate because the
//                            plugin context pulls in the FEA streaming module.
//   `@/viewer-core/layout`   core's panel contents (each panel without its
//                            classic frame), the shared panel chrome, and the
//                            layout host. Separate because the contents are
//                            the panels themselves: importing it is opting in
//                            to their weight.
//
// COMPATIBILITY
// -------------
// `VIEWER_CORE_API_VERSION` is bumped on a breaking change to anything exported
// from the entry points — the same contract `PLUGIN_API_VERSION` provides
// for the slot interfaces. A shell declares the range it was built against via
// its plugin's `coreApiRange`.
//
// RULES FOR THIS FILE
// -------------------
//  * Re-export from LEAF modules only. In particular never from `@/plugins`
//    (the loader barrel): it imports `registry.generated`, which imports the
//    plugin packages, which import this facade — an import cycle that would
//    bite at module-init time.
//  * Adding an export is a contract decision, not a convenience: everything
//    here is something an out-of-tree repo may pin to.
//  * `src/__tests__/plugins/viewerCoreFacade.test.ts` enforces both rules plus
//    the "shells import only the facade" fence.

// Also bumped on an ADDITIVE export a shell can DEPEND on, for the reason
// `PLUGIN_API_VERSION` is: without a version to name in `coreApiRange`, a shell
// built against the newer facade fails on an older core at an undefined import,
// from inside the shell, with nothing naming the mismatch.
//
//   1.4.0  `useComputeStore` + `computeJobOptions` on `@/viewer-core/app`:
//          the user's compute settings (cores, memory) for server-side jobs.
//          Plus set isolation on `@/viewer-core/scene` — `applyFeaGroupVisibility`
//          and the `feaSets` arithmetic — so a shell and a result plugin scope
//          the scene through one path.
//   1.3.0  `notifyActiveModeSceneColor` + `sceneColorOwner` on
//          `@/viewer-core/scene`, with `PluginModeSpec.ownsSceneColor`: core
//          suspends/restores the active FEA field for a mode that paints its
//          own scene colouring (issue #308). Plus `AdminPanel` on
//          `@/viewer-core/app`, so a shell mounts the admin surface rather
//          than forking it.
//   1.2.0  derived result hierarchy, component/layer actions and unit helpers
//          on `@/viewer-core/scene`.
//          Plus `CanvasWrapper`'s `legend` prop, so a shell that places the
//          legend itself can stop core mounting a second one, and
//          `feaValuesForElement` for reading a picked element as numbers.
//   1.1.0  `ExternalModelsPanel` + `useExternalModelsStore` on
//          `@/viewer-core/scene`. Both kept, DEPRECATED: the panel is gone
//          (the Sources tab replaces it) and the export now renders nothing.
//
// Out of sequence, because the list above runs newest-first and this is the
// newest entry:
//
//   1.5.0  `canOpenInScene` on `@/viewer-core/app`, and the
//          `RenderableFileProvider` slot types below. A shell that offers files
//          — a storage browser, a gallery — must ask that ONE predicate rather
//          than compose `isStreamingFEAResult || canLoadIntoSceneLegacy` for
//          itself, because the answer now also depends on what plugins have
//          registered and a shell composing it by hand would silently hide
//          their files. Kept in step with PLUGIN_API_VERSION 1.5.0, which is
//          the same capability seen from the plugin's side.
//   1.7.0  `localShutdownAvailable` + `stopLocalViewer` on `@/viewer-core/app`:
//          a shell offers "stop the local viewer" on a viewer a launcher
//          started with a shutdown token, and nowhere else. 1.6.0 is skipped
//          on purpose: PLUGIN_API_VERSION already is 1.6.0 for a different
//          capability, and a shell's `coreApiRange` is checked against THAT
//          number, so this entry takes the next one both can share.
//   1.8.0  Shared helpers a result plugin used to copy, on `@/viewer-core/app`:
//          `formatNumber`, the banded `ColorScale` (`scaleColor`, `cssScaleColor`),
//          `readSidecarElementFieldStep` / `readSidecarElementFieldEnvelope` (AFEL
//          blobs in a plugin's own sidecar, through core's reader),
//          `withCacheBust`, `registerJobFinisher`, the cross-window simulation
//          sync (`postSim`, `subscribeSim`, `followerParams`, `followerUrl`) and
//          `CollapsibleSection`. Ships with PLUGIN_API_VERSION
//          1.9.0 (the renderer-neutral scene overlays and `showColorScale`).
//   1.9.0  The `SceneBox` and `SceneFace` types of plugin API 1.10.0's view verbs
//          (`frameBox`, `findFaces` / `focusFace`).
//   1.10.0 The panel registry and the panel intents, here on the root entry:
//          `registerPanel` / `listPanels` / `getPanel` / `listToolbarPanels`,
//          `reveal` / `hide` / `toggle` / `isPanelOpen`, `bindStoreFlag`, and the
//          panel and layout types. One catalogue of every panel core and the
//          plugins offer, each bound to the visibility flag it already has, so a
//          shell lists panels and opens them by id instead of rediscovering them.
//          Additive. Ships with PLUGIN_API_VERSION 1.12.0.
//   1.11.0 The `@/viewer-core/layout` entry: core's panel CONTENTS, split from
//          their classic frames (`SceneBody`, `ObjectInfoBody`, `StorageBody`,
//          `OptionsBody`, `SimulationBody`, `CellBuilderBody`, ...), the shared
//          panel chrome (`PanelCard`, `PanelFrame`, `WindowFrame`,
//          `FloatingWindow`, `SheetHandle`, `useBottomSheet`, the named
//          breakpoints), and the layout host with its store and pure reducers.
//          On the root: `PanelSpec.content` (a panel's frameless content) and
//          `PanelSpec.watch` (when `available` may change), `watchStores`, and
//          `PanelFrameProps.dragHandleClassName`. Additive.
//   1.12.0 Undocking, on `@/viewer-core/layout`: the reducers `floatPanel`,
//          `setFloatRect`, `dockPanel`, `minimisePanel`, `restorePanel`; the
//          header-action slot of a panel's own frame (`PanelHeaderActions`,
//          `PanelHeaderActionsProvider`, `usePanelHeaderActions`) and its glyphs;
//          `localLayoutPersistence`; `FloatingWindow`'s caller-kept `rect` /
//          `onRectChange`. Additive.
//   1.13.0 Undocking, continued, on `@/viewer-core/layout`: the per-user server
//          backend `serverLayoutPersistence` (debounced, with a browser-local
//          fallback) and its `PreferenceStore`; the zone keys (`ZoneKeys`:
//          F6 / Shift+F6 between zones marked `ZONE_ATTR`, Esc on a floating
//          window, `useFloatFocus` / `restoreFocus`); an optional
//          `panelId` on `PanelHeaderActionsProvider` and `WindowHeaderActions`;
//          drag-to-dock (`moveDockDrag` / `endDockDrag` hit-testing drop targets
//          marked `DROP_ATTR`, `dockDragStore`) and `FloatingWindow`'s
//          `onDragMove` / `onDragEnd`; `OverlayPortal` / `TransformedHost`
//          (a fixed overlay of content in a floating window portals to the
//          body). On `viewerApi`: `getPreference` / `setPreference`.
//          Options on core's panel contents, so a shell uses them instead of a
//          copy. On `@/viewer-core/layout`: `SceneTreeBody` (the Scene tree) with
//          `SceneTreeProps` (`rootFilter`, `rootFilterLabels`, `extraRoots`, `onSelectOverride`,
//          `header`) and `TreeNodeData.meta`; `TreeBody`'s `sceneTree`;
//          `SceneBodyProps` (`tabs`, `hiddenTabs`, `femTab`, `arrangement`,
//          `loadedTitle`, `loadedEmpty`); `ObjectInfoBodyProps` (`onShowInData`)
//          and `CORE_PROPERTY_PROVIDERS`. On the root: `registerSceneTreeRoots` /
//          `listSceneTreeRoots`, the rows a plugin adds to the Scene tree, and
//          `registerPropertyProvider` / `listPropertyProviders` / `providersFor`,
//          the sections a plugin adds to the Selected Object panel.
//          Simulation: `SimulationBodyProps` (`layout: "panel" | "inline"`,
//          `showWarpToggle`, `showBeamSolids`, `showColorToggle`,
//          `excludeDockedTabs`: a dock named in `dock` or as `region`) and
//          `AnimationControls`. `ConvertBodyProps` (`inViewer`), and the progress
//          toast `ConversionProgress` with `isClaimed` (loads a host reports
//          elsewhere). (The node editor's actions were removed in 1.16.0.)
//          Core's own keys in the shortcut registry: `CORE_SHORTCUTS` /
//          `CORE_SHORTCUT_GROUPS` (every global viewer key as a `core:` entry; the
//          keys a widget keeps for itself are marked `local`), listed by
//          `listShortcuts`, with `RESERVED_SHORTCUTS` derived from them;
//          `CommandSpec.shortcut` (a command shows the chord of the core shortcut
//          it names, in place of a hand-written `chordLabel`), `coreShortcutKeys`,
//          `installShortcutDispatcher` (the one shared keydown listener) and
//          `RegisteredShortcut.local`. Additive.
//          The shared `CollapsibleSection` (its `"section"` and `"caret"`
//          looks), on `@/viewer-core/layout`. Additive.
//          Rearranging panels. On the root: `PanelAction.menu` (`PanelMenuItem`),
//          a header action that opens a menu. On `@/viewer-core/layout`:
//          `WindowHeaderMenuButton` and `MoveGlyph`; indexed drop targets
//          (`DROP_INDEX_ATTR`, `DROP_AXIS_ATTR`, `dropTargetAt`, `endDockDragAt`,
//          `DropTarget`, `DockDragState.index`); the zone kind `"dock"`;
//          `dragHandleClassName` on a docked `PanelFrame` marks the header a
//          host drags the panel by.
//          In-app dialogs on the root: `confirmDialog` / `alertDialog` /
//          `promptDialog` (promise-based; core's storage panel asks through them
//          instead of `window.confirm` / `alert` / `prompt`) and `setDialogHost`,
//          which installs a host's own.
//          Storage: `StorageBodyProps` (`rowLoadProgress`, `selectionActions:
//          "toolbar" | "rowMenu"`, `onConvert`, `onClose`, `scopePicker`,
//          `showModified: boolean | "auto"`) and `STORAGE_MODIFIED_MIN_PX`; its
//          `maximized` / `setMaximized` are kept, ignored and deprecated (the panel no
//          longer maximizes). On the root, the load claims the progress toast
//          consults by default: `claimLoad` / `releaseLoad` / `isLoadClaimed`,
//          `subscribeLoadClaims`, `loadClaimsVersion`.
//          Cellbuilder: `CellBuilderBodyProps` (`tabs`, `tabLabels`, `showUndoRedo`,
//          `showAddButtons`, `showComponentList`, `emptyState`), also taken by
//          `CellBuilderContent`, and `CellBuilderTab`. Additive.
//          The split grid of the classic preset, in place of a separate docked
//          preset: `LayoutDoc.grid` (`LAYOUT_DOC_VERSION` 2; an older document
//          starts over). On `@/viewer-core/layout`: the pure tree (`GridNode`:
//          `SplitNode`, `GroupNode`, `ViewportNode`; `dockInGrid`,
//          `removeFromGrid`, `setActiveTab`, `setSplitSizes`, `equaliseSplit`,
//          `resizePair`, `shownGrid`, `normaliseGrid`,
//          `gridGroups`, `gridPanels`, `groupOf`, `findNode`, `splitShare`,
//          `DEFAULT_GRID`, `VIEWPORT_NODE`, `ROOT_NODE`); the document reducers
//          `dockInGridDoc`, `updateGrid`, `gridOf`, `isInGrid`, `floatPanelAt`
//          (`floatPanel`, `dockPanel` and `closePanel` also take a panel out of
//          the grid); edge drop targets (`DROP_EDGES_ATTR`, `edgeAt`,
//          `DropTarget.edge`, `DockDragState.edge`, `cancelDockDrag`); a
//          panel's own window given actions and drag-to-dock by its host
//          (`WindowDockProvider`, `useWindowDock`, `WindowDockActions`,
//          `windowDockAttrs`; `FloatingWindow` and `WindowFrame` pick it up);
//          `FloatLayerProps.skip` and `windowDock`. `DOCKED_PRESET_ID` stays
//          a placement key only.
//          Composed shells: `UiShellSpec.load` is optional. Without it core
//          mounts its own root (routes, sign-in, viewer provider) and its layout
//          of floating and dockable panels for the shell, arranged by
//          `UiShellSpec.layout` (`UiShellLayout`: a starting `grid`, panels to
//          `open` when it loads), dressed by `chrome` (`UiShellChrome`:
//          a lazy `header`, `toolbar`) and `themeTokens`; each shell keeps its own
//          layout document (`LayoutDoc.context` is the shell id). `isComposedShell`;
//          `CORE_PANEL_IDS` / `CORE_PANEL_OWNER` / `CorePanelId` and the grid types
//          on the root. On `@/viewer-core/layout`: `PanelToggles` (the top bar's
//          toggles, for a shell's header), `LayoutHostProps.context`, and
//          `LayoutStoreState.setStartingDoc`.
//          Plugin panels in the layout: a slot that stands on its own (region
//          `top-panel`, or any slot that names a `dock`) has frameless content, so
//          it docks in the split grid and floats like a core panel; while the
//          layout shows it there, its region host leaves it out (its top-bar
//          button stays). `UiShellLayout.docks` maps a dock id to a group of the
//          shell's grid; a dock-naming plugin panel is placed there once.
//          Modes: `UiShellLayout.modes` (`UiShellMode`), each with its own
//          arrangement and saved document (context `<shell>/<mode>`); plugins'
//          modes (`PluginSpec.modes`) follow the shell's. A panel naming `modes`
//          shows only in those. On the root: `listShellModes`, `activeShellMode`,
//          `setShellMode`, `subscribeShellModes`, `shellModesVersion`,
//          `offeredInMode`, `ShellMode`. On `@/viewer-core/layout`:
//          `ShellModeSwitcher`, `ShellModeToolbar` (a plugin mode's `toolbar`),
//          `useShellMode`. A mode change is reported to the scene colouring
//          (`notifyActiveModeSceneColor`) by core.
//          Window and group chrome read `--ada-window-*`, `--ada-tab-*` and
//          `--ada-group-divider` (falling back to the classic colours), so a
//          shell's `themeTokens` restyle them; `GROUP_HEADER`, `groupTabClass`
//          and `GROUP_DIVIDER` on `@/viewer-core/layout`. A dormant plugin's panels
//          are unavailable (`setPluginContextFactory`, set by the bootstrap).
//          Shortcuts on the root: `registerShortcut` / `unregisterShortcut` /
//          `listShortcuts` / `parseShortcut` (`ShortcutSpec`, `"Shift+K"`
//          chords); core's own keys are `RESERVED_SHORTCUTS` and refused. A
//          non-core panel's `PanelSpec.shortcut` toggles it. The layout dispatches
//          them and the shortcuts dialog lists them.
//          Pop-out windows: a panel with `capabilities.popout` that needs no
//          canvas offers "Open in a new window": `?popout=<id>` boots canvas-less
//          with that panel alone. On the root: `POPOUT_PARAM`, `popoutPanelId`,
//          `popoutUrl`, `canPopOut`, `openPopout`; `PanelSlot.popout` for a plugin.
//          On `@/viewer-core/app`: `AppRoot`, core's root (routes, sign-in, deep
//          links) for a shell that keeps `load`.
//          Storage: `StorageBodyProps.fillHeight` (the file list takes its host's
//          height; core sets it where the layout sizes the panel);
//          `ConversionProgressProps.isClaimed` now adds to core's load claims
//          instead of replacing them. On `@/viewer-core/app`: `requestScopeChange`,
//          `applyScopeChange`, `sceneHasModels`.
//          Docked groups, so a docked UI is a configuration: `GroupNode` /
//          `SplitNode` `fixed` (`FixedSize`: px with min / max, kept on window
//          resize; dividers beside it resize it in px), `GroupNode.collapsed` (a
//          `COLLAPSED_PX` strip of panel icons that restores it) and
//          `arrangement` (`GroupArrangement`: tabs, stack, or auto by height); the
//          reducers `setFixedPx`, `clampFixed`, `setGroupCollapsed`,
//          `setGroupArrangement`; the grid honours `PanelConstraints.minSize`.
//          `UiShellChrome.groups` (`actions`: add a panel here, collapse, pin;
//          `tabIcons`), `footer` and `rail`. `PanelCapabilities.fill` (content
//          edge to edge) and `pinnable`; pinned panels (`LayoutPrefs.pinned`, per
//          shell) stay placed across modes. `PanelAction.pressed`, `AddGlyph`,
//          `PinGlyph`. Modes: `UiShellMode.ownsSceneColor` / `showsDeformation` /
//          `toolbar` (and `PluginModeSpec.showsDeformation`), `?mode=`
//          (`SHELL_MODE_PARAM`), badges (`setShellModeBadge`, `shellModeBadge`,
//          `ShellModeBadge`). `themeTokens` may be a function of the user's theme.
//          `UiShellSpec.panels` (`PanelOverride`: title, icon, hint, shortcut,
//          modes, capabilities, and `options` for the frameless content, or a
//          function of the mode) changes panels a shell does not own, core's
//          included; `PanelProps.options`, `RegisteredPanel.options`.
//          Commands on the root: `registerCommand` (`CommandSpec`: label, group,
//          keys, `when`, `disabledReason`, `checked`), `unregisterCommand`,
//          `runCommand`, `getCommand`, `listCommands` (core adds one per panel and
//          per mode), `matchCommand`; on `@/viewer-core/layout`: `MenuBar`
//          (`MenuDef` of command ids), `CommandPaletteHost`, `openCommandPalette`,
//          `closeCommandPalette`; `UiShellChrome.commandPalette`. HUDs:
//          `registerViewportOverlay` at a `ViewportAnchor`,
//          `UiShellChrome.overlays` (core's legend, `overlay`-dock plugin panels).
//          `UiShellMode.viewportCover`, `UiShellChrome.pageHeader`,
//          `UiShellLayout.version` / `migrate` (`LayoutDoc.shellVersion`), and on
//          `@/viewer-core/layout` `resetArrangement`, `saveWorkspace`,
//          `loadWorkspace`, `deleteWorkspace`, `listWorkspaces`
//          (`LayoutPrefs.workspaces`). Core's convert and admin panels take content
//          options.
//          Body options: `SimulationBodyProps.builtinTabs` (false: plugin tabs only),
//          `CellBuilderBodyProps.showFooter`, `OptionsBodyProps` (`sections`,
//          `hiddenSections`: `OptionsSectionId`), `SceneTreeProps.rowExtras` /
//          `rowClassName` (`SceneTreeRowOptions`).
//          Body colours: `UiShellSpec.bodyPalette` redefines Tailwind's palette
//          variables inside elements marked `PANEL_BODY_ATTR` (column cards, window
//          bodies, grid groups, floats, covers, pop-out pages), so every core body
//          takes a shell's colours with no class changed; `panelBodyAttrs`,
//          `bodyPaletteCss` on `@/viewer-core/layout`. `UiShellChrome.toastAnchor`
//          and `ConversionProgressProps.anchor` (`ToastAnchor`).
//          Shell configuration gaps: `UiShellLayout.defaultMode` (the mode with no
//          `?mode=` and nothing stored); `PanelOverride.available` (false, or a
//          function of the mode, hides a panel from the lists, toggles, commands
//          and add menus) and `PanelOverride.bodyPalette` (variables scoped to one
//          panel's body: `PANEL_ID_ATTR`, `panelBodyAttrsFor`, and `bodyPaletteCss`
//          takes a per-panel map); a composed shell may dock the sections the
//          classic UI draws inside another panel (the result data table), which
//          then leave their host; `themeTokens` and `bodyPalette` also apply on
//          the canvas-less pages (`/convert`, `/admin`); `PanelBodyPalette` on
//          `@/viewer-core/layout` gives core bodies drawn outside panels (dialogs,
//          flyouts) the shell's body palette; `MenuItemDef` may hold a submenu
//          (`{label, items}`, nesting; `offeredMenuItems`); `CommandSpec.chordLabel`
//          (`commandChord`) shows a chord in the palette and menus without binding
//          it, for keys core owns; a group narrower than `COMPACT_GROUP_PX` folds
//          its header actions into a "more" menu (`MoreGlyph`), close stays in
//          the bar. Behaviour change: `PluginModeSpec.showsDeformation` now
//          defaults to false for a plugin's mode (opt in with true); a shell's own
//          modes still default to shown. `reveal(id)` of an unbound panel already
//          docked or floating brings it forward where it is.
//          Multi-window dashboards: a pop-out window (`?window=<id>`) holds a
//          split grid of panel groups of its own (tabs, stacks, splits, drag to
//          dock; no view), kept per window id (context `window/<id>`);
//          `?popout=<id>` opens a new one holding that panel. The Move panel menu
//          offers "Move to window" (the other open windows, "New window");
//          `PanelMenuItem.items` is a submenu (or a function giving it). The
//          windows talk over a window bus, on the root: `createWindowBus`
//          (`WindowBus`: presence by hello / announce / heartbeat / goodbye,
//          `windows()`, `setPanels`, `setLabel`, `onGone`), transports
//          (`WindowBusTransport`, `broadcastTransport`, `memoryTransportHub`,
//          `nullTransport`, `windowBusChannelName(path, shell, session)`),
//          dashboard SESSIONS -- one per main window, so two main windows never
//          mix (`newSessionId`, `isSessionId`, `claimSession`, `resolveSessionId`;
//          `SESSION_PARAM` / `popoutSession` on the URL) --, `MAIN_WINDOW_ID`, the move
//          handshake `sendPanel` / `acceptPanels` (`MOVE_ACK_MS`), `panelsToReturn`,
//          the dashboard record (`DashboardRecord`, `recordWindow`,
//          `forgetWindow`, `readDashboard`, `closedDashboardWindows`),
//          `nextWindowId`; window URLs on `./popout` (`WINDOW_PARAM`,
//          `popoutWindowId`, `isPopoutPage`, `windowUrl`, `windowTarget`,
//          `openWindow`); `setRevealElsewhere`. The main window hides a panel
//          another window shows, reveals it there instead, takes back the panels
//          of a window that closes, and offers "Reopen windows"
//          (`REOPEN_WINDOWS_COMMAND`). Mirroring: `PanelCapabilities.mirrored`
//          (`PanelSlot.mirrored`) lets a scene panel go to a pop-out window, fed
//          by `registerMirrorTopic` snapshots the main window publishes and
//          acting by `registerMirrorCommand` commands it runs (`hostMirror`,
//          `followMirror`, `sendMirrorCommand`); core mirrors the selection for
//          the object info panel (now `mirrored`). On `@/viewer-core/layout`:
//          `windowBus`, `useOpenWindows`, `useThisWindow`, `useMainWindowLive`,
//          `moveToWindowItem`, `openNewWindow`, `installMainWindow`,
//          `reopenWindows`, the window-document helpers (`dockInWindow`, ...),
//          `GridOps` / `GridOpsProvider` / `GridView`, `PopoutPage`; the session
//          runtime (`dashboardSession`, `ensureDashboardSession`, `pruneSessions`,
//          the session-keyed `windowLayoutKey` / `windowLabelKey` /
//          `dashboardKey`, `lastDashboardKey`). Each main window has its own
//          session (id in its tab's sessionStorage; a duplicated tab takes a new
//          one), so two main windows never share pop-outs, moves or mirroring;
//          pop-outs carry it in `?session=`, one without is standalone; storage
//          is keyed by session, the last dashboard can be reopened (adopted)
//          from a new session, old sessions are pruned. Behaviour change:
//          `canPopOut` also admits `mirrored` panels; `openWindow` returns the
//          window's handle and takes the session; `windowBusChannelName`,
//          `windowUrl`, `popoutUrl` and `windowTarget` take a session.
//          The built-in Desktop UI: a composed shell core registers in every
//          build (`DESKTOP_UI_SHELL_ID`, `desktopUiShellSpec`; `?ui=desktop`),
//          with a menu bar, docked panels and a status bar; the classic UI stays
//          the default. Core's commands, registered for every composed shell
//          (`CORE_COMMAND_IDS`, `themeCommandId`, `uiShellCommandId`,
//          `workspaceCommandId`): upload, undo / redo, selection and visibility,
//          camera fits, display toggles, theme, UI switch, full screen, new
//          window, layout reset and workspaces, the shortcuts dialog. On
//          `@/viewer-core/layout`: `desktopMenus` / `menuCommandIds` (the Desktop
//          UI's menu model) and `openShortcutsDialog`. Behaviour change:
//          `offeredMenuItems` drops separators left at either end or doubled.
//          Scene panels act from pop-outs and the scene tree is mirrored:
//          `MirrorTopic.delta` (sent on a change instead of the snapshot) and
//          an `apply` that returns `false` (the window asks for the snapshot
//          again); the dependency-free `sceneTreeTopic` (a tree sent flat and
//          in chunks on a tree change only, visibility and selection as deltas
//          otherwise; `flattenTree`, `buildTree`, `ROW_VISIBILITY_CODES`,
//          `SCENE_TREE_CHUNK`). On `@/viewer-core/layout`: the act seam
//          `useSceneActions` / `sceneActions` / `remoteSceneActions` /
//          `isMirroredWindow` (`SCENE_ACTION_COMMANDS`, `MIRRORED_CORE_COMMANDS`),
//          core's `core:scene-tree` topic (`SCENE_TREE_TOPIC`,
//          `coreSceneTreeSource`, `coreSceneTreeSink`, `useSceneMirrorStore`).
//          Behaviour change: the selection tree panel is `mirrored`;
//          `core:selection` also carries `rangeCount` and `parentName`.
//          The layout engine is the only path: the built-in UI is the classic
//          preset, and the hand-written tree it replaced is gone. Behaviour
//          change: `?layout=classic` and `localStorage["ada:layout-engine"]` no
//          longer switch anything. DEPRECATED, kept (released in 1.12.0, on
//          `@/viewer-core/layout`): `layoutEngineEnabled` (always true),
//          `LAYOUT_ENGINE_PARAM`, `LAYOUT_ENGINE_STORAGE_KEY`. DEPRECATED, kept:
//          the store flags a panel's binding wraps (`isOptionsVisible`,
//          `show_info_box`, `show_scene_info_box`, `isControlsVisible`,
//          `showServerInfoBox`, `isTreeCollapsed`, ... and their setters and
//          toggles): open, close and ask through `reveal` / `hide` / `toggle` /
//          `isPanelOpen` with the panel's id, which the layout controls.
//          The in-viewer admin / convert window, the attribute search's and the
//          other float windows are `TransformedHost`s, so the fixed overlays
//          inside them (`OverlayPortal`) open over the page.
//   1.14.0 Core commands for what the Desktop UI's menus lacked, on the root's
//          `CORE_COMMAND_IDS`: `openFile` (File -> Open…: GLB / glTF from disk
//          straight into the scene, no upload, in any viewer; other formats are
//          uploaded and converted on a converting REST server, and refused with
//          the reason elsewhere; files dropped on the 3D view open the same way,
//          added to the scene), `selectAll` / `invertSelection` (the shown
//          elements, one undo entry each), the named camera views (`viewTop` ...
//          `viewIsometric`; `CAMERA_VIEWS`, `cameraViewCommandId`, `CameraView`),
//          `exportSelection` / `exportModel` (the server's STEP / IFC export in a
//          dialog of scope and format; REST viewer) and `about`. Core shortcuts
//          `core:select-all` (Ctrl+A) and `core:open-file` (Ctrl+O), so both are
//          now in `RESERVED_SHORTCUTS`. On `@/viewer-core/layout`:
//          `openCoreDialog` / `closeCoreDialog` (`CoreDialogRequest`,
//          `ExportScope`), drawn by a composed layout. Additive, apart from the two
//          reserved chords.
//          UI-shell switches keep the scene. Between core's own UI and composed
//          shells `setActiveUiShell` switches IN PLACE (no reload): the viewer,
//          its canvas, the loaded models, the selection, the camera and every
//          store stay, and the shell's layout, chrome, modes, panel overrides,
//          theme tokens and body palette are swapped; the shell switched away
//          from loses its palette command and, for a plugin's shell, what its
//          plugin registered while it was up (commands, shortcuts, HUDs), given
//          back when it returns. A shell with `load`, or one that sets the new
//          `UiShellSpec.reloadOnSwitch`, is still switched by a reload, which
//          carries a deep link (`carryOnShellSwitch`, `shellSwitchUrl`,
//          `ShellSwitchCarry`) and restores the stored models, camera, hidden
//          objects and selection through the scene restore, even with that
//          setting off (`loadedByShellSwitch`). On the root: `switchesInPlace`,
//          `canSwitchInPlace`, `subscribeActiveUiShell`, `activeUiShellVersion`,
//          `bootUiShellId` (the shell the page booted in; a multi-window
//          dashboard stays that shell's through an in-place switch, and a
//          pop-out it opens boots into it). Behaviour change: a switch between
//          core's UI and the Desktop UI no longer reloads the page.
//          The command palette is core's, in every UI: core's root mounts it
//          once (`CorePaletteHost` on `@/viewer-core/layout`), core's shortcut
//          `core:command-palette` (Ctrl+K, now in `RESERVED_SHORTCUTS`) opens it,
//          core registers its command, and core's own UI gets core's commands
//          (no button: the shortcuts dialog lists Ctrl+K). `UiShellChrome.commandPalette` may be `false` (off
//          while the shell is active); its `keys` add a chord beside Ctrl+K.
//          Behaviour change: a composed shell no longer mounts a palette of its
//          own, and the palette is on unless a shell turns it off. "Reset every
//          mode's layout" is greyed, with the reason, in a UI without modes.
//          "Customisable panels" is per UI shell (`LayoutPrefs.customisablePanelsByShell`;
//          the one setting of before, `LayoutPrefs.customisablePanels`, is moved to
//          core's own UI's on load) and REQUIRED by a composed shell
//          (`UiShellLayout.customisablePanels`: "required", the default, or
//          "optional"): always on there, the Options toggle disabled with the
//          reason. Every reader asks one selector, on `@/viewer-core/layout`:
//          `customisablePanels`, `customisablePanelsRequired`,
//          `setCustomisablePanels`, `useCustomisablePanels`,
//          `useCustomisablePanelsRequired`; `LayoutStoreState.setCustomisablePanels`
//          takes the shell id. Behaviour change: turning the setting off in core's
//          UI no longer breaks the Desktop UI's docked layout, and is kept
//          for core's UI across a switch.
//          FEA sets and properties in core, for every UI: while an FEA result is
//          loaded the Scene tree gets "Sets" (element and node sets, with counts)
//          and "Properties" (each property field's values, the elements carrying
//          each read on demand) after the models; selecting rows isolates their
//          union, with the rest hidden or drawn as its element edges, one undo
//          entry per change (`ViewerActionKind` `isolate-sets` / `clear-isolation`
//          / `context-wireframe`). `TreeNodeData.informational` / `marked` /
//          `title`. Core commands `feaIsolateSets`, `feaIsolateSelectionSets`,
//          `feaClearIsolation`, `feaToggleContextWireframe` (the Desktop UI's
//          View -> FEA sets), the scene actions `feaIsolate`,
//          `feaIsolateMatching`, `feaClearIsolation`, `feaToggleContext`,
//          `feaHideRows`, `feaShowRows` (mirror commands `core:fea-*`), the mirror
//          topic `core:fea-tree`, the row menu on FEA rows (a right-click there
//          no longer selects the row), and the Selected Object panel's `fea-sets`
//          section in `CORE_PROPERTY_PROVIDERS`. On `@/viewer-core/scene`: the
//          rows' pure builders and ids (`buildFeaTreeRoots`, `buildSetsRoot`,
//          `buildPropertyRow`, `elementSetRowId`, `propertyValueRowId`,
//          `isolatedMembers`, `combineIsolation`, ...), the actions
//          (`isolateFeaRows`, `isolateFeaSets`, `isolateFeaSetsMatching`,
//          `clearFeaIsolation`, `toggleFeaContextWireframe`, `hideFeaRows`,
//          `showFeaRows`), what they read (`feaTreeView`, `subscribeFeaTreeView`,
//          `feaIsolationReason`, `feaContextReason`, `feaPickedInfo`,
//          `ensurePropertyMembership`, `useFeaIsolationStore`) and
//          `applyFeaIsolationOverlays`. Additive.
//          A marking menu in core: a wheel of up to eight commands (and a short
//          list under it) at the pointer over the 3D view, opened by holding the
//          right button still for 300 ms (a quick right click is still the Scene
//          menu, a right drag still pans) or by core's `core:marking-menu`
//          (Shift+E, now in `RESERVED_SHORTCUTS`); flick and release, or click,
//          or arrows and Enter. `UiShellChrome.markingMenu` (`MarkingMenuConfig`:
//          `items` / `more`, as lists or functions of `MarkingMenuContext`,
//          submenus, `gesture`; `false`: none): on in a shell that gives it,
//          off in core's own UI unless the user turns it on (Options -> Theme;
//          `LayoutPrefs.markingMenuByShell`). Core commands `markingMenu`,
//          `toggleMarkingMenu`. On the root, the rules (`MarkingGesture`,
//          `sectorAt`, `resolveMarkingMenu`, `defaultMarkingMenuItems`, ...); on
//          `@/viewer-core/layout` the component (`MarkingMenuView`,
//          `MarkingMenuHost`, mounted by a composed layout in the main window)
//          and `openMarkingMenu` / `setMarkingMenuOn` / `servedMarkingMenu`.
//          Core's tool rail: `UiShellChrome.rail` may be `{tools}`
//          (`ToolRailConfig`: command ids, `RAIL_SEPARATOR`) in place of a lazy
//          component (still taken): icon buttons from the commands
//          (`CommandSpec.icon`; core's commands have icons now,
//          `CORE_COMMAND_ICONS`), the chord in the tooltip, pressed for a
//          checked toggle, greyed with the reason; the user adds, removes and
//          reorders tools (`core:customise-rail`, the rail's menu and button),
//          kept per shell in `LayoutPrefs.rail` (`RailPrefs`, with the tools a
//          later shell list adds put in: `railTools`). The Desktop UI has both
//          (`DESKTOP_RAIL_TOOLS`). Additive, apart from the reserved Shift+E.
//   1.15.0 Mode toolbars, number labels and colour by, a Build mode, and more
//          panels in pop-out windows. All additive. Ships with
//          PLUGIN_API_VERSION 1.15.0.
//          - Core mode toolbars: `UiShellMode.toolbars` names core's ready-made
//          toolbars for a mode's toolbar slot (`"playback"`, `"section"`,
//          `"representation"`; `CoreModeToolbarId`, `CORE_MODE_TOOLBAR_IDS` on the
//          root), drawn by `ShellModeToolbar` before the mode's own `toolbar`.
//          On `@/viewer-core/layout` the components (`PlaybackToolbar`,
//          `SectionToolbar`, `RepresentationToolbar`, `CoreModeToolbars`,
//          `CORE_MODE_TOOLBARS`) and `CommandButton` (a button over a command), for a
//          shell that mounts them in its own chrome. New core commands on
//          `CORE_COMMAND_IDS`: `playPause`, `stopResults`, `stepBack`, `stepForward`
//          (result playback), `sectionX` / `sectionY` / `sectionZ`,
//          `sectionToggle`, `sectionFlip`, `sectionClear`, and
//          `feaToggleUndeformed` / `feaToggleElementEdges` /
//          `feaToggleResultColors`, with icons; the Desktop UI's modes use the
//          toolbars and its View menu lists the commands.
//          - Number labels and colour by property. Core draws node and element ids
//          of a loaded FEA result over the view (`NumberLabels`, bounded and
//          thinned on a screen grid) and colours the scene by a property.
//          `CORE_COMMAND_IDS`: `labelsNodes`, `labelsElements`, `colorByNext`,
//          `colorByModel`, `colorByReset`. A new core mode toolbar id `"colorBy"`
//          (`ColorByToolbar`), and `"representation"` gains the label switches.
//          `chrome.overlays` takes `labels` (draw the labels) and `colorByLegend`
//          (an anchor for `ColorByLegend`). On `@/viewer-core/layout`:
//          `NumberLabels`, `ColorByToolbar`, `ColorByLegend`. A plugin adds a
//          colouring with `registerColorBySource` (`ColorBySource`; also
//          `applyColorBy`, `resetColorBy`, `colorBySources`, `useColorByStore`)
//          and `useLabelsStore` switches the labels, all on `@/viewer-core/scene`. The Desktop UI uses all of
//          it.
//          - Build mode for the procedural builder. A new core mode toolbar id
//          `"build"` (`BuilderToolbar`, on `@/viewer-core/layout`): the open model's
//          name and revision, undo / redo, compile, compile in the browser,
//          commit and close. `UiShellMode.requires: "builder"` offers a mode only
//          while a procedural model is open (left out of the switcher, the Modes
//          menu and the palette otherwise; the shell falls back when it goes
//          away). `chrome.overlays.builder` mounts the builder's canvas menus and
//          gizmo HUD for a shell that docks the panel. `CORE_COMMAND_IDS`:
//          `builderUndo`, `builderRedo`, `builderCompile`, `builderRecompile`,
//          `builderCompileBrowser`, `builderCommit`, `builderClose`, each greyed
//          with its reason (no model, read-only, no server compile). The Desktop
//          UI gains a Build mode.
//          - More panels work in a pop-out window. The Simulation panel, the result
//          data table and the Scene panel (its Model tab) are mirrored
//          (`capabilities.mirrored`); the scene tree gains the Systems tab and the
//          row menu's selection box, unload, saved-group and related entries.
//          New mirror topics `core:fea-controls` (the result session's state:
//          manifest, field / component / step, transport, toggles, colour scale,
//          edge fade), `core:fea-table` (the data table's first
//          `FEA_TABLE_ROW_CAP` rows of the main window's filter and sort, with the
//          count matched) and `core:scene-info` (loaded models and whether each is
//          shown, groups without member lists, take-off, selection boxes). The
//          result controls go through an act seam, `feaControlActions()` /
//          `useFeaControlActions` (`FeaControlActions`, `localFeaControlActions`,
//          `remoteFeaControlActions`, `FEA_CONTROL_COMMANDS`), the same play /
//          pause / stop / step / scale / field / toggle code the main window
//          runs; `SceneActions` gains `setModelVisible`, `unloadModels`,
//          `selectGroup`, `updateBox`, `removeBox`, `activateBox`, `clearBoxes`,
//          `boxAroundSelection` and `runRelated` (mirror commands `core:model-visible`,
//          `core:unload-models`, `core:select-group`, `core:box-*`,
//          `core:run-related`). On `@/viewer-core/scene`: the topics and their
//          snapshot types, `tableRowIndices`.
//   1.16.0 Generic shell features moved into core, so an alternative UI shell
//          carries none of them (additive), and the node editor removed (see the
//          last item; a minor version because no plugin used its exports, and a major one would turn off every plugin ranged `<2.0`). Ships with PLUGIN_API_VERSION 1.16.0.
//          - Tree navigation and result view commands. `CORE_COMMAND_IDS`:
//          `selectParent`, `selectChild`, `selectPrevSibling`, `selectNextSibling`
//          (Shift+arrows, over the tree actions), and `colorLegend`, `femConcepts`
//          (the Simulation panel's FE model tab), `dataDock` (the result data table),
//          `beamSections`, `warp`, `labelsValues`; all reuse the Simulation panel's state
//          and actions (`toggleColorLegend`, `openFemConcepts`, `toggleDataTable` on `/layout`).
//          - Property value labels. `NumberLabels` can label each element with its
//          value of the shown result or of a property (`useLabelsStore`: `values`,
//          `valueField`; `LabelKind` gains "value"; `loadElementValueTable` on `/scene`),
//          bounded and thinned like the numbers; `core:labels-values` and a button in
//          the `representation` toolbar (which also gains `core:warp`).
//          - Split button and the fuller Build toolbar. `SplitButton` (an action and a
//          picker on a caret, over `CommandButton`, which takes `onPress`) and
//          `splitButtonState`. The `build` toolbar gains placement (`builderAddCell`,
//          `builderAddLoft`, `builderAddOpening`, `builderAddEquipment`; the last two
//          are split buttons), the gizmos (`builderTranslate`, `builderRotate`,
//          `builderResize`, the G / R / S chords) and the view (`builderRepTopology`,
//          `builderRepSimulation`, `builderRepDetail`, `builderSuperimpose`,
//          `builderSideBySide`), each also a component (`BuilderPlacementTools`,
//          `BuilderGizmoTools`, `BuilderViewTools`). `core:builder-new` starts a
//          procedural model (name, create, open).
//          - Status bar and page header. `UiShellChrome.statusItems` composes core's
//          status bar from core's items (`CORE_STATUS_ITEM_IDS`: connection, models,
//          selection, mode, undo, compile, version) and the shell's own
//          (`StatusBarItem`); `StatusBar`, `StatusItem`, `CORE_STATUS_ITEMS` and a
//          generic `PageHeader` (a scope-picker slot) on `/layout`. `SHELL_BAR` is the
//          bars' look. The Desktop UI uses them.
//          - `core:component-list`: the builder's "Cells & equipment" list as a panel of
//          its own (`ComponentListBody`, `CORE_PANEL_IDS.componentList`).
//          - UI freeze: lock the panel arrangement. `core:toggle-ui-freeze` (checked while
//          frozen; in the Desktop UI's View and Window menus and in Options) takes the
//          docking controls (float, dock, move to a window, pin, collapse, "+", the
//          rearranging "More actions" items) out of the headers, stops tab dragging and
//          drops, and keeps tabs, dividers, close and reopen. Kept per shell in
//          `LayoutPrefs.uiFreezeByShell`; `UiShellChrome.uiFreeze` is `false` (not offered)
//          or `"default-on"`. `setUiFrozen`, `uiFrozen`, `useUiFrozen` on `/layout`.
//          - Every setting is a command, and every key is the user's. `CommandSpec.keywords`
//          (the palette matches every word of a query against the label, group,
//          keywords and id: `commandRank`). `optionDescriptors()` is one list that
//          registers `core:option.<id>` for each Options setting (toggles checked,
//          one command per value of a choice, "open in Options" for free-form
//          numbers; `optionCommandId`, `openOption`), plus `core:option.spacemouse-connect`
//          and the result-view and storage extras; a test fails when an Options
//          control has no command. Keyboard shortcuts are editable: the shortcuts
//          dialog (`core:shortcuts`) lists every command with its chord, captures a
//          new one, unbinds and resets; conflicts offer replace or cancel, chords the
//          browser or OS keeps (Ctrl+W, ...) are refused, core's own keys may be moved
//          (`RESERVED_SHORTCUTS` still binds plugins only). Overrides are user-wide, not per shell:
//          `LayoutPrefs.keyOverrides`, applied in `listShortcuts` / `coreShortcutKeys`, so the
//          dispatcher, palette, tooltips and menus agree. A shell's or plugin's `keys` are defaults.
//          On the root: `shortcutOverrides`, `setShortcutOverrides`, `listDefaultShortcuts`,
//          `subscribeShortcutBindings`; on `/layout`: `keyRows`, `assignKeys`, `refuseChord`,
//          `chordFromEvent`, `setKeyBinding`, `resetAllKeyBindings`.
//          - Calculation options: `ComputeOptionsBody` and an Options section "compute"
//          over `useComputeStore`.
//          - Facade: core's glyphs (`ChevronRightIcon`, ... the icon set),
//          `PositionedMenu` and `ModalFrame` on `/layout`; `FeaManifest.model_info`
//          (`FeaModelInfo`) in the viewerApi types; `@/viewer-core/theme`, the theme
//          without the `/app` barrel's `window` reads.
//          - The Desktop UI's Build mode is always offered (`UiShellMode.requires`
//          stays an option for other shells); its panel starts a model when none is open.
//   1.17.0 Kept in step with PLUGIN_API_VERSION 1.17.0 (`PluginSpec.simulationProviders`).
//          Additive: `CORE_PANEL_IDS.simulations` (`core:simulations`, the Simulations panel:
//          providers by domain, a start form, runs with progress and cancel, open result) and
//          the seam's types (`SimulationProviderUi`, `SimulationParameterFormArgs`,
//          `SimulationOpenResultArgs`); the wire shapes they are handed (`SimulationProviderInfo`,
//          `SimulationRun`, `SimulationArtefact`, `SimulationDomain`) and `simulationsApi` are on
//          `/app`, beside `viewerApi`.
//   1.18.0 Kept in step with PLUGIN_API_VERSION 1.18.0 (layers whose data changes over time, the
//          playback clock, the Layers panel). Additive: `CORE_PANEL_IDS.layers` (`core:layers`:
//          one row per registered layer, a switch and an opacity slider each, offered while a
//          layer is registered) and the types of the new plugin API (`SceneLineLayer`,
//          `ScenePointLayer`, `SceneImage` and their specs, `SceneLayerRef`, `SceneLayerLook`,
//          `SceneModelSource`, `PluginPlayback`, `PluginPlaybackTrack`, `PluginPlaybackState`,
//          `PluginLayers`). `simulationsApi.fetchArtefact` on `/app` reads a run artefact's
//          bytes, whole or from an offset.
//   1.19.0 Kept in step with PLUGIN_API_VERSION 1.19.0 (`SimulationProviderUi.openResultLiveLabel`:
//          the open-result button's text while a run is still going). Additive.
//   1.20.0 Kept in step with PLUGIN_API_VERSION 1.20.0 (`SceneHandle.poseModel`, `posable` on a
//          model source, the `SceneModelPose` type).
//   1.21.0 Kept in step with PLUGIN_API_VERSION 1.21.0 (`ctx.simulations.offerSubject`; the types
//          `PluginSimulations`, `PluginSimulationSubject`, `PluginSimulationSubjectHandle`).
//          Additive: `useSimulationSubjectStore` and `SimulationSubject` on `/app`, for core
//          chrome that offers a subject without a plugin context.
//   1.22.0  `registerToastSlot` / `unregisterToastSlot`: a shell's or plugin's own toasts in the
//          app's one toast stack (layout/toastSlots.ts). `UiShellLayout.globalPanels` and
//          `modeArrangements`; a composed shell's mode reopens what was open in it.
//   1.23.0  `setBuilderDefaults`: a shell's default engine and blueprint for a Builder model
//          whose doc names none. `notifyPluginActivationChanged`: a plugin says what its activation predicate reads
//          has changed; a placed panel re-asks it (and on every loaded-model change).
//   1.24.0 Kept in step with PLUGIN_API_VERSION 1.24.0 (`SimulationParameterFormArgs.subject`,
//          `ctx.scene.clearScene`). Additive.
//   1.25.0 Kept in step with PLUGIN_API_VERSION 1.25.0 (`SceneModelSource.keepCamera`). Additive.
//   1.26.0 Kept in step with PLUGIN_API_VERSION 1.26.0. Additive:
//          - `ctx.scene.pickObjects`, `ScenePick`; `ctx.scene.placeBox` and the types
//            `PlaceBoxOptions`, `PlacedBox`, `PlacedBoxMode`, `PlacedBoxPose`.
//          - `registerPlaybackAction` / `unregisterPlaybackAction` / `notifyPlaybackActionsChanged`
//            (layout/playbackActions.ts), and `PanelSlot.toggled`.
//          - `PluginSpec.storageAssetTypes` (a plugin's kinds of stored asset in the storage
//            browser, each with its list and its upload form) and its types (`StorageAssetType`,
//            `StorageAssetTypeArgs`, `StorageAssetUpload`).
//          - the `connection-builder` region (a plugin's tab in the connection builder panel) and
//            `getConnectionBuilderTabs` on `@/viewer-core/plugins`, for a shell that draws that
//            panel itself.
//   1.27.0 Kept in step with PLUGIN_API_VERSION 1.27.0. Additive: `ctx.scene.contactBetween` and
//          the types `SceneObjectRef`, `SceneContactOptions`, `SceneContact`, `SceneContactPatch`,
//          `SceneContactAnswer`.
//   1.28.0 Kept in step with PLUGIN_API_VERSION 1.28.0. Additive: `CORE_COMMAND_IDS.orthographic`
//          (`core:view.orthographic`, the Orthographic view toggle) and `CORE_COMMAND_IDS.groundGrid`
//          (`core:view.ground-grid`, the ground grid toggle). Core puts them in its menus (the
//          Desktop UI's View, the classic UI's Settings > Scene config), not on the section toolbar
//          the shells share: a shell places them on its own toolbar if it wants. Orthographic view
//          is offered disabled, with the reason, on a viewport whose `unavailable("orthographic")`
//          answers one (every built-in viewport, the three.js-free one included, has it).
//          `CommandSpec.watch`: subscribe to what a command's `checked`/`disabledReason` read;
//          a `CommandButton` redraws when it fires (core's view toggles and section commands have one).
//          `CORE_COMMAND_IDS.sectionGizmo` (`core:section-gizmo`): show or hide the section plane's
//          outline and drag arrow, on core's section strip (the classic Clip panel's "Show gizmo").
//          `UiShellSpec.layout.modeArrangements[id].toolbar`: a shell's own controls for a
//          plugin's mode, drawn after the plugin's toolbar.
//          `CORE_COMMAND_IDS.builderIncludeDimmed` / `builderIncludeOnly` / `builderIncludeAll`: the
//          builder's include view (what the build leaves out drawn faint and dashed, hidden, or like
//          the rest), one of three, remembered in the browser.
//          On `/layout`: `SETTINGS_SECTIONS` / `availableSettingsSections` (the Settings pages:
//          id, title, availability, controls); `setSettingsHost` (root and `/layout`), for a shell that shows Settings
//          in its own window: core's "open this setting" commands and the Options panel's Settings
//          button then open the shell's window on the page. `OptionsBodyProps.flat` draws the settings
//          sections open, without their collapsible header (one page per section). On the root: the Model
//          panel's helpers (`buildModelTree`, `MODEL_VIEWS`, `nodeItemIds`, `isItemIncluded`,
//          `itemIncludeState`, `blueprintColour`, `blueprintsInUse`, `structureColour`),
//          so a shell's Model panel needs no deep import; and on `/layout`, `useModelPanelView` (the panel's
//          view and folded rows with `setView` / `toggleCollapsed` / `setCollapsed`, not the store). The camera mapping's
//          `select` action (the selection rectangle) and controls profiles (Settings > Controls).
//   1.29.0 Kept in step with PLUGIN_API_VERSION 1.29.0. Additive: `ctx.scene.highlightObjects` and
//          the types `SceneHighlight`, `SceneHighlightOptions`, `SceneHighlightRef`; the
//          `joint-review` region (a plugin's section of the Connections panel's Review tab) and
//          `getJointReviewSections` on `@/viewer-core/plugins`; `ctx.scene.findObjects` and the
//          type `SceneObjectMatch`; `openConnectionsTab(tab)` on `@/viewer-core/app`. A beam's
//          metadata may carry `section.outer` / `section.inner` (a POLY section's outline) and
//          `booleans` (its cuts): data only, see PLUGIN_API_VERSION's 1.29.0 note.
//          `weldSymbolSvg(type, {size, stroke, strokeWidth, referenceLine})` (a weld type's ISO 2553
//          symbol as SVG markup, null for none or an unknown type), the type `WeldSymbolSvgOptions`,
//          and `weldTypeName(type)` (its short name), on the root.
//   1.30.0 Kept in step with PLUGIN_API_VERSION 1.30.0. Additive: `ctx.scene.onSceneCleared` and the
//          type `SceneCleared`. A clear of the scene now removes the plugins' overlays (see
//          PLUGIN_API_VERSION's 1.30.0 note).
//   1.31.0 Kept in step with PLUGIN_API_VERSION 1.31.0. Additive: `ctx.scene.selectionBoxes` (the
//          selected objects' boxes in the model's own coordinates, with their names and the names
//          above them, on either viewport) and its type `SelectedObjectBox`. The builder store's
//          `setDocExtra(key, value)` (state/cellbuilder/documentSlice.ts): a shell edits an engine's
//          own doc list (a key the builder does not own, e.g. `modifications`) as one undo step that
//          dirties the model and is committed with it; `docExtras` holds them.
//          Also additive: builder refs -- a plugin's rows
//          shown as boxes among the cell builder's cells. `registerBuilderRefs(provider)` and
//          `builderRefId` on `/app` (and `ctx.scene.registerBuilderRefs`); the types `BuilderRef`,
//          `BuilderRefEdit`, `BuilderRefProvider`, `BuilderRefSpec` and the tree's `RefNode` here.
//          The builder store's `refs` (projected, never set) and `setRefIncluded` / `renameRef` /
//          `removeRef` / `writeRef`; `BuilderSelection` kind "ref" (`refId`; no `cellId`). A
//          provider's optional `renameSpace` rewrites its rows when a space they name is renamed,
//          in the rename's undo step.
//          `buildModelTree` takes `refs` and hangs them off the group rows (`GroupNode.refs`,
//          kinds "all" and "other"; in the flat view a space's own row,
//          `ItemNode.refs`). `SelectionSnapshot` kind "ref", `refOwner`, `refKey`,
//          `structure`, `space`. The builder's Selected Object sections are two providers:
//          `cellbuilder-item` (70: the pick as a `PropertyItemLayout`, its space and structure
//          its parents line) and `cellbuilder-structure` (74: a structure on its own, the active
//          one with nothing picked), so a plugin's section slots between.
//          Settings page `grid` ("Grid & snapping", the builder's grid and snapping options, from
//          the Builder panel) and `CORE_COMMAND_IDS.builderGridSettings`, which opens it. On
//          `/layout`: `CompileLogView`, `CompileSettingsSection`, `GridSnappingOptions`. On
//          `/app`: `onCompileFailed`, `selectCompileFailure`, `CompileFailure`; `registerBeforeCommit`
//          and the types `BeforeCommitContext`, `BeforeCommitHook` (a check that may veto a commit).
//          `UiShellMode.toolbarEnd` / `modeArrangements[id].toolbarEnd`: a shell's controls at the
//          far right of the mode's toolbar region (`ModeToolbarRegion`'s `end`, outside its clip).
//          `SelectionSnapshot.shellMode`; `ObjectInfoBodyProps.sections(providerId, sel)` and
//          `.flat` (on `/layout`), set per mode by a shell's `PanelOverride.options(mode)`.
//          `LocalShortcutSpec` (`registerShortcut` with `local: true`: listed, never dispatched);
//          `RegisteredShortcut.keysLabel`.
//          `BuilderRef.info` (the info label's lines for a ref); the builder store's `infoLabel`
//          and `setInfoLabel` (I). The keyboard equipment insert is Q now.
//          `fieldHelp`, `useFieldHelp`, `engineFieldHelp`, `fieldHelpText` and the type `FieldHelp`
//          on `/app`; `ProceduralEngineSummary.field_help`.
//          `PropertyItemLayout`, `Field`, `FieldCheck` and their types (`PropertyItemLayoutProps`,
//          `PropertyItemParents`, `PropertyItemGeometry`, `PropertyItemGroup`, `FieldProps`,
//          `FieldHelpSource`) on `/layout`; `BuilderRefEdit.form`; `ObjectInfoBodyProps.builderSummary`.
//          `feaValuesForNode`, `feaValuesForElement(..., {nodal: true})` and the types
//          `NodalFieldValues`, `FeaFieldValues`, `FeaValuesOptions`, `NodeValuesResult` on `/scene`.
//          `ObjectInfoBodyProps.summary` ("full" | "menu").
//   1.32.0 Kept in step with PLUGIN_API_VERSION 1.32.0. Additive: `Mode`, `ModeGroup`, `CORE_MODES`,
//          `MODE_GROUPS`, `coreModeDef`, `isCoreMode` and the types `CoreModeId`, `ModeId`,
//          `ModeGroupId`, `CoreModeDef`, `ModeBehaviour`, `BuilderPresence`, `SceneScopeSpec`,
//          `SceneModel`, `ModeSwitching`; `modeStore` (`ModeState`), `activeModeDef`,
//          `builderPresence`, `modeOwnsSceneColor`, `modeShowsDeformation`, `modeSwitching` on the
//          root. `UiShellMode.behaviour` (label optional for core's modes),
//          `UiShellLayout.modeSwitching`, `modeArrangements[id].behaviour`, `PluginModeSpec.group`
//          and `.behaviour`. See PLUGIN_API_VERSION's 1.32.0 note.
//   1.33.0 Kept in step with PLUGIN_API_VERSION 1.33.0. Additive: `ctx.scene.loadSavedGroup` and the
//          types `SceneGroupLoad` (with the group's `bounds`), `SceneGroupLoadOptions`. A `scene-info` panel with `asTab` is a
//          tab of the Scene panel (`SceneBody`'s strip, after core's groups), and `getSceneTabs`
//          on `@/viewer-core/plugins`, for a shell that draws that strip itself. `placeBox`'s
//          `resize` handles and `constrain.rotate: "xyz"` (`axes`), `ctx.scene.placeCamera` and the
//          types `BoxFace`, `PlaceBoxResize`, `PlaceCameraOptions`, `PlacedCamera`,
//          `PlacedCameraMode`, `PlacedCameraPose`.
//   1.34.0 Kept in step with PLUGIN_API_VERSION 1.34.0. Additive: Construction's phases on `Mode`
//          (`ConstructionRobotSim`, `ConstructionInstallationSim`), `ROBOTICS_SIMULATION_DOMAIN`,
//          `withCoreBehaviour` and the types `ModeSimulations`, `PluginModes`,
//          `PluginModeActivateOptions` on the root; `CoreModeDef.behaviour`,
//          `ModeBehaviour.simulations`, `SimulationProviderUi.mode`, `ctx.modes`.
//          See PLUGIN_API_VERSION's 1.34.0 note.
//   1.35.0 Kept in step with PLUGIN_API_VERSION 1.35.0. Additive: batches of simulation runs --
//          `StartSimulationBody.batch`, `SimulationRun.batch`, `simulationsApi.listBatches` and
//          `.listRunsPage`. See PLUGIN_API_VERSION's 1.35.0 note.
//   1.36.0 Kept in step with PLUGIN_API_VERSION 1.36.0. Additive: per-element associations --
//          `SelectionSnapshot.nodes` / `.group_id` and the type `ElementNodeRef` on the root;
//          `queryElementLinks`, `elementLinks`, `elementLinksApi`, `latestRun`, `useElementLinks`
//          and their types on `/app`. See PLUGIN_API_VERSION's 1.36.0 note.
//   1.37.0 Kept in step with PLUGIN_API_VERSION 1.37.0. Additive: robot-asset bundles --
//          `robotBundlesApi`, `saveBundle`, `ROBOT_BUNDLE_SUFFIX` and the bundle types on `/app`.
//          See PLUGIN_API_VERSION's 1.37.0 note.
//   1.38.0 Kept in step with PLUGIN_API_VERSION 1.38.0. Additive: `ctx.appearance` (appearance presets)
//          on the plugin context; nothing new on these entry points. See PLUGIN_API_VERSION's 1.38.0 note.
//   1.39.0 Kept in step with PLUGIN_API_VERSION 1.39.0. Additive: timeline markers, steps and frame
//          capture on `PluginPlayback`, the types `PluginPlaybackMarker`, `PluginPlaybackMarkerEntry`,
//          `PluginPlaybackMarkerKind`, `PluginPlaybackStepSize`, and `PlaybackActionSpec.icon:
//          "camera"`. See PLUGIN_API_VERSION's 1.39.0 note.
//   1.40.0 Kept in step with PLUGIN_API_VERSION 1.40.0. Additive: `ctx.effects` (visual effects at
//          runtime) on the plugin context; nothing new on these entry points. See PLUGIN_API_VERSION's 1.40.0 note.
//   1.41.0 Kept in step with PLUGIN_API_VERSION 1.41.0. Additive: scope-gated plugins --
//          `PluginSpec.access`, `PropertyProvider.access`, `CommandSpec.access`, `ctx.access`, and on
//          this entry `isPluginGateOpen(gate)`, `subscribePluginAccess(cb)` and the types `PluginAccess`,
//          `PluginAccessSpec`, `PluginAccessAnswer`. See PLUGIN_API_VERSION's 1.41.0 note.
//   1.42.0 Kept in step with PLUGIN_API_VERSION 1.42.0. Additive: on this entry,
//          `onUiShellSwitchNotice` and the types `UiShellSwitchNotice`, `UiShellSwitchReason`;
//          `skippedPluginReason`; `refIncludeState` and the type `RefInclude`; `applyProviderLayout`
//          and the type `PropertyProviderLayout`. `UiShellSwitcher`'s `confirm` prop is on `/app`
//          (the switcher component); `ObjectInfoBodyProps.providers` is on `/layout`.
//          `CORE_COMMAND_IDS.showComplement` (`core:show-complement`) is part of the existing
//          `CORE_COMMAND_IDS` export. See PLUGIN_API_VERSION's 1.42.0 note for the rest
//          (`BuilderRef.look`, a ref provider's `duplicate`, `PanelOverride.titleFor`,
//          `SceneOverlayFrame` and the `SceneHandle`/`SceneLines`/`SceneLabelOptions` fields it
//          gates, `SelectionSnapshot.selectionSource`, `fieldLabel`/`useFieldLabel`) -- all
//          already exported from here, newly given a version note.
//   1.43.0 Kept in step with PLUGIN_API_VERSION 1.43.0. Additive: on this entry,
//          `registerBuilderCellMenuItems`/`releaseBuilderCellMenuItems` and the types
//          `BuilderCellMenuContext`, `BuilderCellMenuItem`, `BuilderCellMenuItemProvider`;
//          `setIncludeParents` and the type `IncludeParentsRule`, with `IncludeState` gaining
//          "excluded-by-space" and "excluded-by-parent" and `refIncludeState` an optional `cells`;
//          `newModelSeed` and `BuilderDefaults.newModelDoc` (type `NewModelSeed`); the settings-profile
//          section registry (`registerSettingsSection`, `registeredSettingsSectionIds`,
//          `captureSections`, `applySections`, `defaultSections`, type `SettingsSection`). On
//          `/scene`: `getAssetExtras(sourceName)`. On `/app`: `lastOpenOrigin()` and the type
//          `OpenOrigin` ("restore" | null, set by `open()`'s new `origin` option). On `/layout`:
//          `KebabMenuItem` gains an optional `shortcut` (a key hint rendered right-aligned,
//          muted, in `PositionedMenu` -- the builder's cell context menu uses it for the actions
//          that used to be keyboard-only). See PLUGIN_API_VERSION's 1.43.0 note.
//   1.44.0 Kept in step with PLUGIN_API_VERSION 1.44.0. Additive: on this entry,
//          `registerBuilderMirrorRiders`/`releaseBuilderMirrorRiders` and the types
//          `BuilderMirrorRider`, `BuilderMirrorRiderContext` -- a plugin's own rider kind for the
//          builder's Mirror panel, carried over (its `apply`, in the SAME undo step as the
//          mirror) alongside the builtin Equipments/Openings riders.
//          Also: `basePanelTitle(id)` (a panel's own core/plugin-registered title, never a
//          shell's override -- so the command palette keeps matching a renamed panel by its
//          original name too); `isTopLevelPanel`/`listTopLevelPanels(env)` (every registered
//          panel that is not a tab/section hosted inside another, for a shell's own "every
//          panel" listing); `revealPanel(id, {tab})` (opens a panel and switches it to one of
//          its declared `PanelSpec.tabs`, through the panel's own `selectTab`); the type
//          `PanelTab` (`{id, label, aliases?, available?}`) and `PanelSpec`'s new `aliases`,
//          `tabs` and `selectTab` fields.
//          Also: on `/scene`, `registerSceneAnnotations`/`requestSceneAnnotationsRedraw` and the
//          types `SceneAnnotationSpec`/`SceneAnnotationLine` (a plugin's own world-space 3D
//          annotation lines with labels); `formatLength` re-exported alongside it. See
//          PLUGIN_API_VERSION's 1.44.0 note.
//   1.45.0 Kept in step with PLUGIN_API_VERSION 1.45.0. Additive: `asTab.group` on a panel slot,
//          and `SimulationBody`'s `groupPluginTabs` / `modelTabFirst` options (both default off:
//          a shell's Simulation panel is unchanged unless it opts in). See PLUGIN_API_VERSION's
//          1.45.0 note. Also additive: `setFileDropHandler` (and the types `FileDropHandler`,
//          `FileDropSetting`) for the app-wide file drop.
//   1.46.0 Kept in step with PLUGIN_API_VERSION 1.46.0. Additive: `ctx.timeline` and the types
//          `PluginTimeline`, `PluginTimelineKey`, `PluginTimelineTrack`, `PluginTimelineTrackHandle`,
//          `PluginSceneCameraInfo`; the core panel id `CORE_PANEL_IDS.timeline`. See
//          PLUGIN_API_VERSION's 1.46.0 note. Also additive: `asTab.supersedes` on an `admin` panel
//          slot and `RobotBundlesSection` (+ `RobotBundlesSectionProps`) on `/app`. Also additive:
//          the core panel id `CORE_PANEL_IDS.compileLog` (core's Compile log panel). And clean
//          panels: `WindowFrameProps.menuActions` / `onClose` / `panelId` (a window's actions as
//          data: buttons, right-click menu and palette commands), `LayoutPrefs.cleanPanels`; and
//          `dropTargetAt` sizes a grid node's edge zones in px (a fraction of the node, clamped).
//   1.47.0 Kept in step with PLUGIN_API_VERSION 1.47.0. Additive: `useIsAdmin`, `isAdminNow` and
//          `useViewAsUser` on `/app` -- the one role check, which follows an admin's "Show as user".
//   1.48.0 Kept in step with PLUGIN_API_VERSION 1.48.0. Additive: on `/scene`,
//          `currentCompiledResult()`/`subscribeCompiledResult(cb)` and the type
//          `CurrentCompiledResult` (the compiled procedural result Topology Output is actually
//          showing, whether or not anything compiled in this viewer session); `SceneAnnotationLine`
//          gains `arrows` (`"both" | "start" | "end" | "none"`). On `/layout`: `ViewToolbar`
//          (Topology Output's View picker), kept in step with `CORE_MODE_TOOLBARS` already
//          exported here. On the root: `setCellIncludeRule` and the types `CellIncludeRule`,
//          `CellInclude` (the cell analogue of `setIncludeParents`/`IncludeParentsRule`), now
//          keyed by an `owner` argument (backward compatible) and guarded so a throwing rule
//          disables only its own owner.
//          Also additive: `PluginModeSpec.toolbars` (a plugin's mode can now ask for core's own
//          ready-made toolbars, the same field a shell's own mode already had); an older core
//          simply never reads it, and `CoreModeToolbars` already skips an id it does not know.
//          Topology Input's per-kind "Show" toggles: `useKindVisibilityStore`/`kindVisible`/
//          `isKindVisible`/`kindToggles`/`cellKindKey`/`refKindKey`/`CELL_KIND_LABELS` on the
//          root; `BuilderRefProvider.visibilityKind` and `BuilderRef.visibilityKind` on
//          `/state/cellbuilder/refsSlice` (a provider's own kind-toggle group, carried onto
//          every ref it projects); `ModelTreeInput.kindVisible` and `kindHidden` on `ItemNode`/
//          `ModelGroupNode`/`ModelRefNode` (`buildModelTree`): a toggled-off item stays listed
//          (so it can still be found) but reads `kindHidden: true`. Nothing here removes an
//          item or a tree row; an older caller that never passes `kindVisible` sees
//          `kindHidden: false` throughout, exactly as before this feature existed.
//          Also additive: the mass-and-COG overview. `CORE_COMMAND_IDS.massOverlay`
//          (`core:view.mass-overlay`, part of the existing `CORE_COMMAND_IDS` export) is the
//          toolbar/menu toggle for a top-right overlay (total mass + COG, broken down by
//          contribution -- Beams/Plates/Equipment/Point masses/Design masses/Other, each with its
//          own include tick) and a COG marker, scoped to the 3D selection when there is one; core
//          draws both unconditionally (`MassOverlayController`), so an older core simply never
//          offers the toggle and never draws them. On `/layout`: `"mass"` joins
//          `CORE_MODE_TOOLBAR_IDS` and `CORE_MODE_TOOLBARS`, with `MassToolbar` the ready-made
//          button a mode's `toolbars` can list (`CommandButton` already covers building one by
//          hand). On `/scene`: `massTakeoffNow`, `MASS_CATEGORY_DEFS` and `useMassOverlayStore`
//          for a shell that wants the take-off's own numbers or ticks directly. The scene menu's
//          right-click on a selection gains "Centre of gravity…", turning the overlay on pinned to
//          that selection -- no new seam of its own (it is drawn by core's existing scene-menu
//          components, which a shell already hosts or replaces). The take-off itself moves to
//          SCHEMA_VERSION 3: `total_mass`/`total_cog` now include equipment and point masses, not
//          only beams and plates.
//          Also additive: on `/app`, `engineLoftProfile` / `loftProfile()` / `useLoftProfile()`
//          (`LoftProfile` = `{station_types, owns_structure, honours}`) -- what the selected (or
//          any named) engine advertises about `loft_members` (`ProceduralEngineSummary.
//          loft_profile`), the same lookup pair `engineFieldHelp` / `fieldHelp` / `useFieldHelp`
//          already is. See PLUGIN_API_VERSION's 1.48.0 note for the rest of the loft editing work
//          this release carries -- the loft slice's new actions and `loft.ts`'s preview-geometry
//          fixes are store/utility internals a shell reaches through the existing builder store,
//          not new named seams on this facade.
//          Also additive, on `/scene`'s `registerSceneAnnotations`: `SceneAnnotationLine` gains
//          `labelPixelHeight` (a CONSTANT screen size, CSS pixels, replacing the previous round's
//          distance-compensated world-space sizing -- `gridOverlay.ts` now asks for 12px on a
//          grid line's own name, 11 on a spacing figure); every label is now drawn through the
//          viewer's own label manager (`viewport/api/billboards.ts`'s `BillboardLayer`, the SAME
//          one load markers and FEA number labels already use, via the overlay manager) instead
//          of a sprite `sceneAnnotations.ts` built and sized by hand -- a constant screen size
//          and real section-plane clipping on either renderer, not approximated per registration.
//          Also additive: `currentViewAxis()` -- which principal axis (if any) the camera is
//          currently close enough to be looking along, with hysteresis (enter within 12 degrees,
//          leave past 18) -- `gridOverlay.ts`'s own view-plane mode reads it fresh from `lines()`
//          on every redraw; core itself redraws every registered id when the axis it reports
//          changes. An older core simply never has `currentViewAxis` at all (feature-detected,
//          `typeof ... === "function"`), and a plugin's `labelPixelHeight` is harmless on a core
//          that has not yet moved its labels onto the billboard layer -- it simply has nothing
//          there to read the field at all.
//          Also additive: `groupColorOverrides(modelId)` / `onGroupColorOverrideChange(cb)` -- the
//          user's own "Colour by group" per-group swatch, read-only, for a shell drawing its own
//          copy of a structure's colour (the Docked UI's grid overlay). Also additive: the
//          cell-type / opening-type registries (`ada.topo_model.register_procedural_cell_type` /
//          `register_procedural_opening_type`) and the `/cell-types` / `/opening-types` REST
//          routes take an engine, mirroring the structural-blueprint catalog; a caller that omits
//          it keeps today's `adapy-default`-only behaviour.
//   1.49.0 Registry ownership (see PLUGIN_API_VERSION's 1.49.0 note): commands, viewport HUDs and
//          job finishers stay with the owner that registered them.
//   1.50.0 Additive, on `@/viewer-core/scene`: `setDefaultTopologyViewModes`, `setTopologyViewMode`,
//          `applyTopologyTransparentView`, `reapplyTopologyTransparentView(forceInScope?)`,
//          `useTopologyViewStore` and `TopologyViewMode` -- per-mode Default/Transparent defaults
//          and picks; a directly loaded model now also gets the current view.
//   1.51.0 No new exports. On `@/viewer-core/scene`, the default of
//          `SceneAnnotationLine.labelPixelHeight` is now 20 px, was 12: a plugin that does not set
//          it has its labels drawn larger. A plugin that sets it sees no change; set 12 to keep
//          the old size.
//   1.52.0 Additive: a plugin's own rows on the builder's Duplicate panel,
//          `registerBuilderDuplicateRiders(rider)` / `releaseBuilderDuplicateRiders(id)`
//          (`BuilderDuplicateRider` = `{id, label, count(ctx), apply(ctx)}`,
//          `BuilderDuplicateRiderContext` = `{spaceNameMap, structure, docExtras}`), registered as the
//          mirror riders are; with spaces of several structures selected, both are called once per
//          structure. `BuilderRefProvider.duplicate` gets an optional second argument,
//          `{spaceNameMap?}`: the spaces copied along, original name -> copy's name. `kindToggles`
//          always lists Spaces, Equipment and Openings, and takes the registered providers' kinds as
//          an optional third argument.
//   1.53.0 Kept in step with PLUGIN_API_VERSION 1.53.0. Additive: `ctx.presentation` (the model with a
//          sea, a sun with shadows and painted steel, on the native viewport), and in `/scene`:
//          `listLoadedStructures`, `subscribeLoadedStructures`, `structureGeometry`,
//          `currentCameraPose`.
//   1.54.0 No new exports. Kept in step with PLUGIN_API_VERSION 1.54.0: clouds, foam, wet steel and
//          floating models on `ctx.presentation`, and its `save(file)`.
export const VIEWER_CORE_API_VERSION = "1.54.0";

// ---------------------------------------------------------------------------
// Plugin declaration. `registerPlugin` is how a package announces itself —
// including a shell, via `uiShells`. The slot HOSTS live in
// `@/viewer-core/plugins` (heavier import).
// ---------------------------------------------------------------------------
export {
  disablePlugin,
  getPlugin,
  getPluginModes,
  getRegisteredPlugins,
  isPluginGateOpen,
  notifyPluginActivationChanged,
  PLUGIN_API_VERSION,
  registerPlugin,
  skippedPluginReason,
  subscribePluginAccess,
} from "@/plugins/registry";
export type {
  ActivationPredicate,
  AdaPluginContext,
  PluginAccess,
  PluginAccessAnswer,
  PluginAccessSpec,
  PanelSlot,
  BoxFace,
  PlaceBoxOptions,
  PlaceBoxResize,
  PlacedBox,
  PlacedBoxMode,
  PlacedBoxPose,
  PlaceCameraOptions,
  PlacedCamera,
  PlacedCameraMode,
  PlacedCameraPose,
  PluginDockId,
  PluginLayers,
  PluginSimulations,
  PluginSimulationSubject,
  PluginSimulationSubjectHandle,
  PluginLayerState,
  PluginPlayback,
  PluginPlaybackMarker,
  PluginPlaybackMarkerEntry,
  PluginPlaybackMarkerKind,
  PluginPlaybackState,
  PluginPlaybackStepSize,
  PluginPlaybackTrack,
  PluginPlaybackTrackHandle,
  PluginTimeline,
  PluginTimelineKey,
  PluginTimelineTrack,
  PluginTimelineTrackHandle,
  PluginSceneCameraInfo,
  PluginSequenceChannel,
  PluginModeId,
  PluginModeSpec,
  PluginModes,
  PluginModeActivateOptions,
  PluginApiClient,
  PluginLogLevel,
  PluginRegion,
  PluginSpec,
  PluginTheme,
  RegisteredPlugin,
  RenderableFileProvider,
  ResultSidecarLoader,
  SceneBox,
  SceneColor,
  SceneColorFieldProvider,
  SceneColorFieldResult,
  SceneContact,
  SceneContactAnswer,
  SceneContactOptions,
  SceneContactPatch,
  SceneObjectRef,
  SceneElementOutline,
  SceneElementPaint,
  SceneFace,
  SceneHandle,
  SceneCleared,
  SceneGroupLoad,
  SceneGroupLoadOptions,
  SceneHighlight,
  SceneHighlightOptions,
  SceneHighlightRef,
  SceneObjectMatch,
  ScenePick,
  ScenePickOptions,
  ScenePickSession,
  SceneLabel,
  SceneImage,
  SceneImageRect,
  SceneImageSpec,
  SceneLabelOptions,
  SceneLayerLook,
  SceneLayerRef,
  SceneLineLayer,
  SceneLineLayerSpec,
  SceneLines,
  SceneModelPose,
  SceneModelSource,
  SceneOverlay,
  SceneOverlayFrame,
  ScenePointLayer,
  ScenePointLayerSpec,
  SelectedObjectBox,
  SidecarFetcher,
  SimulationOpenResultArgs,
  SimulationParameterFormArgs,
  SimulationFormSubject,
  SimulationProviderUi,
  StorageAssetType,
  StorageAssetTypeArgs,
  StorageAssetUpload,
  TopBarButtonSpec,
  UrlParamHandler,
} from "@/plugins/registry";

// ---------------------------------------------------------------------------
// UI shells — registration and resolution. The switcher COMPONENT lives in
// `@/viewer-core/app`; this half is data, so it stays dependency-free.
// ---------------------------------------------------------------------------
export {
  activeUiShell,
  activeUiShellId,
  activeUiShellVersion,
  bootUiShellId,
  buildDefaultUiShellId,
  canSwitchInPlace,
  carryOnShellSwitch,
  CORE_UI_SHELL_ID,
  getUiShell,
  listUiShells,
  loadedByShellSwitch,
  onUiShellSwitchNotice,
  setActiveUiShell,
  shellSwitchUrl,
  subscribeActiveUiShell,
  switchesInPlace,
  UI_SHELL_STORAGE_KEY,
  UI_SHELL_URL_PARAM,
} from "@/plugins/uiShells";
export type {
  RegisteredUiShell,
  ShellSwitchCarry,
  UiShellChrome,
  UiShellLayout,
  UiShellMode,
  UiShellResolution,
  UiShellSpec,
  UiShellSwitchNotice,
  UiShellSwitchReason,
} from "@/plugins/uiShells";
// A composed shell's modes (dependency-free; the switcher components are on `@/viewer-core/layout`).
export {
  activeModeDef,
  activeShellMode,
  builderPresence,
  listShellModes,
  modeOwnsSceneColor,
  modeShowsDeformation,
  modeStore,
  modeSwitching,
  offeredInMode,
  setShellMode,
  shellModesVersion,
  subscribeShellModes,
} from "@/layout/shellModes";
export type { CoreModeToolbarId, ModeState, ShellMode, ShellModeBadge } from "@/layout/shellModes";
// Core's modes as typed constants, their headings, and what a mode does (assigned per UI).
export {
  CORE_MODES,
  MODE_GROUPS,
  Mode,
  ModeGroup,
  ROBOTICS_SIMULATION_DOMAIN,
  coreModeDef,
  isCoreMode,
  withCoreBehaviour,
} from "@/layout/modes";
export type {
  BuilderPresence,
  CoreModeDef,
  CoreModeId,
  ModeBehaviour,
  ModeSimulations,
  ModeGroupId,
  ModeId,
  ModeSwitching,
  SceneModel,
  SceneScopeSpec,
} from "@/layout/modes";
export { CORE_MODE_TOOLBAR_IDS } from "@/layout/shellModes";
// The status bar's model: core's items by id, what an item is, the bars' look (`UiShellChrome.statusItems`). The bar itself is on `/layout`.
export { CORE_STATUS_ITEM_IDS, SHELL_BAR, isCoreStatusItem } from "@/layout/statusItems";
export type { CoreStatusItemId, StatusBarItem, StatusItemSpec } from "@/layout/statusItems";
export { SHELL_MODE_PARAM, setShellModeBadge, shellModeBadge } from "@/layout/shellModes";
export type { PanelOverride } from "@/layout/registry";
export type { FixedSize, GroupArrangement } from "@/layout/splitTree";
// Commands (menus, palette, keys share them) and HUDs over the view (dependency-free).
export { commandChord, commandRank, getCommand, listCommands, matchCommand, registerCommand, runCommand, unregisterCommand } from "@/layout/commands";
export type { CommandSpec, RegisteredCommand } from "@/layout/commands";
// Core's own commands, by id (registered for every composed shell), for a shell's menus.
export { CAMERA_VIEWS, CORE_COMMAND_IDS, cameraViewCommandId, themeCommandId, uiShellCommandId, workspaceCommandId } from "@/layout/coreCommandIds";
export type { CameraView, CoreCommandId } from "@/layout/coreCommandIds";
// The built-in Desktop UI (a composed shell core registers next to the classic one).
export { DESKTOP_RAIL_TOOLS, DESKTOP_UI_SHELL_ID, desktopUiShellSpec } from "@/layout/desktop/desktopShell";
// The marking menu's and the tool rail's rules (dependency-free; the components are on `@/viewer-core/layout`).
export {
  MARKING_DEAD_ZONE_PX,
  MARKING_DIRECTIONS,
  MARKING_HOLD_MS,
  MARKING_MENU_MAX_SECTORS,
  MARKING_MOVE_TOLERANCE_PX,
  MARKING_RADIUS_PX,
  MARKING_VIEWS_SUBMENU,
  MarkingGesture,
  defaultMarkingMenuItems,
  defaultMarkingMenuMore,
  directionOf,
  markingGestureOptions,
  markingMenuAvailability,
  resolveMarkingMenu,
  sectorAt,
  sectorOffset,
  stepSelection,
} from "@/layout/markingMenuModel";
export type {
  MarkingDirection,
  MarkingGestureOptions,
  MarkingMenuConfig,
  MarkingMenuContext,
  MarkingMenuGesture,
  MarkingMenuItemDef,
  MarkingRelease,
  MarkingSubmenu,
} from "@/layout/markingMenuModel";
export {
  RAIL_SEPARATOR,
  addRailTool,
  dedupeRail,
  isRailSeparator,
  migrateRailPrefs,
  moveRailTool,
  railConfig,
  railIsDefault,
  railTools,
  removeRailTool,
  tidyRail,
} from "@/layout/toolRailModel";
export type { RailPrefs, ToolRailConfig } from "@/layout/toolRailModel";
export { VIEWPORT_ANCHORS, registerViewportOverlay, unregisterViewportOverlay } from "@/layout/viewportOverlays";
export { registerToastSlot, unregisterToastSlot } from "@/layout/toastSlots";
export type { ToastSlotSpec } from "@/layout/toastSlots";
// Buttons in the playback transport, beside play and the run's Console (dependency-free).
export { notifyPlaybackActionsChanged, registerPlaybackAction, unregisterPlaybackAction } from "@/layout/playbackActions";
export type { PlaybackActionSpec } from "@/layout/playbackActions";
// The Builder's default engine and blueprint for a model whose doc names none, and (1.43.0)
// what to seed a brand-new model with in
// place of today's empty doc -- `BuilderDefaults.newModelDoc`, read by core's own
// `createAndOpenProceduralModel` through `newModelSeed`. All dependency-free (the imported
// `ProceduralDoc` on `NewModelSeed` is a type-only import, erased).
export { newModelSeed, setBuilderDefaults } from "@/state/cellbuilder/builderDefaults";
export type { BuilderDefaults, NewModelSeed } from "@/state/cellbuilder/builderDefaults";
export type { ViewportAnchor, ViewportOverlaySpec } from "@/layout/viewportOverlays";
// Shortcuts a shell or plugin adds; core's own keys are reserved (dependency-free).
export {
  RESERVED_SHORTCUTS,
  coreShortcutKeys,
  listDefaultShortcuts,
  listShortcuts,
  parseShortcut,
  registerShortcut,
  setShortcutOverrides,
  shortcutOverrides,
  subscribeShortcutBindings,
  unregisterShortcut,
} from "@/layout/shortcuts";
export type { KeyOverrides, LocalShortcutSpec, RegisteredShortcut, ShortcutKeys, ShortcutSpec } from "@/layout/shortcuts";
export { CORE_SHORTCUTS, CORE_SHORTCUT_GROUPS } from "@/layout/coreShortcutTable";
export type { CoreShortcutDef } from "@/layout/coreShortcutTable";
export { installShortcutDispatcher } from "@/layout/shortcutDispatch";
// A panel in a browser window of its own (dependency-free).
export {
  POPOUT_PARAM,
  SESSION_PARAM,
  WINDOW_PARAM,
  canPopOut,
  isPopoutPage,
  openPopout,
  openWindow,
  popoutPanelId,
  popoutSession,
  popoutUrl,
  popoutWindowId,
  windowTarget,
  windowUrl,
} from "@/layout/popout";
// State the main window mirrors to pop-out windows, and the actions they send back (dependency-free).
export {
  followMirror,
  hostMirror,
  listMirrorTopics,
  registerMirrorCommand,
  registerMirrorTopic,
  sendMirrorCommand,
} from "@/layout/windowMirror";
export type { MirrorCommand, MirrorTopic } from "@/layout/windowMirror";
// A tree mirrored in chunks, with visibility and selection deltas (dependency-free).
export {
  ROW_VISIBILITY_CODES,
  ROW_VISIBILITY_NAMES,
  SCENE_TREE_CHUNK,
  buildTree,
  flattenTree,
  sceneTreeTopic,
} from "@/layout/sceneTreeMirror";
export type {
  FlatTreeChunk,
  FlatTreeRoot,
  MirrorTreeNode,
  RowVisibilityName,
  SceneTreeMessage,
  SceneTreeSink,
  SceneTreeSource,
  SceneTreeTopicOptions,
} from "@/layout/sceneTreeMirror";
// Multi-window dashboards: the bus between the browser windows of one session (dependency-free).
export {
  CLAIM_WAIT_MS,
  HEARTBEAT_MS,
  LEAVE_GRACE_MS,
  MAIN_WINDOW_ID,
  MAIN_WINDOW_LABEL,
  MOVE_ACK_MS,
  STALE_MS,
  acceptPanels,
  broadcastTransport,
  claimSession,
  closedDashboardWindows,
  createWindowBus,
  defaultWindowLabel,
  emptyDashboard,
  findWindow,
  forgetWindow,
  isSessionId,
  isWindowBusMessage,
  isWindowId,
  mainWindowLive,
  memoryTransportHub,
  newSessionId,
  nextWindowId,
  nullTransport,
  panelsToReturn,
  readDashboard,
  recordWindow,
  resolveSessionId,
  sendPanel,
  windowBusChannelName,
  windowLabel,
  windowShowing,
} from "@/layout/windowBus";
export type {
  DashboardRecord,
  DashboardWindow,
  OutgoingWindowMessage,
  SendPanelOptions,
  WindowBus,
  WindowBusMessage,
  WindowBusMessageType,
  WindowBusOptions,
  WindowBusTransport,
  WindowGoneReason,
  WindowId,
  WindowInfo,
  WindowPresence,
} from "@/layout/windowBus";
export { isComposedShell } from "@/plugins/uiShells";
// Core's panel ids, for a composed shell's `layout` (dependency-free: the ids alone).
export { CORE_PANEL_IDS, CORE_PANEL_OWNER } from "@/layout/corePanelIds";
export type { CorePanelId } from "@/layout/corePanelIds";
export type { GridNode, GroupNode, SplitDir, SplitNode, ViewportNode } from "@/layout/splitTree";

// ---------------------------------------------------------------------------
// Panels (1.10.0) -- the catalogue of every panel, core's and plugins', and the
// intents that open and close one by id. Data and functions only, so it stays
// dependency-free; core's own panels are registered at bootstrap.
// ---------------------------------------------------------------------------
export {
  DEFAULT_PANEL_CAPABILITIES,
  placementFor,
} from "@/layout/panel";
export type {
  PanelAction,
  PanelMenuItem,
  PanelBinding,
  PanelBodyLoader,
  PanelCapabilities,
  PanelConstraints,
  PanelEnv,
  PanelFrameProps,
  PanelHostInfo,
  PanelId,
  PanelOwnerId,
  PanelPlacement,
  PanelPlacements,
  PanelProps,
  PanelSpec,
  PanelTab,
  PresetId,
  RegisteredPanel,
  ZoneId,
} from "@/layout/panel";
export {
  basePanelTitle,
  getPanel,
  isPanelAvailable,
  isTopLevelPanel,
  listPanels,
  listToolbarPanels,
  listTopLevelPanels,
  registerPanel,
} from "@/layout/registry";
export { hide, isPanelOpen, reveal, revealPanel, setRevealElsewhere, toggle } from "@/layout/reveal";
// A shell that shows Settings in its own window registers it here, so core's "open this setting" commands
// and the Options panel's Settings button open that window (on the setting's page). Light: no panels.
export { setSettingsHost } from "@/components/settings/settingsTab";
export type { SettingsHost } from "@/components/settings/settingsTab";
// The procedural model as the Model panel shows it: its tree (flat, or structure > space > component),
// the components' and structures' include flags, the structures' blueprint colours, and the Model panel's
// remembered view. Pure helpers (and one small store), so a shell draws its own Model panel from them.
export { DEFAULT_MODEL_VIEW, MODEL_VIEWS, buildModelTree, nodeItemIds } from "@/utils/cellbuilder/modelTree";
export type { GroupNode as ModelGroupNode, IncludeMark, ItemNode, ModelNode, ModelTreeInput, ModelView, RefNode as ModelRefNode } from "@/utils/cellbuilder/modelTree";
// Builder refs (1.31.0): the shape of a plugin's ref and of its provider; `registerBuilderRefs` is on /app.
export type { BuilderRef, BuilderRefEdit, BuilderRefProvider, BuilderRefSpec } from "@/state/cellbuilder/refsSlice";
// Topology Input's per-kind "Show" toggles (1.48.0): one toggle per kind the builder
// has (`kindToggles`): Spaces/Equipment/Openings always, a plugin's own ref kind opted in through
// `BuilderRefProvider.visibilityKind` above. Whether the model has any item of a kind plays no part. `useKindVisibilityStore` is the
// one state (remembered per browser, never the doc) a shell's own toggle buttons read and write;
// `kindVisible`/`isKindVisible` are the read-only rule `buildModelTree`'s own `kindVisible` input
// and a shell's toolbar both want, live or pure.
export { useKindVisibilityStore, kindVisible, KIND_VISIBILITY_STORAGE_KEY } from "@/state/kindVisibilityStore";
export { CELL_KIND_LABELS, cellKindKey, isKindVisible, kindToggles, refKindKey } from "@/utils/cellbuilder/kindVisibility";
export type { KindToggle } from "@/utils/cellbuilder/kindVisibility";
// Builder cell-menu items (1.43.0): a plugin's rows in the
// builder's 3D right-click menu for a picked space SIDE (e.g. a shell's per-side "Add
// modification…"). Unlike builder refs this needs no live scene handle or store, so the
// registration itself (not just its types) lives here rather than on /app. Core's own menu
// (CellBuilderContextMenu.tsx) reads the registered items through
// `@/plugins/builderCellMenuItems`'s `builderCellMenuItemsFor` directly -- not part of the
// public surface, so it is not re-exported here.
export { registerBuilderCellMenuItems, releaseBuilderCellMenuItems } from "@/plugins/builderCellMenuItems";
export type { BuilderCellMenuContext, BuilderCellMenuItem, BuilderCellMenuItemProvider } from "@/plugins/registryTypes/scene";
// Builder mirror riders (1.44.0): a plugin's own rider kind for the builder's Mirror panel (e.g.
// a shell's per-space config rows), carried over alongside the builtin Equipments/Openings
// riders. Same shape as the cell-menu items above: registration lives here directly, and
// mirrorSlice.ts reads the registered riders through `@/plugins/builderMirrorRiders`'s own
// `builderMirrorRiders()` -- not part of the public surface, so it is not re-exported here.
export { registerBuilderMirrorRiders, releaseBuilderMirrorRiders } from "@/plugins/builderMirrorRiders";
export type { BuilderMirrorRider, BuilderMirrorRiderContext } from "@/plugins/registryTypes/scene";
// Builder duplicate riders (1.52.0): the same for the builder's Duplicate panel. duplicateSlice.ts
// reads the registered riders through the module's own `builderDuplicateRiders()`, not exported here.
export { registerBuilderDuplicateRiders, releaseBuilderDuplicateRiders } from "@/plugins/builderDuplicateRiders";
export type { BuilderDuplicateRider, BuilderDuplicateRiderContext } from "@/plugins/registryTypes/scene";
export { isItemIncluded, itemIncludeState, setCellIncludeRule } from "@/utils/cellbuilder/include";
export type { CellInclude, CellIncludeRule, IncludeState } from "@/utils/cellbuilder/include";
export { refIncludeState } from "@/utils/cellbuilder/refInclude";
export type { RefInclude } from "@/utils/cellbuilder/refInclude";
// Ref exclusion by a parent core does not know the shape of (1.43.0): `IncludeState` gained "excluded-by-space" (a ref's or an equipment/opening's
// own SPACE has its own INCLUDE false -- the space's checkbox no longer cascades onto it, Classic
// included) and "excluded-by-parent" (`refIncludeState` folds in the answer of a plugin's
// registered rule, for a reason core never reads itself -- a plugin's own "conditions", say: a ref
// names conditions, left out when every one it names is unticked). `setIncludeParents` is the
// seam: a plugin registers its rule, `refIncludeState` reads it on every call. Feature-detect with
// `typeof setIncludeParents === "function"` on an older core.
export { setIncludeParents } from "@/utils/cellbuilder/refInclude";
export type { IncludeParentsRule } from "@/utils/cellbuilder/refInclude";
export { blueprintColour, blueprintsInUse, structureColour } from "@/utils/cellbuilder/blueprintColours";
// (1.48.0) The user's own "Colour by group" per-group swatch, read-only: a shell drawing its own
// copy of a structure's colour (the Docked UI's grid overlay, say) used to see only `groupColor`'s
// palette-by-position fallback, never a colour the user had actually picked, because nothing
// published the override store this reads (`state/cellbuilder/groupViewStore.ts`'s own header
// note has the full story). `groupColorOverrides(modelId)` is exactly `groupColor`'s own
// `overrides` parameter shape, so a caller passes it straight through; `onGroupColorOverrideChange`
// notifies when to redraw. Feature-detect: `typeof groupColorOverrides === "function"` on a core
// before this existed.
export { groupColorOverrides, onGroupColorOverrideChange } from "@/state/cellbuilder/groupViewStore";
// (1.29.0) Weld types as people read them: a weld type's ISO 2553 symbol as an SVG icon (generated from
// `ada.api.weld_symbols`, drawn in the browser, the same markup as the server's `to_svg`) and its short name.
// Pure, no stores.
export { weldSymbolSvg } from "@/utils/weldSymbols";
export type { WeldSymbolSide, WeldSymbolSvgOptions } from "@/utils/weldSymbols";
export { weldTypeName } from "@/utils/weldTypeNames";
export type { PanelController } from "@/layout/reveal";
export {
  listSceneTreeRoots,
  registerSceneTreeRoots,
} from "@/plugins/sceneTreeRoots";
export type { SceneTreeRootProvider } from "@/plugins/sceneTreeRoots";
export {
  applyProviderLayout,
  listPropertyProviders,
  providersFor,
  registerPropertyProvider,
} from "@/plugins/propertyProviders";
export type { ElementNodeRef, PropertyProvider, PropertyProviderLayout, SelectionSnapshot } from "@/plugins/propertyProviders";
export {
  alertDialog,
  confirmDialog,
  promptDialog,
  setDialogHost,
} from "@/plugins/dialogs";
// Files dropped on the window (1.45.0): core asks where to store them and opens them; a shell
// takes the drop itself with `setFileDropHandler(fn)` or turns it off with `setFileDropHandler(false)`.
export { setFileDropHandler } from "@/utils/fileDrop/fileDropHandler";
export type { FileDropHandler, FileDropSetting } from "@/utils/fileDrop/fileDropHandler";
export type {
  AlertOptions,
  ConfirmOptions,
  DialogHost,
  DialogText,
  DialogTone,
  PromptOptions,
} from "@/plugins/dialogs";
export {
  claimLoad,
  isLoadClaimed,
  loadClaimsVersion,
  releaseLoad,
  subscribeLoadClaims,
} from "@/plugins/loadClaims";
export { bindStoreFlag, watchStores } from "@/layout/bindings";
export type { FlagStore } from "@/layout/bindings";
export {
  CLASSIC_PRESET_ID,
  CLASSIC_ZONES,
  DOCKED_PRESET_ID,
  layoutDocKey,
} from "@/layout/layout";
export type {
  FloatState,
  LayoutDoc,
  LayoutPersistence,
  LayoutPrefs,
  LayoutPreset,
  ZoneDef,
  ZoneKind,
  ZoneState,
} from "@/layout/layout";

// ---------------------------------------------------------------------------
// Settings profiles (1.43.0) -- a named bundle of the settings several
// features register a SECTION for (today: the cell builder's grid step and
// snap distance -- the one thing nothing else persists; the camera mapping and
// the shortcut keys are `state/controlsProfileStore.ts`'s own, separate
// "controls and shortcuts profile", never a section here), applied only on an
// explicit user action (never at boot), kept across reloads as one versioned
// document in the browser. `registerSettingsSection` is the extension point: a
// plugin with its own per-user setting to carry across a reload adds a section
// the same way core's own does, without this module (or the one store that
// persists the named profiles) knowing about it. Dependency-free.
// ---------------------------------------------------------------------------
export {
  applySections,
  captureSections,
  defaultSections,
  registerSettingsSection,
  registeredSettingsSectionIds,
} from "@/utils/settings/settingsProfile";
export type { SettingsSection } from "@/utils/settings/settingsProfile";
