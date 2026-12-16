// Commands: named actions a shell's menu bar, its command palette and its keys
// all run, so they agree. A shell or a plugin registers its own; core adds one
// per panel (show or hide it) and one per mode of a composed shell (switch to it).
// A command with `keys` is also a shortcut (`./shortcuts`).
//
// Dependency-free, so the facade root can export it.

import type React from "react";

import type { ElementJob } from "./elements";

import type { PanelId, PanelTab } from "./panel";
import { basePanelTitle, isTopLevelPanel, listPanels } from "./registry";
import { activeShellMode, listShellModes, setShellMode } from "./shellModes";
import { commandInMode } from "./coreCommandModes";
import { setShortcutModeGate } from "./shortcutDispatch";
import { modeAvailable } from "./modeRequirements";
import { isPanelOpen, revealPanel, toggle as togglePanel } from "./reveal";
import { isGateOpen, noteGatedRegistration, subscribePluginAccess } from "@/plugins/pluginAccess";
import { setPanelActionCommandSink } from "./cleanPanels";
import { coreShortcutKeys, registerShortcut, registerShortcutSource, shortcutOverrides, unregisterShortcut, type ShortcutKeys } from "./shortcuts";

export interface CommandSpec {
  /** Unique, e.g. `"my-shell:file.open"`. A later registration under the same id replaces it. */
  id: string;
  label: string;
  /** Extra words the palette finds the command by ("spacemouse", "3dconnexion"): matched beside the label, the group and the id. */
  keywords?: readonly string[];
  /** Where the palette lists it, and the menu a shell may put it in. Default "Commands". */
  group?: string;
  icon?: React.FC;
  /** Also a shortcut (core's own keys are refused, see `RESERVED_SHORTCUTS`). */
  keys?: ShortcutKeys;
  /**
   * The id of a core shortcut (`core:...`, see `CORE_SHORTCUTS`) that does what this command does:
   * its chord is shown beside the command, read from the registry, so the menu, the dialog and the
   * binding share one definition. Binds nothing itself. Ignored when `keys` is given.
   */
  shortcut?: string;
  /**
   * A display-only chord, bound to nothing, for a key handled outside the registry. Prefer `shortcut`.
   * Ignored when `keys` or a known `shortcut` is given.
   */
  chordLabel?: string;
  run(): void;
  /** Offered at all right now; default always. */
  when?(): boolean;
  /** Offered but not runnable now, and why (shown greyed, with this as the reason). */
  disabledReason?(): string | null;
  /** Ticked in a menu (a toggle's state). */
  checked?(): boolean;
  /**
   * Subscribe to what `checked` and `disabledReason` read (a store's `subscribe`); returns the
   * unsubscribe. A toolbar button (`CommandButton`) then redraws when that changes, from wherever
   * it was changed (a menu, a key, another panel). Without it the button shows the state of its
   * last render.
   */
  watch?(onChange: () => void): () => void;
  /**
   * The scope-gated plugin this command belongs to (plugin API 1.41.0): a gate id, as
   * `PluginSpec.access` names it. The command is neither listed nor run, and its keys do nothing,
   * wherever an admin has not turned that plugin on for the open scope or for the user.
   */
  access?: string;
  /**
   * The shell modes it applies to (a mode id, as `ShellMode.id`); none given: every mode. Not offered
   * in another mode: left off the tool rail, and its keys do nothing there. A plugin's tool for its
   * own mode names that mode. See `coreCommandModes.ts` for core's.
   */
  modes?: readonly string[];
  /** The shell modes it does NOT apply to (the rest of `modes`). */
  exceptModes?: readonly string[];
  /**
   * What running it does: acts once (`action`), flips a state (`toggle`), sets a setting's value
   * (`setting`; the palette keeps these behind its `>` scope), or goes somewhere -- a panel, a
   * mode, a page (`navigate`). Default: `commandKind`'s guess (`toggle` with `checked`, else `action`).
   */
  kind?: CommandKind;
  /** The job it belongs to (the palette's headings). Default: `commandJob`'s guess from its group. */
  job?: ElementJob;
}

export type CommandKind = "action" | "toggle" | "setting" | "navigate";

/** Where a command was run from: recorded with each run (recents, and the usage signals to come). */
export type CommandRunSource = "palette" | "click" | "shortcut" | "rail" | "radial" | "menu" | "element" | "api";

/** A command's kind: its own, else `navigate` for a panel or mode command, `toggle` with `checked`, else `action`. */
export function commandKind(c: Pick<CommandSpec, "id" | "kind" | "checked">): CommandKind {
  if (c.kind) return c.kind;
  if (c.id.startsWith("panel:") || c.id.startsWith("mode:")) return "navigate";
  return c.checked ? "toggle" : "action";
}

/** The job each of core's palette groups belongs to, for a command that names none. */
const GROUP_JOBS: Readonly<Record<string, ElementJob>> = {
  File: "files",
  Edit: "tree",
  Selection: "tree",
  View: "tools",
  Section: "cut-measure",
  Measure: "cut-measure",
  Results: "results",
  Animation: "results",
  FEA: "results",
  Build: "tools",
  Window: "commands",
  Workspaces: "commands",
  Modes: "commands",
  Theme: "commands",
  "User interface": "commands",
  "Command palette": "commands",
  Help: "help",
};

/** A command's job: its own, else its group's, else `tools` (and `commands` for a setting). */
export function commandJob(c: Pick<CommandSpec, "id" | "kind" | "checked" | "group" | "job">): ElementJob {
  if (c.job) return c.job;
  const g = c.group ? GROUP_JOBS[c.group] : undefined;
  if (g) return g;
  return commandKind(c) === "setting" ? "commands" : "tools";
}

/** Whether a command applies in the active shell mode (`modes` / `exceptModes`). */
export const inActiveMode = (c: { id: string } & Pick<CommandSpec, "modes" | "exceptModes">): boolean => commandInMode(c, activeShellMode());

/** Whether core shortcut `shortcutId` belongs to a command the active mode does not offer (its key
 *  then does nothing, as the tool is off the rail). */
export function shortcutOffInMode(shortcutId: string): boolean {
  for (const c of _commands.values()) if (c.shortcut === shortcutId && !inActiveMode(c)) return true;
  return false;
}

setShortcutModeGate(shortcutOffInMode);

/** Whether a command's plugin is turned on where the user is (always, for an ungated command). */
const gateOpen = (c: Pick<CommandSpec, "access">): boolean => !c.access || isGateOpen(c.access);

export interface RegisteredCommand extends CommandSpec {
  owner: string;
}

const _commands = new Map<string, RegisteredCommand>();
let version = 0;
const listeners = new Set<() => void>();
const changed = () => {
  version++;
  for (const l of listeners) l();
};
// A gated command comes and goes with its plugin's switch: menus and the palette list again.
subscribePluginAccess(changed);

/**
 * Register a command. Its owner may register the same id again (a shell re-installed, core's own
 * commands set up once more) and replaces it; an id a DIFFERENT owner holds is refused (false,
 * with a warning), so a plugin cannot take over core's command or another plugin's.
 */
export function registerCommand(spec: CommandSpec, owner: string): boolean {
  if (!spec.id) {
    console.warn("[layout] registerCommand called without an id; ignored");
    return false;
  }
  const had = _commands.get(spec.id);
  if (had && had.owner !== owner) {
    console.warn(`[layout] command "${spec.id}" is registered by "${had.owner}"; "${owner}"'s ignored`);
    return false;
  }
  if (had?.keys) unregisterShortcut(`cmd:${spec.id}`);
  if (spec.access) noteGatedRegistration();
  _commands.set(spec.id, { ...spec, owner });
  if (spec.keys) {
    const when = () => gateOpen(spec) && inActiveMode(spec) && (!spec.when || spec.when());
    registerShortcut(
      { id: `cmd:${spec.id}`, keys: spec.keys, label: spec.label, group: spec.group, run: () => void runCommand(spec.id, { source: "shortcut" }), when },
      owner,
    );
  }
  changed();
  return true;
}

export function unregisterCommand(id: string): void {
  const had = _commands.get(id);
  if (!had) return;
  if (had.keys) unregisterShortcut(`cmd:${id}`);
  _commands.delete(id);
  changed();
}

// A panel header's actions are palette commands too (`./cleanPanels`), registered through here.
setPanelActionCommandSink({ registerCommand, unregisterCommand });

/** The chord to show beside a command: its `keys`, else its core `shortcut`'s, else its display-only `chordLabel`. */
export function commandChord(c: Pick<CommandSpec, "keys" | "chordLabel" | "shortcut">): string | undefined {
  return c.keys || (c.shortcut ? coreShortcutKeys(c.shortcut) : undefined) || c.chordLabel || undefined;
}

/** Is a panel's declared tab offered right now. A throwing `available` counts as unavailable
 *  (same rule `isPanelAvailable` already applies to a panel itself) -- one tab's broken
 *  predicate must not take the whole palette down. */
function tabAvailable(t: PanelTab): boolean {
  if (!t.available) return true;
  try {
    return !!t.available();
  } catch (err) {
    console.warn(`[layout] panel tab "${t.id}" available() threw; treated as unavailable`, err);
    return false;
  }
}

/** Core's commands: one per panel with a title (show or hide it), one per declared tab of a
 *  panel (reveal it on that tab), and one per mode of the active shell. */
function coreCommands(toggle?: (id: PanelId) => void, isOpen?: (id: PanelId) => boolean): RegisteredCommand[] {
  const topLevel = listPanels({}).filter(isTopLevelPanel);
  const panels: RegisteredCommand[] = topLevel.map((p) => {
    // The panel's own core title, when a shell's override put a different one in p.title --
    // kept findable under both, so renaming a panel for display never makes it unfindable
    // under the name core itself (or its docs, or a bug report) still calls it by.
    const coreTitle = basePanelTitle(p.id);
    const keywords = [...(p.aliases ?? []), ...(coreTitle && coreTitle !== p.title ? [coreTitle] : [])];
    return {
      id: `panel:${p.id}`,
      label: p.title,
      keywords: keywords.length ? keywords : undefined,
      group: "Panels",
      icon: p.icon,
      owner: p.owner,
      run: () => toggle?.(p.id),
      checked: isOpen ? () => isOpen(p.id) : undefined,
    };
  });
  const tabs: RegisteredCommand[] = topLevel.flatMap((p) =>
    (p.tabs ?? [])
      .filter((t) => tabAvailable(t))
      .map((t) => ({
        id: `panel:${p.id}:tab:${t.id}`,
        label: `${t.label} (${p.title})`,
        keywords: t.aliases,
        group: "Panels",
        icon: p.icon,
        owner: p.owner,
        run: () => void revealPanel(p.id, { tab: t.id }),
      })),
  );
  const modes: RegisteredCommand[] = listShellModes().filter(modeAvailable).map((m) => ({
    id: `mode:${m.id}`,
    label: m.label,
    group: "Modes",
    icon: m.icon,
    owner: m.pluginId ?? "shell",
    run: () => void setShellMode(m.id),
    checked: () => activeShellMode() === m.id,
    when: () => modeAvailable(m),
  }));
  return [...panels, ...tabs, ...modes];
}

/**
 * Every command offered now: the registered ones whose `when` holds, then core's.
 * `toggle` / `isOpen` give panel commands their effect and state (the layout's `toggle`).
 */
export function listCommands(opts: { toggle?: (id: PanelId) => void; isOpen?: (id: PanelId) => boolean } = {}): RegisteredCommand[] {
  const own = [..._commands.values()].filter((c) => {
    if (!gateOpen(c)) return false;
    try {
      return !c.when || c.when();
    } catch {
      return false;
    }
  });
  return [...own, ...coreCommands(opts.toggle, opts.isOpen)];
}

export function getCommand(id: string): RegisteredCommand | undefined {
  return _commands.get(id);
}

/** The registered commands of `owner` (every one, offered now or not). */
export function commandsOwnedBy(owner: string): RegisteredCommand[] {
  return [..._commands.values()].filter((c) => c.owner === owner);
}

/**
 * Run a registered command when it is offered and runnable. False otherwise (or when it threw).
 * `source` says where from (default `api`); each run is recorded (`recentCommandIds`, `subscribeCommandRuns`).
 */
export function runCommand(id: string, opts: { source?: CommandRunSource } = {}): boolean {
  const c = _commands.get(id);
  if (!c || !gateOpen(c)) return false;
  try {
    if (c.when && !c.when()) return false;
    if (c.disabledReason?.()) return false;
    c.run();
    noteRun(id, opts.source ?? "api");
    return true;
  } catch (err) {
    console.error(`[layout] command "${id}" threw`, err);
    return false;
  }
}

/**
 * Run a command as a list offered it (`listCommands`): a registered one through `runCommand`,
 * core's panel and mode commands (not registered) directly -- both recorded with `source`.
 * False when it cannot run now.
 */
export function runListedCommand(c: Pick<RegisteredCommand, "id" | "run" | "disabledReason">, source: CommandRunSource): boolean {
  if (_commands.has(c.id)) return runCommand(c.id, { source });
  try {
    if (c.disabledReason?.()) return false;
    c.run();
    noteRun(c.id, source);
    return true;
  } catch (err) {
    console.error(`[layout] command "${c.id}" threw`, err);
    return false;
  }
}

// ---------------------------------------------------------------------------
// Runs: what was run, from where. Kept in memory, and the recent ids in the browser so the palette's
// recents survive a reload. Ids only -- never a file, a model or a selection.
// ---------------------------------------------------------------------------

export interface CommandRun {
  id: string;
  source: CommandRunSource;
  /** `Date.now()` of the run. */
  at: number;
}

/** How many recent ids are kept. */
export const RECENT_COMMANDS_MAX = 20;
const RECENTS_KEY = "ada:recent-commands";

const runListeners = new Set<(run: CommandRun) => void>();
let recents: string[] | null = null;

function storage(): Storage | null {
  try {
    return typeof localStorage === "undefined" ? null : localStorage;
  } catch {
    return null;
  }
}

function loadRecents(): string[] {
  if (recents) return recents;
  try {
    const raw = JSON.parse(storage()?.getItem(RECENTS_KEY) ?? "[]");
    recents = Array.isArray(raw) ? raw.filter((x): x is string => typeof x === "string").slice(0, RECENT_COMMANDS_MAX) : [];
  } catch {
    recents = [];
  }
  return recents;
}

function noteRun(id: string, source: CommandRunSource): void {
  // Opening the palette is not something to offer again from inside it.
  if (id !== "core:command-palette") {
    recents = [id, ...loadRecents().filter((r) => r !== id)].slice(0, RECENT_COMMANDS_MAX);
    try {
      storage()?.setItem(RECENTS_KEY, JSON.stringify(recents));
    } catch {
      /* private mode, quota: recents stay in memory */
    }
  }
  const run: CommandRun = { id, source, at: Date.now() };
  // TODO(E2): forward as `command.ran {id, source}` on the core event bus once it lands.
  for (const l of runListeners) {
    try {
      l(run);
    } catch (err) {
      console.warn("[layout] a command-run listener threw", err);
    }
  }
}

/** The ids of the commands run most recently, newest first. */
export function recentCommandIds(limit = RECENT_COMMANDS_MAX): string[] {
  return loadRecents().slice(0, limit);
}

/** Called after every command run (id and source); returns the unsubscribe. */
export function subscribeCommandRuns(cb: (run: CommandRun) => void): () => void {
  runListeners.add(cb);
  return () => runListeners.delete(cb);
}

/** Forget the recent commands -- unit tests, and a user's "clear history". */
export function clearRecentCommands(): void {
  recents = [];
  try {
    storage()?.removeItem(RECENTS_KEY);
  } catch {
    /* ignore */
  }
}

/** Ranks `label` for a palette query: lower is better, null when it does not match. */
export function matchCommand(query: string, label: string): number | null {
  const q = query.trim().toLowerCase();
  if (!q) return 0;
  const l = label.toLowerCase();
  const at = l.indexOf(q);
  if (at === 0) return 0;
  if (at > 0) return 1 + at / 100;
  // The query's letters in order (initials and the like).
  let i = 0;
  for (const ch of l) if (ch === q[i]) i++;
  return i === q.length ? 3 : null;
}

export function subscribeCommands(cb: () => void): () => void {
  listeners.add(cb);
  return () => listeners.delete(cb);
}

export function commandsVersion(): number {
  return version;
}

/** Clear the registry -- unit tests only. */
export function resetCommands(): void {
  for (const c of _commands.values()) if (c.keys) unregisterShortcut(`cmd:${c.id}`);
  _commands.clear();
  changed();
}

/**
 * Ranks command `c` for a palette query: lower is better, null when it does not match.
 * The query is split on spaces and every word must match: the label (as a prefix, a substring or
 * its letters in order, `matchCommand`), or else as a substring of the group, the keywords or the
 * id. Case-insensitive; an empty query matches everything.
 */
export function commandRank(query: string, c: {id: string; label: string; group?: string; keywords?: readonly string[]}): number | null {
  const words = query.toLowerCase().split(/\s+/).filter(Boolean);
  if (!words.length) return 0;
  const hay = [c.group ?? "", ...(c.keywords ?? []), c.id].join(" ").toLowerCase();
  let total = 0;
  for (const w of words) {
    const inLabel = matchCommand(w, c.label);
    const inHay = hay.includes(w) ? 2 : null;
    const best = inLabel === null ? inHay : inHay === null ? inLabel : Math.min(inLabel, inHay);
    if (best === null) return null;
    total += best;
  }
  return total / words.length;
}

// A key the user bound to a command that had none (`cmd:<command id>` in the overrides) is a shortcut
// from then on: this is where it comes from. It runs the command as the palette does.
registerShortcutSource(() => {
  const out: import("./shortcuts").RegisteredShortcut[] = [];
  for (const [sid, chord] of Object.entries(shortcutOverrides())) {
    if (chord === null || !sid.startsWith("cmd:")) continue;
    const id = sid.slice(4);
    const own = _commands.get(id);
    if (own) {
      out.push({ id: sid, keys: chord, label: own.label, group: own.group, owner: own.owner, run: () => runCommand(id, { source: "shortcut" }), when: own.when });
      continue;
    }
    const core = coreCommands(togglePanel, isPanelOpen).find((c) => c.id === id);
    if (core) out.push({ id: sid, keys: chord, label: core.label, group: core.group, owner: core.owner, run: () => void runListedCommand(core, "shortcut"), when: core.when });
  }
  return out;
});
