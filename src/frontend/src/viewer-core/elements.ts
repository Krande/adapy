// `@/viewer-core/elements` -- the element contract (1.50.0): one manifest per piece of UI, with
// the job it does and the ways it can be shown, compiled to the registries the root entry already
// exports (panels, viewport overlays, status items, rail tools, commands). Core's own elements are
// here too, so a shell or a layout prototype builds its rail, bar or catalogue from the same list
// core's classic top bar, the Desktop UI's rail and the palette's Panels group read.
//
// Dependency-free, like the root: no DOM, no store, no three -- a plugin that only declares
// elements stays testable under `node --test`. See the rules at the top of `./index.ts`.

export {
  CORE_TOPICS,
  ELEMENT_JOBS,
  ELEMENT_JOB_LABELS,
  ELEMENT_PLACEMENTS,
  classicBarIds,
  compiledOf,
  defineElement,
  elementCommandId,
  elementOfCommand,
  elementProblems,
  elementStatusItem,
  elementsAt,
  elementsVersion,
  getElement,
  isPanelElement,
  listElements,
  panelElements,
  railToolsOf,
  registerElement,
  subscribeElements,
  unregisterElement,
  variantAt,
  variantCommandId,
  variantKind,
  variantPanelId,
} from "@/layout/elements";
export type {
  CoreTopic,
  ElementJob,
  ElementPlacement,
  ElementSpec,
  ElementState,
  ElementVariant,
  ElementVariantKind,
  RegisteredElement,
} from "@/layout/elements";
export { CORE_ELEMENTS, CORE_ELEMENT_IDS } from "@/layout/coreElements";
