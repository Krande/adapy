// Keyboard shortcuts: core's own (`./coreShortcutTable`), the ones a shell or a
// plugin adds, and the panel shortcuts of panels that are not core's
// (`PanelSpec.shortcut`). One registry, so the keys are bound, listed in the
// shortcuts dialog (`listShortcuts`), shown beside a command (`coreShortcutKeys`)
// and checked for conflicts from the same entries. The listener that dispatches
// them is `./shortcutDispatch`.
//
// Core's entries are always present (they are data); a viewer gives them their
// handlers while it is mounted (`bindCoreShortcuts`). A registration that names a
// chord core handles is refused with a warning, so nothing silently takes a key
// users know.
//
// Dependency-free, so the facade root can export it.

import type { PanelId } from "./panel";
import { listPanels } from "./registry";
import { CORE_SHORTCUTS } from "./coreShortcutTable";

/** A chord in the shared vocabulary: modifiers then the key, `+`-joined (`"Shift+K"`, `"Ctrl+Alt+M"`). */
export type ShortcutKeys = string;

export interface ShortcutSpec {
  /** Unique; an owner's later registration under the same id replaces its earlier one. */
  id: string;
  keys: ShortcutKeys;
  /** What it does, for the shortcuts dialog. */
  label: string;
  /** The dialog's group. Default: "Shell and plugins". */
  group?: string;
  /** Return `false` when the press was not handled after all: its default is then left alone. */
  run(): void | boolean;
  /** Live only while this holds (given the key event when there is one). */
  when?(e?: ShortcutKeyEvent): boolean;
  /** Also fire on auto-repeat (a held key). Default: only the first press. */
  repeat?: boolean;
  /** Leave the browser's default for the key alone once handled. Default: it is prevented. */
  keepDefault?: boolean;
  /**
   * A key a widget handles itself (a shell's canvas tool, core's builder keys): listed in the
   * dialog, never dispatched, so `run` is never called. It may share a chord with a dispatched
   * key (it is live only where its widget is), and takes no chord from anything else.
   */
  local?: boolean;
}

/** A key a shell's own widget handles (`local: true`): listed, never dispatched, so it has no `run`. */
export type LocalShortcutSpec = Pick<ShortcutSpec, "id" | "keys" | "label" | "group"> & { local: true; run?: () => void };

export interface RegisteredShortcut extends ShortcutSpec {
  owner: string;
  /** Listed only while this holds (core's panel keys). */
  requires?: "customisable-panels";
  /** What the dialog shows in place of `keys`: a run of keys ("1–9", core's `range`). */
  keysLabel?: string;
  /** A local key the user's overrides may still move (`CoreShortcutDef.rebindable`); moot on a
   *  dispatched one, which is always rebindable. */
  rebindable?: boolean;
}

interface Chord {
  key: string;
  shift: boolean;
  ctrl: boolean;
  alt: boolean;
}

/** `"Shift+K"` as a chord; `Ctrl` also matches ⌘ on macOS. Null for a chord with no key. */
/** Key names a chord may spell out where the character would split it ("Alt+Plus"). */
const KEY_NAMES: Readonly<Record<string, string>> = { plus: "+", minus: "-" };

export function parseShortcut(keys: ShortcutKeys): Chord | null {
  const parts = keys.split("+").map((p) => p.trim());
  const named = parts.pop()?.toLowerCase();
  const key = named === undefined ? undefined : KEY_NAMES[named] ?? named;
  if (!key) return null;
  const mods = new Set(parts.filter(Boolean).map((p) => p.toLowerCase()));
  return { key, shift: mods.has("shift"), ctrl: mods.has("ctrl") || mods.has("cmd") || mods.has("meta"), alt: mods.has("alt") };
}

// "+" is typed with Shift on many keyboards (Shift+=) and without it on others and the numpad: the
// same chord either way.
const chordKey = (c: Chord) => `${c.ctrl ? "c" : ""}${c.alt ? "a" : ""}${c.shift && c.key !== "+" ? "s" : ""}+${c.key}`;

/** What a viewer does for a dispatched core shortcut. */
export interface CoreShortcutHandler {
  run(): void | boolean;
  when?(e?: ShortcutKeyEvent): boolean;
}

/** Core's entries as the registry holds them: always listed, live once a viewer has bound handlers. */
const _core = new Map<string, RegisteredShortcut>();
const _handlers = new Map<string, CoreShortcutHandler[]>();

for (const def of CORE_SHORTCUTS) {
  const handlers = () => _handlers.get(def.id) ?? [];
  _core.set(def.id, {
    id: def.id,
    keys: def.keys,
    label: def.label,
    group: def.group,
    owner: "core",
    local: def.local,
    rebindable: def.rebindable,
    requires: def.requires,
    ...(def.range?.length ? { keysLabel: `${def.range[0]}–${def.range[def.range.length - 1]}` } : {}),
    repeat: true,
    keepDefault: def.keepDefault,
    // Every viewer bound (a page may hold several, each scoped) gets its say.
    when: (e) => !def.local && handlers().some((h) => !h.when || h.when(e)),
    run: () => {
      let handled = false;
      for (const h of handlers()) {
        if (h.when && !h.when()) continue;
        if (h.run() !== false) handled = true;
      }
      return handled;
    },
  });
}

/** Give core's dispatched shortcuts their handlers (by id); returns the undo. Called by a mounted viewer. */
export function bindCoreShortcuts(handlers: Readonly<Record<string, CoreShortcutHandler>>): () => void {
  const bound: [string, CoreShortcutHandler][] = [];
  for (const [id, h] of Object.entries(handlers)) {
    const def = _core.get(id);
    if (!def || def.local) {
      console.warn(`[layout] "${id}" is not a dispatched core shortcut; ignored`);
      continue;
    }
    _handlers.set(id, [...(_handlers.get(id) ?? []), h]);
    bound.push([id, h]);
  }
  return () => {
    for (const [id, h] of bound) {
      const rest = (_handlers.get(id) ?? []).filter((x) => x !== h);
      if (rest.length) _handlers.set(id, rest);
      else _handlers.delete(id);
    }
  };
}

// ---------------------------------------------------------------------------
// The user's key overrides: shortcut id -> chord, or null for "no key". Kept in the layout prefs
// (`LayoutPrefs.keyOverrides`, synced here by `./layoutStore`), applied in ONE place -- `listShortcuts`
// and `coreShortcutKeys` -- so the dispatcher, the palette's chord labels, tooltips, menus and the
// shortcuts dialog all read the same effective bindings. With none, every answer is the default.
// An override for an id nothing registers is ignored. Core's local keys (a widget's own) cannot be moved.
// ---------------------------------------------------------------------------

export type KeyOverrides = Readonly<Record<string, ShortcutKeys | null>>;

let _overrides: KeyOverrides = {};
let _bindingsVersion = 0;
const _bindingListeners = new Set<() => void>();
const _sources: Array<() => RegisteredShortcut[]> = [];

/** Set the user's overrides (the layout store calls this on every change). */
export function setShortcutOverrides(next: KeyOverrides | undefined): void {
  const o = next ?? {};
  if (o === _overrides) return;
  _overrides = o;
  _bindingsVersion++;
  for (const l of _bindingListeners) l();
}

export function shortcutOverrides(): KeyOverrides {
  return _overrides;
}

/** Tell `cb` when the effective bindings may have changed (an override was set or reset). */
export function subscribeShortcutBindings(cb: () => void): () => void {
  _bindingListeners.add(cb);
  return () => void _bindingListeners.delete(cb);
}

export function shortcutBindingsVersion(): number {
  return _bindingsVersion;
}

/**
 * Entries that exist only because the user bound a key to something that had none (a command
 * without a default chord). `./commands` supplies them. Returns the unregister.
 */
export function registerShortcutSource(source: () => RegisteredShortcut[]): () => void {
  _sources.push(source);
  return () => {
    const at = _sources.indexOf(source);
    if (at >= 0) _sources.splice(at, 1);
  };
}

function withOverrides(list: RegisteredShortcut[]): RegisteredShortcut[] {
  const ids = Object.keys(_overrides);
  if (ids.length === 0) return list;
  const out: RegisteredShortcut[] = [];
  for (const s of list) {
    const o = _overrides[s.id];
    // A local key stays on its default UNLESS it opted in (`rebindable`): the widget that owns it
    // reads the moved chord back from `coreShortcutKeys`, same as a dispatched one's `run`.
    if ((s.local && !s.rebindable) || o === undefined) out.push(s);
    else if (o !== null && parseShortcut(o)) out.push({ ...s, keys: o });
    // o === null or an unparsable chord: unbound, dropped -- as unbinding a dispatched one already is.
  }
  return out;
}

/** The chord of core shortcut `id` (what a command with `shortcut: id` shows), if there is one: the
 *  user's, else the default. A local key answers its default unless it is `rebindable`. */
export function coreShortcutKeys(id: string): ShortcutKeys | undefined {
  const base = _core.get(id);
  if (!base) return undefined;
  const o = _overrides[id];
  if (o === undefined || (base.local && !base.rebindable)) return base.keys;
  return o === null || !parseShortcut(o) ? undefined : o;
}

/** The default chord of core shortcut `id`, whatever the user set. */
export function defaultCoreShortcutKeys(id: string): ShortcutKeys | undefined {
  return _core.get(id)?.keys;
}

/** The chords plugins are refused: core's dispatched keys, and its local keys that nothing else may take. */
const reservedEntries = CORE_SHORTCUTS.filter((d) => d.reserves ?? !d.local);
export const RESERVED_SHORTCUTS: readonly ShortcutKeys[] = [...new Set(reservedEntries.map((d) => d.keys))];
const reserved = new Set(RESERVED_SHORTCUTS.map((k) => chordKey(parseShortcut(k)!)));

const _shortcuts = new Map<string, RegisteredShortcut>();

/**
 * Register a shortcut. Refused (false, with a warning) for a reserved or already taken chord. A
 * `local` one (a widget's own key) is listed only: never refused for its chord, and holds none.
 */
export function registerShortcut(spec: ShortcutSpec | LocalShortcutSpec, owner: string): boolean {
  const chord = parseShortcut(spec.keys);
  if (!spec.id || !chord) {
    console.warn(`[layout] shortcut "${spec.id}" has no id or no key; ignored`);
    return false;
  }
  if (spec.local) {
    _shortcuts.set(spec.id, { ...spec, run: () => {}, local: true, owner });
    return true;
  }
  const ck = chordKey(chord);
  if (reserved.has(ck)) {
    console.warn(`[layout] shortcut "${spec.id}": ${spec.keys} is one of core's own keys; ignored`);
    return false;
  }
  for (const s of _shortcuts.values()) {
    if (!s.local && s.id !== spec.id && chordKey(parseShortcut(s.keys)!) === ck) {
      console.warn(`[layout] shortcut "${spec.id}": ${spec.keys} is taken by "${s.id}"; ignored`);
      return false;
    }
  }
  _shortcuts.set(spec.id, { ...(spec as ShortcutSpec), owner });
  return true;
}

export function unregisterShortcut(id: string): void {
  _shortcuts.delete(id);
}

/** The registered shortcuts of `owner` (not core's own table, not panels'). */
export function shortcutsOwnedBy(owner: string): RegisteredShortcut[] {
  return [..._shortcuts.values()].filter((s) => s.owner === owner);
}

/** Core's shortcuts, then registered ones, then non-core panels' `shortcut`s (as "Show or hide <title>"), with the user's overrides applied. */
export function listShortcuts(toggle?: (id: PanelId) => void): RegisteredShortcut[] {
  const base = listDefaultShortcuts(toggle);
  const extra = _sources.flatMap((s) => s());
  return withOverrides(extra.length ? [...base, ...extra.filter((e) => !base.some((b) => b.id === e.id))] : base);
}

/** The same list with every default key, ignoring the user's overrides. */
export function listDefaultShortcuts(toggle?: (id: PanelId) => void): RegisteredShortcut[] {
  const out = [..._core.values(), ..._shortcuts.values()];
  const taken = new Set(out.filter((s) => !s.local).map((s) => chordKey(parseShortcut(s.keys)!)));
  for (const p of listPanels()) {
    if (p.owner === "core" || !p.shortcut) continue;
    const chord = parseShortcut(p.shortcut);
    if (!chord || reserved.has(chordKey(chord)) || taken.has(chordKey(chord))) continue;
    taken.add(chordKey(chord));
    out.push({
      id: `panel:${p.id}`,
      keys: p.shortcut,
      label: `Show or hide ${p.title}`,
      group: "Panels",
      owner: p.owner,
      run: () => toggle?.(p.id),
    });
  }
  return out;
}

export interface ShortcutKeyEvent {
  key: string;
  shiftKey: boolean;
  ctrlKey: boolean;
  metaKey: boolean;
  altKey: boolean;
  target?: EventTarget | null;
}

/** The shortcut a key press asks for, if any (and live). Local entries are never matched. */
export function matchShortcut(e: ShortcutKeyEvent, list: readonly RegisteredShortcut[]): RegisteredShortcut | null {
  const pressed = chordKey({ key: e.key.toLowerCase(), shift: e.shiftKey, ctrl: e.ctrlKey || e.metaKey, alt: e.altKey });
  for (const s of list) {
    if (s.local || chordKey(parseShortcut(s.keys)!) !== pressed) continue;
    if (s.when && !s.when(e)) continue;
    return s;
  }
  return null;
}

/** Clear the registered shortcuts (not core's own) and core's bound handlers -- unit tests only. */
export function resetShortcuts(): void {
  _overrides = {};
  _shortcuts.clear();
  _handlers.clear();
}