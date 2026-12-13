// Registry of secondary FEA comparison viewport controllers + active-viewport routing for
// surrounding simulation UI panels (FeaModeControls, PlaybackToolbar, ResultScaleSettings).
//
// Design:
//   - Primary Studio viewport lives in `useFeaAnimationStore` (`activeViewportId === null`).
//   - Each side-by-side solver result pane registers a `FeaViewportController` here.
//   - Clicking inside any viewport updates `useFeaCompareStore.activeViewportId`.
//   - `useActiveFeaResultState()` gives UI panels the live state of whichever viewport was last
//     clicked (falling back to primary when a geometry pane or primary is active).
//   - When `useFeaCompareStore.syncResults` is true, changing step / field / component / display
//     settings on the active viewport also propagates best-effort across all OTHER result viewports.

import { useSyncExternalStore } from "react";
import { useShallow } from "zustand/react/shallow";

import type { FeaManifest, FeaManifestField } from "@/services/viewerApi";
import { useFeaAnimationStore, type FeaAnimationState } from "@/state/feaAnimationStore";
import { useFeaCompareStore } from "@/state/feaCompareStore";
import type { ContourSettings } from "@/utils/scene/fea/contourScale";
import { normaliseLevels } from "@/utils/scene/fea/contourScale";

/** Merge a partial `ContourSettings` update into `prev`, distinguishing explicit `null` (unpin)
 *  from omitted keys (keep previous value). */
export function mergeContourPatch(prev: ContourSettings, patch: Partial<ContourSettings>): ContourSettings {
  const keys = Object.keys(patch) as (keyof ContourSettings)[];
  let levels = prev.levels;
  let min = prev.min;
  let max = prev.max;
  for (const key of keys) {
    if (key === "levels") levels = normaliseLevels(patch.levels ?? null);
    else if (key === "min") min = patch.min ?? null;
    else if (key === "max") max = patch.max ?? null;
  }
  return { levels, min, max };
}
import {
  matchFieldForManifest,
  matchReductionForField,
  matchStepForField,
  stepHintFor,
  type StepMatchHint,
} from "./feaCrossSolverMatch";

export interface FeaViewportSnapshot {
  readonly id: string;
  readonly label: string;
  readonly solver: string;
  readonly sourceName: string | null;
  readonly manifest: FeaManifest | null;
  readonly fieldName: string | null;
  readonly reduction: string;
  readonly stepIndex: number;
  readonly nSteps: number;
  readonly range: [number, number];
  readonly factor: number;
  readonly period: number;
  readonly isPlaying: boolean;
  readonly colormap: string;
  readonly contour: ContourSettings;
  readonly warpEnabled: boolean;
  readonly scaleFactor: number;
  readonly layer: string;
  readonly ipReduction: string;
  readonly nodalAverage: boolean;
  readonly timeHistory: boolean;
  readonly autoRange: [number, number] | null;
  readonly legendRange: [number, number] | null;
}

export interface FeaSyncPayload {
  readonly field?: FeaManifestField | null;
  readonly fieldName?: string | null;
  readonly reduction?: string;
  readonly step?: StepMatchHint;
  readonly colormap?: string;
  readonly contour?: Partial<ContourSettings>;
  readonly resetContourBounds?: boolean;
  readonly warpEnabled?: boolean;
  readonly scaleFactor?: number;
  readonly factor?: number;
  readonly period?: number;
  readonly layer?: string;
  readonly ipReduction?: string;
  readonly nodalAverage?: boolean;
}

export interface FeaViewportController {
  readonly id: string;
  getSnapshot: () => FeaViewportSnapshot;
  selectField: (name: string) => void;
  setReduction: (reduction: string) => void;
  setStep: (index: number) => void;
  step: (delta: number) => void;
  setFactor: (factor: number) => void;
  setScale: (scale: number) => void;
  setPeriod: (seconds: number) => void;
  play: () => void;
  pause: () => void;
  stop: () => void;
  setColormap: (name: string) => void;
  setWarp: (on: boolean) => void;
  setLayer: (layer: string) => void;
  setIpReduction: (reduction: string) => void;
  setNodalAverage: (on: boolean) => void;
  setContour: (next: Partial<ContourSettings>) => void;
  resetContourRange: () => void;
  /** Apply a synced update originating from another result viewport (never re-broadcasts). */
  applySyncedUpdate: (payload: FeaSyncPayload) => void;
}

const controllers = new Map<string, FeaViewportController>();
const listeners = new Set<() => void>();
let registryVersion = 0;

function notify(): void {
  registryVersion++;
  for (const fn of [...listeners]) fn();
}

export function subscribeFeaViewportRegistry(cb: () => void): () => void {
  listeners.add(cb);
  return () => {
    listeners.delete(cb);
  };
}

export function feaViewportRegistryVersion(): number {
  return registryVersion;
}

export function registerFeaViewportController(id: string, controller: FeaViewportController | null): void {
  if (controller) controllers.set(id, controller);
  else controllers.delete(id);
  notify();
}

/** Notify subscribers that a registered viewport controller's snapshot changed. */
export function notifyFeaViewportControllerChanged(): void {
  notify();
}

export function getFeaViewportController(id: string | null): FeaViewportController | null {
  return id ? (controllers.get(id) ?? null) : null;
}

export function getActiveFeaViewportController(): FeaViewportController | null {
  const id = useFeaCompareStore.getState().activeViewportId;
  return id ? (controllers.get(id) ?? null) : null;
}

export function allFeaViewportControllers(): FeaViewportController[] {
  return [...controllers.values()];
}

let broadcasting = false;

/** Apply a synced payload onto the primary Studio FEA viewport (without re-broadcasting). */
async function applySyncedToPrimary(payload: FeaSyncPayload): Promise<void> {
  const anim = useFeaAnimationStore.getState();
  if (!anim.sessionActive || !anim.manifest || !anim.sourceName) return;

  const targetField =
    payload.field !== undefined || payload.fieldName !== undefined
      ? matchFieldForManifest(anim.manifest, payload.field ?? null, payload.fieldName)
      : anim.manifest.fields.find((f) => f.name_canonical === anim.fieldName) ?? null;

  const nextFieldName = targetField?.name_canonical ?? anim.fieldName;
  const nextReduction =
    payload.reduction !== undefined && targetField
      ? matchReductionForField(targetField, payload.reduction)
      : anim.reduction;
  const nextStep =
    payload.step !== undefined && targetField
      ? (matchStepForField(anim.manifest, targetField, payload.step) ?? anim.stepIndex)
      : anim.stepIndex;

  let needsReload =
    (nextFieldName !== null && nextFieldName !== anim.fieldName) ||
    nextReduction !== anim.reduction ||
    nextStep !== anim.stepIndex;

  if (payload.colormap !== undefined && payload.colormap !== anim.colormap) {
    anim.setColormap(payload.colormap);
    needsReload = true;
  }
  if (payload.warpEnabled !== undefined && payload.warpEnabled !== anim.warpEnabled) {
    anim.setWarpEnabled(payload.warpEnabled);
    needsReload = true;
  }
  if (payload.layer !== undefined && payload.layer !== anim.layer) {
    anim.setLayer(payload.layer);
    needsReload = true;
  }
  if (payload.ipReduction !== undefined && payload.ipReduction !== anim.ipReduction) {
    anim.setIpReduction(payload.ipReduction);
    needsReload = true;
  }
  if (payload.nodalAverage !== undefined && payload.nodalAverage !== anim.nodalAverage) {
    anim.setNodalAverage(payload.nodalAverage);
    needsReload = true;
  }
  if (payload.resetContourBounds) {
    anim.resetContourBounds();
    needsReload = true;
  } else if (payload.contour) {
    const merged = mergeContourPatch(useFeaAnimationStore.getState().contour, payload.contour);
    anim.setContourLevels(merged.levels);
    anim.setContourBounds(merged.min, merged.max);
    needsReload = true;
  }
  if (payload.period !== undefined && isFinite(payload.period)) {
    anim.setPeriod(payload.period);
  }
  if (payload.scaleFactor !== undefined && isFinite(payload.scaleFactor)) {
    const playback = await import("./playbackActions");
    playback.setResultScale(payload.scaleFactor);
  }
  if (payload.factor !== undefined && isFinite(payload.factor)) {
    const playback = await import("./playbackActions");
    playback.setResultFactor(payload.factor);
  }

  if (needsReload && nextFieldName) {
    const fresh = useFeaAnimationStore.getState();
    const streaming = await import("@/utils/scene/handlers/load_fea_streaming");
    await streaming.load_fea_streaming({
      sourceName: anim.sourceName,
      manifest: anim.manifest,
      fieldName: nextFieldName,
      stepIndex: nextStep,
      reduction: nextReduction,
      displacementScale: fresh.factor * fresh.scaleFactor,
      colormap: fresh.colormap,
    });
  }
}

/** Broadcast a result state change from `sourceId` (`null` = primary, or pane id) to all other
 *  result viewports when `useFeaCompareStore.syncResults` is enabled. */
export function broadcastFeaSync(sourceId: string | null, payload: FeaSyncPayload): void {
  if (broadcasting || !useFeaCompareStore.getState().syncResults) return;
  broadcasting = true;
  try {
    for (const ctrl of controllers.values()) {
      if (ctrl.id === sourceId) continue;
      ctrl.applySyncedUpdate(payload);
    }
    if (sourceId !== null) {
      void applySyncedToPrimary(payload).catch((err) => console.warn("[fea-sync] primary sync failed:", err));
    }
  } finally {
    broadcasting = false;
  }
}

/** Build a `FeaSyncPayload` from the primary store's current field & step for broadcasting. */
export function primarySyncHint(over?: {
  fieldName?: string | null;
  reduction?: string;
  stepIndex?: number;
}): Pick<FeaSyncPayload, "field" | "fieldName" | "reduction" | "step"> {
  const s = useFeaAnimationStore.getState();
  const fName = over?.fieldName !== undefined ? over.fieldName : s.fieldName;
  const field = s.manifest?.fields.find((f) => f.name_canonical === fName) ?? null;
  const stepIdx = over?.stepIndex !== undefined ? over.stepIndex : s.stepIndex;
  return {
    field,
    fieldName: fName,
    reduction: over?.reduction !== undefined ? over.reduction : s.reduction,
    step: stepHintFor(s.manifest, field, stepIdx),
  };
}

export interface ActiveFeaResultView {
  readonly activeViewportId: string | null;
  readonly activeLabel: string | null;
  readonly isSecondary: boolean;
  readonly sessionActive: boolean;
  readonly range: [number, number];
  readonly factor: number;
  readonly period: number;
  readonly isPlaying: boolean;
  readonly stepIndex: number;
  readonly nSteps: number;
  readonly sourceName: string | null;
  readonly manifest: FeaManifest | null;
  readonly fieldName: string | null;
  readonly reduction: string;
  readonly colormap: string;
  readonly contour: ContourSettings;
  readonly warpEnabled: boolean;
  readonly scaleFactor: number;
  readonly showUndeformed: boolean;
  readonly elementEdgesVisible: boolean;
  readonly resultColorsVisible: boolean;
  readonly layer: string;
  readonly ipReduction: string;
  readonly nodalAverage: boolean;
  readonly beamSolidsVisible: boolean;
  readonly beamSolidsUnavailable: string | null;
  readonly beamSolidEdgesVisible: boolean;
  readonly resultPointMarkersVisible: boolean;
  readonly timeHistory: boolean;
  readonly envelopeMode: boolean;
  readonly framePreload: FeaAnimationState["framePreload"];
  readonly autoRange: [number, number] | null;
  readonly legendRange: [number, number] | null;
}

/** React hook returning the FEA simulation state of the currently active viewport (last clicked):
 *  either a secondary solver result pane, or the primary Studio viewport. */
export function useActiveFeaResultState(): ActiveFeaResultView {
  const activeViewportId = useFeaCompareStore((s) => s.activeViewportId);
  const splitCount = useFeaCompareStore((s) => s.splitPanes.length);
  const regTick = useSyncExternalStore(
    subscribeFeaViewportRegistry,
    feaViewportRegistryVersion,
    feaViewportRegistryVersion,
  );
  void regTick;

  const primary = useFeaAnimationStore(
    useShallow((s) => ({
      sessionActive: s.sessionActive,
      range: s.range,
      factor: s.factor,
      period: s.period,
      isPlaying: s.isPlaying,
      stepIndex: s.stepIndex,
      nSteps: s.nSteps,
      sourceName: s.sourceName,
      manifest: s.manifest,
      fieldName: s.fieldName,
      reduction: s.reduction,
      colormap: s.colormap,
      contour: s.contour,
      warpEnabled: s.warpEnabled,
      scaleFactor: s.scaleFactor,
      showUndeformed: s.showUndeformed,
      elementEdgesVisible: s.elementEdgesVisible,
      resultColorsVisible: s.resultColorsVisible,
      layer: s.layer,
      ipReduction: s.ipReduction,
      nodalAverage: s.nodalAverage,
      beamSolidsVisible: s.beamSolidsVisible,
      beamSolidsUnavailable: s.beamSolidsUnavailable,
      beamSolidEdgesVisible: s.beamSolidEdgesVisible,
      resultPointMarkersVisible: s.resultPointMarkersVisible,
      timeHistory: s.timeHistory,
      envelopeMode: s.envelopeMode,
      framePreload: s.framePreload,
      autoRange: s.autoRange,
    })),
  );

  const ctrl = activeViewportId ? controllers.get(activeViewportId) ?? null : null;
  if (ctrl) {
    const snap = ctrl.getSnapshot();
    return {
      activeViewportId: ctrl.id,
      activeLabel: snap.label,
      isSecondary: true,
      sessionActive: true,
      range: snap.range,
      factor: snap.factor,
      period: snap.period,
      isPlaying: snap.isPlaying,
      stepIndex: snap.stepIndex,
      nSteps: snap.nSteps,
      sourceName: snap.sourceName,
      manifest: snap.manifest,
      fieldName: snap.fieldName,
      reduction: snap.reduction,
      colormap: snap.colormap,
      contour: snap.contour,
      warpEnabled: snap.warpEnabled,
      scaleFactor: snap.scaleFactor,
      // Renderer-wide view toggles stay synchronized via primary store
      showUndeformed: primary.showUndeformed,
      elementEdgesVisible: primary.elementEdgesVisible,
      resultColorsVisible: primary.resultColorsVisible,
      layer: snap.layer,
      ipReduction: snap.ipReduction,
      nodalAverage: snap.nodalAverage,
      beamSolidsVisible: primary.beamSolidsVisible,
      beamSolidsUnavailable: primary.beamSolidsUnavailable,
      beamSolidEdgesVisible: primary.beamSolidEdgesVisible,
      resultPointMarkersVisible: primary.resultPointMarkersVisible,
      timeHistory: snap.timeHistory,
      envelopeMode: primary.envelopeMode,
      framePreload: null,
      autoRange: snap.autoRange,
      legendRange: snap.legendRange,
    };
  }

  return {
    activeViewportId: null,
    activeLabel: splitCount > 0 ? "Primary" : null,
    isSecondary: false,
    ...primary,
    legendRange: null,
  };
}

/** Clear all controllers (tests only). */
export function resetFeaViewportRegistryForTests(): void {
  controllers.clear();
  notify();
}
