// Elements: one contract for every piece of UI a shell can place -- a panel, a rail tool, a HUD, a
// status chip -- each with the JOB it does, so the classic top bar, a composed shell's tool rail,
// the command palette (and later the catalogue and the tour) list the same things.
//
// An element is a MANIFEST over the registries that already exist; it does not replace them:
//
//   variant `panel`    an already registered panel        -> its `panel:<id>` command
//   variant `body`     a panel of the element's own       -> `registerPanel` (a `PanelSpec`)
//   variant `render`   a corner or overlay HUD            -> `registerViewportOverlay`
//                      a status-bar item ("bar")          -> `elementStatusItem` (a `StatusBarItem`)
//   variant `command`  a rail / radial / bar button       -> a command id (`registerCommand`'s)
//
// `listElements()` is core's elements (`./coreElements`) followed by the registered ones. The
// surfaces read it through the pure helpers at the end (`railToolsOf`, `classicBarIds`,
// `panelElements`), and a test holds them to the same ids.
//
// Dependency-free (types, maps and the leaf registries), so `@/viewer-core/elements` can export
// it and a plugin that declares elements stays testable under plain `node --test`.

import type React from "react";

import type { PanelBodyLoader, PanelEnv, PanelId } from "./panel";
import { getPanel, registerPanel, removePanelOwnedBy } from "./registry";
import { registerViewportOverlay, unregisterViewportOverlay, type ViewportAnchor } from "./viewportOverlays";
import type { StatusBarItem } from "./statusItems";
import { RAIL_SEPARATOR } from "./toolRailModel";
import { CORE_ELEMENTS } from "./coreElements";

// ---------------------------------------------------------------------------
// The contract.
// ---------------------------------------------------------------------------

/** What an element is FOR. The palette groups by it, a rail draws a line between two, a tour names it. */
export type ElementJob = "files" | "tree" | "properties" | "tools" | "cut-measure" | "results" | "status" | "commands" | "help";

/** Every job, in the order surfaces list them. */
export const ELEMENT_JOBS: readonly ElementJob[] = ["files", "tree", "properties", "tools", "cut-measure", "results", "status", "commands", "help"];

/** A job as a person reads it (a palette heading, a catalogue filter). */
export const ELEMENT_JOB_LABELS: Readonly<Record<ElementJob, string>> = {
  files: "Files",
  tree: "Tree",
  properties: "Properties",
  tools: "Tools",
  "cut-measure": "Cut and measure",
  results: "Results",
  status: "Status",
  commands: "Commands",
  help: "Help",
};

/** Where a variant can be put. */
export type ElementPlacement = "dock" | "float" | "rail" | "edge" | "corner" | "bar" | "radial" | "sheet" | "overlay";

export const ELEMENT_PLACEMENTS: readonly ElementPlacement[] = ["dock", "float", "rail", "edge", "corner", "bar", "radial", "sheet", "overlay"];

/** How a placed element is shown. */
export type ElementState = "collapsed" | "hover" | "pinned" | "floating" | "docked";

/**
 * A read-only topic an element follows. Declarative today (the catalogue and the fence test read
 * it); the hooks behind these names are E2's `@/viewer-core/state`.
 * TODO(E2): take this union from the core state surface once it lands, so the two cannot drift.
 */
export type CoreTopic = "selection" | "models" | "visibility" | "tool" | "section" | "result" | "scope" | "camera" | "history" | "connection" | "layout";

export const CORE_TOPICS: readonly CoreTopic[] = ["selection", "models", "visibility", "tool", "section", "result", "scope", "camera", "history", "connection", "layout"];

/**
 * One way to show an element. Exactly one of `panel`, `body`, `render` and `command` says what it
 * is; `placements` say where it can go.
 */
export interface ElementVariant {
  placements: readonly ElementPlacement[];
  /** An already registered panel (core's, a plugin's own) this variant shows and toggles. */
  panel?: PanelId;
  /** A panel of the element's own: compiles to a `PanelSpec` under the element's id. */
  body?: PanelBodyLoader;
  /** A chip or a HUD: compiles to a viewport overlay (corner / overlay) or a status-bar item (bar). */
  render?: () => React.ReactNode;
  /** Where a `render` variant sits over the view. Default "bottom-left". */
  anchor?: ViewportAnchor;
  /** A command id: what a rail, radial or bar button of this variant runs. */
  command?: string;
}

export interface ElementSpec {
  /** Unique, namespaced: `"core:tree"`, `"<plugin>:<name>"`. Core's reuse the panel or command id they stand for. */
  id: string;
  title: string;
  icon?: React.FC;
  job: ElementJob;
  /** One line: the catalogue's and the palette's description. */
  hint?: string;
  variants: Readonly<Record<string, ElementVariant>>;
  defaults: { variant: string; state?: ElementState };
  /** The core topics it reads (the catalogue, the fence test). */
  reads?: readonly CoreTopic[];
  /** The command ids it runs (`panel:<id>` for a panel it toggles); the fence test checks they exist. */
  drives?: readonly string[];
  /** On a phone: the variant used there, or hidden. Default: the default variant. */
  mobile?: { variant: string } | "hide";
  /** Named sub-targets a tour can point at (`data-ada-anchor="<id>:<name>"`), with what each is. */
  anchors?: Readonly<Record<string, string>>;
  /** Offered at all (REST only, a model present...). Default: always. */
  when?: (env: PanelEnv) => boolean;
}

export interface RegisteredElement extends ElementSpec {
  owner: string;
}

/** What a variant is, from the one field that says so. */
export type ElementVariantKind = "panel" | "render" | "command";

export function variantKind(v: ElementVariant): ElementVariantKind | null {
  const n = (v.panel ? 1 : 0) + (v.body ? 1 : 0) + (v.render ? 1 : 0) + (v.command ? 1 : 0);
  if (n !== 1) return null;
  return v.panel || v.body ? "panel" : v.render ? "render" : "command";
}

/** Why `spec` is not a valid element (one line per problem); empty when it is. */
export function elementProblems(spec: ElementSpec): string[] {
  const out: string[] = [];
  if (!spec?.id?.trim()) out.push("no id");
  if (!spec?.title?.trim()) out.push("no title");
  if (!ELEMENT_JOBS.includes(spec?.job)) out.push(`unknown job "${spec?.job}"`);
  const names = Object.keys(spec?.variants ?? {});
  if (!names.length) out.push("no variants");
  for (const name of names) {
    const v = spec.variants[name];
    if (!v.placements?.length) out.push(`variant "${name}" has no placements`);
    for (const p of v.placements ?? []) if (!ELEMENT_PLACEMENTS.includes(p)) out.push(`variant "${name}": unknown placement "${p}"`);
    if (!variantKind(v)) out.push(`variant "${name}" needs exactly one of panel, body, render, command`);
  }
  if (!spec?.defaults || !names.includes(spec.defaults.variant)) out.push(`default variant "${spec?.defaults?.variant}" is not one of its variants`);
  if (spec?.mobile && spec.mobile !== "hide" && !names.includes(spec.mobile.variant)) out.push(`mobile variant "${spec.mobile.variant}" is not one of its variants`);
  for (const t of spec?.reads ?? []) if (!CORE_TOPICS.includes(t)) out.push(`reads unknown topic "${t}"`);
  return out;
}

/**
 * Declare an element: checked here, so a mistake fails where it was written (at import, in the
 * plugin's own test) rather than as a missing button. Returns the spec unchanged.
 */
export function defineElement<T extends ElementSpec>(spec: T): T {
  const problems = elementProblems(spec);
  if (problems.length) throw new Error(`[elements] "${spec?.id}": ${problems.join("; ")}`);
  return spec;
}

// ---------------------------------------------------------------------------
// What an element compiles to.
// ---------------------------------------------------------------------------

/** The panel id a panel variant shows: its `panel`, or the element's own id (`body`; a second body variant adds `:<variant>`). */
export function variantPanelId(el: Pick<ElementSpec, "id" | "variants">, name: string): PanelId | undefined {
  const v = el.variants[name];
  if (!v) return undefined;
  if (v.panel) return v.panel;
  if (!v.body) return undefined;
  const firstBody = Object.keys(el.variants).find((n) => el.variants[n].body);
  return firstBody === name ? el.id : `${el.id}:${name}`;
}

/** The command a variant runs: a panel's `panel:<id>` toggle, or its `command`. */
export function variantCommandId(el: Pick<ElementSpec, "id" | "variants">, name: string): string | undefined {
  const v = el.variants[name];
  if (!v) return undefined;
  if (v.command) return v.command;
  const panel = variantPanelId(el, name);
  return panel ? `panel:${panel}` : undefined;
}

/** The variant an element shows at `placement`: its default when that goes there, else the first that does. */
export function variantAt(el: Pick<ElementSpec, "variants" | "defaults">, placement: ElementPlacement): string | undefined {
  const d = el.variants[el.defaults.variant];
  if (d?.placements.includes(placement)) return el.defaults.variant;
  return Object.keys(el.variants).find((n) => el.variants[n].placements.includes(placement));
}

/** The command a click on the element runs, wherever it is listed (rail, bar, palette): its default variant's, else the first variant's that has one. */
export function elementCommandId(el: Pick<ElementSpec, "id" | "variants" | "defaults">): string | undefined {
  const d = variantCommandId(el, el.defaults.variant);
  if (d) return d;
  for (const n of Object.keys(el.variants)) {
    const c = variantCommandId(el, n);
    if (c) return c;
  }
  return undefined;
}

/** A panel element: its default variant is a panel that docks or floats (what a "Panels" list offers). */
export function isPanelElement(el: Pick<ElementSpec, "variants" | "defaults">): boolean {
  const v = el.variants[el.defaults.variant];
  return !!v && variantKind(v) === "panel" && (v.placements.includes("dock") || v.placements.includes("float"));
}

/** A status-bar item for an element's `bar` render variant, for a shell's `statusItems`; null when it has none. */
export function elementStatusItem(el: ElementSpec): StatusBarItem | null {
  for (const [name, v] of Object.entries(el.variants)) {
    if (v.render && v.placements.includes("bar")) return { id: `${el.id}:${name}`, title: el.hint ?? el.title, content: v.render() };
  }
  return null;
}

// ---------------------------------------------------------------------------
// The registry.
// ---------------------------------------------------------------------------

interface Compiled {
  panels: PanelId[];
  overlays: string[];
}

const _elements = new Map<string, RegisteredElement>();
const _compiled = new Map<string, Compiled>();
let version = 0;
const listeners = new Set<() => void>();
const changed = () => {
  version++;
  for (const l of listeners) l();
};

const coreIds = new Set(CORE_ELEMENTS.map((e) => e.id));

function compile(el: RegisteredElement): Compiled {
  const out: Compiled = { panels: [], overlays: [] };
  for (const [name, v] of Object.entries(el.variants)) {
    if (v.body) {
      const id = variantPanelId(el, name)!;
      if (getPanel(id)) {
        console.warn(`[elements] "${el.id}": panel "${id}" already exists; variant "${name}" not registered`);
        continue;
      }
      const when = el.when;
      registerPanel(
        { id, title: el.title, icon: el.icon, hint: el.hint, body: v.body, available: when ? (env) => when(env) : undefined },
        el.owner,
      );
      if (getPanel(id)) out.panels.push(id);
    }
    // A HUD over the view: the default variant only (another one is placed by a layout, later).
    if (v.render && name === el.defaults.variant && (v.placements.includes("corner") || v.placements.includes("overlay"))) {
      const id = `${el.id}:${name}`;
      if (registerViewportOverlay({ id, anchor: v.anchor ?? "bottom-left", render: v.render }, el.owner)) out.overlays.push(id);
    }
  }
  return out;
}

/**
 * Register an element and what it compiles to. Its owner may register the same id again and
 * replaces it; an id a different owner holds, or one of core's, is refused (false, with a warning),
 * and so is an invalid spec.
 */
export function registerElement(spec: ElementSpec, owner: string): boolean {
  const problems = elementProblems(spec);
  if (problems.length) {
    console.warn(`[elements] "${spec?.id}" ignored: ${problems.join("; ")}`);
    return false;
  }
  if (coreIds.has(spec.id)) {
    console.warn(`[elements] "${spec.id}" is core's; "${owner}"'s ignored`);
    return false;
  }
  const had = _elements.get(spec.id);
  if (had && had.owner !== owner) {
    console.warn(`[elements] "${spec.id}" is registered by "${had.owner}"; "${owner}"'s ignored`);
    return false;
  }
  if (had) release(spec.id);
  const el = { ...spec, owner };
  _elements.set(spec.id, el);
  _compiled.set(spec.id, compile(el));
  changed();
  return true;
}

function release(id: string): void {
  const el = _elements.get(id);
  const c = _compiled.get(id);
  if (el && c) {
    for (const p of c.panels) removePanelOwnedBy(p, el.owner);
    for (const o of c.overlays) unregisterViewportOverlay(o);
  }
  _compiled.delete(id);
  _elements.delete(id);
}

export function unregisterElement(id: string): void {
  if (!_elements.has(id)) return;
  release(id);
  changed();
}

/** The registrations an element compiled to (panel ids, overlay ids); for tests and the catalogue. */
export function compiledOf(id: string): Readonly<Compiled> | undefined {
  return _compiled.get(id);
}

const CORE_REGISTERED: readonly RegisteredElement[] = CORE_ELEMENTS.map((e) => ({ ...e, owner: "core" }));

/** Every element: core's (in their order), then the registered ones; `job` narrows to one job. */
export function listElements(opts: { job?: ElementJob } = {}): RegisteredElement[] {
  const all = [...CORE_REGISTERED, ..._elements.values()];
  return opts.job ? all.filter((e) => e.job === opts.job) : all;
}

export function getElement(id: string): RegisteredElement | undefined {
  return CORE_REGISTERED.find((e) => e.id === id) ?? _elements.get(id);
}

export function subscribeElements(cb: () => void): () => void {
  listeners.add(cb);
  return () => listeners.delete(cb);
}

export function elementsVersion(): number {
  return version;
}

/** Clear the registered elements (core's stay) -- unit tests only. */
export function resetElements(): void {
  for (const id of [..._elements.keys()]) release(id);
  changed();
}

// ---------------------------------------------------------------------------
// The surfaces, from one list. Pure over `list`, so a shell (or a test) passes its own.
// ---------------------------------------------------------------------------

/** The elements with a variant that goes at `placement`, in list order. */
export function elementsAt(placement: ElementPlacement, list: readonly ElementSpec[] = listElements()): ElementSpec[] {
  return list.filter((e) => variantAt(e, placement) !== undefined);
}

/**
 * A tool rail's tools (`ToolRailConfig.tools`): the command of each element placed on the rail, in
 * list order, with a line wherever the job changes.
 */
export function railToolsOf(list: readonly ElementSpec[] = listElements()): string[] {
  const out: string[] = [];
  let job: ElementJob | null = null;
  for (const e of list) {
    const v = variantAt(e, "rail");
    const cmd = v && variantCommandId(e, v);
    if (!cmd) continue;
    if (job !== null && e.job !== job) out.push(RAIL_SEPARATOR);
    job = e.job;
    out.push(cmd);
  }
  return out;
}

/** The ids of the panels the classic top bar offers (toggles and its status menu): the elements placed on the bar that show a panel. */
export function classicBarIds(list: readonly ElementSpec[] = listElements()): PanelId[] {
  const out: PanelId[] = [];
  for (const e of elementsAt("bar", list)) {
    const p = variantPanelId(e, variantAt(e, "bar")!);
    if (p) out.push(p);
  }
  return out;
}

/** The panel elements (what a palette's "Panels" group offers), in list order. */
export function panelElements(list: readonly ElementSpec[] = listElements()): ElementSpec[] {
  return list.filter(isPanelElement);
}

/** The element a command id belongs to (its default command, or any variant's). */
export function elementOfCommand(commandId: string, list: readonly ElementSpec[] = listElements()): ElementSpec | undefined {
  return list.find((e) => elementCommandId(e) === commandId) ?? list.find((e) => Object.keys(e.variants).some((n) => variantCommandId(e, n) === commandId));
}
