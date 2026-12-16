// The core event bus: one typed `on` / `off` / `once` for "something happened in the viewer", so an
// element, a plugin, a UI shell or a guided tour can react to the user's actions without reading
// (and so depending on) the raw stores that record them.
//
// Each event is EMITTED IN ONE PLACE, next to the state it reports (the table in
// docs/CORE_STATE.md): the selection in `viewportApi`, a loaded model in `modelState`, hide / show
// in `visibilityStore`, the measure tool and a finished measurement in `measureStore`, section
// planes in `sectionStore`, the result step in `feaAnimationStore`, a command in `layout/commands`.
// It does not matter which shell's button, menu, key or panel caused the change: the event comes
// from the state, so it fires the same in every shell.
//
// Payloads are small plain-data snapshots (counts, ids, names) -- never a store, a three.js object
// or a list that grows with the model. A listener that wants more reads the matching snapshot
// (`getSelection()`, `getResult()`, ...) from `@/viewer-core/state`.
//
// Dependency-free (type-only imports), so any store may import it without a cycle and `node --test`
// can import it with no DOM.

import type { MeasureTool } from "@/state/measureStore";
import type { ObjectRef } from "@/viewport/api/viewportApi";

/** Where a command was run from (`command.ran`). "api": code called `runCommand` without saying. */
export type CommandSource =
  | "palette"
  | "menu"
  | "toolbar"
  | "rail"
  | "radial"
  | "shortcut"
  | "element"
  | "mirror"
  | "api";

/** Every core event, by name, with its payload. Additive: a new event or a new OPTIONAL payload
 *  field is a minor version (`VIEWER_CORE_API_VERSION`); removing or retyping one is a major. */
export interface CoreEventMap {
  /** The selection on screen changed (any viewport, any route: click, tree, box, command, undo). */
  "selection.changed": {
    /** How many objects are selected now. */
    count: number;
    /** The first selected object, or null with nothing selected. The full list: `getSelection()`. */
    primary: ObjectRef | null;
  };
  /** A model was added to the scene (a load, a replace, an overlay). Fires once per source name. */
  "model.loaded": {
    sourceName: string;
    /** How many models are loaded now, this one included. */
    count: number;
  };
  /** Something was hidden or shown (hide, hide others, isolate, show all, a tree eye). Coalesced:
   *  one event per change, however many meshes it touched. */
  "visibility.changed": {
    /** Moves on every change; compare it with `getVisibility().version`. */
    version: number;
    /** Whether anything is hidden now; null when the viewport cannot say. */
    anyHidden: boolean | null;
  };
  /** The tool taking the scene's clicks changed. */
  "tool.changed": {
    /** The tool in hand now, as `useActiveTool().id` names it ("select", "measure.distance", ...). */
    id: string;
    /** The tool it replaced. */
    previous: string;
  };
  /** A measurement was finished (the last point of a distance or angle, a path ended). */
  "measure.completed": {
    id: number;
    tool: MeasureTool;
    /** Its points in the models' own coordinates. */
    points: ReadonlyArray<readonly [number, number, number]>;
  };
  /** A section plane was added, removed, moved, flipped, switched or made the active one. */
  "section.changed": {
    /** Every plane, enabled or not. */
    count: number;
    /** How many cut the model now. */
    enabled: number;
    /** The plane the gizmo is on, or null. */
    activeId: string | null;
  };
  /** The shown result moved to another step (the slider, play, step back / forward, a new field). */
  "result.step": {
    sourceName: string | null;
    fieldName: string | null;
    stepIndex: number;
    stepCount: number;
  };
  /** An element was put somewhere in a layout. DECLARED, not yet emitted: the element contract and
   *  layout API (`core.layout.place`) will emit it. */
  "element.placed": {
    elementId: string;
    variant: string;
    placement: string;
  };
  /** A command ran (and did not throw). */
  "command.ran": {
    id: string;
    source: CommandSource;
  };
}

export type CoreEventName = keyof CoreEventMap;
export type CoreEventListener<K extends CoreEventName> = (payload: CoreEventMap[K]) => void;

/** Every event name, in a stable order (docs, tests, a tour's picker). */
export const CORE_EVENT_NAMES: readonly CoreEventName[] = [
  "selection.changed",
  "model.loaded",
  "visibility.changed",
  "tool.changed",
  "measure.completed",
  "section.changed",
  "result.step",
  "element.placed",
  "command.ran",
];

const listeners = new Map<CoreEventName, Set<(payload: never) => void>>();

// An emitter that has to attach to something to see its changes (the selection, on whichever
// viewport is on screen) does so only while someone listens: `start` runs on the first listener
// and what it returns on the last one leaving.
const demand = new Map<CoreEventName, { start: () => () => void; stop: (() => void) | null }>();

/** CORE ONLY: run `start` while `name` has listeners (now, if it has some already). */
export function onCoreEventDemand(name: CoreEventName, start: () => () => void): void {
  const d = { start, stop: null as (() => void) | null };
  demand.get(name)?.stop?.();
  demand.set(name, d);
  if (hasCoreEventListeners(name)) d.stop = start();
}

/** Listen to `name`. Returns the unsubscribe (the same as `off(name, listener)`). */
export function on<K extends CoreEventName>(name: K, listener: CoreEventListener<K>): () => void {
  let set = listeners.get(name);
  if (!set) listeners.set(name, (set = new Set()));
  set.add(listener as (payload: never) => void);
  const d = demand.get(name);
  if (d && !d.stop && set.size === 1) d.stop = d.start();
  return () => off(name, listener);
}

export function off<K extends CoreEventName>(name: K, listener: CoreEventListener<K>): void {
  const set = listeners.get(name);
  if (!set?.delete(listener as (payload: never) => void) || set.size) return;
  const d = demand.get(name);
  d?.stop?.();
  if (d) d.stop = null;
}

/** Listen to the next `name` only. Returns the unsubscribe (for giving up before it fires). */
export function once<K extends CoreEventName>(name: K, listener: CoreEventListener<K>): () => void {
  const wrapped: CoreEventListener<K> = (payload) => {
    off(name, wrapped);
    listener(payload);
  };
  return on(name, wrapped);
}

/** Whether anything listens to `name`: an emitter skips building a payload nobody reads. */
export function hasCoreEventListeners(name: CoreEventName): boolean {
  return (listeners.get(name)?.size ?? 0) > 0;
}

/**
 * Tell `name`'s listeners. CORE ONLY -- not on the facade: the events report core's state, so only
 * the place that changes it may say it changed. `payload` may be a function, built only when
 * someone listens. A throwing listener is logged and does not stop the others.
 */
export function emitCoreEvent<K extends CoreEventName>(name: K, payload: CoreEventMap[K] | (() => CoreEventMap[K])): void {
  const set = listeners.get(name);
  if (!set?.size) return;
  const data = typeof payload === "function" ? (payload as () => CoreEventMap[K])() : payload;
  for (const l of [...set]) {
    try {
      (l as CoreEventListener<K>)(data);
    } catch (err) {
      console.error(`[core events] a "${name}" listener threw`, err);
    }
  }
}

/** Drop every listener -- tests only. */
export function resetCoreEvents(): void {
  listeners.clear();
  for (const d of demand.values()) {
    d.stop?.();
    d.stop = null;
  }
}

/** The bus as `core.events` exposes it: listen only. */
export const events = { on, off, once } as const;
