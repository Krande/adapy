// A settings profile: a named bundle of the settings various features register a SECTION
// for -- at minimum the controls + shortcuts profile (utils/camera/controlProfiles.ts) and the
// cell builder's grid step and snap distance, which today are not persisted at all (they reset to
// 0.1 / 0.25 on every load). Kept as ONE versioned JSON document in the browser (localStorage,
// read and written through try/catch: private mode and a full quota both leave the settings in
// force exactly as they were, just not remembered), with named profiles the user makes, chooses,
// exports and imports -- the browser-side half of this; a server/user-level copy is a later step.
//
// A FEATURE REGISTERS A SECTION (registerSettingsSection) instead of this module knowing about
// it: capturing its own slice of the settings in force, applying a stored one back, and repairing
// whatever a stored or imported value turns out to be. This module only keeps the named profiles
// and the plumbing (capture/apply across every section, versioning, export/import) -- it holds no
// setting of its own, and the store (state/settingsProfileStore.ts) that persists the profiles
// holds none either. `applySections` applies every section a given value names; `applySection`
// applies exactly one named section and nothing else -- for a caller (the store's own boot code)
// that must stay narrow on purpose rather than widen itself the moment a new section is added.
//
// No React and no zustand here, so a section can register at any module's top level without
// pulling this module's store in; `state/settingsProfileStore.ts` is the only thing that persists.

export interface SettingsSection<T> {
  /** Unique: the key the section's value sits under in a profile's `sections`. */
  id: string;
  /** The section's value as its stores hold it now. */
  get(): T;
  /** Write a value back to the section's stores. */
  apply(value: T): void;
  /** A stored (or imported) value made safe: never throws, and answers with the section's own
   *  default for anything missing, foreign or the wrong shape (`sanitize(undefined)` IS that
   *  default, so a profile with none of this section's settings -- an older export, or the
   *  Default profile -- restores exactly what a fresh load has). */
  sanitize(raw: unknown): T;
}

const sections = new Map<string, SettingsSection<unknown>>();

/**
 * Register a section. Idempotent under its own id (a later call -- a hot-reloading dev build,
 * say -- replaces the earlier one rather than adding a second). Returns the unregister, mostly
 * for tests: a real section lives for the page.
 */
export function registerSettingsSection<T>(section: SettingsSection<T>): () => void {
  const s = section as SettingsSection<unknown>;
  sections.set(section.id, s);
  return () => {
    if (sections.get(section.id) === s) sections.delete(section.id);
  };
}

/** The ids of every section registered so far (tests, and a profile's own sanitize). */
export function registeredSettingsSectionIds(): string[] {
  return [...sections.keys()];
}

/** Clear every registered section -- unit tests only (a real page never does: sections live for
 *  as long as the feature that owns them does, which is the page). */
export function resetSettingsSections(): void {
  sections.clear();
}

/** The settings in force now, one value per registered section. */
export function captureSections(): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const [id, s] of sections) out[id] = s.get();
  return out;
}

/** Every registered section's own default (`sanitize(undefined)`): what a fresh load already
 *  has, and what the Default profile restores -- a section added later still answers for it. */
export function defaultSections(): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const [id, s] of sections) out[id] = s.sanitize(undefined);
  return out;
}

/** Apply `values`' sections (each repaired by its own section first); a section `values` does
 *  not name, or that nothing has registered here, is left exactly as it is -- an older profile,
 *  or one exported before a section existed, never resets what it never knew about. */
export function applySections(values: Readonly<Record<string, unknown>>): void {
  for (const [id, s] of sections) {
    if (id in values) s.apply(s.sanitize(values[id]));
  }
}

/** Apply exactly one section by id (repaired by its own `sanitize` first); a no-op when nothing
 *  is registered under that id. For a caller that must touch one named section and no other --
 *  e.g. a boot path that is deliberately narrow -- rather than the generic "every registered
 *  section" sweep `applySections` does, which would also apply whichever OTHER sections happen
 *  to be registered by the time that code runs. */
export function applySection(id: string, raw: unknown): void {
  const s = sections.get(id);
  if (!s) return;
  s.apply(s.sanitize(raw));
}

/** Sections repaired for storage: every registered section's value, sanitized, or left out
 *  entirely when `raw` never named it (so an import that is silent about a section stays silent
 *  about it, rather than writing that section's default over whatever the profile is merged
 *  into). */
function sanitizeSections(raw: unknown): Record<string, unknown> {
  const r = raw && typeof raw === "object" && !Array.isArray(raw) ? (raw as Record<string, unknown>) : {};
  const out: Record<string, unknown> = {};
  for (const [id, s] of sections) if (id in r) out[id] = s.sanitize(r[id]);
  return out;
}

export interface SettingsProfile {
  id: string;
  name: string;
  /** Section id -> that section's sanitized value. See `applySections`. */
  sections: Record<string, unknown>;
  /** Shipped with the viewer: cannot be renamed, edited or deleted (a copy can). Its `sections`
   *  is ignored -- applying it means `defaultSections()`, so it stays exactly today's defaults
   *  whatever a section later adds. */
  builtIn?: boolean;
}

export const DEFAULT_SETTINGS_PROFILE_ID = "default";
export const PROFILE_NAME_MAX = 60;
export const PROFILE_FILE_FORMAT = "ada-settings-profile";
export const PROFILE_FILE_VERSION = 1;

/** A name as a profile keeps it: trimmed, one line, not too long; null when nothing is left. */
export function cleanProfileName(raw: unknown): string | null {
  if (typeof raw !== "string") return null;
  const name = raw.replace(/\s+/g, " ").trim().slice(0, PROFILE_NAME_MAX);
  return name || null;
}

/** `name`, or `name (2)`, `name (3)` ... : the first that none of `taken` has (compared ignoring case). */
export function uniqueProfileName(name: string, taken: Iterable<string>): string {
  const used = new Set([...taken].map((n) => n.toLowerCase()));
  if (!used.has(name.toLowerCase())) return name;
  for (let i = 2; ; i++) {
    const next = `${name} (${i})`;
    if (!used.has(next.toLowerCase())) return next;
  }
}

/** A profile from stored or foreign data, or null when it has no usable name. */
export function sanitizeSettingsProfile(raw: unknown, fallbackId: string): SettingsProfile | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as { id?: unknown; name?: unknown; sections?: unknown };
  const name = cleanProfileName(r.name);
  if (!name) return null;
  const id = typeof r.id === "string" && r.id.trim() ? r.id : fallbackId;
  return { id, name, sections: sanitizeSections(r.sections) };
}

/** The exported file of `profiles`: their names and sections, not their ids. */
export function exportSettingsProfiles(profiles: readonly SettingsProfile[]): string {
  const body = {
    format: PROFILE_FILE_FORMAT,
    version: PROFILE_FILE_VERSION,
    profiles: profiles.map((p) => ({ name: p.name, sections: p.sections })),
  };
  return JSON.stringify(body, null, 2);
}

/** The profiles in an exported file (or a single exported profile), with new ids from `newId`.
 *  Throws an Error whose message says what is wrong with the file. */
export function importSettingsProfiles(text: string, newId: () => string): SettingsProfile[] {
  let data: unknown;
  try {
    data = JSON.parse(text);
  } catch {
    throw new Error("The file is not JSON.");
  }
  const list = Array.isArray((data as { profiles?: unknown })?.profiles)
    ? (data as { profiles: unknown[] }).profiles
    : data && typeof data === "object" && "sections" in (data as object)
      ? [data]
      : null;
  if (!list) throw new Error(`The file holds no settings profile (expected "${PROFILE_FILE_FORMAT}").`);
  const out = list
    .map((p) => sanitizeSettingsProfile({ ...(p as object), id: undefined }, newId()))
    .filter((p): p is SettingsProfile => p !== null);
  if (!out.length) throw new Error("No profile in the file has a name.");
  return out;
}
