// What the command palette lists, as data: the pure half of `./CommandPalette`, tested without a DOM.
//
// Two variants, chosen by `paletteVariant` (a setting, `?palette=a|b`), until a verdict:
//
//   A  today's: every command offered, ranked by the query (alphabetical on an empty one).
//   B  by job. An empty query lists the recent commands, then the Panels (core's panel elements,
//      the list the classic top bar and the Desktop rail read), then each job's tools, then Tours,
//      then one "Settings: <group>…" entry per settings group. A setting's VALUES are listed only
//      behind the `>` scope ("> camera" lists Camera controls'); a query without it finds commands
//      and the settings groups, never a value. Each row says where else the command lives: its key,
//      the rail, a menu, the top bar -- so the palette teaches the layout.
//
// Dependency-free.

import {commandJob, commandKind, commandRank, type RegisteredCommand} from "./commands";
import {ELEMENT_JOBS, ELEMENT_JOB_LABELS, elementCommandId, isPanelElement, type ElementJob, type ElementSpec} from "./elements";

export type PaletteVariant = "a" | "b";
export const PALETTE_VARIANTS: readonly PaletteVariant[] = ["a", "b"];
/** The variant until a verdict. */
export const DEFAULT_PALETTE_VARIANT: PaletteVariant = "a";

/** The prefix that scopes a query to settings' values. */
export const SETTINGS_SCOPE = ">";

/** A row: a command, or a settings group that opens the `>` scope on it. */
export type PaletteRow =
  | {kind: "command"; id: string; command: RegisteredCommand; homes: readonly PaletteHome[]}
  | {kind: "scope"; id: string; label: string; group: string; query: string; count: number};

export interface PaletteSection {
  id: string;
  /** Empty for the one untitled list of variant A or of a query. */
  title: string;
  rows: PaletteRow[];
}

/** Where else a command lives. */
export type PaletteHome = {kind: "key"; label: string} | {kind: "rail" | "menu" | "bar"; label: string};

export interface PaletteContext {
  /** Command ids run most recently, newest first (`recentCommandIds`). */
  recent: readonly string[];
  /** The elements (`listElements()`): the Panels group and the jobs' tools. */
  elements: readonly ElementSpec[];
  /** Command ids on the active shell's tool rail. */
  railIds?: ReadonlySet<string>;
  /** Command ids in the active shell's menus. */
  menuIds?: ReadonlySet<string>;
  /** Command ids on the classic top bar (`panel:<id>`). */
  barIds?: ReadonlySet<string>;
  /** A command's chord (`commandChord`). */
  chord?: (c: RegisteredCommand) => string | undefined;
}

/** How many recent commands an empty query shows. */
export const PALETTE_RECENTS = 5;
/** How many rows a query shows. */
export const PALETTE_LIMIT = 50;

export const isSettingValue = (c: Pick<RegisteredCommand, "id" | "kind" | "checked">): boolean => commandKind(c) === "setting";

/** The query inside the settings scope (`> camera` -> `camera`), or null outside it. */
export function settingsScopeQuery(query: string): string | null {
  const q = query.trimStart();
  return q.startsWith(SETTINGS_SCOPE) ? q.slice(SETTINGS_SCOPE.length).trim() : null;
}

/** Where else command `c` lives. */
export function commandHomes(c: RegisteredCommand, ctx: Pick<PaletteContext, "railIds" | "menuIds" | "barIds" | "chord">): PaletteHome[] {
  const out: PaletteHome[] = [];
  const key = ctx.chord?.(c);
  if (key) out.push({kind: "key", label: key});
  if (ctx.barIds?.has(c.id)) out.push({kind: "bar", label: "Top bar"});
  if (ctx.railIds?.has(c.id)) out.push({kind: "rail", label: "Rail"});
  if (ctx.menuIds?.has(c.id)) out.push({kind: "menu", label: "Menu"});
  return out;
}

const byRank = (query: string, list: readonly RegisteredCommand[]) =>
  list
    .map((c) => ({c, rank: commandRank(query, c)}))
    .filter((x): x is {c: RegisteredCommand; rank: number} => x.rank !== null)
    .sort((a, b) => a.rank - b.rank || a.c.label.localeCompare(b.c.label));

/** Variant A: today's list. */
export function paletteSectionsA(all: readonly RegisteredCommand[], query: string, ctx: Partial<PaletteContext> = {}): PaletteSection[] {
  const rows = byRank(query, all)
    .slice(0, PALETTE_LIMIT)
    .map(({c}): PaletteRow => ({kind: "command", id: c.id, command: c, homes: commandHomes(c, ctx)}));
  return [{id: "all", title: "", rows}];
}

/** The settings groups (each with how many values it has), in first-seen order. */
function settingsGroups(settings: readonly RegisteredCommand[]): Map<string, number> {
  const groups = new Map<string, number>();
  for (const c of settings) {
    const g = c.group ?? "Settings";
    groups.set(g, (groups.get(g) ?? 0) + 1);
  }
  return groups;
}

const scopeRow = (group: string, count: number): PaletteRow => ({
  kind: "scope",
  id: `scope:${group}`,
  label: `Settings: ${group}…`,
  group,
  query: `${SETTINGS_SCOPE} ${group}`,
  count,
});

/** Variant B. */
export function paletteSectionsB(all: readonly RegisteredCommand[], query: string, ctx: PaletteContext): PaletteSection[] {
  const row = (c: RegisteredCommand): PaletteRow => ({kind: "command", id: c.id, command: c, homes: commandHomes(c, ctx)});
  const settings = all.filter(isSettingValue);
  const commands = all.filter((c) => !isSettingValue(c));
  const byId = new Map(commands.map((c) => [c.id, c]));

  // Inside the settings scope: the values, by group, matched on the rest of the query.
  const scoped = settingsScopeQuery(query);
  if (scoped !== null) {
    const hits = scoped ? byRank(scoped, settings).map((x) => x.c) : [...settings].sort((a, b) => (a.group ?? "").localeCompare(b.group ?? "") || a.label.localeCompare(b.label));
    const sections = new Map<string, PaletteSection>();
    for (const c of hits.slice(0, PALETTE_LIMIT * 2)) {
      const g = c.group ?? "Settings";
      if (!sections.has(g)) sections.set(g, {id: `settings:${g}`, title: g, rows: []});
      sections.get(g)!.rows.push(row(c));
    }
    return [...sections.values()];
  }

  const groups = settingsGroups(settings);
  if (query.trim()) {
    // Commands and the settings groups, never a value.
    const scopes = [...groups].map(([g, n]) => ({row: scopeRow(g, n), rank: commandRank(query, {id: `scope:${g}`, label: `Settings: ${g}`, group: "Settings"})}));
    const ranked = [
      ...byRank(query, commands).map((x) => ({row: row(x.c), rank: x.rank, label: x.c.label})),
      ...scopes.filter((s) => s.rank !== null).map((s) => ({row: s.row, rank: s.rank as number, label: (s.row as {label: string}).label})),
    ].sort((a, b) => a.rank - b.rank || a.label.localeCompare(b.label));
    return [{id: "matches", title: "", rows: ranked.slice(0, PALETTE_LIMIT).map((x) => x.row)}];
  }

  // An empty query: recents, Panels, the jobs, Tours, Settings.
  const sections: PaletteSection[] = [];
  const recent = ctx.recent
    .map((id) => byId.get(id))
    .filter((c): c is RegisteredCommand => !!c)
    .slice(0, PALETTE_RECENTS);
  if (recent.length) sections.push({id: "recent", title: "Recent", rows: recent.map(row)});

  const listed = (e: ElementSpec) => {
    const id = elementCommandId(e);
    return id ? byId.get(id) : undefined;
  };
  const panels = paletteElementPanels(ctx.elements)
    .map(listed)
    .filter((c): c is RegisteredCommand => !!c);
  if (panels.length) sections.push({id: "panels", title: "Panels", rows: panels.map(row)});

  for (const job of ELEMENT_JOBS) {
    const tools = ctx.elements
      .filter((e) => e.job === job && !isPanelElement(e))
      .map(listed)
      .filter((c): c is RegisteredCommand => !!c && !panels.includes(c));
    // Help has no elements: its commands are the job.
    const extra = job === "help" ? commands.filter((c) => commandJob(c) === "help" && !tools.includes(c)) : [];
    const rows = [...tools, ...extra];
    if (rows.length) sections.push({id: `job:${job}`, title: ELEMENT_JOB_LABELS[job as ElementJob], rows: rows.map(row)});
  }

  const tours = commands.filter((c) => c.group === "Tours");
  if (tours.length) sections.push({id: "tours", title: "Tours", rows: tours.map(row)});

  if (groups.size) sections.push({id: "settings", title: "Settings", rows: [...groups].map(([g, n]) => scopeRow(g, n))});
  return sections;
}

/** The elements the Panels group lists: the panel elements, in list order. */
export function paletteElementPanels(elements: readonly ElementSpec[]): ElementSpec[] {
  return elements.filter(isPanelElement);
}

/** The rows of `sections`, in order (the keyboard walks them as one list). */
export function flatRows(sections: readonly PaletteSection[]): PaletteRow[] {
  return sections.flatMap((s) => s.rows);
}

/** Where the highlight starts: the first row that can run (a scope row always can). */
export function firstRunnableRow(rows: readonly PaletteRow[]): number {
  const i = rows.findIndex((r) => r.kind === "scope" || !r.command.disabledReason?.());
  return i < 0 ? 0 : i;
}
