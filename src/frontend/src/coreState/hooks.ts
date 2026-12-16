// The core state for React: one hook per topic, each a `useSyncExternalStore` over the topic's
// cached snapshot (`./snapshots`), so a component re-renders only when what the snapshot holds
// changed, and never loops (the snapshot is the same object until then).

import { useSyncExternalStore } from "react";

import {
  getActiveTool,
  getModels,
  getResult,
  getScope,
  getSection,
  getSelection,
  getVisibility,
  subscribeActiveTool,
  subscribeModels,
  subscribeResult,
  subscribeScope,
  subscribeSection,
  subscribeSelectionState,
  subscribeVisibility,
  type CoreActiveTool,
  type CoreModels,
  type CoreResult,
  type CoreScope,
  type CoreSection,
  type CoreSelection,
  type CoreVisibility,
} from "./snapshots";

export function useSelection(): CoreSelection {
  return useSyncExternalStore(subscribeSelectionState, getSelection, getSelection);
}

export function useModels(): CoreModels {
  return useSyncExternalStore(subscribeModels, getModels, getModels);
}

export function useVisibility(): CoreVisibility {
  return useSyncExternalStore(subscribeVisibility, getVisibility, getVisibility);
}

export function useActiveTool(): CoreActiveTool {
  return useSyncExternalStore(subscribeActiveTool, getActiveTool, getActiveTool);
}

export function useSection(): CoreSection {
  return useSyncExternalStore(subscribeSection, getSection, getSection);
}

export function useResult(): CoreResult {
  return useSyncExternalStore(subscribeResult, getResult, getResult);
}

export function useScope(): CoreScope {
  return useSyncExternalStore(subscribeScope, getScope, getScope);
}
