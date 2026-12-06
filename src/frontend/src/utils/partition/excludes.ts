// Ignored input bodies: the feed's `excludes.json` (`ada.hexpipe/excludes@1`), which the partition
// algorithm reads at the start of every run. Entries match a body by its exact name, a name prefix,
// or (for the algorithm) a cell locator, which no input body matches but which is still listed.
// The UI changes the file by entry -- `upsert` / `remove`, keyed by match + value -- so what
// others added meanwhile is kept (the server merges into the latest file).
//
// Pure, node-testable.

export const EXCLUDES_SCHEMA = "ada.hexpipe/excludes@1";

export type ExcludeMatch = "name" | "prefix" | "cell_locator";

export interface ExcludeEntry {
  readonly match: ExcludeMatch;
  readonly value: string | readonly number[];
  readonly reason: string;
  readonly added_by?: string;
  readonly added_at?: string;
}

export interface ExcludesDoc {
  readonly schema: typeof EXCLUDES_SCHEMA;
  readonly entries: readonly ExcludeEntry[];
}

export interface ExcludesChange {
  readonly upsert: readonly Pick<ExcludeEntry, "match" | "value" | "reason">[];
  readonly remove: readonly Pick<ExcludeEntry, "match" | "value">[];
}

export const entryKey = (e: Pick<ExcludeEntry, "match" | "value">) => `${e.match}|${JSON.stringify(e.value)}`;

export function parseExcludes(raw: unknown): ExcludesDoc {
  const entries = raw && typeof raw === "object" && Array.isArray((raw as { entries?: unknown }).entries) ? ((raw as { entries: unknown[] }).entries) : [];
  return {
    schema: EXCLUDES_SCHEMA,
    entries: entries.filter(
      (e): e is ExcludeEntry =>
        !!e && typeof e === "object" && ["name", "prefix", "cell_locator"].includes((e as ExcludeEntry).match) && (e as ExcludeEntry).value !== undefined,
    ).map((e) => ({ ...e, reason: typeof e.reason === "string" ? e.reason : "" })),
  };
}

/** The entry that ignores a body called `name`, if any (an exact name before a prefix). */
export function entryFor(entries: readonly ExcludeEntry[], name: string): ExcludeEntry | null {
  return (
    entries.find((e) => e.match === "name" && e.value === name) ??
    entries.find((e) => e.match === "prefix" && typeof e.value === "string" && e.value && name.startsWith(e.value)) ??
    null
  );
}

export function isIgnored(entries: readonly ExcludeEntry[], name: string): boolean {
  return entryFor(entries, name) !== null;
}

/** The entries no input body matches (cell locators, prefixes of nothing, names of bodies gone). */
export function unmatchedEntries(entries: readonly ExcludeEntry[], bodyNames: readonly string[]): ExcludeEntry[] {
  return entries.filter((e) => !bodyNames.some((n) => entryFor([e], n)));
}

/** Ignore `names`: an exact-name entry for each not ignored already. */
export function ignoreChange(entries: readonly ExcludeEntry[], names: readonly string[], reason = ""): ExcludesChange {
  return { upsert: names.filter((n) => !isIgnored(entries, n)).map((n) => ({ match: "name", value: n, reason })), remove: [] };
}

/** Un-ignore `names`: remove the entries that ignore them (a prefix entry too: say so first). */
export function unignoreChange(entries: readonly ExcludeEntry[], names: readonly string[]): ExcludesChange {
  const remove = new Map<string, Pick<ExcludeEntry, "match" | "value">>();
  for (const n of names) {
    const e = entryFor(entries, n);
    if (e) remove.set(entryKey(e), { match: e.match, value: e.value });
  }
  return { upsert: [], remove: [...remove.values()] };
}

/** The local result of a change (what the server will answer, others' entries aside). */
export function applyChange(entries: readonly ExcludeEntry[], change: ExcludesChange, who = ""): ExcludeEntry[] {
  const gone = new Set(change.remove.map(entryKey));
  const out = entries.filter((e) => !gone.has(entryKey(e))).map((e) => ({ ...e }));
  for (const u of change.upsert) {
    const at = out.findIndex((e) => entryKey(e) === entryKey(u));
    if (at >= 0) out[at] = { ...out[at], reason: u.reason };
    else out.push({ match: u.match, value: u.value, reason: u.reason, added_by: who });
  }
  return out;
}

/** A body's run state for the info panel: what the run's report says of it, or that it is ignored
 *  and waits for the next run. */
export function bodyRunState(
  name: string,
  entries: readonly ExcludeEntry[],
  reportBodies: readonly { name: string; status?: string; reason?: string }[] | undefined,
): string | null {
  const r = reportBodies?.find((b) => b.name === name);
  const ignored = isIgnored(entries, name);
  if (r?.status && r.status !== "kept" && r.status !== "ok") return `${r.status}${r.reason ? `: ${r.reason}` : ""}`;
  if (ignored) return "ignored, pending next run";
  return null;
}

/** The input bodies a selection names: the input pane's own picks when there are any (picking a
 *  body also selects its cells, and a cell may come from several bodies: those are not named);
 *  else the bodies of the picked cells (partition or mesh pane), each once. */
export function bodiesToIgnore(inputSelection: readonly string[], cells: readonly number[], platesOf: (cells: readonly number[]) => readonly string[]): string[] {
  if (inputSelection.length) return [...new Set(inputSelection)];
  return [...new Set(cells.length ? platesOf(cells) : [])];
}

export interface IgnoreAction {
  /** "Ignore 3 bodies", "Un-ignore base_plate", ... */
  readonly label: string;
  readonly action: "ignore" | "unignore";
  /** Why it cannot run now (shown greyed with this), or null. */
  readonly disabled: string | null;
}

/** What the Ignore control offers for `bodies`: un-ignore when every one is ignored already. */
export function ignoreAction(bodies: readonly string[], entries: readonly ExcludeEntry[] | null): IgnoreAction {
  const what = bodies.length === 1 ? bodies[0] : `${bodies.length} bodies`;
  const action = entries && bodies.length && bodies.every((n) => isIgnored(entries, n)) ? "unignore" : "ignore";
  const label = `${action === "ignore" ? "Ignore" : "Un-ignore"}${bodies.length ? ` ${what}` : ""}`;
  const disabled =
    entries === null
      ? "No run feed with an excludes.json is open (Ignore keeps its list in the feed's excludes.json)"
      : !bodies.length
        ? "Select a body first (an input body, or a cell to ignore its body)"
        : null;
  return { label, action, disabled };
}