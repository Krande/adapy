// `@/viewer-core/state` -- the core state an element reads, and the events it reacts to.
//
// WHY THIS EXISTS
// ---------------
// An element (a chip, a panel, a HUD), a plugin, a UI shell or a guided tour needs to know what is
// selected, what is loaded, which result step is shown, and when the user did something. Reading
// that from core's raw zustand stores couples it to their internal shapes, which are not a contract:
// a store split or renamed breaks every out-of-tree reader without a word. This entry point is the
// contract instead:
//
//   * READ-ONLY SNAPSHOTS, one per topic: `useSelection()`, `useModels()`, `useVisibility()`,
//     `useActiveTool()`, `useSection()`, `useResult()`, `useScope()` for React, and the same as
//     plain getters (`getSelection()`, ...) for code outside it. A snapshot is frozen plain data
//     and stays the same object until something in it changes.
//   * A TYPED EVENT BUS, `events.on` / `off` / `once`: `selection.changed`, `model.loaded`,
//     `visibility.changed`, `tool.changed`, `measure.completed`, `section.changed`, `result.step`,
//     `element.placed`, `command.ran`. Each is emitted in one place, from the state it reports, so
//     it fires the same whichever shell, button, key or panel caused it. Listening only: emitting
//     is core's.
//   * `core`: all of the above on one object (`core.useSelection()`, `core.events.on(...)`), and
//     `core.run(id)`, which runs a command as an element (`command.ran`'s source "element").
//
// Changing state goes through commands (`runCommand` / `core.run`), never through this entry.
// See docs/CORE_STATE.md for the payloads, the stability rules and an example.
//
// COMPATIBILITY: these shapes are versioned with `VIEWER_CORE_API_VERSION` (1.50.0 added this
// entry). Adding a topic, an event or an optional field is a minor bump; removing or retyping one is
// a major.

import { runCommand } from "@/layout/commands";
import { CORE_EVENT_NAMES, events, type CommandSource } from "@/coreState/events";
import {
  useActiveTool,
  useModels,
  useResult,
  useScope,
  useSection,
  useSelection,
  useVisibility,
} from "@/coreState/hooks";
import {
  getActiveTool,
  getModels,
  getResult,
  getScope,
  getSection,
  getSelection,
  getVisibility,
} from "@/coreState/snapshots";

export { CORE_EVENT_NAMES, events } from "@/coreState/events";
export type {
  CommandSource,
  CoreEventListener,
  CoreEventMap,
  CoreEventName,
} from "@/coreState/events";
export {
  useActiveTool,
  useModels,
  useResult,
  useScope,
  useSection,
  useSelection,
  useVisibility,
} from "@/coreState/hooks";
export {
  getActiveTool,
  getModels,
  getResult,
  getScope,
  getSection,
  getSelection,
  getVisibility,
} from "@/coreState/snapshots";
export type {
  CoreActiveTool,
  CoreModels,
  CoreResult,
  CoreScope,
  CoreSection,
  CoreSelection,
  CoreVisibility,
} from "@/coreState/snapshots";
export type { SelectionSnapshot } from "@/layout/windowMirrorCore";

/** The state topics, by the name an element's `reads` will list them under. */
export const CORE_STATE_TOPICS = ["selection", "models", "visibility", "tool", "section", "result", "scope"] as const;
export type CoreStateTopic = (typeof CORE_STATE_TOPICS)[number];

/** Run command `id` as an element does (`command.ran` reports `source`, default "element"). False
 *  when it is not offered or not runnable now. */
function run(id: string, opts?: { source?: CommandSource }): boolean {
  return runCommand(id, { source: opts?.source ?? "element" });
}

/** The whole surface on one object, as an element reads it: `core.useSelection()`, `core.events.on(...)`. */
export const core = Object.freeze({
  events,
  eventNames: CORE_EVENT_NAMES,
  topics: CORE_STATE_TOPICS,
  run,
  useSelection,
  useModels,
  useVisibility,
  useActiveTool,
  useSection,
  useResult,
  useScope,
  getSelection,
  getModels,
  getVisibility,
  getActiveTool,
  getSection,
  getResult,
  getScope,
});
