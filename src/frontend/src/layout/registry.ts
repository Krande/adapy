// The panel registry: one catalogue of every panel the viewer offers, core's and
// plugins' alike, so "which panels exist" has exactly one answer.
//
// Same rules as `@/plugins/registry`: a plain Map, insertion-ordered,
// first-writer-wins on a duplicate id, and no React runtime / zustand / three
// imports, so it runs under plain `node --test`. Core registers its panels from
// `./corePanels`; a plugin's `PanelSlot`s are adapted and registered by
// `registerPlugin` (see `./pluginPanels`).

import type React from "react";

import { activeShellMode } from "./shellModes";

import {
  DEFAULT_PANEL_CAPABILITIES,
  type PanelCapabilities,
  type PanelEnv,
  type PanelId,
  type PanelOwnerId,
  type PanelSpec,
  type RegisteredPanel,
} from "./panel";

const _panels = new Map<PanelId, RegisteredPanel>();

/**
 * What a UI shell changes about a panel it does not own, core's included, without
 * registering a copy: its title, icon, hint, modes and capabilities, and the
 * options its frameless content is given (`SceneBodyProps`, `StorageBodyProps`, ...).
 * The panel keeps its binding, availability and every `reveal()` that names it.
 */
export interface PanelOverride {
  title?: string;
  /**
   * The title as a function of the active mode (the composed shell's), beside the plain `title`.
   * Preferred when present; `title` is the static fallback shown when it is absent, or when the
   * core this override runs against is old enough that `view()` below does not read this key yet
   * (an unknown override key is silently dropped, never copied) -- so a shell can set `titleFor`
   * before a core release reads it. E.g. the Selected Object Info panel titled differently in a
   * plugin mode than elsewhere.
   */
  titleFor?: (mode: string | null) => string;
  icon?: React.FC;
  hint?: string;
  shortcut?: string;
  modes?: readonly string[];
  capabilities?: Partial<PanelCapabilities>;
  /**
   * Props for the panel's frameless content, as `PanelProps.options`; or a
   * function of a composed shell's active mode (the Scene panel's tabs per mode, say).
   */
  options?: Readonly<Record<string, unknown>> | ((mode: string | null) => Readonly<Record<string, unknown>>);
  /**
   * False hides the panel in this shell: it is left out of `listPanels`, the
   * toggles, the commands and the add menus. A function of the active mode hides
   * it in some modes only. It can only take a panel away: a panel that is
   * unavailable in itself (`PanelSpec.available`) stays so.
   */
  available?: boolean | ((mode: string | null) => boolean);
  /**
   * Tailwind palette variables redefined inside this panel's body only, on top of
   * the shell's `bodyPalette` (`{"--color-gray-800": "..."}`).
   */
  bodyPalette?: Readonly<Record<string, string>>;
}

/** Does the shell's override keep `id` on offer in the active mode. */
function shellOffers(id: PanelId): boolean {
  const a = _overrides.get(id)?.available;
  if (a === undefined || typeof a === "boolean") return a !== false;
  try {
    return !!a(activeShellMode());
  } catch (err) {
    console.warn(`[layout] panel "${id}" override available() threw; treated as hidden`, err);
    return false;
  }
}

const _overrides = new Map<PanelId, PanelOverride>();
/** The overridden view of each panel, kept so it is the same object until something changes. */
const _views = new Map<PanelId, { base: RegisteredPanel; mode: string | null; view: RegisteredPanel }>();

/** Install a shell's overrides (replacing any before); null clears them. */
export function setPanelOverrides(map: Readonly<Record<PanelId, PanelOverride>> | null): void {
  _overrides.clear();
  _views.clear();
  for (const [id, o] of Object.entries(map ?? {})) _overrides.set(id, o);
}

function view(p: RegisteredPanel): RegisteredPanel {
  const o = _overrides.get(p.id);
  if (!o) return p;
  const mode = activeShellMode();
  const hit = _views.get(p.id);
  if (hit && hit.base === p && hit.mode === mode) return hit.view;
  const options = typeof o.options === "function" ? o.options(mode) : o.options;
  // titleFor wins when given; it is recomputed on every mode change because `_views` keys its
  // cache on (base, mode), same as `options` above.
  const title = o.titleFor !== undefined ? o.titleFor(mode) : o.title;
  const v: RegisteredPanel = {
    ...p,
    ...(title !== undefined ? { title } : {}),
    ...(o.icon !== undefined ? { icon: o.icon } : {}),
    ...(o.hint !== undefined ? { hint: o.hint } : {}),
    ...(o.shortcut !== undefined ? { shortcut: o.shortcut } : {}),
    ...(o.modes !== undefined ? { modes: o.modes } : {}),
    capabilities: { ...p.capabilities, ...o.capabilities },
    ...(options !== undefined ? { options: { ...p.options, ...options } } : {}),
    ...(o.available !== undefined
      ? { available: (env: PanelEnv) => shellOffers(p.id) && (!p.available || p.available(env)) }
      : {}),
  };
  _views.set(p.id, { base: p, mode, view: v });
  return v;
}

/**
 * Register a panel. `ownerId` is `"core"` for core's own panels and the plugin id
 * for a plugin's. A second registration of the same id is ignored with a warning,
 * matching `registerPlugin` and `registerUiShell`.
 */
export function registerPanel(spec: PanelSpec, ownerId: PanelOwnerId): void {
  const id = spec?.id?.trim();
  if (!id) {
    console.warn("[layout] registerPanel called without an id; ignored");
    return;
  }
  if (_panels.has(id)) {
    console.warn(`[layout] duplicate panel id "${id}"; ignoring the later registration`);
    return;
  }
  if (typeof spec.body !== "function") {
    console.warn(`[layout] panel "${id}" has no body(); ignored`);
    return;
  }
  _panels.set(id, {
    ...spec,
    id,
    owner: ownerId,
    capabilities: { ...DEFAULT_PANEL_CAPABILITIES, ...spec.capabilities },
    frame: spec.frame ?? "own",
  });
}

/** Is the panel offered under `env`. A throwing `available` counts as unavailable. */
export function isPanelAvailable(panel: RegisteredPanel, env: PanelEnv): boolean {
  if (!panel.available) return true;
  try {
    return !!panel.available(env);
  } catch (err) {
    console.warn(`[layout] panel "${panel.id}" available() threw; treated as unavailable`, err);
    return false;
  }
}

/**
 * Registered panels in registration order. With `env`, only those whose
 * `available(env)` holds; without it, every registered panel.
 */
export function listPanels(env?: PanelEnv): RegisteredPanel[] {
  const all = [..._panels.values()].filter((p) => shellOffers(p.id)).map(view);
  return env ? all.filter((p) => isPanelAvailable(p, env)) : all;
}

export function getPanel(id: PanelId): RegisteredPanel | undefined {
  const p = _panels.get(id);
  return p && view(p);
}

/** The panel's own, core (or owning plugin's)-registered title -- NEVER a shell's override.
 *  So a shell that renames a panel for display (the Selection tree panel shown as "Outliner",
 *  say) does not also make it unfindable under its original name: the command palette keeps
 *  matching both. `undefined` for an id that is not registered at all. */
export function basePanelTitle(id: PanelId): string | undefined {
  return _panels.get(id)?.title;
}

/** Whether `p` is a top-level panel of its own -- not a tab or section hosted INSIDE another
 *  panel (`placement.parent`). A panel with no `placement` at all, or with at least one preset
 *  under which it has no parent, counts as top-level (the same rule the palette's own panel
 *  commands already used before this was pulled out, so a shell's "every registered panel"
 *  listing -- View > All panels, say -- agrees with the palette about which panels get their
 *  own entry). */
export function isTopLevelPanel(p: Pick<RegisteredPanel, "placement">): boolean {
  return !p.placement || Object.values(p.placement).some((pl) => pl && !pl.parent);
}

/** Every top-level panel (core's and every plugin's), with `env` filtering exactly as
 *  `listPanels` does. For a host that needs to offer EVERY panel regardless of whether the
 *  active mode/layout currently places it -- a "View > All panels" menu reveals one into
 *  wherever the host decides, using each entry's own `placement` as a hint for where it
 *  belongs. */
export function listTopLevelPanels(env?: PanelEnv): RegisteredPanel[] {
  return listPanels(env).filter(isTopLevelPanel);
}

/** Panels the classic top bar shows a toggle for, in top-bar order. */
export function listToolbarPanels(env?: PanelEnv): RegisteredPanel[] {
  return listPanels(env)
    .filter((p) => p.toolbar)
    .sort(
      (a, b) =>
        a.toolbar!.order - b.toolbar!.order ||
        (a.toolbar!.subOrder ?? 0) - (b.toolbar!.subOrder ?? 0) ||
        a.id.localeCompare(b.id),
    );
}

/** Drop every panel an owner registered (a plugin registry reset). */
export function removePanelsOwnedBy(ownerId: PanelOwnerId): void {
  for (const [id, p] of _panels) if (p.owner === ownerId) _panels.delete(id);
}

/** Drop the panel `id` when `ownerId` registered it (an element unregistered); whether it was dropped. */
export function removePanelOwnedBy(id: PanelId, ownerId: PanelOwnerId): boolean {
  const p = _panels.get(id);
  if (!p || p.owner !== ownerId) return false;
  _panels.delete(id);
  return true;
}

/** Clear the registry -- unit tests only. */
export function resetPanelRegistry(): void {
  _panels.clear();
  setPanelOverrides(null);
}
