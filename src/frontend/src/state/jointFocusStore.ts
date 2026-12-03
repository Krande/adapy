// The joints of a loaded model drawn with overlays of their own (Connections > Review, "Joint
// overlays"): a weld's "Show joint" in the Selected Object panel, or a produced joint's row, adds
// its joint here, and only these joints are annotated in 3D -- each with its own switches (member
// axes, weld labels, symbol, name and throat, show welds, weld colour), so turning one joint's
// labels on does not label every joint of the model. Connections > Overlays' switches stay the
// joint being developed's (`ada dev connections`); a joint added here starts from them. The
// Selected Object panel's "Highlight welds" adds one with its welds labelled and coloured as the
// Inspect tab draws them (`highlightWelds`), without opening the Connections panel.
//
// A joint is its connection's name in the loaded source it was found in. A source that leaves the
// scene takes its joints with it. Pure state: `utils/scene/jointFocusOverlay.ts` draws them. For the
// page only.

import { create } from "zustand";

import { useConnectionBuilderStore, type ConnectionOverlays } from "./connectionBuilderStore";
import { useModelState } from "./modelState";

export interface FocusedJoint {
  /** The loaded source whose GLB lists the joint's connection. */
  file: string;
  /** The connection's name (an ada.Connection part). */
  name: string;
  /** How this joint, and only this joint, is drawn. */
  overlays: ConnectionOverlays;
}

interface JointFocusState {
  /** Newest first. */
  joints: FocusedJoint[];
  /** Draw the joint `name` of `file` with overlays of its own (the global switches to start); one
   *  already drawn moves to the top and keeps its switches. */
  focus: (file: string, name: string) => void;
  setOverlay: <K extends keyof ConnectionOverlays>(file: string, name: string, which: K, value: ConnectionOverlays[K]) => void;
  remove: (file: string, name: string) => void;
  /** The Selected Object panel's "Highlight welds": on, the joint's welds are drawn as the Inspect
   *  tab draws a joint's (`weldHighlightOverlays`), a joint already shown keeping its other switches;
   *  off, the joint is shown no more and its welds look as they did. */
  highlightWelds: (file: string, name: string, on: boolean) => void;
  clear: () => void;
}

const same = (j: FocusedJoint, file: string, name: string) => j.file === file && j.name === name;

/** The switches that highlight a joint's welds: Connections > Overlays' (what the Inspect tab draws a
 *  joint with -- the weld labels with their symbol, name and throat as set there, and its weld colour)
 *  with the welds shown, labelled and in that colour, and no member axes: the welds are what is
 *  highlighted. */
export function weldHighlightOverlays(inspect: ConnectionOverlays): ConnectionOverlays {
  return { ...inspect, axes: false, welds: true, showWelds: true, tintWelds: true };
}

/** Whether the welds of the joint `name` of `file` are highlighted: shown, labelled and coloured. */
export function areWeldsHighlighted(joints: readonly FocusedJoint[], file: string | null | undefined, name: string): boolean {
  const joint = file ? joints.find((j) => same(j, file, name)) : undefined;
  return !!joint && joint.overlays.welds && joint.overlays.showWelds && joint.overlays.tintWelds;
}

export const useJointFocusStore = create<JointFocusState>((set) => ({
  joints: [],
  focus: (file, name) =>
    set((s) => {
      const had = s.joints.find((j) => same(j, file, name));
      const joint = had ?? { file, name, overlays: { ...useConnectionBuilderStore.getState().overlays } };
      return { joints: [joint, ...s.joints.filter((j) => j !== had)] };
    }),
  setOverlay: (file, name, which, value) =>
    set((s) => ({
      joints: s.joints.map((j) => (same(j, file, name) ? { ...j, overlays: { ...j.overlays, [which]: value } } : j)),
    })),
  remove: (file, name) => set((s) => ({ joints: s.joints.filter((j) => !same(j, file, name)) })),
  highlightWelds: (file, name, on) =>
    set((s) => {
      if (!on) return { joints: s.joints.filter((j) => !same(j, file, name)) };
      const had = s.joints.find((j) => same(j, file, name));
      const overlays = had
        ? { ...had.overlays, welds: true, showWelds: true, tintWelds: true }
        : weldHighlightOverlays(useConnectionBuilderStore.getState().overlays);
      return { joints: [{ file, name, overlays }, ...s.joints.filter((j) => j !== had)] };
    }),
  clear: () => set({ joints: [] }),
}));

/** Whether the joint `name` of `file` is drawn with overlays of its own. */
export function isFocusedJoint(joints: readonly FocusedJoint[], file: string | null | undefined, name: string): boolean {
  return !!file && joints.some((j) => same(j, file, name));
}

// A source that leaves the scene, by whichever route, takes its joints with it.
useModelState.subscribe((s, prev) => {
  if (s.loadedSourceNames === prev.loadedSourceNames) return;
  const { joints } = useJointFocusStore.getState();
  const kept = joints.filter((j) => !prev.loadedSourceNames.has(j.file) || s.loadedSourceNames.has(j.file));
  if (kept.length !== joints.length) useJointFocusStore.setState({ joints: kept });
});
