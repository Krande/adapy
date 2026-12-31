// The Desktop UI's menu bar, drawn by core above the layout in place of the
// classic top bar of buttons: File, Edit, View, Modes, Window and Help over
// core's commands, the mode switcher with the active plugin mode's toolbar, the
// plugins' top-bar buttons and the command palette's button.

import React, {useEffect, useRef} from "react";

import {PluginTopBarButtons} from "@/plugins/PluginSlots";
import {THEME_PRESETS} from "@/state/themeStore";

import {listUiChoices} from "../uiChoices";
import {MenuBar, openCommandPalette} from "../CommandPalette";
import {useWorkspaceNames} from "../coreCommands";
import {Mode, ModeGroup} from "../modes";
import {ShellModeToolbar, useShellMode} from "../ShellModeSwitcher";
import {shellModeBadge, type ShellMode} from "../shellModes";
import {desktopMenus} from "./desktopMenus";
import {DESKTOP_BAR} from "./desktopShell";

const MODE_BUTTON = (active: boolean) =>
  "inline-flex h-6 items-center rounded-sm px-2 text-xs font-medium transition-colors " +
  (active ? "bg-[var(--ada-accent,#3b82f6)] text-white" : "text-[var(--ada-tab-text,#d1d5db)] hover:bg-white/10");

const SUBTAB_BUTTON = (active: boolean) =>
  "inline-flex h-6 items-center rounded-sm px-2 text-xs font-medium transition-colors " +
  (active
    ? "bg-cyan-700 text-white"
    : "text-[var(--ada-tab-text,#d1d5db)] hover:bg-white/10");

const PLUGIN_BUTTON = (active: boolean) =>
  "inline-flex h-7 w-7 items-center justify-center rounded-sm transition-colors " +
  (active ? "bg-[var(--ada-tab-active-bg,#374151)]" : "hover:bg-white/10");

const THEMES = Object.keys(THEME_PRESETS);

interface ModeGroupSpec {
  readonly id: string;
  readonly modeGroup: string;
  readonly label: string;
  readonly hint: string;
  readonly defaultSubtab: string;
  readonly subtabs: readonly {id: string; label: string; hint: string}[];
  /** Additional plugin mode ids (that omit `group`) folded at the end of this group when installed. */
  readonly extraModeIds?: readonly string[];
}

const DESKTOP_MODE_GROUPS: readonly ModeGroupSpec[] = [
  {
    id: "fea",
    modeGroup: ModeGroup.Fem,
    label: "FEA",
    hint: "FEA workspace: Partition, Setup, Results, and checks",
    defaultSubtab: Mode.FemResults,
    subtabs: [
      {id: Mode.FemPartition, label: "Partition", hint: "Partition geometry and inspect volume mesh"},
      {id: Mode.FemSetup, label: "Setup", hint: "Assign boundary conditions, loads, couplings, and run local solvers"},
      {id: Mode.FemResults, label: "Results", hint: "Inspect and compare FEA solver results"},
    ],
    extraModeIds: ["capacity"],
  },
  {
    id: "construction",
    modeGroup: ModeGroup.Construction,
    label: "Construction",
    hint: "Construction workflows: Fabrication and Installation",
    defaultSubtab: Mode.ConstructionRobotSim,
    subtabs: [
      {id: Mode.ConstructionRobotSim, label: "Fabrication", hint: "Robot welding and fabrication simulation"},
      {id: Mode.ConstructionInstallationSim, label: "Installation", hint: "Offshore / site installation simulation"},
    ],
  },
];

const GROUP_BY_MODE_ID = new Map<string, ModeGroupSpec>(
  DESKTOP_MODE_GROUPS.flatMap((g) => [
    ...g.subtabs.map((s) => [s.id, g] as const),
    ...(g.extraModeIds ?? []).map((id) => [id, g] as const),
  ]),
);

const GROUP_BY_MODE_GROUP = new Map<string, ModeGroupSpec>(
  DESKTOP_MODE_GROUPS.map((g) => [g.modeGroup, g] as const),
);

function groupForMode(m: ShellMode): ModeGroupSpec | null {
  return GROUP_BY_MODE_ID.get(m.id) ?? (m.group ? GROUP_BY_MODE_GROUP.get(m.group) ?? null : null);
}

interface ResolvedSubtab {
  readonly id: string;
  readonly label: string;
  readonly hint: string;
  readonly icon?: React.FC;
}

function resolveGroupSubtabs(group: ModeGroupSpec, modes: readonly ShellMode[]): ResolvedSubtab[] {
  const byId = new Map(modes.map((m) => [m.id, m] as const));
  const out: ResolvedSubtab[] = [];
  const seen = new Set<string>();
  for (const s of group.subtabs) {
    const m = byId.get(s.id);
    if (!m) continue;
    seen.add(s.id);
    out.push({id: s.id, label: s.label, hint: s.hint, icon: m.icon});
  }
  // Any plugin mode belonging to this group (via `group` or `extraModeIds`, e.g. `capacity`) lands after core subtabs.
  for (const m of modes) {
    if (seen.has(m.id)) continue;
    if (groupForMode(m)?.id === group.id) {
      seen.add(m.id);
      out.push({id: m.id, label: m.label, hint: m.hint ?? m.label, icon: m.icon});
    }
  }
  return out;
}

/** Desktop UI mode switcher: collapses FEA (`Partition | Setup | Results | ...`) and Construction
 *  (`Fabrication | Installation`) under single top-level buttons with contextual subtabs. */
function DesktopModeSwitcher() {
  const {modes, active, setMode} = useShellMode();
  const lastByGroupRef = useRef<Record<string, string>>({
    fea: Mode.FemResults,
    construction: Mode.ConstructionRobotSim,
  });

  const activeModeObj = active ? modes.find((m) => m.id === active) ?? null : null;
  const activeGroup = activeModeObj ? groupForMode(activeModeObj) : null;

  useEffect(() => {
    if (active && activeGroup) {
      lastByGroupRef.current[activeGroup.id] = active;
    }
  }, [active, activeGroup]);

  if (!modes.length) return null;

  const topItems: ({kind: "mode"; mode: ShellMode} | {kind: "group"; group: ModeGroupSpec; subtabs: ResolvedSubtab[]})[] = [];
  const insertedGroups = new Set<string>();

  for (const m of modes) {
    const grp = groupForMode(m);
    if (grp) {
      if (!insertedGroups.has(grp.id)) {
        const subtabs = resolveGroupSubtabs(grp, modes);
        if (subtabs.length > 0) {
          topItems.push({kind: "group", group: grp, subtabs});
          insertedGroups.add(grp.id);
        }
      }
      continue;
    }
    topItems.push({kind: "mode", mode: m});
  }

  const activeSubtabs = activeGroup ? resolveGroupSubtabs(activeGroup, modes) : [];

  return (
    <div className="mx-4 flex shrink-0 items-center gap-2">
      <div
        className="flex shrink-0 items-center gap-0.5 rounded-md border border-[var(--ada-window-border,#374151)] bg-white/5 p-0.5"
        role="group"
        aria-label="Mode"
      >
        {topItems.map((item) => {
          if (item.kind === "group") {
            const {group, subtabs} = item;
            const on = activeGroup?.id === group.id;
            const remembered = lastByGroupRef.current[group.id];
            const target = subtabs.some((s) => s.id === remembered) ? remembered : subtabs[0].id;
            return (
              <button
                key={`group-${group.id}`}
                type="button"
                className={`relative ${MODE_BUTTON(on)}`}
                aria-pressed={on}
                title={group.hint}
                aria-label={group.label}
                data-testid={`desktop-mode-${group.id}`}
                onClick={() => setMode(target)}
              >
                <span>{group.label}</span>
              </button>
            );
          }
          const m = item.mode;
          const Icon = m.icon;
          const on = m.id === active;
          const badge = shellModeBadge(m.id);
          const note = badge === null ? "" : badge === "dot" ? " (something new here)" : ` (${badge} waiting)`;
          return (
            <button
              key={m.id}
              type="button"
              className={`relative ${MODE_BUTTON(on)}`}
              aria-pressed={on}
              title={(m.hint ?? m.label) + note}
              aria-label={m.label + note}
              onClick={() => setMode(m.id)}
            >
              {Icon && <Icon />}
              <span>{m.label}</span>
              {badge !== null && (
                <span
                  aria-hidden="true"
                  className={
                    badge === "dot"
                      ? "absolute -right-0.5 -top-0.5 h-2 w-2 rounded-full bg-[var(--ada-accent,#3b82f6)]"
                      : "absolute -right-1.5 -top-1.5 min-w-4 rounded-full bg-[var(--ada-accent,#3b82f6)] px-1 text-[10px] leading-4 text-white"
                  }
                >
                  {badge === "dot" ? null : badge}
                </span>
              )}
            </button>
          );
        })}
      </div>

      {activeGroup && activeSubtabs.length > 0 && (
        <div
          className="flex shrink-0 items-center gap-0.5 rounded-md border border-cyan-700/70 bg-cyan-950/40 p-0.5"
          role="tablist"
          aria-label={`${activeGroup.label} subtabs`}
          data-testid={`desktop-${activeGroup.id}-subtabs`}
        >
          {activeSubtabs.map((s) => {
            const on = s.id === active;
            const Icon = s.icon;
            const badge = shellModeBadge(s.id);
            const note = badge === null ? "" : badge === "dot" ? " (something new here)" : ` (${badge} waiting)`;
            return (
              <button
                key={s.id}
                type="button"
                role="tab"
                aria-selected={on}
                className={`relative gap-1 ${SUBTAB_BUTTON(on)}`}
                title={s.hint + note}
                data-testid={`desktop-${activeGroup.id}-subtab-${s.label.toLowerCase()}`}
                onClick={() => setMode(s.id)}
              >
                {Icon && <Icon />}
                <span>{s.label}</span>
                {badge !== null && (
                  <span
                    aria-hidden="true"
                    className={
                      badge === "dot"
                        ? "absolute -right-0.5 -top-0.5 h-2 w-2 rounded-full bg-[var(--ada-accent,#3b82f6)]"
                        : "absolute -right-1.5 -top-1.5 min-w-4 rounded-full bg-[var(--ada-accent,#3b82f6)] px-1 text-[10px] leading-4 text-white"
                    }
                  >
                    {badge === "dot" ? null : badge}
                  </span>
                )}
              </button>
            );
          })}
        </div>
      )}
    </div>
  );
}

/** The menus, rebuilt when the modes or the saved workspaces change. */
export function useDesktopMenus() {
  const {modes} = useShellMode();
  const workspaces = useWorkspaceNames();
  return React.useMemo(() => desktopMenus({modes, workspaces, shells: listUiChoices().map((c) => ({id: c.key})), themes: THEMES}), [modes, workspaces]);
}

const DesktopHeader: React.FC = () => {
  const menus = useDesktopMenus();
  return (
    <div className={`${DESKTOP_BAR} h-9 border-b px-1`} data-desktop-header="">
      <div className="shrink-0">
        <MenuBar menus={menus} />
      </div>
      {/* One row: the menus, the mode switcher (with FEA subtabs when active), the mode's toolbars,
          then the plugins' buttons and the palette pinned right. */}
      <DesktopModeSwitcher />
      <ShellModeToolbar />
      <div className="flex shrink-0 items-center gap-1">
        <PluginTopBarButtons navBtnClass={PLUGIN_BUTTON} />
      </div>
      <button
        type="button"
        className="shrink-0 rounded-sm px-2 py-1 text-xs hover:bg-white/10"
        title="Search every command"
        onClick={openCommandPalette}
      >
        Commands <kbd className="text-[var(--ada-panel-text-muted,#9ca3af)]">Ctrl+K</kbd>
      </button>
    </div>
  );
};

export default DesktopHeader;
