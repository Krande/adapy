// A UI shell composed from core (`UiShellSpec` without `load`): core's layout of
// floating and dockable panels, in documents of the shell's own (one per mode),
// starting from the shell's grids, under the shell's header and theme tokens.
// `AppRoot` (in `@/app`) wraps it in the routes, the sign-in gate and the viewer
// provider that every shell shares. Core's own UI is this layout with no shell
// (`spec` null), so a switch between it and a composed shell, or between two
// composed shells, only hands in another `spec` (see `UiShellHost`).

import React, {Suspense, useEffect, useLayoutEffect, useRef} from "react";

import {getPluginModes} from "@/plugins/registry";
import type {RegisteredUiShell, UiShellSpec} from "@/plugins/uiShells";
import {setFeaDeformationShown} from "@/utils/scene/fea/deformationGate";
import {notifyActiveModeSceneColor} from "@/utils/scene/fea/modeSceneColor";

import {useShellLook} from "./shellTheme";
import {commandsOwnedBy, registerCommand, unregisterCommand, type RegisteredCommand} from "./commands";
import {CORE_PANEL_OWNER} from "./corePanelIds";
import {registerShortcut, shortcutsOwnedBy, unregisterShortcut, type RegisteredShortcut} from "./shortcuts";
import {registerViewportOverlay, unregisterViewportOverlay, viewportOverlaysOwnedBy, type ViewportOverlaySpec} from "./viewportOverlays";
import {registerCoreCommands} from "./coreCommands";
import {ShortcutsDialogHost} from "@/components/options/ShortcutsModal";
import {CoreDialogsHost} from "./CoreDialogsHost";
import LayoutRoot from "./LayoutRoot";
import {MarkingMenuHost} from "./MarkingMenu";
import {ToolRail, ToolRailCustomiseHost} from "./ToolRail";
import {railConfig} from "./toolRailModel";
import {setPanelOverrides} from "./registry";
import {setClassicShell, setClassicToolbar, type ClassicArrangement} from "./presets/classicPlace";
import {modeAvailable, subscribeModeRequirements} from "./modeRequirements";
import {
  SHELL_MODE_PARAM,
  activeModeDef,
  initialShellMode,
  listShellModes,
  modeOwnsSceneColor,
  modeShowsDeformation,
  modeSwitching,
  setModeSwitching,
  setShellMode,
  setShellModes,
  subscribeShellModes,
  type ShellMode,
} from "./shellModes";
import {coreModeDef, Mode, withCoreBehaviour} from "./modes";
import {CORE_PANEL_IDS} from "./corePanelIds";
import type {GridNode} from "./splitTree";

/** Replace `from` panel id with `to` throughout a split tree (used to derive a companion FEA Setup grid). */
function replacePanelInGrid(node: GridNode, from: string, to: string): GridNode {
  if (node.kind === "viewport") return node;
  if (node.kind === "group") {
    const panels = node.panels.map((p) => (p === from ? to : p));
    const active = node.active === from ? to : node.active;
    return {...node, panels, active};
  }
  return {...node, children: node.children.map((c) => replacePanelInGrid(c, from, to))};
}

/** Which loaded models the active mode draws: lazy, as it reads the scene's stores. */
const ModeSceneScope = React.lazy(() => import("./ModeSceneScope").then((m) => ({default: m.ModeSceneScope})));

/** The core dialogs a command of the palette (or the top bar's Feedback button) opens in every layout, menus or not. */
export const PALETTE_DIALOGS = ["object-colour", "feedback", "report-issue"] as const;

/** Who holds the FEA model undeformed for a mode that shows no deformation. */
const MODE_DEFORMATION_OWNER = "shell-mode";

/** Where the active mode is remembered, per shell. */
const modeKey = (shellId: string) => `ada:shell-mode:${shellId}`;

function readMode(shellId: string): string | null {
  try {
    return localStorage.getItem(modeKey(shellId));
  } catch {
    return null;
  }
}

/** The shell's modes, then the plugins' (only when the shell has modes at all). */
export function shellModes(spec: UiShellSpec): ShellMode[] {
  const own = spec.layout?.modes ?? [];
  if (!own.length) return [];
  // The shell's own modes' toolbars run in the shell plugin's context.
  const shellPlugin = (spec as Partial<RegisteredUiShell>).pluginId;
  const mine: ShellMode[] = own.map((m, i) => ({
    id: m.id,
    // One of core's modes takes core's label, hint and heading unless the shell gives its own.
    label: m.label ?? coreModeDef(m.id)?.label ?? m.id,
    hint: m.hint ?? coreModeDef(m.id)?.hint,
    group: coreModeDef(m.id)?.group,
    icon: m.icon,
    order: m.order ?? i,
    pluginId: m.toolbar ? shellPlugin : undefined,
    // The shell's declared behaviour over core's default for the mode, field by field.
    behaviour: withCoreBehaviour(m.id, m.behaviour),
    ownsSceneColor: m.ownsSceneColor,
    showsDeformation: m.showsDeformation,
    toolbar: m.toolbar,
    toolbars: m.toolbars,
    requires: m.requires,
    open: m.open,
    ...(m.toolbarEnd && shellPlugin ? {shellToolbarEnd: m.toolbarEnd, shellPluginId: shellPlugin} : {}),
  }));
  // If a composed shell offers FEM > Partition without yet declaring FEM > FEA Setup, include
  // FEA Setup as its companion mode right after Partition so every shell can switch seamlessly.
  const partIdx = mine.findIndex((m) => m.id === Mode.FemPartition);
  if (partIdx >= 0 && !mine.some((m) => m.id === Mode.FemSetup)) {
    const setupDef = coreModeDef(Mode.FemSetup)!;
    const part = mine[partIdx];
    mine.splice(partIdx + 1, 0, {
      id: Mode.FemSetup,
      label: setupDef.label,
      hint: setupDef.hint,
      group: setupDef.group,
      order: part.order + 0.5,
      behaviour: withCoreBehaviour(Mode.FemSetup, undefined),
      toolbars: ["section"],
      open: [CORE_PANEL_IDS.feaSetup, CORE_PANEL_IDS.objectInfo],
    });
  }
  const extra = spec.layout?.modeArrangements ?? {};
  const theirs: ShellMode[] = getPluginModes()
    .filter(({mode}) => !own.some((m) => m.id === mode.id))
    .map(({pluginId, mode}) => ({
      id: mode.id,
      label: mode.label,
      hint: mode.hint,
      icon: mode.icon,
      order: mode.order ?? 100,
      group: mode.group,
      pluginId,
      // The plugin's own behaviour, with the shell's arrangement for the mode over it, field by field.
      behaviour: mode.behaviour || extra[mode.id]?.behaviour ? {...mode.behaviour, ...extra[mode.id]?.behaviour} : undefined,
      ownsSceneColor: mode.ownsSceneColor,
      // A plugin's mode opts in to the deformed model; the shell's own modes keep the default (shown).
      showsDeformation: mode.showsDeformation ?? false,
      // 1.48.0: a plugin's own ready-made core toolbars (`PluginModeSpec.toolbars`) -- the same
      // field `mine` above already read off a shell's own mode; a plugin's mode had no way to ask
      // for one at all before this -- a plugin mode had no route to a ready-made core toolbar.
      toolbars: mode.toolbars,
      toolbar: mode.toolbar,
      // The shell's controls for it run as the shell, apart from the mode's own (ShellModeToolbar).
      ...(extra[mode.id]?.toolbar && shellPlugin
        ? {shellToolbar: extra[mode.id]!.toolbar, shellPluginId: shellPlugin}
        : {}),
      ...(extra[mode.id]?.toolbarEnd && shellPlugin
        ? {shellToolbarEnd: extra[mode.id]!.toolbarEnd, shellPluginId: shellPlugin}
        : {}),
    }));
  return [...mine, ...theirs];
}

// The mode a shell opens in (kept on the light `./shellModes`, re-exported here as before).
export {initialShellMode} from "./shellModes";

/** What a plugin shell had registered under its plugin's id when it was taken down, put back when it is installed again. */
interface ShellRegistrations {
  commands: RegisteredCommand[];
  shortcuts: RegisteredShortcut[];
  overlays: (ViewportOverlaySpec & {owner: string})[];
}
const parked = new Map<string, ShellRegistrations>();

/** The plugin a shell's own registrations are kept under; null for core's shells. */
function shellOwner(spec: UiShellSpec | null): string | null {
  const owner = (spec as Partial<RegisteredUiShell> | null)?.pluginId;
  return owner && owner !== CORE_PANEL_OWNER ? owner : null;
}

/** What `spec`'s plugin has registered now: a shell's baseline, read without changing anything. */
export function shellBaseline(spec: UiShellSpec | null): ShellRegistrations | null {
  const owner = shellOwner(spec);
  return owner ? registrationsOf(owner) : null;
}

export function registrationsOf(owner: string): ShellRegistrations {
  return {
    commands: commandsOwnedBy(owner),
    // A command's own key is the command's: it comes back with it.
    shortcuts: shortcutsOwnedBy(owner).filter((s) => !s.id.startsWith("cmd:")),
    overlays: viewportOverlaysOwnedBy(owner),
  };
}

/**
 * Install shell `spec` (null: core's own UI) before the frame renders, which
 * reads it: its modes, its arrangements, the top bar, its panel overrides and
 * core's commands (the palette itself is core's, `CorePaletteHost`). Returns the
 * undo, which an in-place switch runs before installing the next shell:
 * everything a plugin's shell registered under its plugin's id while it was up
 * (commands, shortcuts, HUDs over the view), parked to come back if the shell
 * is installed again. What every install sets (modes, arrangements, the top bar,
 * overrides) the next install sets again. `baseline`: what the shell's plugin
 * had registered before the shell came up, when taken earlier than the install
 * (an in-place switch takes it while rendering, before the shell's chrome loads).
 */
export function installShell(spec: UiShellSpec | null, baseline?: ShellRegistrations | null): () => void {
  if (!spec) {
    // Core's own UI has no modes: nothing about a mode applies to it.
    setShellModes([]);
    setModeSwitching(undefined);
    setClassicShell(null);
    setClassicToolbar(true);
    setPanelOverrides(null);
    // Core's commands, for the palette (Ctrl+K) in core's own UI too.
    registerCoreCommands();
    return () => {};
  }
  const modes = shellModes(spec);
  const switching = spec.layout?.modeSwitching ?? {};
  const asked = typeof window !== "undefined" ? new URLSearchParams(window.location.search).get(SHELL_MODE_PARAM) : null;
  setModeSwitching(switching);
  setShellModes(modes, initialShellMode(modes, asked, readMode(spec.id), spec.layout?.defaultMode, switching));
  const byMode: Record<string, ClassicArrangement> = {};
  for (const m of spec.layout?.modes ?? []) byMode[m.id] = {grid: m.grid, open: m.open, docks: m.docks, cover: m.viewportCover};
  // Companion FEA Setup arrangement for shells that declare FemPartition without FemSetup.
  if (byMode[Mode.FemPartition] && !byMode[Mode.FemSetup]) {
    const p = byMode[Mode.FemPartition];
    byMode[Mode.FemSetup] = {
      grid: p.grid ? replacePanelInGrid(p.grid, CORE_PANEL_IDS.partition, CORE_PANEL_IDS.feaSetup) : undefined,
      open: [CORE_PANEL_IDS.feaSetup, CORE_PANEL_IDS.objectInfo],
      docks: p.docks,
      cover: p.cover,
    };
  }
  // A plugin's mode the shell has an arrangement for (it does not declare the mode itself).
  for (const [id, m] of Object.entries(spec.layout?.modeArrangements ?? {})) {
    if (!byMode[id]) byMode[id] = {grid: m.grid, open: m.open, docks: m.docks, cover: m.viewportCover};
  }
  setClassicShell(
    {
      id: spec.id,
      grid: spec.layout?.grid,
      open: spec.layout?.open,
      docks: spec.layout?.docks,
      modes: byMode,
      groups: spec.chrome?.groups,
      overlays: spec.chrome?.overlays,
      toastAnchor: spec.chrome?.toastAnchor,
      version: spec.layout?.version,
      migrate: spec.layout?.migrate,
      customisablePanels: spec.layout?.customisablePanels,
      globalPanels: spec.layout?.globalPanels,
      uiFreeze: spec.chrome?.uiFreeze,
    },
    listShellModes().map((m) => m.id),
  );
  setClassicToolbar(spec.chrome?.toolbar !== false);
  setPanelOverrides(spec.panels ?? null);
  // Core's own commands (`CORE_COMMAND_IDS`), for the shell's menus and palette.
  registerCoreCommands();
  // A plugin's shell: what it registered when it was last up comes back (a
  // module-level registration in its chrome runs only once a page).
  const owner = shellOwner(spec);
  // What the plugin had before its shell came up (taken before the parked ones come back).
  const before = owner ? (baseline ?? registrationsOf(owner)) : null;
  const back = owner ? parked.get(spec.id) : undefined;
  if (back) {
    parked.delete(spec.id);
    for (const {owner: o, ...c} of back.commands) registerCommand(c, o);
    for (const {owner: o, ...s} of back.shortcuts) registerShortcut(s, o);
    for (const {owner: o, ...v} of back.overlays) registerViewportOverlay(v, o);
  }
  return () => {
    if (!before) return;
    // What the plugin registered while its shell was up is the shell's (its
    // chrome's); what it had before (its feature plugin's) stays.
    const had = (ids: {id: string}[]) => new Set(ids.map((x) => x.id));
    const now = registrationsOf(owner!);
    const prev = {c: had(before.commands), s: had(before.shortcuts), o: had(before.overlays)};
    const taken: ShellRegistrations = {
      commands: now.commands.filter((c) => !prev.c.has(c.id)),
      shortcuts: now.shortcuts.filter((s) => !prev.s.has(s.id)),
      overlays: now.overlays.filter((v) => !prev.o.has(v.id)),
    };
    for (const c of taken.commands) unregisterCommand(c.id);
    for (const s of taken.shortcuts) unregisterShortcut(s.id);
    for (const v of taken.overlays) unregisterViewportOverlay(v.id);
    if (taken.commands.length || taken.shortcuts.length || taken.overlays.length) parked.set(spec.id, taken);
  };
}

/**
 * Keep shell `spec` installed: before the first render (nothing below reads it
 * yet), and again, after the previous one's undo, whenever an in-place switch
 * hands in another one. A switch installs in a layout effect, before the
 * browser paints: the install tells the stores' subscribers (the menu bar, the
 * frame), which must not be updated while this component renders. They render
 * once more with the new shell before anything is shown. The frame below keeps
 * its state, the 3D canvas included.
 */
function useInstalledShell(spec: UiShellSpec | null): void {
  const installed = useRef<{spec: UiShellSpec | null; undo: () => void} | null>(null);
  if (!installed.current) installed.current = {spec, undo: installShell(spec)};
  // The incoming shell's baseline, read while rendering (it changes nothing),
  // before its chrome's chunks run and register anything.
  const baseline = useRef<{spec: UiShellSpec | null; regs: ShellRegistrations | null} | null>(null);
  if (installed.current.spec !== spec && baseline.current?.spec !== spec) baseline.current = {spec, regs: shellBaseline(spec)};
  useLayoutEffect(() => {
    if (!installed.current) installed.current = {spec, undo: installShell(spec)};
    else if (installed.current.spec !== spec) {
      installed.current.undo();
      const regs = baseline.current?.spec === spec ? baseline.current.regs : undefined;
      installed.current = {spec, undo: installShell(spec, regs)};
    }
    baseline.current = null;
  }, [spec]);
  useEffect(
    () => () => {
      installed.current?.undo();
      installed.current = null;
    },
    [],
  );
}

/** Remember the active mode, and let core suspend or restore the FEA colouring for it. */
function useModeEffects(shellId: string | null): void {
  useEffect(() => {
    if (shellId === null) return;
    const report = () => {
      // A shell without modes has nothing to report, as core's own UI does not.
      if (!listShellModes().length) return;
      const mode = activeModeDef();
      // What the mode declared (`behaviour`), else its older flags.
      notifyActiveModeSceneColor(mode ? {id: mode.id, ownsSceneColor: modeOwnsSceneColor(mode)} : null);
      // A mode that shows no deformation holds the FEA model undeformed while it is active.
      setFeaDeformationShown(MODE_DEFORMATION_OWNER, modeShowsDeformation(mode));
      // T3: a mode's own `toolbars` naming "view" is the one place that control is shown; leaving
      // it puts the scene back to Default, returning to it restores the user's own pick.
      void import("@/utils/scene/topologyTransparentView").then(({notifyActiveModeTopologyView}) =>
        notifyActiveModeTopologyView(!!mode?.toolbars?.includes("view")),
      );
      if (!mode || modeSwitching().remember === false) return;
      try {
        localStorage.setItem(modeKey(shellId), mode.id);
      } catch {
        // Storage unavailable: the shell starts in its first mode next time.
      }
    };
    // A mode whose requirement no longer holds (the builder's model was closed) hands over to the
    // shell's fallback (`modeSwitching.fallback`) when that one is on offer, else the first that is.
    const settle = () => {
      const cur = activeModeDef();
      if (!cur || modeAvailable(cur)) return;
      const offered = listShellModes().filter(modeAvailable);
      const next = offered.find((m) => m.id === modeSwitching().fallback) ?? offered[0];
      if (next) setShellMode(next.id);
    };
    settle();
    report();
    const unsubscribe = subscribeShellModes(report);
    const unsubscribeAvailable = subscribeModeRequirements(settle);
    return () => {
      unsubscribe();
      unsubscribeAvailable();
      setFeaDeformationShown(MODE_DEFORMATION_OWNER, true);
      // Leaving the shell (an in-place switch): a mode that owned the scene
      // colouring gives it back, as leaving that mode would.
      notifyActiveModeSceneColor(null);
      // T3: the shell going away is leaving Topology Output's scope too, same as any other mode change.
      void import("@/utils/scene/topologyTransparentView").then(({notifyActiveModeTopologyView}) =>
        notifyActiveModeTopologyView(false),
      );
    };
  }, [shellId]);
}

/** The status bar loads when a shell composes one (`UiShellChrome.statusItems`). */
const StatusBar = React.lazy(() => import("./StatusBar"));

/** A composed chrome slot (Header / Footer / Rail / StatusBar) that throws degrades to an
 * empty slot instead of taking the whole shell down with it (the `UiShellHost` boundary one level
 * up would otherwise fall back to Classic for a crash in one strip). Only wraps a NON-core shell's
 * slots (`ComposedLayout` below renders this only while `spec` is set): core's own UI has no
 * shell-supplied chrome to protect here, and swallowing one of ITS render errors would hide a real
 * core bug instead of surfacing it (Classic stays exactly as it behaves today). */
class ChromeSlotBoundary extends React.Component<{slot: string; children: React.ReactNode}, {crashed: boolean}> {
  state = {crashed: false};

  static getDerivedStateFromError(): {crashed: boolean} {
    return {crashed: true};
  }

  componentDidCatch(error: Error): void {
    console.error(`[plugins] the "${this.props.slot}" chrome slot crashed; showing nothing there`, error);
  }

  render(): React.ReactNode {
    return this.state.crashed ? null : this.props.children;
  }
}

/**
 * The React key of shell `shellId`'s chrome slot `slot`. Header, Footer and the status bar are
 * siblings under one element, so the key must differ per slot as well as per shell: with the
 * shell's id alone on all three, React saw duplicate keys, and an in-place switch to a shell
 * without that chrome (core's own UI) left one of them, the header, mounted on screen.
 */
function slotKey(shellId: string, slot: string): string {
  return `${shellId}:${slot}`;
}

/**
 * Core's layout dressed as shell `spec`, or as core's own UI for null. An
 * in-place switch hands in another `spec` (`UiShellHost`, `CoreShellRoot`):
 * the elements around the layout keep their places, so the layout (and the 3D
 * canvas in it) is never remounted; only the chrome, the modes and the look change.
 * `children` replaces the layout (tests).
 */
export default function ComposedLayout({spec, children}: {spec: UiShellSpec | null; children?: React.ReactNode}) {
  useInstalledShell(spec);
  useShellLook(spec ?? undefined);
  useModeEffects(spec?.id ?? null);
  const lazyOf = (load?: () => Promise<{default: React.ComponentType}>) => (load ? React.lazy(load) : null);
  const Header = React.useMemo(() => lazyOf(spec?.chrome?.header), [spec]);
  const Footer = React.useMemo(() => lazyOf(spec?.chrome?.footer), [spec]);
  // Without a footer of its own, the shell's `statusItems` are core's status bar.
  const statusItems = spec?.chrome?.footer ? undefined : spec?.chrome?.statusItems;
  // `chrome.rail`: core's tool rail (`{tools}`), or a component of the shell's own.
  const railSlot = spec?.chrome?.rail;
  const Rail = React.useMemo(() => lazyOf(typeof railSlot === "function" ? railSlot : undefined), [railSlot]);
  const tools = React.useMemo(() => railConfig(railSlot), [railSlot]);
  // Wrapped in its own ErrorBoundary ONLY for a composed (non-core) shell -- see ChromeSlotBoundary.
  const slot = (name: string, C: React.ComponentType | null) => {
    if (!C) return null;
    const suspended = (
      <Suspense fallback={null}>
        <C />
      </Suspense>
    );
    // The key names the shell: without it, switching IN PLACE from one non-core shell to another
    // keeps the same ChromeSlotBoundary instance (same position in the tree, same slot name), so a
    // boundary that had already crashed for the shell just left stayed crashed -- rendering
    // nothing for the new shell's own Header/Footer/Rail even though it never threw.
    // The key names the slot as well as the shell (`slotKey`): Header, Footer and the status bar
    // are siblings, and with one key between them React could not tell them apart.
    return spec ? (
      <ChromeSlotBoundary key={slotKey(spec.id, name)} slot={name}>
        {suspended}
      </ChromeSlotBoundary>
    ) : (
      suspended
    );
  };
  // Every child keeps its position whatever the shell draws (a missing slot is
  // a hole, not a shift), so React keeps the layout's element across a switch.
  return (
    <div className="flex h-full w-full flex-col">
      {slot("Header", Header)}
      <div className="flex min-h-0 w-full flex-1 flex-row">
        {(Rail || tools) && (
          <div className="relative h-full shrink-0">{tools ? <ToolRail shell={spec!.id} config={tools} /> : slot("Rail", Rail)}</div>
        )}
        <div className="relative h-full min-w-0 flex-1">{children ?? <LayoutRoot />}</div>
      </div>
      {slot("Footer", Footer)}
      {statusItems &&
        (spec ? (
          <ChromeSlotBoundary key={slotKey(spec.id, "StatusBar")} slot="StatusBar">
            <Suspense fallback={null}>
              <StatusBar items={statusItems} />
            </Suspense>
          </ChromeSlotBoundary>
        ) : (
          <Suspense fallback={null}>
            <StatusBar items={statusItems} />
          </Suspense>
        ))}
      {/* The marking menu over the 3D view, where the served UI has it on (nothing otherwise). */}
      <MarkingMenuHost />
      {/* Which loaded models the active mode draws, where its UI declared it (`behaviour.scene`); nothing otherwise. */}
      <Suspense fallback={null}>
        <ModeSceneScope />
      </Suspense>

      {/* Core's rail's customise dialog (Window -> Customise tool rail…, the rail's own button). */}
      {spec && tools && <ToolRailCustomiseHost shell={spec.id} config={tools} />}

      {/* The shortcuts dialog, for a menu's "Keyboard shortcuts" (`core:shortcuts`). */}
      {spec && <ShortcutsDialogHost />}
      {/* Help -> About and File -> Export (`core:about`, `core:export-*`). */}
      {spec ? <CoreDialogsHost /> : <CoreDialogsHost only={PALETTE_DIALOGS} />}
    </div>
  );
}
